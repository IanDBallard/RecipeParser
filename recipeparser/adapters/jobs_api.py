"""
recipeparser/adapters/jobs_api.py — the job endpoints that do not run an import:
GET /jobs/{job_id}, POST /jobs/{job_id}/pause|resume|cancel, and POST /jobs/recategorize.

Kept out of api.py (architecture compliance roadmap, Phase 3c). ``build_router`` takes the
auth and AI-gate dependencies, the service-client factory and this process's two job
registries rather than importing them, so this module never imports api.py — the
shares_api.py pattern. The registries are the dicts ``IngestJobs`` (ingest_jobs.py) keeps and its
jobs fill; they are shared, not copied.
"""
from __future__ import annotations

import logging
import os
import uuid
from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from recipeparser.adapters.auth import blank_subject
from recipeparser.core import job_signal
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.fsm import PipelineController, PipelineStatus
from recipeparser.core.taxonomy import descendants_of, subtree_ids

logger = logging.getLogger(__name__)

# A literal, as idempotency.py does: the HTTP_422_UNPROCESSABLE_ENTITY name is deprecated in newer Starlette.
HTTP_422 = 422


class AsyncJobResponse(BaseModel):
    """Returned immediately by POST /jobs and POST /jobs/file (fire-and-forget)."""
    job_id: str


class JobStatusResponse(BaseModel):
    """Returned by GET /jobs/{job_id}."""
    job_id: str
    status: str   # PipelineStatus.value string


def _owned_controller(
    active_jobs: Dict[str, Tuple[str, PipelineController]], job_id: str, user: dict[str, Any],
) -> PipelineController:
    """Return the caller's own job, or 404.

    Not 403 for someone else's job: that would confirm the id exists and make
    the registry enumerable.

    A blank caller subject is refused outright, independently of whether it
    matches the stored owner: verify_supabase_jwt already rejects a blank
    subject before a real request can reach here, but this is a second line
    of defence — a blank subject must never match anything, including a
    registry entry that (via some future bug, or a pre-fix leftover row) is
    itself owned by a blank value.
    """
    sub = user.get("sub", "")
    entry = active_jobs.get(job_id)
    if blank_subject(sub) or entry is None or entry[0] != sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )
    return entry[1]


class RecategorizeRequest(BaseModel):
    """Request body for POST /jobs/recategorize."""
    category_ids: list[str]


def _owned_job_row(get_service_client: Callable[[], Any], job_id: str, sub: str) -> Optional[dict[str, Any]]:
    """The caller's own job row (any kind), or None.

    None covers: no such row, not the caller's, and no Supabase configured (tests, the
    desktop app). A failed read is None too: the in-process registry still answers for a
    job running here, and anything else is a 404 the client words as "couldn't be
    cancelled" — better than a 500 for a read that may succeed a moment later.
    """
    sb = get_service_client()
    if sb is None:
        return None
    try:
        rows = (
            sb.table("ingestion_jobs").select("id,status,kind,params")
            .eq("id", job_id).eq("user_id", sub)
            .limit(1).execute().data or []
        )
    except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a failed read is None, logged (docstring)  # fail-loud.quota-cancel-ok: a database read raises neither
        logger.exception("Could not read job %s while cancelling.", job_id)
        return None
    return rows[0] if rows else None


