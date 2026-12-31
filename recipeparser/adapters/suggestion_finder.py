"""
recipeparser/adapters/suggestion_finder.py — asks about the recipes of an import, and suggests links between them.

It is given its passes, each one kind of suggestion (adapters/variation_finder.py has the variations',
adapters/place_finder.py the one for lines that name a recipe by its place). It reads the recipes, chooses which each
pass asks about, and says in the log what came of it. ``IngestJobs`` runs it once the import's row is finished, while
it still holds ``heavy_slot``: nothing here can change the import's result, but the next import waits, so the run ends
at ``VARIATIONS_TIME_SECS``, however many passes it has. ``DeliveryWorker`` runs it about the recipes whose
translation has just landed, in a shorter time of its own.

A failure is logged and not tried again. A recipe the run did not reach has no row, and the operator's pass over the
library asks about it.

Logs hold ids, counts and error names, never a message: that can hold a recipe's text.
"""
from __future__ import annotations

import logging
import time
from collections import Counter
from typing import Any, Callable, List, Optional, Sequence, Set, Tuple

from recipeparser import usage
from recipeparser.adapters import error_log
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, Pass, Row, SuggestionRun, is_usable
from recipeparser.config import VARIATIONS_TIME_SECS
from recipeparser.core.variations import has_ingredients

log = logging.getLogger(__name__)

#: Ids named in one read: they travel in the request's address, which has a limit.
_IDS_PER_READ = 100

_IMPORTED_COLUMNS = (
    "id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id"
)


def to_ask(row: Row) -> bool:
    """Whether a recipe is asked about: it has a source and ingredients, and was not received from another cook."""
    return (
        bool(row["source_key"])
        and row["copied_from_recipe_id"] is None
        and is_usable(row, "ingredient_lines", "direction_steps")
        and has_ingredients(row)
    )


def untranslated(sb: Any, user_id: str, recipe_ids: Sequence[str]) -> Set[str]:
    """Which of *recipe_ids*, a hundred at most, still wait for their translation, which replaces every line.

    One read; raises the database's own error.
    """
    rows = (
        sb.table("recipe_originals").select("id").eq("user_id", user_id).eq("delivery", "pending")
        .in_("id", list(recipe_ids)).execute().data or []
    )
    return {row["id"] for row in rows}


