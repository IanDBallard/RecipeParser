"""
recipeparser/adapters/job_records.py — an ingest job's row in ``ingestion_jobs``.

The row the Cayenne app polls: created before the job starts, its stage, progress and chunk
count written as the job runs, and its terminal state written once at the end. Each write
says in its docstring whether a failure is raised or logged. Kept out of api.py
(architecture compliance roadmap, Phase 3c).

``JobRecords`` takes the service-client factory and the live-write guard rather than
importing them, so this module never imports api.py; api.py passes both as lambdas, looked
up per call, so a test can replace them there.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Callable, Dict, Optional

from recipeparser.core import job_signal
from recipeparser.core.clock import utc_timestamp
from recipeparser.exceptions import _duration

logger = logging.getLogger(__name__)


class JobRecords:
    """The writes to one process's ingest job rows."""

    def __init__(self, service_client: Callable[[], Any], live_writes_blocked: Callable[[], bool]) -> None:
        """``service_client`` returns the service-role client or None; ``live_writes_blocked`` is
        True in a test run that must not reach a real project."""
        self._service_client = service_client
        self._live_writes_blocked = live_writes_blocked

    def create(
        self,
        job_id: str,
        user_id: str,
        source_hint: Optional[str] = None,
        *,
        params: dict | None = None,
    ) -> None:
        """INSERT the initial ingestion_jobs row into Supabase.

        Called synchronously before the background task is fired so the row
        exists immediately and the Cayenne app can start polling.

        A failed insert is raised, because the row is the queue.
        """
        sb = self._service_client()
        if sb is None:
            logger.warning("Job %s: Supabase credentials not set — skipping ingestion_jobs INSERT.", job_id)
            return
        now = utc_timestamp()
        sb.table("ingestion_jobs").insert({
            "id": job_id,
            "user_id": user_id,
            "kind": "ingest",
            "status": "pending",
            "stage": "IDLE",
            "progress_pct": 0,
            "recipe_count": 0,
            "skipped_count": 0,
            "skipped": [],
            "params": params or {},
            "source_hint": source_hint,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }).execute()
        logger.info("Job %s: ingestion_jobs row created (user=%s).", job_id, user_id)

    def finalize(self, job_id: str, payload: dict[str, Any]) -> None:
        """UPDATE ingestion_jobs to the terminal state the JobSink built.

        The payload comes from JobSink.finalize_payload, which is where the rules
        about counts and progress live.

        A failed write is tried once more. If that fails too it is logged at ERROR and
        NOT re-raised: this runs as the job's last step, after the recipes are written,
        so there is no caller left to tell. The row is left ``running``, and the ingest
        liveness reaper (``adapters/ingest_liveness.reap_stale_ingests``) ends it: the
        caller's ``finally`` drops the job from ``_active_jobs``, so its heartbeat stops
        and the row goes stale within ``LEASE_MINUTES`` and is ended as an error with
        ``INTERRUPTED_MESSAGE``. The cook is told the import stopped rather than seeing
        it run for ever; the counts this payload carried are lost (they are in the log).
        """
        if self._live_writes_blocked():
            logger.warning("Test run: skipping the finalize for job %s.", job_id)
            return
        sb = self._service_client()
        if sb is None:
            logger.warning("Job %s: Supabase credentials not set — skipping ingestion_jobs finalize.", job_id)
            return
        for attempt in (1, 2):
            try:
                # Never over a row already ended as an error by someone else: the liveness tick ends a
                # hung job's row and cancels the job, and a job that wakes later must not overwrite
                # that ending with its own. 'cancelled' stays writable: the cancel endpoint writes the
                # status first and the job adds its counts here (Cayenne F-426).
                sb.table("ingestion_jobs").update(payload).eq("id", job_id).in_(
                    "status", ["pending", "running", "cancelled"]
                ).execute()
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: retried once, then left to the liveness reaper (docstring)  # fail-loud.quota-cancel-ok: a database call raises neither
                if attempt == 1:
                    logger.warning("Job %s: finalizing the ingestion_jobs row failed — trying once more.", job_id,
                                   exc_info=True)
                    continue
                logger.error(
                    "Job %s: COULD NOT FINALIZE the ingestion_jobs row (twice) — it stays running until the "
                    "liveness reaper ends it. Lost payload: %s",
                    job_id, payload, exc_info=True,
                )
                return
            logger.info(
                "Job %s: finalized — status=%s, recipes=%s, skipped=%s.",
                job_id, payload.get("status"), payload.get("recipe_count"), payload.get("skipped_count"),
            )
            return


    def stage_callback(self, job_id: str) -> Callable[[str], None]:
        """
        Return a synchronous ``StageChangeCallback`` that writes the new stage
        name to ``ingestion_jobs.stage`` in Supabase.

        Called from a ThreadPoolExecutor worker thread (pipeline.run runs in
        asyncio.to_thread), so we use the synchronous supabase-py client.

        Failures are logged but **re-raised** (§11.4 — FAIL LOUDLY): a silent
        failure here leaves the Cayenne app showing a stale stage label, which
        is indistinguishable from a zombie job.
        """
        supabase_url = os.environ.get("SUPABASE_URL", "")
        supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

        def _on_stage_change(stage: str) -> None:
            job_signal.touch()
            if self._live_writes_blocked():
                logger.warning("Test run: skipping the stage update for job %s.", job_id)
                return
            if not supabase_url or not supabase_key:
                logger.warning(
                    "Job %s: Supabase credentials not set — cannot update stage to '%s'.",
                    job_id, stage,
                )
                return
            try:
                from supabase import create_client  # type: ignore[import-not-found]
                sb = create_client(supabase_url, supabase_key)
                # Only while the row is still running: the cancel endpoint writes 'cancelled'
                # first, and a stage write must not flip it back (Cayenne F-426).
                sb.table("ingestion_jobs").update({
                    "stage": stage,
                    "status": "running",
                    "updated_at": utc_timestamp(),
                }).eq("id", job_id).in_("status", ["pending", "running"]).execute()
                logger.debug("Job %s: stage → %s", job_id, stage)
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and re-raised (§11.4)  # fail-loud.quota-cancel-ok: a database call raises neither
                logger.exception(
                    "Job %s: failed to update ingestion_jobs.stage to '%s' — re-raising (§11.4).",
                    job_id, stage,
                )
                raise

        return _on_stage_change


    def progress_writer(self, job_id: str) -> Callable[[int], None]:
        """Write one whole-percent progress update to the job row.

        Unlike the stage callback this does not re-raise: a missed percentage is a
        bar that lags, not a job whose state is unknowable. Because of that, the
        *entire* body — including building the Supabase client — runs inside the
        try/except: RecipePipeline.run's on_progress callback deliberately
        re-raises, so any exception that escaped this function would kill the
        whole import over nothing worse than a stale progress bar.
        """
        def _write(pct: int) -> None:
            job_signal.touch()
            if self._live_writes_blocked():
                return
            try:
                sb = self._service_client()
                if sb is None:
                    return
                sb.table("ingestion_jobs").update({
                    "progress_pct": pct,
                    "updated_at": utc_timestamp(),
                }).eq("id", job_id).in_("status", ["pending", "running"]).execute()
            except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a missed percentage is a bar that lags, logged (docstring)  # fail-loud.quota-cancel-ok: a database call raises neither
                logger.exception("Job %s: failed to write progress %d%%.", job_id, pct)

        return _write

    def write_quota_wait(self, job_id: str, delay: float) -> None:
        """Tell the cook the job is waiting for the daily AI quota to reset.

        Writes ``error_message`` and ``error_reason`` only; the job stays ``running`` at its stage
        and percentage. Only a ``running`` row is written, so a late write never lands on a row that
        has already finished. A failed write is raised: the caller (the quota wait's ``on_pause``) logs it.
        """
        if self._live_writes_blocked():
            logger.warning("Test run: skipping the quota-wait write for job %s.", job_id)
            return
        sb = self._service_client()
        if sb is None:
            return
        sb.table("ingestion_jobs").update({
            "error_message": f"Waiting for the daily AI quota. It resets in about {_duration(delay)}.",
            "error_reason": {"code": "quota_wait", "retry_after_secs": int(delay)},
            "updated_at": utc_timestamp(),
        }).eq("id", job_id).eq("status", "running").execute()

    def clear_quota_wait(self, job_id: str) -> None:
        """Remove the quota-wait message once a call goes through, from a ``running`` row only.
        A failed write is raised."""
        if self._live_writes_blocked():
            logger.warning("Test run: skipping the quota-wait clear for job %s.", job_id)
            return
        sb = self._service_client()
        if sb is None:
            return
        sb.table("ingestion_jobs").update({
            "error_message": None,
            "error_reason": None,
            "updated_at": utc_timestamp(),
        }).eq("id", job_id).eq("status", "running").execute()

    def update_total_chunks(self, job_id: str, total: int, source_hint: Optional[str] = None) -> None:
        """Record how many chunks this job will attempt, and which source they carry.

        The ingestion_jobs row is inserted before the background task is scheduled
        and the source is only read inside the job, so the INSERT cannot carry this
        number — it arrives as an UPDATE once the reader has returned and before
        the pipeline starts. The column is nullable for exactly that window.

        Like the progress writer and unlike everything else here, this logs and
        returns rather than re-raising (§11.4's third deliberate exception): a
        missing denominator is a notice that omits "of 827", not a job whose state
        is unknowable. The entire body — including building the client, which can
        itself raise — is inside the try, which is also what keeps a deploy that
        ran before Cayenne migration 011 costing one number instead of the import.

        ``source_hint`` rides the same UPDATE (design 2026-09-11): once the reader
        has returned, the job's hint becomes the recipes' source_key, so a
        Recent-imports row opens the library on exactly what the job wrote. It is
        sent only when known; None leaves the row's hint as the endpoint set it.
        """
        if self._live_writes_blocked():
            logger.warning("Test run: skipping the total_chunks update for job %s.", job_id)
            return
        try:
            sb = self._service_client()
            if sb is None:
                return
            payload: Dict[str, Any] = {
                "total_chunks": total,
                "updated_at": utc_timestamp(),
            }
            if source_hint is not None:
                payload["source_hint"] = source_hint
            sb.table("ingestion_jobs").update(payload).eq("id", job_id).execute()
            logger.info("Job %s: total_chunks = %d, source_hint = %r.", job_id, total, source_hint)
        except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a missing denominator, logged (docstring)  # fail-loud.quota-cancel-ok: a database call raises neither
            logger.exception("Job %s: failed to write total_chunks=%d.", job_id, total)
