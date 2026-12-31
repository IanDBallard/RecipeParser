"""with_lost_ingredients: a recipe gets back the ingredient lines its page states and the page reader dropped."""
from __future__ import annotations

from typing import List, Sequence

import pytest

from recipeparser.core.lost_ingredients import with_lost_ingredients
from recipeparser.core.models import StatedIngredients
from recipeparser.models import RecipeExtraction

PUDDING = ["1 cup large tapioca pearls (160 grams)", "8 cups water", "1 cup whole milk", "1/4 tsp salt",
           "1/2 cup sugar", "1 egg yolk", "1 Tbsp cornstarch + 1 Tbsp water"]


def _recipe(lines: Sequence[str], name: str = "Tapioca Pudding") -> RecipeExtraction:
    return RecipeExtraction(name=name, ingredients=list(lines), directions=["Cook it."])


def _after(lines: Sequence[str], stated: Sequence[str]) -> List[str]:
    [recipe] = with_lost_ingredients([_recipe(lines)], [StatedIngredients("Tapioca Pudding", tuple(stated))])
    return recipe.ingredients


def test_a_sub_list_the_reader_dropped_comes_back_above_the_heading_that_follows_it():
    rest = ["**For the pudding**", *PUDDING[2:]]
    assert _after(rest, PUDDING) == [*PUDDING[:2], *rest]


@pytest.mark.parametrize("at", range(len(PUDDING)))
def test_one_lost_line_comes_back_in_its_own_place(at):
    assert _after(PUDDING[:at] + PUDDING[at + 1:], PUDDING) == PUDDING


def test_a_list_that_lost_nothing_is_the_same_recipe():
    recipe = _recipe(PUDDING)
    [after] = with_lost_ingredients([recipe], [StatedIngredients("Tapioca Pudding", tuple(PUDDING))])
    assert after is recipe


@pytest.mark.parametrize("lines, stated", [
    (["200 g lentils", "Salt & pepper", "1 onion"],
     ["200 g lentils", "Kosher salt", "Freshly ground black pepper", "1 onion"]),
    (["200 g lentils", "1 tsp each cumin and paprika"], ["200 g lentils", "1 tsp cumin", "1 tsp paprika"]),
    (["200 g lentils", "1 large onion, diced"], ["200 g lentils", "1 onion", "For the topping:"]),
    (["120 g flour", "240 ml milk", "2 eggs"],
     ["120 g flour", "240 ml milk", "2 eggs", "1 cup flour", "1 cup milk", "2 eggs"]),
    (["2 tomatoes", "1 potato"], ["2 tomato", "1 potatoes", "1 tomato"]),
    (["200 g lentils", "1 onion"], ["200 g lentils", "1 onion", "  ", "***"]),
], ids=["one line holds two", "one amount for two", "a heading", "both measures stated", "plurals", "empty lines"])
def test_a_line_the_recipe_already_has_in_other_words_is_not_added(lines, stated):
    assert _after(lines, stated) == lines


def test_the_tools_a_page_states_among_its_ingredients_are_not_added():
    tools = ["Equipment", "Mixer", "Digital scale", "10 inch banneton", "Whisk"]
    assert _after(PUDDING, [*PUDDING, *tools]) == PUDDING


def test_a_food_used_twice_comes_back_when_one_use_was_lost():
    tart = ["200 g flour", "1 tbsp caster sugar", "90 g butter", "3 plums", "120 g caster sugar", "2 eggs"]
    assert _after([line for line in tart if line != "120 g caster sugar"], tart) == tart


def test_one_line_that_holds_both_amounts_of_a_food_is_enough():
    lines = ["200 g flour", "90 g butter", "3 plums", "1 tbsp plus 120 g sugar, divided"]
    assert _after(lines, [*lines[:3], "1 tbsp sugar", "120 g sugar"]) == lines


def test_the_page_stating_less_changes_nothing():
    assert _after(PUDDING, PUDDING[:4]) == PUDDING


@pytest.mark.parametrize("stated", [
    StatedIngredients("Tapioca Pudding", ("1 kg lamb", "2 carrots", "1 onion", "1 leek", "3 cups stock", "1 bay leaf")),
    StatedIngredients("Lamb Stew", ("1 kg lamb", "2 carrots", "1 onion", "1 leek", "3 cups stock", "1 bay leaf")),
], ids=["its name, another list", "another dish"])
def test_a_list_that_is_not_this_recipes_adds_nothing(stated):
    recipe = _recipe(PUDDING[2:])
    assert with_lost_ingredients([recipe], [stated]) == [recipe]


def test_the_one_recipe_of_a_page_may_go_by_another_name():
    stated = StatedIngredients("How to Cook Pearls", tuple(PUDDING))
    [after] = with_lost_ingredients([_recipe(PUDDING[1:])], [stated])
    assert after.ingredients == PUDDING


def test_of_several_recipes_each_is_only_given_its_own():
    plain = ["2 cups flour", "1 cup milk", "2 eggs", "1 tsp salt"]
    banana = [*plain, "2 bananas"]
    stated = [StatedIngredients("Pancakes", tuple(plain)), StatedIngredients("Banana Pancakes", tuple(banana))]
    given = [_recipe(plain, "Pancakes"), _recipe(banana[1:], "Banana Pancakes"), _recipe(plain, "Fluffy Pancakes")]
    after = with_lost_ingredients(given, stated)
    assert [r.ingredients for r in after] == [plain, banana, plain]


def test_a_name_the_page_gives_two_lists_settles_nothing():
    stated = [StatedIngredients("Tapioca Pudding", tuple(PUDDING)),
              StatedIngredients("Tapioca Pudding", tuple([*PUDDING, "1 mango"]))]
    recipe = _recipe(PUDDING[1:])
    assert with_lost_ingredients([recipe], stated) == [recipe]


def test_a_like_dish_under_another_name_gives_nothing_when_the_page_held_more_than_one():
    recipe = _recipe(PUDDING[1:])
    stated = StatedIngredients("Mango Pearls", tuple(PUDDING))
    assert with_lost_ingredients([recipe], [stated], only_one=False) == [recipe]


def test_a_list_too_long_to_be_a_recipes_is_left_alone():
    recipe = _recipe(PUDDING[1:])
    stated = StatedIngredients("Tapioca Pudding", tuple([*PUDDING, *(f"{n} g food{n}" for n in range(300))]))
    assert with_lost_ingredients([recipe], [stated]) == [recipe]


def test_what_was_added_is_logged(caplog):
    with caplog.at_level("WARNING"):
        _after(PUDDING[2:], PUDDING)
    assert "2 ingredient" in caplog.text
