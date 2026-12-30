"""chunk_recipes: the one way to take a chunk's recipes from its text. EXTRACT is faked throughout."""
from __future__ import annotations

from typing import List
from unittest.mock import patch

from recipeparser.core.chunk_recipes import ChunkRecipes, chunk_recipes
from recipeparser.core.language import ChunkLanguage
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.stages.extract import Extraction
from recipeparser.models import RecipeExtraction

_SOUP_TEXT = "Lentil Soup\n200 g red lentils\n1 onion\nSimmer the lentils with the onion until soft."


def _soup() -> RecipeExtraction:
    return RecipeExtraction(
        name="Lentil Soup", ingredients=["200 g red lentils", "1 onion"],
        directions=["Simmer the lentils with the onion until soft."],
    )


def _title_only(name: str) -> RecipeExtraction:
    return RecipeExtraction(name=name, ingredients=[], directions=[])


def _taken(extraction: Extraction, input_type: InputType = InputType.URL) -> ChunkRecipes:
    chunk = Chunk(text=_SOUP_TEXT, input_type=input_type)
    with patch("recipeparser.core.chunk_recipes.extract", return_value=extraction):
        return chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)


def _names(taken: ChunkRecipes) -> List[str]:
    return [recipe.name for recipe in taken.recipes]


def test_found_counts_the_dropped_recipes_and_each_has_a_reason():
    taken = _taken(Extraction([_soup()], ["Rewritten Pie"], ("Tarte",)))
    assert _names(taken) == ["Lentil Soup"]
    assert taken.found == 3
    assert taken.skipped == [
        "ingredient lines did not match the source: Rewritten Pie",
        "it was translated instead of copied: Tarte",
    ]


def test_a_recipe_that_is_only_a_title_is_dropped_and_still_counted():
    taken = _taken(Extraction([_title_only("Flatbread"), _soup()], []))
    assert _names(taken) == ["Lentil Soup"]
    assert taken.found == 2
    assert taken.skipped == ["no ingredients or steps were found: Flatbread"]


def test_another_apps_entry_keeps_a_recipe_that_is_only_a_title():
    taken = _taken(Extraction([_title_only("Gran's Pie")], []), InputType.PAPRIKA_LEGACY)
    assert _names(taken) == ["Gran's Pie"]
    assert (taken.found, taken.skipped) == (1, [])
