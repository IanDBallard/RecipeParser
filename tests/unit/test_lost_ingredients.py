"""with_lost_ingredients: a recipe gets back the ingredient lines its page states and the page reader dropped."""
from __future__ import annotations

from typing import List, Optional, Sequence
from unittest.mock import patch

import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.lost_ingredients import with_lost_ingredients
from recipeparser.core.models import StatedIngredients
from recipeparser.models import RecipeExtraction

PUDDING = ["1 cup large tapioca pearls (160 grams)", "8 cups water", "1 cup whole milk", "1/4 tsp salt",
           "1/2 cup sugar", "1 egg yolk", "1 Tbsp cornstarch + 1 Tbsp water"]


def _recipe(lines: Sequence[str], name: str = "Tapioca Pudding") -> RecipeExtraction:
    return RecipeExtraction(name=name, ingredients=list(lines), directions=["Cook it."])


def _given(
    recipes: Sequence[RecipeExtraction], stated: Sequence[StatedIngredients], text: Optional[str] = None,
    only_one: bool = True,
) -> List[RecipeExtraction]:
    """What the recipes get back when the reader gave ``text``: their own lines, unless it is said."""
    if text is None:
        text = "\n".join(line for recipe in recipes for line in recipe.ingredients)
    return with_lost_ingredients(recipes, stated, text, Convention("en", None), only_one=only_one)


def _after(lines: Sequence[str], stated: Sequence[str], text: Optional[str] = None) -> List[str]:
    [recipe] = _given([_recipe(lines)], [StatedIngredients("Tapioca Pudding", tuple(stated))], text)
    return recipe.ingredients


@pytest.mark.parametrize("heading", ["**For the pudding**", "Pudding"])
def test_a_sub_list_the_reader_dropped_comes_back_above_the_heading_that_follows_it(heading):
    rest = [heading, *PUDDING[2:]]
    assert _after(rest, PUDDING) == [*PUDDING[:2], *rest]


@pytest.mark.parametrize("at", range(len(PUDDING)))
def test_one_lost_line_comes_back_in_its_own_place(at):
    assert _after(PUDDING[:at] + PUDDING[at + 1:], PUDDING) == PUDDING


def test_a_list_that_lost_nothing_is_the_same_recipe():
    recipe = _recipe(PUDDING)
    [after] = _given([recipe], [StatedIngredients("Tapioca Pudding", tuple(PUDDING))])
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
    (["120 g flour", "240 ml milk", "2 eggs", "1 tsp salt"],
     ["120 g flour", "240 ml milk", "2 eggs", "1 tsp salt", "1 cup flour", "1 cup milk", "2 eggs", "1 tsp salt"]),
    (["1 lb chicken", "2 peppers", "3 tbsp olive oil, divided"],
     ["1 tbsp olive oil", "1 lb chicken", "2 peppers", "2 tbsp olive oil"]),
    (["90 g butter", "3 plums", "2 eggs, separated"], ["90 g butter", "3 plums", "2 egg yolks", "2 egg whites"]),
    (["90 g butter", "3 plums", "1 lemon, zested and juiced"],
     ["90 g butter", "3 plums", "1 tsp lemon zest", "2 tbsp lemon juice"]),
    (["400 g chicken", "1 onion", "4 scallions"], ["400 g chicken", "1 onion", "4 green onions"]),
    (["400 g Mehl", "1 Ei", "4 Tomaten"], ["400 g Mehl", "1 Ei", "4 Tomate(n)"]),
    (["90 g butter", "3 plums", "1 1/2 cups sugar, plus 2 tbsp for sprinkling"],
     ["90 g butter", "3 plums", "1½ cups sugar", "2 tbsp sugar, for sprinkling"]),
    (["90 g butter", "3 plums", "1 1/2 cups plus 1 tbsp sugar"],
     ["90 g butter", "3 plums", "1 tbsp sugar", "1.5 cups sugar"]),
    (["200 g lentils", "1 onion", "Salt and pepper"],
     ["200 g lentils", "1 onion", "1 tsp salt", "1/2 tsp black pepper"]),
    (["200 g lentils", "1 onion", "Water"], ["200 g lentils", "1 onion", "1 cup water", "3 cups water"]),
    (["200 g lentils", "1 onion", "Zest and juice of 1 lemon"],
     ["200 g lentils", "1 onion", "1 tsp lemon zest", "2 tbsp lemon juice"]),
], ids=["one line holds two", "one amount for two", "a heading", "both measures stated", "plurals", "empty lines",
        "the whole list again in the other measure", "a total and its portions", "a whole egg and its parts",
        "a whole lemon and its parts", "another word for it", "a plural that is not English",
        "a fraction written as one sign", "a fraction written as a decimal",
        "one line without an amount for two foods", "a food without an amount", "one figure of two units"])
