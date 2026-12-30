"""
recipeparser/core/chunk_recipes.py — the one way to take the recipes from a chunk's text.

Picks the convention the figures are checked under, runs EXTRACT, says why each recipe was dropped, and leaves
out the ones the text only names. The pipeline calls it for each chunk; a read that needs the recipes before the
pipeline starts calls it too, and hands the result on as ``Chunk.carried``.
"""
from __future__ import annotations

from typing import Any, List, NamedTuple, Optional

from recipeparser.core.language import ChunkLanguage, checking_convention
from recipeparser.core.models import Chunk
from recipeparser.core.present_recipes import present_recipes
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.stages.extract import extract
from recipeparser.models import RecipeExtraction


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
    """
    plain_text = chunk.input_type.plain_text
    # extract() takes its own slot before each Gemini call it makes (up to three: the baker's
    # table, the extraction, the number-guard retry), so none is taken for it here (F-012).
    extraction = extract(
        chunk_text=chunk.text,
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
        recipes, missed = present_recipes(recipes, chunk.text)
        skipped += missed
    return ChunkRecipes(recipes, skipped, found)
