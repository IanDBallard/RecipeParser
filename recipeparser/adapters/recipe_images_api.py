"""
recipeparser/adapters/recipe_images_api.py — a recipe's own picture: POST and DELETE
/recipes/{recipe_id}/image, and POST /recipes/{recipe_id}/image/generate (AI recipe picture).

Kept out of api.py (architecture compliance roadmap, Phase 3c). ``build_router`` takes the
auth and AI-gate dependencies and the client factories rather than importing them, so this
module never imports api.py — the shares_api.py pattern.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field

from recipeparser import usage
from recipeparser.adapters.upload_rules import (
    HEIC_CONTENT_TYPES,
    HEIC_EXTENSIONS,
    HEIC_SENTENCE,
    too_large_sentence,
)
from recipeparser.config import MAX_PICTURE_BYTES
from recipeparser.core.picture_gen import NoPictureError, build_picture_prompt, generate_picture, to_jpeg
from recipeparser.exceptions import ImageStoreError
from recipeparser.io.writers.image_store import SupabaseImageStore

logger = logging.getLogger(__name__)


class RecipeImageResponse(BaseModel):
    """Returned by POST and DELETE /recipes/{recipe_id}/image."""
    image_url: Optional[str] = None


# A picture chosen in the editor is never read by the extractor: it is stored
# and handed back to the browser, which is why this list is wider than
# `upload_rules.select_reader`'s. WebP and GIF are refused there because PyMuPDF cannot open
# them for OCR; nothing opens this one, so every format a browser renders is
# welcome. HEIC is not one of them — no browser decodes it — so the OCR path's
# sentence is reused verbatim rather than letting a cook store a picture that
# would show as a broken image on every device.
_PICTURE_TYPE_BY_EXTENSION = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_PICTURE_CONTENT_TYPES = {
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/png": "image/png",
    "image/webp": "image/webp",
    "image/gif": "image/gif",
}


def _select_picture_type(filename: str, content_type: str) -> str:
    """Return the content type to store a cook's picture under.

    The extension decides when there is one, for `upload_rules.select_reader`'s reason: a
    browser's content type is a guess and a plainly named file is not. Raises
    ValueError whose message is the 422 ``detail`` the client shows verbatim.
    """
    ext = Path(filename).suffix.lower()
    if ext:
        if ext in HEIC_EXTENSIONS:
            raise ValueError(HEIC_SENTENCE)
        if ext in _PICTURE_TYPE_BY_EXTENSION:
            return _PICTURE_TYPE_BY_EXTENSION[ext]
        raise ValueError(f"Cayenne can't use {ext} files as a picture.")
    if content_type in HEIC_CONTENT_TYPES:
        raise ValueError(HEIC_SENTENCE)
    if content_type in _PICTURE_CONTENT_TYPES:
        return _PICTURE_CONTENT_TYPES[content_type]
    raise ValueError("Cayenne can't use this file as a picture.")


def _versioned(url: str, stamp: int) -> str:
    """``url`` with a cache-busting ``v`` parameter.

    The object key is the recipe id, so a replacement picture lands on the
    address the old one had: without this the browser, the service worker and
    Supabase's CDN all keep showing the picture the cook has just replaced. The
    stamp travels in ``recipes.image_url``, so every device that syncs the row
    fetches the new picture and none of them fetch it twice.
    """
    return f"{url}{'&' if '?' in url else '?'}v={stamp}"


async def _owned_recipe_client(get_service_client: Callable[[], Any], recipe_id: str, user_id: str) -> Any:
    """The service client, having confirmed the caller owns ``recipe_id``.

    404, never 403, for a recipe the caller does not own — `_owned_controller`'s
    reasoning: a row someone else owns must not be distinguishable from one that
    does not exist, or the table becomes enumerable by id.
    """
    sb = get_service_client()
    if sb is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recipe AI is not configured to store pictures.",
        )
    try:
        query = sb.table("recipes").select("id").eq("id", recipe_id).eq("user_id", user_id).limit(1)
        rows = await asyncio.to_thread(lambda: query.execute().data or [])
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and answered as a 503, never swallowed  # fail-loud.quota-cancel-ok: a database read raises neither
        logger.exception("Could not read recipe %s while changing its picture.", recipe_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not reach the recipe.",
        ) from exc
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Recipe '{recipe_id}' not found.")
    return sb


async def _write_image_url(
    sb: Any, recipe_id: str, user_id: str, image_url: Optional[str], image_source: Optional[str] = None,
) -> None:
    """Write ``image_url`` and ``image_source`` on the recipe together, or fail the request.

    One update, so no device ever syncs a picture carrying the other picture's
    marker (AI recipe picture, D6). ``image_source`` is null for anything but a
    generated picture, which is what clears the marker when a photo replaces it.

    Raised, not logged and swallowed as the ingestion path does with a hero
    image: there the picture is a bonus on a recipe that is being created
    anyway, here it is the whole request, and a cook told "saved" over a row
    that did not change would have no way to tell.
    """
    try:
        update = (
            sb.table("recipes")
            .update({"image_url": image_url, "image_source": image_source})
            .eq("id", recipe_id)
            .eq("user_id", user_id)
        )
        await asyncio.to_thread(update.execute)
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and answered as a 503, never swallowed  # fail-loud.quota-cancel-ok: a database write raises neither
        logger.exception("Could not write image_url for recipe %s.", recipe_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save the picture.",
        ) from exc


class PictureRequest(BaseModel):
    """What POST /recipes/{recipe_id}/image/generate is told: the draft as it is on screen (design D5)."""
    title: str
    description: Optional[str] = None
    ingredients: List[str] = Field(default_factory=list, max_length=200)


_NO_PICTURE = "Could not make a picture for this recipe."
_PICTURE_SERVICE_UNAVAILABLE = "The picture service is unavailable. Try again later."


def build_router(
    verify_jwt: Callable[..., Dict[str, Any]],
    require_ai: Callable[..., None],
    get_service_client: Callable[[], Any],
    get_client: Callable[[], Any],
) -> APIRouter:
    """The three picture endpoints. ``verify_jwt`` and ``require_ai`` are the auth and AI-gate
    dependencies; ``get_service_client`` returns the service-role client or None, and
    ``get_client`` the Gemini client (raising RuntimeError without a key)."""
    router = APIRouter()

    @router.post("/recipes/{recipe_id}/image", response_model=RecipeImageResponse, status_code=200)
    async def set_recipe_image(
        recipe_id: str,
        file: UploadFile = File(...),
        source: Optional[str] = Form(None),
        user: dict[str, Any] = Depends(verify_jwt),
    ) -> RecipeImageResponse:
        """Store a picture the cook chose in the editor and hand back its URL.

        The bucket keeps its single writer: the client holds no service-role key and
        no storage policy is widened for it (Cayenne's SUPABASE_CONFIGURATION.md,
        *Storage*). The device does not write ``image_url`` for its own sake either
        — PowerSync delivers the row this endpoint updates — so one place decides
        what a recipe's picture is.

        ``source=generated`` marks the picture as AI-generated (``image_source``);
        omitted, the column is written null. Any other value is a 422.

        422 for a file that is not a picture, 413 over the ceiling, 404 for a recipe
        the caller does not own, 200 + ``{ image_url }`` otherwise.
        """
        if source is not None and source != "generated":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Unknown picture source '{source}'.",
            )
        filename = file.filename or ""
        try:
            content_type = _select_picture_type(filename, file.content_type or "")
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

        # The picture ceiling (config.MAX_PICTURE_BYTES, lower than an import's) and
        # `/jobs/file`'s sentence, after the type check for the same reason: a small
        # file of the wrong kind is a 422, not a 413.
        size = file.size
        data: Optional[bytes] = None
        if size is None:
            data = await file.read()
            size = len(data)
        if size > MAX_PICTURE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=too_large_sentence(size, MAX_PICTURE_BYTES),
            )
        if data is None:
            data = await file.read()
        if not data:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="That picture is empty.")

        user_id: str = user.get("sub", "")
        sb = await _owned_recipe_client(get_service_client, recipe_id, user_id)

        store = SupabaseImageStore()
        try:
            public_url = await asyncio.to_thread(store.put, data, recipe_id, content_type)
        except ImageStoreError as exc:
            logger.error("Recipe %s: the new picture could not be stored: %s", recipe_id, exc)
            public_url = None
        if not public_url:
            # A storage failure (ImageStoreError) or credentials the process does not have (None).
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Could not store the picture.",
            )
        # A JPEG replaced by a PNG is a second object under a second key; the old one
        # is now unreachable and would be paid for for ever. The key kept is the one put()
        # wrote, read from its URL: put() scales a large picture to a JPEG, so the type the
        # upload named is not always the object's.
        written = public_url.split("?", 1)[0].rsplit("/", 1)[-1]
        await asyncio.to_thread(store.remove, recipe_id, written)

        image_url = _versioned(public_url, int(time.time()))
        await _write_image_url(sb, recipe_id, user_id, image_url, source)
        logger.info("Recipe %s took a new picture (%s, %d bytes).", recipe_id, content_type, len(data))
        return RecipeImageResponse(image_url=image_url)

    @router.delete("/recipes/{recipe_id}/image", response_model=RecipeImageResponse, status_code=200)
    async def clear_recipe_image(
        recipe_id: str,
        user: dict[str, Any] = Depends(verify_jwt),
    ) -> RecipeImageResponse:
        """Clear a recipe's picture: the objects go, and ``image_url`` becomes null.

        404 for a recipe the caller does not own, 200 + ``{ image_url: null }``
        otherwise — including for a recipe that had no picture, since the state the
        caller asked for is the state it is in.
        """
        user_id: str = user.get("sub", "")
        sb = await _owned_recipe_client(get_service_client, recipe_id, user_id)
        await _write_image_url(sb, recipe_id, user_id, None)
        # After the column, not before: a cook whose objects were deleted and whose
        # row still cited them would see a broken image on every device.
        await asyncio.to_thread(SupabaseImageStore().remove, recipe_id)
        logger.info("Recipe %s lost its picture.", recipe_id)
        return RecipeImageResponse(image_url=None)

    @router.post(
        "/recipes/{recipe_id}/image/generate",
        status_code=200,
        response_class=Response,
        responses={200: {"content": {"image/jpeg": {}}}},
    )
    async def generate_recipe_image(
        recipe_id: str,
        body: PictureRequest,
        user: dict[str, Any] = Depends(verify_jwt),
        _gate: None = Depends(require_ai),
    ) -> Response:
        """A generated picture of the recipe's dish, as JPEG bytes. Nothing is stored.

        The cook previews it in the editor as a pending picture; Save stores it through
        POST /recipes/{id}/image with source=generated (AI recipe picture, D4). The
        ownership read comes first so a stranger's id costs no Gemini call.

        404 not the caller's recipe; 422 blank title or no image in the reply; 503 no
        key, quota, or Gemini down; 504 past PICTURE_TIMEOUT_SECS.
        """
        if not body.title.strip():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A picture needs the recipe's title.",
            )
        user_id: str = user.get("sub", "")
        await _owned_recipe_client(get_service_client, recipe_id, user_id)
        prompt = build_picture_prompt(body.title, body.description, body.ingredients)
        try:
            client = get_client()
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Recipe AI is not configured to make pictures.",
            ) from exc
        def _make_picture() -> bytes:
            data, _mime = generate_picture(client, prompt)
            return to_jpeg(data)

        try:
            with usage.attributed(user_id, "picture", get_client=get_service_client):
                jpeg = await asyncio.to_thread(_make_picture)
        except NoPictureError as exc:
            logger.warning("No picture for recipe %s: %s", recipe_id, exc)
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_NO_PICTURE) from exc
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Making the picture took too long. Try again.",
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("The picture service was unreachable for recipe %s: %s", recipe_id, exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=_PICTURE_SERVICE_UNAVAILABLE,
            ) from exc
        except genai_errors.APIError as exc:
            logger.warning("Gemini refused a picture for recipe %s: %s", recipe_id, exc)
            busy = getattr(exc, "code", None) == 429
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The picture service is busy. Try again in a minute." if busy
                else _PICTURE_SERVICE_UNAVAILABLE,
            ) from exc
        logger.info("Recipe %s got a generated picture (%d bytes).", recipe_id, len(jpeg))
        return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    return router
