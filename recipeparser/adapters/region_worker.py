"""
recipeparser/adapters/region_worker.py — runs the region step on new recipes in shadow (Cayenne's regional
ingredients slice 3a).

Each poll asks ``region_step_candidates`` for recipes whose lines are settled in their cook's language and that
have no run yet. For the first it can lease, it inserts a ``region_step_runs`` row with outcome ``started`` (the
run row is the lease), runs ``adjust_for_region`` under the cook's usage context, and updates that row with what
the step would change. It never writes a recipe and never spends the cook's allowance. While the owner's AI
pause is on, a poll reads nothing.

Outcomes: ``ran``; ``no_country`` where the cook has picked no country (no call); ``quota`` where the Decisions
API answered 429; ``failed`` with ``error_log.error_name`` of anything else. None is retried, and a row whose
update fails stays ``started``. Logs hold the recipe id and an error's name, never its message: that can hold a
recipe's text. run_workers drives run_once exactly as it drives FactsWorker.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any, Callable, Dict, Optional

from recipeparser import usage
from recipeparser.adapters.error_log import error_name
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.region.step import RegionInput, RegionResult, adjust_for_region
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.decisions import DecisionsAPIError
from recipeparser.exceptions import RegionDecisionError
from recipeparser.models import StructuredIngredient

log = logging.getLogger(__name__)

RUNS = "region_step_runs"
MODE = "shadow"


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


def _is_quota(exc: RegionDecisionError) -> bool:
    cause = exc.__cause__
    return isinstance(cause, DecisionsAPIError) and cause.code == 429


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
    ) -> None:
        self._sb = supabase
        self._client = decisions_client
        self._paused = paused
        self._usage_client = usage_client
        # Loaded once: a table that cannot be read fails the worker's construction, not every poll.
        self._table = load_table() if table is None else table
        self._limit = limit

    def run_once(self) -> bool:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, False)

    def _run_once_body(self) -> bool:
        """One poll: at most one recipe run, and so at most one Decisions call; whether it wrote a row.

        While AI is paused the poll reads nothing. A lease another container won is skipped for the next
        candidate; an insert that raises ends the poll with no call, so a table that cannot be written costs
        one log line per poll and never a Decisions call.
        """
        if self._paused():
            return False
        rows = self._sb.rpc("region_step_candidates", {"p_limit": self._limit}).execute().data or []
        for row in rows:
            rid = row["id"]
            try:
                run_id = self._start(row)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: an unwritable run row ends the poll with no call, logged  # fail-loud.quota-cancel-ok: a database call raises neither
                log.warning("region: could not start the run of %s (%s); poll ended, no call.", rid, error_name(exc))
                return False
            if run_id is None:
                log.info("region: %s: another worker holds its run, next candidate.", rid)
                continue
            self._finish(rid, run_id, self._outcome(row))
            return True
        return False

    def _start(self, row: Mapping[str, Any]) -> Optional[str]:
        """Insert the run row, outcome ``started``; its id, or None where another worker's row is there first."""
        res = (
            self._sb.table(RUNS)
            .upsert(
                {
                    "recipe_id": row["id"],
                    "user_id": row["user_id"],
                    "translated": bool(row["translated"]),
                    "mode": MODE,
                    "outcome": "started",
                },
                on_conflict="recipe_id",
                ignore_duplicates=True,
            )
            .execute()
        )
        return res.data[0]["id"] if res.data else None

    def _outcome(self, row: Mapping[str, Any]) -> Dict[str, Any]:
        """The row's update: the step's result, or the outcome that stands for it."""
        rid = row["id"]
        cook = {"target_country": row["country"], "target_language": row["base_language"],
                "uom_system": row["uom_system"], "table_version": self._table.version}
        if row["country"] is None:
            log.info("region: %s: the cook has no country, no call.", rid)
            return {"outcome": "no_country", **cook, "decided": False}
        try:
            with usage.attributed(str(row["user_id"]), "region", None, get_client=self._usage_client):
                result = adjust_for_region(region_input(row), self._client, self._table)
        except RegionDecisionError as exc:
            if not _is_quota(exc):
                return self._failed(rid, exc, cook)
            log.warning("region: %s: Decisions quota (%s), poll ended.", rid, error_name(exc))
            # The call was made: it was answered 429.
            return {"outcome": "quota", **cook, "decided": True}
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a shadow run's failure is its row's outcome, never fatal  # fail-loud.quota-cancel-ok: the step's path raises neither (Decisions client, no Gemini call or job)
            return self._failed(rid, exc, cook)
        log.info("region: %s ran: %d adjustment(s), decided %s.", rid, len(result.adjustments), result.decided)
        return {"outcome": "ran", **cook, **_result_fields(result)}

    def _failed(self, rid: str, exc: BaseException, cook: Dict[str, Any]) -> Dict[str, Any]:
        name = error_name(exc)
        log.warning("region: %s failed: %s", rid, name)
        return {"outcome": "failed", **cook, "error": name}

    def _finish(self, rid: str, run_id: str, fields: Dict[str, Any]) -> None:
        """Update the run row, never raising: a row that cannot be updated stays ``started``, and is not retried."""
        try:
            self._sb.table(RUNS).update({**fields, "finished_at": utc_timestamp()}).eq("id", run_id).execute()
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the row stays started, logged  # fail-loud.quota-cancel-ok: a database call raises neither
            log.warning("region: could not record the run of %s (%s); its row stays started.", rid, error_name(exc))


def _result_fields(result: RegionResult) -> Dict[str, Any]:
    return {
        "source_country": result.source.country,
        "source_basis": result.source.basis,
        "decided": result.decided,
        "adjustments": [a.model_dump(mode="json") for a in result.adjustments],
        "table_version": result.table_version,
    }
