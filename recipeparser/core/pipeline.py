"""
recipeparser/core/pipeline.py — RecipePipeline orchestrator.

Phase 4 of the PIPELINE_REFACTOR.  Replaces the monolithic ``process_epub()``
function with a clean, testable orchestrator that:

  - Routes each Chunk through the correct stage sequence based on InputType
  - Enforces per-chunk error boundaries (one bad chunk never aborts the batch)
  - Calls on_progress after every chunk (success or failure)
  - Respects pause/cancel signals from PipelineController
  - Acquires GlobalRateLimiter slots before every Gemini API call
  - Processes chunks in parallel via ThreadPoolExecutor

TID rule: this module lives in ``core/`` and therefore MUST NOT import from
``recipeparser.io`` or ``recipeparser.adapters``.
"""
from __future__ import annotations

import contextvars
import dataclasses
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

from recipeparser.core import job_signal
from recipeparser.core.citation import Citation, host_of, resolve_citation, source_citation
from recipeparser.core.durations import Span, duration_columns
from recipeparser.core.fsm import PipelineController
from recipeparser.core.language import (
    UNDETERMINED,
    ChunkLanguage,
    checking_convention,
    chunk_language,
    is_readable_language,
    reading_convention,
    recipe_language,
    restored_region,
)
from recipeparser.core.measure_facts import normalised_text
from recipeparser.core.models import Chunk, InputType, RestoreFields, SourceMeta
from recipeparser.core.picture_check import AskFood
from recipeparser.core.picture_loss import LostPicture
from recipeparser.core.ports import CategorySource, ImageStore
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_pictures import RecipePictures, chunk_photo
from recipeparser.core.roles import ROLE_KEYS, RoleAnswer, judge
from recipeparser.core.servings import servings_for_restore
from recipeparser.core.stages.assemble import assemble
from recipeparser.core.stages.embed import embed
from recipeparser.core.stages.extract import extract
from recipeparser.core.stages.refine import refine
from recipeparser.core.stages.tag import TAG_BATCH_SIZE, JudgeRun, RolesFn, TagFailure, judge_roles, tag_batch
from recipeparser.core.video import StatedVideo
from recipeparser.core.yields import YIELD_KINDS
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.gemini import categorize_batch
from recipeparser.models import (
    SOURCE_TEXT_COLUMNS,
    CayenneRecipe,
    CayenneRefinement,
    IngestResponse,
    RecipeExtraction,
)

log = logging.getLogger(__name__)

# Maximum number of concurrent Gemini API calls.
MAX_CONCURRENT_API_CALLS: int = 4

# The skip reason of a Cayenne restore entry that reached the pipeline with no recipe to restore.
_NO_RESTORE_DATA = "the restore entry held no recipe data"


class ChunkResult(NamedTuple):
    """What one chunk produced, and the skip reason of each recipe EXTRACT dropped (D2).

    ``losses`` holds, aligned with ``results``, the pictures each recipe's kept attempt lost;
    ``chunk_losses`` the pictures the chunk itself lost before its stages (Cayenne F-1081).
    The defaults are empty tuples, so no chunk's result can share a list with another's.
    """

    results: List[IngestResponse]
    skipped: List[str]
    losses: Sequence[Sequence[LostPicture]] = ()
    chunk_losses: Sequence[LostPicture] = ()


class _QuotaStopped(Exception):
    """A chunk that never started because the daily quota had already stopped the run (#161)."""


class _ChunkFailed(Exception):
    """A chunk that failed after EXTRACT named its drops, carrying them so they are still reported (D2)."""

    def __init__(self, cause: Exception, skipped: List[str]) -> None:
        super().__init__(str(cause))
        self.cause = cause
        self.skipped = skipped


def chunk_stages(chunk: Chunk) -> List[str]:
    """The ordered stage names to run for ``chunk`` (the table in ``RecipePipeline._get_stages``)."""
    if chunk.skip_reason is not None:
        return []                        # a skipped line: no stage, no model call (D6)
    if chunk.input_type == InputType.PAPRIKA_CAYENNE:
        if chunk.pre_parsed_embedding is not None:
            return ["ASSEMBLE"]          # $0 — skip all Gemini calls
        return ["EMBED", "ASSEMBLE"]     # Only embed: skip extract, refine and tag
    # URL, PDF, EPUB, IMAGE, PAPRIKA_LEGACY, MELA, RECIPE_KEEPER, PLAN_TO_EAT, JSON_LD, COPY_ME_THAT — full pipeline
    return ["EXTRACT", "REFINE", "EMBED", "ASSEMBLE", "TAG"]


def chunk_needs_ai(chunk: Chunk) -> bool:
    """True when the chunk's recipe is made by the model (REFINE runs): the decision behind ``ai_processed``.

    Not ``pre_parsed is None``: a Cayenne chunk without ``pre_parsed`` still takes no
    REFINE, and a non-Cayenne chunk with one still does.
    """
    return "REFINE" in chunk_stages(chunk)


def chunk_calls_ai(chunk: Chunk) -> bool:
    """True when any stage of the chunk calls Gemini: EXTRACT, REFINE, EMBED and TAG do, ASSEMBLE does not.

    The kill switch covers all of these; only a chunk that ``chunk_needs_ai`` (REFINE) counts against the cap.
    """
    return any(stage != "ASSEMBLE" for stage in chunk_stages(chunk))


