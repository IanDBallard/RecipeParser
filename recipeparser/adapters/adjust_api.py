"""
recipeparser/adapters/adjust_api.py — the cook's "Adjust for <country>" (Cayenne's regional ingredients slice 3b).

One press runs the region step on one recipe now, as the worker would (region_worker.py): the row is Cayenne's
``region_step_input``, which answers for a recipe of the caller's alone and says whether it is ready; a recipe
whose country the cook set is adjusted and written through ``adjust_recipe``, with the same ``write_adjustment``
the worker calls; any other gets the worker's forecast, and is answered ``unconfirmed`` with its reasons where some
line's text would change. It writes no run row: the run table holds the worker's one row per recipe. The call is
recorded in ``ai_usage`` under ``region`` and spends no allowance; the ``region`` rate window bounds it.

Kept out of api.py, as translate_api.py is: ``build_router`` takes the auth dependency, the AI gate and the client
factories, so this module never imports api.py.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, Literal, NoReturn

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from postgrest.exceptions import APIError
from pydantic import BaseModel

from recipeparser import usage
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.region_worker import region_input, write_adjustment
from recipeparser.core.region.step import adjust_for_region, forecast_for_region
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.core.region.text import TextMismatch
from recipeparser.exceptions import RegionDecisionError

log = logging.getLogger(__name__)

NOT_CONFIGURED = "Adjusting for your country is not configured on this server."
UNREACHABLE = "Could not reach the adjustment service. Try again."
NOT_FOUND = "Recipe not found."

AdjustResult = Literal["unchanged", "written", "changed", "unconfirmed"]

# adjust_recipe's answers: ``written``, ``changed`` and ``unconfirmed`` are passed on as they are; ``not_found`` is
# a 404 and ``adjusted`` a 409, a worker run having written the recipe first.
_ANSWERS: frozenset[str] = frozenset({"written", "changed", "unconfirmed", "not_found", "adjusted"})


class AdjustResponse(BaseModel):
    """``unchanged``: the step changes no line's text, so nothing was written. ``written``: the master now reads in
    the cook's country's words. ``changed``: the master changed since it was read, so nothing was written.
    ``unconfirmed``: the cook changed the country since it was read, so nothing was written."""

    result: AdjustResult


def _conflict(code: str, **extra: Any) -> NoReturn:
    raise HTTPException(status.HTTP_409_CONFLICT, detail={"result": code, **extra})


def _unavailable(detail: str) -> NoReturn:
    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def build_router(
    verify: Callable[..., Dict[str, Any]],
    gate: AiGate,
    service_client: Callable[[], Any],
    decisions_client: Callable[[], Any | None],
    *,
    mode: Callable[[], str],
    table: FoodTable | None = None,
) -> APIRouter:
    """The one endpoint. ``verify`` is the auth dependency; ``service_client`` returns the service-role client and
    ``decisions_client`` the Decisions client, each or None when the server has none; ``mode`` is REGION_STEP."""
    router = APIRouter()
    # Loaded once, as the worker loads it: a table that cannot be read fails the build, not every press.
    foods = load_table() if table is None else table

    @router.post("/recipes/{recipe_id}/adjust-region", response_model=AdjustResponse)
    def adjust_region(recipe_id: uuid.UUID, user: Dict[str, Any] = Depends(verify)) -> AdjustResponse:
        """Adjust the recipe for the cook's country now. The caller is the token's, never the request's.

        Every refusal the row can answer comes before the gate, so it spends no window. A database or transport
        error, or a Decisions failure (its quota included), is a 503 that logs the error's name alone: a check
        violation's message quotes the row, and so the recipe.
        """
        sub = user["sub"]
        if mode() != "on":
            _conflict("off")
        sb = service_client()
        if sb is None:
            _unavailable(NOT_CONFIGURED)
        # Bound before the try, so it is never unbound below; only write_adjustment's answer replaces it.
        answer: object = None
        try:
            rows = sb.rpc("region_step_input", {"p_caller": sub, "p_id": str(recipe_id)}).execute().data
            if not rows:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
            row = rows[0]
            if row["country"] is None:
                _conflict("no_country")
            if row["region_adjustment"] is not None:
                _conflict("adjusted")
            if not row["master_unchanged"]:
                _conflict("changed")
            if not row["ready"]:
                _conflict("not_ready")
            gate.check(sub, limit="region")
            client = decisions_client()
            if client is None:
                _unavailable(NOT_CONFIGURED)
            inp = region_input(row)
            with usage.attributed(sub, "region", None, get_client=service_client):
                if not inp.cook_set:
                    f = forecast_for_region(inp, client, foods)
                    if f.changes_text:
                        log.info("Recipe %s: Adjust asked, the forecast changes text.", recipe_id)
                        _conflict("unconfirmed", proposal=f.proposal.country, evidence=f.evidence.as_json())
                    log.info("Recipe %s: Adjust changed nothing, a forecast.", recipe_id)
                    return AdjustResponse(result="unchanged")
                result = adjust_for_region(inp, client, foods)
                # A cook-set country the table does not hold settles unknown: nothing to write.
                if result.source.country is None:
                    log.info("Recipe %s: Adjust changed nothing, the country is not in the table.", recipe_id)
                    return AdjustResponse(result="unchanged")
                try:
                    answer = write_adjustment(sb, row, result.adjustments, country=row["country"],
                                              source_country=row["source_region"],
                                              table_version=result.table_version, expect=None)
                except TextMismatch:
                    log.info("Recipe %s: Adjust found the lines are not the text the step read.", recipe_id)
                    _conflict("not_ready")
        except (APIError, httpx.HTTPError, RegionDecisionError) as exc:
            log.error("Adjust failed for recipe %s: %s.", recipe_id, error_name(exc))
            _unavailable(UNREACHABLE)
        if not isinstance(answer, str) or answer not in _ANSWERS:
            # A function changed under this code: an outage, and nothing the client was told to expect.
            log.error("adjust_recipe answered something that is not one of its answers (%s).", type(answer).__name__)
            _unavailable(UNREACHABLE)
        log.info("Recipe %s: adjust_recipe answered %s.", recipe_id, answer)
        if answer == "not_found":
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
        if answer == "adjusted":
            _conflict("adjusted")
        return AdjustResponse(result=answer)  # type: ignore[arg-type]  # written, changed or unconfirmed

    return router
