"""
recipeparser/adapters/variation_finder.py — the pass that suggests which recipes are variations.

A variation gives only what changes from another recipe of the same cook and source (core/variations.py
says what is asked). ``SuggestionFinder`` runs the pass after an import.

It writes one kind of row, a ``recipe_variations`` row in state ``suggested``, and only where the recipe has
none: a suggestion never replaces an answer.

Logs hold ids, counts and error names, never a message: that can hold a recipe's text.
"""
from __future__ import annotations

import logging
from typing import Any, Sequence

from recipeparser import decisions
from recipeparser.adapters import error_log
from recipeparser.adapters.suggestion_finder import to_ask
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, MODEL_ERRORS, Asking, Pass, Row, Settled
from recipeparser.config import VARIATIONS_TIMEOUT_SECS
from recipeparser.core.derived_id import derived_id
from recipeparser.core.variations import candidates, judge, pick

log = logging.getLogger(__name__)


def insert_suggestion(sb: Any, user_id: str, recipe_id: str, original_id: str) -> bool:
    """Suggest that *recipe_id* is a variation of *original_id*; whether a row was added.

    False where the recipe already has a row, whatever its state: that row is left as it is. Raises the
    database's own error, as for a recipe deleted meanwhile.
    """
    row = {
        "id": derived_id(user_id, recipe_id),
        "user_id": user_id,
        "recipe_id": recipe_id,
        "original_id": original_id,
        "state": "suggested",
    }
    added = (
        sb.table("recipe_variations")
        .upsert([row], on_conflict="user_id,recipe_id", ignore_duplicates=True)
        .execute()
        .data
    )
    return bool(added)


def _judge_and_pick(asking: Asking, ten: Sequence[Row]) -> None:
    """Judge up to ten recipes in one request, then ask of which recipe each variation is one.

    Each request is tried once; one that fails costs the recipes it was about.
    """
    seconds = min(VARIATIONS_TIMEOUT_SECS, asking.left())
    if seconds <= 0:
        return
    try:
        judged = judge(asking.model, ten, timeout=seconds)
    except MODEL_ERRORS as exc:
        log.warning("%s: variations: %d recipe(s) could not be judged: %s", asking.job, len(ten),
                    decisions.error_name(exc))
        asking.put(Settled(len(ten), failed=len(ten)))
        return
    variations = [recipe for recipe, (is_variation, _) in zip(ten, judged) if is_variation]
    asking.put(Settled(len(ten) - len(variations), yes=len(variations)))
    for recipe in variations:
        try:
            others = asking.same_source.of(recipe["source_key"])
        except DATABASE_ERRORS as exc:
            log.warning("%s: variations: the recipes beside %s could not be read: %s", asking.job, recipe["id"],
                        error_log.error_name(exc))
            asking.put(Settled(1, failed=1))
            continue
        if others is None:
            return
        offered = candidates(recipe, others)
        seconds = min(VARIATIONS_TIMEOUT_SECS, asking.left())
        if seconds <= 0:
            return
        try:
            original_id, _ = pick(asking.model, recipe, offered, others, timeout=seconds)
        except MODEL_ERRORS as exc:
            log.warning("%s: variations: the original of recipe %s could not be asked for: %s", asking.job,
                        recipe["id"], decisions.error_name(exc))
            asking.put(Settled(1, failed=1))
            continue
        asking.put(Settled(1, found=None if original_id is None else (recipe["id"], original_id)))


VARIATIONS = Pass(
    name="variations", step_yes="judged variations", to_ask=to_ask, ask_ten=_judge_and_pick, insert=insert_suggestion,
)
