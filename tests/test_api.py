"""tests/test_api.py — Phase 6 API tests (canonical).

Covers:
  POST /jobs              — URL/text fire-and-forget
  POST /jobs/file         — file upload fire-and-forget
  GET  /jobs/{job_id}     — status polling
  POST /jobs/{job_id}/pause|resume|cancel — control endpoints
  POST /embed             — embedding generation
  extract_image_url_from_markdown — pure-function unit tests

No legacy /ingest* tests — those endpoints were removed in Phase 6.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import uuid
import zipfile
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import httpx
import pytest
import requests
import urllib3
from fastapi.testclient import TestClient

# ---------------------------------------------------------------------------
# Auth bypass — must be set BEFORE importing the app so the module-level
# _DISABLE_AUTH flag is True when the app is constructed.
# ---------------------------------------------------------------------------
os.environ.setdefault("DISABLE_AUTH", "1")
os.environ.setdefault("TEST_USER_ID", "00000000-0000-0000-0000-000000000001")
os.environ.setdefault("GOOGLE_API_KEY", "dummy-key-for-tests")

from recipeparser.adapters.api import (  # noqa: E402
    _active_jobs,
    app,
)
from recipeparser.adapters.page_fetch import (  # noqa: E402
    NotDownloaded,
    Stored,
    extract_image_url_from_markdown,
    fetch_page_meta,
)
from recipeparser.adapters.recipe_images_api import _select_picture_type, _versioned  # noqa: E402
from recipeparser.adapters.upload_rules import too_large_sentence  # noqa: E402
from recipeparser.config import MAX_UPLOAD_BYTES  # noqa: E402
from recipeparser.core.fsm import PipelineController, PipelineStatus  # noqa: E402
from recipeparser.io.readers.guarded_fetch import page_headers  # noqa: E402
from recipeparser.io.readers.url import PageMeta  # noqa: E402
from recipeparser.io.writers.image_store import SupabaseImageStore  # noqa: E402
from tests.goldens.paths import corpus_path  # noqa: E402
from tests.page_gets import page_gets  # noqa: E402
from tests.queued_ingest import QueuedIngests  # noqa: E402

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")

# ---------------------------------------------------------------------------
# Mock targets
# ---------------------------------------------------------------------------
# Phase 6: api.py instantiates RecipePipeline inline and hands it a JobSink
# (Task 6) so recipes are written as they land rather than after the batch.
# Patch the classes where they are imported (in the api module namespace).
_PIPELINE = "recipeparser.adapters.ingest_jobs.RecipePipeline"
_CLIENT   = "recipeparser.adapters.api._get_client"
_EMBED    = "recipeparser.gemini.get_embeddings"
# Also patch the category source so it doesn't hit Supabase in tests.
_CAT_SRC  = "recipeparser.adapters.ingest_jobs.SupabaseCategorySource"
# A URL job fetches the page through UrlReader (RecipeParser#57, Fix Roadmap F-014), so its Jina
# fetch is stubbed here; an unstubbed URL job would reach r.jina.ai.

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def client() -> TestClient:
    """Return a synchronous TestClient for the FastAPI app."""
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def clear_active_jobs() -> Any:
    """Ensure _active_jobs is empty before and after every test."""
    _active_jobs.clear()
    yield
    _active_jobs.clear()


_QUEUED = QueuedIngests()


@pytest.fixture(autouse=True)
def queued_rows(monkeypatch: Any) -> Any:
    """A submit only inserts its pending row; keep each one so ``_QUEUED.run`` can run it as the
    dispatcher does after its claim."""
    _QUEUED.rows.clear()
    monkeypatch.setattr("recipeparser.adapters.api._job_rows.create", _QUEUED.create)
    yield _QUEUED
    _QUEUED.rows.clear()


def _make_recipe() -> MagicMock:
    """Return a minimal mock CayenneRecipe."""
    r = MagicMock()
    r.title = "Test Recipe"
    return r


# ===========================================================================
# Section 1 — POST /jobs
# ===========================================================================

def _patch_pipeline_and_writer() -> tuple[Any, Any, Any]:
    """Return context managers that patch RecipePipeline, SupabaseCategorySource,
    and _get_client so no real I/O occurs.

    Persistence is no longer a separate writer call: RecipePipeline.run() is
    handed a JobSink (Task 6) and writes recipes via its on_result callback as
    they land. Since RecipePipeline itself is mocked here, that callback is
    never actually invoked — tests that need to prove the wiring is live (not
    silently `None`, which was exactly the Task 6 regression) assert on the
    kwargs RecipePipeline.run() was called with instead.

    NOTE: invoking the real on_result/on_skip from here to prove persistence
    end-to-end was originally tried and abandoned, because `JobSink.__init__`'s
    `write` parameter used to default to `write_recipe_to_supabase` bound as a
    direct function-object reference at job_sink.py's *import* time (confirmed
    via `JobSink.__init__.__defaults__`) — patching that name afterwards, at
    either `recipeparser.io.writers.supabase.write_recipe_to_supabase` or
    `recipeparser.adapters.job_sink.write_recipe_to_supabase`, did not change
    the value already frozen into the default, so the real network-calling
    function still ran.

    That has since been fixed (whole-branch review, 2026-09-05): both endpoints
    now import `write_recipe_to_supabase` into api.py's own namespace and pass
    it explicitly — `JobSink(..., write=write_recipe_to_supabase)` — as a plain
    keyword argument evaluated each time `_run()` executes, not a def-time
    default. `recipeparser.adapters.api.write_recipe_to_supabase` is therefore
    the name to patch, and `test_the_patched_write_receives_the_recipe_end_to_end`
    below exercises the write end-to-end through it. (`JobSink.__init__`'s own
    default still freezes the same reference at job_sink.py's import time —
    harmless, since nothing outside test fakes constructs a `JobSink` without
    passing `write=` explicitly, but a reason to keep patching the api.py name
    rather than the job_sink.py default.)

    Asserting the identity/liveness of the callbacks RecipePipeline.run() was
    actually handed (`_assert_pipeline_run_wired_to_a_live_sink`) remains the
    right check for the tests that only care about wiring, not persistence.

    Usage::

        with _patch_pipeline_and_writer():
            resp = client.post("/jobs", ...)
    """
    from contextlib import ExitStack
    from unittest.mock import patch as _patch

    stack = ExitStack()

    mock_client = stack.enter_context(_patch(_CLIENT, return_value=MagicMock()))

    # RecipePipeline mock: instance.run() returns a list with one recipe
    mock_pipeline_cls = stack.enter_context(_patch(_PIPELINE))
    mock_pipeline_cls.return_value.run.return_value = [_make_recipe()]

    # SupabaseCategorySource mock: load_category_ids() returns empty dict
    mock_cat_src = stack.enter_context(_patch(_CAT_SRC))
    mock_cat_src.return_value.load_category_ids.return_value = {}

    return stack, mock_client, mock_pipeline_cls


def _assert_pipeline_run_wired_to_a_live_sink(mock_pipeline_cls: Any) -> None:
    """Assert RecipePipeline.run() was handed a real JobSink's callbacks.

    Stronger than `"on_result" in run_kwargs`, which is true even when the
    value is `None` — exactly the Task 6 regression (both endpoints passed
    `None` where these callbacks belong). `on_result.__self__` raises
    AttributeError on `None`, so this fails on the regression it guards.
    """
    run_kwargs = mock_pipeline_cls.return_value.run.call_args.kwargs
    assert run_kwargs["on_result"].__self__.__class__.__name__ == "JobSink"
    assert run_kwargs["on_skip"] is not None
    assert run_kwargs["on_progress"] is not None
    assert isinstance(mock_pipeline_cls.call_args.kwargs["image_store"], SupabaseImageStore)


class TestPostJobs:
    def test_missing_url_and_text_returns_400(self, client: TestClient) -> None:
        resp = client.post("/jobs", json={})
        assert resp.status_code == 400
        assert "url" in resp.json()["detail"].lower() or "text" in resp.json()["detail"].lower()

    def test_text_returns_202(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0]:
            resp = client.post("/jobs", json={"text": "Boil water. Add pasta."})
        assert resp.status_code == 202

    def test_response_has_only_job_id(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0]:
            resp = client.post("/jobs", json={"text": "Boil water."})
        body = resp.json()
        assert set(body.keys()) == {"job_id"}
        # job_id should be a valid UUID string
        uuid.UUID(body["job_id"])  # raises ValueError if invalid

    def test_url_returns_202(self) -> None:
        from unittest.mock import AsyncMock

        mock_http_resp = MagicMock()
        mock_http_resp.text = "# Pasta\nog:image: https://example.com/img.jpg\n" + "Boil water.\n" * 60
        mock_http_resp.raise_for_status = MagicMock()

        # The job is drained inside the patches: the reader's GET runs in a worker thread, which a
        # torn-down event loop cannot cancel, so a job left running could reach r.jina.ai (F-014).
        with _patch_pipeline_and_writer()[0], \
             page_gets(return_value=mock_http_resp), \
             patch("recipeparser.adapters.ingest_jobs.fetch_page_meta",
                   new=AsyncMock(return_value=PageMeta(None, None))), \
             patch(
                 "recipeparser.adapters.ingest_jobs.upload_image_to_storage",
                 new=AsyncMock(return_value=NotDownloaded("is not a picture", "not_a_picture")),
             ), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://example.com/recipe"})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)

    def test_results_are_written_via_the_sink(self) -> None:
        """RecipePipeline.run() must be handed a live on_result callback — the
        Task 6 regression was passing None there, so nothing was written until
        the whole batch finished. Also confirms the pipeline is constructed
        with a real SupabaseImageStore (Task 6), which is what finally lets
        photographs reach storage.

        NOTE: Uses TestClient as a context manager so the ASGI event loop
        drains the background task before assertions run.
        """
        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"text": "Boil water. Add pasta."})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]

            _QUEUED.run(job_id, tc)

        mock_pipeline_cls.assert_called_once()
        _assert_pipeline_run_wired_to_a_live_sink(mock_pipeline_cls)

    def test_a_body_that_still_carries_preferences_is_accepted_and_ignored(self) -> None:
        """D7: the parser reads no reader preference. An older client's fields are ignored, not
        refused, so the two repositories deploy in either order on this point."""
        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"text": "1 cup flour", "uom_system": "UK", "measure_preference": "Weight"})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)
        kwargs = mock_pipeline_cls.call_args.kwargs
        assert "uom_system" not in kwargs and "measure_preference" not in kwargs

    def test_the_patched_write_receives_the_recipe_end_to_end(self) -> None:
        """Persistence, proven end-to-end rather than by wiring inspection.

        RecipePipeline.run's mock now actually calls the on_result it was
        handed (JobSink.on_result), which calls the module-level
        `write_recipe_to_supabase` name in api.py's namespace. Patching that
        name — not JobSink.__init__'s frozen default — is what makes this
        interceptable; see the NOTE on `_patch_pipeline_and_writer` above.
        """
        recipe = _make_recipe()

        def _run_side_effect(_chunks: Any, **kwargs: Any) -> list[Any]:
            kwargs["on_result"](recipe)
            return [recipe]

        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        mock_pipeline_cls.return_value.run.side_effect = _run_side_effect

        with stack, \
             patch("recipeparser.adapters.ingest_jobs.write_recipe_to_supabase") as mock_write, \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"text": "Boil water. Add pasta."})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]

            _QUEUED.run(job_id, tc)

        mock_write.assert_called_once()
        assert mock_write.call_args.args[0] is recipe

    def test_a_url_job_takes_the_hero_and_the_description_from_the_page_meta(self) -> None:
        from unittest.mock import AsyncMock

        from recipeparser.io.readers.url import PageMeta

        markdown = (
            "Title: Noodles\n\n"
            "![Image 1](https://cooking.nytimes.com/_next/image?url=%2Fassets%2Fedamam-logo.png)\n\n"
            "1 cup noodles"
        )

        class _Resp:
            text = markdown + "\nStir well." * 60

            def raise_for_status(self) -> None:
                return None

        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             page_gets(return_value=_Resp()), \
             patch(
                 "recipeparser.adapters.ingest_jobs.fetch_page_meta",
                 new=AsyncMock(
                     return_value=PageMeta(
                         "https://static01.nyt.com/hero.jpg", "A weeknight noodle dish.",
                         prep_time="5 min", cook_time="30 min", total_time="1 hr 35 min",
                     )
                 ),
             ) as meta, \
             patch("recipeparser.adapters.ingest_jobs.upload_image_to_storage",
                   new=AsyncMock(return_value=Stored("https://storage.test/hero.jpg"))) as upload, \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://cooking.nytimes.com/recipes/1020732-noodles"})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)

        meta.assert_awaited_once_with(
            "https://cooking.nytimes.com/recipes/1020732-noodles", base_language="en"
        )
        upload.assert_awaited_once()
        assert upload.await_args.args[0] == "https://static01.nyt.com/hero.jpg"   # the meta image, not the badge
        chunks = mock_pipeline_cls.return_value.run.call_args.args[0]
        assert chunks[0].image_url == "https://storage.test/hero.jpg"
        assert chunks[0].meta is not None and chunks[0].meta.description == "A weeknight noodle dish."
        # Cayenne F-877: the page's JSON-LD times are the source's own statement.
        m = chunks[0].meta
        assert (m.prep_time, m.cook_time, m.total_time) == ("5 min", "30 min", "1 hr 35 min")

    def test_a_badge_og_image_does_not_win_and_does_not_suppress_the_markdown_photo(self) -> None:
        """A site-wide logo served AS the page's own og:image must not become
        the hero, and must not stop rule 3 from finding the markdown's real
        photograph."""
        from unittest.mock import AsyncMock

        from recipeparser.io.readers.url import PageMeta

        markdown = (
            "Title: Noodles\n\n"
            "![Dish](https://cdn.site.test/uploads/dish.jpg)\n\n"
            "1 cup noodles"
        )

        class _Resp:
            text = markdown + "\nStir well." * 60

            def raise_for_status(self) -> None:
                return None

        badge_og_image = "https://cooking.nytimes.com/_next/image?url=%2Fassets%2Fedamam-logo.png"
        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             page_gets(return_value=_Resp()), \
             patch(
                 "recipeparser.adapters.ingest_jobs.fetch_page_meta",
                 new=AsyncMock(
                     return_value=PageMeta(badge_og_image, "A weeknight noodle dish.")
                 ),
             ), \
             patch("recipeparser.adapters.ingest_jobs.upload_image_to_storage",
                   new=AsyncMock(return_value=Stored("https://storage.test/dish.jpg"))) as upload, \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://cooking.nytimes.com/recipes/1020732-noodles"})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)

        upload.assert_awaited_once()
        assert upload.await_args.args[0] == "https://cdn.site.test/uploads/dish.jpg"  # the photo, not the badge

    def test_a_malformed_og_image_is_no_meta_image_not_a_failed_job(self) -> None:
        """Fix Roadmap F-013: "http://[bad/…" passed page_meta_from_html's scheme check (until
        F-110), and looks_like_badge's urlparse raised ValueError on it outside every guard, failing
        the job. It is no meta image: the markdown's photograph is the hero and the job runs. The
        meta is stubbed, so this still guards looks_like_badge on its own."""
        from unittest.mock import AsyncMock

        from recipeparser.io.readers.url import PageMeta

        markdown = "Title: Noodles\n\n![Dish](https://cdn.site.test/uploads/dish.jpg)\n\n1 cup noodles"

        class _Resp:
            text = markdown + "\nStir well." * 60

            def raise_for_status(self) -> None:
                return None

        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             page_gets(return_value=_Resp()), \
             patch(
                 "recipeparser.adapters.ingest_jobs.fetch_page_meta",
                 new=AsyncMock(return_value=PageMeta("http://[bad/hero.jpg", "A weeknight noodle dish.")),
             ), \
             patch("recipeparser.adapters.ingest_jobs.upload_image_to_storage",
                   new=AsyncMock(return_value=Stored("https://storage.test/dish.jpg"))) as upload, \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://cooking.nytimes.com/recipes/1020732-noodles"})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)

        upload.assert_awaited_once()
        assert upload.await_args.args[0] == "https://cdn.site.test/uploads/dish.jpg"
        mock_pipeline_cls.return_value.run.assert_called_once()

    def test_total_chunks_and_the_hint_land_before_the_pipeline_runs(self) -> None:
        order: list[str] = []
        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        mock_pipeline_cls.return_value.run.side_effect = lambda *a, **kw: order.append("run") or []

        def _record(job_id: str, total: int, source_hint: Optional[str] = None) -> None:
            order.append(f"total_chunks={total} hint={source_hint}")

        with stack, patch("recipeparser.adapters.api._job_rows.update_total_chunks", side_effect=_record), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"text": "Boil water. Add pasta."})
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)

        assert order == ["total_chunks=1 hint=None", "run"]


# ===========================================================================
# Section 2 — POST /jobs/file
# ===========================================================================

class TestPostJobsFile:
    def _upload(
        self,
        client: TestClient,
        filename: str,
        content: bytes,
        content_type: str,
    ) -> Any:
        return client.post(
            "/jobs/file",
            files={"file": (filename, io.BytesIO(content), content_type)},
        )

    def test_unsupported_type_returns_422(self, client: TestClient) -> None:
        resp = self._upload(client, "recipe.txt", b"hello", "text/plain")
        assert resp.status_code == 422

    def test_the_ceiling_sentence_is_the_one_the_client_shows(self) -> None:
        # The exact string Cayenne's intake shows before the upload; the two repos must agree.
        expected = "This file is 120.3 MB. Cayenne takes files up to 100 MB."
        assert too_large_sentence(120_300_000, MAX_UPLOAD_BYTES) == expected

    def test_imports_take_100_mb_and_pictures_50(self) -> None:
        # A cookbook EPUB over 50 MB was refused (bug report 63285b5d, 2026-11-16).
        # A picture keeps 50 MB: the endpoint holds it in memory on a 2 GB VM (F-426).
        from recipeparser.config import MAX_PICTURE_BYTES
        assert MAX_UPLOAD_BYTES == 100_000_000
        assert MAX_PICTURE_BYTES == 50_000_000
        expected = "This file is 60.0 MB. Cayenne takes files up to 50 MB."
        assert too_large_sentence(60_000_000, MAX_PICTURE_BYTES) == expected

    def test_pdf_returns_202(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.readers.pdf.extract_text_from_pdf", return_value="pasta"):
            resp = self._upload(client, "recipe.pdf", b"%PDF-1.4", "application/pdf")
        assert resp.status_code == 202

    def test_paprikarecipes_returns_202(self, client: TestClient) -> None:
        # Build a minimal mock chunk with non-empty text (PAPRIKA_LEGACY)
        mock_chunk = MagicMock()
        mock_chunk.text = "Pasta\n\nIngredients:\n1 cup pasta\n\nDirections:\nBoil."

        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.formats.PaprikaReader") as mock_reader_cls:
            mock_reader_cls.return_value.read.return_value = [mock_chunk]
            resp = self._upload(
                client,
                "recipes.paprikarecipes",
                b"PK\x03\x04",  # minimal ZIP magic bytes
                "application/octet-stream",
            )
        assert resp.status_code == 202

    def test_epub_returns_202(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.readers.epub.extract_text_from_epub", return_value="pasta recipe"):
            resp = self._upload(client, "cookbook.epub", b"PK\x03\x04", "application/epub+zip")
        assert resp.status_code == 202

    def test_photo_returns_202_through_the_image_reader(self) -> None:
        mock_chunk = MagicMock()
        mock_chunk.text = "Cake\n1 cup flour\nMix."

        stack, mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()

        with stack, \
             patch("recipeparser.io.formats.ImageReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [mock_chunk]
            resp = tc.post(
                "/jobs/file",
                files={"file": ("IMG_4021.jpg", io.BytesIO(b"\xff\xd8\xff\xe0"), "image/jpeg")},
            )
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]

            _QUEUED.run(job_id, tc)

        mock_reader_cls.assert_called_once()          # built with the Gemini client
        assert mock_reader_cls.call_args.args[0] is mock_client.return_value

    def test_upload_without_extension_keeps_its_photo_suffix(self) -> None:
        """A photo with no extension's temp file takes its suffix from the content type, for the reader."""
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.ImageReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Cake")]
            resp = tc.post("/jobs/file", files={"file": ("photo", io.BytesIO(b"\x89PNG"), "image/png")})
            assert resp.status_code == 202
            stored = _QUEUED.rows[resp.json()["job_id"]]["params"]["path"]
            _QUEUED.run(resp.json()["job_id"], tc)
        assert stored.endswith(".png")

    def test_heic_is_a_422_with_the_sentence(self, client: TestClient) -> None:
        resp = self._upload(client, "IMG_1.heic", b"\x00\x00\x00\x18ftypheic", "image/heic")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."

    def test_webp_is_a_422_with_the_sentence(self, client: TestClient) -> None:
        resp = self._upload(client, "page.webp", b"RIFF\x00\x00\x00\x00WEBP", "image/webp")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Cayenne can't read WebP photos yet. Share it as a JPEG instead."

    def test_docx_is_a_422_naming_the_extension(self, client: TestClient) -> None:
        resp = self._upload(client, "menu.docx", b"PK\x03\x04", "application/octet-stream")
        assert resp.status_code == 422
        assert resp.json()["detail"] == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_a_body_over_the_ceiling_is_a_413_with_the_sentence(self, client: TestClient) -> None:
        # The ceiling is patched down so the test does not build fifty megabytes; the sentence
        # is built from the same constant, so it names the patched number.
        with patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            resp = self._upload(client, "big.pdf", b"%PDF-1.4" + b"\x00" * 9, "application/pdf")
        assert resp.status_code == 413
        assert resp.json()["detail"] == "This file is 0.0 MB. Cayenne takes files up to 0 MB."

    def test_the_type_is_refused_before_the_size(self, client: TestClient) -> None:
        with patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            resp = self._upload(client, "menu.docx", b"\x00" * 17, "application/octet-stream")
        assert resp.status_code == 422
        assert resp.json()["detail"] == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_a_body_at_the_ceiling_is_accepted(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.readers.pdf.extract_text_from_pdf", return_value="pasta"), \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            resp = self._upload(client, "recipe.pdf", b"%PDF-1.4" + b"\x00" * 8, "application/pdf")
        assert resp.status_code == 202

    def test_a_paprika_export_over_the_ceiling_is_accepted(self, client: TestClient) -> None:
        """A whole Paprika library with its photos runs to hundreds of megabytes; the ceiling
        is for single items (a photo, a book, a scan) and does not apply to it."""
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.formats.PaprikaReader") as mock_reader_cls, \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Pasta")]
            resp = self._upload(
                client, "library.paprikarecipes", b"PK\x03\x04" + b"\x00" * 40, "application/octet-stream"
            )
        assert resp.status_code == 202

    def test_a_mela_export_over_the_ceiling_is_accepted(self, client: TestClient) -> None:
        """A Mela library is a whole collection with its photos; the ceiling is for single items."""
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.formats.MelaReader") as mock_reader_cls, \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Pie")]
            body = b"PK\x03\x04" + b"\x00" * 40
            resp = self._upload(client, "Recipes.melarecipes", body, "application/octet-stream")
        assert resp.status_code == 202

    def test_a_single_mela_recipe_over_the_ceiling_is_a_413(self, client: TestClient) -> None:
        """One shared recipe is a single item, so it keeps the ceiling (owner ruling 2026-11-18)."""
        with patch("recipeparser.io.formats.MelaReader") as mock_reader_cls, \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            resp = self._upload(client, "Pie.melarecipe", b"{" + b" " * 40 + b"}", "application/json")
        assert resp.status_code == 413
        mock_reader_cls.return_value.read.assert_not_called()

    def test_a_mela_export_is_not_deferred_past_the_ai_gate(self) -> None:
        """Every Mela recipe needs AI, so the import check runs at upload, not after the read."""
        from recipeparser.io import formats
        assert formats.gate_after_read("Recipes.melarecipes") is False
        assert formats.gate_after_read("Pie.melarecipe") is False

    def test_a_recipe_keeper_export_over_the_ceiling_is_accepted(self, client: TestClient) -> None:
        """A Recipe Keeper export is a whole collection with its photos; the ceiling is for single items."""
        body = corpus_path("recipe-keeper.zip").read_bytes()
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.RecipeKeeperReader") as mock_reader_cls, \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16), \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Pie")]
            resp = tc.post(
                "/jobs/file", files={"file": ("RecipeKeeper_20261211.zip", io.BytesIO(body), "application/zip")},
            )
            assert resp.status_code == 202
            _QUEUED.run(resp.json()["job_id"], tc)
        mock_reader_cls.return_value.read.assert_called_once()

    def test_another_zip_is_a_422_even_over_the_ceiling(self, client: TestClient) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("readme.txt", "x" * 100)
        with patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16), \
             patch("recipeparser.adapters.ingest_api.os.unlink", wraps=os.unlink) as unlink:
            resp = self._upload(client, "photos.zip", buf.getvalue(), "application/zip")
        assert resp.status_code == 422
        assert resp.json()["detail"] == (
            "Cayenne can read a .zip only when it is a Recipe Keeper, Copy Me That or Crouton export."
        )
        unlink.assert_called_once()
        assert not Path(unlink.call_args.args[0]).exists()

    def test_a_csv_upload_is_queued_for_the_plan_to_eat_reader(self, client: TestClient) -> None:
        """A small .csv is a Plan to Eat export; the queued job carries the reader's stored tag."""
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.PlanToEatReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Pie")]
            resp = tc.post("/jobs/file", files={"file": ("MyRecipes.csv", io.BytesIO(b"Title\nPie\n"), "text/csv")})
            assert resp.status_code == 202
            params = _QUEUED.rows[resp.json()["job_id"]]["params"]
            _QUEUED.run(resp.json()["job_id"], tc)
        assert params["reader"] == "plan_to_eat"
        mock_reader_cls.return_value.read.assert_called_once()

    def test_a_csv_over_the_ceiling_is_a_413(self, client: TestClient) -> None:
        """A Plan to Eat export is a single file, not a library, so it keeps the ceiling."""
        with patch("recipeparser.io.formats.PlanToEatReader") as mock_reader_cls, \
             patch("recipeparser.adapters.ingest_api.MAX_UPLOAD_BYTES", 16):
            resp = self._upload(client, "MyRecipes.csv", b"Title\n" + b"x" * 40, "text/csv")
        assert resp.status_code == 413
        assert resp.json()["detail"] == too_large_sentence(46, 16)
        mock_reader_cls.return_value.read.assert_not_called()

    def test_a_recipe_keeper_export_is_not_deferred_past_the_ai_gate(self) -> None:
        """Every Recipe Keeper recipe needs AI, so the import check runs at upload."""
        from recipeparser.io import formats
        assert formats.gate_after_read("RecipeKeeper.zip") is False

    def test_a_mela_upload_is_read_by_the_mela_reader(self) -> None:
        """No existing test asserts the Paprika read call directly; this follows the
        byte-for-byte test's pattern: the Mela reader is called and Paprika's is not."""
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.MelaReader") as mock_reader_cls, \
             patch("recipeparser.io.formats.PaprikaReader") as mock_paprika_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [MagicMock(text="Pie")]
            resp = tc.post(
                "/jobs/file",
                files={"file": ("Recipes.melarecipes", io.BytesIO(b"PK\x03\x04"), "application/octet-stream")},
            )
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)
        mock_reader_cls.return_value.read.assert_called_once()
        mock_paprika_cls.return_value.read.assert_not_called()

    def test_the_reader_is_handed_the_upload_byte_for_byte(self) -> None:
        """The upload is streamed to the temporary file the reader opens, not held in memory."""
        body = b"PK\x03\x04" + bytes(range(256)) * 64
        seen: list = []

        def _read(path: str):
            with open(path, "rb") as fh:
                seen.append(fh.read())
            return [MagicMock(text="Pasta")]

        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()
        with stack, patch("recipeparser.io.formats.PaprikaReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.side_effect = _read
            resp = tc.post(
                "/jobs/file",
                files={"file": ("library.paprikarecipes", io.BytesIO(body), "application/octet-stream")},
            )
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]
            _QUEUED.run(job_id, tc)
        assert seen == [body]

    def test_paprikarecipes_flow_b_writes_pre_parsed_directly(self) -> None:
        """PAPRIKA_CAYENNE chunks (text="" + pre_parsed_embedding) must be routed
        through RecipePipeline which handles them via the cheap ASSEMBLE-only path
        ($0 — no Gemini calls). RecipePipeline.run() must be handed a *live*
        on_result callback so results are written as they land (Task 6). Merely
        checking "on_result" is a key in the call's kwargs would pass even when
        the value is None, which is exactly the regression this test exists to
        catch — see _assert_pipeline_run_wired_to_a_live_sink.

        In the Phase 6 architecture, RecipePipeline._get_stages() routes
        PAPRIKA_CAYENNE chunks internally — the pipeline IS instantiated, but
        it skips EXTRACT/REFINE/EMBED and goes straight to ASSEMBLE.

        NOTE: Uses TestClient as a context manager to ensure the ASGI event loop
        drains all background tasks (asyncio.create_task) before assertions run.
        Patches must remain active for the full duration including background task
        execution — exiting the patch context before the task runs causes the real
        classes to be used, which fail silently.
        """
        # Build a PAPRIKA_CAYENNE chunk: text="" + pre_parsed CayenneRecipe + embedding
        mock_pre_parsed = MagicMock()
        mock_pre_parsed.model_dump.return_value = {
            "title": "Cayenne Pasta",
            "prep_time": "10 min",
            "cook_time": "20 min",
            "base_servings": 4.0,
            "source_url": None,
            "categories": ["Italian"],
            "structured_ingredients": [],
            "tokenized_directions": [],
        }
        mock_chunk = MagicMock()
        mock_chunk.text = ""  # PAPRIKA_CAYENNE — no text
        mock_chunk.pre_parsed = mock_pre_parsed
        mock_chunk.pre_parsed_embedding = [0.1] * 1536

        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
        # Use TestClient as a context manager so the ASGI event loop is fully
        # drained (all asyncio.create_task background tasks complete) before
        # the with-block exits and we assert on the mocks.
        with stack, \
             patch("recipeparser.io.formats.PaprikaReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = [mock_chunk]
            resp = tc.post(
                "/jobs/file",
                files={
                    "file": ("cayenne_export.paprikarecipes", io.BytesIO(b"PK\x03\x04"), "application/octet-stream")
                },
            )
            assert resp.status_code == 202
            job_id = resp.json()["job_id"]

            # Poll until the background task completes: the task's finally-block
            # calls _active_jobs.pop(job_id), so absence means the run has finished.
            # Timeout after 5 s to avoid hanging CI on unexpected failures.
            _QUEUED.run(job_id, tc)

        # Assertions run after the context manager exits — patches are still
        # active above, so the mocks were used by the background task.
        # RecipePipeline must be instantiated (it handles Flow B routing internally)
        mock_pipeline_cls.assert_called_once()
        _assert_pipeline_run_wired_to_a_live_sink(mock_pipeline_cls)

    def test_file_response_has_only_job_id(self, client: TestClient) -> None:
        with _patch_pipeline_and_writer()[0], \
             patch("recipeparser.io.readers.pdf.extract_text_from_pdf", return_value="pasta"):
            resp = self._upload(client, "recipe.pdf", b"%PDF-1.4", "application/pdf")
        body = resp.json()
        assert set(body.keys()) == {"job_id"}
        uuid.UUID(body["job_id"])


# ===========================================================================
# Section 3 — GET /jobs/{job_id}
# ===========================================================================

class TestGetJobStatus:
    """GET answers from the caller's row; a local controller overlays only paused, pausing, cancelling."""

    @staticmethod
    def _row_for(job_id: str, status: str) -> MagicMock:
        sb = MagicMock()
        row = {"id": job_id, "status": status, "kind": "ingest", "user_id": os.environ["TEST_USER_ID"]}
        sb.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value \
            .execute.return_value.data = [row]
        return sb

    def test_unknown_job_returns_404(self, client: TestClient) -> None:
        resp = client.get("/jobs/nonexistent-job-id")
        assert resp.status_code == 404

    def test_known_job_returns_200(self, client: TestClient) -> None:
        job_id = str(uuid.uuid4())
        controller = PipelineController()
        controller.transition("start")  # IDLE → RUNNING
        _active_jobs[job_id] = (os.environ["TEST_USER_ID"], controller)

        with patch(_SERVICE_CLIENT, return_value=self._row_for(job_id, "running")):
            resp = client.get(f"/jobs/{job_id}")
        assert resp.status_code == 200

    def test_status_reflects_the_row(self, client: TestClient) -> None:
        job_id = str(uuid.uuid4())
        controller = PipelineController()
        controller.transition("start")  # IDLE → RUNNING
        _active_jobs[job_id] = (os.environ["TEST_USER_ID"], controller)

        with patch(_SERVICE_CLIENT, return_value=self._row_for(job_id, "running")):
            resp = client.get(f"/jobs/{job_id}")
        body = resp.json()
        assert body["job_id"] == job_id
        assert body["status"] == PipelineStatus.RUNNING.value  # "running"

    def test_a_local_pause_shows_over_the_row(self, client: TestClient) -> None:
        job_id = str(uuid.uuid4())
        controller = PipelineController()
        controller.transition("start")
        controller.transition("pause")  # RUNNING → PAUSING
        _active_jobs[job_id] = (os.environ["TEST_USER_ID"], controller)

        with patch(_SERVICE_CLIENT, return_value=self._row_for(job_id, "running")):
            resp = client.get(f"/jobs/{job_id}")
        assert resp.json()["status"] == PipelineStatus.PAUSING.value


# ===========================================================================
# Section 4 — Control endpoints (pause / resume / cancel)
# ===========================================================================

class TestControlEndpoints:
    def _running_controller(self) -> tuple[str, PipelineController]:
        job_id = str(uuid.uuid4())
        controller = PipelineController()
        controller.transition("start")  # IDLE → RUNNING
        _active_jobs[job_id] = (os.environ["TEST_USER_ID"], controller)
        return job_id, controller

    # ── pause ────────────────────────────────────────────────────────────────

    def test_pause_unknown_job_returns_404(self, client: TestClient) -> None:
        resp = client.post("/jobs/no-such-job/pause")
        assert resp.status_code == 404

    def test_pause_running_job_transitions_to_pausing(self, client: TestClient) -> None:
        job_id, controller = self._running_controller()
        resp = client.post(f"/jobs/{job_id}/pause")
        assert resp.status_code == 200
        body = resp.json()
        assert body["job_id"] == job_id
        assert body["status"] == PipelineStatus.PAUSING.value  # "pausing"
        assert controller.status == PipelineStatus.PAUSING

    # ── cancel ───────────────────────────────────────────────────────────────

    def test_cancel_running_job_transitions_to_cancelling(self, client: TestClient) -> None:
        job_id, controller = self._running_controller()
        resp = client.post(f"/jobs/{job_id}/cancel")
        assert resp.status_code == 200
        body = resp.json()
        # The answer is the row's state, which the endpoint has already written (Cayenne F-426);
        # the controller winds down behind it.
        assert body["status"] == "cancelled"
        assert controller.status == PipelineStatus.CANCELLING

    def test_cancel_unknown_job_returns_404(self, client: TestClient) -> None:
        resp = client.post("/jobs/no-such-job/cancel")
        assert resp.status_code == 404

    # ── resume ───────────────────────────────────────────────────────────────

    def test_resume_unknown_job_returns_404(self, client: TestClient) -> None:
        resp = client.post("/jobs/no-such-job/resume")
        assert resp.status_code == 404

    def test_resume_paused_job_transitions_to_resuming(self, client: TestClient) -> None:
        job_id, controller = self._running_controller()
        # Manually drive to PAUSED state
        controller.transition("pause")   # RUNNING → PAUSING
        controller.transition("paused")  # PAUSING → PAUSED

        resp = client.post(f"/jobs/{job_id}/resume")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == PipelineStatus.RESUMING.value  # "resuming"
        assert controller.status == PipelineStatus.RESUMING


# ===========================================================================
# Section 4b — GET /health
# ===========================================================================

class TestHealth:
    def test_reports_the_live_auth_mode(self, client: TestClient) -> None:
        """The mode has to be observable — a bypassed server otherwise looks
        identical to a verifying one until it misattributes a write."""
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        # This suite deliberately runs with the bypass engaged.
        assert body["auth_mode"] == "bypassed"


# ===========================================================================
# Section 5 — POST /embed
# ===========================================================================

class TestEmbed:
    def test_returns_200_with_embedding(self, client: TestClient) -> None:
        fake_embedding = [0.1] * 1536
        with patch(_CLIENT, return_value=MagicMock()), \
             patch(_EMBED, return_value=fake_embedding):
            resp = client.post("/embed", json={"text": "chocolate cake"})
        assert resp.status_code == 200
        body = resp.json()
        assert "embedding" in body
        assert len(body["embedding"]) == 1536
        assert body["embedding"][0] == pytest.approx(0.1)

    def test_returns_500_on_error(self, client: TestClient) -> None:
        with patch(_CLIENT, side_effect=RuntimeError("GOOGLE_API_KEY not found")):
            resp = client.post("/embed", json={"text": "anything"})
        assert resp.status_code == 500


# ===========================================================================
# Section 6 — Pure function: extract_image_url_from_markdown
# ===========================================================================

class TestExtractImageUrl:
    def test_extract_og_image(self) -> None:
        md = "og:image: https://example.com/photo.jpg\nSome text"
        assert extract_image_url_from_markdown(md) == "https://example.com/photo.jpg"

    def test_extract_twitter_image(self) -> None:
        md = "twitter:image: https://cdn.example.com/img.png\nSome text"
        assert extract_image_url_from_markdown(md) == "https://cdn.example.com/img.png"

    def test_extract_markdown_image(self) -> None:
        md = "# Recipe\n![A tasty dish](https://example.com/dish.jpg)\nBoil water."
        assert extract_image_url_from_markdown(md) == "https://example.com/dish.jpg"

    def test_no_image_returns_none(self) -> None:
        md = "# Recipe\nBoil water. Add pasta."
        assert extract_image_url_from_markdown(md) is None

    def test_a_markdown_image_that_does_not_parse_is_passed_over(self) -> None:
        # Fix Roadmap F-013: looks_like_badge used to raise on it and fail the job.
        md = "![Broken](http://[bad/dish.jpg)\n![Dish](https://example.com/dish.jpg)\nBoil water."
        assert extract_image_url_from_markdown(md) == "https://example.com/dish.jpg"

    def test_og_image_cleans_double_paren(self) -> None:
        # Some Jina responses wrap the URL in an extra closing paren
        md = "og:image: https://example.com/photo.jpg))\nSome text"
        result = extract_image_url_from_markdown(md)
        assert result is not None
        assert not result.endswith("))")
        assert result.endswith(")")

    def test_a_badge_is_not_the_hero(self) -> None:
        md = (
            "# Recipe\n"
            "[Powered by ![Image 1](https://cooking.nytimes.com/_next/image?url=%2Fassets%2Fedamam-logo.png&w=768&q=75)](https://www.edamam.com/)\n"
            "Boil water."
        )
        assert extract_image_url_from_markdown(md) is None

    def test_the_first_non_badge_markdown_image_wins(self) -> None:
        md = (
            "![Site logo](https://cdn.site.test/logo.png)\n"
            "![Spicy sesame noodles](https://cdn.site.test/uploads/dish.jpg)\n"
        )
        assert extract_image_url_from_markdown(md) == "https://cdn.site.test/uploads/dish.jpg"

    def test_og_meta_line_still_beats_everything(self) -> None:
        md = "og:image: https://example.com/photo.jpg\n![Dish](https://example.com/other.jpg)"
        assert extract_image_url_from_markdown(md) == "https://example.com/photo.jpg"


class TestFetchPageMeta:
    """fetch_page_meta's behaviours, offline: patch the ``requests.get`` it calls and drive the
    coroutine with asyncio.run — no endpoint, no job.

    Cayenne Fix Roadmap F-687: the GET is made with ``requests``, as UrlReader's page fetch is. Through
    the page proxy, Dotdash Meredith answered httpx 403 and requests 200 (checked from the production
    container, 2026-11-20), so a URL import from those sites had no page meta, no picture candidate,
    and no picture.
    """

    class _Resp:
        def __init__(
            self,
            text: str = "",
            content_type: Optional[str] = "text/html",
            status: int = 200,
            location: Optional[str] = None,
        ) -> None:
            self.text = text
            self.raw = urllib3.HTTPResponse(io.BytesIO(text.encode()), preload_content=False)
            self.headers = {} if content_type is None else {"content-type": content_type}
            if location is not None:
                self.headers["location"] = location
            self.status_code = status

        def close(self) -> None:
            pass

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise requests.HTTPError(f"{self.status_code}")

    def _get(self, calls: list, resp: Any = None, fail_with_proxy: bool = False, error: Any = None) -> Any:
        """A ``requests.get`` stand-in that records (url, proxies, headers) and serves ``resp``."""

        def get(url: str, **kw: Any) -> Any:
            proxies = kw.get("proxies")
            calls.append((url, (proxies or {}).get("https"), kw.get("headers")))
            if error is not None:
                raise error
            if fail_with_proxy and proxies:
                raise requests.exceptions.ProxyError("proxy down")
            return resp

        return get

    _HERO = '<meta property="og:image" content="https://static01.nyt.com/hero.jpg">'

    def _run(self, url: str, get: Any) -> PageMeta:
        with page_gets(get), patch(
            "recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True
        ):
            return asyncio.run(fetch_page_meta(url, base_language="de"))

    def test_an_html_response_is_parsed(self) -> None:
        html = self._HERO + '<meta name="description" content="A weeknight noodle dish.">'
        calls: list = []
        result = self._run("https://example.com/recipe", self._get(calls, self._Resp(html, "text/html; charset=utf-8")))
        assert result == PageMeta("https://static01.nyt.com/hero.jpg", "A weeknight noodle dish.")

    def test_the_get_carries_the_page_fetchs_browser_headers(self) -> None:
        calls: list = []
        self._run("https://example.com/recipe", self._get(calls, self._Resp(self._HERO)))
        assert calls[0][2] == page_headers("de")

    def test_the_get_is_capped_as_the_page_read_is(self) -> None:
        get = MagicMock(return_value=self._Resp(self._HERO))
        with patch("recipeparser.adapters.page_fetch.page_get", get):
            asyncio.run(fetch_page_meta("https://example.com/recipe", base_language="de"))
        assert get.call_args.kwargs["max_bytes"] == 10_000_000

    def test_a_non_html_content_type_is_no_meta(self) -> None:
        result = self._run("https://example.com/photo.jpg", self._get([], self._Resp("binary", "image/jpeg")))
        assert result == PageMeta(None, None)

    def test_a_refusal_is_no_meta(self) -> None:
        result = self._run("https://www.allrecipes.com/recipe/1/x/", self._get([], self._Resp("", status=403)))
        assert result == PageMeta(None, None)

    def test_a_network_failure_is_no_meta_and_nothing_propagates(self) -> None:
        result = self._run("https://example.com/recipe", self._get([], error=RuntimeError("boom")))
        assert result == PageMeta(None, None)

    def test_no_content_type_header_at_all_is_still_parsed(self) -> None:
        result = self._run("https://example.com/recipe", self._get([], self._Resp(self._HERO, None)))
        assert result == PageMeta("https://static01.nyt.com/hero.jpg", None)

    def test_with_no_proxy_set_the_page_is_fetched_without_one(self, monkeypatch: Any) -> None:
        monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
        calls: list = []
        result = self._run("https://www.allrecipes.com/recipe/1/x/", self._get(calls, self._Resp(self._HERO)))
        assert [c[1] for c in calls] == [None]
        assert result.image_url == "https://static01.nyt.com/hero.jpg"

    def test_the_page_is_fetched_through_the_page_proxy(self, monkeypatch: Any) -> None:
        monkeypatch.setenv("PAGE_FETCH_PROXY", "http://100.70.123.60:8888")
        calls: list = []
        result = self._run("https://www.allrecipes.com/recipe/1/x/", self._get(calls, self._Resp(self._HERO)))
        assert [c[1] for c in calls] == ["http://100.70.123.60:8888"]
        assert result.image_url == "https://static01.nyt.com/hero.jpg"

    def test_a_proxy_that_fails_is_skipped_and_the_page_fetched_without_it(self, monkeypatch: Any) -> None:
        monkeypatch.setenv("PAGE_FETCH_PROXY", "http://100.70.123.60:8888")
        calls: list = []
        get = self._get(calls, self._Resp(self._HERO), fail_with_proxy=True)
        result = self._run("https://www.allrecipes.com/recipe/1/x/", get)
        assert [c[1] for c in calls] == ["http://100.70.123.60:8888", None]
        assert result.image_url == "https://static01.nyt.com/hero.jpg"

    @pytest.mark.parametrize("url", [
        "http://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        "http://localhost:8000/x",
        "http://[::1",
    ])
    def test_an_unsafe_or_malformed_target_is_refused_before_any_get(self, url: str) -> None:
        calls: list = []
        result = self._run(url, self._get(calls, error=AssertionError("must not be reached")))
        assert result == PageMeta(None, None)
        assert calls == []

    def test_fetch_page_meta_checks_redirect_hops(self) -> None:
        calls: list = []
        hop = self._Resp("", status=302, location="http://127.0.0.1/admin")
        result = self._run("https://example.com/recipe", self._get(calls, hop))
        assert result == PageMeta(None, None)
        assert [c[0] for c in calls] == ["https://example.com/recipe"]

    def test_a_public_url_is_still_fetched(self) -> None:
        calls: list = []
        result = self._run("https://example.com/recipe", self._get(calls, self._Resp(self._HERO)))
        assert result == PageMeta("https://static01.nyt.com/hero.jpg", None)
        assert [c[0] for c in calls] == ["https://example.com/recipe"]


# ===========================================================================
# Cancellation reaches the terminal payload
# ===========================================================================

class TestCancelledJobsFinalizeAsCancelled:
    """A cancelled import used to report a clean success — the FSM was back at
    IDLE by finalize time. These prove the flag survives the whole round trip
    through the endpoint, not just through the controller."""

    def _finalized(self, monkeypatch: Any) -> dict[str, Any]:
        """Capture the single payload _finalize_ingestion_job is handed.

        Patched by dotted string rather than by importing the module: an
        `import recipeparser.adapters.api` here trips TID251, the hexagonal
        boundary rule, and the house rule is that TID251 is fixed rather than
        silenced with a noqa.
        """
        captured: dict[str, Any] = {}
        monkeypatch.setattr(
            "recipeparser.adapters.api._job_rows.finalize",
            lambda job_id, payload: captured.update(payload),
        )
        return captured

    def _drain(self, tc: TestClient, payload: dict[str, Any]) -> str:
        resp = tc.post("/jobs", json=payload)
        assert resp.status_code == 202
        job_id = resp.json()["job_id"]
        _QUEUED.run(job_id, tc)
        return job_id

    def test_a_cancelled_url_job_writes_status_cancelled(self, monkeypatch: Any) -> None:
        captured = self._finalized(monkeypatch)
        stack, _mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()

        def _run_side_effect(_chunks: Any, **kwargs: Any) -> list[Any]:
            # Stand in for the user pressing Cancel mid-run: the controller for
            # this job is the only one in the registry at this point.
            for _user_id, controller in list(_active_jobs.values()):
                controller.transition("start")
                controller.request_cancel()
                controller.transition("done")
            return []

        mock_pipeline_cls.return_value.run.side_effect = _run_side_effect

        with stack, TestClient(app, raise_server_exceptions=False) as tc:
            self._drain(tc, {"text": "Boil water. Add pasta."})

        assert captured["status"] == "cancelled"
        assert captured["stage"] == "DONE"
        assert "progress_pct" not in captured

    def test_an_uncancelled_url_job_still_writes_done(self, monkeypatch: Any) -> None:
        captured = self._finalized(monkeypatch)
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()

        with stack, TestClient(app, raise_server_exceptions=False) as tc:
            self._drain(tc, {"text": "Boil water. Add pasta."})

        assert captured["status"] == "done"
        assert captured["progress_pct"] == 100


# ===========================================================================
# total_chunks — the denominator, written after the reader returns
# ===========================================================================

class TestTotalChunks:

    def _captured(self, monkeypatch: Any) -> list[tuple[str, int, Any]]:
        calls: list[tuple[str, int, Any]] = []
        monkeypatch.setattr(
            "recipeparser.adapters.api._job_rows.update_total_chunks",
            lambda job_id, total, source_hint=None: calls.append((job_id, total, source_hint)),
        )
        return calls

    def _drain(self, tc: TestClient, job_id: str) -> None:
        _QUEUED.run(job_id, tc)

    def test_a_url_job_records_one_chunk(self, monkeypatch: Any) -> None:
        calls = self._captured(monkeypatch)
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()

        with stack, TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"text": "Boil water. Add pasta."})
            job_id = resp.json()["job_id"]
            self._drain(tc, job_id)

        assert calls == [(job_id, 1, None)]  # plain text carries no citation to hint from

    def test_a_file_job_records_what_the_reader_returned(self, monkeypatch: Any) -> None:
        """A book citation is not written as the read-time hint even when every
        chunk carries the same one (a single-book PDF): only a web citation's
        key is written before extraction — the book's key arrives at finalize,
        once the recipes that justify it exist."""
        from recipeparser.core.citation import book_citation

        calls = self._captured(monkeypatch)
        citation = book_citation("Some Book", "Some Author")
        chunks = [MagicMock() for _ in range(3)]
        for chunk in chunks:
            chunk.text = "pasta"
            chunk.citation = citation
        stack, _mock_client, _mock_pipeline_cls = _patch_pipeline_and_writer()

        with stack, \
             patch("recipeparser.io.formats.PdfReader") as mock_reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            mock_reader_cls.return_value.read.return_value = chunks
            resp = tc.post(
                "/jobs/file",
                files={"file": ("recipe.pdf", io.BytesIO(b"%PDF-1.4"), "application/pdf")},
            )
            job_id = resp.json()["job_id"]
            self._drain(tc, job_id)

        assert calls == [(job_id, 3, None)]


