"""
recipeparser/adapters/place_finder.py — the pass that suggests links for lines that name a recipe by its place.

"The preceding risotto" in an ingredient list means the result of another recipe of the same cook and source
(core/place_references.py says what is asked). ``SuggestionFinder`` runs the pass after an import, under
``VARIATIONS_TIME_SECS``. ``DeliveryWorker`` has it run about the recipes whose translation has just landed, in the 30
seconds of ``REFERENCES_AFTER_DELIVERY_SECS``.

It writes one kind of row, a ``recipe_uses_suggested`` row for a line, and never changes one. The cook's answers
are in another table, which it does not read: the app shows no question where there is an answer.

Logs hold ids, counts and error names, never a message: that can hold a recipe's text.
"""
from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from recipeparser import decisions
from recipeparser.adapters import error_log
from recipeparser.adapters.suggestion_finder import to_ask
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, MODEL_ERRORS, Asking, Pass, Row, Settled
from recipeparser.config import VARIATIONS_TIMEOUT_SECS
from recipeparser.core.derived_id import derived_id
from recipeparser.core.place_references import askable_lines, judge_references, pick_reference, result_lines

log = logging.getLogger(__name__)


def insert_reference(sb: Any, user_id: str, recipe_id: str, line_text: str, target_id: str) -> bool:
    """Suggest that *line_text*, a line of *recipe_id* exactly as stored, means *target_id*; whether a row was added.

    False where the line already has a row: that row is left as it is. Both recipes must be the user's: the
    database does not check it. Raises the database's own error, as for a recipe deleted meanwhile.
    """
    row = {
        "id": derived_id(user_id, f"{recipe_id}\n{line_text}"),
        "user_id": user_id,
        "recipe_id": recipe_id,
        "line_text": line_text,
        "target_id": target_id,
    }
    added = (
        sb.table("recipe_uses_suggested")
        .upsert([row], on_conflict="id", ignore_duplicates=True)
        .execute()
        .data
    )
    return bool(added)


def _judge_and_link(asking: Asking, ten: Sequence[Row]) -> None:
    """Judge up to ten recipes in one request, then ask about the lines of each that names another's result.

    Each request is tried once; one that fails costs what it was about.
    """
    seconds = min(VARIATIONS_TIMEOUT_SECS, asking.left())
    if seconds <= 0:
        return
    try:
        judged = judge_references(asking.model, ten, timeout=seconds)
    except MODEL_ERRORS as exc:
        log.warning("%s: place references: %d recipe(s) could not be judged: %s", asking.job, len(ten),
                    decisions.error_name(exc))
        asking.put(Settled(len(ten), failed=len(ten)))
        return
    named = [recipe for recipe, (names_a_result, _) in zip(ten, judged) if names_a_result]
    asking.put(Settled(len(ten) - len(named)))
    for recipe in named:
        settled = _link_lines(asking, recipe)
        if settled is None:
            return
        asking.put(settled)


def _link_lines(asking: Asking, recipe: Row) -> Optional[Settled]:
    """Ask which lines of *recipe* mean a result and of which recipe, and put each finding as it is made.

    Returns what the recipe counts as, once: a yes, or failed where any of its questions did. None where the time
    ran out before its last line.
    """
    seconds = min(VARIATIONS_TIMEOUT_SECS, asking.left())
    if seconds <= 0:
        return None
    try:
        lines = result_lines(asking.model, recipe, askable_lines(recipe), timeout=seconds)
    except MODEL_ERRORS as exc:
        log.warning("%s: place references: the lines of recipe %s could not be asked about: %s", asking.job,
                    recipe["id"], decisions.error_name(exc))
        return Settled(1, failed=1)
    if not lines:
        return Settled(1, yes=1)
    try:
        others = asking.same_source.of(recipe["source_key"])
    except DATABASE_ERRORS as exc:
        log.warning("%s: place references: the recipes beside %s could not be read: %s", asking.job, recipe["id"],
                    error_log.error_name(exc))
        return Settled(1, failed=1)
    if others is None:
        return None
    failed = False
    for line, _ in lines:
        seconds = min(VARIATIONS_TIMEOUT_SECS, asking.left())
        if seconds <= 0:
            return None
        try:
            target_id, _ = pick_reference(asking.model, recipe, line, others, timeout=seconds)
        except MODEL_ERRORS as exc:
            log.warning("%s: place references: the recipe a line of %s means could not be asked for: %s", asking.job,
                        recipe["id"], decisions.error_name(exc))
            failed = True
            continue
        if target_id is not None:
            asking.put(Settled(0, found=(recipe["id"], line, target_id)))
    return Settled(1, failed=1) if failed else Settled(1, yes=1)


PLACE_REFERENCES = Pass(
    name="place references", step_yes="judged to use another recipe", to_ask=to_ask, ask_ten=_judge_and_link,
    insert=insert_reference, skip_untranslated=True,
)
