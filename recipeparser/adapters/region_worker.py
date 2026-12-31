"""
recipeparser/adapters/region_worker.py — runs the region step on new recipes and on answered questions (Cayenne's
regional ingredients slices 3a, 3b and 4a), in ``shadow`` or ``on`` mode.

Each poll asks ``region_step_candidates`` for two kinds of recipe (``p_on`` true in ``on`` mode alone):

- ``first``: a recipe whose lines are settled in its cook's language, with no run row and nothing held. For the
  first the worker can lease, it inserts a ``region_step_runs`` row with outcome ``started`` (the run row is the
  lease), runs the step with nothing held, and updates the row with the outcome.
- ``answered`` (``on`` alone): a held ``question`` the cook answered, or a stale ``running``. The worker takes it with
  ``take_region_question`` and goes on only on ``taken``, holding the new ``running`` value; it ends by the run's
  exits (``cook_set_exit``) and writes no run row. A failure, a quota answer included, holds ``failed``.

A recipe whose country the cook set runs ``adjust_for_region``; any other runs ``forecast_for_region``; either under
the cook's usage context. It never spends the cook's allowance. While the owner's AI pause is on, a poll reads
nothing.

A first run's outcomes: ``no_country`` where the cook has picked no country (no call); ``ran`` in ``shadow``, for a
written record of notes alone, for a source country the table lacks, and for a forecast that changes no text;
in ``on``, ``held`` where a cook-set result's review is held, ``asked`` where a question is held (a forecast that
changes text, or a country that changed under the run); ``changed`` where the text changed since it was read;
``refused`` where a call answered ``not_found``, ``adjusted`` or ``pending`` (``error`` holds the answer, or
``no_country`` where the cook left their country under the run); ``quota`` where the Decisions API answered 429;
``failed`` with ``error_log.error_name`` of anything else, ``TextMismatch`` where the lines are not the text the
step read. No outcome writes ``evidence``: a question's reasons live in the held value alone. ``shadow`` holds and
writes nothing but the run row. None is retried, and a row whose update fails stays ``started``. Logs hold the
recipe id and an error's name, never its message: that can hold a recipe's text. run_workers drives run_once
exactly as it drives FactsWorker.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Callable, Dict, Literal, Optional, TypeVar
from uuid import uuid4

import httpx
from postgrest.exceptions import APIError

from recipeparser import usage
from recipeparser.adapters.error_log import error_name
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.region.convert import Adjustment
from recipeparser.core.region.step import Forecast, RegionInput, RegionResult, adjust_for_region, forecast_for_region
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.core.region.text import TextMismatch, adjusted_lines, region_record
from recipeparser.decisions import DecisionsAPIError
from recipeparser.exceptions import RegionDecisionError
from recipeparser.models import StructuredIngredient

log = logging.getLogger(__name__)

RUNS = "region_step_runs"

# A failed or quota run's result columns: the step gave none to keep.
_NO_RESULT = {"source_country": None, "source_basis": None, "adjustments": None, "decided": None}


def _recipe_text(title: Optional[str], lines: Sequence[str], steps: Sequence[str], notes: Optional[str]) -> str:
    """The text the step's evidence reads: title, ingredients, directions and, where there are any, notes."""
    parts = [title or "", "Ingredients:\n" + "\n".join(lines), "Directions:\n" + "\n".join(steps)]
    if notes:
        parts.append(f"Notes:\n{notes}")
    return "\n\n".join(parts)


def region_input(row: Mapping[str, Any]) -> RegionInput:
    """What the step is given for one ``region_step_candidates`` row.

    A translated recipe's evidence is its original; its lines are still the master's, in the cook's language.
    ``target_country`` must be set: a cook with none gets no call.
    """
    translated = bool(row["translated"])
    prefix = "original_" if translated else ""
    return RegionInput(
        lines=[StructuredIngredient.model_validate(line) for line in row["structured_ingredients"]],
        recipe_text=_recipe_text(
            row[f"{prefix}title"],
            row[f"{prefix}ingredient_lines"] or [],
            row[f"{prefix}direction_steps"] or [],
            row[f"{prefix}notes"],
        ),
        language=row["language"],
        source_region=row["source_region"],
        source_region_from=row["source_region_from"],
        target_country=row["country"],
        target_language=row["base_language"],
        uom_system=row["uom_system"],
        original_lines=row["original_ingredient_lines"] if translated else None,
        original_language=row["original_language"] if translated else None,
    )


