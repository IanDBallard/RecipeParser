"""POST /recipes/{recipe_id}/full-recipe: a variation and its original written as one full recipe, on request
(Cayenne's recipe variations design, section 8, *The request*). The answer is a draft; nothing is stored.

Refusals before the stream are ordinary JSON errors, in this order: 401 (token), 422 (body, or a recipe named as
its own original), 503 (not configured), 404 (either recipe is not the caller's), 409 (the original is itself a
variation; the caller's text is not the stored one), then the gate's 503 (paused) and 429 (no recipes left, or
past the hour's or the day's attempts). A database that cannot be read is a 503. Only the gate takes a slot.

After that the response is NDJSON: a ``progress`` line, ``waiting`` lines while the model works, then one ``draft``
line or one ``error`` line. A beta recipe is spent once the draft has passed ``check_draft`` and the cook is still
there, immediately before it is sent; a failure, a timeout and a cancel seen by then spend none.

Logs hold ids, counts and error names, never a recipe's text. This module imports no model SDK and never imports
``api.py``: every collaborator arrives through ``build_router``.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from postgrest.exceptions import APIError
from pydantic import BaseModel, ConfigDict

from recipeparser import usage
from recipeparser.adapters import ndjson
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.ai_search.agent import AgentFailed, AgentTimeout
from recipeparser.adapters.ai_search.full_recipe import write_full_recipe
from recipeparser.adapters.error_log import error_name, error_name_and_frames
from recipeparser.adapters.owned_recipe import OwnedRecipeWords, owned_recipe
from recipeparser.adapters.profiles import read_base_language
from recipeparser.core.convention import Convention
from recipeparser.core.durations import Span, duration_text
from recipeparser.core.full_recipe import FullRecipeUnusable, SourceRecipe, check_draft
from recipeparser.core.language import is_readable_language
from recipeparser.core.regen import raw_body_column
from recipeparser.core.servings import text_from_span
from recipeparser.exceptions import ProfileReadError

logger = logging.getLogger(__name__)

# A literal, as household_api.py has it: the HTTP_422_UNPROCESSABLE_ENTITY name is deprecated in newer Starlette.
HTTP_422 = 422

NOT_CONFIGURED_DETAIL = "Writing a full recipe isn't available right now."
FAILED_DETAIL = "The full recipe could not be written. Try again."
TIMEOUT_DETAIL = "That took too long. Try again."
NOT_FOUND_DETAIL = "Recipe not found."
ITSELF_DETAIL = "A recipe cannot be a variation of itself."
CHANGED_DETAIL = "This recipe changed on another device. Try again when this page shows the change."
CAP_DETAIL = "You have no beta recipes left."
NO_ALLOWANCE_DETAIL = "Cayenne could not use one of your beta recipes. You may have none left."
PROGRESS_TEXT = "Writing the full recipe. This usually takes about half a minute."
#: Why the original is not complete, by the state of its own row in recipe_variations.
INCOMPLETE_DETAIL = {
    "linked": "{title} is itself a variation. Write its full recipe first, or change this link in the editor.",
    "suggested": "{title} may be a variation too. Answer that on its page first.",
}

WORKER_NAME = "full-recipe"
#: The line sent after each two silent seconds, so that a cook who left is noticed before a recipe is spent.
IDLE: tuple[float, dict[str, Any]] = (2.0, {"type": "waiting"})

_WORDS = OwnedRecipeWords(
    not_configured=NOT_CONFIGURED_DETAIL,
    unreachable=FAILED_DETAIL,
    not_found=NOT_FOUND_DETAIL,
    doing="writing a full recipe",
)
# Servings and times are the span columns: base_servings can be an estimate, and prep_time and cook_time are the
# import's words, which an edit leaves behind. Two foreign keys join recipes and recipe_originals, so PostgREST
# must be told which.
RECIPE_COLUMNS = (
    "id,title,ingredient_lines,direction_steps,notes,servings_min,servings_max,servings_note,"
    "prep_min_minutes,prep_max_minutes,prep_note,cook_min_minutes,cook_max_minutes,cook_note,"
    "language,source_region,recipe_originals!recipe_originals_id_fkey(language),short_version"
)


class FullRecipeRequest(BaseModel):
    """The other recipe, and the variation's stored lines as the device has them, not scaled."""

    model_config = ConfigDict(extra="forbid")

    original_id: uuid.UUID
    ingredients: list[str]
    directions: list[str]


