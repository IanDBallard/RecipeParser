"""chunk_recipes: the one way to take a chunk's recipes from its text. EXTRACT is faked throughout."""
from __future__ import annotations

from typing import List, Optional, Tuple
from unittest.mock import patch

import pytest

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


# --- The page's own Recipe, when its text came without a method ---

_STATED = "# Lentil Soup\n\nIngredients\n\n- 200 g red lentils\n- 1 onion\n\nDirections\n\n1. Simmer until soft."
_NO_METHOD = RecipeExtraction(name="Lentil Soup", ingredients=["200 g red lentils"], directions=[])


def _read_with(stated: Optional[str], *answers: Extraction) -> Tuple[ChunkRecipes, List[str]]:
    """What is taken from a page stating ``stated``, and each text EXTRACT was given."""
    chunk = Chunk(text=_SOUP_TEXT, input_type=InputType.URL, stated_recipe=stated)
    with patch("recipeparser.core.chunk_recipes.extract", side_effect=answers) as asked:
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    return taken, [call.kwargs["chunk_text"] for call in asked.call_args_list]


@pytest.mark.parametrize("first", [
    Extraction([_NO_METHOD], []),
    Extraction([RecipeExtraction(name="Lentil Soup", ingredients=["1 onion"], directions=[" "])], []),
    Extraction([_title_only("Lentil Soup")], []),
    Extraction([], []),
    Extraction([], ["Lentil Soup"]),
], ids=["no steps", "a blank step", "a title alone", "no recipe", "dropped as rewritten"])
def test_a_page_whose_text_has_no_method_is_read_from_the_recipe_it_states(first):
    taken, texts = _read_with(_STATED, first, Extraction([_soup()], []))
    assert texts == [_SOUP_TEXT, _STATED]
    assert taken == ChunkRecipes([_soup()], [], 1)


def test_a_page_whose_text_holds_a_method_is_read_once():
    taken, texts = _read_with(_STATED, Extraction([_NO_METHOD, _soup()], []))
    assert texts == [_SOUP_TEXT]
    assert taken.recipes == [_NO_METHOD, _soup()]


def test_a_page_that_states_no_recipe_keeps_what_its_text_gave():
    taken, texts = _read_with(None, Extraction([_NO_METHOD], []))
    assert texts == [_SOUP_TEXT]
    assert taken.recipes == [_NO_METHOD]


def test_what_the_text_gave_stands_when_the_stated_recipe_gives_no_method_either():
    taken, texts = _read_with(_STATED, Extraction([_NO_METHOD], []), Extraction([], ["Lentil Soup"]))
    assert texts == [_SOUP_TEXT, _STATED]
    assert taken == ChunkRecipes([_NO_METHOD], [], 1)