class RecipePipeline:
    """
    Orchestrator that processes a list of Chunks through the appropriate
    stage sequence and returns a list of IngestResponse objects.

    Stage routing (§4.2 of PIPELINE_REFACTOR.md):
      - PAPRIKA_CAYENNE + embedding present  → ['ASSEMBLE']          ($0)
      - PAPRIKA_CAYENNE + no embedding       → ['EMBED', 'ASSEMBLE'] (1 call)
      - All other types                      → full pipeline          (3 calls)

    Error handling:
      Each chunk is processed inside an isolated try/except.  A failed chunk
      is logged and skipped — it never aborts the batch.  on_progress is
      called after every chunk regardless of success or failure.

    Thread safety:
      Chunks are processed in parallel via ThreadPoolExecutor.  The
      GlobalRateLimiter singleton serialises Gemini API slots across all
      concurrent workers and pipeline instances.
    """

    def __init__(
        self,
        client: Any,
        controller: PipelineController,
        category_source: CategorySource,
        concurrency: int = MAX_CONCURRENT_API_CALLS,
        rpm: Optional[int] = None,
        image_store: Optional[ImageStore] = None,
        categorize_fn: Optional[Callable[..., Dict[str, List[str]]]] = None,
        picture_source: Optional[Any] = None,
        food_check: Optional[AskFood] = None,
        decisions_client: Optional[Any] = None,
    ) -> None:
        """
        Args:
            client:             An initialised ``google.genai.Client`` instance.
            controller:         A ``PipelineController`` FSM for pause/cancel/checkpoint.
            category_source:    A ``CategorySource`` implementation for taxonomy loading.
            concurrency:        Maximum number of parallel chunk workers.
            rpm:                Optional RPM override for the GlobalRateLimiter.
                                Only honoured on the first instantiation of the singleton.
            image_store:        Optional ImageStore for chunks that carry raw
                                image bytes.  Without one those bytes are
                                dropped, which is what shipped before.
            categorize_fn:      The TAG stage's model call, ``gemini.categorize_batch``
                                by default; a test passes a fake.
            picture_source:     Optional bucket-picture source (``owns(url)`` and
                                ``download(url)``, which raises ``ImageStoreError``
                                when the copy fails): a Cayenne restore whose export
                                names a picture without carrying its bytes has it
                                copied into the new account.  Without one the
                                address is kept as it is.
            food_check:         Optional model call asked whether a picture is food
                                (``core.picture_check``, Cayenne F-209), once per
                                picture before it is stored: a book's photo and a
                                Paprika entry's. A picture that is not food is not
                                stored and does not ride the result. A Cayenne
                                restore's picture is not asked about. Without one
                                every picture is kept, which is what shipped before.
            decisions_client:   Optional ``decisions.DecisionsClient``: TAG asks it
                                whether each recipe is a dish, a component or both
                                (``core.roles``). Without one no recipe is judged.
        """
        self._decisions_client = decisions_client
        self._client = client
        self._controller = controller
        self._category_source = category_source
        self._cap = max(1, concurrency)
        self._categorize_fn = categorize_fn or categorize_batch
        # Initialise (or retrieve) the process-level rate limiter.
        if rpm is not None:
            self._limiter = GlobalRateLimiter(rpm=rpm)
        else:
            self._limiter = GlobalRateLimiter()
        # The food check, book-photo choice, storing and restore copy, and lost-picture count.
        self._pictures = RecipePictures(
            limiter=self._limiter,
            image_store=image_store,
            picture_source=picture_source,
            food_check=food_check,
        )

    # ──────────────────────────────────────────────────────────────────────────
    # Public API
    # ──────────────────────────────────────────────────────────────────────────

    def run(
        self,
        chunks: List[Chunk],
        on_progress: Optional[Callable[[str, int, int], None]] = None,
        user_id: str = "",
        *,
        on_result: Optional[Callable[[IngestResponse, bool], Optional[bool]]] = None,
        on_skip: Optional[Callable[[Chunk, str, int], None]] = None,
        on_tags: Optional[Callable[[IngestResponse], None]] = None,
        on_tag_failed: Optional[Callable[[TagFailure], None]] = None,
        on_picture_lost: Optional[Callable[[LostPicture], None]] = None,
        base_language: str,
    ) -> List[IngestResponse]:
        """
        Process all chunks and return successfully assembled IngestResponse objects.

        Args:
            chunks:      List of Chunk objects produced by a reader.
            on_progress: Optional callback ``(stage, completed, total) -> None``
                         fired after every chunk (success or failure).
            user_id:     The authenticated user's UUID, forwarded to the
                         CategorySource for taxonomy loading.
            on_result:   Optional callback fired once per assembled recipe, in
                         completion order, from this thread.  Lets a caller
                         persist results as they arrive instead of after the
                         whole batch.  The second argument is True when REFINE
                         ran for the recipe's chunk (AI processed it) and False
                         for a Cayenne restore (AI caps D3).  Returning
                         ``False`` (exactly) means the recipe was not written,
                         so it is not queued for TAG; ``None``/``True`` keep it.
            on_skip:     Optional callback ``(chunk, reason, index) -> None``
                         fired for every chunk that produced no result because
                         of a failure.  ``index`` is the chunk's zero-based
                         position in the ``chunks`` list passed to this call —
                         its submission order, not its completion order —
                         because only Paprika chunks carry a ``label``; EPUB
                         and PDF chunks are always ``label=None``, so the
                         index is the only identification a lost book chunk
                         has.  A chunk that simply contained no recipe is not
                         a skip.  A recipe EXTRACT dropped as rewritten is
                         reported the same way, with the reason naming it.
            on_tags:     Optional callback fired once per tagged recipe, from this
                         thread, after TAG has written its ``grid_categories``,
                         ``categories`` and, when judged, ``roles`` onto it.  The recipe was already handed to
                         ``on_result``, untagged (Fix Roadmap F-246, design D1).
            on_tag_failed: Optional callback fired once per axis whose TAG call
                         failed for a batch (design D8), and once per group of
                         recipes whose roles could not be judged ("Used as").
            on_picture_lost: Optional callback ``(loss) -> None`` fired, from this
                         thread, once per picture the ImageStore refused
                         (``ImageStoreError``, code ``not_stored``) or a restore's bucket
                         picture that could not be copied (``not_copied``). The recipe is
                         kept without it, so it is not a skip. ``loss.label`` is the
                         recipe's name when known, else the chunk's label (None for a book
                         chunk's own picture). A loss belongs to the attempt that made it:
                         a chunk or recipe tried twice reports only the kept attempt's
                         (Cayenne F-1081). Only a written recipe's losses are reported (G4):
                         none for a recipe ``on_result`` refused (``False``) or raised on,
                         and a chunk's own losses only when a recipe of it was written.
            base_language: The job's base language (ISO 639-1): a chunk whose language is
                         ``und`` has its figures read under it (core.language).

        A category source that cannot load raises ``CategoryLoadError`` before any
        chunk starts; the run does not go on untagged.

        Tagging: REFINE no longer categorises.  Each finished recipe that went
        through REFINE is queued; every ``TAG_BATCH_SIZE`` of them are tagged one
        axis per call, and the rest when the run ends, including on cancel, so no
        written recipe is left untagged.  The returned objects carry their tags.

        Returns:
            All successfully processed IngestResponse objects.  Chunks that
            fail are logged and excluded from the result — they do not raise.
        """
        if not chunks:
            log.info("RecipePipeline.run(): no chunks to process.")
            return []

        total = len(chunks)
        completed = 0
        failed = 0   # chunks given up on, after any second pass
        quota_error: Optional[DailyQuotaExhaustedError] = None  # set when the daily quota stops the run
        retried = 0  # chunks given a second pass
        all_results: List[IngestResponse] = []

        # Pre-load taxonomy axes once for the whole batch (avoids N round-trips).
        # Not caught: a source that cannot load the categories raises CategoryLoadError
        # (CategorySource contract), and the run fails before any chunk starts rather
        # than writing every recipe untagged and finishing as a success.
        user_axes: Dict[str, List[str]] = self._category_source.load_axes(user_id)
        # The tree's shape, for the prompt and for pruning a parent picked beside
        # its child (F-205). Loaded from the same source, so it fails the same way.
        parents: Dict[str, str] = self._category_source.load_parents(user_id) if user_axes else {}
        # The axes a component recipe is never filed under (Meal, Course), by key.
        component_skip = self._category_source.load_component_skip(user_id) if user_axes else set()
        # Judged only where there is a client to ask and both Role rows to link to, axes or none.
        ask_roles = self._role_judge(user_id)
        judge_run = JudgeRun()  # so a judge that keeps failing is asked no more in this run

        # Transition FSM to RUNNING.
        self._controller.transition("start")

        quota_hit = threading.Event()  # set by the worker whose chunk met the used-up daily quota

        def _worker(chunk: Chunk) -> ChunkResult:
            """Process a single chunk inside a thread-pool worker."""
            # A chunk still queued when the job was cancelled never starts (Cayenne F-426).
            job_signal.checkpoint()
            # Nor one queued after the daily quota ran out (#161): set by the failing worker
            # itself, so the next chunk on its thread cannot start before the main loop sees it.
            if quota_hit.is_set():
                raise _QuotaStopped()
            try:
                return _run_chunk(chunk)
            except Exception as exc:
                if isinstance(_cause(exc), DailyQuotaExhaustedError):
                    quota_hit.set()
                raise

        def _run_chunk(chunk: Chunk) -> ChunkResult:
            # In the worker's own context, so the chunk's lost pictures are this attempt's alone
            # and go with its result, or with it when it fails (Cayenne F-1081).
            with self._pictures.collecting() as chunk_losses:
                self._pictures.prepare_chunk(chunk)
            stages = self._get_stages(chunk)
            return self._process_chunk(chunk, stages, base_language)._replace(chunk_losses=chunk_losses)

        # (chunk position, position in the chunk, recipe): chunks finish in any order, and a
        # batch is tagged in source order so the same import asks the same prompt (F-246).
        tag_queue: List[Tuple[int, int, IngestResponse]] = []

        def _categorize(rows: List[Dict[str, Any]], axes: Dict[str, List[str]]) -> Dict[str, List[str]]:
            self._limiter.wait_then_record_start()
            return self._categorize_fn(rows, axes, self._client, parents=parents, limiter=self._limiter)

        def _flush_tags() -> None:
            """Tag what is queued (design D1) and hand each recipe on; never fail the run."""
            batch = [recipe for _i, _j, recipe in sorted(tag_queue, key=lambda q: (q[0], q[1]))]
            tag_queue.clear()
            if not batch or not (user_axes or ask_roles):
                return
            try:
                self._controller.notify_stage_change("CATEGORIZING")
            except (DailyQuotaExhaustedError, JobCancelledError):
                raise  # the run stops (exceptions.py)
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: logged; the recipes are stored, so a stale stage label must not make their chunk a skip or run it again
                log.exception("RecipePipeline: the CATEGORIZING status could not be written; tagging goes on.")
            # Shielded (Cayenne F-426): the recipes it tags are already written, and a cancel
            # must not leave them untagged or report their axes as failed.
            with job_signal.shielded():
                # Roles first: who is asked for Meal and Course depends on them.
                failures = judge_roles(batch, ask_roles, judge_run) if ask_roles else []
                failures += tag_batch(batch, user_axes, parents, _categorize, component_skip)
            for recipe in batch:
                if on_tags is not None:
                    try:
                        on_tags(recipe)
                    except Exception:
                        log.exception("RecipePipeline: on_tags callback failed for one recipe.")
            for failure in failures:
                if on_tag_failed is not None:
                    try:
                        on_tag_failed(failure)
                    except Exception:
                        log.exception("RecipePipeline: on_tag_failed callback failed.")

        def _report_skip(chunk: Chunk, reason: str, index: int) -> None:
            """Tell the caller a chunk produced nothing, and never let that itself fail the run."""
            if on_skip is None:
                return
            try:
                on_skip(chunk, reason, index)
            except Exception:
                log.exception("RecipePipeline: on_skip callback failed — continuing.")

        with ThreadPoolExecutor(max_workers=self._cap) as executor:
            # Every chunk once; then, once, those lost to a transient Gemini failure (#149).
            pending: List[Tuple[Chunk, int]] = [(chunk, index) for index, chunk in enumerate(chunks)]
            final_pass = False
            stopped = False
            while pending and not stopped:
                if final_pass:
                    retried = len(pending)
                    log.info("RecipePipeline: trying %d chunk(s) again that Gemini was too busy for.", retried)
                # Capture each chunk's submission position here — completion order
                # (via as_completed below) is not submission order, and that
                # position is the only identification a labelless (EPUB/PDF)
                # chunk has.
                future_to_chunk = {
                    # Each worker runs in a copy of the caller's context, so its Gemini calls are
                    # attributed to the job (usage.py, AI caps D8). One copy per submit: a Context
                    # cannot be entered by two threads at once.
                    executor.submit(contextvars.copy_context().run, _worker, chunk): (chunk, index)
                    for chunk, index in pending
                }
                pending = []

                for future in as_completed(future_to_chunk):
                    chunk, index = future_to_chunk[future]

                    # Cooperative pause/cancel check between chunk completions. The job's
                    # signal is the cancel an endpoint can always reach, even before the
                    # controller left IDLE (Cayenne F-426).
                    signal = job_signal.current()
                    if (signal is not None and signal.cancelled) or not self._controller.check_pause_point():
                        log.info("RecipePipeline: cancelled — stopping after %d/%d chunks.", completed, total)
                        # Cancel remaining futures (best-effort).
                        for f in future_to_chunk:
                            f.cancel()
                        stopped = True
                        break

                    counted = True
                    # The pictures this chunk's kept attempt lost, reported once it is settled.
                    lost_here: List[LostPicture] = []

                    try:
                        # No timeout here on purpose. as_completed() only yields
                        # futures that have already finished, so result() never
                        # blocks and a timeout= would be unreachable — it read as a
                        # per-chunk bound this loop does not enforce. A thread
                        # cannot be cancelled anyway: the executor's __exit__ waits
                        # on shutdown regardless. The real bound is per call, in
                        # gemini._call_with_retry's HTTP timeout.
                        outcome = future.result()
                        # A missing loss list would read as "no losses": fail loud instead (F-1081).
                        if outcome.results and len(outcome.losses) != len(outcome.results):
                            raise RuntimeError(
                                f"ChunkResult carries {len(outcome.results)} result(s) but "
                                f"{len(outcome.losses)} loss list(s); they must be aligned (Cayenne F-1081)."
                            )
                        all_results.extend(outcome.results)
                        # A Cayenne restore carries its own categories and never passes REFINE.
                        needs_tags = "REFINE" in self._get_stages(chunk)
                        any_written = False
                        for position, result in enumerate(outcome.results):
                            if on_result is not None:
                                try:
                                    if on_result(result, needs_tags) is False:
                                        continue  # refused (the beta cap): not written, so nothing to tag
                                except Exception:
                                    # Deliberately NOT re-raised, unlike on_progress below. That
                                    # callback guards a stale stage label, which is indistinguishable
                                    # from a zombie job. This one is a single recipe's write, and
                                    # aborting an 827-recipe import because one row failed is worse
                                    # than losing that row and saying so — which _report_skip does.
                                    log.exception("RecipePipeline: on_result callback failed for one recipe.")
                                    _report_skip(chunk, "result callback failed", index)
                                    continue  # not written, so nothing to tag
                            # Written: only now are its lost pictures news (Cayenne F-1081, G4).
                            any_written = True
                            lost_here.extend(outcome.losses[position])
                            if needs_tags:
                                tag_queue.append((index, position, result))
                        if any_written:
                            # The chunk's own losses (one book's pictures) matter only if a recipe
                            # of it was written; reported once, not once per recipe.
                            lost_here.extend(outcome.chunk_losses)
                        if len(tag_queue) >= TAG_BATCH_SIZE:
                            _flush_tags()
                        for reason in outcome.skipped:
                            _report_skip(chunk, reason, index)
                    except Exception as exc:
                        if isinstance(exc, JobCancelledError) or (
                            isinstance(exc, _ChunkFailed) and isinstance(exc.cause, JobCancelledError)
                        ):
                            # Stopped by the cook, not failed: not a skip. The loop's own
                            # check stops the run at the next completion.
                            log.info("RecipePipeline: a chunk stopped for the cancel.")
                            continue
                        if isinstance(exc, _QuotaStopped):
                            continue  # never started: the run is stopping for the daily quota
                        if isinstance(_cause(exc), DailyQuotaExhaustedError):
                            # Gemini's daily quota is used up (#161): every later call would fail the
                            # same way, so the run stops here. The CLI has already waited (QuotaWait)
                            # before this reaches it; the server never waits. The recipes handed to
                            # on_result so far stay; the caller reports the stop.
                            if isinstance(exc, _ChunkFailed):
                                for reason in exc.skipped:
                                    _report_skip(chunk, reason, index)
                            quota_error = _cause(exc)
                            log.error("RecipePipeline: stopping at chunk %d: %s", index, quota_error)
                            for f in future_to_chunk:
                                f.cancel()
                            stopped = True
                            break
                        if not final_pass and _worth_a_second_pass(exc):
                            # Gemini was busy or rate-limited past its retries: try the chunk once more
                            # after the others, when the spike may have passed (#149). Counted, and
                            # its skips reported, only when it is done for good.
                            log.warning(
                                "RecipePipeline: chunk %d failed (%s) — it will be tried again after the others.",
                                index, _cause(exc),
                            )
                            pending.append((chunk, index))
                            counted = False
                            continue
                        failed += 1
                        if isinstance(exc, _ChunkFailed):
                            for reason in exc.skipped:
                                _report_skip(chunk, reason, index)
                            exc = exc.cause
                        log.error("RecipePipeline: chunk worker raised unexpectedly — skipping. Error: %s", exc)
                        _report_skip(chunk, f"{type(exc).__name__}: {exc}", index)
                    finally:
                        if on_picture_lost is not None:
                            for loss in lost_here:
                                on_picture_lost(loss)
                        if counted:
                            completed += 1
                            if on_progress is not None:
                                try:
                                    on_progress("PROCESSING", completed, total)
                                except Exception:
                                    log.exception("RecipePipeline: on_progress callback failed — re-raising (§11.4).")
                                    raise
                final_pass = True

        # What is left in the queue, after the last chunk or a cancel (design D1).
        _flush_tags()

        if quota_error is not None:
            log.info(
                "RecipePipeline.run(): stopped by Gemini's daily quota after %d/%d chunks → %d recipe(s).",
                completed, total, len(all_results),
            )
            raise quota_error

        # Transition FSM back to IDLE on normal completion.
        self._controller.transition("done")

        log.info(
            "RecipePipeline.run(): finished. %d/%d chunks succeeded, %d failed (%d given a second try) → %d recipe(s).",
            completed - failed, total, failed, retried, len(all_results),
        )
        return all_results

    def _role_judge(self, user_id: str) -> Optional[RolesFn]:
        """``roles.judge`` with its client bound, or None when this run judges nothing."""
        client = self._decisions_client
        if client is None:
            return None
        ids = self._category_source.load_role_ids(user_id)
        missing = [key for key in ROLE_KEYS.values() if key not in ids]
        if missing:
            # With one row, half the answers would have nowhere to be linked; with neither, the
            # source has no keyed rows and there is nothing to say.
            if len(missing) < len(ROLE_KEYS):
                log.warning("No recipe is judged: the account has no %s category.", ", ".join(missing))
            return None

        def _ask(rows: List[Dict[str, Any]]) -> List[RoleAnswer]:
            self._limiter.wait_then_record_start()
            job_signal.touch()  # as a Gemini call's checkpoint does, so failing requests are not read as a hung job
            return judge(client, rows)

        return _ask

    # ──────────────────────────────────────────────────────────────────────────
    # Stage routing
    # ──────────────────────────────────────────────────────────────────────────

    def _get_stages(self, chunk: Chunk) -> List[str]:
        """
        Return the ordered list of stage names to execute for this chunk.
        (The routing itself is ``chunk_stages``, which ``chunk_needs_ai`` shares.)

        Routing table (§4.2 / §7.3 of PIPELINE_REFACTOR.md):
          PAPRIKA_CAYENNE + embedding  → ['ASSEMBLE']
          PAPRIKA_CAYENNE no embedding → ['EMBED', 'ASSEMBLE']
          All other InputTypes         → ['EXTRACT', 'REFINE', 'EMBED', 'ASSEMBLE', 'TAG']
          (TAG is not per chunk: it runs over every TAG_BATCH_SIZE finished recipes, in run())
        """
        return chunk_stages(chunk)

    # ──────────────────────────────────────────────────────────────────────────
    # Per-chunk processing
    # ──────────────────────────────────────────────────────────────────────────

    def _enter_stage(self, stage: str) -> None:
        """Stop here if the job was cancelled, else say which stage the chunk is entering."""
        job_signal.checkpoint()
        self._controller.notify_stage_change(stage)

    def _process_chunk(
        self,
        chunk: Chunk,
        stages: List[str],
        base_language: str,
    ) -> ChunkResult:
        """
        Execute the stage sequence for a single chunk.

        Returns a ChunkResult: one IngestResponse per recipe kept from the
        chunk, and a skip reason per recipe EXTRACT dropped as rewritten.
        Both are empty if the chunk yields no recipes (not an error).

        The chunk's language is settled before EXTRACT (stated, else detected) and its figures
        are read under it, an ``und`` chunk's under ``base_language`` (foreign-language D3). From REFINE on, each
        recipe has the language its own words settle (``recipe_language``).

        This method is called from a ThreadPoolExecutor worker thread.
        Exceptions propagate to the caller (run()) which handles them in the
        per-chunk error boundary.
        """
        if chunk.skip_reason is not None:
            return ChunkResult([], [chunk.skip_reason])

        results: List[IngestResponse] = []

        # ── Fast-path: PAPRIKA_CAYENNE with pre_parsed + embedding ────────────
        if stages == ["ASSEMBLE"]:
            if chunk.pre_parsed is None:
                log.warning("_process_chunk: ASSEMBLE-only stage but pre_parsed is None — skipping chunk.")
                return ChunkResult([], [_NO_RESTORE_DATA])
            # Use the pre-parsed data directly; re-assemble to get a clean IngestResponse.
            # Use explicit None check — an empty list is a valid (if degenerate) embedding
            # and must not fall through to pr.embedding (which CayenneRecipe lacks).
            embedding = chunk.pre_parsed_embedding if chunk.pre_parsed_embedding is not None else []
            self._enter_stage("EMBEDDING")
            result = _assemble_restore(chunk, chunk.pre_parsed, embedding)
            result.attach_photo(chunk_photo(chunk))
            return ChunkResult([result], [], losses=[[]])

        # ── Fast-path: PAPRIKA_CAYENNE without embedding ──────────────────────
        if stages == ["EMBED", "ASSEMBLE"]:
            if chunk.pre_parsed is None:
                log.warning("_process_chunk: EMBED+ASSEMBLE stage but pre_parsed is None — skipping chunk.")
                return ChunkResult([], [_NO_RESTORE_DATA])
            self._enter_stage("EMBEDDING")
            self._limiter.wait_then_record_start()
            embedding = embed(
                recipe=_pre_parsed_to_refinement(chunk.pre_parsed),
                client=self._client,
            )
            result = _assemble_restore(chunk, chunk.pre_parsed, embedding)
            result.attach_photo(chunk_photo(chunk))
            return ChunkResult([result], [], losses=[[]])

        # ── Full pipeline: EXTRACT → REFINE → CATEGORIZE → EMBED → ASSEMBLE ──
        plain_text = chunk.input_type.plain_text
        # Detected on the chunk's source text before EXTRACT, so an archive is read recipe by recipe.
        said = chunk_language(chunk)

        # EXTRACT
        self._enter_stage("EXTRACTING")
        # extract() takes its own slot before each Gemini call it makes (up to three: the baker's
        # table, the extraction, the number-guard retry), so none is taken for it here (F-012).
        extraction = extract(
            chunk_text=chunk.text,
            client=self._client,
            conv=checking_convention(said, base_language),
            plain_text_mode=plain_text,
            limiter=self._limiter,
        )
        skipped = [f"ingredient lines did not match the source: {title}" for title in extraction.rewritten]
        skipped += [f"it was translated instead of copied: {title}" for title in extraction.translated]
        recipes = extraction.recipes
        found = len(extraction.recipes) + len(extraction.rewritten) + len(extraction.translated)
        # Another app's entry is the cook's own record, kept however little it holds; anywhere else a
        # title alone (a shared link's, say) is not a recipe (Cayenne F-951).
        if not plain_text:
            recipes = [r for r in recipes if _has_content(r)]
            empty = [r.name for r in extraction.recipes if not _has_content(r)]
            skipped += [f"no ingredients or steps were found: {title}" for title in empty]
        if not recipes:
            log.info("_process_chunk: no recipes kept from chunk — skipping.")
            return ChunkResult([], skipped)

        def _one(raw: RecipeExtraction) -> Tuple[IngestResponse, List[LostPicture]]:
            """REFINE, EMBED and ASSEMBLE one extracted recipe; with the pictures this attempt lost.

            The notes are this attempt's own: an attempt that raises drops them, so a recipe
            tried twice reports only the kept attempt's loss (Cayenne F-1081).
            """
            own_words = "\n".join([raw.name, *raw.ingredients, *raw.directions])
            language = recipe_language(said, chunk, own_words, base_language)

            # REFINE
            self._enter_stage("REFINING")
            self._limiter.wait_then_record_start()
            refined = refine(
                raw=raw,
                client=self._client,
                conv=reading_convention(language, base_language),
                source_host=host_of(chunk.source_url) if chunk.source_url else None,
                limiter=self._limiter,  # for the retries inside gemini.py (F-109)
            )

            # Tags come later, from the TAG stage over every TAG_BATCH_SIZE finished recipes (F-246).

            # EMBED
            self._enter_stage("EMBEDDING")
            self._limiter.wait_then_record_start()
            embedding = embed(recipe=refined, client=self._client)

            # The photo the model picked from the book's markers, stored per
            # recipe (one chunk can hold several); else the chunk's own.
            with self._pictures.collecting() as notes:
                image_url, photo = self._pictures.book_picture(
                    chunk, raw.photo_filename, alone=len(recipes) == 1, label=raw.name
                )

            # ASSEMBLE (no separate DB stage — stays at EMBEDDING per §7.2)
            result = assemble(
                recipe=refined,
                embedding=embedding,
                source_url=chunk.source_url,
                image_url=image_url,
                grid_categories={},
                prep_time=raw.prep_time,
                cook_time=raw.cook_time,
                meta=_meta_for(chunk.meta, raw.name, found),
                ingredient_lines=list(raw.ingredients),
                direction_steps=list(raw.directions),
                servings_text=raw.servings,
                citation=resolve_citation(
                    chunk.citation,
                    raw.stated_source,
                    raw.byline,
                ),
                total_time=raw.total_time,
                description=raw.description,
                nutritional_info=raw.nutritional_info,
                notes=raw.notes,
                restore=chunk.restore,
                language=language.language,
                stated_region=language.region,
            )
            result.attach_photo(photo)
            return result, notes

        # One recipe failing costs that recipe, not its chunk (RecipeParser #149: a run lost four
        # chunks, about forty recipes, to one failure each). A failed recipe is tried once more after
        # its neighbours, which gives a 503 spike a moment to pass and the model a second chance at a
        # slip; failing again, it is reported by name. A cancel still stops the chunk.
        # A later stage failing the chunk must not swallow the drops EXTRACT named (D2).
        try:
            done: List[Tuple[int, IngestResponse, List[LostPicture]]] = []
            failed: List[Tuple[int, RecipeExtraction]] = []
            for position, raw in enumerate(recipes):
                try:
                    done.append((position, *_one(raw)))
                except (JobCancelledError, DailyQuotaExhaustedError):
                    raise
                except Exception as exc:
                    job_signal.checkpoint()  # refine() reads a cancel as a failure; stop for it here
                    log.warning(
                        "_process_chunk: %r failed (%s: %s) — trying it again after the others.",
                        raw.name, type(exc).__name__, exc,
                    )
                    failed.append((position, raw))
            for position, raw in failed:
                job_signal.checkpoint()
                try:
                    done.append((position, *_one(raw)))
                except (JobCancelledError, DailyQuotaExhaustedError):
                    raise
                except Exception as exc:
                    job_signal.checkpoint()
                    name = raw.name or "a recipe"
                    log.error("_process_chunk: %r failed twice — skipping it: %s: %s", name, type(exc).__name__, exc)
                    skipped.append(f"{name}: {type(exc).__name__}: {exc}")
            in_order = sorted(done, key=lambda d: d[0])
            results.extend(result for _position, result, _notes in in_order)
            losses = [notes for _position, _result, notes in in_order]
        except Exception as exc:
            if not skipped:
                raise
            raise _ChunkFailed(exc, skipped) from exc

        return ChunkResult(results, skipped, losses=losses)


