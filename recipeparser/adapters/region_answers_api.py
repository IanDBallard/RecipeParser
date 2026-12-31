"""
recipeparser/adapters/region_answers_api.py — the cook's answer to what the region step holds (Cayenne's regional
ingredients slice 4a): Keep, or Don't adjust.

``POST /region/answers`` takes up to 2,000 answers, each for one of the caller's own recipes, and answers each on its
own, in the request's order. Each reads the recipe through Cayenne's ``region_step_input``, which answers for a
recipe of the caller's alone and carries the held ``region_pending`` value.

- A **keep** names a held ``review`` by its id and the indexes of the entries the cook kept. The named entries are
  kept whole, the others dropped whole, and every entry that changes no text (a note alone) kept. They are written
  through the worker's one writer (``write_adjustment``) with the review's countries and table version, never the
  row's, naming the review as the value ``adjust_recipe`` must find held. ``adjust_recipe`` holds every freshness rule
  under its locks; ``changed`` and ``unconfirmed`` clear the review. Every kept ``was`` is checked against the text
  itself, so an amount override that moved ``body_rev`` does not refuse a Keep.
- A **dismiss** names a held ``question`` or ``failed`` value by its id and clears it. Nothing is written.

A value that is not the one named answers ``gone``, nothing cleared; an index outside the review answers ``invalid``,
nothing cleared: that is the client's defect, not a race. No model is called, so no usage is recorded and no rate
window spent. A database or transport error, or an answer a function does not give, ends the request with a 503 that
logs the error's name alone; answers already written stay written, and a retry answers them ``gone``.

Kept out of api.py, as adjust_api.py is: ``build_router`` takes the auth dependency and the client factory, so this
module never imports api.py.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Literal, Mapping, NoReturn, Union
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from postgrest.exceptions import APIError
from pydantic import BaseModel, ConfigDict, Field

from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.region_worker import clear, write_adjustment
from recipeparser.core.region.convert import Adjustment
from recipeparser.core.region.text import TextMismatch

log = logging.getLogger(__name__)

NOT_CONFIGURED = "Adjusting for your country is not configured on this server."
UNREACHABLE = "Could not reach the adjustment service. Try again."

MAX_ANSWERS = 2000

Result = Literal["written", "changed", "unconfirmed", "adjusted", "gone", "invalid", "dismissed"]

# adjust_recipe's answers, each the result it gives; ``changed`` and ``unconfirmed`` clear the review first.
_WRITE_RESULTS: Dict[str, Result] = {"written": "written", "adjusted": "adjusted", "changed": "changed",
                                     "unconfirmed": "unconfirmed", "pending": "gone", "not_found": "gone"}
_CLEARS_THE_REVIEW = frozenset({"changed", "unconfirmed"})
_CLEAR_RESULTS: Dict[str, Result] = {"cleared": "dismissed", "gone": "gone"}
_DISMISSABLE = frozenset({"question", "failed"})


class KeepAnswer(BaseModel):
    """Keep the entries at *keep* of the held review *review*, and every note; possibly none."""

    model_config = ConfigDict(extra="forbid")

    recipe_id: UUID
    review: UUID
    keep: List[int]


class DismissAnswer(BaseModel):
    """Don't adjust: clear the held question or failed value *dismiss*."""

    model_config = ConfigDict(extra="forbid")

    recipe_id: UUID
    dismiss: UUID


class AnswersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: List[Union[KeepAnswer, DismissAnswer]] = Field(max_length=MAX_ANSWERS)


class AnswerResult(BaseModel):
    """``written``: the kept changes and every note are written. ``changed``: the master or its text moved on; the
    review is cleared. ``unconfirmed``: a country changed under the review; it is cleared. ``adjusted``: the recipe is
    already adjusted. ``gone``: the value named is not held, or the recipe is not the caller's. ``invalid``: an index
    outside the review. ``dismissed``: the question or failed value is cleared."""

    model_config = ConfigDict(extra="forbid")

    recipe_id: UUID
    result: Result


class AnswersResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    results: List[AnswerResult]


class _Unknown(Exception):
    """A region function gave an answer outside its list: it changed under this code."""


def _unavailable(detail: str) -> NoReturn:
    raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