def prepared_adjustment(
    lines: Sequence[str], country: str, source_country: str, table_version: str,
    adjustments: Sequence[Adjustment],
) -> tuple[list[str] | None, dict[str, Any]]:
    """``adjust_recipe``'s ``p_lines`` and ``p_record`` for *adjustments* over *lines*, the master's own.

    ``p_lines`` is ``None`` where no entry changes the text. ``TextMismatch`` where the lines are not the text the
    step read, before the record is built. The countries are the caller's: the row's for the worker and Adjust, the
    review's for a Keep.
    """
    return (adjusted_lines(lines, adjustments),
            region_record(country, source_country, table_version, adjustments))


def write_adjustment(
    sb: Any, row: Mapping[str, Any], adjustments: Sequence[Adjustment], *,
    country: str, source_country: str, table_version: str, expect: str | None,
) -> Any:
    """Call ``adjust_recipe`` with *adjustments* over the row's lines, naming the pending value it holds
    (*expect*, ``None`` for nothing); its answer, unread.

    The lines are the master's own, in the cook's language, whether or not the master is translated.
    ``TextMismatch`` before any call (``prepared_adjustment``). ``row`` is a ``region_step_candidates`` or
    ``region_step_input`` row.
    """
    lines, record = prepared_adjustment(row["ingredient_lines"], country, source_country, table_version,
                                        adjustments)
    return sb.rpc("adjust_recipe", {
        "p_id": row["id"], "p_body_rev": row["body_rev"], "p_lines": lines, "p_record": record,
        "p_expect": expect,
    }).execute().data


PendingKind = Literal["question", "running", "review", "failed"]


def new_pending(kind: PendingKind, country: str, **keys: Any) -> dict[str, Any]:
    """A ``region_pending`` value with a fresh id. It carries no ``at``: ``hold_region_step`` writes that."""
    return {"id": str(uuid4()), "kind": kind, "country": country, **keys}


def hold(sb: Any, recipe_id: str, expect: str | None, value: dict[str, Any]) -> Any:
    """Replace the held value *expect* (``None`` for nothing) with *value*; ``hold_region_step``'s answer, unread."""
    return sb.rpc("hold_region_step", {"p_id": recipe_id, "p_expect": expect, "p_pending": value}).execute().data


def hold_question(
    sb: Any, recipe_id: str, expect: str | None, country: str, *,
    proposal: str | None, basis: str, evidence: dict[str, Any] | None,
) -> Any:
    """Hold a ``question`` for the cook in *country*: is the recipe from *proposal*? The hold's answer, unread."""
    return hold(sb, recipe_id, expect,
                new_pending("question", country, proposal=proposal, basis=basis, evidence=evidence))


def hold_review(
    sb: Any, row: Mapping[str, Any], prepared: tuple[list[str] | None, dict[str, Any]], *,
    country: str, source_country: str, table_version: str, expect: str | None,
) -> Any:
    """Hold a ``review`` of *prepared* (``prepared_adjustment``'s result, already checked against the text): its
    record's ``lines`` are the review's ``entries``. The hold's answer, unread."""
    _, record = prepared
    return hold(sb, row["id"], expect, new_pending(
        "review", country, source_country=source_country, table_version=table_version, entries=record["lines"]))


def hold_failed(sb: Any, row: Mapping[str, Any], holding: str) -> Any:
    """Replace the held ``running`` value *holding* with a ``failed`` one, reason ``error``; the answer, unread."""
    return hold(sb, row["id"], holding, new_pending("failed", row["country"], reason="error"))


def clear(sb: Any, recipe_id: str, expect: str) -> Any:
    """Clear the held value *expect*; ``clear_region_pending``'s answer, unread."""
    return sb.rpc("clear_region_pending", {"p_id": recipe_id, "p_expect": expect}).execute().data


Exit = Literal["held", "written", "unsupported", "mismatch", "asked", "no_country", "changed", "adjusted",
               "not_found", "pending", "unconfirmed"]

# The answers that end a run with what the call refused: R is cleared, the value no longer being the run's to keep.
# ``unconfirmed`` from a question or a failed value: the cook's country is not the one the run read (Cayenne's
# 20270103130000, owner 2026-12-31). From a review or adjust_recipe it is asked again instead (cook_set_exit).
_REFUSALS = ("changed", "adjusted", "not_found", "unconfirmed")


def _refused(sb: Any, recipe_id: str, holding: str | None, answer: Any) -> Exit:
    """A run's exit on an answer that is not its own success: a refusal clears what it holds; ``pending`` leaves the
    value, which is someone else's; any other answer is ``ValueError``."""
    if answer in _REFUSALS:
        if holding is not None:
            clear(sb, recipe_id, holding)
        return answer  # type: ignore[no-any-return]  # one of _REFUSALS
    if answer == "pending":
        return "pending"
    raise ValueError("a region function gave an answer the run does not know")