# ===========================================================================
# Section 9 — POST/DELETE /recipes/{recipe_id}/image
# ===========================================================================

_IMAGE_STORE = "recipeparser.adapters.recipe_images_api.SupabaseImageStore"
_SERVICE_CLIENT = "recipeparser.adapters.api._get_supabase_service_client"
_RECIPE_ID = "11111111-1111-1111-1111-111111111111"


def _service_client(owned: bool = True) -> MagicMock:
    """A Supabase service client whose recipes table answers the ownership read."""
    sb = MagicMock()
    table = sb.table.return_value
    select = table.select.return_value.eq.return_value.eq.return_value.limit.return_value
    select.execute.return_value.data = [{"id": _RECIPE_ID}] if owned else []
    table.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"id": _RECIPE_ID}]
    return sb


def _updated_column(sb: MagicMock) -> Any:
    """The dict handed to recipes.update()."""
    return sb.table.return_value.update.call_args.args[0]


class TestRecipeImage:
    def _post(
        self, client: TestClient, filename: str, content: bytes,
        content_type: str, recipe_id: str = _RECIPE_ID, source: Optional[str] = None,
    ) -> Any:
        return client.post(
            f"/recipes/{recipe_id}/image",
            files={"file": (filename, io.BytesIO(content), content_type)},
            data={} if source is None else {"source": source},
        )

    def test_a_picture_is_stored_and_the_row_takes_its_url(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = "https://x.supabase.co/storage/v1/object/public/recipe-images/r.jpg"
            store_cls.path_for.return_value = f"{_RECIPE_ID}.jpg"
            resp = self._post(client, "dinner.jpg", b"\xff\xd8\xff\xe0", "image/jpeg")

        assert resp.status_code == 200
        image_url = resp.json()["image_url"]
        assert image_url.startswith("https://x.supabase.co/storage/v1/object/public/recipe-images/r.jpg?v=")
        # The row carries exactly what the client was told, or the device that
        # syncs the row and the device that made the change disagree.
        assert _updated_column(sb) == {"image_url": image_url, "image_source": None}

    def test_the_url_is_cache_busted_so_a_replacement_is_seen(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = "https://x/r.jpg"
            resp = self._post(client, "dinner.jpg", b"\xff\xd8", "image/jpeg")
        # The object key is the recipe id, so the address never changes: without
        # the stamp the browser keeps showing the picture that was replaced.
        assert re.fullmatch(r"https://x/r\.jpg\?v=\d+", resp.json()["image_url"])

    def test_the_old_picture_under_another_extension_is_removed(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = f"https://x/recipe-images/{_RECIPE_ID}.png"
            self._post(client, "dinner.png", b"\x89PNG", "image/png")
        store_cls.return_value.remove.assert_called_once_with(_RECIPE_ID, f"{_RECIPE_ID}.png")

    def test_the_picture_kept_is_the_one_put_wrote_even_when_it_was_re_encoded(self, client: TestClient) -> None:
        # put() scales a large PNG to a JPEG, so the object it wrote is .jpg; keeping the .png the
        # upload named would delete the picture that was just stored.
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = f"https://x/recipe-images/{_RECIPE_ID}.jpg"
            self._post(client, "dinner.png", b"\x89PNG", "image/png")
        store_cls.return_value.remove.assert_called_once_with(_RECIPE_ID, f"{_RECIPE_ID}.jpg")

    def test_webp_and_gif_are_pictures_even_though_the_reader_refuses_them(self, client: TestClient) -> None:
        for filename, content_type in (("dinner.webp", "image/webp"), ("dinner.gif", "image/gif")):
            sb = _service_client()
            with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
                store_cls.return_value.put.return_value = "https://x/r"
                resp = self._post(client, filename, b"RIFF", content_type)
            # Nothing OCRs this file: /jobs/file refuses both because PyMuPDF
            # cannot open them, and that reason does not apply here.
            assert resp.status_code == 200, filename

    def test_heic_is_a_422_with_the_readers_sentence(self, client: TestClient) -> None:
        resp = self._post(client, "IMG_1.heic", b"\x00\x00\x00\x18ftypheic", "image/heic")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."

    def test_a_pdf_is_a_422_naming_the_extension(self, client: TestClient) -> None:
        resp = self._post(client, "menu.pdf", b"%PDF-1.4", "application/pdf")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Cayenne can't use .pdf files as a picture."

    def test_a_body_over_the_ceiling_is_a_413_with_the_sentence(self, client: TestClient) -> None:
        with patch("recipeparser.adapters.recipe_images_api.MAX_PICTURE_BYTES", 16):
            resp = self._post(client, "big.jpg", b"\xff\xd8" + b"\x00" * 20, "image/jpeg")
        assert resp.status_code == 413
        assert resp.json()["detail"] == "This file is 0.0 MB. Cayenne takes files up to 0 MB."

    def test_the_type_is_refused_before_the_size(self, client: TestClient) -> None:
        with patch("recipeparser.adapters.recipe_images_api.MAX_PICTURE_BYTES", 16):
            resp = self._post(client, "menu.pdf", b"\x00" * 17, "application/pdf")
        assert resp.status_code == 422

    def test_a_recipe_the_caller_does_not_own_is_a_404_and_nothing_is_stored(self, client: TestClient) -> None:
        sb = _service_client(owned=False)
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            resp = self._post(client, "dinner.jpg", b"\xff\xd8", "image/jpeg")
        assert resp.status_code == 404
        # 404 rather than 403 (the _owned_controller rule), and the picture of a
        # recipe the caller does not own is never written.
        store_cls.return_value.put.assert_not_called()

    def test_a_generated_picture_is_marked(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = "https://x.supabase.co/storage/v1/object/public/recipe-images/r.jpg"
            resp = self._post(client, "generated.jpg", b"\xff\xd8\xff\xe0", "image/jpeg", source="generated")
        assert resp.status_code == 200
        assert _updated_column(sb) == {"image_url": resp.json()["image_url"], "image_source": "generated"}

    def test_a_plain_upload_over_a_generated_picture_writes_image_source_null(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = "https://x.supabase.co/storage/v1/object/public/recipe-images/r.jpg"
            resp = self._post(client, "photo.jpg", b"\xff\xd8\xff\xe0", "image/jpeg")
        assert resp.status_code == 200
        assert _updated_column(sb)["image_source"] is None

    def test_an_unknown_source_is_a_422_before_anything_is_stored(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            resp = self._post(client, "photo.jpg", b"\xff\xd8\xff\xe0", "image/jpeg", source="camera")
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Unknown picture source 'camera'."
        store_cls.return_value.put.assert_not_called()
        sb.table.return_value.update.assert_not_called()

    def test_a_storage_failure_is_a_503_and_the_row_is_left_alone(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.return_value = None   # no store configured
            resp = self._post(client, "dinner.jpg", b"\xff\xd8", "image/jpeg")
        assert resp.status_code == 503
        sb.table.return_value.update.assert_not_called()

    def test_a_raised_storage_error_is_a_503_and_the_row_is_left_alone(self, client: TestClient) -> None:
        from recipeparser.exceptions import ImageStoreError

        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            store_cls.return_value.put.side_effect = ImageStoreError("bucket unreachable")
            resp = self._post(client, "dinner.jpg", b"\xff\xd8", "image/jpeg")
        assert resp.status_code == 503
        assert resp.json()["detail"] == "Could not store the picture."
        sb.table.return_value.update.assert_not_called()

    def test_no_supabase_configured_is_a_503(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=None):
            resp = self._post(client, "dinner.jpg", b"\xff\xd8", "image/jpeg")
        assert resp.status_code == 503

    def test_delete_nulls_the_column_and_removes_every_object(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            resp = client.delete(f"/recipes/{_RECIPE_ID}/image")
        assert resp.status_code == 200
        assert resp.json() == {"image_url": None}
        assert _updated_column(sb) == {"image_url": None, "image_source": None}
        store_cls.return_value.remove.assert_called_once_with(_RECIPE_ID)

    def test_delete_on_a_recipe_the_caller_does_not_own_is_a_404(self, client: TestClient) -> None:
        sb = _service_client(owned=False)
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_IMAGE_STORE) as store_cls:
            resp = client.delete(f"/recipes/{_RECIPE_ID}/image")
        assert resp.status_code == 404
        store_cls.return_value.remove.assert_not_called()


_GENERATE = "recipeparser.adapters.recipe_images_api.generate_picture"


def _png_bytes() -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 120, 10)).save(buf, "PNG")
    return buf.getvalue()


class TestGenerateRecipeImage:
    BODY = {"title": "Shakshuka", "description": "Eggs in spiced tomato", "ingredients": ["6 eggs", "1 can tomatoes"]}

    def _post(self, client: TestClient, body: Any = None, recipe_id: str = _RECIPE_ID) -> Any:
        return client.post(f"/recipes/{recipe_id}/image/generate", json=self.BODY if body is None else body)

    def test_returns_a_jpeg_and_writes_nothing(self, client: TestClient) -> None:
        sb = _service_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, return_value=(_png_bytes(), "image/png")) as gen:
            resp = self._post(client)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.headers["cache-control"] == "no-store"
        assert resp.content[:3] == b"\xff\xd8\xff"
        prompt = gen.call_args.args[1]
        assert "Title: Shakshuka" in prompt and "- 6 eggs" in prompt
        sb.table.return_value.update.assert_not_called()

    def test_a_recipe_the_caller_does_not_own_is_a_404_before_any_gemini_call(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client(owned=False)), patch(_CLIENT) as get_client, \
             patch(_GENERATE) as gen:
            resp = self._post(client)
        assert resp.status_code == 404
        get_client.assert_not_called()
        gen.assert_not_called()

    def test_a_blank_title_is_a_422(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_GENERATE) as gen:
            resp = self._post(client, {"title": "   ", "ingredients": []})
        assert resp.status_code == 422
        assert resp.json()["detail"] == "A picture needs the recipe's title."
        gen.assert_not_called()

    def test_no_picture_is_a_422(self, client: TestClient) -> None:
        from recipeparser.core.picture_gen import NoPictureError
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, side_effect=NoPictureError("prompt blocked: SAFETY")):
            resp = self._post(client)
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Could not make a picture for this recipe."

    def test_no_key_is_a_503(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client()), \
             patch(_CLIENT, side_effect=RuntimeError("GOOGLE_API_KEY not found in environment")):
            resp = self._post(client)
        assert resp.status_code == 503
        assert resp.json()["detail"] == "Recipe AI is not configured to make pictures."

    def test_a_quota_error_is_a_503_that_says_busy(self, client: TestClient) -> None:
        from google.genai import errors as genai_errors
        quota = genai_errors.ClientError.__new__(genai_errors.ClientError)
        quota.code = 429
        quota.status = "RESOURCE_EXHAUSTED"
        quota.message = "quota"
        quota.args = ("quota",)
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, side_effect=quota):
            resp = self._post(client)
        assert resp.status_code == 503
        assert resp.json()["detail"] == "The picture service is busy. Try again in a minute."

    def test_a_server_error_is_a_503(self, client: TestClient) -> None:
        from google.genai import errors as genai_errors
        down = genai_errors.ServerError.__new__(genai_errors.ServerError)
        down.code = 503
        down.status = "UNAVAILABLE"
        down.message = "unavailable"
        down.args = ("unavailable",)
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, side_effect=down):
            resp = self._post(client)
        assert resp.status_code == 503
        assert resp.json()["detail"] == "The picture service is unavailable. Try again later."

    def test_a_timeout_is_a_504(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, side_effect=httpx.ReadTimeout("slow")):
            resp = self._post(client)
        assert resp.status_code == 504
        assert resp.json()["detail"] == "Making the picture took too long. Try again."

    def test_a_transport_error_is_a_503(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT, return_value=MagicMock()), \
             patch(_GENERATE, side_effect=httpx.ConnectError("down")):
            resp = self._post(client)
        assert resp.status_code == 503
        assert resp.json()["detail"] == "The picture service is unavailable. Try again later."

    def test_too_many_ingredients_is_a_422_before_any_gemini_call(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_service_client()), patch(_CLIENT) as get_client, \
             patch(_GENERATE) as gen:
            resp = self._post(client, {"title": "Shakshuka", "ingredients": ["egg"] * 201})
        assert resp.status_code == 422
        get_client.assert_not_called()
        gen.assert_not_called()


class TestSelectPictureType:
    def test_the_extension_decides_over_a_mislabeled_content_type(self) -> None:
        assert _select_picture_type("dinner.png", "image/jpeg") == "image/png"

    def test_the_content_type_is_used_when_there_is_no_extension(self) -> None:
        assert _select_picture_type("clipboard", "image/png") == "image/png"

    def test_jpg_and_jpeg_are_one_type(self) -> None:
        assert _select_picture_type("a.jpeg", "") == _select_picture_type("b.jpg", "") == "image/jpeg"

    def test_an_unknown_file_raises_the_sentence_the_client_shows(self) -> None:
        with pytest.raises(ValueError, match=r"can't use \.docx files as a picture"):
            _select_picture_type("menu.docx", "image/jpeg")

    def test_no_extension_and_no_usable_content_type_raises(self) -> None:
        with pytest.raises(ValueError, match="can't use this file as a picture"):
            _select_picture_type("clipboard", "application/octet-stream")


class TestVersionedUrl:
    def test_a_plain_url_takes_a_query(self) -> None:
        assert _versioned("https://x/r.jpg", 7) == "https://x/r.jpg?v=7"

    def test_a_url_that_already_has_a_query_takes_a_parameter(self) -> None:
        # get_public_url() has been seen to return a trailing "?"; either way the
        # stamp must not orphan the parameters already there.
        assert _versioned("https://x/r.jpg?token=a", 7) == "https://x/r.jpg?token=a&v=7"


# ===========================================================================
# Section 10 — the job's error_message names the user's file or URL
# ===========================================================================

class TestUnreadableInputMessages:
    """A reader's refusal is a predicate about the input ("is DRM-protected…"),
    so the job row reads "<the user's filename> is DRM-protected…". Anything
    else that fails keeps the "<name>: <error>" shape. Neither ever shows the
    server's temp path."""

    def _finalized(self, monkeypatch: Any) -> dict[str, Any]:
        captured: dict[str, Any] = {}
        monkeypatch.setattr(
            "recipeparser.adapters.api._job_rows.finalize",
            lambda job_id, payload: captured.update(payload),
        )
        return captured

    def _drain(self, job_id: str) -> None:
        _QUEUED.run(job_id)

    def _upload_epub(self, tc: TestClient) -> str:
        resp = tc.post(
            "/jobs/file",
            files={"file": ("The Minimalist Cooks Dinner.epub", io.BytesIO(b"PK\x03\x04"), "application/epub+zip")},
        )
        assert resp.status_code == 202
        return resp.json()["job_id"]

    def test_a_readers_refusal_is_prefixed_with_the_filename(self, monkeypatch: Any) -> None:
        from recipeparser.exceptions import EpubExtractionError

        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.EpubReader") as reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            reader_cls.return_value.read.side_effect = EpubExtractionError(
                "is DRM-protected: its chapters are encrypted and cannot be read."
            )
            self._drain(self._upload_epub(tc))

        assert captured["status"] == "error"
        assert captured["error_message"] == (
            "The Minimalist Cooks Dinner.epub is DRM-protected: its chapters are encrypted and cannot be read."
        )

    def test_any_other_failure_keeps_the_name_colon_error_shape(self, monkeypatch: Any) -> None:
        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()
        with stack, \
             patch("recipeparser.io.formats.EpubReader") as reader_cls, \
             TestClient(app, raise_server_exceptions=False) as tc:
            reader_cls.return_value.read.side_effect = RuntimeError("boom")
            self._drain(self._upload_epub(tc))

        assert captured["error_message"] == "The Minimalist Cooks Dinner.epub: boom"

    def test_a_url_job_fetches_through_url_reader(self, monkeypatch: Any) -> None:
        """RecipeParser#57, Fix Roadmap F-014: POST /jobs kept its own copy of UrlReader's Jina fetch,
        so #54's reader fix was dead code on the live path until #55 copied it. A refusal only the
        reader knows must reach the job. The picture download (page_get) is stubbed to fail, so this test
        fails, not reaches the network, if the import tries a picture."""
        from unittest.mock import AsyncMock

        from recipeparser.exceptions import UrlFetchError
        from recipeparser.io.readers.url import PageMeta

        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()

        with stack, \
             patch("recipeparser.adapters.page_fetch.page_get", side_effect=AssertionError("no picture is fetched")), \
             patch("recipeparser.adapters.ingest_jobs.fetch_page_meta",
                   new=AsyncMock(return_value=PageMeta(None, None))), \
             patch("recipeparser.io.readers.url.UrlReader.read",
                   side_effect=UrlFetchError("is refused by a rule only the reader knows.")), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://example.com/recipe"})
            assert resp.status_code == 202
            self._drain(resp.json()["job_id"])

        assert captured["status"] == "error"
        assert captured["error_message"] == "https://example.com/recipe is refused by a rule only the reader knows."

    def test_a_url_that_cannot_be_fetched_is_named_in_one_sentence(self, monkeypatch: Any) -> None:
        import requests

        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()

        class _Response:
            status_code = 404
            text = ""

            def raise_for_status(self) -> None:
                raise requests.HTTPError("404", response=MagicMock(status_code=404))

        with stack, \
             page_gets(return_value=_Response()), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://example.com/gone"})
            assert resp.status_code == 202
            self._drain(resp.json()["job_id"])

        assert captured["status"] == "error"
        assert captured["error_message"] == "https://example.com/gone could not be fetched (HTTP 404)."
        # Not a refusal: nothing for the client to name (F-480).
        assert captured["error_reason"] is None

    def test_a_url_blocked_by_bot_protection_is_named_in_one_sentence(self, monkeypatch: Any) -> None:
        """
        Through UrlReader, since RecipeParser#57 (Fix Roadmap F-014): the
        endpoint's own copy of the Jina fetch, which needed this check copied
        into it by #55, is gone. Regression for thewoksoflife.com, 2026-09-24: Jina returned HTTP 200
        with a "Just a moment..." interstitial instead of raising, and the
        job silently finished as "0 recipes" instead of naming the block.
        """
        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()

        challenge_body = (
            "Title: Just a moment...\n\n"
            "URL Source: https://example.com/some-recipe\n\n"
            "Markdown Content:\n"
            "**Requested Host:**example.com  \n"
            "**Ray ID:**a4030a307d38d990  \n"
            "**Client IP:**2600:1900:0:2d12::1d00\n\n"
            "[Open Support Ticket](https://portal.example.com/tickets/new)\n\n"
            "Please include these details when opening a support ticket so "
            "we can quickly locate the challenged request."
        )

        class _Response:
            status_code = 200
            text = challenge_body

            def raise_for_status(self) -> None:
                return None

        with stack, \
             page_gets(return_value=_Response()), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://example.com/some-recipe"})
            assert resp.status_code == 202
            self._drain(resp.json()["job_id"])

        assert captured["status"] == "error"
        assert captured["error_message"] == (
            "https://example.com/some-recipe is blocked by the site's bot-protection challenge page. "
            "Open it in your browser, copy the recipe and paste its text in place of the link."
        )
        assert captured["error_reason"] == {"code": "site_blocked", "host": "example.com"}

    def test_a_site_that_refuses_automated_readers_says_to_paste_the_text(self, monkeypatch: Any) -> None:
        """
        seriouseats.com, 2026-10-02: Jina answered 451 and the site answered the
        server's direct fetch with a 402 (pay-per-crawl) while serving a browser.
        The job said only "could not be fetched (HTTP 451).", naming Jina's policy
        rather than the site's, and nothing about what would work.
        """
        import requests

        captured = self._finalized(monkeypatch)
        stack, _client, _pipeline = _patch_pipeline_and_writer()

        jina = MagicMock(status_code=451, text="blocked")
        jina.raise_for_status.side_effect = requests.HTTPError("451", response=jina)
        site = MagicMock(
            status_code=402, text="Payment Required", headers={"content-type": "text/html"}, url="https://example.com/soup",
            raw=urllib3.HTTPResponse(io.BytesIO(b"Payment Required"), preload_content=False),
        )

        with stack, \
             page_gets(side_effect=[jina, site]), \
             patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
             TestClient(app, raise_server_exceptions=False) as tc:
            resp = tc.post("/jobs", json={"url": "https://example.com/soup"})
            assert resp.status_code == 202
            self._drain(resp.json()["job_id"])

        assert captured["status"] == "error"
        assert captured["error_message"] == (
            "https://example.com/soup refuses automated readers (HTTP 402). "
            "Open it in your browser, copy the recipe and paste its text in place of the link."
        )
        # A typed reason (F-480): Cayenne names the site and offers a screenshot or the text.
        assert captured["error_reason"] == {"code": "site_blocked", "host": "example.com"}


