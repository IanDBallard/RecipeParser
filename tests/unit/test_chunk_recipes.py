"""chunk_recipes: the one way to take a chunk's recipes from its text. EXTRACT is faked throughout."""
from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple
from unittest.mock import patch

import httpx
import pytest
from google.genai.errors import APIError

from recipeparser.core.chunk_recipes import ChunkRecipes, chunk_recipes
from recipeparser.core.language import ChunkLanguage
from recipeparser.core.models import Chunk, InputType, StatedIngredients
from recipeparser.core.stages.extract import Extraction
from recipeparser.exceptions import DailyQuotaExhaustedError, ExtractionParseError, JobCancelledError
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


# --- The recipe a page states, when its text came without a method ---

_STATED = "# Lentil Soup\n\nIngredients\n\n- 200 g red lentils\n- 1 onion\n\nDirections\n\n1. Simmer until soft."


def _recipe(name: str, *ingredients: str, steps: Sequence[str] = ()) -> RecipeExtraction:
    return RecipeExtraction(name=name, ingredients=list(ingredients), directions=list(steps))


_NO_METHOD = _recipe("Lentil Soup", "200 g red lentils")
_STEW = _recipe("Lamb Stew", "1 kg lamb", "2 carrots", steps=["Brown the lamb.", "Stew it."])


def _read_with(stated: Optional[str], *answers: Any) -> Tuple[ChunkRecipes, List[str]]:
    """What is taken from a page stating ``stated``, and each text EXTRACT was given."""
    chunk = Chunk(text=_SOUP_TEXT, input_type=InputType.URL, second_text=stated)
    with patch("recipeparser.core.chunk_recipes.extract", side_effect=answers) as asked:
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    return taken, [call.kwargs["chunk_text"] for call in asked.call_args_list]


@pytest.mark.parametrize("name", ["Lentil Soup", "Easy Lentil Soup Recipe", "Gran's Red Dal"],
                         ids=["its name", "filler in its name", "another name, the same ingredients"])
@pytest.mark.parametrize("steps", [[], [" "], ["**For the soup**"]], ids=["no steps", "a blank step", "a heading"])
def test_a_recipe_without_a_method_is_given_the_one_the_page_states(name, steps):
    first = _recipe(name, "200 g red lentils", "1 onion", steps=steps)
    taken, texts = _read_with(_STATED, Extraction([first], []), Extraction([_soup()], []))
    assert texts == [_SOUP_TEXT, _STATED]
    assert taken == ChunkRecipes([first.model_copy(update={"directions": _soup().directions})], [], 1)


def test_all_else_the_text_gave_is_kept():
    first = _recipe("Lentil Soup", "**For the soup**", "200 g red lentils", "1 onion", "2 tbsp yogurt")
    first = first.model_copy(update={"notes": "Freezes well.", "servings": "4"})
    taken, _ = _read_with(_STATED, Extraction([first], []), Extraction([_soup()], []))
    assert taken.recipes == [first.model_copy(update={"directions": _soup().directions})]


def test_ingredients_lost_with_the_method_come_back_with_it():
    taken, _ = _read_with(_STATED, Extraction([_NO_METHOD], []), Extraction([_soup()], []))
    assert taken.recipes == [_soup()]


def test_a_variation_never_takes_the_method_of_the_dish_it_varies():
    vegan = _recipe("Vegan Pancakes", "2 cups flour", "1 cup oat milk", "1 tbsp flax")
    plain = _recipe("Pancakes", "2 cups flour", "1 cup milk", "2 eggs")
    whole = plain.model_copy(update={"directions": ["Whisk and fry."]})
    assert _read_with(_STATED, Extraction([vegan, plain], []), Extraction([whole], []))[0].recipes == [vegan, whole]
    assert _read_with(_STATED, Extraction([vegan], []), Extraction([whole], []))[0].recipes == [vegan]