def test_a_line_the_recipe_already_has_in_other_words_is_not_added(lines, stated):
    assert _after(lines, stated) == lines


@pytest.mark.parametrize("line", [
    "1 9-inch springform pan", "12 cupcake liners", "For the sauce (makes 2 cups)", "or 2 tbsp coconut aminos",
])
@pytest.mark.parametrize("mark", ["{}", "*   {}", "| {} |", "- [ ] **{}**", "split", "split in three"])
def test_a_stated_line_that_the_text_held_was_not_lost(line, mark):
    """Extraction read it and left it out: a tool, a heading, a note, or another recipe's line."""
    parts = {"split": 1, "split in three": 2}
    written = "\n\n".join(line.split(" ", parts[mark])) if mark in parts else mark.format(line)
    text = "\n".join([*PUDDING, written])
    assert _after(PUDDING, [*PUDDING, line], text) == PUDDING


def test_a_line_whose_food_is_a_link_was_not_lost():
    text = "\n".join([*PUDDING, "*   12[cupcake liners](https://example.com/liners)"])
    assert _after(PUDDING, [*PUDDING, "12 cupcake liners"], text) == PUDDING
    text = "\n".join([*PUDDING, "*   1 pack[cupcake liners](https://example.com/liners)"])
    assert _after(PUDDING, [*PUDDING, "1 pack cupcake liners"], text) == PUDDING


def test_a_part_kept_as_a_recipe_of_its_own_is_not_added_to_the_dish():
    cake, frosting = ["2 cups flour", "2 cups sugar", "2 eggs", "1 cup milk"], ["1 cup butter", "5 cups icing sugar"]
    recipes = [_recipe(cake, "Chocolate Cake"), _recipe(frosting, "Buttercream")]
    stated = [StatedIngredients("Chocolate Cake", tuple(cake + frosting))]
    assert _given(recipes, stated, only_one=False) == recipes
    us = StatedIngredients("Chocolate Cake", (*cake, "2 sticks butter", "600 g icing sugar"))
    assert _given(recipes, [us], only_one=False) == recipes


def test_a_lost_line_that_a_step_repeats_is_still_lost():
    text = "\n".join([*PUDDING[2:], "Bring 8 cups of water to a rolling boil, then add 1 cup of the large tapioca "
                     "pearls and stir gently until they float; cover the pan and leave them for twenty minutes."])
    assert _after(PUDDING[2:], PUDDING, text) == PUDDING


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
    assert _given([recipe], [stated]) == [recipe]


def test_the_one_recipe_of_a_page_may_go_by_another_name():
    stated = StatedIngredients("How to Cook Pearls", tuple(PUDDING))
    [after] = _given([_recipe(PUDDING[1:])], [stated])
    assert after.ingredients == PUDDING


def test_of_several_recipes_each_is_only_given_its_own():
    plain = ["2 cups flour", "1 cup milk", "2 eggs", "1 tsp salt"]
    banana = [*plain, "2 bananas"]
    stated = [StatedIngredients("Pancakes", tuple(plain)), StatedIngredients("Banana Pancakes", tuple(banana))]
    given = [_recipe(plain, "Pancakes"), _recipe(plain, "Banana Pancakes"), _recipe(plain, "Fluffy Pancakes")]
    after = _given(given, stated)
    assert [r.ingredients for r in after] == [plain, banana, plain]


