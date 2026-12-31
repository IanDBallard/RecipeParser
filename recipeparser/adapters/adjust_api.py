"""
recipeparser/adapters/adjust_api.py — the cook's "Adjust for <country>" (Cayenne's regional ingredients slices 3b
and 4a).

One press runs the region step on one recipe now, as the worker would (region_worker.py), and holds what it finds:
nothing changes the text until the cook keeps it. The row is Cayenne's ``region_step_input``, which answers for a
recipe of the caller's alone, says whether it is ready, and carries the held ``region_pending`` value. A held
``review``, or a ``running`` value that is not stale, is a run already under way: 409 ``pending``. A ``question``, a
``failed`` value or a stale ``running`` is cleared once the rate gate has passed, the cook pressing Adjust being
present, and the call goes on.

A recipe whose country the cook did not set gets the worker's forecast: where some line's text would change, a
``question`` is held for the cook, who learns of it through sync. A recipe whose country the cook set holds a
``running`` value R first, so the worker cannot take it at the same time, and ends by the run's exits
(``cook_set_exit``), the worker's own: a change to the text is held as a ``review``; notes alone are written. It
writes no run row: the run table holds the worker's one row per recipe. The call is recorded in ``ai_usage`` under
``region`` and spends no allowance; the ``region`` rate window bounds it. No answer carries recipe content.

Kept out of api.py, as translate_api.py is: ``build_router`` takes the auth dependency, the AI gate and the client
factories, so this module never imports api.py.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Callable, Dict, Literal, Mapping, NoReturn

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from postgrest.exceptions import APIError
from pydantic import BaseModel

from recipeparser import usage
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.region_worker import (
    Exit,
    clear,
    cook_set_exit,
    hold,
    hold_failed,
    hold_question,
    new_pending,
    region_input,
)
from recipeparser.core.region.step import adjust_for_region, forecast_for_region
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.exceptions import RegionDecisionError

log = logging.getLogger(__name__)

NOT_CONFIGURED = "Adjusting for your country is not configured on this server."
UNREACHABLE = "Could not reach the adjustment service. Try again."
NOT_FOUND = "Recipe not found."

AdjustResult = Literal["question", "unchanged", "review", "written"]

# A hold's refusals, each the 409 of its name; ``not_found`` is a 404.
_REFUSALS: frozenset[str] = frozenset({"pending", "changed", "adjusted"})

# A refusal answered as another: ``unconfirmed``, a value for a country no longer the cook's (Cayenne's
# 20270103120000, owner 2026-12-31), is the 409 ``pending`` of any value in the way; the cook presses again.
_ANSWERED_AS: Dict[str, str] = {"unconfirmed": "pending"}

# The run's exits that answer 200, with the result each answers.
_EXIT_RESULTS: Dict[str, AdjustResult] = {"held": "review", "written": "written", "unsupported": "unchanged",
                                          "asked": "question"}


class AdjustResponse(BaseModel):
    """``question``: a question is held for the cook, who answers it from the recipe (a forecast that changes some
    line's text, or a country that changed under the run). ``unchanged``: nothing would change, or the food table
    lacks the recipe's country (a held ``failed`` value says so); nothing was written. ``review``: the changes are
    held for the cook to review; nothing was written. ``written``: notes alone, or no entry: the recipe is recorded
    as checked for the cook's country."""

    result: AdjustResult


def _conflict(code: str) -> NoReturn:
    raise HTTPException(status.HTTP_409_CONFLICT, detail={"result": code})


def _unavailable(detail: str) -> NoReturn:
    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def _not_found() -> NoReturn:
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)


def _refused(answer: Any, function: str) -> NoReturn:
    """A refusal, by its name. Any other answer means a function changed under this code: an outage, and nothing
    the client was told to expect."""
    if answer == "not_found":
        _not_found()
    if isinstance(answer, str) and answer in _ANSWERED_AS:
        _conflict(_ANSWERED_AS[answer])
    if isinstance(answer, str) and answer in _REFUSALS:
        _conflict(answer)
    log.error("%s answered something that is not one of its answers (%s).", function, type(answer).__name__)
    _unavailable(UNREACHABLE)


def _waiting(row: Mapping[str, Any]) -> Any:
    """The held value Adjust clears before it runs (a ``question``, a ``failed`` value or a stale ``running``), or
    None where nothing is held; 409 ``pending`` where a ``review``, or a ``running`` that is not stale, is."""
    held = row["region_pending"]
    if held is None:
        return None
    if held["kind"] == "review" or (held["kind"] == "running" and not row["pending_stale"]):
        _conflict("pending")
    return held