def test_a_dish_whose_name_holds_a_whole_ones_gets_its_own_method():
    banana = _recipe("Banana Lentil Soup", "1 banana")
    whole = banana.model_copy(update={"directions": ["Mash it."]})
    taken, _ = _read_with(_STATED, Extraction([_soup(), banana], []), Extraction([_soup(), whole], []))
    assert taken.recipes == [_soup(), whole]


@pytest.mark.parametrize("first", [
    Extraction([], []), Extraction([_title_only("Lentil Soup")], []), Extraction([], ["Lentil Soup"]),
], ids=["no recipe", "a title alone", "dropped as rewritten"])
def test_a_page_whose_text_gave_nothing_gives_what_it_states(first):
    taken, texts = _read_with(_STATED, first, Extraction([_soup(), _STEW], []))
    assert texts == [_SOUP_TEXT, _STATED]
    assert taken == ChunkRecipes([_soup(), _STEW], [], 2)


@pytest.mark.parametrize("stated", [
    _STEW,
    _recipe("Lentil Soup Dumplings", "300 g flour", "2 eggs", steps=["Fold them."]),
    _recipe("Lentil Soup", "200 g red lentils", "1 onion"),
], ids=["another dish", "a like name, other ingredients", "no method either"])
def test_what_the_text_gave_stands_when_the_page_states_no_method_for_that_dish(stated):
    taken, _ = _read_with(_STATED, Extraction([_NO_METHOD], []), Extraction([stated], []))
    assert taken == ChunkRecipes([_NO_METHOD], [], 1)


def test_only_the_recipe_that_lost_its_method_changes():
    salad = _recipe("Side Salad", "1 lettuce")
    taken, _ = _read_with(
        _STATED, Extraction([_STEW, _NO_METHOD, salad], ["Pie"]), Extraction([_recipe("Lamb Stew", "x"), _soup()], []),
    )
    assert taken.recipes == [_STEW, _soup(), salad]
    assert (taken.found, taken.skipped) == (4, ["ingredient lines did not match the source: Pie"])


def test_one_stated_recipe_stands_in_for_one_of_the_texts_only():
    taken, _ = _read_with(_STATED, Extraction([_NO_METHOD, _NO_METHOD], []), Extraction([_soup()], []))
    assert taken.recipes == [_soup(), _NO_METHOD]


def test_a_recipe_the_text_gave_whole_is_never_given_twice():
    topping = _recipe("Lentil Soup Topping", "1 onion")
    taken, _ = _read_with(_STATED, Extraction([_soup(), topping], []), Extraction([_soup()], []))
    assert taken.recipes == [_soup(), topping]


def test_of_two_stated_dishes_that_fit_the_one_of_its_own_name_is_taken():
    red = _recipe("Red Lentil Soup", "200 g red lentils", "1 onion", steps=["Blend it."])
    taken, _ = _read_with(
        _STATED, Extraction([_recipe("Red Lentil Soup", "1 onion")], []), Extraction([_soup(), red], []),
    )
    assert taken.recipes == [red]


def test_a_like_dish_never_gives_its_method_when_the_page_has_the_dish_itself_without_one():
    fluffy = _recipe("Fluffy Pancakes", "2 cups flour", "1 cup milk", "2 eggs")
    banana = _recipe("Banana Pancakes", "2 cups flour", "1 cup milk", "2 eggs", "2 bananas", steps=["Mash them in."])
    taken, _ = _read_with(_STATED, Extraction([fluffy], []), Extraction([fluffy, banana], []))
    assert taken.recipes == [fluffy]


def test_a_page_whose_recipes_all_have_a_method_is_read_once():
    taken, texts = _read_with(_STATED, Extraction([_soup(), _STEW], []))
    assert texts == [_SOUP_TEXT]
    assert taken.recipes == [_soup(), _STEW]


def test_a_page_that_states_no_recipe_keeps_what_its_text_gave():
    taken, texts = _read_with(None, Extraction([_NO_METHOD], []))
    assert texts == [_SOUP_TEXT]
    assert taken.recipes == [_NO_METHOD]