# ──────────────────────────────────────────────────────────────────────────────
# Private helpers
# ──────────────────────────────────────────────────────────────────────────────

def _has_content(recipe: RecipeExtraction) -> bool:
    """Whether an extracted recipe has any ingredient or step that is not blank."""
    return any(line.strip() for line in [*recipe.ingredients, *recipe.directions])


def _meta_for(meta: Optional[SourceMeta], title: str, found: int) -> Optional[SourceMeta]:
    """``meta`` for one of the ``found`` recipes: of several, only the one the page names has its video (R7)."""
    if meta is None or meta.video is None or found == 1:
        return meta
    if meta.recipe_name and normalised_text(meta.recipe_name) == normalised_text(title):
        return meta
    return dataclasses.replace(meta, video=None)


def _cause(exc: Exception) -> Exception:
    """The failure inside a ``_ChunkFailed``, or the exception itself."""
    return exc.cause if isinstance(exc, _ChunkFailed) else exc


def _worth_a_second_pass(exc: Exception) -> bool:
    """A chunk lost to Gemini being busy or rate-limited (503, 500, 504, 429) is worth one more try.

    Any other failure would fail the same way again (a bad key, a broken reader), so it is not
    retried: a second pass must not double the time a run takes to fail.
    """
    from recipeparser.gemini import _is_rate_limit_error, _is_transient_server_error

    cause = _cause(exc)
    if isinstance(cause, DailyQuotaExhaustedError):
        return False  # resets in hours, not minutes (#161)
    return _is_transient_server_error(cause) or _is_rate_limit_error(cause)