def _unavailable(recipe_id: str, exc: Exception) -> HTTPException:
    """The 503 of a read that failed. The log names the error only: its message can quote the row."""
    logger.error("full recipe: could not read what recipe %s needs: %s", recipe_id, error_name(exc))
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=FAILED_DETAIL)


def _refuse_incomplete(sb: Any, original: dict[str, Any], user_id: str) -> None:
    """409 when ``original`` is, or may be, a variation itself and no full recipe stands in its place."""
    if original["short_version"]:
        return
    try:
        query = sb.table("recipe_variations").select("state").eq("recipe_id", original["id"]).eq("user_id", user_id)
        rows = query.limit(1).execute().data
    except (APIError, httpx.HTTPError) as exc:
        raise _unavailable(original["id"], exc) from None
    sentence = INCOMPLETE_DETAIL.get(rows[0]["state"]) if rows else None
    if sentence is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=sentence.format(title=original["title"]))


def _lines(row: dict[str, Any], column: str) -> list[str]:
    try:
        return raw_body_column(row, column)
    except TypeError as exc:  # a double-encoded column, which the message quotes
        raise _unavailable(row["id"], exc) from None


def _convention(row: dict[str, Any], sb: Any, user_id: str) -> Convention:
    """The convention a stored recipe's figures are read under: ``reading_convention`` of Cayenne's database.

    The language is the row's, or the cook's base language when the row's is undetermined, missing or not one whose
    figures can be read. The region is known only while the text is in the language it was found in. Where the base
    language gives none either, a 503: the figures could then not be checked, and English is never assumed.
    """
    language, found = row["language"], row["recipe_originals"]
    region = row["source_region"] if language and found and found["language"] == language else None
    if not language or not is_readable_language(language):  # "und" is not readable
        try:
            language = read_base_language(sb, user_id)
        except ProfileReadError as exc:
            raise _unavailable(row["id"], exc) from None
        if not is_readable_language(language):
            logger.error("full recipe: the base language of %s is not one that can be read.", user_id)
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=FAILED_DETAIL)
    return Convention(language, region)


def source_recipe(row: dict[str, Any], sb: Any, user_id: str) -> SourceRecipe:
    """A stored recipe, ``RECIPE_COLUMNS`` of it, as the model is shown it. The paid check reads it here too."""
    return SourceRecipe(
        title=row["title"],
        ingredients=_lines(row, "ingredient_lines"),
        steps=_lines(row, "direction_steps"),
        notes=row["notes"] or "",
        servings=text_from_span(Span(row["servings_min"], row["servings_max"], row["servings_note"])),
        prep_time=duration_text(Span(row["prep_min_minutes"], row["prep_max_minutes"], row["prep_note"])),
        cook_time=duration_text(Span(row["cook_min_minutes"], row["cook_max_minutes"], row["cook_note"])),
        conv=_convention(row, sb, user_id),
    )