def _failed_held(sb: Any, recipe_id: str, holding: str, answer: Any, done: Exit) -> Exit:
    """The exit *done* after a ``failed`` value's hold answered *answer*: a refusal clears R and is the exit, as any
    call's; another answer is unread, the failure being the run's end."""
    if answer in _REFUSALS:
        clear(sb, recipe_id, holding)
        return answer  # type: ignore[no-any-return]  # one of _REFUSALS
    return done


def cook_set_exit(sb: Any, row: Mapping[str, Any], result: RegionResult, holding: str | None) -> Exit:
    """End a run for a cook-set country by the spec's *A run's exits*, holding the ``running`` value *holding*
    (``None`` on a first run, which holds nothing). Every call names what it holds.

    A change to the text is held as a ``review``; notes alone, or no entry, are written through ``adjust_recipe``.
    A source country the table lacks, or a ``TextMismatch``, holds ``failed`` where the run holds a value; that hold
    answering ``changed``, ``adjusted``, ``not_found`` or ``unconfirmed`` clears R and is the exit. An
    ``unconfirmed`` answer to the review or the write re-reads the recipe and holds a fresh question for the cook's
    country now (nothing where the cook has none); that question refused ``unconfirmed`` clears R and is the exit.
    ``ValueError`` on an answer the run does not know.
    """
    rid, country, source = row["id"], row["country"], row["source_region"]
    if result.source.country is None:
        if holding is None:
            return "unsupported"
        answer = hold(sb, rid, holding, new_pending("failed", country, reason="unsupported"))
        return _failed_held(sb, rid, holding, answer, "unsupported")
    keys = {"country": country, "source_country": source, "table_version": result.table_version,
            "expect": holding}
    try:
        prepared = prepared_adjustment(row["ingredient_lines"], country, source, result.table_version,
                                       result.adjustments)
        if prepared[0] is not None:
            done, answer = "held", hold_review(sb, row, prepared, **keys)
        else:
            done, answer = "written", write_adjustment(sb, row, result.adjustments, **keys)
    except TextMismatch:
        if holding is None:
            return "mismatch"
        return _failed_held(sb, rid, holding, hold_failed(sb, row, holding), "mismatch")
    if answer == done:
        return done  # type: ignore[return-value]  # "held" or "written"
    if answer != "unconfirmed":
        return _refused(sb, rid, holding, answer)
    return _ask_again(sb, row, holding)


def _ask_again(sb: Any, row: Mapping[str, Any], holding: str | None) -> Exit:
    """A country changed under the run: hold a question for the cook's country now, from a fresh read."""
    rows = sb.rpc("region_step_input", {"p_caller": row["user_id"], "p_id": row["id"]}).execute().data
    if not rows:
        return _refused(sb, row["id"], holding, "not_found")
    fresh = rows[0]
    if fresh["country"] is None:
        return "no_country"
    answer = hold_question(sb, row["id"], holding, fresh["country"],
                           proposal=fresh["source_region"], basis="stated", evidence=None)
    return "asked" if answer == "held" else _refused(sb, row["id"], holding, answer)


def _is_quota(exc: RegionDecisionError) -> bool:
    cause = exc.__cause__
    return isinstance(cause, DecisionsAPIError) and cause.code == 429


# A first run's exit -> its outcome; any other exit is "refused", with the exit in ``error``.
_FIRST_RUN_OUTCOMES: Dict[str, str] = {"held": "held", "asked": "asked", "written": "ran", "unsupported": "ran",
                                       "changed": "changed"}

T = TypeVar("T")


@dataclass(frozen=True)
class _Failure:
    """What a run raised, logged by name; ``quota`` where the Decisions API answered 429."""

    exc: BaseException
    quota: bool