def _known(answer: Any, results: Mapping[str, Result], function: str) -> str:
    """*answer*, where it is one of *function*'s; else ``_Unknown``."""
    if isinstance(answer, str) and answer in results:
        return answer
    raise _Unknown(f"{function} answered {type(answer).__name__}")


def _held(sb: Any, sub: str, rid: str) -> Mapping[str, Any] | None:
    """The caller's recipe *rid* as ``region_step_input`` reads it, or None where it is not the caller's."""
    rows = sb.rpc("region_step_input", {"p_caller": sub, "p_id": rid}).execute().data
    return rows[0] if rows else None


def _cleared(sb: Any, rid: str, expect: str) -> str:
    return _known(clear(sb, rid, expect), _CLEAR_RESULTS, "clear_region_pending")


def _kept(entries: List[Any], keep: List[int]) -> List[Adjustment] | None:
    """The review's entries the cook kept, in the review's order: those named, and every one that changes no text.
    None where an index is outside the entries; a repeated index counts once."""
    if any(not 0 <= index < len(entries) for index in keep):
        return None
    named = set(keep)
    adjustments = [Adjustment.model_validate(entry) for entry in entries]
    return [a for i, a in enumerate(adjustments)
            if i in named or (a.new_line is None and a.added_line is None)]


def _keep(sb: Any, sub: str, answer: KeepAnswer) -> Result:
    rid, review = str(answer.recipe_id), str(answer.review)
    row = _held(sb, sub, rid)
    if row is None:
        return "gone"
    held = row["region_pending"]
    if held is None or held["kind"] != "review" or held["id"] != review:
        return "gone"
    kept = _kept(held["entries"], answer.keep)
    if kept is None:
        return "invalid"
    try:
        written = write_adjustment(sb, row, kept, country=held["country"], source_country=held["source_country"],
                                   table_version=held["table_version"], expect=review)
    except TextMismatch:
        log.info("Recipe %s: a Keep's lines are not the text; the review is cleared.", rid)
        _cleared(sb, rid, review)
        return "changed"
    known = _known(written, _WRITE_RESULTS, "adjust_recipe")
    if known in _CLEARS_THE_REVIEW:
        _cleared(sb, rid, review)
    log.info("Recipe %s: a Keep answered %s.", rid, known)
    return _WRITE_RESULTS[known]


def _dismiss(sb: Any, sub: str, answer: DismissAnswer) -> Result:
    rid, value = str(answer.recipe_id), str(answer.dismiss)
    row = _held(sb, sub, rid)
    held = None if row is None else row["region_pending"]
    if held is None or held["kind"] not in _DISMISSABLE or held["id"] != value:
        return "gone"
    return _CLEAR_RESULTS[_cleared(sb, rid, value)]


def build_router(
    verify: Callable[..., Dict[str, Any]],
    service_client: Callable[[], Any],
    *,
    mode: Callable[[], str],
) -> APIRouter:
    """The one endpoint. ``verify`` is the auth dependency; ``service_client`` returns the service-role client, or
    None when the server has none; ``mode`` is REGION_STEP."""
    router = APIRouter()

    @router.post("/region/answers", response_model=AnswersResponse)
    def region_answers(body: AnswersRequest, user: Dict[str, Any] = Depends(verify)) -> AnswersResponse:
        """Answer each of the cook's answers, in order. The caller is the token's, never the request's."""
        sub = user["sub"]
        if mode() != "on":
            raise HTTPException(status.HTTP_409_CONFLICT, detail={"result": "off"})
        sb = service_client()
        if sb is None:
            _unavailable(NOT_CONFIGURED)
        results: List[AnswerResult] = []
        try:
            for answer in body.answers:
                if isinstance(answer, KeepAnswer):
                    result = _keep(sb, sub, answer)
                else:
                    result = _dismiss(sb, sub, answer)
                results.append(AnswerResult(recipe_id=answer.recipe_id, result=result))
        except (APIError, httpx.HTTPError) as exc:
            log.error("Region answers failed after %d of %d: %s.", len(results), len(body.answers),
                      error_name(exc))
            _unavailable(UNREACHABLE)
        except _Unknown as exc:
            log.error("Region answers failed after %d of %d: %s, not one of its answers.", len(results),
                      len(body.answers), exc)
            _unavailable(UNREACHABLE)
        return AnswersResponse(results=results)

    return router