def _assemble_restore(chunk: Chunk, pr: CayenneRecipe, embedding: List[float]) -> IngestResponse:
    """A Cayenne restore's recipe from what its archive carried, with no model call.

    With an original (D12), the ten source-text columns are written exactly as archived, empty ones included:
    the original's delivered_hash was taken over them, and a tidied title or a step filled in from the derived
    data would make the recipe a changed one, never to be translated again.
    """
    said, region = _restore_language(chunk, pr)
    return assemble(
        recipe=_pre_parsed_to_refinement(pr),
        embedding=embedding,
        source_url=chunk.source_url or pr.source_url,
        image_url=chunk.image_url or pr.image_url,
        grid_categories=pr.grid_categories or {},
        prep_time=pr.prep_time,
        cook_time=pr.cook_time,
        meta=chunk.meta or _source_meta_from(pr),
        ingredient_lines=list(pr.ingredient_lines),
        direction_steps=list(pr.direction_steps),
        servings_text=None,
        citation=chunk.citation or _citation_from(pr),
        spans=_restore_spans(pr),
        restore=_restore_fields(pr),
        language=said.language,
        stated_region=said.region,
        region=region,
        text=None if pr.original is None else {c: getattr(pr, c) for c in SOURCE_TEXT_COLUMNS},
        original=pr.original,
    )


