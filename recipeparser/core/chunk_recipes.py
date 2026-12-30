"""
recipeparser/core/chunk_recipes.py — the one way to take the recipes from a chunk's text.

Picks the convention the figures are checked under, runs EXTRACT, says why each recipe was dropped, and leaves
out the ones the text only names. The pipeline calls it for each chunk; a read that needs the recipes before the
pipeline starts calls it too, and hands the result on as ``Chunk.carried``.
"""
from __future__ import annotations

import logging
from typing import Any, List, NamedTuple, Optional

from recipeparser.core.language import ChunkLanguage, checking_convention
from recipeparser.core.models import Chunk
from recipeparser.core.present_recipes import present_recipes
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.stages.extract import extract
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

    A page whose text gave no recipe with a method is read again from the recipe it states for itself, if
    that gives one: Jina returned a page with an empty Directions section (2026-12-30), and it was imported
    without its steps.
    """
    taken = _recipes_in(chunk.text, chunk, said, base_language, client=client, limiter=limiter)
    if chunk.stated_recipe is None or _has_method(taken):
        return taken
    logger.warning("No method in the text of %s: reading the recipe the page states.", chunk.source_url)
    stated = _recipes_in(chunk.stated_recipe, chunk, said, base_language, client=client, limiter=limiter)
    if _has_method(stated):
        return stated
    logger.warning("The recipe stated by %s gave no method either: its text's result stands.", chunk.source_url)
    return taken


def _has_method(taken: ChunkRecipes) -> bool:
    return any(step.strip() for recipe in taken.recipes for step in recipe.directions)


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
