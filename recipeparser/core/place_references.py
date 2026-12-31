"""
core.place_references: an ingredient line that means the result of another recipe, named by its place.

"2 cups of the preceding stuffing" names no recipe: it says where one stands in the book. The Decisions
API is asked three times: whether a recipe has such a line, which of its lines it is, and which recipe of
the same cook and the same source that line means. This module asks and writes nothing: what a
suggestion becomes is the caller's business.

The three wordings and the shape of their requests are those of the trial of 2026-12-31. The candidates
are chosen and shown as the variation finder's are, the title matching going by the line alone. Changing
a wording needs a new trial.
"""
from __future__ import annotations

import json
import unicodedata
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from recipeparser.core.derived_id import derived_id
from recipeparser.core.regen import raw_body_column
from recipeparser.core.variations import INPUT, candidates, judge, pick, recipe_json, yes_no

#: A longer line is not asked about: the table of suggestions keeps none.
MAX_LINE_CHARS = 2000

_NAMES_A_RESULT = (
    "Does an ingredient line of this recipe stand for something MADE BY ANOTHER RECIPE of the book, named by "
    "where that recipe stands or as the master recipe (\"the preceding risotto\", \"2 cups of the stuffing in "
    "the previous recipe\", \"brioche dough, master recipe\")? Answer no when the line only sends the cook to "
    "another recipe for a list of ingredients, a method, notes, a cut of meat or equipment, and when "
    "\"preceding\" means a step or a list of this recipe itself.\nRecipe: ")
_IS_THE_RESULT = (
    "Does this ingredient line of the recipe above mean the finished RESULT of ONE other recipe of the book, "
    "or of a part of it, named by where that recipe stands or as the master recipe: something the cook makes "
    "first by that other recipe and then uses here? Answer no for the raw ingredients to make another recipe, "
    "for its method, notes, lists or equipment, for a step of this recipe, for a choice among several recipes, "
    "and for an ordinary ingredient.\nIngredient line: ")
_WHICH_RECIPE = (
    "An ingredient line of this recipe means the result of another recipe from the same book, or of a part of "
    "it. Which one of these is that other recipe? Go by the food the line names, in whatever language the "
    "title is, and by where the recipe stands. The candidates are listed in the order they were imported, "
    "usually the book's own, and each says how many recipes before or after this one it comes: \"the "
    "preceding\" is usually the nearest one before that makes that food, and \"the master recipe\" is the "
    "complete one that opens the run. Choose none when no candidate makes that food.\n")


def _quoted(line: str) -> str:
    """The line as one JSON string, so its text cannot be taken for the question's."""
    return json.dumps(line, ensure_ascii=False)


def reference_id(user_id: str, recipe_id: str, line_text: str) -> str:
    """The ``id`` of the suggestion for a line of a recipe, exactly as stored. The table repeats the rule."""
    return derived_id(user_id, f"{recipe_id}\n{line_text}")


def askable_lines(recipe: Mapping[str, Any]) -> List[str]:
    """The ingredient lines a suggestion can be about, as stored: not blank, not too long, each once.

    Lines that differ only in how an accent is composed are one, the first: a suggestion's ``id`` is made
    from the composed form (``reference_id``).

    Raises ``TypeError`` for a column that is not a list (its message quotes the column: never log it).
    """
    lines: Dict[str, str] = {}
    for line in raw_body_column(recipe, "ingredient_lines"):
        if line.strip() and len(line) <= MAX_LINE_CHARS:
            lines.setdefault(unicodedata.normalize("NFC", line), line)
    return list(lines.values())


def judge_references(
    client: Any, recipes: Sequence[Mapping[str, Any]], *, timeout: float
) -> List[Tuple[bool, float]]:
    """Whether each recipe has a line that stands for another recipe's result, with the confidence, in order.

    Batched, bound and raising as ``variations.judge``.
    """
    return judge(client, recipes, timeout=timeout, question=_NAMES_A_RESULT, step="uses_judge")


def result_lines(
    client: Any, recipe: Mapping[str, Any], lines: Sequence[str], *, timeout: float
) -> List[Tuple[str, float]]:
    """The lines of *recipe*, among *lines*, that mean another recipe's result, with the confidence in each.

    *lines* are ``askable_lines(recipe)``'s, or some of them. One request for all of them, and none for no lines.
    Raises as ``variations.judge`` does.
    """
    if not lines:
        return []
    answers = yes_no(
        client,
        [_IS_THE_RESULT + _quoted(line) for line in lines],
        step="uses_lines",
        timeout=timeout,
        input=INPUT + "\nRecipe: " + recipe_json(recipe),
    )
    return [(line, confidence) for line, (yes, confidence) in zip(lines, answers) if yes]


def pick_reference(
    client: Any,
    recipe: Mapping[str, Any],
    line: str,
    same_source: Sequence[Mapping[str, Any]],
    *,
    timeout: float,
) -> Tuple[Optional[str], float]:
    """The id of the recipe whose result *line* of *recipe* means, or None, with the confidence in it.

    *same_source* and the errors are those of ``variations.candidates``. One request, and none when nothing
    can be offered: ``(None, 0.0)``.
    """
    # The line stands where a title would, with no directions or notes, so titles are matched to it alone.
    sought = {"id": recipe["id"], "created_at": recipe["created_at"], "title": line}
    return pick(
        client,
        recipe,
        candidates(sought, same_source),
        same_source,
        timeout=timeout,
        question=_WHICH_RECIPE + "Ingredient line: " + _quoted(line) + "\nRecipe: ",
        step="uses_recipe",
    )
