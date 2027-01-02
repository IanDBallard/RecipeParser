"""
tests/unit/test_pipeline.py — Phase 4 gate tests for RecipePipeline.

All tests use mock stage functions — zero real API calls.
Gate command: pytest tests/unit/test_pipeline.py -v
"""
from __future__ import annotations

import asyncio
import copy
import gzip
import json
import threading
import time
import zipfile
from typing import Dict, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import httpx
import pytest

from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.core import job_signal
from recipeparser.core.chunk_recipes import ChunkRecipes
from recipeparser.core.citation import web_citation
from recipeparser.core.fsm import PipelineController
from recipeparser.core.models import Chunk, InputType, RestoreFields, SourceMeta
from recipeparser.core.pipeline import ChunkResult, RecipePipeline, _meta_for
from recipeparser.core.ports import CategorySource, ImageStore
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.stages.extract import Extraction
from recipeparser.core.stages.tag import JUDGING_STOPPED, TagFailure
from recipeparser.core.video import StatedVideo
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.writers.supabase import _recipe_row
from recipeparser.models import (
    CayenneRecipe,
    CayenneRefinement,
    IngestResponse,
    RecipeExtraction,
    RecipeList,
    StructuredIngredient,
    TokenizedDirection,
)
from tests.unit.role_fakes import RoleDecisions

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

FAKE_EMBEDDING = [0.1] * 1536


def _make_ingest_response(title: str = "Test Recipe") -> IngestResponse:
    return IngestResponse(
        title=title,
        prep_time="10 mins",
        cook_time="20 mins",
        base_servings=4,
        source_url=None,
        image_url=None,
        categories=["Italian"],
        grid_categories={"Cuisine": ["Italian"]},
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient",
                amount=1.5,
                unit="cups",
                name="flour",
                fallback_string="1.5 cups flour",
            )
        ],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|1.5 cups flour}}.")
        ],
        embedding=FAKE_EMBEDDING, language="en", source_region=None, source_region_from=None,
    )


def _make_refinement(title: str = "Test Recipe") -> CayenneRefinement:
    return CayenneRefinement(
        title=title,
        base_servings=4,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient",
                amount=1.5,
                unit="cups",
                name="flour",
                fallback_string="1.5 cups flour",
            )
        ],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|1.5 cups flour}}.")
        ],
        grid_categories={"Cuisine": ["Italian"]},
    )


class _FakeCategorySource(CategorySource):
    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        return {"Cuisine": ["Italian", "Mexican"]}

    def load_category_ids(self, user_id: str = "") -> Dict[str, str]:
        return {"Italian": "uuid-italian"}


def _make_pipeline(
    controller: Optional[PipelineController] = None,
    image_store: Optional[ImageStore] = None,
) -> RecipePipeline:
    if controller is None:
        controller = PipelineController()
    GlobalRateLimiter().reset()
    return RecipePipeline(
        client=MagicMock(),
        controller=controller,
        category_source=_FakeCategorySource(),
        rpm=9999,  # effectively unlimited for unit tests
        image_store=image_store,
        # TAG's model call: no tags, so tests about other stages see none (F-246).
        categorize_fn=lambda rows, axes, client, parents=None, limiter=None: {},
    )


# ---------------------------------------------------------------------------
# Test: _get_stages routing
# ---------------------------------------------------------------------------

FULL_PIPELINE = ["EXTRACT", "REFINE", "EMBED", "ASSEMBLE", "TAG"]


class TestGetStages:
    """Unit tests for RecipePipeline._get_stages() routing logic (§4.2)."""

    def setup_method(self):
        self.pipeline = _make_pipeline()

    def test_paprika_cayenne_with_embedding_routes_to_assemble_only(self):
        chunk = Chunk(
            text="",
            input_type=InputType.PAPRIKA_CAYENNE,
            pre_parsed=_make_ingest_response(),
            pre_parsed_embedding=FAKE_EMBEDDING,
        )
        assert self.pipeline._get_stages(chunk) == ["ASSEMBLE"]

    def test_paprika_cayenne_no_embedding_routes_to_embed_assemble(self):
        chunk = Chunk(
            text="",
            input_type=InputType.PAPRIKA_CAYENNE,
            pre_parsed=_make_ingest_response(),
            pre_parsed_embedding=None,
        )
        assert self.pipeline._get_stages(chunk) == ["EMBED", "ASSEMBLE"]

    def test_url_routes_to_full_pipeline(self):
        chunk = Chunk(text="some url text", input_type=InputType.URL)
        assert self.pipeline._get_stages(chunk) == FULL_PIPELINE

    def test_pdf_routes_to_full_pipeline(self):
        chunk = Chunk(text="some pdf text", input_type=InputType.PDF)
        assert self.pipeline._get_stages(chunk) == FULL_PIPELINE

    def test_epub_routes_to_full_pipeline(self):
        chunk = Chunk(text="some epub text", input_type=InputType.EPUB)
        assert self.pipeline._get_stages(chunk) == FULL_PIPELINE

    def test_paprika_legacy_routes_to_full_pipeline(self):
        chunk = Chunk(text="some legacy text", input_type=InputType.PAPRIKA_LEGACY)
        assert self.pipeline._get_stages(chunk) == FULL_PIPELINE


# ---------------------------------------------------------------------------
# Test: run() behaviour
# ---------------------------------------------------------------------------

# Patch targets for all stage functions used inside RecipePipeline._process_chunk
_PATCH_EXTRACT = "recipeparser.core.chunk_recipes.extract"
_PATCH_REFINE = "recipeparser.core.pipeline.refine"
_PATCH_EMBED = "recipeparser.core.pipeline.embed"
_PATCH_ASSEMBLE = "recipeparser.core.pipeline.assemble"


class TestPipelineRun:
    """Behavioural tests for RecipePipeline.run() — all stage functions mocked."""

    def test_empty_chunks_returns_empty_list(self):
        pipeline = _make_pipeline()
        results = pipeline.run([], base_language="en")
        assert results == []

    def test_skips_failed_chunk_and_continues(self):
        """A chunk that raises must be skipped; the next chunk must still succeed."""
        good_response = _make_ingest_response("Good Recipe")

        # Two PAPRIKA_CAYENNE chunks with embeddings → ASSEMBLE-only path.
        # First chunk: pre_parsed=None so _process_chunk returns [] (no error raised).
        # We need a chunk that actually raises to test the error boundary.
        # Use URL chunks and mock extract() to raise on the first call only.
        chunk_bad = Chunk(text="bad text", input_type=InputType.URL)
        chunk_good = Chunk(
            text="",
            input_type=InputType.PAPRIKA_CAYENNE,
            pre_parsed=good_response,
            pre_parsed_embedding=FAKE_EMBEDDING,
        )

        with patch(_PATCH_EXTRACT, side_effect=RuntimeError("boom")), \
             patch(_PATCH_ASSEMBLE, return_value=good_response):
            pipeline = _make_pipeline()
            results = pipeline.run([chunk_bad, chunk_good], base_language="en")

        # The bad chunk is skipped; the good chunk succeeds.
        assert len(results) == 1
        assert results[0].title == "Good Recipe"

    def test_calls_on_progress_after_each_chunk(self):
        """on_progress must be called once per chunk regardless of success/failure."""
        chunk1 = Chunk(
            text="",
            input_type=InputType.PAPRIKA_CAYENNE,
            pre_parsed=_make_ingest_response("R1"),
            pre_parsed_embedding=FAKE_EMBEDDING,
        )
        chunk2 = Chunk(
            text="",
            input_type=InputType.PAPRIKA_CAYENNE,
            pre_parsed=_make_ingest_response("R2"),
            pre_parsed_embedding=FAKE_EMBEDDING,
        )

        progress_calls: list = []

        def _on_progress(stage: str, completed: int, total: int) -> None:
            progress_calls.append((stage, completed, total))

        with patch(_PATCH_ASSEMBLE, side_effect=[
            _make_ingest_response("R1"),
            _make_ingest_response("R2"),
        ]):
            pipeline = _make_pipeline()
            pipeline.run([chunk1, chunk2], on_progress=_on_progress, base_language="en")

        assert len(progress_calls) == 2
        # total must always be 2
        assert all(total == 2 for _, _, total in progress_calls)
        # completed values must be 1 and 2 (in some order due to threading)
        completed_values = sorted(c for _, c, _ in progress_calls)
        assert completed_values == [1, 2]

    def test_respects_cancel_signal(self):
        """Cancelling the controller mid-run stops processing remaining chunks."""
        controller = PipelineController()

        # Use many ASSEMBLE-only chunks so the test is fast.
        chunks = [
            Chunk(
                text="",
                input_type=InputType.PAPRIKA_CAYENNE,
                pre_parsed=_make_ingest_response(f"Recipe {i}"),
                pre_parsed_embedding=FAKE_EMBEDDING,
            )
            for i in range(10)
        ]

        assemble_call_count = 0

        def _counting_assemble(*args, **kwargs):
            nonlocal assemble_call_count
            assemble_call_count += 1
            # Cancel after the first successful assemble
            if assemble_call_count == 1:
                controller.request_cancel()
            return _make_ingest_response(f"Recipe {assemble_call_count}")

        with patch(_PATCH_ASSEMBLE, side_effect=_counting_assemble):
            pipeline = _make_pipeline(controller=controller)
            results = pipeline.run(chunks, base_language="en")

        # Fewer than all 10 chunks should have been processed
        assert len(results) < 10

    def test_controller_returns_to_idle_after_cancel(self):
        """
        After a cancelled run completes its wind-down, the controller must
        return to IDLE (not remain stuck in CANCELLING).  Regression test for
        the missing (CANCELLING, 'done') → IDLE transition in fsm.py.
        """
        from recipeparser.core.fsm import PipelineStatus

        controller = PipelineController()

        chunks = [
            Chunk(
                text="",
                input_type=InputType.PAPRIKA_CAYENNE,
                pre_parsed=_make_ingest_response(f"Recipe {i}"),
                pre_parsed_embedding=FAKE_EMBEDDING,
            )
            for i in range(5)
        ]

        def _cancel_on_first(*args, **kwargs):
            controller.request_cancel()
            return _make_ingest_response("Recipe 0")

        with patch(_PATCH_ASSEMBLE, side_effect=_cancel_on_first):
            pipeline = _make_pipeline(controller=controller)
            pipeline.run(chunks, base_language="en")

        # The controller must have wound down to IDLE, not be stuck in CANCELLING.
        assert controller.status == PipelineStatus.IDLE, (
            f"Expected IDLE after cancelled run, got {controller.status}"
        )


    def test_a_cancelled_run_leaves_the_flag_set_for_the_terminal_payload(self):
        """End to end through run(): the API reads controller.cancel_requested
        after run() returns, and run() ends by transitioning back to IDLE."""
        from recipeparser.core.fsm import PipelineStatus

        controller = PipelineController()
        chunks = [
            Chunk(
                text="",
                input_type=InputType.PAPRIKA_CAYENNE,
                pre_parsed=_make_ingest_response(f"Recipe {i}"),
                pre_parsed_embedding=FAKE_EMBEDDING,
            )
            for i in range(5)
        ]

        def _cancel_on_first(*args, **kwargs):
            controller.request_cancel()
            return _make_ingest_response("Recipe 0")

        with patch(_PATCH_ASSEMBLE, side_effect=_cancel_on_first):
            pipeline = _make_pipeline(controller=controller)
            pipeline.run(chunks, base_language="en")

        assert controller.status == PipelineStatus.IDLE
        assert controller.cancel_requested is True

    def test_an_uncancelled_run_leaves_the_flag_clear(self):
        controller = PipelineController()
        chunks = [
            Chunk(
                text="",
                input_type=InputType.PAPRIKA_CAYENNE,
                pre_parsed=_make_ingest_response("Recipe 0"),
                pre_parsed_embedding=FAKE_EMBEDDING,
            )
        ]
        with patch(_PATCH_ASSEMBLE, side_effect=lambda *a, **k: _make_ingest_response("Recipe 0")):
            pipeline = _make_pipeline(controller=controller)
            pipeline.run(chunks, base_language="en")

        assert controller.cancel_requested is False

    def test_a_cancelled_run_does_not_itemise_the_chunks_it_never_attempted(self):
        """Spec S4. The chunks abandoned by the break are cancelled futures, not
        skips: they are counted by total_chunks, not named in the skipped list."""
        controller = PipelineController()
        chunks = [
            Chunk(
                text="",
                input_type=InputType.PAPRIKA_CAYENNE,
                pre_parsed=_make_ingest_response(f"Recipe {i}"),
                pre_parsed_embedding=FAKE_EMBEDDING,
            )
            for i in range(10)
        ]
        skips: List[str] = []

        def _cancel_on_first(*args, **kwargs):
            controller.request_cancel()
            return _make_ingest_response("Recipe 0")

        with patch(_PATCH_ASSEMBLE, side_effect=_cancel_on_first):
            pipeline = _make_pipeline(controller=controller)
            results = pipeline.run(
                chunks,
                on_skip=lambda chunk, reason, index: skips.append(reason), base_language="en",
            )

        assert len(results) < 10
        assert skips == []