class SuggestionFinder:
    """Asks about recipes that have just landed and inserts the suggestions."""

    def __init__(
        self,
        *,
        passes: Sequence[Pass],
        service_client: Callable[[], Any],
        decisions_client: Callable[[], Optional[Any]],
        ai_allowed: Callable[[str], bool],
        clock: Callable[[], float] = time.monotonic,
        seconds: float = VARIATIONS_TIME_SECS,
    ) -> None:
        """``passes`` are run in the order given; ``service_client`` returns a service-role client or None;
        ``decisions_client`` returns the client the questions go to, or None to ask nothing; ``ai_allowed`` says
        whether AI may work for a user; ``seconds`` bounds one ``run``, all its passes together, by ``clock``."""
        self._passes = tuple(passes)
        self._service_client = service_client
        self._decisions_client = decisions_client
        self._ai_allowed = ai_allowed
        self._clock = clock
        self._seconds = seconds

    def run(
        self, user_id: str, job_id: Optional[str], recipe_ids: Sequence[str], *, seconds: Optional[float] = None,
    ) -> None:
        """Ask about *recipe_ids*, the recipes the job wrote (None: a delivery did), and store what is suggested.

        *seconds* bounds this run in place of the finder's own. Returns once all are asked about or the time is up,
        whichever is first. A request still under way then is left to end by itself: its answer is dropped, its
        usage is still recorded. The time does not cut short a database call of this thread, and none but the
        usage's is begun after it.

        The model's and the database's errors are logged and cost only what they were about; any other is
        a fault here and is raised.
        """
        if not recipe_ids:
            return
        started, bound = self._clock(), self._seconds if seconds is None else seconds
        job = "Delivery" if job_id is None else f"Job {job_id}"
        about = f"{job}: {', '.join(questions.name for questions in self._passes)}"

        def left() -> float:
            return bound - (self._clock() - started)

        sb, model = self._service_client(), self._decisions_client()
        if sb is None or model is None:
            log.warning("%s: no %s client, nothing asked.", about, "database" if sb is None else "model")
            return
        if not self._ai_allowed(user_id):
            log.info("%s: AI is not allowed for the account, nothing asked.", about)
            return

        rows, unread = self._read(sb, user_id, about, recipe_ids, left)
        ended: List[Tuple[Pass, int, Counter[str]]] = []
        try:
            with usage.attributed(user_id, "variation", job_id, get_client=self._service_client):
                run = SuggestionRun(
                    sb=sb, model=model, service_client=self._service_client, user_id=user_id, job=job, left=left)
                try:
                    for questions in self._passes:
                        recipes = [row for row in rows if questions.to_ask(row)]
                        unsure: Counter[str] = Counter()
                        if questions.skip_untranslated:
                            recipes, unsure = self._translated(
                                sb, user_id, f"{job}: {questions.name}", recipes, run.time_left)
                        tally = run.ask(questions, recipes)
                        tally.update(unread + unsure)
                        ended.append((questions, len(recipes) + unsure.total(), tally))
                finally:
                    run.end()
        finally:
            # A fault in a pass does not cost the summary of those before it.
            for questions, asked, tally in ended:
                not_written = f", {tally['not written']} not written" if tally["not written"] else ""
                log.info(
                    "%s: %s: %d to ask, %d %s, %d suggested%s, %d not reached, %d failed, %.0f s.",
                    job, questions.name, asked, tally["yes"], questions.step_yes, tally["suggested"], not_written,
                    tally["not reached"], tally["failed"], self._clock() - started,
                )

    def _translated(
        self, sb: Any, user_id: str, about: str, recipes: Sequence[Row], left: Callable[[], float],
    ) -> Tuple[List[Row], Counter[str]]:
        """The *recipes* that do not wait for a translation, and how many were "failed" or "not reached" because
        that is not known. A read that fails costs the recipes it was about."""
        translated: List[Row] = []
        unsure: Counter[str] = Counter()
        for start in range(0, len(recipes), _IDS_PER_READ):
            some = recipes[start:start + _IDS_PER_READ]
            if left() <= 0:
                unsure["not reached"] += len(recipes) - start
                break
            try:
                waiting = untranslated(sb, user_id, [recipe["id"] for recipe in some])
            except DATABASE_ERRORS as exc:
                unsure["failed"] += len(some)
                log.warning("%s: whether %d recipe(s) are translated could not be read: %s", about, len(some),
                            error_log.error_name(exc))
                continue
            translated += [recipe for recipe in some if recipe["id"] not in waiting]
        return translated, unsure

    def _read(
        self, sb: Any, user_id: str, about: str, recipe_ids: Sequence[str], left: Callable[[], float],
    ) -> Tuple[List[Row], Counter[str]]:
        """The recipes as they are stored, the cook's own only, and how many ids were "failed" or "not reached".
        A read that fails costs its ids."""
        rows: List[Row] = []
        unread: Counter[str] = Counter()
        for start in range(0, len(recipe_ids), _IDS_PER_READ):
            ids = list(recipe_ids[start:start + _IDS_PER_READ])
            if left() <= 0:
                unread["not reached"] += len(recipe_ids) - start
                break
            try:
                rows += (
                    sb.table("recipes").select(_IMPORTED_COLUMNS).eq("user_id", user_id).in_("id", ids)
                    .execute().data or []
                )
            except DATABASE_ERRORS as exc:
                unread["failed"] += len(ids)
                log.warning("%s: %d recipe(s) could not be read: %s", about, len(ids), error_log.error_name(exc))
        return rows, unread