def build_router(
    verify_jwt: Callable[..., Dict[str, Any]],
    require_ai: Callable[..., None],
    get_service_client: Callable[[], Any],
    active_jobs: Dict[str, Tuple[str, PipelineController]],
    job_signals: Dict[str, job_signal.JobSignal],
) -> APIRouter:
    """The job status, control and recategorise endpoints. ``active_jobs`` and ``job_signals``
    are this process's registries (job id -> owner and controller; job id -> signal)."""
    router = APIRouter()

    # ---------------------------------------------------------------------------
    # POST /jobs/recategorize  — queue a bulk recategorise (philosophy spec 6.1)
    # ---------------------------------------------------------------------------

    @router.post("/jobs/recategorize", response_model=AsyncJobResponse, status_code=202)
    def submit_recategorize_job(
        body: RecategorizeRequest,
        user: dict[str, Any] = Depends(verify_jwt),
        _gate: None = Depends(require_ai),
    ) -> AsyncJobResponse:
        """Queue a bulk recategorise over the caller's whole library.

        The client does NOT insert this row. ``ingestion_jobs`` carries a
        SELECT-only policy, so a PowerSync insert is rejected 42501 and the
        connector drops it silently — which is why the capability sat unreachable
        from the day it was specified until 2026-09-13. This endpoint holds the
        service role and does the two things that must not be trusted to a device:
        it checks the caller owns every id, and it expands each one to its subtree.

        Returns 202 + ``{ job_id }``; ``RecatWorker`` picks the row up on its next
        poll. Nothing runs without this call.
        """
        user_id: str = user.get("sub", "")
        requested = [cid for cid in dict.fromkeys(body.category_ids) if cid]
        if not requested:
            raise HTTPException(
                status_code=HTTP_422,
                detail="No categories given: a recategorise job needs at least one.",
            )

        sb = get_service_client()
        if sb is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Recipe AI is not configured to queue this job.",
            )

        rows = (
            sb.table("categories").select("id,name,parent_id,key").eq("user_id", user_id).execute().data or []
        )
        owned = {r["id"] for r in rows if r.get("id")}
        unknown = [cid for cid in requested if cid not in owned]
        if unknown:
            # The count, never the ids: echoing them back would confirm which of a
            # guessed set exist, and this is the one place a caller names rows it may
            # not own. Same reasoning as _owned_controller's 404-not-403.
            raise HTTPException(
                status_code=HTTP_422,
                detail=f"{len(unknown)} of {len(requested)} categories were not found.",
            )

        # Lists are the user's own bookkeeping, never a taxonomy: refuse the Lists
        # root and anything under it before a job exists.
        if any(cid in subtree_ids("lists", rows) for cid in requested):
            raise HTTPException(
                status_code=HTTP_422,
                detail="Lists can't be tagged automatically.",
            )
        # Role is judged by its own two questions (core/roles.py): it is never an AI axis either.
        if any(cid in subtree_ids("role", rows) for cid in requested):
            raise HTTPException(
                status_code=HTTP_422,
                detail="Role is set from each recipe's yield, not tagged automatically.",
            )

        # D4: a folder offers its subtree. Expanded here, with the same walk the
        # worker builds its axes from, so what the job carries and what the model is
        # offered cannot drift apart.
        expanded: list[str] = []
        for cid in requested:
            for descendant in descendants_of(cid, rows):
                if descendant not in expanded:
                    expanded.append(descendant)

        names = [r["name"] for r in rows if r.get("id") in set(requested)]
        hint = ", ".join(n for n in names if n)[:80]

        job_id = str(uuid.uuid4())
        now = utc_timestamp()
        try:
            sb.table("ingestion_jobs").insert({
                "id": job_id,
                "user_id": user_id,
                "kind": "recategorize",
                # pending, not running: the worker claims it, and the claim is the
                # compare-and-swap that stops two workers taking the same job.
                "status": "pending",
                "stage": "IDLE",
                "progress_pct": 0,
                "recipe_count": 0,
                "skipped_count": 0,
                "skipped": [],
                "params": {"category_ids": expanded},
                "source_hint": hint,
                "error_message": None,
                "created_at": now,
                "updated_at": now,
            }).execute()
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and raised as a 503  # fail-loud.quota-cancel-ok: a database insert raises neither
            # Unlike the ingest insert, this one IS raised: there is no background work
            # already running that the row merely describes. If the row is not there,
            # nothing will ever happen, and the caller needs to know now.
            logger.exception("Could not queue recategorise job for user %s.", user_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not queue the job.",
            ) from exc

        logger.info(
            "Recategorise job %s queued (user=%s, %d requested -> %d with descendants).",
            job_id, user_id, len(requested), len(expanded),
        )
        return AsyncJobResponse(job_id=job_id)

    # ---------------------------------------------------------------------------
    # GET /jobs/{job_id}  — status polling
    # ---------------------------------------------------------------------------

    @router.get("/jobs/{job_id}", response_model=JobStatusResponse)
    def get_job_status(
        job_id: str,
        user: dict[str, Any] = Depends(verify_jwt),
    ) -> JobStatusResponse:
        """Return the status of the caller's job, read from its row.

        A pending ingest is only a row, so the row answers. When this process holds the job's
        controller and it is paused, pausing or cancelling, that FSM value is shown instead:
        the row has no such status. 404 if there is no such job of the caller's.
        """
        sub = user.get("sub", "")
        if blank_subject(sub):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        row = _owned_job_row(get_service_client, job_id, sub)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        shown = row.get("status") or ""
        entry = active_jobs.get(job_id)
        if entry is not None and entry[0] == sub:
            fsm = entry[1].status.value
            if fsm in ("paused", "pausing", "cancelling"):
                shown = fsm
        return JobStatusResponse(job_id=job_id, status=shown)

    # ---------------------------------------------------------------------------
    # POST /jobs/{job_id}/pause|resume|cancel  — control endpoints
    # ---------------------------------------------------------------------------

    def _local_controller(job_id: str, user: dict[str, Any]) -> PipelineController:
        """The caller's controller for a job this process runs. Otherwise 404 when the caller
        has no such job row, and 409 when the row exists but nothing here can pause it (a
        pending ingest is only a row)."""
        sub = user.get("sub", "")
        try:
            return _owned_controller(active_jobs, job_id, user)
        except HTTPException:
            pass  # no controller of the caller's here: the row decides between 404 and 409
        if blank_subject(sub) or _owned_job_row(get_service_client, job_id, sub) is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Job '{job_id}' is not running here, so it cannot be paused or resumed.",
        )

    @router.post("/jobs/{job_id}/pause", status_code=200)
    def pause_job(job_id: str, user: dict[str, Any] = Depends(verify_jwt)) -> dict[str, str]:
        """Request a pause on the caller's running job; 409 when this process does not run it."""
        controller = _local_controller(job_id, user)
        controller.request_pause()
        return {"job_id": job_id, "status": controller.status.value}

    @router.post("/jobs/{job_id}/resume", status_code=200)
    def resume_job(job_id: str, user: dict[str, Any] = Depends(verify_jwt)) -> dict[str, str]:
        """Resume the caller's paused job; 409 when this process does not run it."""
        controller = _local_controller(job_id, user)
        controller.request_resume()
        return {"job_id": job_id, "status": controller.status.value}

    @router.post("/jobs/{job_id}/cancel", status_code=200)
    def cancel_job(job_id: str, user: dict[str, Any] = Depends(verify_jwt)) -> dict[str, str]:
        """Cancel the caller's job: 200 when it is now cancelled, 404 or 409 when nothing could be.

        The row is the one source of truth (Cayenne F-426). Cancelling writes
        ``status = 'cancelled'`` to it at once, for both kinds:

        - a recategorise job runs in the background worker, possibly in another process and
          possibly not started yet, which reads the row between batches;
        - an ingest job runs in this process, so its ``JobSignal`` is set as well and the job
          stops at its next checkpoint: between stages, between chunks, between Gemini
          retries and inside a back-off wait. Recipes it already wrote stay; it then adds its
          counts to the row. Another instance running it learns from the row on its next
          liveness tick.

        Until 2026-10-18 an ingest cancel only asked the job's in-memory controller, which
        ignored it while the job was still reading its source (``invalid transition (idle,
        'cancel')``) — the whole of a photo's OCR — and answered 200 regardless. Now 404 means
        no such job of the caller's (never 403: someone else's job must not be told apart from
        none), and 409 means it has already finished.

        The client cannot make the row write itself: ``ingestion_jobs`` is SELECT-only to it
        (philosophy spec 6.3, amended 2026-09-13).
        """
        sub = user.get("sub", "")
        if blank_subject(sub):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        entry = active_jobs.get(job_id)
        local = entry is not None and entry[0] == sub
        row = _owned_job_row(get_service_client, job_id, sub)
        if row is None and not local:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")

        if row is not None:
            current = row.get("status")
            if current not in ("pending", "running"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Job '{job_id}' has already finished ({current}).",
                )
            sb = get_service_client()
            won_pending: list[Any] = []
            if sb is not None:
                cancelled = {"status": "cancelled", "updated_at": utc_timestamp()}
                if current == "pending" and row.get("kind") == "ingest":
                    # Never claimed, so no worker will finalize it: this is its last write (Cayenne F-1064).
                    won_pending = sb.table("ingestion_jobs").update({**cancelled, "stage": "DONE"}).eq(
                        "id", job_id,
                    ).eq("user_id", sub).eq("status", "pending").execute().data or []
                if not won_pending:
                    sb.table("ingestion_jobs").update(cancelled).eq("id", job_id).eq("user_id", sub).in_(
                        "status", ["pending", "running"],
                    ).execute()
            if row.get("kind") == "recategorize":
                logger.info("Recategorise job %s cancelled by its owner.", job_id)
                return {"job_id": job_id, "status": "cancelled"}
            # Only a pending ingest's upload is deleted, and only when this cancel's pending-only update
            # won the row: a job claimed meanwhile is running and may still be reading the file.
            path = (row.get("params") or {}).get("path") if won_pending else None
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    logger.exception("Job %s: could not delete the upload after cancel.", job_id)

        if local:
            signal = job_signals.get(job_id)
            if signal is not None:
                signal.cancel()
            assert entry is not None
            controller = entry[1]
            # The controller only takes a cancel once the pipeline is running; before that the
            # signal alone stops the job, and asking the controller would only log a warning.
            if controller.status != PipelineStatus.IDLE:
                controller.request_cancel()
        logger.info("Ingest job %s cancelled by its owner%s.", job_id, "" if local else " (not running here)")
        return {"job_id": job_id, "status": "cancelled"}

    return router