# ---------------------------------------------------------------------------
# Test: on_result / on_skip streaming callbacks (Task 3)
# ---------------------------------------------------------------------------

def _skip_chunk() -> Chunk:
    return Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        skip_reason="Bad Cake: the Cayenne data in this entry could not be read",
        label="Bad Cake",
    )


def test_skip_reason_chunk_runs_no_stage_and_reports_skip():
    pipeline = _make_pipeline()
    results_seen: List[IngestResponse] = []
    skips_seen: List[tuple] = []

    returned = pipeline.run(
        [_skip_chunk()],
        on_result=lambda r, _ai: results_seen.append(r),
        on_skip=lambda chunk, reason, index: skips_seen.append((reason, index)), base_language="en",
    )

    assert skips_seen == [("Bad Cake: the Cayenne data in this entry could not be read", 0)]
    assert results_seen == []
    assert returned == []
    pipeline._client.models.embed_content.assert_not_called()
    pipeline._client.models.generate_content.assert_not_called()
    assert pipeline._client.mock_calls == []


def test_skip_reason_chunk_needs_no_ai():
    from recipeparser.core.pipeline import chunk_calls_ai, chunk_needs_ai, chunk_stages

    chunk = _skip_chunk()
    assert chunk_stages(chunk) == []
    assert chunk_needs_ai(chunk) is False
    assert chunk_calls_ai(chunk) is False


def test_on_result_fires_per_recipe_and_on_skip_names_the_failed_chunk():
    """Spec 4.2, 4.3: results stream out as they finish and failures are reported, not swallowed."""
    good = Chunk(text="good", input_type=InputType.URL, label="Good One")
    bad = Chunk(text="bad", input_type=InputType.URL, label="Bad One")
    results_seen: List[IngestResponse] = []
    skips_seen: List[tuple] = []

    pipeline = _make_pipeline()
    with patch.object(
        RecipePipeline,
        "_process_chunk",
        side_effect=lambda chunk, stages, base_language: (
            ChunkResult([_make_ingest_response("Good One")], [], losses=[[]])
            if chunk.text == "good" else _raise(RuntimeError("boom"))
        ),
    ):
        returned = pipeline.run(
            [good, bad],
            on_result=lambda r, _ai: results_seen.append(r),
            on_skip=lambda chunk, reason, index: skips_seen.append((chunk.label, reason, index)), base_language="en",
        )

    assert [r.title for r in results_seen] == ["Good One"]
    assert [r.title for r in returned] == ["Good One"]
    assert len(skips_seen) == 1
    assert skips_seen[0][0] == "Bad One"
    assert "boom" in skips_seen[0][1]
    # `bad` sits at index 1 of the [good, bad] list passed to run().
    assert skips_seen[0][2] == 1


def test_a_raising_on_result_does_not_abort_the_run():
    """Unlike on_progress: one failed write must not discard the rest of an 827-recipe import."""
    chunks = [Chunk(text=f"c{i}", input_type=InputType.URL) for i in range(3)]

    pipeline = _make_pipeline()
    with patch.object(
        RecipePipeline,
        "_process_chunk",
        side_effect=lambda chunk, *_: ChunkResult([_make_ingest_response(chunk.text)], [], losses=[[]]),
    ):
        returned = pipeline.run(chunks, on_result=lambda _r, _ai: (_ for _ in ()).throw(RuntimeError("write failed")),
            base_language="en")

    assert len(returned) == 3


def test_a_chunk_result_with_results_but_no_loss_list_fails_loud_and_writes_nothing():
    """F-1081: a missing loss list must not read as "no losses"; the chunk fails and is reported."""
    written: list = []
    skipped: list = []
    chunk = Chunk(text="c", input_type=InputType.URL)

    with patch.object(
        RecipePipeline, "_process_chunk",
        return_value=ChunkResult([_make_ingest_response("A")], []),
    ):
        _make_pipeline().run(
            [chunk], on_result=lambda r, _ai: written.append(r),
            on_skip=lambda *a: skipped.append(a), base_language="en",
        )

    assert written == []
    assert len(skipped) == 1
    assert "must be aligned" in str(skipped[0])


def test_on_skip_reports_submission_position_not_completion_order():
    """
    Ruling R5: the consumer keys a lost chunk by its position in the input
    batch — only Paprika chunks carry a label (Task 2); EPUB/PDF chunks are
    always label=None, so the index is the only identification a book chunk
    has.  Chunks complete via ThreadPoolExecutor + as_completed, which is not
    submission order, so the index must be captured at submission time, not
    read off a counter in the collecting loop.
    """
    chunks = [
        Chunk(text="slow-good-0", input_type=InputType.URL),
        Chunk(text="bad-1", input_type=InputType.URL),
        Chunk(text="slow-good-2", input_type=InputType.URL),
    ]
    skips_seen: List[tuple] = []

    def _side_effect(chunk, stages, base_language):
        if chunk.text == "bad-1":
            raise RuntimeError("boom")
        # Slow successes finish after the fast failure, so completion order
        # is [bad-1, slow-good-0, slow-good-2] while submission order is
        # [slow-good-0, bad-1, slow-good-2].
        time.sleep(0.2)
        return ChunkResult([_make_ingest_response(chunk.text)], [], losses=[[]])

    pipeline = _make_pipeline()
    with patch.object(RecipePipeline, "_process_chunk", side_effect=_side_effect):
        pipeline.run(
            chunks,
            on_skip=lambda chunk, reason, index: skips_seen.append((reason, index)), base_language="en",
        )

    assert len(skips_seen) == 1
    # "bad-1" was submitted at index 1 — a counter of completions-so-far or
    # skips-so-far would both wrongly read 0 here, since this is the first
    # (and only) chunk to complete and the only chunk to skip.
    assert skips_seen[0][1] == 1


def _raise(exc: Exception):
    raise exc


# ---------------------------------------------------------------------------
# Test: image_store (Task 4)
# ---------------------------------------------------------------------------


class _FakeImageStore(ImageStore):
    """Records what it was asked to store; returns a predictable URL."""

    def __init__(self, url: Optional[str] = "https://example.test/stored.jpg") -> None:
        self.url = url
        self.calls: List[bytes] = []

    def put(self, image_bytes: bytes, recipe_id: str, content_type: str = "image/jpeg") -> Optional[str]:
        self.calls.append(image_bytes)
        return self.url


def _assemble_reflecting_image_url(
    *, recipe, embedding, source_url, image_url, grid_categories, prep_time, cook_time, meta=None,
    ingredient_lines=None, direction_steps=None, servings_text=None, citation=None, **_
):
    """Stand-in for the real ``assemble`` stage: echoes the image_url it was
    actually called with, so a test can prove the URL travels all the way
    into the returned IngestResponse rather than just landing on the chunk."""
    return _make_ingest_response("R").model_copy(update={"image_url": image_url})


def test_chunk_image_bytes_are_stored_and_the_url_reaches_the_recipe():
    """Spec 4.5: 466 photographs were read and dropped; they must reach the assembled recipe.

    Drives the real ASSEMBLE-only fast path (no ``_process_chunk`` patching) so
    this proves the URL reaches ``IngestResponse.image_url`` via one of the
    real ``image_url=chunk.image_url`` call sites, not merely that it lands on
    the chunk — and stays indifferent to which stage of the pipeline performs
    the upload.
    """
    store = _FakeImageStore()
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=_make_ingest_response("R"),
        pre_parsed_embedding=FAKE_EMBEDDING,
        image_bytes=b"\xff\xd8jpegbytes",
    )

    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_ASSEMBLE, side_effect=_assemble_reflecting_image_url):
        results = pipeline.run([chunk], base_language="en")

    assert store.calls == [b"\xff\xd8jpegbytes"]
    assert chunk.image_url == "https://example.test/stored.jpg"
    assert len(results) == 1
    assert results[0].image_url == "https://example.test/stored.jpg"


def test_a_failed_upload_still_yields_the_recipe():
    """A missing photograph is not a reason to lose a recipe."""
    store = _FakeImageStore(url=None)
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=_make_ingest_response("R"),
        pre_parsed_embedding=FAKE_EMBEDDING,
        image_bytes=b"bytes",
    )

    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_ASSEMBLE, side_effect=_assemble_reflecting_image_url):
        results = pipeline.run([chunk], base_language="en")

    assert len(results) == 1
    assert chunk.image_url is None
    assert results[0].image_url is None


_CAPTURED_META: dict = {}


def _assemble_capturing_meta(
    *, recipe, embedding, source_url, image_url, grid_categories, prep_time, cook_time, meta,
    ingredient_lines=None, direction_steps=None, servings_text=None, citation=None,
    total_time=None, description=None, nutritional_info=None, notes=None, **_
):
    """Stand-in for assemble() that records the meta it was handed."""
    _CAPTURED_META["meta"] = meta
    return _make_ingest_response("R")


def test_a_legacy_paprika_chunks_meta_reaches_assemble():
    """Design 5.4 - what the reader read survives the whole pipeline."""
    _CAPTURED_META.clear()
    meta = SourceMeta(prep_time="20 min", cook_time="1 hr")
    chunk = Chunk(
        text="Pie\n\nIngredients:\nx\n\nDirections:\ny",
        input_type=InputType.PAPRIKA_LEGACY,
        meta=meta,
    )

    pipeline = _make_pipeline()
    # extract() only has to return one non-empty item: refine is patched over it.
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(name="Pie", ingredients=["x"], directions=["y"])
    ], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Pie")), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         patch(_PATCH_ASSEMBLE, side_effect=_assemble_capturing_meta):
        pipeline.run([chunk], base_language="en")

    assert _CAPTURED_META["meta"] is meta


def test_flow_b_restores_the_metadata_fields():
    """Design 6.3 - a Cayenne archive round-trips the new fields; `source` is no longer one (Cayenne F-1109)."""
    pre_parsed = CayenneRecipe(
        title="Chicken Pie",
        structured_ingredients=[],
        tokenized_directions=[],
        notes="Chill the dough.",
        rating=4,
        nutritional_info="520 kcal",
        description="A cold-weather pie.",
        difficulty="Moderate",
    )
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=pre_parsed,
        pre_parsed_embedding=FAKE_EMBEDDING,
    )

    # The real assemble(), not a stand-in: the point is that the fields survive the
    # last hop into the IngestResponse, and a stand-in would prove nothing about it.
    result = _make_pipeline().run([chunk], base_language="en")[0]

    assert result.notes == "Chill the dough."
    assert result.rating == 4
    assert result.nutritional_info == "520 kcal"
    assert result.description == "A cold-weather pie."
    assert result.difficulty == "Moderate"