@pytest.mark.parametrize("error", [
    ExtractionParseError("bad"), APIError(503, {"error": {"message": "busy"}}), httpx.ReadTimeout("slow"),
    ValueError("not JSON"),
], ids=["an unreadable reply", "a busy model", "a timeout", "an answer that is not JSON"])
def test_what_the_text_gave_stands_when_the_second_reading_fails(error, caplog):
    taken, _ = _read_with(_STATED, Extraction([_NO_METHOD], []), error)
    assert taken == ChunkRecipes([_NO_METHOD], [], 1)
    assert "could not be read" in caplog.text


@pytest.mark.parametrize("first, error", [
    (Extraction([_NO_METHOD], []), JobCancelledError("stop")),
    (Extraction([_NO_METHOD], []), DailyQuotaExhaustedError()),
    (Extraction([], []), ExtractionParseError("bad")),
], ids=["a cancel", "a spent quota", "nothing to fall back on"])
def test_a_failure_of_the_second_reading_gets_out(first, error):
    with pytest.raises(type(error)):
        _read_with(_STATED, first, error)


# --- The ingredients a page states, when its text came without some of them ---


def test_a_lost_ingredient_is_taken_from_the_page_without_another_reading():
    first = _soup().model_copy(update={"ingredients": ["200 g red lentils"]})
    stated = (StatedIngredients("Lentil Soup", ("200 g red lentils", "1 onion")),)
    text = "Lentil Soup\n200 g red lentils\nSimmer the lentils with the onion until soft."
    chunk = Chunk(text=text, input_type=InputType.URL, second_text=_STATED, stated_ingredients=stated)
    with patch("recipeparser.core.chunk_recipes.extract", return_value=Extraction([first], [])) as asked:
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    assert asked.call_count == 1
    assert taken == ChunkRecipes([_soup()], [], 1)


def test_a_dropped_recipe_counts_when_the_page_states_one_under_another_name():
    first = _soup().model_copy(update={"ingredients": ["200 g red lentils"]})
    stated = (StatedIngredients("Gran's Red Dal", ("200 g red lentils", "1 onion")),)
    text = "Lentil Soup\n200 g red lentils\nSimmer the lentils with the onion until soft."
    chunk = Chunk(text=text, input_type=InputType.URL, stated_ingredients=stated)
    with patch("recipeparser.core.chunk_recipes.extract", return_value=Extraction([first], ["Dal"])):
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    assert taken.recipes == [first]


@pytest.mark.parametrize("first", [Extraction([], []), Extraction([_NO_METHOD], [])], ids=["no recipe", "no method"])
def test_a_line_the_second_reading_left_out_is_not_added(first):
    """The page's own text holds every line it states, so extraction read this one and left it out: a tool."""
    stated = (StatedIngredients("Lentil Soup", ("200 g red lentils", "1 onion", "1 12-inch pan")),)
    chunk = Chunk(text="Lentil Soup\n200 g red lentils", input_type=InputType.URL, second_text=_STATED,
                  stated_ingredients=stated)
    with patch("recipeparser.core.chunk_recipes.extract", side_effect=[first, Extraction([_soup()], [])]):
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    assert taken.recipes == [_soup()]


def test_a_lost_ingredient_comes_back_when_the_second_reading_fails():
    stated = (StatedIngredients("Lentil Soup", ("200 g red lentils", "1 onion")),)
    chunk = Chunk(text="Lentil Soup\n200 g red lentils", input_type=InputType.URL, second_text=_STATED,
                  stated_ingredients=stated)
    with patch("recipeparser.core.chunk_recipes.extract", side_effect=[Extraction([_NO_METHOD], []), ValueError("x")]):
        taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    assert taken.recipes == [_recipe("Lentil Soup", "200 g red lentils", "1 onion")]