def _restore_language(
    chunk: Chunk, pr: CayenneRecipe
) -> Tuple[ChunkLanguage, Optional[Tuple[Optional[str], Optional[str]]]]:
    """A restore's language, and the region pair to write as it stands, or None for assemble to settle.

    The master's language as the archive holds it is kept when it is ``und`` or one ``is_readable_language``
    accepts, and with it the archive's own region and origin (``restored_region``). An archive with no such
    language is read as before: the chunk carries no text, so the recipe's title, lines and steps are detected.
    """
    if pr.language == UNDETERMINED or (pr.language and is_readable_language(pr.language)):
        return ChunkLanguage(pr.language, None), restored_region(pr.source_region, pr.source_region_from)
    text = "\n".join([pr.title, *pr.ingredient_lines, *pr.direction_steps])
    return chunk_language(dataclasses.replace(chunk, text=text)), None


def _source_meta_from(pr: CayenneRecipe) -> SourceMeta:
    """
    The metadata fields of a pre-parsed recipe, in the shape ``assemble()`` reads.

    ``_pre_parsed_to_refinement`` builds what ``embed()`` reads and carries none of
    these, so without this they would arrive from ``_cayenne_meta``
    and then be dropped on the last hop of a restore.
    """
    return SourceMeta(
        prep_time=pr.prep_time,
        cook_time=pr.cook_time,
        notes=pr.notes,
        rating=pr.rating,
        nutritional_info=pr.nutritional_info,
        description=pr.description,
        difficulty=pr.difficulty,
        # No address is no video: a StatedVideo without one means the recipe's own page.
        video=StatedVideo(pr.video_url, pr.video_title) if (pr.video_url or "").strip() else None,
    )