def test_a_restored_cayenne_export_carries_its_citation_columns_back_in():
    """Design finding 1 (fix wave 2026-09-11): a backup->restore round-trip must not
    null the four citation columns. A pre-parsed PAPRIKA_CAYENNE chunk has no
    chunk.citation (only a fresh reader sets that) — the columns live on
    `_cayenne_meta` (here, the pre-parsed CayenneRecipe) instead, and
    `_citation_from` must recover them for assemble()."""
    pre_parsed = CayenneRecipe(
        title="Italian Wedding Soup",
        structured_ingredients=[],
        tokenized_directions=[],
        source_kind="book",
        source_key="italian food",
        source_title="Italian Food",
        source_author="Elizabeth David",
    )
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=pre_parsed,
        pre_parsed_embedding=FAKE_EMBEDDING,
    )

    # The real assemble(): the point is that the columns survive into the
    # IngestResponse via the real ASSEMBLE-only fast path, not a stand-in's echo.
    result = _make_pipeline().run([chunk], base_language="en")[0]

    assert (result.source_kind, result.source_key, result.source_title, result.source_author) == (
        "book", "italian food", "Italian Food", "Elizabeth David")


def test_a_restored_export_with_no_source_kind_yields_no_citation():
    """An export that predates the four columns (no source_kind) must not fabricate
    one — all four stay null, same as any other chunk with nothing known."""
    pre_parsed = CayenneRecipe(
        title="Italian Wedding Soup",
        structured_ingredients=[],
        tokenized_directions=[],
        source_kind=None,
    )
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=pre_parsed,
        pre_parsed_embedding=FAKE_EMBEDDING,
    )

    result = _make_pipeline().run([chunk], base_language="en")[0]

    assert (result.source_kind, result.source_key, result.source_title, result.source_author) == (
        None, None, None, None)


def test_restore_of_an_archive_with_source_and_no_kind_keeps_its_citation():
    """Cayenne F-1109: an archive made before the citation columns carries only `_cayenne_meta.source`.
    Its restore reads that string by the readers' own rule into the four facts, and writes no `source`."""
    pre_parsed = CayenneRecipe(
        title="Mapo Tofu",
        structured_ingredients=[],
        tokenized_directions=[],
        source="The Food of Sichuan — Fuchsia Dunlop",
    )
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=pre_parsed,
        pre_parsed_embedding=FAKE_EMBEDDING,
    )

    result = _make_pipeline().run([chunk], base_language="en")[0]

    assert (result.source_kind, result.source_key, result.source_title, result.source_author) == (
        "book", "the food of sichuan", "The Food of Sichuan", "Fuchsia Dunlop")
    assert result.source is None


def test_restore_of_an_archive_with_a_link_and_no_kind_cites_the_page_and_cleans_the_link():
    pre_parsed = CayenneRecipe(
        title="Tomato Soup",
        structured_ingredients=[],
        tokenized_directions=[],
        source_url="https://www.Example.com/soup?utm_source=x&p=2#recipe",
    )
    chunk = Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=pre_parsed,
        pre_parsed_embedding=FAKE_EMBEDDING,
    )

    result = _make_pipeline().run([chunk], base_language="en")[0]

    assert (result.source_kind, result.source_key) == ("web", "example.com")
    assert result.source_url == "https://www.Example.com/soup?p=2"


def test_pipeline_resolves_the_chunk_citation_with_the_models_stated_source():
    """Design 2026-09-11: the full pipeline resolves chunk.citation against the
    model's stated_source/byline via resolve_citation() before calling assemble().
    The reader's host beats the model's guess; the model fills in what the reader
    could not know — the site's own name and the byline.

    No fixture named `pipeline_with_fake_client`/`make_extraction` exists in this
    file; this drives RecipePipeline.run the same way
    test_a_legacy_paprika_chunks_meta_reaches_assemble does — patching EXTRACT to
    return a faked RecipeExtraction and letting the real assemble() run so the
    citation columns on the returned IngestResponse are the true end-to-end
    result, not an echo of a stand-in.
    """
    chunk = Chunk(
        text="Tomato soup ...",
        input_type=InputType.URL,
        source_url="https://cooking.nytimes.com/r/1",
        citation=web_citation("https://cooking.nytimes.com/r/1"),
    )

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(
            name="Tomato Soup", ingredients=["x"], directions=["y"],
            stated_source="NYT Cooking", byline="Melissa Clark",
        )
    ], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Tomato Soup")), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        [result] = pipeline.run([chunk], base_language="en")

    assert (result.source_kind, result.source_key, result.source_title, result.source_author) == (
        "web", "cooking.nytimes.com", "NYT Cooking", "Melissa Clark")


def test_refine_is_called_with_the_chunks_source_host():
    """D7 follow-up: refine() must receive the chunk's own host, not a reader
    preference — no uom_system/measure_preference is passed anywhere now."""
    chunk = Chunk(
        text="Scones ...",
        input_type=InputType.URL,
        source_url="https://www.taste.com.au/recipes/scones",
    )

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(name="Scones", ingredients=["x"], directions=["y"]),
    ], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Scones")) as mock_refine, \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([chunk], base_language="en")

    assert mock_refine.call_args.kwargs["source_host"] == "taste.com.au"


def test_refine_is_called_with_no_host_when_the_chunk_has_no_source_url():
    chunk = Chunk(text="Scones ...", input_type=InputType.URL)

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(name="Scones", ingredients=["x"], directions=["y"]),
    ], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Scones")) as mock_refine, \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([chunk], base_language="en")

    assert mock_refine.call_args.kwargs["source_host"] is None


def test_refine_is_handed_the_limiter_for_its_retries():
    """Fix Roadmap F-109: the pipeline takes the refinement's first slot; a retry inside gemini.py
    takes its own from the limiter handed down."""
    chunk = Chunk(text="Scones ...", input_type=InputType.URL)

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(name="Scones", ingredients=["x"], directions=["y"]),
    ], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Scones")) as mock_refine, \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([chunk], base_language="en")

    assert mock_refine.call_args.kwargs["limiter"] is pipeline._limiter


def test_extract_takes_its_limiter_slots_itself():
    """Fix Roadmap F-012: extract() makes up to three Gemini calls (the baker's table, the extraction
    and the number-guard retry), so it takes a slot before each; the pipeline hands it the limiter
    and takes none on its behalf, or one call would be counted twice and the rest not at all."""
    chunk = Chunk(text="Scones ...", input_type=InputType.URL)

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([], [])) as mock_extract:
        pipeline.run([chunk], base_language="en")

    assert mock_extract.call_args.kwargs["limiter"] is pipeline._limiter
    assert pipeline._limiter.current_window_count == 0


def test_a_worker_timeouterror_is_reported_accurately_not_as_a_segment_timeout():
    """A worker that raises TimeoutError must be reported for what it is.

    The executor loop used to wrap ``future.result(timeout=SEGMENT_TIMEOUT_SECS)``
    in ``except TimeoutError``, which could never fire from the timeout itself:
    ``as_completed()`` only yields futures that have already finished, so
    ``result()`` never blocks. The handler did catch a TimeoutError raised by
    the worker's own code, and reported it as "timed out after 300s" — naming a
    per-chunk bound the pipeline never actually enforced. The skip reason should
    say what really happened.
    """
    skips = []
    chunk = Chunk(text="some text", input_type=InputType.URL)

    with patch(_PATCH_EXTRACT, side_effect=TimeoutError("upstream read timed out")):
        pipeline = _make_pipeline()
        pipeline.run([chunk], on_skip=lambda *args: skips.append(args), base_language="en")

    assert len(skips) == 1, f"expected exactly one skip, got {skips}"
    reason = " ".join(str(a) for a in skips[0])
    assert "TimeoutError" in reason, f"skip reason should name the real error: {reason!r}"
    assert "upstream read timed out" in reason, f"skip reason should carry the message: {reason!r}"
    assert "300" not in reason, (
        f"skip reason invents a 300s per-chunk bound the pipeline never enforced: {reason!r}"
    )


# ---------------------------------------------------------------------------
# Test: a book's hero photo, named by the model, reaches its own recipe
# ---------------------------------------------------------------------------