class RegionWorker:
    # Like RegenWorker, a backlog keeps its pause between polls (see run_workers).
    keeps_loop_busy = False

    def __init__(
        self,
        supabase: Any,
        decisions_client: Any,
        *,
        paused: Callable[[], bool] = lambda: False,
        usage_client: Callable[[], Any] = lambda: None,
        table: FoodTable | None = None,
        limit: int = 5,
        mode: Literal["shadow", "on"] = "shadow",
    ) -> None:
        self._sb = supabase
        self._client = decisions_client
        self._paused = paused
        self._usage_client = usage_client
        # Loaded once: a table that cannot be read fails the worker's construction, not every poll.
        self._table = load_table() if table is None else table
        self._limit = limit
        self._mode = mode

    def run_once(self) -> bool:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, False)

    def _run_once_body(self) -> bool:
        """One poll: at most one recipe run, and so at most one Decisions call; whether it ran one.

        While AI is paused the poll reads nothing. A lease another container won, or a question it could not take,
        is skipped for the next candidate; a lease or take that raises ends the poll with no call, so a table that
        cannot be written costs one log line per poll and never a Decisions call.
        """
        if self._paused():
            return False
        rows = self._sb.rpc("region_step_candidates",
                            {"p_limit": self._limit, "p_on": self._mode == "on"}).execute().data or []
        for row in rows:
            rid = row["id"]
            answered = row["kind"] == "answered"
            try:
                lease = self._take(row) if answered else self._start(row)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: an unwritable lease or take ends the poll with no call, logged  # fail-loud.quota-cancel-ok: a database call raises neither
                log.warning("region: could not start the run of %s (%s); poll ended, no call.", rid, error_name(exc))
                return False
            if lease is None:
                continue
            if answered:
                self._answered(row, lease)
            else:
                self._finish(rid, lease, self._outcome(row))
            return True
        return False

    def _start(self, row: Mapping[str, Any]) -> Optional[str]:
        """Lease a first run: a run row with outcome ``started``; its id, or None where another worker has it."""
        res = (
            self._sb.table(RUNS)
            .upsert(
                {
                    "recipe_id": row["id"],
                    "user_id": row["user_id"],
                    "translated": bool(row["translated"]),
                    "mode": self._mode,
                    "outcome": "started",
                },
                on_conflict="recipe_id",
                ignore_duplicates=True,
            )
            .execute()
        )
        if not res.data:
            log.info("region: %s: another worker holds its run, next candidate.", row["id"])
            return None
        return res.data[0]["id"]  # type: ignore[no-any-return]

    def _take(self, row: Mapping[str, Any]) -> Optional[str]:
        """Take an answered question (or a stale ``running``) with a new ``running`` value; its id, or None where
        ``take_region_question`` answered anything but ``taken``."""
        running = new_pending("running", row["country"])
        answer = self._sb.rpc("take_region_question", {
            "p_id": row["id"], "p_expect": row["region_pending"]["id"], "p_running": running,
        }).execute().data
        if answer != "taken":
            log.info("region: %s: take_region_question answered %s, next candidate.", row["id"], answer)
            return None
        return running["id"]  # type: ignore[no-any-return]

    def _run(self, row: Mapping[str, Any], then: Callable[[RegionResult | Forecast], T]) -> T | _Failure:
        """Run the step on *row* under the cook's usage context and give its result to *then*: what *then* gives, or
        a ``_Failure`` for anything the step or *then* raised. The one run path of both kinds of candidate."""
        rid = row["id"]
        try:
            inp = region_input(row)
            step: RegionResult | Forecast
            with usage.attributed(str(row["user_id"]), "region", None, get_client=self._usage_client):
                if inp.cook_set:
                    step = adjust_for_region(inp, self._client, self._table)
                else:
                    step = forecast_for_region(inp, self._client, self._table)
            return then(step)
        except RegionDecisionError as exc:
            if not _is_quota(exc):
                return _failure(rid, exc)
            log.warning("region: %s: Decisions quota (%s), poll ended.", rid, error_name(exc))
            # The call was made: it was answered 429.
            return _Failure(exc, quota=True)
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a run's failure, the step's or a region function's, is its outcome, never fatal  # fail-loud.quota-cancel-ok: the step's path raises neither (Decisions client, no Gemini call or job)
            return _failure(rid, exc)

    # --- a first run ---------------------------------------------------------------------------------------------

    def _outcome(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        """A first run's update: the step's result, or the outcome that stands for it. No outcome writes
        ``evidence``."""
        cook = {"target_country": row["country"], "target_language": row["base_language"],
                "uom_system": row["uom_system"], "table_version": self._table.version}
        if row["country"] is None:
            log.info("region: %s: the cook has no country, no call.", row["id"])
            return {"outcome": "no_country", **cook, **_NO_RESULT, "decided": False}
        done = self._run(row, lambda step: self._first_outcome(row, step))
        if isinstance(done, _Failure):
            if done.quota:
                return {"outcome": "quota", **cook, **_NO_RESULT, "decided": True}
            return {"outcome": "failed", **cook, **_NO_RESULT, "error": error_name(done.exc)}
        return {**cook, **done}

    def _first_outcome(self, row: Mapping[str, Any], step: RegionResult | Forecast) -> Dict[str, Any]:
        """A first run's outcome and result columns from the step's result, holding nothing it did not make."""
        rid = row["id"]
        if isinstance(step, Forecast):
            return self._forecast_outcome(row, step)
        fields = _result_fields(step)
        if self._mode == "shadow":
            log.info("region: %s ran: %d adjustment(s), decided %s.", rid, len(step.adjustments), step.decided)
            return {"outcome": "ran", **fields}
        exit_ = cook_set_exit(self._sb, row, step, None)
        log.info("region: %s: the run exits %s.", rid, exit_)
        if exit_ == "mismatch":
            log.warning("region: %s failed: %s", rid, TextMismatch.__name__)
            return {"outcome": "failed", **_NO_RESULT, "error": TextMismatch.__name__}
        outcome = _FIRST_RUN_OUTCOMES.get(exit_)
        if outcome is None:
            return {"outcome": "refused", "error": exit_, **fields}
        return {"outcome": outcome, **fields}

    def _forecast_outcome(self, row: Mapping[str, Any], f: Forecast) -> Dict[str, Any]:
        """A recipe whose country the cook did not set: in ``on``, where some line's text would change, a question
        is held for the cook (``asked``), its reasons in the value alone; ``refused`` where the hold is refused."""
        rid = row["id"]
        fields = {
            "source_country": f.proposal.country,
            "source_basis": f.proposal.basis,
            "decided": f.decided,
            "table_version": f.table_version,
            "adjustments": None if f.adjustments is None else [a.model_dump(mode="json") for a in f.adjustments],
        }
        if self._mode == "on" and f.changes_text:
            answer = hold_question(self._sb, rid, None, row["country"], proposal=f.proposal.country,
                                   basis=f.proposal.basis, evidence=f.evidence.as_json())
            if answer == "held":
                log.info("region: %s asked: the forecast changes text.", rid)
                return {"outcome": "asked", **fields}
            refused = _refused(self._sb, rid, None, answer)
            log.info("region: %s: the question was refused, %s.", rid, refused)
            return {"outcome": "refused", "error": refused, **fields}
        log.info("region: %s ran: a forecast, decided %s.", rid, f.decided)
        return {"outcome": "ran", **fields}

    def _finish(self, rid: str, run_id: str, fields: Dict[str, Any]) -> None:
        """Update the run row, never raising: a row that cannot be updated stays ``started``, and is not retried.

        The update names the state it leaves, ``started``, so it never overwrites a row another writer moved.
        """
        try:
            res = (
                self._sb.table(RUNS)
                .update({**fields, "finished_at": utc_timestamp()})
                .eq("id", run_id)
                .eq("outcome", "started")
                .execute()
            )
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the row stays started, logged  # fail-loud.quota-cancel-ok: a database call raises neither
            log.warning("region: could not record the run of %s (%s); its row stays started.", rid, error_name(exc))
            return
        if not res.data:
            log.warning("region: the run of %s was no longer started; its outcome was not recorded.", rid)

    # --- an answered question ------------------------------------------------------------------------------------

    def _answered(self, row: Mapping[str, Any], holding: str) -> None:
        """Run a taken question, holding the ``running`` value *holding*, to the run's exits; a failure, a quota
        answer included, holds ``failed``. No run row is written."""
        done = self._run(row, lambda step: self._answered_exit(row, step, holding))
        if isinstance(done, _Failure):
            self._hold_failed(row, holding)

    def _answered_exit(self, row: Mapping[str, Any], step: RegionResult | Forecast, holding: str) -> Exit:
        if isinstance(step, Forecast):
            raise ValueError("a taken question's recipe is not cook-set")
        exit_ = cook_set_exit(self._sb, row, step, holding)
        log.info("region: %s: the answered question's run exits %s.", row["id"], exit_)
        return exit_

    def _hold_failed(self, row: Mapping[str, Any], holding: str) -> None:
        """Hold ``failed`` in place of *holding*, never raising: a value that cannot be replaced goes stale, and is
        taken again."""
        rid = row["id"]
        try:
            answer = hold_failed(self._sb, row, holding)
        except (APIError, httpx.HTTPError) as exc:
            log.warning("region: could not hold the failure of %s (%s); its running value goes stale.", rid,
                        error_name(exc))
            return
        if answer != "held":
            log.info("region: %s: hold_region_step answered %s to the failure.", rid, answer)


def _failure(rid: str, exc: BaseException) -> _Failure:
    log.warning("region: %s failed: %s", rid, error_name(exc))
    return _Failure(exc, quota=False)


def _result_fields(result: RegionResult) -> Dict[str, Any]:
    return {
        "source_country": result.source.country,
        "source_basis": result.source.basis,
        "decided": result.decided,
        "adjustments": [a.model_dump(mode="json") for a in result.adjustments],
        "table_version": result.table_version,
    }
