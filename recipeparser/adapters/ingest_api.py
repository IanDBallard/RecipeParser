"""
recipeparser/adapters/ingest_api.py — the two endpoints that start an import: POST /jobs (a web
address or pasted text) and POST /jobs/file (an upload).

Each answers 202 with the job's id at once and runs the job in the background through
``IngestJobs.run`` (ingest_jobs.py). Kept out of api.py (architecture compliance roadmap, Phase
3c). ``build_router`` takes the auth and AI-gate dependencies, the client factory, the jobs, the
job rows, the idempotency cache and the food check rather than importing them, so this module
never imports api.py — the shares_api.py pattern.
"""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from pydantic import BaseModel

from recipeparser.adapters.idempotency import HEADER as IDEMPOTENCY_HEADER
from recipeparser.adapters.idempotency import IdempotencyCache
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.job_records import JobRecords
from recipeparser.adapters.jobs_api import AsyncJobResponse
from recipeparser.adapters.upload_rules import too_large_sentence
from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.picture_check import AskFood
from recipeparser.exceptions import UnsupportedUploadError
from recipeparser.io import formats

logger = logging.getLogger(__name__)

# A literal, as idempotency.py does: the HTTP_422_UNPROCESSABLE_ENTITY name is deprecated in newer Starlette.
HTTP_422 = 422

# An upload is copied to its temporary file this many bytes at a time.
COPY_CHUNK_BYTES = 1024 * 1024

_SOURCE_URL_MAX = 2000


class JobsRequest(BaseModel):
    """Request body for POST /jobs."""
    url: Optional[str] = None
    text: Optional[str] = None
    # The web address a pasted text came from: kept as the recipe's source, never fetched.
    source_url: Optional[str] = None