def _run_book_chunk(chunk: Chunk, extractions, store: Optional[ImageStore] = None):
    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_EXTRACT, return_value=Extraction(extractions, [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        return sorted(pipeline.run([chunk], base_language="en"), key=lambda r: r.title)


def _book_chunk() -> Chunk:
    return Chunk(
        text="[IMAGE: a.jpg]\nA ...\n[IMAGE: b.png]\nB ...",
        input_type=InputType.EPUB,
        images={"a.jpg": b"A-bytes", "b.png": b"B-bytes"},
    )


def _named(name: str, photo: Optional[str]) -> RecipeExtraction:
    return RecipeExtraction(name=name, photo_filename=photo, ingredients=["x"], directions=["y"])


def test_each_recipe_in_a_book_chunk_gets_the_photo_the_model_named():
    store = _FakeImageStore()
    a, b = _run_book_chunk(_book_chunk(), [_named("A", "a.jpg"), _named("B", "b.png")], store)

    assert store.calls == [b"A-bytes", b"B-bytes"] or store.calls == [b"B-bytes", b"A-bytes"]
    assert (a.image_url, b.image_url) == ("https://example.test/stored.jpg",) * 2
    assert a.photo.data == b"A-bytes" and a.photo.filename == "a.jpg"
    assert b.photo.data == b"B-bytes" and b.photo.content_type == "image/png"


def test_a_book_photo_is_kept_for_the_writer_when_there_is_no_store():
    """The CLI runs without an ImageStore; its Paprika export still needs the photo."""
    [a] = _run_book_chunk(_book_chunk(), [_named("A", "a.jpg")])
    assert a.image_url is None
    assert a.photo.data == b"A-bytes"


def test_a_photo_name_the_chunk_does_not_carry_is_a_recipe_without_a_picture():
    store = _FakeImageStore()
    [a] = _run_book_chunk(_book_chunk(), [_named("A", "invented.jpg")], store)
    assert store.calls == []
    assert a.image_url is None and a.photo is None


def test_a_photo_name_with_a_path_is_matched_by_its_basename():
    [a] = _run_book_chunk(_book_chunk(), [_named("A", " images/a.jpg ")])
    assert a.photo.data == b"A-bytes"


def test_a_book_photo_is_never_serialised():
    """Bytes stay out of API responses and _cayenne_meta: image_url is the durable reference."""
    [a] = _run_book_chunk(_book_chunk(), [_named("A", "a.jpg")])
    assert "photo" not in a.model_dump() and "_photo" not in a.model_dump()
    assert "A-bytes" not in a.model_dump_json()


def test_a_legacy_paprika_photo_rides_the_result_as_well_as_its_url():
    store = _FakeImageStore()
    chunk = Chunk(text="Pie", input_type=InputType.PAPRIKA_LEGACY, image_bytes=b"P", image_content_type="image/png")
    [pie] = _run_book_chunk(chunk, [_named("Pie", None)], store)
    assert pie.image_url == "https://example.test/stored.jpg"
    assert pie.photo == (b"P", "image/png", None)


def test_a_rewritten_recipe_is_reported_by_name_and_its_neighbours_kept():
    """D2: EXTRACT's dropped titles reach on_skip; the chunk's other recipes are written."""
    chunk = Chunk(text="book page", input_type=InputType.EPUB)
    skips_seen: List[tuple] = []
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction(
            [RecipeExtraction(name="Kept", ingredients=["x"], directions=["y"])], ["Carbonara"])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Kept")), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([chunk], on_skip=lambda c, reason, index: skips_seen.append((reason, index)),
            base_language="en")
    assert [r.title for r in results] == ["Kept"]
    assert skips_seen == [("ingredient lines did not match the source: Carbonara", 0)]


def _run_extracted(
    input_type: InputType, recipes: List[RecipeExtraction], text: str = "the text"
) -> Tuple[List[str], List[str]]:
    """The titles written and the skip reasons of one chunk whose EXTRACT gave ``recipes``."""
    skips_seen: List[str] = []
    with patch(_PATCH_EXTRACT, return_value=Extraction(recipes, [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_kwargs: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = _make_pipeline().run(
            [Chunk(text=text, input_type=input_type)], on_skip=lambda c, reason, index: skips_seen.append(reason),
                base_language="en"
        )
    return [r.title for r in results], skips_seen


def test_a_recipe_with_no_ingredients_and_no_steps_is_missed_not_written():
    """Cayenne F-951: "Hamburger Stew Recipe https://share.google/..." was saved as a recipe with nothing in it."""
    written, skips = _run_extracted(InputType.URL, [
        RecipeExtraction(name="Hamburger Stew", ingredients=[], directions=["  "]),
        RecipeExtraction(name="Only Ingredients", ingredients=["2 eggs"], directions=[]),
        RecipeExtraction(name="Only Steps", ingredients=[], directions=["Boil the eggs."]),
    ], text="Hamburger Stew. 2 eggs. Boil the eggs.")
    assert written == ["Only Ingredients", "Only Steps"]
    assert skips == ["no ingredients or steps were found: Hamburger Stew"]


_NAMED_ONLY_TEXT = (
    "Chamorro Chicken\n2 pounds chicken thighs\nGrill the chicken over a medium fire until cooked through.\n"
    "Serve the chicken with Coconut Finadene (page 000). This is not a recipe provided for the text of a menu."
)


@pytest.mark.parametrize("steps", [
    ["This recipe is not provided in the text."],
    ["Recipe for Coconut Finadene not found in the text."],
    [],
])
def test_a_recipe_the_text_only_names_is_missed_not_written(steps):
    """Issue 328: a cross-reference came back as its title's words and a sentence of the model's own."""
    written, skips = _run_extracted(InputType.PDF, [
        RecipeExtraction(name="Chamorro Chicken", ingredients=["2 pounds chicken thighs"],
                         directions=["Grill the chicken over a medium fire until cooked through."]),
        RecipeExtraction(name="Coconut Finadene", ingredients=["coconut", "finadene"], directions=steps),
    ], text=_NAMED_ONLY_TEXT)
    assert written == ["Chamorro Chicken"]
    assert skips == ["the text only names it: Coconut Finadene"]


def test_a_recipe_whose_foods_are_its_title_is_kept_when_the_text_has_its_method():
    """Steps broken over lines, or tidied a little, are still the text's own."""
    text = (
        "Salt and Pepper Shrimp\nsalt\npepper\nshrimp\n"
        "Toss the shrimp with the salt\nand pepper, then fry until crisp."
    )
    written, skips = _run_extracted(InputType.PDF, [
        RecipeExtraction(name="Salt and Pepper Shrimp", ingredients=["salt", "pepper", "shrimp"],
                         directions=["Toss the shrimp with the salt and pepper.", "Fry until crisp."]),
    ], text=text)
    assert written == ["Salt and Pepper Shrimp"]
    assert skips == []


def test_a_recipe_with_a_food_its_title_does_not_name_is_kept():
    """The steps alone never decide it: a reworded method is not a missing recipe."""
    written, skips = _run_extracted(InputType.PDF, [
        RecipeExtraction(name="Coconut Finadene", ingredients=["coconut", "lemon juice"],
                         directions=["Stir everything together."]),
    ], text=_NAMED_ONLY_TEXT)
    assert written == ["Coconut Finadene"]
    assert skips == []


def test_another_apps_entry_named_after_its_foods_is_still_written():
    """Another app's entry is the cook's own record, whatever it holds."""
    written, skips = _run_extracted(InputType.PAPRIKA_LEGACY, [
        RecipeExtraction(name="Beans on Toast", ingredients=["beans", "toast"], directions=["You know how."]),
    ], text="Beans on Toast")
    assert written == ["Beans on Toast"]
    assert skips == []


def test_another_apps_empty_entry_is_still_written():
    """A Paprika entry holding only a title and notes is the cook's own record: an import keeps it."""
    written, skips = _run_extracted(
        InputType.PAPRIKA_LEGACY, [RecipeExtraction(name="Gran's Pie", ingredients=[], directions=[])]
    )
    assert written == ["Gran's Pie"]
    assert skips == []


def test_a_rewritten_title_is_reported_even_when_a_later_stage_fails_the_chunk():
    """D2: a REFINE failure on the kept recipe must not swallow EXTRACT's named drop."""
    chunk = Chunk(text="book page", input_type=InputType.EPUB)
    skips_seen: List[tuple] = []
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction(
            [RecipeExtraction(name="Kept", ingredients=["x"], directions=["y"])], ["Carbonara"])), \
         patch(_PATCH_REFINE, side_effect=RuntimeError("refine boom")):
        results = pipeline.run([chunk], on_skip=lambda c, reason, index: skips_seen.append((reason, index)),
            base_language="en")
    assert results == []
    assert ("ingredient lines did not match the source: Carbonara", 0) in skips_seen
    # The failed recipe is named, now that it no longer takes its chunk with it (#149).
    assert ("Kept: RuntimeError: refine boom", 0) in skips_seen


# ---------------------------------------------------------------------------
# Test: the TAG stage (Cayenne Fix Roadmap F-246)
# ---------------------------------------------------------------------------


class _NestedCategorySource(CategorySource):
    def __init__(self, parents_error: bool = False) -> None:
        self.parents_error = parents_error

    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        return {"Cuisine": ["Asian", "Italian", "Thai"], "Protein": ["Chicken", "Egg"]}

    def load_category_ids(self, user_id: str = "") -> Dict[str, str]:
        return {}

    def load_parents(self, user_id: str = "") -> Dict[str, str]:
        if self.parents_error:
            from recipeparser.exceptions import CategoryLoadError

            raise CategoryLoadError("categories unreachable")
        return {"Thai": "Asian"}


class _FakeTagger:
    """Stands in for gemini.categorize_batch: records each call, answers per axis."""

    def __init__(self, answers: Dict[str, List[str]], fail_axes: Tuple[str, ...] = ()) -> None:
        self.answers = answers
        self.fail_axes = fail_axes
        self.calls: List[Tuple[List[str], Dict[str, List[str]], Optional[Dict[str, str]]]] = []

    def __call__(self, rows, axes, client, parents=None, limiter=None):
        self.calls.append(([r["title"] for r in rows], dict(axes), parents))
        axis = next(iter(axes))
        if axis in self.fail_axes:
            raise RuntimeError(f"{axis} unavailable")
        return {r["id"]: list(self.answers.get(axis, [])) for r in rows}


def _tag_run(n: int, *, source: Optional[CategorySource] = None, tagger: Optional[_FakeTagger] = None,
             controller: Optional[PipelineController] = None, **run_kwargs):
    """``n`` URL chunks of one recipe each, through the pipeline with TAG faked."""
    GlobalRateLimiter().reset()
    tagger = tagger or _FakeTagger({"Cuisine": ["Asian", "Thai"], "Protein": ["Chicken"]})
    pipeline = RecipePipeline(
        client=MagicMock(), controller=controller or PipelineController(),
        category_source=source or _NestedCategorySource(), rpm=9999, categorize_fn=tagger, concurrency=1,
    )
    chunks = [Chunk(text=f"recipe {i}", input_type=InputType.URL) for i in range(n)]
    with patch(_PATCH_EXTRACT, side_effect=lambda chunk_text, **_: Extraction([_named(chunk_text, None)], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run(chunks, **run_kwargs, base_language="en")
    return results, tagger


def test_refine_is_asked_for_no_tags():
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(client=MagicMock(), controller=PipelineController(),
                              category_source=_NestedCategorySource(), categorize_fn=_FakeTagger({}))
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("Green Curry", None)], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Green Curry")) as refine, \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([Chunk(text="Green curry ...", input_type=InputType.URL)], base_language="en")
    assert "user_axes" not in refine.call_args.kwargs
    assert "parents" not in refine.call_args.kwargs


def test_each_axis_is_asked_on_its_own_and_the_tree_prunes_a_parent_beside_its_child():
    results, tagger = _tag_run(1)
    assert [axes for _titles, axes, _p in tagger.calls] == [
        {"Cuisine": ["Asian", "Italian", "Thai"]}, {"Protein": ["Chicken", "Egg"]},
    ]
    assert all(p == {"Thai": "Asian"} for _t, _a, p in tagger.calls)
    assert results[0].grid_categories == {"Cuisine": ["Thai"], "Protein": ["Chicken"]}
    assert results[0].categories == ["Thai", "Chicken"]


def test_a_failed_parents_load_fails_the_run():
    """The tree's shape comes from the same source as the axes: when it cannot load, the
    categories cannot be loaded, and the import stops rather than tagging unpruned
    (architecture review 2026-11-25; until then it tagged on without pruning)."""
    from recipeparser.exceptions import CategoryLoadError

    with pytest.raises(CategoryLoadError):
        _tag_run(1, source=_NestedCategorySource(parents_error=True))


def test_recipes_are_tagged_five_at_a_time_and_the_rest_at_the_end():
    tagged: List[str] = []
    results, tagger = _tag_run(23, on_tags=lambda r: tagged.append(r.title))
    batch_sizes = [len(titles) for titles, axes, _p in tagger.calls if "Cuisine" in axes]
    assert batch_sizes == [5, 5, 5, 5, 3]
    assert len(tagged) == 23
    assert all(r.grid_categories for r in results)


def test_a_batch_is_tagged_in_source_order_whatever_order_its_chunks_finish():
    # The same import must ask the same prompt (recorded goldens replay by it): chunk 0
    # finishes last here, and is still the batch's first recipe.
    GlobalRateLimiter().reset()
    tagger = _FakeTagger({"Cuisine": ["Italian"]})
    later_done = threading.Event()
    finished: List[str] = []

    def extract(chunk_text, **_):
        if chunk_text == "recipe 0":
            later_done.wait(timeout=5)
        finished.append(chunk_text)
        if len(finished) == 2:
            later_done.set()
        return Extraction([_named(chunk_text, None)], [])

    pipeline = RecipePipeline(
        client=MagicMock(), controller=PipelineController(), category_source=_NestedCategorySource(),
        rpm=9999, categorize_fn=tagger, concurrency=3,
    )
    chunks = [Chunk(text=f"recipe {i}", input_type=InputType.URL) for i in range(3)]
    with patch(_PATCH_EXTRACT, side_effect=extract), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run(chunks, base_language="en")
    assert finished[-1] == "recipe 0"
    assert tagger.calls[0][0] == ["recipe 0", "recipe 1", "recipe 2"]


def test_every_recipe_is_handed_to_on_result_before_its_tags():
    order: List[str] = []
    _tag_run(2, on_result=lambda r, _ai: order.append(f"result {r.title}"),
             on_tags=lambda r: order.append(f"tags {r.title}"))
    assert order.index("result recipe 0") < order.index("tags recipe 0")
    assert order.index("result recipe 1") < order.index("tags recipe 1")


def test_a_recipe_whose_write_failed_is_not_tagged():
    def _write(r, _ai):
        if r.title == "recipe 0":
            raise RuntimeError("insert refused")
    tagged: List[str] = []
    _tag_run(2, on_result=_write, on_tags=lambda r: tagged.append(r.title))
    assert tagged == ["recipe 1"]


def test_a_failed_axis_costs_only_that_axis_and_is_reported():
    failures = []
    results, tagger = _tag_run(1, tagger=_FakeTagger({"Cuisine": ["Italian"]}, fail_axes=("Protein",)),
                               on_tag_failed=failures.append)
    assert results[0].grid_categories == {"Cuisine": ["Italian"]}
    assert [(f.axis, f.titles) for f in failures] == [("Protein", ["recipe 0"])]
    assert "Protein unavailable" in failures[0].reason
    # tried twice before giving up (design D8)
    assert sum(1 for _t, axes, _p in tagger.calls if "Protein" in axes) == 2


def test_a_cancelled_run_still_tags_what_it_wrote():
    controller = PipelineController()
    written: List[str] = []
    tagged: List[str] = []

    def _on_result(r, _ai):
        written.append(r.title)
        if len(written) == 3:
            controller.request_cancel()

    _tag_run(12, controller=controller, on_result=_on_result, on_tags=lambda r: tagged.append(r.title))
    assert 0 < len(written) < 12
    assert sorted(tagged) == sorted(written)


def test_a_cayenne_restore_is_never_queued_for_tags():
    GlobalRateLimiter().reset()
    tagger = _FakeTagger({"Cuisine": ["Italian"]})
    pipeline = RecipePipeline(client=MagicMock(), controller=PipelineController(),
                              category_source=_NestedCategorySource(), categorize_fn=tagger)
    restored = _make_ingest_response("Restored")
    restored.grid_categories = {"Cuisine": ["Thai"]}
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_CAYENNE, pre_parsed=restored,
                  pre_parsed_embedding=FAKE_EMBEDDING)
    with patch(_PATCH_ASSEMBLE, return_value=restored):
        results = pipeline.run([chunk], base_language="en")
    assert tagger.calls == []
    assert results[0].grid_categories == {"Cuisine": ["Thai"]}


def test_no_axes_means_no_tag_calls():
    class _NoAxes(_NestedCategorySource):
        def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
            return {}
    results, tagger = _tag_run(3, source=_NoAxes())
    assert tagger.calls == []
    assert all(r.grid_categories == {} for r in results)


def test_a_recipe_on_result_declines_is_not_tagged():
    tagged: List[str] = []
    _, tagger = _tag_run(3, on_result=lambda r, _ai: False if r.title == "recipe 1" else None,
                         on_tags=lambda r: tagged.append(r.title))
    assert tagged == ["recipe 0", "recipe 2"]
    assert all("recipe 1" not in titles for titles, _a, _p in tagger.calls)


# --- Cayenne restore (plan B task 3) -----------------------------------------


def _restore_chunk(**over) -> Chunk:
    from recipeparser.models import CayenneRecipe

    fields = dict(
        title="grandma's best scones",
        base_servings=6,
        structured_ingredients=_make_refinement().structured_ingredients,
        tokenized_directions=_make_refinement().tokenized_directions,
    )
    fields.update(over)
    return Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=CayenneRecipe(**fields),
        pre_parsed_embedding=FAKE_EMBEDDING,
    )


def test_restore_keeps_title_and_uom():
    chunk = _restore_chunk(source_uom_system_detected="UK", source_uom_system_evidence="caster sugar")
    result = _make_pipeline()._process_chunk(chunk, ["ASSEMBLE"], "en").results[0]
    assert result.title == "grandma's best scones"
    assert result.source_uom_system_detected == "UK"
    assert result.source_uom_system_evidence == "caster sugar"


@pytest.mark.parametrize("stages", [["ASSEMBLE"], ["EMBED", "ASSEMBLE"]], ids=["with embedding", "without"])
@pytest.mark.parametrize("stated", [["dish", "component"], [], None])
def test_restore_carries_the_archives_roles(stages, stated):
    chunk = _restore_chunk(roles=stated)
    if "EMBED" in stages:
        chunk.pre_parsed_embedding = None
    with patch("recipeparser.core.pipeline.embed", return_value=FAKE_EMBEDDING):
        result = _make_pipeline()._process_chunk(chunk, stages, "en").results[0]
    assert result.roles == stated


def test_restore_keeps_title_on_the_embed_path_too():
    chunk = _restore_chunk(source_uom_system_detected="UK")
    chunk.pre_parsed_embedding = None
    with patch("recipeparser.core.pipeline.embed", return_value=FAKE_EMBEDDING):
        result = _make_pipeline()._process_chunk(chunk, ["EMBED", "ASSEMBLE"], "en").results[0]
    assert result.title == "grandma's best scones"
    assert result.source_uom_system_detected == "UK"


def test_restore_carries_restore_fields_and_spans():
    chunk = _restore_chunk(
        is_favourite=True, source_uom_system="UK", image_source="generated", stale=True,
        servings_min=10, servings_max=12, servings_note="cakes", base_servings=10,
        prep_min_minutes=30, prep_max_minutes=45, prep_note="overnight",
    )
    r = _make_pipeline()._process_chunk(chunk, ["ASSEMBLE"], "en").results[0]
    assert (r.is_favourite, r.source_uom_system, r.image_source, r.stale) == (True, "UK", "generated", True)
    assert (r.servings_min, r.servings_max, r.servings_note, r.base_servings) == (10, 12, "cakes", 10)
    assert (r.prep_min_minutes, r.prep_max_minutes, r.prep_note) == (30, 45, "overnight")

_NINE_INCH = [{"id": "pan_01", "raw": "one 9-inch pan", "family": "round-cake", "dims_mm": {"d": 229}}]


def test_restore_carries_servings_source():
    chunk = _restore_chunk(servings_min=1, servings_max=1, servings_note="9-inch pan", base_servings=12,
                           servings_source="tin")
    r = _make_pipeline()._process_chunk(chunk, ["ASSEMBLE"], "en").results[0]
    assert (r.base_servings, r.servings_source) == (12, "tin")


def test_restore_carries_a_null_servings_source_as_null():
    chunk = _restore_chunk(servings_min=1, servings_max=1, servings_note="9-inch pan", base_servings=1,
                           servings_source=None, pans=_NINE_INCH, bake_type="butter-cake")
    r = _make_pipeline()._process_chunk(chunk, ["ASSEMBLE"], "en").results[0]
    assert (r.base_servings, r.servings_source) == (1, None)


def test_restore_without_servings_source_uses_the_tin_table():
    from recipeparser.core.tin_servings import estimate_from_tins
    from recipeparser.models import RecipePan

    chunk = _restore_chunk(servings_min=None, servings_max=None, servings_note="one 9-inch pan", base_servings=1,
                           pans=_NINE_INCH, bake_type="butter-cake")
    r = _make_pipeline()._process_chunk(chunk, ["ASSEMBLE"], "en").results[0]
    want = estimate_from_tins([RecipePan.model_validate(p) for p in _NINE_INCH], "butter-cake")
    assert want is not None and want > 1
    assert (r.base_servings, r.servings_source) == (want, "tin")
    assert (r.servings_min, r.servings_note) == (None, "one 9-inch pan")


def test_restore_without_servings_source_never_asks_the_model():
    chunk = _restore_chunk(servings_min=10, servings_max=12, servings_note="as a starter", base_servings=8)
    chunk.pre_parsed_embedding = None
    pipeline = _make_pipeline()
    with patch("recipeparser.core.pipeline.embed", return_value=FAKE_EMBEDDING):
        r = pipeline._process_chunk(chunk, ["EMBED", "ASSEMBLE"], "en").results[0]
    assert (r.base_servings, r.servings_source) == (8, None)
    assert pipeline._client.mock_calls == []


# --- Cayenne restore pictures (plan B task 5) --------------------------------

_OLD_BUCKET_URL = "https://old.supabase.co/storage/v1/object/public/recipe-images/abc.jpg?v=1"


def _restore_pipeline(client, store):
    from recipeparser.io.writers.picture_copy import BucketPictures

    GlobalRateLimiter().reset()
    return RecipePipeline(
        client=MagicMock(), controller=PipelineController(), category_source=_FakeCategorySource(),
        rpm=9999, image_store=store, picture_source=BucketPictures("https://old.supabase.co", client),
        categorize_fn=lambda rows, axes, client, parents=None, limiter=None: {},
    )


def _picture_client(data=b"picbytes", error=None):
    client = MagicMock()
    bucket = client.storage.from_.return_value
    if error:
        bucket.download.side_effect = error
    else:
        bucket.download.return_value = data
    return client


def test_restore_without_photo_data_copies_bucket_picture():
    store = _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    skipped: list = []
    results = _restore_pipeline(_picture_client(), store).run([chunk], on_skip=skipped.append, base_language="en")
    assert store.calls == [b"picbytes"]
    assert results[0].image_url == "https://example.test/stored.jpg"
    assert skipped == []


def test_restore_picture_copy_failure_drops_old_url(caplog):
    import logging

    store = _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL, image_source="generated")
    skipped: list = []
    with caplog.at_level(logging.WARNING):
        results = _restore_pipeline(_picture_client(error=RuntimeError("gone")), store).run(
            [chunk], on_skip=skipped.append, base_language="en")
    assert len(results) == 1
    assert results[0].image_url is None
    assert results[0].image_source is None
    assert skipped == []
    assert store.calls == []
    assert any(r.levelno == logging.WARNING for r in caplog.records)


@pytest.mark.parametrize("client_kwargs, reason_word", [
    ({"error": RuntimeError("bucket gone")}, "bucket gone"),
    ({"data": b""}, "empty"),
])
def test_a_failed_bucket_download_counts_as_a_lost_picture(client_kwargs, reason_word):
    # download_bucket_picture used to turn a failed download into None, the same as
    # "no picture", so the job's refused-link count never saw it (architecture
    # review 2026-11-25). It now raises, and the restore reports the loss.
    store = _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    lost: List[tuple] = []
    results = _restore_pipeline(_picture_client(**client_kwargs), store).run(
        [chunk], on_picture_lost=lost.append, base_language="en")
    assert len(results) == 1 and results[0].image_url is None
    assert store.calls == []
    assert len(lost) == 1 and reason_word in lost[0].reason
    assert lost[0].code == "not_copied" and lost[0].label == "grandma's best scones"


def test_a_cancel_during_a_bucket_download_stops_the_chunk_and_is_not_a_lost_picture():
    store = _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    lost: List[tuple] = []
    skipped: list = []
    results = _restore_pipeline(_picture_client(error=JobCancelledError()), store).run(
        [chunk], on_skip=lambda *a: skipped.append(a),
        on_picture_lost=lost.append, base_language="en")
    assert results == [] and lost == [] and skipped == []


def test_a_used_up_quota_during_a_bucket_download_stops_the_run_and_is_not_a_lost_picture():
    store = _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    lost: List[tuple] = []
    with pytest.raises(DailyQuotaExhaustedError):
        _restore_pipeline(_picture_client(error=DailyQuotaExhaustedError()), store).run(
            [chunk], on_picture_lost=lost.append, base_language="en")
    assert lost == []


@pytest.mark.parametrize("client_kwargs, broken_store, code", [
    ({"error": RuntimeError("bucket gone")}, False, "not_copied"),
    ({}, True, "not_stored"),
])
def test_a_restore_tried_twice_reports_its_settled_picture_loss_once(client_kwargs, broken_store, code):
    """The first pass settles the loss and drops the old address; the second must still report it (F-1081).

    EMBED's 503 sends the chunk to the second pass, whose prepare_chunk finds no address left to copy.
    """
    store = _BrokenImageStore() if broken_store else _FakeImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    chunk.pre_parsed_embedding = None  # EMBED + ASSEMBLE
    embeds: List[int] = []

    def embed(**_):
        embeds.append(1)
        if len(embeds) == 1:
            raise _server_503()
        return FAKE_EMBEDDING

    lost: List = []
    with patch(_PATCH_EMBED, side_effect=embed):
        results = _restore_pipeline(_picture_client(**client_kwargs), store).run([chunk], on_picture_lost=lost.append,
            base_language="en")
    assert len(results) == 1 and results[0].image_url is None and len(embeds) == 2
    assert [(n.label, n.code) for n in lost] == [("grandma's best scones", code)]


def test_restore_keeps_a_foreign_image_url():
    store = _FakeImageStore()
    client = _picture_client()
    chunk = _restore_chunk(image_url="https://example.com/p.jpg")
    results = _restore_pipeline(client, store).run([chunk], base_language="en")
    assert results[0].image_url == "https://example.com/p.jpg"
    client.storage.from_.assert_not_called()


def test_restore_with_embedded_bytes_does_not_download():
    store = _FakeImageStore()
    client = _picture_client()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    chunk.image_bytes = b"embedded"
    results = _restore_pipeline(client, store).run([chunk], base_language="en")
    assert store.calls == [b"embedded"]
    client.storage.from_.assert_not_called()
    assert results[0].image_url == "https://example.test/stored.jpg"


_CAPTURED_ASSEMBLE: dict = {}


def _assemble_capturing_all(**kwargs):
    """Stand-in for assemble() that records every keyword it was handed."""
    _CAPTURED_ASSEMBLE.update(kwargs)
    return _make_ingest_response("R")


def _run_full_pipeline(chunk: Chunk) -> dict:
    _CAPTURED_ASSEMBLE.clear()
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=Extraction([
        RecipeExtraction(name="Pie", ingredients=["x"], directions=["y"])
    ], [])) as extract, \
         patch(_PATCH_REFINE, return_value=_make_refinement("Pie")), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         patch(_PATCH_ASSEMBLE, side_effect=_assemble_capturing_all):
        pipeline.run([chunk], base_language="en")
    return {"assemble": dict(_CAPTURED_ASSEMBLE), "plain_text_mode": extract.call_args.kwargs["plain_text_mode"]}