class TestCors:
    """The preflight a browser sends before each verb this API answers.

    Server-side tests reach the endpoints directly and never see CORS, so a verb
    missing from `allow_methods` passes every one of them and still fails in the
    only place it matters. DELETE was missing when the picture endpoints shipped.
    """

    def _preflight(self, client: TestClient, method: str) -> Any:
        return client.options(
            "/recipes/r1/image",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": "authorization",
            },
        )

    @pytest.mark.parametrize("method", ["GET", "POST", "DELETE"])
    def test_every_verb_the_client_uses_survives_the_preflight(self, client: TestClient, method: str) -> None:
        resp = self._preflight(client, method)
        assert resp.status_code == 200, method
        assert method in resp.headers.get("access-control-allow-methods", ""), method

    def test_an_unlisted_verb_is_still_refused(self, client: TestClient) -> None:
        # The list is a list, not a wildcard: allow_credentials with "*" is
        # rejected by browsers, and this API writes to a user's library.
        resp = self._preflight(client, "PUT")
        assert "PUT" not in resp.headers.get("access-control-allow-methods", "")

    def test_generate_image_preflight(self, client: TestClient) -> None:
        resp = client.options(
            "/recipes/r1/image/generate",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert resp.status_code == 200
        assert "POST" in resp.headers.get("access-control-allow-methods", "")


# ===========================================================================
# Section 10 — GET/POST /recipes/{recipe_id}/image/page (Cayenne picture ways in, 2)
# ===========================================================================

import base64 as _b64  # noqa: E402
import time as _time  # noqa: E402

from recipeparser.adapters import api as _api  # noqa: E402
from recipeparser.adapters import recipe_images_api as _images_api  # noqa: E402
from recipeparser.adapters.ai_gate import AiGate  # noqa: E402
from recipeparser.adapters.page_fetch import PictureFetchError  # noqa: E402
from recipeparser.adapters.page_picture_token import sign, token_key, verify  # noqa: E402
from recipeparser.adapters.rate_limits import WINDOWS, RateLimiter  # noqa: E402
from recipeparser.exceptions import SiteRefusedError, UrlFetchError  # noqa: E402

_PAGE_HTML = "recipeparser.adapters.recipe_images_api.fetch_page_html"
_FETCH_PICTURE = "recipeparser.adapters.recipe_images_api.fetch_picture"
_PAGE_URL = "https://site.test/soup"
_COOK = "cook-1"
_NOT_SET_UP = "Pictures from the page is not set up."
_NOT_ON_OFFER = "That picture is no longer on offer; open the page's pictures again."
_NO_PAGE_PICTURES = "Couldn't get the page's pictures. Try again later, or choose a photo."


def _page_client(source_url: Optional[str] = _PAGE_URL, owned: bool = True) -> MagicMock:
    """A service client whose ownership read answers ``id, source_url``."""
    sb = _service_client(owned)
    select = sb.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value
    select.execute.return_value.data = [{"id": _RECIPE_ID, "source_url": source_url}] if owned else []
    profile = sb.table.return_value.select.return_value.eq.return_value.limit.return_value
    profile.execute.return_value.data = [{"base_language": "de"}]
    return sb


def _picture(width: int, height: int) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (200, 80, 20)).save(buf, "PNG")
    return buf.getvalue()


