"""
recipeparser/adapters/recipe_images_api.py — a recipe's own picture: POST and DELETE
/recipes/{recipe_id}/image, POST /recipes/{recipe_id}/image/generate (AI recipe picture), and
GET and POST /recipes/{recipe_id}/image/page (the recipe page's pictures, Cayenne picture ways in, 2).

Kept out of api.py (architecture compliance roadmap, Phase 3c). ``build_router`` takes the
auth and AI-gate dependencies and the client factories rather than importing them, so this
module never imports api.py — the shares_api.py pattern.
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from fastapi.responses import JSONResponse
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field

from recipeparser import usage
from recipeparser.adapters.page_fetch import PictureFetchError, fetch_picture, page_pictures
from recipeparser.adapters.page_picture_token import TokenError, sign, token_key, verify
from recipeparser.adapters.profiles import read_base_language
from recipeparser.adapters.rate_limits import LimitKind
from recipeparser.adapters.upload_rules import too_large_sentence
from recipeparser.config import MAX_PICTURE_BYTES
from recipeparser.core.picture_check import PictureDecodeError, bounded_jpeg
from recipeparser.core.picture_gen import (
    JPEG_QUALITY,
    NoPictureError,
    build_picture_prompt,
    generate_picture,
    to_jpeg,
)
from recipeparser.exceptions import ImageStoreError, ProfileReadError, UrlFetchError
from recipeparser.io import formats
from recipeparser.io.readers.url import (
    fetch_page_html,
    is_absolute_http,
    page_img_sources,
    page_meta_from_html,
)
from recipeparser.io.writers.image_store import SupabaseImageStore

logger = logging.getLogger(__name__)


class RecipeImageResponse(BaseModel):
    """Returned by POST and DELETE /recipes/{recipe_id}/image."""
    image_url: Optional[str] = None


# A picture chosen in the editor is never read by the extractor: it is stored
# and handed back to the browser, which is why this list is wider than
# `formats.recognise`'s. WebP and GIF are refused there because PyMuPDF cannot open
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

    The extension decides when there is one, for `formats.recognise`'s reason: a
    browser's content type is a guess and a plainly named file is not. Raises
    ValueError whose message is the 422 ``detail`` the client shows verbatim.
    """
    heic = formats.refusal("heic")
    ext = Path(filename).suffix.lower()
    if ext:
        if ext in heic.extensions:
            raise ValueError(heic.by_extension)
        if ext in _PICTURE_TYPE_BY_EXTENSION:
            return _PICTURE_TYPE_BY_EXTENSION[ext]
        raise ValueError(f"Cayenne can't use {ext} files as a picture.")
    if content_type in heic.content_types:
        raise ValueError(heic.by_content_type)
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