def test_a_mela_chunk_routes_to_the_full_pipeline():
    assert _make_pipeline()._get_stages(Chunk(text="t", input_type=InputType.MELA)) == FULL_PIPELINE


def test_a_mela_chunk_is_extracted_in_plain_text_mode():
    """A Mela entry is recipe text with no page around it, like a legacy Paprika entry."""
    seen = _run_full_pipeline(Chunk(text="Pie\n\nIngredients:\nx\n\nDirections:\ny", input_type=InputType.MELA))
    assert seen["plain_text_mode"] is True


def test_a_full_pipeline_chunks_restore_fields_reach_assemble():
    """Mela import 5.3: an imported Favourite rides RestoreFields to the row's is_favourite."""
    restore = RestoreFields(is_favourite=True)
    seen = _run_full_pipeline(Chunk(text="Pie", input_type=InputType.MELA, restore=restore))
    assert seen["assemble"]["restore"] is restore


def test_a_chunk_without_restore_hands_assemble_none():
    seen = _run_full_pipeline(Chunk(text="Pie", input_type=InputType.URL))
    assert seen["assemble"]["restore"] is None


# ---------------------------------------------------------------------------
# Dropped recipes (RecipeParser #149): one failure must not lose a chunk's
# other recipes, a transient failure gets a second chance, and the summary
# says what was lost.
# ---------------------------------------------------------------------------

