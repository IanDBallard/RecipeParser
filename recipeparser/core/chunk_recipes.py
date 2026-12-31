"""
recipeparser/core/chunk_recipes.py — the one way to take the recipes from a chunk's text.

Picks the convention the figures are checked under, runs EXTRACT, says why each recipe was dropped, and leaves
out the ones the text only names. The pipeline calls it for each chunk; a read that needs the recipes before the
pipeline starts calls it too, and hands the result on as ``Chunk.carried``.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, NamedTuple, Optional

from recipeparser.core.headings import is_bold_heading
from recipeparser.core.language import ChunkLanguage, checking_convention
from recipeparser.core.models import Chunk
from recipeparser.core.placing import owned_recipes
from recipeparser.core.post_recipe import telling_words
from recipeparser.core.present_recipes import present_recipes
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_words import words_of
from recipeparser.core.stages.extract import extract
from recipeparser.exceptions import ExtractionParseError
from recipeparser.gemini import MODEL_FAILURES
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

    Jina can return a page with its Directions section empty, or its cookie notice alone (2026-12-30). So where a
    recipe came without a method, or none came, the page's own text (``Chunk.second_text``) is read too, and only
    what the text lacked is taken from it (``_with_methods``).
    """
    taken = _recipes_in(chunk.text, chunk, said, base_language, client=client, limiter=limiter)
    if chunk.second_text is None or (taken.recipes and all(map(_has_method, taken.recipes))):
        return taken
    logger.warning("A recipe without a method in the text of %s: reading the page's own.", chunk.source_url)
    try:
        stated = _recipes_in(chunk.second_text, chunk, said, base_language, client=client, limiter=limiter)
    except (*MODEL_FAILURES, ExtractionParseError, ValueError) as exc:  # a cancel or a spent quota gets out
        if not taken.recipes:
            raise
        logger.warning("The own text of %s could not be read (%s: %s).", chunk.source_url, type(exc).__name__, exc)
        return taken
    whole = [recipe for recipe in stated.recipes if _has_method(recipe)]
    if not taken.recipes:
        return ChunkRecipes(whole, stated.skipped, stated.found) if whole else taken
    return taken._replace(recipes=_with_methods(taken.recipes, whole, stated.found == 1))


def _has_method(recipe: RecipeExtraction) -> bool:
    return any(step.strip() and not is_bold_heading(step) for step in recipe.directions)


def _with_methods(
    recipes: List[RecipeExtraction], stated: List[RecipeExtraction], only_one: bool
) -> List[RecipeExtraction]:
    """``recipes``, each without a method given that of the stated recipe of its dish; each stated one is used once.

    The same dish has the same telling words in its name, so a variation never takes its base recipe's method.
    Where the text and the page have one recipe each, the same ingredients are enough. ``only_one`` says the page
    has one, those without a method counted: another dish of like ingredients must not stand in for it.
    """
    unused = list(stated)
    alone = only_one and len(recipes) == len(stated) == 1
    result: List[RecipeExtraction] = []
    for recipe in recipes:
        match = None
        if not _has_method(recipe):
            match = next((other for other in unused if _same_name(recipe, other)), None)
            if match is None and alone and _same_ingredients(recipe, stated[0]):
                match = stated[0]
        if match is not None:
            unused = [other for other in unused if other is not match]
            recipe = _completed(recipe, match)
        result.append(recipe)
    return result


def _completed(recipe: RecipeExtraction, stated: RecipeExtraction) -> RecipeExtraction:
    """``recipe`` with the stated method, and with the stated ingredients when the text lost some of them too."""
    found: Dict[str, List[str]] = {"directions": stated.directions}
    if len(_food_lines(stated)) > len(_food_lines(recipe)):
        found["ingredients"] = stated.ingredients
    return recipe.model_copy(update=found)


def _food_lines(recipe: RecipeExtraction) -> List[str]:
    return [line for line in recipe.ingredients if line.strip() and not is_bold_heading(line)]


def _same_name(recipe: RecipeExtraction, other: RecipeExtraction) -> bool:
    words = set(telling_words(recipe.name))
    return bool(words) and words == set(telling_words(other.name))


def _same_ingredients(recipe: RecipeExtraction, other: RecipeExtraction) -> bool:
    """Whether ``other``'s ingredients hold three quarters of the words of ``recipe``'s, or more."""
    words = words_of("\n".join(_food_lines(recipe)))
    return bool(words) and 4 * len(words & words_of("\n".join(other.ingredients))) >= 3 * len(words)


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
    recipes, rewritten, translated = extraction.recipes, extraction.rewritten, list(extraction.translated)
    if chunk.own is not None:  # one of the overlapping parts of a longer text: the others' recipes are theirs
        recipes, rewritten = owned_recipes(recipes, rewritten, chunk.text, chunk.own)
        # A translated title seldom stands in the text, and is then kept: a recipe in two parts can be named by both.
        _, translated = owned_recipes([], translated, chunk.text, chunk.own)
    skipped = [f"ingredient lines did not match the source: {title}" for title in rewritten]
    skipped += [f"it was translated instead of copied: {title}" for title in translated]
    found = len(recipes) + len(rewritten) + len(translated)
    # Another app's entry is the cook's own record, kept however little it holds; anywhere else a
    # title alone (a shared link's, a cross-reference's) is not a recipe (Cayenne F-951, #328).
    if not plain_text:
        recipes, missed = present_recipes(recipes, text)
        skipped += missed
    return ChunkRecipes(recipes, skipped, found)