def _jpeg_size(data: bytes) -> tuple[int, int]:
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        assert im.format == "JPEG"
        return im.size


def _page(*srcs: str) -> str:
    return "<html><body>" + "".join(f'<img src="{s}" alt="">' for s in srcs) + "</body></html>"


class TestPagePictures:
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch: Any) -> Any:
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
        monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
        self.gate = AiGate(lambda: None)
        monkeypatch.setattr(_api, "_ai_gate", self.gate)
        app.dependency_overrides[_api.verify_supabase_jwt] = lambda: {"sub": _COOK}
        _images_api._looking.clear()
        yield
        app.dependency_overrides.pop(_api.verify_supabase_jwt, None)
        _images_api._looking.clear()

    def _get(self, client: TestClient, recipe_id: str = _RECIPE_ID) -> Any:
        return client.get(f"/recipes/{recipe_id}/image/page")

    def _post(self, client: TestClient, token: str, recipe_id: str = _RECIPE_ID) -> Any:
        return client.post(f"/recipes/{recipe_id}/image/page", json={"token": token})

    def test_get_404_before_fetch_for_another_cooks_recipe(self, client: TestClient, monkeypatch: Any) -> None:
        spend = MagicMock()
        monkeypatch.setattr(self.gate, "spend", spend)
        with patch(_SERVICE_CLIENT, return_value=_page_client(owned=False)), patch(_PAGE_HTML) as page, \
             patch(_FETCH_PICTURE) as fetch:
            resp = self._get(client)
        assert resp.status_code == 404
        page.assert_not_called()
        fetch.assert_not_called()
        spend.assert_not_called()

    def test_post_404_before_spend_for_another_cooks_recipe(self, client: TestClient, monkeypatch: Any) -> None:
        spend = MagicMock()
        monkeypatch.setattr(self.gate, "spend", spend)
        token = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg", now=_time.time())
        with patch(_SERVICE_CLIENT, return_value=_page_client(owned=False)), patch(_FETCH_PICTURE) as fetch:
            resp = self._post(client, token)
        assert resp.status_code == 404
        fetch.assert_not_called()
        spend.assert_not_called()

    @pytest.mark.parametrize("source_url", [None, "", "ftp://site.test/soup", "file:///etc/passwd"])
    def test_get_422_without_source_url(self, client: TestClient, source_url: Optional[str]) -> None:
        with patch(_SERVICE_CLIENT, return_value=_page_client(source_url)), patch(_PAGE_HTML) as page:
            resp = self._get(client)
        assert (resp.status_code, resp.json()["detail"]) == (422, "This recipe has no web page.")
        page.assert_not_called()

    @pytest.mark.parametrize("error", [
        UrlFetchError("could not be fetched (HTTP 500)."),
        SiteRefusedError("refuses automated readers (HTTP 403).", host="site.test"),
    ])
    def test_get_503_when_the_page_cannot_be_read(self, client: TestClient, error: Exception) -> None:
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, side_effect=error) as page:
            resp = self._get(client)
        assert (resp.status_code, resp.json()["detail"]) == (
            503, "Couldn't read the recipe's page. Try again later, or choose a photo.",
        )
        assert page.call_args.args == (_PAGE_URL, _images_api._PAGE_TIMEOUT_SECS)
        assert page.call_args.kwargs == {"base_language": "de", "total": _images_api.PAGE_READ_DEADLINE_S}

    @pytest.mark.parametrize("failure", ["empty", "error"])
    def test_503_before_a_slot_or_a_fetch_when_the_cooks_language_cannot_be_read(
        self, client: TestClient, monkeypatch: Any, failure: str,
    ) -> None:
        spend = MagicMock()
        monkeypatch.setattr(self.gate, "spend", spend)
        sb = _page_client()
        read = sb.table.return_value.select.return_value.eq.return_value.limit.return_value.execute
        if failure == "empty":
            read.return_value.data = []
        else:
            read.side_effect = httpx.ConnectError("down")
        token = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg", now=_time.time())
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_PAGE_HTML) as page, patch(_FETCH_PICTURE) as fetch:
            got, posted = self._get(client), self._post(client, token)
        for resp in (got, posted):
            assert (resp.status_code, resp.json()["detail"]) == (
                503, "Your language setting could not be read. Try again later.",
            )
        page.assert_not_called()
        fetch.assert_not_called()
        spend.assert_not_called()

    def test_get_502_when_every_candidate_fails(self, client: TestClient) -> None:
        html = _page("/a.jpg", "/b.jpg")
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=PictureFetchError("could not be downloaded: 403", "refused")) as fetch:
            resp = self._get(client)
        assert resp.status_code == 502
        assert resp.json() == {"detail": _NO_PAGE_PICTURES}
        assert [c.args[0] for c in fetch.call_args_list] == ["https://site.test/a.jpg", "https://site.test/b.jpg"]

    def test_get_200_empty_when_page_has_no_pictures(self, client: TestClient) -> None:
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value="<p>Soup.</p>"), \
             patch(_FETCH_PICTURE) as fetch:
            resp = self._get(client)
        assert resp.status_code == 200
        assert resp.json() == {"pictures": [], "missed": 0}
        assert resp.headers["cache-control"] == "no-store"
        fetch.assert_not_called()

    def test_get_counts_missed(self, client: TestClient) -> None:
        html = (
            '<html><head><meta property="og:image" content="https://site.test/hero.jpg"></head>'
            '<body><img src="/gone.jpg"><img src="/broken.jpg"></body></html>'
        )

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            if url.endswith("gone.jpg"):
                raise PictureFetchError("could not be downloaded: 404", "not_found")
            if url.endswith("broken.jpg"):
                return b"not a picture at all", "image/jpeg"
            return _picture(800, 600), "image/png"

        sb = _page_client()
        with patch(_SERVICE_CLIENT, return_value=sb), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch):
            resp = self._get(client)
        assert resp.status_code == 200
        assert resp.headers["cache-control"] == "no-store"
        body = resp.json()
        assert body["missed"] == 2
        assert len(body["pictures"]) == 1
        picture = body["pictures"][0]
        assert _jpeg_size(_b64.b64decode(picture["preview"])) == (320, 240)
        assert verify(token_key(), picture["token"], recipe_id=_RECIPE_ID, user_id=_COOK, now=_time.time()) == (
            "https://site.test/hero.jpg"
        )
        sb.table.return_value.select.assert_any_call("id, source_url")
        sb.table.return_value.update.assert_not_called()

    def test_get_refuses_a_private_hop_on_the_direct_fallback(self, client: TestClient, monkeypatch: Any) -> None:
        monkeypatch.setenv("PAGE_FETCH_PROXY", "http://100.70.123.60:8888")
        hop = MagicMock(status_code=302, headers={"location": "http://10.0.0.1/soup.jpg"})
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=_page("/a.jpg")), \
             patch(
                 "recipeparser.io.readers.guarded_fetch._resolves_to_public",
                 side_effect=lambda host: host != "10.0.0.1",
             ), \
             page_gets(
                   side_effect=[requests.exceptions.ProxyError("proxy down"), hop]) as get:
            resp = self._get(client)
        assert (resp.status_code, resp.json()["detail"]) == (502, _NO_PAGE_PICTURES)
        assert [(c.args[0], c.kwargs["proxies"]) for c in get.call_args_list] == [
            ("https://site.test/a.jpg", {"http": "http://100.70.123.60:8888", "https": "http://100.70.123.60:8888"}),
            ("https://site.test/a.jpg", None),
        ]

    def test_get_counts_a_malformed_redirect_as_missed(self, client: TestClient) -> None:
        def get(url: str, **kwargs: Any) -> Any:
            if url.endswith("bad.jpg"):
                return MagicMock(status_code=302, headers={"location": "http://[bad/x"})
            real = requests.Response()
            real.status_code = 200
            real.headers["content-type"] = "image/png"
            real.raw = urllib3.HTTPResponse(io.BytesIO(_picture(40, 30)), preload_content=False)
            return real

        with patch(_SERVICE_CLIENT, return_value=_page_client()), \
             patch(_PAGE_HTML, return_value=_page("/bad.jpg", "/ok.jpg")), \
             patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
             page_gets(side_effect=get):
            resp = self._get(client)
        assert resp.status_code == 200
        body = resp.json()
        assert (body["missed"], len(body["pictures"])) == (1, 1)

    def test_get_reads_the_page_s_pictures_off_the_event_loop(self, client: TestClient) -> None:
        import threading

        threads: list = []
        real = _images_api._page_candidates

        def candidates(html: str, source_url: str) -> list:
            threads.append(threading.current_thread())
            return real(html, source_url)

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value="<p>Soup.</p>"), \
             patch.object(_images_api, "_page_candidates", side_effect=candidates):
            assert self._get(client).status_code == 200
        assert len(threads) == 1
        # TestClient runs the app's loop in a thread of its own: the parse is on neither that nor this one.
        assert threads[0] is not threading.main_thread()
        assert threads[0].name.startswith("asyncio_")

    def test_get_second_in_flight_is_429(self, client: TestClient, monkeypatch: Any) -> None:
        spend = MagicMock()
        monkeypatch.setattr(self.gate, "spend", spend)
        _images_api._looking.add(_COOK)
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML) as page:
            resp = self._get(client)
        assert (resp.status_code, resp.json()["detail"]) == (429, "Already looking at the page's pictures.")
        page.assert_not_called()
        spend.assert_not_called()

        _images_api._looking.clear()
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, side_effect=UrlFetchError("x")):
            assert self._get(client).status_code == 503
        assert _images_api._looking == set()
        spend.assert_called_once_with("page_pictures", _COOK)

    def test_get_spends_for_exempt_cooks(self, client: TestClient, monkeypatch: Any) -> None:
        sb = MagicMock()

        def table(name: str) -> MagicMock:
            q = MagicMock()
            q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = (
                [{"paused": True}] if name == "ai_settings"
                else [{"recipe_cap": 5, "exempt": True, "allowance_left": None}]
            )
            return q

        sb.table.side_effect = table
        gate = AiGate(lambda: sb)
        gate.limits = RateLimiter(windows={**WINDOWS, "page_pictures": (1, 1)})
        monkeypatch.setattr(_api, "_ai_gate", gate)
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value="<p>Soup.</p>"):
            assert self._get(client).status_code == 200
            resp = self._get(client)
        assert resp.status_code == 429
        assert resp.json()["detail"].startswith("You can look at the page's pictures again in ")
        assert int(resp.headers["retry-after"]) > 0

    def test_post_422_for_expired_token(self, client: TestClient) -> None:
        expired = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg",
                       now=_time.time() - 3600)
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_FETCH_PICTURE) as fetch:
            resp = self._post(client, expired)
        assert (resp.status_code, resp.json()["detail"]) == (422, _NOT_ON_OFFER)
        fetch.assert_not_called()

    def test_post_returns_jpeg_no_store(self, client: TestClient) -> None:
        token = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg", now=_time.time())
        sb = _page_client()
        with patch(_SERVICE_CLIENT, return_value=sb), \
             patch(_FETCH_PICTURE, return_value=(_picture(3200, 1600), "image/png")) as fetch:
            resp = self._post(client, token)
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        assert resp.headers["cache-control"] == "no-store"
        assert _jpeg_size(resp.content) == (1600, 800)
        fetch.assert_called_once_with(
            "https://site.test/a.jpg", base_language="de", timeout=30, total=_images_api.PICK_DEADLINE_S
        )
        sb.table.return_value.update.assert_not_called()

    def test_post_502_when_the_picture_cannot_be_had(self, client: TestClient) -> None:
        token = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg", now=_time.time())
        for outcome in (
            PictureFetchError("could not be downloaded: 404", "not_found"),
            (b"not a picture", "image/jpeg"),
        ):
            mock = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
            with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_FETCH_PICTURE, **mock):
                resp = self._post(client, token)
            assert (resp.status_code, resp.json()["detail"]) == (
                502, "Couldn't get that picture from the page. Try another one.",
            )

    def test_endpoints_503_without_key(self, client: TestClient, monkeypatch: Any) -> None:
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        with patch(_SERVICE_CLIENT, return_value=_page_client()) as service:
            got = self._get(client)
            posted = self._post(client, "anything")
        assert (got.status_code, got.json()["detail"]) == (503, _NOT_SET_UP)
        assert (posted.status_code, posted.json()["detail"]) == (503, _NOT_SET_UP)
        service.assert_not_called()

    @pytest.mark.parametrize("signed_for", [
        {"recipe_id": "22222222-2222-2222-2222-222222222222", "user_id": _COOK},
        {"recipe_id": _RECIPE_ID, "user_id": "cook-2"},
    ], ids=["another-recipe", "another-cook"])
    def test_post_422_for_a_token_signed_for_another_recipe_or_cook(
        self, client: TestClient, signed_for: dict,
    ) -> None:
        token = sign(token_key(), url="https://site.test/a.jpg", now=_time.time(), **signed_for)
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_FETCH_PICTURE) as fetch:
            resp = self._post(client, token)
        assert (resp.status_code, resp.json()["detail"]) == (422, _NOT_ON_OFFER)
        fetch.assert_not_called()

    # --- Fix round 1 -------------------------------------------------------

    def test_get_answers_at_the_preview_deadline_with_the_slow_ones_missed(
        self, client: TestClient, monkeypatch: Any,
    ) -> None:
        monkeypatch.setattr(_images_api, "PREVIEW_DEADLINE_S", 0.5)
        html = _page("/first.jpg", "/slow.jpg", "/second.jpg")

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            if url.endswith("slow.jpg"):
                await asyncio.sleep(30)
            elif url.endswith("first.jpg"):
                await asyncio.sleep(0.1)  # finishes after second.jpg; the answer keeps the page's order
            return _picture(40, 30), "image/png"

        started = _time.monotonic()
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch):
            resp = self._get(client)
        assert _time.monotonic() - started < 5
        assert resp.status_code == 200
        body = resp.json()
        assert body["missed"] == 1
        offered = [
            verify(token_key(), p["token"], recipe_id=_RECIPE_ID, user_id=_COOK, now=_time.time())
            for p in body["pictures"]
        ]
        assert offered == ["https://site.test/first.jpg", "https://site.test/second.jpg"]
        assert _images_api._looking == set()

    def test_get_answers_the_503_at_the_page_read_deadline(self, client: TestClient, monkeypatch: Any) -> None:
        monkeypatch.setattr(_images_api, "PAGE_READ_DEADLINE_S", 0.2)

        def slow_page(url: str, timeout: float, *, base_language: str, total: float) -> str:
            _time.sleep(1.5)
            return "<p>late</p>"

        async def get() -> tuple[Any, float, set]:
            # Our own loop, not TestClient's: TestClient's per-request loop waits for the page's thread at
            # shutdown, which would hide when the answer was sent.
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
                started = _time.monotonic()
                resp = await ac.get(f"/recipes/{_RECIPE_ID}/image/page")
                return resp, _time.monotonic() - started, set(_images_api._looking)

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, side_effect=slow_page):
            resp, elapsed, looking = asyncio.run(get())
        assert elapsed < 1.0
        assert (resp.status_code, resp.json()["detail"]) == (
            503, "Couldn't read the recipe's page. Try again later, or choose a photo.",
        )
        assert looking == set()

    def test_get_fetches_at_most_four_previews_at_once(self, client: TestClient) -> None:
        html = _page(*(f"/p{i}.jpg" for i in range(8)))
        active, peak, timeouts, totals = [0], [0], [], []

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            timeouts.append(timeout)
            totals.append(total)
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            await asyncio.sleep(0.05)
            active[0] -= 1
            return _picture(40, 30), "image/png"

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch):
            resp = self._get(client)
        assert resp.status_code == 200
        assert len(resp.json()["pictures"]) == 8
        assert peak[0] == 4
        assert timeouts == [10] * 8
        # Each download is given what is left of the previews' deadline as its whole budget.
        assert all(_images_api.PREVIEW_DEADLINE_S - 5 < total <= _images_api.PREVIEW_DEADLINE_S for total in totals)
        assert totals[-1] < totals[0]

    def test_get_a_page_address_with_a_newline_is_no_candidate(self, client: TestClient) -> None:
        html = (
            '<html><head><meta property="og:image" content="https://a.test/b&#10;c.jpg"></head>'
            '<body><img src="https://a.test/d&#10;e.jpg"></body></html>'
        )
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE) as fetch:
            resp = self._get(client)
        assert resp.status_code == 200
        assert resp.json() == {"pictures": [], "missed": 0}
        fetch.assert_not_called()

    def test_get_offers_only_web_addresses(self, client: TestClient) -> None:
        html = '<img src="about:blank"><img src="javascript:void(0)"><img src="blob:https://site.test/1">'
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE) as fetch:
            resp = self._get(client)
        assert resp.status_code == 200
        assert resp.json() == {"pictures": [], "missed": 0}
        fetch.assert_not_called()

    def test_get_skips_an_address_over_2048_characters(self, client: TestClient) -> None:
        long_src = "/" + "a" * 2100 + ".jpg"
        html = _page(long_src, "/ok.jpg")

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            return _picture(40, 30), "image/png"

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch) as fetched:
            resp = self._get(client)
        assert resp.status_code == 200
        assert [c.args[0] for c in fetched.call_args_list] == ["https://site.test/ok.jpg"]
        body = resp.json()
        assert body["missed"] == 0
        assert all(len(p["token"]) <= 4096 for p in body["pictures"])

    # --- Fix round 2 -------------------------------------------------------

    def test_get_skips_an_address_whose_escaped_length_is_over_2048(self, client: TestClient) -> None:
        wide = "https://site.test/" + "é" * 400 + ".jpg"  # 422 characters, 2422 once JSON-escaped
        assert len(wide) <= 2048 < len(json.dumps(wide))
        html = f'<img src="{wide}"><img src="/ok.jpg">'

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            return _picture(40, 30), "image/png"

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch) as fetched:
            resp = self._get(client)
        assert resp.status_code == 200
        assert [c.args[0] for c in fetched.call_args_list] == ["https://site.test/ok.jpg"]

    def test_get_an_over_long_address_does_not_use_one_of_the_eight(self, client: TestClient) -> None:
        html = (
            '<html><head><meta property="og:image" content="https://site.test/' + "a" * 2100 + '.jpg"></head>'
            "<body>" + "".join(f'<img src="/p{i}.jpg">' for i in range(8)) + "</body></html>"
        )

        async def fetch(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            return _picture(40, 30), "image/png"

        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_PAGE_HTML, return_value=html), \
             patch(_FETCH_PICTURE, side_effect=fetch):
            resp = self._get(client)
        assert resp.status_code == 200
        assert len(resp.json()["pictures"]) == 8

    def test_post_502_at_the_pick_deadline(self, client: TestClient, monkeypatch: Any) -> None:
        monkeypatch.setattr(_images_api, "PICK_DEADLINE_S", 0.2)
        token = sign(token_key(), recipe_id=_RECIPE_ID, user_id=_COOK, url="https://site.test/a.jpg", now=_time.time())

        async def slow(url: str, *, base_language: str, timeout: float, total: float) -> tuple[bytes, str]:
            await asyncio.sleep(30)
            return _picture(40, 30), "image/png"

        started = _time.monotonic()
        with patch(_SERVICE_CLIENT, return_value=_page_client()), patch(_FETCH_PICTURE, side_effect=slow):
            resp = self._post(client, token)
        assert _time.monotonic() - started < 5
        assert (resp.status_code, resp.json()["detail"]) == (
            502, "Couldn't get that picture from the page. Try another one.",
        )
