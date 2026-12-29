"""
recipeparser/core/present_recipes.py — which of a chunk's extracted recipes the text really holds.

The model sometimes answers with a recipe the text gives only the name of: a shared link's title (Cayenne F-951), or
a cross-reference to another page of a book (#328). It also writes a step of its own where the text gives none
("The text provided does not contain ... instructions.", 2026-12-29). Pure: no I/O.
"""
from __future__ import annotations

import logging
import re
from typing import List, Sequence, Tuple

from recipeparser.core.recipe_words import word_runs, words_in, words_of
from recipeparser.models import RecipeExtraction

log = logging.getLogger(__name__)

#: Long enough that a sentence of the model's own shares few runs with a book, short enough that a copied step
#: with a word or two tidied shares most of them.
_RUN_WORDS = 3

#: The model's own remark that a text gives no method: what is missing, a negation, and where it is missing from,
#: in either order. The model writes it in English whatever the recipe's language.
_NO_STEPS = re.compile(
    r"^(?=.*\b(?:instructions?|directions?|steps?|method|recipe)\b)"
    r"(?=.*\b(?:no|not|without|lacks?|missing)\b)"
    r"(?=.*\b(?:text|source|provided|given|stated|specified|available|included)\b)",
    re.IGNORECASE | re.DOTALL,
)


def present_recipes(
    recipes: Sequence[RecipeExtraction], source_text: str
) -> Tuple[List[RecipeExtraction], List[str]]:
    """The recipes ``source_text`` holds, without steps it does not give, and a reason naming each one left out."""
    kept: List[RecipeExtraction] = []
    missed: List[str] = []
    for recipe in recipes:
        named_only = _is_named_only(recipe, source_text)
        if _says_no_steps(recipe, source_text):
            log.info("The text gives no steps for %r; dropped %d.", recipe.name, len(recipe.directions))
            recipe = recipe.model_copy(update={"directions": []})
        if not _has_content(recipe):
            missed.append(f"no ingredients or steps were found: {recipe.name}")
        elif named_only:
            missed.append(f"the text only names it: {recipe.name}")
        else:
            kept.append(recipe)
    return kept, missed


def _has_content(recipe: RecipeExtraction) -> bool:
    """Whether an extracted recipe has any ingredient or step that is not blank."""
    return any(line.strip() for line in [*recipe.ingredients, *recipe.directions])


def _says_no_steps(recipe: RecipeExtraction, source_text: str) -> bool:
    """
    Whether every step only says that the text has no steps, in words the text does not hold.

    Judged by what the sentence says, not by how little it shares with the text: a terse caption's real steps,
    tidied, can share no run of words with it, and losing them costs the cook more than a line of the model's.
    """
    steps = [step for step in recipe.directions if step.strip()]
    source = f" {' '.join(words_in(source_text))} "
    return bool(steps) and all(
        _NO_STEPS.search(step) and f" {' '.join(words_in(step))} " not in source for step in steps
    )


def _is_named_only(recipe: RecipeExtraction, source_text: str) -> bool:
    """
    Whether ``recipe`` is a placeholder for one ``source_text`` only names: its ingredients are words of its title,
    with no amount, and none of its steps is the text's. Either alone can be a real recipe's. A step is the text's
    when half of its three-word runs stand there.
    """
    lines = [line for line in recipe.ingredients if line.strip()]
    if not lines or any(c.isnumeric() for line in lines for c in line):
        return False
    if not words_of(" ".join(lines)) <= words_of(recipe.name):
        return False
    source = word_runs(source_text, _RUN_WORDS)
    steps = [word_runs(step, _RUN_WORDS) for step in recipe.directions]
    return not any(runs and 2 * len(runs & source) >= len(runs) for runs in steps)