async def _owned_recipe_client(
    get_service_client: Callable[[], Any], recipe_id: str, user_id: str, columns: str = "id",
) -> Tuple[Any, Dict[str, Any]]:
    """The service client and the recipe's row (``columns`` of it), having confirmed the caller owns ``recipe_id``.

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
        query = sb.table("recipes").select(columns).eq("id", recipe_id).eq("user_id", user_id).limit(1)
        rows = await asyncio.to_thread(lambda: query.execute().data or [])
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and answered as a 503, never swallowed  # fail-loud.quota-cancel-ok: a database read raises neither
        logger.exception("Could not read recipe %s while changing its picture.", recipe_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not reach the recipe.",
        ) from exc
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Recipe '{recipe_id}' not found.")
    return sb, rows[0]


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


class PagePictureRequest(BaseModel):
    """What POST /recipes/{recipe_id}/image/page is told: the token of the picture the cook picked."""
    token: str


# The recipe page's pictures (Cayenne picture ways in, 2). The page read's per-read timeout is fetch_page_meta's.
_PAGE_TIMEOUT_SECS = 15
_PAGE_PICTURE_LIMIT = 8
# The GET answers within the client's 90 s: the page read by PAGE_READ_DEADLINE_S, then every preview
# by PREVIEW_DEADLINE_S, 70 s in all with room for the ownership read and the reply. A candidate not
# done at the deadline is missed. Each fetch is given what is left of its deadline as page_get's
# wall-clock budget, and page_get shuts its sockets then, so a fetch's thread ends at the deadline,
# headers and body alike. Past it only by a name lookup or TCP connect in progress at the deadline,
# each capped by the connect timeout. Not bounded by it: a picture already downloaded, which still
# waits its turn to decode (one at a time) and is decoded.
PAGE_READ_DEADLINE_S = 20
PREVIEW_DEADLINE_S = 50
_PREVIEW_FETCH_TIMEOUT_S = 10
_PREVIEW_CONCURRENCY = 4
# The POST's fetch and decode answer by PICK_DEADLINE_S, under the client's 90 s; the fetch is given it
# as page_get's wall-clock budget.
PICK_DEADLINE_S = 60
_PICK_FETCH_TIMEOUT_S = 30
# An address whose JSON form (as the token carries it, non-ASCII escaped) is past this is not
# offered, so its token stays under page_picture_token's 4096 characters.
_MAX_OFFERED_ADDRESS_CHARS = 2048
_PREVIEW_EDGE = 320
_PREVIEW_QUALITY = 80
_PICK_EDGE = 1600

_NOT_SET_UP = "Pictures from the page is not set up."
_NO_WEB_PAGE = "This recipe has no web page."
_ALREADY_LOOKING = "Already looking at the page's pictures."
_PAGE_UNREADABLE = "Couldn't read the recipe's page. Try again later, or choose a photo."
_NO_PAGE_PICTURES = "Couldn't get the page's pictures. Try again later, or choose a photo."
_NOT_ON_OFFER = "That picture is no longer on offer; open the page's pictures again."
_PICK_FAILED = "Couldn't get that picture from the page. Try another one."

# The cooks with a GET of the page's pictures in flight: one each (2c). One process, as the rate windows.
_looking: set[str] = set()
_looking_lock = threading.Lock()


def _page_picture_key() -> bytes:
    """The token key, or the 503 that says the feature is not set up (2b): never a token signed with no key."""
    try:
        return token_key()
    except TokenError as exc:
        logger.error("Pictures from the page: %s.", exc)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_NOT_SET_UP) from exc


async def _cook_base_language(sb: Any, user_id: str) -> str:
    """The cook's base language, which the page and its pictures are asked for in, or the 503 that says it is unread."""
    try:
        return await asyncio.to_thread(read_base_language, sb, user_id)
    except ProfileReadError as exc:
        logger.exception("Pictures from the page: the base language of user %s could not be read.", user_id)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc


async def _bounded(
    url: str, edge: int, quality: int, *, base_language: str, timeout: float, total: float
) -> bytes:
    """The picture at ``url`` as a JPEG within ``edge``, its download given ``timeout`` per read and
    ``total`` in all; PictureFetchError or PictureDecodeError when it cannot be had.
    """
    data, _content_type = await fetch_picture(url, base_language=base_language, timeout=timeout, total=total)
    jpeg, _width, _height = await asyncio.to_thread(bounded_jpeg, data, edge=edge, quality=quality)
    return jpeg


def _offerable(url: str) -> bool:
    """True when ``url``'s token-bound length (its JSON form, non-ASCII escaped) is within the cap."""
    return len(json.dumps(url)) <= _MAX_OFFERED_ADDRESS_CHARS


def _page_candidates(html: str, source_url: str) -> List[str]:
    """The page's pictures to offer, in order. An over-long address is dropped before the limit of 8,
    so it does not use one of them; ``page_pictures`` keeps its own contract."""
    meta = page_meta_from_html(html)
    meta = dataclasses.replace(
        meta,
        image_url=meta.image_url if meta.image_url is not None and _offerable(meta.image_url) else None,
        images=tuple(url for url in meta.images if _offerable(url)),
    )
    extra = [(url, alt) for url, alt in page_img_sources(html, source_url) if _offerable(url)]
    return page_pictures(meta, "", extra, limit=_PAGE_PICTURE_LIMIT)