def _citation_from(pr: CayenneRecipe) -> Optional[Citation]:
    """
    The four citation columns of a pre-parsed recipe, in the shape ``assemble()`` reads,
    so a Cayenne export restores what a cook filed with Set source rather than nulling it.

    An export that predates the columns carries no kind, only its free-text ``source`` and its
    link: those are read by the readers' own rule (``source_citation``), so an old archive keeps
    its citation (Cayenne F-1109). This is the one reader of ``CayenneRecipe.source``, a permanent
    reader of a file format. None when the export carries none of the three, as for any chunk
    with nothing known.
    """
    if pr.source_kind:
        return Citation(pr.source_kind, pr.source_key, pr.source_title, pr.source_author)
    if pr.source or pr.source_url:
        return source_citation(pr.source, pr.source_url)
    return None


def _restored_yield(spec: Any) -> Optional[dict]:
    """An archive's yield_spec, kept only when it is an object with a known kind: the database refuses
    any other kind with a check constraint, which would fail the whole restore write. No model is run."""
    if spec is None:
        return None
    if isinstance(spec, dict) and spec.get("kind") in YIELD_KINDS:
        return spec
    log.warning("restore: yield_spec %r is not an object with a known kind; dropped", spec)
    return None


def _pre_parsed_to_refinement(
    pr: CayenneRecipe,
) -> "CayenneRefinement":
    """
    The ``CayenneRefinement`` that ``assemble()`` and ``embed()`` read, from the
    ``CayenneRecipe`` that ``PaprikaReader`` parsed out of ``_cayenne_meta``.

    The title is kept exactly as given: a Cayenne restore is the cook's own title, and
    title-casing it would undo what they typed.  The measures REFINE detected ride along.
    """
    return CayenneRefinement(
        title=pr.title,
        base_servings=pr.base_servings,
        structured_ingredients=pr.structured_ingredients,
        tokenized_directions=pr.tokenized_directions,
        # A restore skips REFINE, so the tins and the bake are carried over here. An archive that
        # predates them parses with the model's defaults (no tins, no bake).
        pans=list(pr.pans),
        bake_type=pr.bake_type,
        bake_step=pr.bake_step,
        yield_checked=_restored_yield(pr.yield_spec),
        source_uom_system_detected=pr.source_uom_system_detected,
        source_uom_system_evidence=pr.source_uom_system_evidence,
    )