def _server_503():
    from google.genai import errors as genai_errors
    return genai_errors.ServerError(503, {"message": "high demand", "status": "UNAVAILABLE"})


def _three_recipes() -> Extraction:
    return Extraction([_named(n, None) for n in ("Pakoras", "Wings", "Bhajis")], [])


def test_one_failed_recipe_costs_only_that_recipe_not_its_chunk():
    """Brian's run lost a whole chunk because one recipe's REFINE failed twice."""
    skips: List[tuple] = []
    calls: Dict[str, int] = {}

    def refine(raw, **_):
        calls[raw.name] = calls.get(raw.name, 0) + 1
        if raw.name == "Wings":
            raise ValueError("refine(): Gemini returned None for recipe 'Wings'.")
        return _make_refinement(raw.name)

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=_three_recipes()), \
         patch(_PATCH_REFINE, side_effect=refine), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([_book_chunk()], on_skip=lambda c, reason, index: skips.append(reason),
            base_language="en")

    assert [r.title for r in results] == ["Pakoras", "Bhajis"]
    assert calls["Wings"] == 2, "a failed recipe is tried once more before it is given up"
    assert skips == ["Wings: ValueError: refine(): Gemini returned None for recipe 'Wings'."]


def test_a_recipe_that_fails_once_is_kept_on_its_second_try_in_source_order():
    calls: Dict[str, int] = {}

    def refine(raw, **_):
        calls[raw.name] = calls.get(raw.name, 0) + 1
        if raw.name == "Pakoras" and calls[raw.name] == 1:
            raise _server_503()
        return _make_refinement(raw.name)

    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, return_value=_three_recipes()), \
         patch(_PATCH_REFINE, side_effect=refine), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([_book_chunk()], base_language="en")

    assert [r.title for r in results] == ["Pakoras", "Wings", "Bhajis"]


def test_a_chunk_lost_to_a_503_is_tried_again_after_the_others():
    """Two of Brian's chunks were lost when EXTRACT was still getting 503s after its retries."""
    first = Chunk(text="first", input_type=InputType.EPUB)
    second = Chunk(text="second", input_type=InputType.EPUB)
    order: List[str] = []

    def extract(chunk_text, **_):
        order.append(chunk_text)
        if chunk_text == "first" and order.count("first") == 1:
            raise _server_503()
        return Extraction([_named(chunk_text.title(), None)], [])

    skips: List[tuple] = []
    progress: List[tuple] = []
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, side_effect=extract), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run(
            [first, second],
            on_skip=lambda c, reason, index: skips.append(reason),
            on_progress=lambda stage, done, total: progress.append((done, total)), base_language="en",
        )

    assert sorted(r.title for r in results) == ["First", "Second"]
    assert order[-1] == "first", "the retry waits until the other chunks are done"
    assert skips == []
    assert progress[-1] == (2, 2), "a retried chunk counts once"


def test_a_chunk_that_fails_its_second_try_too_is_reported_once():
    chunk = Chunk(text="only", input_type=InputType.EPUB)
    skips: List[tuple] = []
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, side_effect=_server_503()) as extract:
        results = pipeline.run([chunk], on_skip=lambda c, reason, index: skips.append((reason, index)),
            base_language="en")

    assert results == []
    assert extract.call_count == 2
    assert len(skips) == 1 and "503" in skips[0][0] and skips[0][1] == 0


def test_a_chunk_that_fails_for_another_reason_is_not_tried_again():
    """Only a transient or rate-limit failure is worth a second pass; a broken key is not."""
    chunk = Chunk(text="only", input_type=InputType.EPUB)
    pipeline = _make_pipeline()
    with patch(_PATCH_EXTRACT, side_effect=ValueError("bad key")) as extract:
        assert pipeline.run([chunk], base_language="en") == []
    assert extract.call_count == 1


def test_the_summary_counts_the_chunks_that_failed(caplog):
    """The log said "23/23 chunks succeeded" for a run that lost four."""
    good = Chunk(text="good", input_type=InputType.EPUB)
    bad = Chunk(text="bad", input_type=InputType.EPUB)

    def extract(chunk_text, **_):
        if chunk_text == "bad":
            raise ValueError("broken")
        return Extraction([_named("Good", None)], [])

    pipeline = _make_pipeline()
    with caplog.at_level("INFO", logger="recipeparser.core.pipeline"), \
         patch(_PATCH_EXTRACT, side_effect=extract), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([good, bad], base_language="en")

    summary = [r.getMessage() for r in caplog.records if "finished" in r.getMessage()][-1]
    assert "1/2 chunks succeeded" in summary
    assert "1 failed" in summary


# ---------------------------------------------------------------------------
# A used-up daily quota stops the run (#161): no recipe retry, no second pass,
# and what was finished before it is kept.
# ---------------------------------------------------------------------------

def _one_at_a_time() -> RecipePipeline:
    GlobalRateLimiter().reset()
    return RecipePipeline(
        client=MagicMock(), controller=PipelineController(), category_source=_FakeCategorySource(),
        concurrency=1, rpm=9999,
        categorize_fn=lambda rows, axes, client, parents=None, limiter=None: {},
    )


def test_a_used_up_daily_quota_stops_the_run_and_keeps_what_was_done():
    from recipeparser.exceptions import DailyQuotaExhaustedError

    chunks = [Chunk(text=t, input_type=InputType.EPUB) for t in ("first", "quota", "third")]
    seen: List[str] = []
    extracted: List[str] = []

    def extract(chunk_text, **_):
        extracted.append(chunk_text)
        if chunk_text == "quota":
            raise DailyQuotaExhaustedError(17040.0)
        return Extraction([_named(chunk_text.title(), None)], [])

    pipeline = _one_at_a_time()
    with patch(_PATCH_EXTRACT, side_effect=extract), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         pytest.raises(DailyQuotaExhaustedError):
        pipeline.run(chunks, on_result=lambda r, _ai: seen.append(r.title), base_language="en")

    assert seen == ["First"], "the recipe finished before the quota ran out reached on_result"
    assert extracted.count("quota") == 1, "no second pass for a quota that resets in hours"
    assert "third" not in extracted, "the run stops: every later call would fail the same way"


def test_a_daily_quota_inside_refine_is_not_retried_as_a_recipe_failure():
    from recipeparser.exceptions import DailyQuotaExhaustedError

    refine_calls: List[str] = []

    def refine(raw, **_):
        refine_calls.append(raw.name)
        raise DailyQuotaExhaustedError(600.0)

    pipeline = _one_at_a_time()
    with patch(_PATCH_EXTRACT, return_value=_three_recipes()), \
         patch(_PATCH_REFINE, side_effect=refine), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         pytest.raises(DailyQuotaExhaustedError):
        pipeline.run([_book_chunk()], base_language="en")

    assert refine_calls == ["Pakoras"]


# --- Fail loud: no silent successes (architecture review 2026-11-25) ---------


class _UnloadableCategorySource(CategorySource):
    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        from recipeparser.exceptions import CategoryLoadError

        raise CategoryLoadError("Your categories could not be loaded.")

    def load_category_ids(self, user_id: str = "") -> Dict[str, str]:
        return {}


def test_categories_that_cannot_load_fail_the_run_before_any_chunk():
    """An import must never run untagged and finish as a success."""
    from recipeparser.exceptions import CategoryLoadError

    GlobalRateLimiter().reset()
    controller = PipelineController()
    pipeline = RecipePipeline(
        client=MagicMock(), controller=controller, category_source=_UnloadableCategorySource(), rpm=9999,
        categorize_fn=lambda rows, axes, client, parents=None, limiter=None: {},
    )
    seen: List[IngestResponse] = []
    with patch(_PATCH_EXTRACT) as extract, pytest.raises(CategoryLoadError):
        pipeline.run([_book_chunk()], on_result=lambda r, _ai: seen.append(r), base_language="en")
    extract.assert_not_called()
    assert seen == []


@pytest.mark.parametrize("embedding", [FAKE_EMBEDDING, None])
def test_a_restore_chunk_without_pre_parsed_is_reported_as_a_skip(embedding):
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_CAYENNE, label="Scones", pre_parsed_embedding=embedding)
    skipped: List[tuple] = []
    results = _make_pipeline().run([chunk], on_skip=lambda c, reason, i: skipped.append((c.label, reason, i)),
        base_language="en")
    assert results == []
    assert len(skipped) == 1
    label, reason, index = skipped[0]
    assert (label, index) == ("Scones", 0)
    assert reason


class _BrokenImageStore(ImageStore):
    """Storage is down: put() raises, as the port says it must for a real failure."""

    def __init__(self) -> None:
        self.calls: List[bytes] = []

    def put(self, image_bytes: bytes, recipe_id: str, content_type: str = "image/jpeg") -> Optional[str]:
        from recipeparser.exceptions import ImageStoreError

        self.calls.append(image_bytes)
        raise ImageStoreError("storage is down")


def test_a_storage_failure_keeps_the_recipe_and_reports_the_lost_picture():
    store = _BrokenImageStore()
    chunk = Chunk(
        text="", input_type=InputType.PAPRIKA_CAYENNE, label="R",
        pre_parsed=_make_ingest_response("R"), pre_parsed_embedding=FAKE_EMBEDDING,
        image_bytes=b"bytes",
    )
    lost: List[tuple] = []
    skipped: list = []
    with patch(_PATCH_ASSEMBLE, side_effect=_assemble_reflecting_image_url):
        results = _make_pipeline(image_store=store).run(
            [chunk],
            on_skip=lambda *a: skipped.append(a),
            on_picture_lost=lost.append, base_language="en",
        )
    assert store.calls == [b"bytes"]
    assert len(results) == 1 and results[0].image_url is None
    assert skipped == [], "the recipe was kept: a lost picture is not a skipped section"
    assert len(lost) == 1
    assert lost[0].label == "R" and lost[0].code == "not_stored" and "storage is down" in lost[0].reason


def test_a_storage_failure_for_a_book_photo_keeps_the_recipe_and_reports_it():
    store = _BrokenImageStore()
    lost: List[tuple] = []
    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("A", "a.jpg")], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([_book_chunk()], on_picture_lost=lost.append, base_language="en")
    assert [r.title for r in results] == ["A"]
    assert results[0].image_url is None
    assert [(n.label, n.code) for n in lost] == [("A", "not_stored")] and "storage is down" in lost[0].reason


