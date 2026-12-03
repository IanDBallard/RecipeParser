"""
recipeparser/adapters/ingest_jobs.py — an import job, from its read to its row's last write.

``IngestJobs.run`` is the half ``POST /jobs`` and ``POST /jobs/file`` share: the read, the AI gate a
Paprika upload defers to it, a restore's categories, the sink, the pipeline and the job row's last
write. ``IngestJobs`` also keeps this process's two job registries, which the control endpoints
(jobs_api.py) and the liveness loop read. Kept out of api.py (architecture compliance roadmap,
Phase 3c).

``IngestJobs`` takes the service-client factory, the AI gate, the job rows, the bucket-picture
source and the food check rather than importing them, so this module never imports api.py; api.py
passes the factories as lambdas, looked up per call, so a test can replace them there.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException

from recipeparser import usage
from recipeparser.adapters import refusing_hosts
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.job_records import JobRecords
from recipeparser.adapters.job_sink import JobSink
from recipeparser.core import job_signal
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.fsm import PipelineController, PipelineStatus
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import AskFood
from recipeparser.core.pipeline import RecipePipeline, chunk_calls_ai, chunk_needs_ai
from recipeparser.exceptions import (
    AIServiceTimeoutError,
    CategoryLoadError,
    DailyQuotaExhaustedError,
    JobCancelledError,
    SiteRefusedError,
    UnreadableInputError,
    UrlFetchError,
)
from recipeparser.io.category_sources.restore_paths import clean_path, ensure_category_paths, restore_grid
from recipeparser.io.category_sources.supabase_source import SupabaseCategorySource
from recipeparser.io.readers.url import PASTE_INSTEAD, is_short_page
from recipeparser.io.writers.image_store import SupabaseImageStore
from recipeparser.io.writers.supabase import _get_creds, write_recipe_to_supabase

logger = logging.getLogger(__name__)


class AiRefusal(Exception):
    """The AI gate's refusal, carried to the job's error path with its sentence as the message."""


def job_error_message(name: Optional[str], exc: BaseException) -> str:
    """The job row's error_message: the user's file or URL, then what went wrong.

    A reader's refusal is a predicate about the input ("is DRM-protected: …"),
    so the two join as a sentence. Anything else keeps the "<name>: <error>"
    shape. A pasted-text job has no name and reports the error alone.
    """
    if isinstance(exc, (AiRefusal, AIServiceTimeoutError, DailyQuotaExhaustedError, CategoryLoadError)):
        # A sentence of its own, as the endpoint (or the vision OCR, or the quota stop, or the
        # category source) worded it for the cook.
        return str(exc)
    if not name:
        return str(exc)
    if isinstance(exc, UnreadableInputError):
        return f"{name} {exc}"
    return f"{name}: {exc}"


def job_error_reason(exc: BaseException) -> Optional[dict[str, str]]:
    """The job row's error_reason: why it failed, typed, for the client to act on (Cayenne F-480).

    Only a site that refuses automated readers has one so far: ``site_blocked``
    with the host, so Cayenne names the site and offers a screenshot or the
    recipe's text instead of parsing ``error_message``. Every other failure has
    none, and its sentence stays the whole account.
    """
    if isinstance(exc, SiteRefusedError):
        return {"code": "site_blocked", "host": exc.host}
    return None


def source_key_of(chunks: List[Chunk]) -> Optional[str]:
    """The source key the job's chunks carry, when they all carry the same one
    — and only when that one key is a web citation's.

    A book's chunks all carry the book; a URL's one chunk carries its host. A
    Paprika archive carries many, and answers None: no single key is true of
    it, so the row keeps the hint the endpoint set. Only a web citation's key
    is written before extraction, even when the batch carries exactly one
    book key: a running import's banner shows the hint verbatim, and a book's
    filename is what a cook expects to see there. The book's key arrives at
    finalize, once the recipes that justify it exist.
    """
    keys = {
        chunk.citation.key
        for chunk in chunks
        if chunk.citation is not None and chunk.citation.key
    }
    if len(keys) != 1:
        return None
    (key,) = keys
    citation = next(
        chunk.citation
        for chunk in chunks
        if chunk.citation is not None and chunk.citation.key == key
    )
    if citation.kind != "web":
        return None
    return key


def create_restore_categories(user_id: str, chunks: List[Chunk]) -> Dict[str, List[Tuple[str, str]]]:
    """Create the categories a Cayenne restore needs and point each chunk at its leaves.

    Reads every ``_cayenne_meta`` category path and list path (the latter start below the
    account's Lists root), creates the missing nodes, then replaces the
    chunk's ``grid_categories`` with the leaves that were placed, so the writer's junction write
    links them by name. A v1 archive (no non-empty path) is left alone. A failure creating them
    is logged and the restore goes on: the leaves are linked by name wherever they already exist.

    Returns, by recipe title, the ``(leaf, reason)`` of each path that depth cut short, for the
    job to report as a refused link on that recipe (never a skipped line).
    """
    wanted = []
    for chunk in chunks:
        # Only a Cayenne restore's pre_parsed carries category and list paths.
        if chunk.input_type != InputType.PAPRIKA_CAYENNE or chunk.pre_parsed is None:
            continue
        paths = [p for p in (clean_path(p) for p in chunk.pre_parsed.category_paths) if p]
        lists = [p for p in (clean_path(p) for p in chunk.pre_parsed.list_paths) if p]
        if paths or lists:
            wanted.append((chunk, paths, lists))
    if not wanted:
        return {}
    try:
        url, key = _get_creds()
        placed = ensure_category_paths(
            user_id, [p for _, ps, _ in wanted for p in ps],
            list_paths=[p for _, _, ls in wanted for p in ls], supabase_url=url, service_key=key,
        )
    except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: logged; the leaves are linked by name where they exist (docstring)  # fail-loud.quota-cancel-ok: a database write raises neither
        logger.warning(
            "Restore: could not create the categories for user %s; linking those that exist.",
            user_id, exc_info=True,
        )
        placed = {p: p[-1] for _, ps, ls in wanted for p in ps + ls}
    too_deep: Dict[str, List[Tuple[str, str]]] = {}
    for chunk, paths, lists in wanted:
        names = []
        for path in paths + lists:
            name = placed.get(path)
            if name is None:
                continue
            names.append(name)
            if name != path[-1]:
                note = (path[-1], f"category '{path[-1]}' is nested too deep to restore")
                notes = too_deep.setdefault(chunk.pre_parsed.title, [])
                if note not in notes:
                    notes.append(note)
        chunk.pre_parsed.grid_categories = restore_grid(names)
    return too_deep


def reporting_deep_paths(
    write: Callable[..., Any], too_deep: Dict[str, List[Tuple[str, str]]],
) -> Callable[..., Any]:
    """Wrap the recipe writer so a too-deep note reaches the job through ``on_link_refused``.

    The notes are keyed by recipe title and go out right after that recipe is written, so the
    sink's count and log name the recipe whose path was cut.
    """
    pending = {t: list(n) for t, n in too_deep.items()}

    def _write(recipe: Any, user_id: str, **kwargs: Any) -> Any:
        result = write(recipe, user_id, **kwargs)
        refuse = kwargs.get("on_link_refused")
        for leaf, reason in pending.pop(getattr(recipe, "title", None), []):
            if refuse is not None:
                refuse({"category_id": leaf, "reason": reason})
        return result

    return _write


class IngestJobs:
    """This process's import jobs: the two registries, and the run each job is."""

    def __init__(
        self,
        *,
        service_client: Callable[[], Any],
        ai_gate: Callable[[], AiGate],
        job_rows: JobRecords,
        picture_source: Callable[[], Any],
        food_check_for: Callable[[Any], AskFood],
    ) -> None:
        """``service_client`` returns the service-role client or None; ``ai_gate`` returns the AI gate;
        ``picture_source`` returns the bucket-picture source a restore copies pictures with, or None;
        ``food_check_for`` binds the food check to a job's model client."""
        self._service_client = service_client
        self._ai_gate = ai_gate
        self._job_rows = job_rows
        self._picture_source = picture_source
        self._food_check_for = food_check_for
        # job_id → (user_id, PipelineController). The user id is kept so the control endpoints can
        # refuse a job the caller does not own; without it any caller who reached the API could
        # cancel any import.
        self.active_jobs: Dict[str, Tuple[str, PipelineController]] = {}
        # job_id → the job's JobSignal (Cayenne F-426): the cancel the endpoint can reach in every
        # phase of the job, including the read, before the controller has left IDLE, and the
        # activity clock the liveness loop reads to tell a hung job from a slow one.
        self.job_signals: Dict[str, job_signal.JobSignal] = {}

    def register(self, job_id: str, user_id: str) -> PipelineController:
        """Put a new ingest job in both registries; ``run`` removes it from both."""
        controller = PipelineController(on_stage_change=self._job_rows.stage_callback(job_id))
        self.job_signals[job_id] = job_signal.JobSignal()
        self.active_jobs[job_id] = (user_id, controller)
        return controller

    def liveness_view(self) -> Dict[str, Optional[job_signal.JobSignal]]:
        """This process's jobs for the liveness tick: each with its signal, or None when paused.

        A paused job is waiting for its owner, not hung, so it must never count as stalled.
        """
        view: Dict[str, Optional[job_signal.JobSignal]] = {}
        for job_id, (_user, controller) in list(self.active_jobs.items()):
            paused = controller.status in (PipelineStatus.PAUSING, PipelineStatus.PAUSED)
            view[job_id] = None if paused else self.job_signals.get(job_id)
        return view

    def check_ai_after_read(self, user_id: str, chunks: List[Chunk]) -> None:
        """The gate for a deferred job; a refusal is the job's error.

        Some chunk runs REFINE: the full import check (pause and cap). Otherwise some chunk still calls
        Gemini (a restore without a stored embedding runs EMBED): the pause only, since restores never count.
        Otherwise (every restore has its embedding) no check.
        """
        if any(chunk_needs_ai(c) for c in chunks):
            imports = True
        elif any(chunk_calls_ai(c) for c in chunks):
            imports = False
        else:
            return
        try:
            self._ai_gate().check(user_id, imports=imports)
        except HTTPException as exc:
            raise AiRefusal(exc.detail) from exc

    def note_refusal(self, host: str, refused: bool) -> None:
        """Record (``refused``) or clear ``host`` in the shared refusal record; never raises.

        The client is None in a test run and without credentials, so nothing is written then; an
        empty host (an address without one) is never written either.
        """
        if not host:
            return
        try:
            sb = self._service_client()
            if sb is None:
                return
            (refusing_hosts.record_refusal if refused else refusing_hosts.clear_refusal)(sb, host)
        except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: never raises, logged (docstring)  # fail-loud.quota-cancel-ok: a database write raises neither
            logger.exception("Could not update the refusal record for %s.", host)

    async def run(
        self,
        job_id: str,
        user_id: str,
        controller: PipelineController,
        read: Callable[[], Awaitable[Tuple[Any, List[Chunk]]]],
        failure_name: Optional[str],
        log_label: str,
        gate_after_read: bool = False,
        url_host: Optional[str] = None,
        pictures_lost: Optional[List[Tuple[Optional[str], str]]] = None,
    ) -> None:
        """Run one ingestion job to its end: the half ``POST /jobs`` and ``POST /jobs/file`` share.

        ``read`` produces the Gemini client and the chunks, and is all that differs
        between a URL, a pasted text and a file. Everything after it is the same: the
        category map, the sink, progress, the pipeline, and the job row's last write.
        A failure in ``read`` or after it finishes the row as an error, worded with
        ``failure_name`` (the URL or the file name).

        ``gate_after_read`` is set for a .paprikarecipes upload, which the endpoint did not gate:
        once the chunks are read, the import gate runs if any of them needs AI, and the pause alone if
        only an EMBED call is left. A restore with stored embeddings (no AI call) runs at the cap and
        while paused; one without them is covered by the pause but never by the cap.

        ``url_host`` is set only for a job that fetched a web address: a clean finish that wrote a
        recipe clears that host from the refusal record, and a SiteRefusedError records it. A page
        that came back very short and gave no recipe is an error, not a page without one (Cayenne
        F-914). A pasted text never sets it.

        ``pictures_lost`` is filled by ``read`` with each ``(label, reason)`` picture it could not
        store (a URL import stores its page picture before the pipeline runs); once the sink exists
        each is counted on the job as the pipeline's own lost pictures are.
        """
        # NOTE: Do NOT call controller.transition("start") here.
        # RecipePipeline.run() calls it internally (IDLE → RUNNING).
        # Calling it here first would cause an invalid double-transition.
        sink = None
        gate = self._ai_gate()
        signal = self.job_signals.setdefault(job_id, job_signal.JobSignal())
        with usage.attributed(user_id, "import", job_id, get_client=self._service_client), \
                job_signal.active(signal):
            try:
                client, chunks = await read()
                # The read can be most of a photo's job (its OCR is the read): stop here if it was
                # cancelled meanwhile, before any recipe is written.
                job_signal.checkpoint()
                if gate_after_read:
                    await asyncio.to_thread(self.check_ai_after_read, user_id, chunks)

                too_deep = await asyncio.to_thread(create_restore_categories, user_id, chunks)
                category_source = SupabaseCategorySource()
                category_ids = category_source.load_category_ids(user_id)
                sink = JobSink(
                    job_id=job_id,
                    user_id=user_id,
                    category_ids=category_ids,
                    write=reporting_deep_paths(write_recipe_to_supabase, too_deep),
                    consume=gate.consume_recipe,
                    on_cap=controller.request_cancel,
                )
                for label, reason in pictures_lost or []:
                    sink.on_picture_lost(label, reason)
                # For the closing note only; consume_recipe is what enforces the cap. A failed read
                # must not fail the import, so it falls back to a note without the number.
                try:
                    allowance = await asyncio.to_thread(gate.allowance, user_id)
                    sink.cap = allowance.recipe_cap if allowance is not None else None
                except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: the cap note goes without its number, logged  # fail-loud.quota-cancel-ok: a database read raises neither
                    logger.exception("Job %s: could not read the recipe allowance for the cap note.", job_id)
                write_progress = self._job_rows.progress_writer(job_id)

                def _on_progress(stage: str, completed: int, total: int) -> None:
                    before = len(sink.progress_updates)
                    sink.on_progress(stage, completed, total)
                    if len(sink.progress_updates) > before:
                        write_progress(sink.progress_updates[-1])

                # RecipePipeline.run() transitions IDLE→RUNNING internally,
                # processes all chunks (with per-chunk error isolation), then
                # transitions RUNNING→IDLE on success.
                pipeline = RecipePipeline(
                    client=client,
                    controller=controller,
                    category_source=category_source,
                    image_store=SupabaseImageStore(),
                    picture_source=self._picture_source() if any(
                        c.input_type == InputType.PAPRIKA_CAYENNE for c in chunks
                    ) else None,
                    food_check=self._food_check_for(client),
                )
                await asyncio.to_thread(self._job_rows.update_total_chunks, job_id, len(chunks), source_key_of(chunks))
                await asyncio.to_thread(
                    lambda: pipeline.run(
                        chunks,
                        on_progress=_on_progress,
                        user_id=user_id,
                        on_result=sink.on_result,
                        on_skip=sink.on_skip,
                        on_tags=sink.on_tags,
                        on_tag_failed=sink.on_tag_failed,
                        on_picture_lost=sink.on_picture_lost,
                    )
                )
                logger.info(
                    "Job %s completed — %d recipe(s), %d skipped, %d refused link(s), lost tag write(s) or picture(s).",
                    job_id, sink.recipe_count, sink.skipped_count, sink.refused_link_count,
                )
                stopped = controller.cancel_requested or signal.cancelled
                if (
                    url_host and not stopped and sink.recipe_count == 0 and sink.skipped_count == 0
                    and any(c.text for c in chunks) and all(is_short_page(c.text) for c in chunks)
                ):
                    raise UrlFetchError(f"came back almost empty. {PASTE_INSTEAD}")
                await asyncio.to_thread(
                    self._job_rows.finalize,
                    job_id,
                    # The controller is back at IDLE by now, so the flag is the only
                    # thing that still knows the user pressed Cancel (spec 5.1). The signal
                    # also knows a cancel that came before the controller left IDLE.
                    sink.finalize_payload(True, cancelled=controller.cancel_requested or signal.cancelled),
                )
                if url_host and sink.recipe_count > 0 and not stopped:
                    await asyncio.to_thread(self.note_refusal, url_host, False)
            except JobCancelledError:
                # Stopped by its owner at a checkpoint (Cayenne F-426): not a failure. The row
                # already reads 'cancelled' (the endpoint wrote it); this adds the counts, and
                # the recipes written before the cancel stay.
                logger.info("%s %s stopped: cancelled by its owner.", log_label, job_id)
                payload = (
                    sink.finalize_payload(True, cancelled=True)
                    if sink is not None
                    else {"status": "cancelled", "stage": "DONE", "updated_at": utc_timestamp()}
                )
                await asyncio.to_thread(self._job_rows.finalize, job_id, payload)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and written to the job row as its error  # fail-loud.quota-cancel-ok: a quota stop is the job's error sentence and a cancel is caught above
                if isinstance(exc, AiRefusal):
                    logger.warning("%s %s refused by the AI gate: %s", log_label, job_id, exc)
                else:
                    logger.error("%s %s failed: %s", log_label, job_id, exc, exc_info=True)
                # Transition to IDLE via "error" event.  The FSM allows this from
                # RUNNING, PAUSING, and RESUMING states.  If the pipeline never
                # started (e.g. a reader raised before pipeline.run()), the controller
                # is still IDLE and the transition is a no-op (logs a warning).
                controller.transition("error")
                message = job_error_message(failure_name, exc)
                payload = (
                    sink.finalize_payload(False, message)
                    if sink is not None
                    else {"status": "error", "stage": "ERROR", "error_message": message}
                )
                reason = job_error_reason(exc)
                if reason is not None:
                    payload["error_reason"] = reason
                if isinstance(exc, SiteRefusedError):
                    await asyncio.to_thread(self.note_refusal, exc.host, True)
                await asyncio.to_thread(self._job_rows.finalize, job_id, payload)
            finally:
                self.active_jobs.pop(job_id, None)
                self.job_signals.pop(job_id, None)