async def _previews(
    recipe_id: str, candidates: List[str], base_language: str
) -> Tuple[List[Tuple[str, bytes]], int]:
    """Each candidate's preview, ``_PREVIEW_CONCURRENCY`` at a time, by ``PREVIEW_DEADLINE_S``.

    Returns the ``(address, preview)`` pairs in the candidates' order and the count missed: not
    downloaded, not decoded, or not done at the deadline (its task is cancelled). Any other error raises.
    """
    if not candidates:
        return [], 0
    gate = asyncio.Semaphore(_PREVIEW_CONCURRENCY)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + PREVIEW_DEADLINE_S

    async def one(url: str) -> bytes:
        async with gate:
            left = deadline - loop.time()
            return await _bounded(
                url, _PREVIEW_EDGE, _PREVIEW_QUALITY,
                base_language=base_language, timeout=_PREVIEW_FETCH_TIMEOUT_S, total=left,
            )

    tasks = [asyncio.create_task(one(url)) for url in candidates]
    done, pending = await asyncio.wait(tasks, timeout=PREVIEW_DEADLINE_S)
    for task in pending:
        task.cancel()
    previews: List[Tuple[str, bytes]] = []
    missed = 0
    unexpected: List[BaseException] = []
    for url, task in zip(candidates, tasks):
        if task not in done:
            logger.info("Recipe %s: page picture %s was not ready by the deadline.", recipe_id, url)
            missed += 1
            continue
        exc = task.exception()
        if exc is None:
            previews.append((url, task.result()))
        elif isinstance(exc, (PictureFetchError, PictureDecodeError)):
            logger.info("Recipe %s: page picture %s %s.", recipe_id, url, _miss_reason(exc))
            missed += 1
        else:
            unexpected.append(exc)
    if unexpected:
        raise unexpected[0]
    return previews, missed


def _miss_reason(exc: PictureFetchError | PictureDecodeError) -> str:
    """The reason as it completes "the picture ...": a fetch's reason already does, a decode's needs "is"."""
    return exc.reason if isinstance(exc, PictureFetchError) else f"is {exc.reason}"