def test_a_storage_failure_for_a_restore_bucket_picture_drops_it_and_reports_it():
    store = _BrokenImageStore()
    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    lost: List[tuple] = []
    results = _restore_pipeline(_picture_client(), store).run(
        [chunk], on_picture_lost=lost.append, base_language="en")
    assert len(results) == 1 and results[0].image_url is None
    assert len(lost) == 1 and lost[0].code == "not_stored" and "storage is down" in lost[0].reason


def test_only_the_kept_attempt_of_a_recipe_reports_its_lost_picture():
    """A recipe tried twice reports the loss of the attempt whose result was kept (Cayenne F-1081).

    The first attempt loses its picture and then fails in ASSEMBLE; its note goes with it.
    """
    store = _BrokenImageStore()
    lost: List = []
    assembled: List[int] = []

    def assemble(**kw):
        assembled.append(1)
        if len(assembled) == 1:
            raise ValueError("assemble slipped")
        return _assemble_reflecting_image_url(**kw)

    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("A", "a.jpg")], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         patch(_PATCH_ASSEMBLE, side_effect=assemble):
        results = pipeline.run([_book_chunk()], on_picture_lost=lost.append, base_language="en")
    assert len(results) == 1 and len(assembled) == 2
    assert store.calls == [b"A-bytes", b"A-bytes"], "both attempts tried to store the picture"
    assert [(n.label, n.code) for n in lost] == [("A", "not_stored")], "one loss, the kept attempt's"


def test_a_chunk_tried_twice_reports_only_the_second_passes_chunk_picture_loss():
    """The second pass prepares the chunk again; the failed first pass's note goes with it (F-1081)."""
    store = _BrokenImageStore()
    chunk = Chunk(text="only", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=b"jpeg")
    calls: List[int] = []

    def extract(chunk_text, **_):
        calls.append(1)
        if len(calls) == 1:
            raise _server_503()
        return Extraction([_named("R", None)], [])

    lost: List = []
    pipeline = _make_pipeline(image_store=store)
    with patch(_PATCH_EXTRACT, side_effect=extract), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([chunk], on_picture_lost=lost.append, base_language="en")
    assert len(results) == 1 and len(calls) == 2
    assert [(n.label, n.code) for n in lost] == [("R", "not_stored")]


def _run_two_lost_book_pictures(on_result) -> List:
    """A book chunk of A and B, each losing its named picture to a broken store."""
    lost: List = []
    pipeline = _make_pipeline(image_store=_BrokenImageStore())
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("A", "a.jpg"), _named("B", "b.png")], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([_book_chunk()], on_result=on_result, on_picture_lost=lost.append, base_language="en")
    return lost


def test_a_recipe_not_written_reports_no_lost_picture():
    """G4 (Cayenne F-1081): a lost picture is news only for a recipe that was written."""
    lost = _run_two_lost_book_pictures(lambda r, _ai: False if r.title == "A" else None)
    assert [(n.label, n.code) for n in lost] == [("B", "not_stored")]


def test_a_recipe_whose_write_raised_reports_no_lost_picture():
    def on_result(r, _ai):
        if r.title == "A":
            raise RuntimeError("write blew up")

    lost = _run_two_lost_book_pictures(on_result)
    assert [(n.label, n.code) for n in lost] == [("B", "not_stored")]


def _run_chunk_picture_loss(on_result) -> List:
    """A Paprika chunk whose own picture the store refuses, extracted as two recipes."""
    chunk = Chunk(text="two", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=b"jpeg")
    lost: List = []
    pipeline = _make_pipeline(image_store=_BrokenImageStore())
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("R1", None), _named("R2", None)], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        pipeline.run([chunk], on_result=on_result, on_picture_lost=lost.append, base_language="en")
    return lost


def test_a_chunk_loss_is_not_reported_when_no_recipe_of_it_was_written():
    assert _run_chunk_picture_loss(lambda r, _ai: False) == []


def test_a_chunk_loss_is_reported_once_when_one_recipe_of_it_was_written():
    lost = _run_chunk_picture_loss(lambda r, _ai: None if r.title == "R2" else False)
    assert [(n.label, n.code) for n in lost] == [("R", "not_stored")]


def test_a_chunk_loss_is_reported_once_when_every_recipe_of_it_was_written():
    lost = _run_chunk_picture_loss(lambda r, _ai: None)
    assert [(n.label, n.code) for n in lost] == [("R", "not_stored")]


def test_a_result_without_aligned_losses_reports_none_and_does_not_fail():
    """A ChunkResult built without ``losses`` (an older fixture's shape) is safe to walk."""
    lost: List = []
    written: List[str] = []
    pipeline = _make_pipeline()
    with patch.object(RecipePipeline, "_process_chunk",
                      return_value=ChunkResult(
                          [_make_ingest_response("A"), _make_ingest_response("B")], [], losses=[[], []])):
        results = pipeline.run([Chunk(text="t", input_type=InputType.URL)],
                               on_result=lambda r, _ai: written.append(r.title), on_picture_lost=lost.append,
                                   base_language="en")
    assert len(results) == 2 and written == ["A", "B"] and lost == []


def test_a_recipe_keeper_chunk_routes_to_the_full_pipeline():
    assert _make_pipeline()._get_stages(Chunk(text="t", input_type=InputType.RECIPE_KEEPER)) == FULL_PIPELINE


def test_a_recipe_keeper_chunk_is_extracted_in_plain_text_mode():
    """A Recipe Keeper recipe is recipe text with no page around it, like a Mela entry."""
    seen = _run_full_pipeline(
        Chunk(text="Pie\n\nIngredients:\nx\n\nDirections:\ny", input_type=InputType.RECIPE_KEEPER)
    )
    assert seen["plain_text_mode"] is True


class _RoleSource(_NestedCategorySource):
    """An account with a Meal axis, kept from components, and both Role rows."""

    def __init__(self, axes: Optional[Dict[str, List[str]]] = None, role_ids: bool = True,
                 keys: Tuple[str, ...] = ("role.dish", "role.component")) -> None:
        super().__init__()
        self.axes = {"Meal": ["Dinner"], "Cuisine": ["Thai"]} if axes is None else axes
        self.role_ids = role_ids
        self.keys = keys

    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        return dict(self.axes)

    def load_component_skip(self, user_id: str = ""):
        return {"Meal"}

    def load_role_ids(self, user_id: str = "") -> Dict[str, str]:
        return {key: f"id-{key}" for key in self.keys} if self.role_ids else {}