def test_a_name_the_page_gives_two_lists_settles_nothing():
    stated = [StatedIngredients("Tapioca Pudding", tuple(PUDDING)),
              StatedIngredients("Tapioca Pudding", tuple([*PUDDING, "1 mango"]))]
    recipe = _recipe(PUDDING[1:])
    assert _given([recipe], stated) == [recipe]


def test_a_like_dish_under_another_name_gives_nothing_when_the_page_held_more_than_one():
    recipe = _recipe(PUDDING[1:])
    stated = StatedIngredients("Mango Pearls", tuple(PUDDING))
    assert _given([recipe], [stated], only_one=False) == [recipe]


def test_a_list_too_long_to_be_a_recipes_is_left_alone():
    recipe = _recipe(PUDDING[1:])
    stated = StatedIngredients("Tapioca Pudding", tuple([*PUDDING, *(f"{n} g food{n}" for n in range(300))]))
    assert _given([recipe], [stated]) == [recipe]


def test_lines_too_long_to_be_a_recipes_are_left_alone():
    recipe = _recipe(PUDDING[1:])
    stated = StatedIngredients("Tapioca Pudding", (*PUDDING, "sugar " * 5000))
    assert _given([recipe], [stated]) == [recipe]


def test_what_was_added_is_logged(caplog):
    with caplog.at_level("WARNING"):
        _after(PUDDING[2:], PUDDING)
    assert "2 ingredient" in caplog.text


SOUP = ["200 g red lentils", "2 onions", "1 tsp salt"]


@pytest.mark.parametrize("bare, stated", [
    ("coconut milk", "400 ml coconut milk"), ("Butter", "50 g butter"), ("water", "8 cups water"),
    ("fresh coriander", "1 bunch fresh coriander, chopped"), ("tomatoes", "3 tomatoes"),
])
def test_a_food_that_came_without_its_amount_is_given_the_line_the_page_states(bare, stated):
    assert _after([*SOUP, bare], [*SOUP, stated]) == [*SOUP, stated]
    assert _after([bare, *SOUP], [*SOUP, stated]) == [stated, *SOUP]


@pytest.mark.parametrize("lines, stated", [
    ([*SOUP, "water"], [*SOUP, "1 cup water", "3 cups water"]),
    ([*SOUP, "water"], [*SOUP, "water"]),
    ([*SOUP, "2 cups stock", "stock"], [*SOUP, "2 cups stock"]),
    ([*SOUP, "cooked rice"], [*SOUP, "1 cup rice"]),
    ([*SOUP, "rice"], [*SOUP, "1 cup rice vinegar"]),
    ([*SOUP, "cream, optional"], [*SOUP, "100 ml cream"]),
    ([*SOUP, "**Stock**", "1 carrot"], [*SOUP, "1 litre stock", "1 carrot"]),
    ([*SOUP, "3 cups stock"], [*SOUP, "2 cups stock"]),
    (["butter", *SOUP, "butter"], [*SOUP, "200 g butter"]),
    ([*SOUP, "Rice:", "1 carrot"], [*SOUP, "2 cups rice", "1 carrot"]),
], ids=["two amounts for it", "the page gives none", "it is there with its amount", "the food made ready",
        "another food", "a note the page's line lacks", "a heading", "an amount of its own",
        "two uses and one amount", "a heading that is not bold"])
def test_a_line_that_the_page_does_not_settle_keeps_its_words(lines, stated):
    assert [line for line in _after(lines, stated) if line in lines] == lines


def _of_two(part: str, lines: Sequence[str], dish_lines: Sequence[str] = tuple(PUDDING[2:])) -> List[List[str]]:
    """What a part and its dish hold after, where the page states one list, the dish's."""
    name = "How to Cook Tapioca Pearls and Milk Pudding"
    recipes = [_recipe(lines, part), _recipe(dish_lines, name)]
    stated = [StatedIngredients(name, tuple(PUDDING))]
    return [recipe.ingredients for recipe in _given(recipes, stated, only_one=False)]


def test_a_part_the_page_does_not_state_apart_is_given_its_amount_from_the_dish():
    """The real import of 2026-12-31: one stated recipe, taken as two, and neither had the pearls' amount."""
    dish = [*PUDDING[2:], "cooked large tapioca pearls"]
    part = ["large tapioca pearls", "8 cups of water", "1 tablespoon of sugar (optional, for storage)"]
    assert _of_two("How to Cook Tapioca Pearls", part, dish) == [[PUDDING[0], *part[1:]], dish]