def build_router(
    verify_jwt: Callable[..., Dict[str, Any]],
    require_ai_import: Callable[..., None],
    require_ai_import_upload: Callable[..., bool],
    get_client: Callable[[], Any],
    ingest: IngestJobs,
    job_rows: JobRecords,
    idempotency: IdempotencyCache,
    food_check_for: Callable[[Any], AskFood],
) -> APIRouter:
    """POST /jobs and POST /jobs/file. ``require_ai_import_upload`` returns True when it deferred the
    AI gate to the job (a .paprikarecipes upload)."""
    router = APIRouter()

    def _queue(
        job_id: str,
        user_id: str,
        source_hint: str | None,
        params: dict,
        tmp_path: str | None = None,
    ) -> None:
        try:
            job_rows.create(job_id, user_id, source_hint=source_hint, params=params)
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and raised as a 503  # fail-loud.quota-cancel-ok: a database insert raises neither
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    logger.exception("Job %s: could not delete the upload after a failed insert.", job_id)
            logger.exception("Could not queue ingest job for user %s.", user_id)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not queue the job.",
            ) from exc

    @router.post("/jobs", response_model=AsyncJobResponse, status_code=202)
    async def submit_job(
        body: JobsRequest,
        user: dict[str, Any] = Depends(verify_jwt),
        _gate: None = Depends(require_ai_import),
        idempotency_key: Optional[str] = Header(default=None, alias=IDEMPOTENCY_HEADER),
    ) -> AsyncJobResponse:
        """Fire-and-forget URL or text ingestion job.

        Returns 202 + ``{ job_id }`` immediately.  The pipeline runs in the
        background via ``asyncio.to_thread()``.  Recipes appear in the app
        automatically when PowerSync syncs the new ``recipes`` row written by
        the pipeline.
        """
        if not body.url and not body.text:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Either 'url' or 'text' must be provided.",
            )

        if body.source_url is not None:
            if not body.text or body.url:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="'source_url' is accepted only together with 'text'.",
                )
            if len(body.source_url) > _SOURCE_URL_MAX or not body.source_url.lower().startswith("https://"):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"'source_url' must be an https address of at most {_SOURCE_URL_MAX} characters.",
                )

        user_id: str = user.get("sub", "")
        with idempotency.once(user_id, idempotency_key) as slot:
            if slot.replay is not None:
                return AsyncJobResponse(**slot.replay)
            job_id = str(uuid.uuid4())
            _queue(
                job_id,
                user_id,
                body.url or None,
                {"url": body.url}
                if body.url
                else {"text": body.text, **({"source_url": body.source_url} if body.source_url else {})},
            )
            slot.done({"job_id": job_id})
            return AsyncJobResponse(job_id=job_id)

    # ---------------------------------------------------------------------------
    # POST /jobs/file  — canonical file upload fire-and-forget endpoint
    # ---------------------------------------------------------------------------

    @router.post("/jobs/file", response_model=AsyncJobResponse, status_code=202)
    async def submit_file_job(
        file: UploadFile = File(...),
        user: dict[str, Any] = Depends(verify_jwt),
        gate_after_read: bool = Depends(require_ai_import_upload),
        idempotency_key: Optional[str] = Header(default=None, alias=IDEMPOTENCY_HEADER),
    ) -> AsyncJobResponse:
        """Fire-and-forget file upload ingestion job.

        Accepts PDF, EPUB, .paprikarecipes, .melarecipes / .melarecipe, .crumb, .zip (Recipe Keeper,
        Copy Me That or Crouton) or a photo (JPEG or PNG), or a .json / .jsonld file of schema.org
        Recipe JSON-LD.
        Routes to the correct reader via ``formats.recognise()``; a .zip is identified by
        what is inside it (``formats.identify_zip()``) once it is saved.  Returns 202 +
        ``{ job_id }`` immediately.
        """
        filename = file.filename or ""
        content_type = file.content_type or ""

        try:
            kind = formats.recognise(filename, content_type)
        except UnsupportedUploadError as exc:
            raise HTTPException(
                status_code=HTTP_422,
                detail=str(exc),
            ) from exc

        user_id: str = user.get("sub", "")
        with idempotency.once(user_id, idempotency_key) as slot:
            if slot.replay is not None:
                return AsyncJobResponse(**slot.replay)
            # The upload goes to a temporary file in 1 MB pieces (readers take a path), so a large
            # Paprika library is never held in memory. Starlette has already spooled the body to disk.
            # `kind` cannot be `formats.LOOK_INSIDE` here, because LOOK_INSIDE only comes from a `.zip`
            # name, whose suffix is never empty.
            suffix = Path(filename).suffix or dict(kind.upload_suffix).get(content_type, ".bin")
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                await asyncio.to_thread(shutil.copyfileobj, file.file, tmp, COPY_CHUNK_BYTES)
                tmp_path = tmp.name
                size = tmp.tell()

            if kind is formats.LOOK_INSIDE:
                # Before the ceiling: a .zip that is not an export is a 422 at any size.
                try:
                    kind = await asyncio.to_thread(formats.identify_zip, tmp_path)
                except UnsupportedUploadError as exc:
                    os.unlink(tmp_path)
                    raise HTTPException(
                        status_code=HTTP_422,
                        detail=str(exc),
                    ) from exc

            # The ceiling (config.MAX_UPLOAD_BYTES), after the type check so a small .docx is still a 422.
            # A Paprika or Mela library export is exempt: it is a whole library with its photos, not a
            # single item, and its reader takes one entry at a time, bounding each. One shared Mela
            # recipe (.melarecipe) is a single item and keeps the ceiling (owner ruling 2026-11-18).
            # A Recipe Keeper, Copy Me That or Crouton export is a whole library too (Recipe Keeper import
            # design 5.2); one shared Crouton recipe (.crumb) is a single item and keeps the ceiling.
            if not kind.library and size > MAX_UPLOAD_BYTES:
                os.unlink(tmp_path)
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=too_large_sentence(size, MAX_UPLOAD_BYTES),
                )
            job_id = str(uuid.uuid4())

            params = {"path": Path(tmp_path).as_posix(), "filename": filename, "reader": kind.reader}
            if gate_after_read:
                # The endpoint deferred the AI gate to the job: the dispatcher runs it after the read.
                params["gate_after_read"] = True
            _queue(
                job_id,
                user_id,
                filename or None,
                params,
                tmp_path,
            )
            slot.done({"job_id": job_id})
            return AsyncJobResponse(job_id=job_id)

    return router