def _work(
    *,
    recipe_id: str,
    user_id: str,
    original: SourceRecipe,
    variation: SourceRecipe,
    client: Any,
    gate: AiGate,
    get_service_client: Callable[[], Any],
    model: str,
    timeout: float,
    cancel: threading.Event,
    emit: Callable[[dict[str, Any] | None], None],
) -> None:
    """Write and check the draft, spend a recipe for it and emit it; always ends with ``emit(None)``."""
    started = time.monotonic()
    kind = "failed"
    checks = gaps = 0
    try:
        with usage.attributed(user_id, "full_recipe", get_client=get_service_client):
            try:
                emit({"type": "progress", "text": PROGRESS_TEXT})
                raw = write_full_recipe(client, original, variation, model=model, timeout=timeout)
                draft = check_draft(raw, original, variation)
                checks, gaps = len(draft["checks"]), len(draft["gaps"])
                if cancel.is_set():
                    kind = "cancelled"  # the cook has gone: nothing is spent, and nobody is left to tell
                elif gate.consume_recipe(user_id):
                    kind = "draft"
                    emit({"type": "draft", "draft": draft})
                else:
                    kind = "no_allowance"
                    emit(ndjson.error("no_allowance", NO_ALLOWANCE_DETAIL))
            except AgentTimeout:
                kind = "timeout"
                emit(ndjson.error("timeout", TIMEOUT_DETAIL))
            except (AgentFailed, FullRecipeUnusable) as exc:
                # Both say what was wrong and where, never in the answer's words.
                logger.warning("full recipe: no draft for recipe %s: %s: %s", recipe_id, type(exc).__name__, exc)
                emit(ndjson.error("failed", FAILED_DETAIL))
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: after the stream began, every failure is one error line  # fail-loud.quota-cancel-ok: the one Claude call raises neither
                logger.error("full recipe: failed for recipe %s: %s", recipe_id, error_name_and_frames(exc))
                emit(ndjson.error("failed", FAILED_DETAIL))
    finally:
        logger.info(
            "full recipe user=%s recipe=%s kind=%s checks=%d gaps=%d duration_ms=%.0f",
            user_id,
            recipe_id,
            kind,
            checks,
            gaps,
            (time.monotonic() - started) * 1000,
        )
        emit(None)


async def full_recipe_stream(
    *,
    recipe_id: str,
    user_id: str,
    original: SourceRecipe,
    variation: SourceRecipe,
    client: Any,
    gate: AiGate,
    get_service_client: Callable[[], Any],
    model: str,
    timeout: float,
    cancel: threading.Event | None = None,
) -> AsyncIterator[bytes]:
    """The NDJSON lines of one request. Leaving early (the cook went away) sets ``cancel``."""
    lines = ndjson.stream(
        _work,
        WORKER_NAME,
        cancel,
        idle=IDLE,
        recipe_id=recipe_id,
        user_id=user_id,
        original=original,
        variation=variation,
        client=client,
        gate=gate,
        get_service_client=get_service_client,
        model=model,
        timeout=timeout,
    )
    async for line in lines:
        yield line


def build_router(
    verify_jwt: Callable[..., Any],
    gate: AiGate,
    get_anthropic: Callable[[], Any],
    get_service_client: Callable[[], Any],
    *,
    model: str,
    timeout: float,
) -> APIRouter:
    router = APIRouter()

    # A plain def: FastAPI runs it on the thread pool, where the database reads (blocking) belong.
    @router.post("/recipes/{recipe_id}/full-recipe")
    def full_recipe(
        recipe_id: uuid.UUID, body: FullRecipeRequest, claims: dict[str, Any] = Depends(verify_jwt)
    ) -> StreamingResponse:
        if body.original_id == recipe_id:
            raise HTTPException(HTTP_422, detail=ITSELF_DETAIL)
        client, sb = get_anthropic(), get_service_client()
        if client is None or sb is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED_DETAIL)
        sub = str(claims.get("sub", ""))
        _, own = owned_recipe(lambda: sb, str(recipe_id), sub, RECIPE_COLUMNS, words=_WORDS)
        _, other = owned_recipe(lambda: sb, str(body.original_id), sub, RECIPE_COLUMNS, words=_WORDS)
        _refuse_incomplete(sb, other, sub)
        if (body.ingredients, body.directions) != (_lines(own, "ingredient_lines"), _lines(own, "direction_steps")):
            raise HTTPException(status.HTTP_409_CONFLICT, detail=CHANGED_DETAIL)
        original, variation = source_recipe(other, sb, sub), source_recipe(own, sb, sub)
        gate.check(sub, imports=True, limit="full_recipe", cap_detail=CAP_DETAIL)  # the slot is spent here
        return StreamingResponse(
            full_recipe_stream(
                recipe_id=str(recipe_id),
                user_id=sub,
                original=original,
                variation=variation,
                client=client,
                gate=gate,
                get_service_client=get_service_client,
                model=model,
                timeout=timeout,
            ),
            media_type=ndjson.MEDIA_TYPE,
        )

    return router