@pytest.mark.parametrize("name, lines, dish", [
    ("Mango Salad", ["large tapioca pearls", "8 cups water"], PUDDING[2:]),
    ("Tapioca Pearls", ["large tapioca pearls", "3 cups water", "2 tbsp syrup"], PUDDING[2:]),
    ("Tapioca Pearls", ["large tapioca pearls", "8 cups water"], PUDDING),
    ("Tapioca Pearls", ["large tapioca pearls"], PUDDING[2:]),
], ids=["another dish", "other amounts", "the dish has that amount", "nothing to tell it by"])
def test_a_recipe_that_may_not_be_part_of_the_dish_is_given_no_amount(name, lines, dish):
    assert _of_two(name, lines, dish)[0] == lines


def test_when_the_dish_and_its_part_both_lack_the_amount_the_dish_is_given_it():
    part, dish = _of_two("Tapioca Pearls", ["large tapioca pearls", "8 cups water"],
                         [*PUDDING[2:], "large tapioca pearls"])
    assert part == ["large tapioca pearls", "8 cups water"]
    assert dish == [*PUDDING[2:], PUDDING[0]]


@pytest.mark.parametrize("first, second", [("Gravy", "Roast Chicken"), ("Roast Chicken", "Gravy")])
def test_two_parts_that_name_the_food_are_neither_given_its_amount(first, second):
    parts = {"Gravy": ["2 tbsp flour", "2 cups stock", "butter"], "Roast Chicken": ["1 chicken", "2 onions", "butter"]}
    dish = ("1 chicken", "2 onions", "2 tbsp flour", "2 cups stock", "4 tbsp butter")
    recipes = [_recipe(parts[name], name) for name in (first, second)]
    assert _given(recipes, [StatedIngredients("Roast Chicken with Gravy", dish)], only_one=False) == recipes


@pytest.mark.parametrize("stated, has", [
    ("1/2 cup (113 g) butter", "1/2 cup butter"), ("100 g / 3.5 oz butter", "100 g butter"),
    ("4 oz butter", "113 g butter"),
])
def test_an_amount_the_dish_has_in_other_figures_is_not_given_to_its_part(stated, has):
    pie = ["6 apples", "100 g sugar", "2 cups flour", "3 tbsp water"]
    recipes = [_recipe([*pie, has], "Apple Pie with Shortcrust Pastry"),
               _recipe(["2 cups flour", "butter", "3 tbsp water"], "Shortcrust Pastry")]
    page = [StatedIngredients("Apple Pie with Shortcrust Pastry", (*pie, stated))]
    assert _given(recipes, page, only_one=False) == recipes


def test_a_recipe_the_page_states_itself_is_not_part_of_another():
    plain = _recipe(["2 cups flour", "1 cup milk", "maple syrup"], "Pancakes")
    stated = [StatedIngredients("Pancakes", ("3 cups oats", "2 bananas", "1 tbsp chia seeds", "1 cup yogurt")),
              StatedIngredients("Blueberry Pancakes", ("2 cups flour", "1 cup milk", "1/4 cup maple syrup"))]
    assert _given([plain], stated, only_one=False) == [plain]


def test_the_text_is_read_once_for_all_recipes():
    recipes = [_recipe([*SOUP, "rice", figs], f"Soup {word}")
               for word, figs in (("Red", "5 figs"), ("Green", "6 figs"), ("Blue", "7 figs"))]
    stated = [StatedIngredients(one.name, (*SOUP, "2 cups rice", one.ingredients[-1], "3 dates")) for one in recipes]
    with patch("recipeparser.core.lost_ingredients._rows", return_value=[]) as rows:
        _given(recipes, stated, only_one=False)
    assert rows.call_count == 1


def test_an_amount_given_back_is_logged(caplog):
    with caplog.at_level("WARNING"):
        _after([*SOUP, "coconut milk"], [*SOUP, "400 ml coconut milk"])
    assert "1 amount" in caplog.text