_SPAN_KEYS = (
    "prep_min_minutes", "prep_max_minutes", "prep_note",
    "cook_min_minutes", "cook_max_minutes", "cook_note",
    "servings_min", "servings_max", "servings_note",
    "base_servings", "servings_source",
)
_SERVINGS_KEYS = ("base_servings", "servings_source")


def _restore_spans(pr: CayenneRecipe) -> Dict[str, Any]:
    """
    The span columns of a pre-parsed recipe, as stored.  Re-deriving them from the text
    columns would lose what only the structured columns hold (a servings span and its note).
    An archive that predates the columns carries none of them; for that alone the text is parsed.

    servings_source is kept as exported when the archive carries it (even as null).  An archive
    from before 9.17 has none, so it is derived here without the model (a restore makes no AI
    call): the tin table may replace base_servings; otherwise the exported number stays.
    """
    if not any(k in pr.model_fields_set for k in _SPAN_KEYS if k not in _SERVINGS_KEYS):
        cols = duration_columns(pr.prep_time, pr.cook_time, None, pr.base_servings)
    else:
        cols = {k: getattr(pr, k) for k in _SPAN_KEYS if k != "servings_source"}
    if "servings_source" in pr.model_fields_set:
        cols["servings_source"] = pr.servings_source
        return cols
    sv = servings_for_restore(
        Span(cols["servings_min"], cols["servings_max"], cols["servings_note"]),
        list(pr.direction_steps),
        list(pr.pans),
        pr.bake_type,
        cols["base_servings"],
    )
    cols["base_servings"], cols["servings_source"] = sv.base, sv.source
    return cols


def _restore_fields(pr: CayenneRecipe) -> RestoreFields:
    """The favourite, chosen measures, roles, picture origin and stale flag a Cayenne export carried."""
    return RestoreFields(
        is_favourite=bool(pr.is_favourite),
        source_uom_system=pr.source_uom_system,
        roles=None if pr.roles is None else tuple(pr.roles),
        image_source=pr.image_source,
        stale=bool(pr.stale),
    )
