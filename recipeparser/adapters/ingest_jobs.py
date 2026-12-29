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
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException

import recipeparser.config as config
from recipeparser import usage
from recipeparser.adapters import refusing_hosts
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.ingest_liveness import INTERRUPTED_MESSAGE
from recipeparser.adapters.job_claim import claim_pending
from recipeparser.adapters.job_records import JobRecords
from recipeparser.adapters.job_sink import JobSink
from recipeparser.adapters.page_fetch import (
    Stored,
    fetch_page_meta,
    html_to_text,
    page_pictures,
    upload_image_to_storage,
    url_source_meta,
)
from recipeparser.adapters.profiles import read_base_language
from recipeparser.adapters.variation_finder import VariationFinder
from recipeparser.core import job_signal, quota_wait
from recipeparser.core.citation import host_of, web_citation
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.fsm import PipelineController, PipelineStatus
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import MAX_PICTURE_CANDIDATES, AskFood
from recipeparser.core.picture_loss import LostPicture, PictureLossCode
from recipeparser.core.pipeline import RecipePipeline, chunk_calls_ai, chunk_needs_ai
from recipeparser.exceptions import (
    AIServiceTimeoutError,
    CategoryLoadError,
    DailyQuotaExhaustedError,
    ImageStoreError,
    JobCancelledError,
    ProfileReadError,
    SiteRefusedError,
    UnreadableInputError,
    UrlFetchError,
)
from recipeparser.io import formats
from recipeparser.io.category_sources.restore_paths import clean_path, ensure_category_paths, restore_grid
from recipeparser.io.category_sources.supabase_source import SupabaseCategorySource
from recipeparser.io.readers.guarded_fetch import resolve_share_link
from recipeparser.io.readers.url import PASTE_INSTEAD, PageMeta, UrlReader, is_short_page
from recipeparser.io.writers.image_store import SupabaseImageStore
from recipeparser.io.writers.supabase import _get_creds, write_recipe_to_supabase

logger = logging.getLogger(__name__)

#: A job's read: given its owner's base language, the Gemini client and the chunks.
JobRead = Callable[[str], Awaitable[Tuple[Any, List[Chunk]]]]


class AiRefusal(Exception):
    """The AI gate's refusal, carried to the job's error path with its sentence as the message."""


def job_error_message(name: Optional[str], exc: BaseException) -> str:
    """The job row's error_message: the user's file or URL, then what went wrong.

    A reader's refusal is a predicate about the input ("is DRM-protected: …"),
    so the two join as a sentence. Anything else keeps the "<name>: <error>"
    shape. A pasted-text job has no name and reports the error alone.
    """
    if isinstance(
        exc, (AiRefusal, AIServiceTimeoutError, DailyQuotaExhaustedError, CategoryLoadError, ProfileReadError)
    ):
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


def ended(payload: Dict[str, Any]) -> Dict[str, Any]:
    """A terminal row payload, with ``error_message`` and ``error_reason`` cleared unless it sets them.

    A job that ends during a quota wait must not keep the waiting sentence or its ``quota_wait`` code.
    """
    payload.setdefault("error_message", None)
    payload.setdefault("error_reason", None)
    return payload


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


def _ensure_lists(user_id: str, paths: List[Tuple[str, ...]]) -> Dict[Tuple[str, ...], str]:
    """Make an import's lists below the account's Lists root (Recipe Keeper import design 5.3)."""
    url, key = _get_creds()
    return ensure_category_paths(user_id, (), list_paths=paths, supabase_url=url, service_key=key)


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


