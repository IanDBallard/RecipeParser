"""
recipeparser/core/chunk_recipes.py — the one way to take the recipes from a chunk's text.

Picks the convention the figures are checked under, runs EXTRACT, says why each recipe was dropped, and leaves
out the ones the text only names. The pipeline calls it for each chunk; a read that needs the recipes before the
pipeline starts calls it too, and hands the result on as ``Chunk.carried``.
"""
from __future__ import annotations

import logging
from typing import Any, List, NamedTuple, Optional

from recipeparser.core.headings import is_bold_heading
from recipeparser.core.language import ChunkLanguage, checking_convention
from recipeparser.core.models import Chunk
from recipeparser.core.post_recipe import is_same_dish, telling_words
from recipeparser.core.present_recipes import present_recipes
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_words import words_of
from recipeparser.core.stages.extract import extract
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import RecipeExtraction

logger = logging.getLogger(__name__)


class ChunkRecipes(NamedTuple):
    """The recipes taken from one chunk's text."""

    recipes: List[RecipeExtraction]  # kept, in the text's order
    skipped: List[str]               # a reason for each one dropped
    found: int                       # how many the text held, dropped ones included


def chunk_recipes(
    chunk: Chunk,
    said: ChunkLanguage,
    base_language: str,
    *,
    client: Any,
    limiter: Optional[GlobalRateLimiter],
) -> ChunkRecipes:
    """
    Take the recipes ``chunk``'s text holds. ``said`` is the chunk's settled language (``chunk_language``);
    an ``und`` chunk's figures are read under ``base_language``. Raises what ``extract`` raises.

    Jina can return a page with its Directions section empty (2026-12-30). So where a recipe came without a
    method, or none came, the recipe the page states for itself is read too, and only what the text lacked is
    taken from it.
    """
    taken = _recipes_in(chunk.text, chunk, said, base_language, client=client, limiter=limiter)
    if chunk.stated_recipe is None or (taken.recipes and all(map(_has_method, taken.recipes))):
        return taken
    logger.warning("A recipe without a method in the text of %s: reading what the page states.", chunk.source_url)
    try:
        stated = _recipes_in(chunk.stated_recipe, chunk, said, base_language, client=client, limiter=limiter)
    except (JobCancelledError, DailyQuotaExhaustedError):
        raise
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the text's recipes stand, logged; raised when there are none
        if not taken.recipes:
            raise
        logger.warning("What %s states could not be read (%s: %s).", chunk.source_url, type(exc).__name__, exc)
        return taken
    whole = [recipe for recipe in stated.recipes if _has_method(recipe)]
    if not taken.recipes:
        return ChunkRecipes(whole, stated.skipped, stated.found) if whole else taken
    return taken._replace(recipes=_with_methods(taken.recipes, whole))


def _has_method(recipe: RecipeExtraction) -> bool:
    return any(step.strip() and not is_bold_heading(step) for step in recipe.directions)


def _with_methods(recipes: List[RecipeExtraction], stated: List[RecipeExtraction]) -> List[RecipeExtraction]:
    """``recipes``, each without a method replaced by the stated one of its dish. A stated one is used once, and
    never when the text gave that dish whole."""
    given = [recipe for recipe in recipes if _has_method(recipe)]
    unused = [recipe for recipe in stated if not any(_one_dish(recipe, whole) for whole in given)]
    result: List[RecipeExtraction] = []
    for recipe in recipes:
        matches = [] if _has_method(recipe) else [other for other in unused if _one_dish(recipe, other)]
        if matches:
            words = set(telling_words(recipe.name))
            recipe = max(matches, key=lambda other: set(telling_words(other.name)) == words)
            unused = [other for other in unused if other is not recipe]
        result.append(recipe)
    return result


def _one_dish(recipe: RecipeExtraction, other: RecipeExtraction) -> bool:
    """Whether one's name holds the other's, and ``other``'s ingredients hold half of ``recipe``'s words or more."""
    if not (is_same_dish(recipe.name, other.name) or is_same_dish(other.name, recipe.name)):
        return False
    words = words_of("\n".join(recipe.ingredients))
    return bool(words) and 2 * len(words & words_of("\n".join(other.ingredients))) >= len(words)


def _recipes_in(
    text: str,
    chunk: Chunk,
    said: ChunkLanguage,
    base_language: str,
    *,
    client: Any,
    limiter: Optional[GlobalRateLimiter],
) -> ChunkRecipes:
    plain_text = chunk.input_type.plain_text
    # extract() takes its own slot before each Gemini call it makes (up to three: the baker's
    # table, the extraction, the number-guard retry), so none is taken for it here (F-012).
    extraction = extract(
        chunk_text=text,
        client=client,
        conv=checking_convention(said, base_language),
        plain_text_mode=plain_text,
        limiter=limiter,
    )
    skipped = [f"ingredient lines did not match the source: {title}" for title in extraction.rewritten]
    skipped += [f"it was translated instead of copied: {title}" for title in extraction.translated]
    recipes = extraction.recipes
    found = len(extraction.recipes) + len(extraction.rewritten) + len(extraction.translated)
    # Another app's entry is the cook's own record, kept however little it holds; anywhere else a
    # title alone (a shared link's, a cross-reference's) is not a recipe (Cayenne F-951, #328).
    if not plain_text:
        recipes, missed = present_recipes(recipes, text)
        skipped += missed
    return ChunkRecipes(recipes, skipped, found)
