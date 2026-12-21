"""
recipeparser/adapters/translate_api.py — the cook's Translate again (Cayenne's foreign-language recipes
design, D3 and D11).

One press is one call of the database function ``translate_again``, executable by the service role alone: it
checks that the recipe is the caller's, that its delivery stopped or its master changed since one landed, that
the master is still the text that was delivered, and that the cook has a slot left, and queues the delivery
again in the same transaction. The delivery worker (delivery_worker.py) then translates it.

Kept out of api.py, as shares_api.py is: ``build_router`` takes the auth dependency, the AI gate and the client
factory, so this module never imports api.py.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, Literal, Optional, get_args

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from postgrest.exceptions import APIError
from pydantic import BaseModel, ValidationError

from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.error_log import error_name

log = logging.getLogger(__name__)

NOT_CONFIGURED = "Translation is not configured on this server."
UNREACHABLE = "Could not reach the translation service. Try again."
NOT_FOUND = "Recipe not found."

TranslateResult = Literal["queued", "changed", "no_allowance", "refused"]
_RESULTS = frozenset(get_args(TranslateResult))


class TranslateResponse(BaseModel):
    """``queued``: the delivery waits for the worker. ``changed``: the master is no longer the text that was
    delivered, so there is nothing to translate again. ``no_allowance``: the cook has no slot left.
    ``refused``: the recipe's delivery is waiting or landed, so a press has nothing to do."""

    result: TranslateResult


class TranslationCount(BaseModel):
    """What a copy into the caller's library would ask of their allowance (D6), as the database counts it.

    ``needs_translation``: at most how many of the recipes would wait for translation. The database counts a
    recipe in a language outside the translatable list as well, which the delivery worker then stops without a
    call, so the number is an upper bound. ``slots``: the slots those take, one each. ``slots_left``: the
    database's own value, passed through: null for an exempt account, which has no limit, and 0 for an account
    with no allowance row.
    """

    needs_translation: int
    slots: int
    slots_left: Optional[int]


def translation_count(rows: Any, function: str) -> Optional[TranslationCount]:
    """The one row a count function answered, or None when it answered none. A row of another shape is a 503."""
    if not rows:
        return None
    try:
        return TranslationCount.model_validate(rows[0])
    except (ValidationError, KeyError, TypeError) as exc:
        log.error("%s answered a row that is not a count (%s).", function, error_name(exc))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNREACHABLE) from exc


def build_router(
    verify: Callable[..., Dict[str, Any]],
    gate: AiGate,
    service_client: Callable[[], Any],
) -> APIRouter:
    """The one endpoint. ``verify`` is the auth dependency; ``service_client`` returns the service-role client,
    or None when the server has none."""
    router = APIRouter()

    @router.post("/recipes/{recipe_id}/translate", response_model=TranslateResponse)
    def translate_again(recipe_id: uuid.UUID, user: Dict[str, Any] = Depends(verify)) -> TranslateResponse:
        """Queue the recipe's delivery again. The caller is the token's, never the request's: the function
        answers ``not_found`` (a 404) for a recipe that is not theirs.

        A caller with no allowance row has no slot: ``no_allowance``, before the gate, whose check would call
        it paused. Then the gate: paused AI is a 503, and past the hour's or the day's presses a 429 with
        Retry-After. A database or transport error (``APIError``, ``httpx.HTTPError``) is a 503; any other
        exception is not caught here and is a 500.
        """
        try:
            allowance = gate.allowance(user["sub"])
        except (APIError, httpx.HTTPError) as exc:
            log.error("The allowance of %s could not be read: %s.", user["sub"], error_name(exc))
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNREACHABLE) from exc
        if allowance is None:
            return TranslateResponse(result="no_allowance")
        gate.check(user["sub"], limit="translate")
        sb = service_client()
        if sb is None:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=NOT_CONFIGURED)
        try:
            answer = sb.rpc("translate_again", {"p_caller": user["sub"], "p_id": str(recipe_id)}).execute().data
        except (APIError, httpx.HTTPError) as exc:
            # The type and SQLSTATE only: a check violation's message quotes the row, and so the recipe.
            log.error("translate_again failed for recipe %s: %s.", recipe_id, error_name(exc))
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNREACHABLE) from exc
        if answer == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if not isinstance(answer, str) or answer not in _RESULTS:
            # A function changed under this code: an outage, and nothing the client was told to expect.
            log.error("translate_again answered something that is not one of its results (%s).", type(answer).__name__)
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNREACHABLE)
        log.info("Recipe %s: Translate again answered %s.", recipe_id, answer)
        return TranslateResponse(result=answer)  # type: ignore[arg-type]  # checked against the four above

    return router