def hand_over_url_losses(sink: JobSink, losses: List[LostPicture]) -> None:
    """Report a URL import's read-time lost pictures, only if a recipe was written (Cayenne F-1081, G4).

    Called just before each finalize. The list is emptied either way, and before anything is
    reported, so a later finalize of the same job (the error path after a success finalize
    raised, or after on_picture_lost itself raised) carries no second copy.
    """
    handing_over = list(losses)
    losses.clear()
    if sink.recipe_count >= 1:
        for loss in handing_over:
            sink.on_picture_lost(loss)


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
        model_client: Optional[Callable[[], Any]] = None,
        decisions_client: Callable[[], Optional[Any]] = lambda: None,
        variation_finder: Callable[[], Optional[VariationFinder]] = lambda: None,
    ) -> None:
        """``service_client`` returns the service-role client or None; ``ai_gate`` returns the AI gate;
        ``picture_source`` returns the bucket-picture source a restore copies pictures with, or None;
        ``food_check_for`` binds the food check to a job's model client; ``model_client`` returns
        the Gemini client a queued job's read is handed (only ``build_read`` calls it);
        ``decisions_client`` returns the client the Role judge asks, or None to judge nothing;
        ``variation_finder`` returns the finder to run after an import, or None to run none."""
        self._model_client = model_client
        self._decisions_client = decisions_client
        self._variation_finder = variation_finder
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
        controller = PipelineController(
            on_stage_change=self._job_rows.stage_callback(job_id), max_pause_seconds=config.MAX_PAUSE_SECONDS,
        )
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

    def build_read(
        self, params: Dict[str, Any], pictures_lost: List[LostPicture],
    ) -> JobRead:
        """The ``read`` a queued job runs: its row's ``params`` say what to read.

        A ``path`` is an upload (``filename`` and ``reader`` say how); otherwise ``url`` or
        ``text`` (and, with a text, an optional ``source_url``). A picture a URL import could not
        store is appended to ``pictures_lost`` as a LostPicture, for ``run`` to count on the job.
        """
        if params.get("path"):
            return self._read_file(params["path"], params["reader"])
        return self._read_url_or_text(params.get("url"), params.get("text"), params.get("source_url"), pictures_lost)

    def _read_url_or_text(
        self, url: Optional[str], text: Optional[str], text_source_url: Optional[str],
        pictures_lost: List[LostPicture],
    ) -> JobRead:
        async def _read(base_language: str) -> Tuple[Any, List[Chunk]]:
            client = self._model_client()
            source_text: str
            source_url: Optional[str] = text_source_url
            stored_image_url: Optional[str] = None

            page_meta = PageMeta(None, None)
            fetched_language: Optional[str] = None
            fetched_region: Optional[str] = None
            if url:
                # The page's own address from here on, so the recipe names its site and not share.google.
                source_url = page_url = await asyncio.to_thread(
                    resolve_share_link, url, base_language=base_language
                )
                # UrlReader is the one place that decides what a fetched URL means: the Jina
                # fetch, its timeout, and every refusal (an HTTP error, a timeout, a blank page,
                # a bot-protection challenge) as a UrlFetchError. This endpoint kept its own copy
                # until 2026-09-28, and #54's reader fix was dead code here until #55 copied it
                # (RecipeParser#57, Fix Roadmap F-014). The reader is synchronous, so it runs in
                # a thread.
                [fetched] = await asyncio.to_thread(UrlReader(base_language).read, page_url)
                markdown_text = fetched.text
                fetched_language, fetched_region = fetched.stated_language, fetched.stated_region
                # The page's own head first (og:image, the description), the
                # scraper's markdown second: the markdown dropped both on the
                # NYT page of 2026-09-12 and offered a logo instead.
                page_meta = await fetch_page_meta(page_url, base_language=base_language)
                # Tried in order, the first that is food stored (F-209): a page whose og:image
                # is its logo or an advert falls through to the recipe's own photo.
                recipe_id_for_img = str(uuid.uuid4())
                ask_food = self._food_check_for(client)
                candidates = page_pictures(page_meta, markdown_text, limit=MAX_PICTURE_CANDIDATES)
                last_reason = ""
                last_code: PictureLossCode = "other"  # the last refused or failed outcome's (F-1081)
                for candidate in candidates:
                    try:
                        outcome = await upload_image_to_storage(
                            candidate, recipe_id_for_img, ask_food, base_language=base_language
                        )
                    except ImageStoreError as exc:
                        # Storage itself refused: the next candidate would fare no better. The
                        # recipe goes without a picture and the job says so.
                        logger.error("The page picture of %s could not be stored: %s", url, exc)
                        # No label: the recipe is not yet extracted, so not yet named (F-1081).
                        pictures_lost.append(LostPicture(None, "not_stored", f"the picture could not be stored: {exc}"))
                        break
                    if isinstance(outcome, Stored):
                        stored_image_url = outcome.url
                        break
                    last_reason = outcome.reason
                    last_code = outcome.code
                else:
                    # Every candidate tried, none stored: one loss, the last candidate's (design 1c).
                    # A page that named no picture has no candidates and loses nothing. The
                    # candidate's address stays in the fetch's log line, not in the record.
                    if candidates:
                        logger.info("No picture of %s was stored; the last tried was %s.", url, candidates[-1])
                        pictures_lost.append(LostPicture(None, last_code, last_reason))
                source_text = html_to_text(markdown_text)
            else:
                source_text = (text or "").strip()

            # Build a single URL/text chunk for the pipeline.
            # Both URL-scraped and raw-text paths use InputType.URL so the
            # pipeline routes them through the full EXTRACT→REFINE→…→ASSEMBLE
            # sequence.  source_url is None for raw-text submissions.
            # A list of one, so IngestJobs.run takes the same shape here
            # as it does from the file endpoint.
            # The page's description is the page's own statement, so it rides
            # SourceMeta and beats the model's reading, as a Paprika entry's does.
            chunks = [
                Chunk(
                    text=source_text,
                    input_type=InputType.URL,
                    source_url=source_url,
                    image_url=stored_image_url,
                    citation=web_citation(source_url) if source_url else None,
                    meta=url_source_meta(page_meta),
                    # What the page states: its direct read's, else its head's (foreign-language D1).
                    stated_language=fetched_language or page_meta.stated_language,
                    stated_region=fetched_region if fetched_language else page_meta.stated_region,
                )
            ]
            return client, chunks

        return _read

    def _read_file(self, path: str, reader_tag: str) -> JobRead:
        async def _read(_base_language: str) -> Tuple[Any, List[Chunk]]:
            try:
                client = self._model_client()
                # Use the appropriate reader to produce List[Chunk].
                # The pipeline's stage router (_get_stages) inspects each
                # chunk's input_type and routes accordingly:
                #   PDF / EPUB          → full pipeline (EXTRACT→…→ASSEMBLE)
                #   IMAGE               → full pipeline (EXTRACT→…→ASSEMBLE)
                #   PAPRIKA_LEGACY      → full pipeline (EXTRACT→…→ASSEMBLE)
                #   MELA                → full pipeline (EXTRACT→…→ASSEMBLE)
                #   RECIPE_KEEPER, COPY_ME_THAT → full pipeline (EXTRACT→…→ASSEMBLE)
                #   PLAN_TO_EAT         → full pipeline (EXTRACT→…→ASSEMBLE)
                #   JSON_LD             → full pipeline (EXTRACT→…→ASSEMBLE)
                #   PAPRIKA_CAYENNE + embedding  → ASSEMBLE only ($0)
                #   PAPRIKA_CAYENNE no embedding → EMBED + ASSEMBLE (1 call)
                reader = formats.reader_for(reader_tag, client)
                chunks = await asyncio.to_thread(reader.read, path)
            finally:
                # A cancel may have deleted the upload already; that must not become the job's error.
                Path(path).unlink(missing_ok=True)
            return client, chunks

        return _read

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
        read: JobRead,
        failure_name: Optional[str],
        log_label: str,
        gate_after_read: bool = False,
        url_host: Optional[str] = None,
        pictures_lost: Optional[List[LostPicture]] = None,
    ) -> List[str]:
        """Run one ingestion job to its end: the half ``POST /jobs`` and ``POST /jobs/file`` share.

        Returns the ids of the recipes it imported (``JobSink.imported_ids``), however it ended.

        The owner's base language is read first, once: ``read`` fetches in it, and the pipeline reads
        the figures of a chunk whose own language is undetermined under it.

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

        ``pictures_lost`` is filled by ``read`` with each LostPicture it could not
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
            self._install_quota_wait(job_id)
            try:
                base_language = await asyncio.to_thread(
                    lambda: read_base_language(self._service_client(), user_id)
                )
                client, chunks = await read(base_language)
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
                    # An import's own lists (Recipe Keeper collections), made when a recipe in one is
                    # written, so a list is never left empty by a recipe the cap or a failure stopped.
                    ensure_lists=lambda paths: _ensure_lists(user_id, paths),
                    reload_category_ids=lambda: category_source.load_category_ids(user_id),
                    role_ids=category_source.load_role_ids(user_id),
                )
                # The read's lost pictures wait for the finalize (hand_over_url_losses): they count
                # only if a recipe is written (Cayenne F-1081, G4).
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
                    decisions_client=self._decisions_client(),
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
                        base_language=base_language,
                    )
                )
                stopped = controller.cancel_requested or signal.cancelled
                if (
                    url_host and not stopped and sink.recipe_count == 0 and sink.skipped_count == 0
                    and any(c.text for c in chunks) and all(is_short_page(c.text) for c in chunks)
                ):
                    raise UrlFetchError(f"came back almost empty. {PASTE_INSTEAD}")
                hand_over_url_losses(sink, pictures_lost or [])
                # After the hand-over, so a URL job's lost page picture is in the count (F-1081).
                logger.info(
                    "Job %s completed — %d recipe(s), %d skipped, %d refused link(s) or lost tag write(s), "
                    "%d picture(s) lost.",
                    job_id, sink.recipe_count, sink.skipped_count, sink.refused_link_count, sink.pictures_lost_count,
                )
                await asyncio.to_thread(
                    self._job_rows.finalize,
                    job_id,
                    # The controller is back at IDLE by now, so the flag is the only
                    # thing that still knows the user pressed Cancel (spec 5.1). The signal
                    # also knows a cancel that came before the controller left IDLE.
                    ended(sink.finalize_payload(True, cancelled=controller.cancel_requested or signal.cancelled)),
                )
                if url_host and sink.recipe_count > 0 and not stopped:
                    await asyncio.to_thread(self.note_refusal, url_host, False)
            except JobCancelledError:
                # Stopped by its owner at a checkpoint (Cayenne F-426): not a failure. The row
                # already reads 'cancelled' (the endpoint wrote it); this adds the counts, and
                # the recipes written before the cancel stay.
                logger.info("%s %s stopped: cancelled by its owner.", log_label, job_id)
                if sink is not None:
                    hand_over_url_losses(sink, pictures_lost or [])
                payload = (
                    sink.finalize_payload(True, cancelled=True)
                    if sink is not None
                    else {"status": "cancelled", "stage": "DONE", "updated_at": utc_timestamp()}
                )
                await asyncio.to_thread(self._job_rows.finalize, job_id, ended(payload))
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
                if sink is not None:
                    hand_over_url_losses(sink, pictures_lost or [])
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
                await asyncio.to_thread(self._job_rows.finalize, job_id, ended(payload))
            finally:
                quota_wait.install(None)
                self.active_jobs.pop(job_id, None)
                self.job_signals.pop(job_id, None)
        return sink.imported_ids if sink is not None else []

    def _install_quota_wait(self, job_id: str) -> None:
        """Install the quota wait for this one run; ``run`` clears it in its ``finally``.

        ``wait_when`` and both callbacks read ``usage.ai_context`` when they are called, so a call
        from another action (a regen, say) still raises at once, and only an import's wait is
        written to its job row. ``on_pause`` and ``on_resume`` must not raise: a row that cannot
        be written is logged, and the wait or the success goes on.
        """
        def _wait_when() -> bool:
            ctx = usage.ai_context.get()
            return ctx is None or ctx.action == "import"

        def _chunked_sleep(seconds: float) -> None:
            remaining = seconds
            while remaining > 0:
                chunk = min(remaining, float(config.QUOTA_WAIT_CHUNK_SECS))
                job_signal.sleep(chunk)
                remaining -= chunk

        def _on_pause(delay: float) -> None:
            try:
                ctx = usage.ai_context.get()
                if ctx is None or ctx.action != "import" or not ctx.job_id:
                    return
                self._job_rows.write_quota_wait(ctx.job_id, delay)
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a progress message must never stop the wait, logged  # fail-loud.quota-cancel-ok: a database write raises neither
                logger.exception("Job %s: could not record the quota wait.", job_id)

        def _on_resume() -> None:
            try:
                ctx = usage.ai_context.get()
                if ctx is None or ctx.action != "import" or not ctx.job_id:
                    return
                self._job_rows.clear_quota_wait(ctx.job_id)
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a success must not become a failure, logged  # fail-loud.quota-cancel-ok: a database write raises neither
                logger.exception("Job %s: could not clear the quota wait.", job_id)

        quota_wait.install(quota_wait.QuotaWait(
            sleep=_chunked_sleep, on_pause=_on_pause, on_resume=_on_resume, wait_when=_wait_when,
        ))

    async def serve(self, stop: asyncio.Event) -> None:
        """Claim one pending ingest at a time and run it while holding ``heavy_slot``.

        A pending ingest whose upload is gone (the process restarted and the temp file went with
        it) is ended as interrupted, as the liveness reaper ends a running one. A stale running
        ingest is not reclaimed here: it has no cursor, and the reaper ends it.
        """
        while not stop.is_set():
            try:
                await self._serve_once(stop)
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: logged, then the dispatcher retries  # fail-loud.quota-cancel-ok: the poll and the claim are database calls, and run already catches a quota stop and a cancel
                logger.exception("Ingest dispatcher: an iteration failed; trying again in 10 s.")
                # Here, after ``_serve_once``'s ``finally`` has released ``heavy_slot``.
                await asyncio.sleep(10)

    async def _serve_once(self, stop: asyncio.Event) -> None:
        """One pass of ``serve``: wait for a pending ingest, or claim and run one."""
        sb = self._service_client()
        if sb is None:
            await asyncio.sleep(10)
            return
        def _probe() -> list:
            return (
                sb.table("ingestion_jobs").select("id")
                .eq("kind", "ingest").eq("status", "pending")
                .limit(1).execute().data or []
            )

        # A thread, so a slow database never stalls the event loop; an error in it is raised
        # here, to ``serve``'s handler.
        pending = await asyncio.to_thread(_probe)
        if not pending:
            try:
                await asyncio.wait_for(stop.wait(), timeout=10)
            except asyncio.TimeoutError:
                pass
            return
        await asyncio.to_thread(heavy_slot.acquire)
        try:
            job = await asyncio.to_thread(claim_pending, sb, "ingest")
            if job is None:
                return
            await self.run_claimed(job)
        finally:
            heavy_slot.release()

    async def run_claimed(self, job: Dict[str, Any]) -> None:
        """Run one claimed ingest row to its end: what ``serve`` does after a successful claim.

        ``job`` is the row the claim returned (``id``, ``user_id`` and ``params``). An upload that
        is gone ends the row as interrupted. A read that cannot be built, or a job that cannot be
        registered, ends the row as an error and leaves nothing in the registries.

        Then the variation finder, where there is one, is asked about the recipes the job imported. The
        row is finished and the upload gone by then, so it cannot change how the import ended.
        """
        job_id, user_id = job["id"], job["user_id"]
        params = dict(job.get("params") or {})
        path = params.get("path")
        if path and not Path(path).is_file():
            await asyncio.to_thread(
                self._job_rows.finalize, job_id,
                ended({"status": "error", "stage": "ERROR", "error_message": INTERRUPTED_MESSAGE,
                       "updated_at": utc_timestamp()}),
            )
            return
        name = params.get("url") or params.get("filename")
        pictures: List[LostPicture] = []
        try:
            read = self.build_read(params, pictures)
            controller = self.register(job_id, user_id)
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and written to the job row as its error  # fail-loud.quota-cancel-ok: building a read and registering call no model and meet no checkpoint
            logger.error("Job %s could not start: %s", job_id, exc, exc_info=True)
            self.active_jobs.pop(job_id, None)
            self.job_signals.pop(job_id, None)
            await asyncio.to_thread(
                self._job_rows.finalize, job_id,
                ended({"status": "error", "stage": "ERROR", "error_message": job_error_message(name, exc),
                       "updated_at": utc_timestamp()}),
            )
            return
        try:
            imported = await self.run(
                job_id, user_id, controller, read, name, "Job",
                gate_after_read=bool(params.get("gate_after_read")),
                url_host=host_of(params["url"]) if params.get("url") else None,
                pictures_lost=pictures,
            )
        finally:
            # The read removes the upload it has read; a job that ended before its read still has it.
            if params.get("path"):
                Path(params["path"]).unlink(missing_ok=True)
        finder = self._variation_finder() if imported else None
        if finder is not None:
            await asyncio.to_thread(finder.run, user_id, job_id, imported)
