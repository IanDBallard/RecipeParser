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
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile, status
from pydantic import BaseModel

from recipeparser.adapters.idempotency import HEADER as IDEMPOTENCY_HEADER
from recipeparser.adapters.idempotency import IdempotencyCache
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.job_records import JobRecords
from recipeparser.adapters.jobs_api import AsyncJobResponse
from recipeparser.adapters.page_fetch import (
    fetch_page_meta,
    html_to_text,
    upload_image_to_storage,
    url_picture_candidates,
    url_source_meta,
)
from recipeparser.adapters.upload_rules import select_reader, too_large_sentence
from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.citation import web_citation
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import AskFood
from recipeparser.exceptions import ImageStoreError
from recipeparser.io.readers.epub import EpubReader as _EpubReader
from recipeparser.io.readers.image import ImageReader as _ImageReader
from recipeparser.io.readers.mela import MelaReader as _MelaReader
from recipeparser.io.readers.paprika import PaprikaReader as _PaprikaReader
from recipeparser.io.readers.pdf import PdfReader as _PdfReader
from recipeparser.io.readers.url import PageMeta, UrlReader

logger = logging.getLogger(__name__)

# An upload is copied to its temporary file this many bytes at a time.
COPY_CHUNK_BYTES = 1024 * 1024

# When a photo arrives with no extension, the temp file the reader opens needs
# one PyMuPDF recognises; the content type is the only clue left.
IMAGE_SUFFIX_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
}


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
            pictures_lost: List[Tuple[Optional[str], str]] = []

            async def _read() -> Tuple[Any, List[Chunk]]:
                client = get_client()
                source_text: str
                source_url: Optional[str] = body.source_url
                stored_image_url: Optional[str] = None

                page_meta = PageMeta(None, None)
                if body.url:
                    source_url = body.url
                    # UrlReader is the one place that decides what a fetched URL means: the Jina
                    # fetch, its timeout, and every refusal (an HTTP error, a timeout, a blank page,
                    # a bot-protection challenge) as a UrlFetchError. This endpoint kept its own copy
                    # until 2026-09-28, and #54's reader fix was dead code here until #55 copied it
                    # (RecipeParser#57, Fix Roadmap F-014). The reader is synchronous, so it runs in
                    # a thread.
                    [fetched] = await asyncio.to_thread(UrlReader().read, body.url)
                    markdown_text = fetched.text
                    # The page's own head first (og:image, the description), the
                    # scraper's markdown second: the markdown dropped both on the
                    # NYT page of 2026-09-12 and offered a logo instead.
                    page_meta = await fetch_page_meta(body.url)
                    # Tried in order, the first that is food stored (F-209): a page whose og:image
                    # is its logo or an advert falls through to the recipe's own photo.
                    recipe_id_for_img = str(uuid.uuid4())
                    ask_food = food_check_for(client)
                    for candidate in url_picture_candidates(page_meta, markdown_text):
                        try:
                            stored_image_url = await upload_image_to_storage(candidate, recipe_id_for_img, ask_food)
                        except ImageStoreError as exc:
                            # Storage itself refused: the next candidate would fare no better. The
                            # recipe goes without a picture and the job says so.
                            logger.error("Job %s: the page picture could not be stored: %s", job_id, exc)
                            pictures_lost.append((body.url, f"the picture could not be stored: {exc}"))
                            break
                        if stored_image_url:
                            break
                    source_text = html_to_text(markdown_text)
                else:
                    source_text = (body.text or "").strip()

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
                    )
                ]
                return client, chunks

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

        Accepts PDF, EPUB, .paprikarecipes, .melarecipes / .melarecipe or a photo (JPEG or PNG).  Routes
        to the correct reader via ``select_reader()``.  Returns 202 +
        ``{ job_id }`` immediately.
        """
        filename = file.filename or ""
        content_type = file.content_type or ""

        try:
            reader_tag = select_reader(filename, content_type)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc

        user_id: str = user.get("sub", "")
        with idempotency.once(user_id, idempotency_key) as slot:
            if slot.replay is not None:
                return AsyncJobResponse(**slot.replay)
            # The upload goes to a temporary file in 1 MB pieces (readers take a path), so a large
            # Paprika library is never held in memory. Starlette has already spooled the body to disk.
            suffix = Path(filename).suffix or IMAGE_SUFFIX_BY_TYPE.get(content_type, ".bin")
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                await asyncio.to_thread(shutil.copyfileobj, file.file, tmp, COPY_CHUNK_BYTES)
                tmp_path = tmp.name
                size = tmp.tell()

            # The ceiling (config.MAX_UPLOAD_BYTES), after the type check so a small .docx is still a 422.
            # A Paprika or Mela library export is exempt: it is a whole library with its photos, not a
            # single item, and its reader takes one entry at a time, bounding each. One shared Mela
            # recipe (.melarecipe) is a single item and keeps the ceiling (owner ruling 2026-11-18).
            library = reader_tag == "paprika" or (reader_tag == "mela" and suffix.lower() == ".melarecipes")
            if not library and size > MAX_UPLOAD_BYTES:
                os.unlink(tmp_path)
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=too_large_sentence(size, MAX_UPLOAD_BYTES),
                )
            job_id = str(uuid.uuid4())

            async def _read() -> Tuple[Any, List[Chunk]]:
                try:
                    client = get_client()
                    # Use the appropriate reader to produce List[Chunk].
                    # The pipeline's stage router (_get_stages) inspects each
                    # chunk's input_type and routes accordingly:
                    #   PDF / EPUB          → full pipeline (EXTRACT→…→ASSEMBLE)
                    #   IMAGE               → full pipeline (EXTRACT→…→ASSEMBLE)
                    #   PAPRIKA_LEGACY      → full pipeline (EXTRACT→…→ASSEMBLE)
                    #   MELA                → full pipeline (EXTRACT→…→ASSEMBLE)
                    #   PAPRIKA_CAYENNE + embedding  → ASSEMBLE only ($0)
                    #   PAPRIKA_CAYENNE no embedding → EMBED + ASSEMBLE (1 call)
                    if reader_tag == "pdf":
                        # With the client, a scan is transcribed rather than refused (Input media 1).
                        chunks = await asyncio.to_thread(_PdfReader(client=client).read, tmp_path)
                    elif reader_tag == "epub":
                        chunks = await asyncio.to_thread(_EpubReader().read, tmp_path)
                    elif reader_tag == "image":
                        # A model call inside the reader: the OCR is the read.
                        chunks = await asyncio.to_thread(_ImageReader(client).read, tmp_path)
                    elif reader_tag == "mela":
                        chunks = await asyncio.to_thread(_MelaReader().read, tmp_path)
                    else:  # paprika
                        chunks = await asyncio.to_thread(_PaprikaReader().read, tmp_path)
                finally:
                    os.unlink(tmp_path)
                return client, chunks

            _queue(
                job_id,
                user_id,
                filename or None,
                {"path": Path(tmp_path).as_posix(), "filename": filename, "reader": reader_tag},
                tmp_path,
            )
            slot.done({"job_id": job_id})
            return AsyncJobResponse(job_id=job_id)

    return router