def _hold_failed(sb: Any, row: Mapping[str, Any], holding: str) -> None:
    """Hold ``failed`` in place of R before a 503, never raising: a value that cannot be replaced goes stale after
    5 minutes."""
    try:
        answer = hold_failed(sb, row, holding)
    except (APIError, httpx.HTTPError) as exc:
        log.warning("Recipe %s: could not hold the failure (%s); its running value goes stale.", row["id"],
                    error_name(exc))
        return
    if answer != "held":
        log.info("Recipe %s: hold_region_step answered %s to the failure.", row["id"], answer)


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

        Every refusal the row can answer comes before the gate, so it spends no window; the clear and the hold of
        R come after the gate and the Decisions client check, so a 429 or a 503 there clears and holds nothing. A
        database or transport error, or a Decisions failure (its quota included), is a 503 that logs the error's
        name alone: a check violation's message quotes the row, and so the recipe. Where R is held, ``failed`` is
        held in its place first, except where the run's exit call itself raised: that leaves R, stale after 5
        minutes.
        """
        sub = user["sub"]
        if mode() != "on":
            _conflict("off")
        sb = service_client()
        if sb is None:
            _unavailable(NOT_CONFIGURED)
        rid = str(recipe_id)
        # Bound before the try: the running value R this call holds, once its hold answers held.
        holding: str | None = None
        row: Dict[str, Any] = {}
        try:
            rows = sb.rpc("region_step_input", {"p_caller": sub, "p_id": rid}).execute().data
            if not rows:
                _not_found()
            row = rows[0]
            if row["country"] is None:
                _conflict("no_country")
            if row["region_adjustment"] is not None:
                _conflict("adjusted")
            if not row["master_unchanged"]:
                _conflict("changed")
            if not row["ready"]:
                _conflict("not_ready")
            waiting = _waiting(row)
            gate.check(sub, limit="region")
            client = decisions_client()
            if client is None:
                _unavailable(NOT_CONFIGURED)
            if waiting is not None:
                cleared = clear(sb, rid, waiting["id"])
                if cleared == "gone":
                    _conflict("pending")
                if cleared != "cleared":
                    _refused(cleared, "clear_region_pending")
            inp = region_input(row)
            with usage.attributed(sub, "region", None, get_client=service_client):
                if not inp.cook_set:
                    f = forecast_for_region(inp, client, foods)
                    if not f.changes_text:
                        log.info("Recipe %s: Adjust changed nothing, a forecast.", recipe_id)
                        return AdjustResponse(result="unchanged")
                    asked = hold_question(sb, rid, None, row["country"], proposal=f.proposal.country,
                                          basis=f.proposal.basis, evidence=f.evidence.as_json())
                    if asked != "held":
                        _refused(asked, "hold_region_step")
                    log.info("Recipe %s: Adjust held a question, the forecast changes text.", recipe_id)
                    return AdjustResponse(result="question")
                running = new_pending("running", row["country"])
                started = hold(sb, rid, None, running)
                if started != "held":
                    _refused(started, "hold_region_step")
                holding = running["id"]
                result = adjust_for_region(inp, client, foods)
                try:
                    exit_: Exit = cook_set_exit(sb, row, result, holding)
                except (APIError, httpx.HTTPError) as exc:
                    # Spec, Adjust: a raise from the exit call itself leaves R, which is stale after 5 minutes.
                    log.error("Adjust failed for recipe %s in its run's exit: %s; R goes stale.", recipe_id,
                              error_name(exc))
                    _unavailable(UNREACHABLE)
                except ValueError:
                    log.error("Recipe %s: a region function gave an answer the run does not know.", recipe_id)
                    _hold_failed(sb, row, holding)
                    _unavailable(UNREACHABLE)
        except (APIError, httpx.HTTPError, RegionDecisionError) as exc:
            log.error("Adjust failed for recipe %s: %s.", recipe_id, error_name(exc))
            if holding is not None:
                _hold_failed(sb, row, holding)
            _unavailable(UNREACHABLE)
        log.info("Recipe %s: Adjust's run exits %s.", recipe_id, exit_)
        if exit_ in _EXIT_RESULTS:
            return AdjustResponse(result=_EXIT_RESULTS[exit_])
        if exit_ == "mismatch":
            # The held failed value says so; it lasts until an edit or a correction rebuilds the lines.
            _conflict("not_ready")
        if exit_ == "not_found":
            _not_found()
        _conflict(_ANSWERED_AS.get(exit_, exit_))  # no_country, changed, adjusted, pending, or unconfirmed as pending

    return router