def build_router(
    verify_jwt: Callable[..., Dict[str, Any]],
    require_ai: Callable[..., None],
    get_service_client: Callable[[], Any],
    get_client: Callable[[], Any],
    spend: Callable[[LimitKind, str], None],
) -> APIRouter:
    """The picture endpoints. ``verify_jwt`` and ``require_ai`` are the auth and AI-gate
    dependencies; ``get_service_client`` returns the service-role client or None, and
    ``get_client`` the Gemini client (raising RuntimeError without a key). ``spend`` spends a
    slot of a rate window or raises its worded 429 (``AiGate.spend``); the page's pictures use it
    in place of ``require_ai``, being AI-free."""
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
        sb = (await _owned_recipe_client(get_service_client, recipe_id, user_id))[0]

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
        sb = (await _owned_recipe_client(get_service_client, recipe_id, user_id))[0]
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

    @router.get("/recipes/{recipe_id}/image/page", status_code=200)
    async def page_pictures_on_offer(
        recipe_id: str,
        user: dict[str, Any] = Depends(verify_jwt),
    ) -> Response:
        """The recipe page's pictures as signed previews: ``{ pictures: [{ token, preview }], missed }``.

        ``preview`` is a base64 JPEG within 320 pixels; ``token`` names the picture for the POST;
        ``missed`` counts the pictures that could not be downloaded or decoded, or were not done by
        PREVIEW_DEADLINE_S. Previews are fetched four at a time. Stores nothing.

        503 no token key; 404 not the caller's recipe (before any fetch); 422 no web page; 429 a GET
        already in flight or the rate window spent; 503 the cook's base language or the page could not be
        read; 502 pictures found and none usable. No pictures found is a 200 with none.
        """
        key = _page_picture_key()
        user_id: str = user.get("sub", "")
        sb, row = await _owned_recipe_client(get_service_client, recipe_id, user_id, columns="id, source_url")
        source_url = row.get("source_url")
        if not isinstance(source_url, str) or not is_absolute_http(source_url):
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_NO_WEB_PAGE)
        base_language = await _cook_base_language(sb, user_id)
        with _looking_lock:
            if user_id in _looking:
                raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=_ALREADY_LOOKING)
            _looking.add(user_id)
        try:
            spend("page_pictures", user_id)
            try:
                html = await asyncio.wait_for(
                    asyncio.to_thread(
                        fetch_page_html, source_url, _PAGE_TIMEOUT_SECS,
                        base_language=base_language, total=PAGE_READ_DEADLINE_S,
                    ),
                    PAGE_READ_DEADLINE_S,
                )
            except (UrlFetchError, asyncio.TimeoutError) as exc:  # SiteRefusedError is a UrlFetchError
                logger.info("Recipe %s: its page %s could not be read: %r", recipe_id, source_url, exc)
                raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_PAGE_UNREADABLE) from exc
            # Parsing a page of megabytes takes seconds: off the event loop, as the read is.
            candidates = await asyncio.to_thread(_page_candidates, html, source_url)
            previews, missed = await _previews(recipe_id, candidates, base_language)
            now = time.time()
            pictures = [
                {
                    "token": sign(key, recipe_id=recipe_id, user_id=user_id, url=url, now=now),
                    "preview": base64.b64encode(preview).decode("ascii"),
                }
                for url, preview in previews
            ]
        finally:
            with _looking_lock:
                _looking.discard(user_id)
        if candidates and not pictures:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_NO_PAGE_PICTURES)
        logger.info("Recipe %s: %d page pictures offered, %d missed.", recipe_id, len(pictures), missed)
        return JSONResponse({"pictures": pictures, "missed": missed}, headers={"Cache-Control": "no-store"})

    @router.post(
        "/recipes/{recipe_id}/image/page",
        status_code=200,
        response_class=Response,
        responses={200: {"content": {"image/jpeg": {}}}},
    )
    async def page_picture_picked(
        recipe_id: str,
        body: PagePictureRequest,
        user: dict[str, Any] = Depends(verify_jwt),
    ) -> Response:
        """The picked page picture, as JPEG bytes within 1600 pixels. Nothing is stored; the page is not read again.

        503 no token key, or the cook's base language could not be read; 404 not the caller's recipe; 429
        the rate window spent; 422 a token that fails, has expired, or names another recipe or cook; 502
        the picture could not be had by PICK_DEADLINE_S.
        """
        key = _page_picture_key()
        user_id: str = user.get("sub", "")
        sb = (await _owned_recipe_client(get_service_client, recipe_id, user_id))[0]
        base_language = await _cook_base_language(sb, user_id)
        spend("page_picture", user_id)
        try:
            url = verify(key, body.token, recipe_id=recipe_id, user_id=user_id, now=time.time())
        except TokenError as exc:
            logger.info("Recipe %s: a page-picture token was refused: %s.", recipe_id, exc)
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_NOT_ON_OFFER) from exc
        try:
            jpeg = await asyncio.wait_for(
                _bounded(
                    url, _PICK_EDGE, JPEG_QUALITY,
                    base_language=base_language, timeout=_PICK_FETCH_TIMEOUT_S, total=PICK_DEADLINE_S,
                ),
                PICK_DEADLINE_S,
            )
        except (PictureFetchError, PictureDecodeError) as exc:
            logger.info("Recipe %s: picked page picture %s %s.", recipe_id, url, _miss_reason(exc))
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_PICK_FAILED) from exc
        except asyncio.TimeoutError as exc:
            logger.info("Recipe %s: picked page picture %s was not ready by the deadline.", recipe_id, url)
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_PICK_FAILED) from exc
        return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    return router