def _role_run(client, *, source: Optional[_RoleSource] = None, log: Optional[List[str]] = None):
    """One recipe, "Crust", through the pipeline with the Decisions client faked."""
    GlobalRateLimiter().reset()
    tagger = _FakeTagger({"Meal": ["Dinner"], "Cuisine": ["Thai"]})

    def categorize(rows, axes, c, parents=None, limiter=None):
        if log is not None:
            log.append(next(iter(axes)))
        return tagger(rows, axes, c, parents=parents, limiter=limiter)

    pipeline = RecipePipeline(client=MagicMock(), controller=PipelineController(),
                              category_source=source or _RoleSource(), rpm=9999, categorize_fn=categorize,
                              concurrency=1, decisions_client=client)
    written: List[str] = []
    tagged: List[IngestResponse] = []
    failures: list = []
    with patch(_PATCH_EXTRACT, return_value=Extraction([_named("Crust", None)], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = pipeline.run([Chunk(text="Crust", input_type=InputType.URL)], base_language="en",
                               on_result=lambda r, _ai: written.append(r.title), on_tags=tagged.append,
                               on_tag_failed=failures.append)
    return results, written, tagged, failures


def test_roles_are_judged_before_the_axes_and_a_component_is_not_asked_for_meal():
    log: List[str] = []
    results, _written, tagged, failures = _role_run(
        RoleDecisions({"Crust": ["component"]}, log=log), log=log
    )
    assert log == ["judge", "Cuisine"]
    assert results[0].roles == ["component"] and tagged == results and failures == []
    assert results[0].grid_categories == {"Cuisine": ["Thai"]}


def test_a_recipe_that_is_both_is_asked_for_meal():
    results, *_ = _role_run(RoleDecisions({"Crust": ["dish", "component"]}))
    assert results[0].roles == ["dish", "component"]
    assert results[0].grid_categories == {"Meal": ["Dinner"], "Cuisine": ["Thai"]}


def test_a_failed_judge_costs_only_the_roles():
    client = RoleDecisions(errors=[RuntimeError("down"), RuntimeError("down")])
    results, written, tagged, failures = _role_run(client)
    assert written == ["Crust"] and tagged == results
    assert results[0].roles is None
    assert results[0].grid_categories == {"Meal": ["Dinner"], "Cuisine": ["Thai"]}
    assert failures == [TagFailure("Used as", ["Crust"], "RuntimeError")]


def test_an_account_with_no_axes_still_gets_roles():
    log: List[str] = []
    results, _written, tagged, _failures = _role_run(
        RoleDecisions(log=log), source=_RoleSource(axes={}), log=log
    )
    assert log == ["judge"]
    assert tagged == results and results[0].roles == ["dish"]


@pytest.mark.parametrize("client,source", [
    (None, _RoleSource()), (RoleDecisions(), _RoleSource(role_ids=False)),
], ids=["no client", "no role rows"])
def test_without_a_client_or_the_role_rows_nothing_is_judged(client, source):
    results, *_ = _role_run(client, source=source)
    assert results[0].roles is None and results[0].grid_categories["Cuisine"] == ["Thai"]
    assert client is None or client.calls == 0


def test_the_judge_takes_a_rate_limiter_slot_like_any_call():
    def slots(client) -> int:
        with patch.object(GlobalRateLimiter, "wait_then_record_start") as slot:
            _role_run(client)
        return slot.call_count

    assert slots(RoleDecisions()) == slots(None) + 1


def test_a_quota_stop_in_the_judge_stops_the_run():
    with pytest.raises(DailyQuotaExhaustedError):
        _role_run(RoleDecisions(errors=[DailyQuotaExhaustedError(3600)]))


@pytest.mark.parametrize("present", ["role.dish", "role.component"])
def test_with_one_role_row_nothing_is_judged_and_the_log_says_which_is_missing(present, caplog):
    client = RoleDecisions()
    results, *_ = _role_run(client, source=_RoleSource(keys=(present,)))
    assert client.calls == 0 and results[0].roles is None
    (missing,) = {"role.dish", "role.component"} - {present}
    (warning,) = [r for r in caplog.records if r.levelname == "WARNING" and "role." in r.getMessage()]
    assert missing in warning.getMessage() and "Crust" not in warning.getMessage()


def test_a_cayenne_restore_is_never_judged():
    # Its archive states its roles; a restore asks no model.
    client = RoleDecisions()
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(client=MagicMock(), controller=PipelineController(),
                              category_source=_RoleSource(), rpm=9999, decisions_client=client)
    results = pipeline.run([_restore_chunk()], base_language="en")
    assert len(results) == 1 and results[0].roles is None
    assert client.calls == 0


class _RunLog:
    """What one run handed to its callbacks."""

    def __init__(self) -> None:
        self.written: List[str] = []
        self.tagged: List[IngestResponse] = []
        self.failures: List[TagFailure] = []
        self.skipped: List[str] = []


def _role_runs(client, counts: Tuple[int, ...], controller: Optional[PipelineController] = None) -> List[_RunLog]:
    """One pipeline run per count, each over that many one-recipe chunks: TAG flushes every five."""
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(client=MagicMock(), controller=controller or PipelineController(),
                              category_source=_RoleSource(), rpm=9999, concurrency=1, decisions_client=client,
                              categorize_fn=_FakeTagger({"Meal": ["Dinner"], "Cuisine": ["Thai"]}))
    logs: List[_RunLog] = []
    # The limiter is one per process, and its 60 a minute would make a run this long really wait.
    with patch.object(GlobalRateLimiter, "wait_then_record_start"), \
         patch(_PATCH_EXTRACT, side_effect=lambda chunk_text, **_: Extraction([_named(chunk_text, None)], [])), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        for count in counts:
            run = _RunLog()
            logs.append(run)
            pipeline.run([Chunk(text=f"r{i:02}", input_type=InputType.URL) for i in range(count)], base_language="en",
                         on_result=lambda r, _ai, run=run: run.written.append(r.title), on_tags=run.tagged.append,
                         on_tag_failed=run.failures.append,
                         on_skip=lambda _c, reason, _i, run=run: run.skipped.append(reason))
    return logs


def _hung(times: int) -> List[Optional[BaseException]]:
    return [httpx.ReadTimeout("hung") for _ in range(times)]


def test_a_judge_that_keeps_failing_is_asked_no_more_in_that_run(caplog):
    client = RoleDecisions(errors=_hung(1000))
    (run,) = _role_runs(client, (30,))
    titles = [f"r{i:02}" for i in range(30)]
    assert client.calls == 6  # three groups, two tries each; six flushes
    assert sorted(run.written) == titles and run.skipped == []
    assert sorted(r.title for r in run.tagged) == titles
    assert all(r.roles is None and r.grid_categories["Cuisine"] == ["Thai"] for r in run.tagged)
    assert sorted(t for f in run.failures for t in f.titles) == titles
    assert {f.axis for f in run.failures} == {"Used as"}
    assert [f.reason for f in run.failures] == ["ReadTimeout"] * 3 + [JUDGING_STOPPED] * 3
    assert len([r for r in caplog.records if "no more recipes are judged" in r.getMessage()]) == 1


def test_an_answered_group_starts_the_count_again():
    client = RoleDecisions(errors=[*_hung(4), None, *_hung(4), None])
    (run,) = _role_runs(client, (30,))
    assert client.calls == 10
    assert [f.reason for f in run.failures] == ["ReadTimeout"] * 4
    assert len([r for r in run.tagged if r.roles == ["dish"]]) == 10


def test_a_second_run_judges_again():
    client = RoleDecisions(errors=_hung(6))
    first, second = _role_runs(client, (20, 5))
    assert [f.reason for f in first.failures] == ["ReadTimeout"] * 3 + [JUDGING_STOPPED]
    assert client.calls == 7 and second.failures == []
    assert [r.roles for r in second.tagged] == [["dish"]] * 5


def test_each_request_to_the_judge_is_a_sign_of_life():
    now = [0.0]
    signal = job_signal.JobSignal(clock=lambda: now[0])
    idle: List[float] = []

    class _Hangs(RoleDecisions):
        def create(self, **kwargs):
            idle.append(signal.idle_seconds())
            now[0] += 30  # the request's timeout passes
            return super().create(**kwargs)

    with job_signal.active(signal):
        _role_runs(_Hangs(errors=_hung(100)), (15,))
    assert idle == [0.0] * 6


def test_a_status_write_that_fails_costs_no_recipe_its_tags_and_writes_none_twice():
    def stage(name: str) -> None:
        if name == "CATEGORIZING":
            raise RuntimeError("429 quota")  # read as a busy Gemini, it would give the chunk a second pass

    (run,) = _role_runs(RoleDecisions(), (7,), PipelineController(on_stage_change=stage))
    titles = [f"r{i:02}" for i in range(7)]
    assert sorted(run.written) == titles and sorted(r.title for r in run.tagged) == titles
    assert all(r.roles == ["dish"] and r.grid_categories["Cuisine"] == ["Thai"] for r in run.tagged)
    assert run.skipped == [] and run.failures == []


@pytest.mark.parametrize("stop", [DailyQuotaExhaustedError(3600), JobCancelledError("cancelled")])
def test_a_stop_raised_by_the_status_write_still_stops_the_run(stop):
    def stage(name: str) -> None:
        if name == "CATEGORIZING":
            raise stop

    with pytest.raises(type(stop)):
        _role_runs(RoleDecisions(), (1,), PipelineController(on_stage_change=stage))


# ---------------------------------------------------------------------------
# A page's video (video links design R7, R8)
# ---------------------------------------------------------------------------

_WATCH = "https://www.youtube.com/watch?v=TZaWrYq2IAI"


def _video_meta(recipe_name: Optional[str]) -> SourceMeta:
    return SourceMeta(prep_time="5 min", video=StatedVideo(_WATCH, "Stew"), recipe_name=recipe_name)


def test_one_recipe_keeps_the_meta_whatever_its_name():
    meta = _video_meta("Beef Stew")
    assert _meta_for(meta, "Cornbread", 1) is meta
    assert _meta_for(None, "Cornbread", 2) is None


def test_of_several_recipes_the_one_named_as_the_pages_keeps_the_video():
    meta = _video_meta("Beef Stew")
    assert _meta_for(meta, "  BEEF  stew ", 2) == meta


@pytest.mark.parametrize("recipe_name,title", [("Beef Stew", "Cornbread"), (None, "Cornbread")])
def test_of_several_recipes_another_loses_only_the_video(recipe_name, title):
    meta = _video_meta(recipe_name)
    kept = _meta_for(meta, title, 2)
    assert kept is not None
    assert (kept.video, kept.prep_time) == (None, "5 min")
    assert meta.video is not None  # the chunk's own is shared by every recipe: it is not changed


@pytest.mark.parametrize("source,kept", [(_WATCH, True), ("https://example.com/stew", False), (None, False)])
def test_every_recipe_taken_from_a_video_keeps_that_video(source, kept):
    meta = _meta_for(_video_meta(None), "Cornbread", 2, source)
    assert meta is not None and (meta.video is not None) is kept


def _videos_of(extraction: Extraction) -> Dict[str, Optional[str]]:
    chunk = Chunk(text="the page", input_type=InputType.URL, meta=_video_meta("Beef Stew"))
    with patch(_PATCH_EXTRACT, return_value=extraction), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_kwargs: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = _make_pipeline().run([chunk], base_language="en")
    return {r.title: r.video_url for r in results}


def _extracted(name: str) -> RecipeExtraction:
    return RecipeExtraction(name=name, ingredients=["x"], directions=["y"])


def test_one_pages_video_goes_to_one_of_its_recipes():
    assert _videos_of(Extraction([_extracted("Beef Stew"), _extracted("Cornbread")], [])) == {
        "Beef Stew": _WATCH, "Cornbread": None}


@pytest.mark.parametrize("extraction", [
    Extraction([_extracted("Cornbread")], ["Beef Stew"]),
    Extraction([_extracted("Cornbread")], [], ("Beef Stew",)),
    Extraction([_extracted("Cornbread"), RecipeExtraction(name="Beef Stew", ingredients=[], directions=[])], []),
], ids=["rewritten", "translated", "empty"])
def test_a_dropped_recipe_still_counts_against_the_video(extraction):
    assert _videos_of(extraction) == {"Cornbread": None}


# ---------------------------------------------------------------------------
# Test: a chunk whose recipes the read already took (Chunk.carried)
# ---------------------------------------------------------------------------


def _carried_chunk() -> Chunk:
    """A page that held two recipes, read already: one kept, the page's own (with its video) dropped."""
    return Chunk(
        text="the page", input_type=InputType.URL, meta=_video_meta("Pie"),
        carried=ChunkRecipes([_named("Lentil Soup", None)], ["Pie: dropped"], 2),
    )


def _run_carried(chunk: Chunk, refine) -> Tuple[List[IngestResponse], List[str], List[str]]:
    """The recipes, skip reasons and announced stages of one run that may not call EXTRACT."""
    skips: List[str] = []
    controller = PipelineController()
    with patch(_PATCH_EXTRACT, side_effect=AssertionError("extracted again")), \
         patch(_PATCH_REFINE, side_effect=refine), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING), \
         patch.object(controller, "notify_stage_change") as notify:
        results = _make_pipeline(controller).run(
            [chunk], on_skip=lambda c, reason, index: skips.append(reason), base_language="en")
    return results, skips, [call.args[0] for call in notify.call_args_list]


def test_a_carried_result_is_used_and_the_text_is_not_extracted_again():
    results, skips, stages = _run_carried(_carried_chunk(), lambda raw, **_: _make_refinement(raw.name))
    assert [r.title for r in results] == ["Lentil Soup"]
    assert skips == ["Pie: dropped"]
    assert stages[:3] == ["EXTRACTING", "REFINING", "EMBEDDING"]
    assert results[0].video_url is None  # the carried count says the page held two


def test_a_carried_result_with_no_recipe_reports_its_reasons_and_writes_nothing():
    """What the read found is final, an empty answer included: it is not a reason to ask again."""
    chunk = Chunk(text="the page", input_type=InputType.URL, carried=ChunkRecipes([], ["Pie: dropped"], 1))
    results, skips, _stages = _run_carried(chunk, AssertionError("nothing to refine"))
    assert (results, skips) == ([], ["Pie: dropped"])


def test_a_second_pass_over_a_carried_chunk_reports_its_skip_reasons_once():
    """The first pass adds the recipe it lost to its own copy of the reasons, never to the carried ones."""
    chunk = _carried_chunk()
    before = copy.deepcopy(chunk.carried)

    results, skips, _stages = _run_carried(chunk, _server_503())
    assert results == []
    assert skips[0] == "Pie: dropped" and len(skips) == 2 and skips[1].startswith("Lentil Soup: ServerError")
    assert chunk.carried == before

    results, skips, _stages = _run_carried(chunk, lambda raw, **_: _make_refinement(raw.name))
    assert [r.title for r in results] == ["Lentil Soup"]
    assert skips == ["Pie: dropped"]
    assert chunk.carried == before


def _video_columns(chunk: Chunk) -> Tuple[Optional[str], Optional[str]]:
    with patch(_PATCH_EXTRACT, return_value=Extraction([_extracted("Stew")], [])), \
         patch(_PATCH_REFINE, return_value=_make_refinement("Stew")), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        (result,) = _make_pipeline().run([chunk], base_language="en")
    row = _recipe_row(result, "u1", "r1")
    return row["video_url"], row["video_title"]


def test_pasted_text_that_holds_a_video_address_sets_no_video():
    jobs = IngestJobs(
        service_client=MagicMock, ai_gate=MagicMock, job_rows=MagicMock(),
        picture_source=lambda: None, food_check_for=lambda _client: MagicMock(), model_client=MagicMock,
    )
    read = jobs.build_read({"text": f"Stew. Watch it: {_WATCH}", "source_url": "https://a.test/stew"}, [])
    _client, [chunk] = asyncio.run(read("en"))
    assert _video_columns(chunk) == (None, None)


def test_another_apps_export_sets_no_video(tmp_path):
    entry = {"name": "Stew", "ingredients": "x", "directions": "y", "notes": f"Watch it: {_WATCH}",
             "source_url": "https://a.test/stew"}
    archive = tmp_path / "export.paprikarecipes"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("stew.paprikarecipe", gzip.compress(json.dumps(entry).encode()))
    [chunk] = PaprikaReader().read(str(archive))
    assert chunk.input_type == InputType.PAPRIKA_LEGACY
    assert _video_columns(chunk) == (None, None)


def test_the_lines_with_an_unreadable_amount_reach_the_result_and_no_dump():
    # #354: the export's summary counts them, and an API response or an archive never carries them.
    found = RecipeList(recipes=[
        RecipeExtraction(name="Rice", ingredients=["1/2 c. rice flour", "1 tsp. salt"], directions=["Cook."]),
        RecipeExtraction(name="Tea", ingredients=["2 c. water"], directions=["Boil."]),
    ])
    with patch("recipeparser.core.stages.extract.extract_recipes", return_value=found), \
         patch(_PATCH_REFINE, side_effect=lambda raw, **_: _make_refinement(raw.name)), \
         patch(_PATCH_EMBED, return_value=FAKE_EMBEDDING):
        results = _make_pipeline().run(
            [Chunk(text="Rice\n¥ c. rice flour\n1 tsp. salt\nTea\n2 c. water\n", input_type=InputType.PDF)],
            base_language="en",
        )
    assert {r.title: r.amounts_to_check for r in results} == {"Rice": ("1/2 c. rice flour",), "Tea": ()}
    assert all("amounts_to_check" not in r.model_dump() for r in results)
