"""The recipe a page states in its JSON-LD reaches its PageMeta as text, for a page whose text lost its method."""
import json
from typing import Any
from unittest.mock import patch

import pytest

from recipeparser.io.readers.url import page_meta_from_html

SOUP = {
    "@type": "Recipe", "name": "Lentil Soup", "recipeIngredient": ["200 g red lentils", "1 onion"],
    "recipeInstructions": [{"@type": "HowToStep", "text": "Simmer until soft."}],
}
BREAD = {**SOUP, "name": "Flatbread", "recipeIngredient": ["300 g flour"], "recipeInstructions": "Bake it."}


def _page(*documents: Any) -> str:
    return "".join(f'<script type="application/ld+json">{json.dumps(d)}</script>' for d in documents)


def test_the_stated_recipe_is_given_as_text():
    assert page_meta_from_html(_page(SOUP)).stated_recipe == (
        "# Lentil Soup\n\nIngredients\n\n- 200 g red lentils\n- 1 onion\n\nDirections\n\n1. Simmer until soft."
    )


@pytest.mark.parametrize("html", [
    "<p>Soup</p>",
    _page({**SOUP, "recipeInstructions": []}),
    _page({**SOUP, "recipeIngredient": []}),
    '<script type="application/ld+json">{"@type": "Recipe", </script>',
], ids=["no recipe", "no steps", "no ingredients", "broken"])
def test_a_page_that_states_no_whole_recipe_gives_none(html):
    meta = page_meta_from_html(html)
    assert (meta.stated_recipe, meta.stated_ingredients) == (None, ())


def _names(html: str) -> list:
    return [line for line in (page_meta_from_html(html).stated_recipe or "").splitlines() if line.startswith("# ")]


def test_each_recipe_is_given_once_in_the_pages_order_however_often_it_is_stated():
    again = {**SOUP, "description": "A soup.", "recipeYield": "4"}
    assert _names(_page(SOUP, {"@graph": [BREAD, again]})) == ["# Lentil Soup", "# Flatbread"]


def test_the_ingredients_of_each_are_given_as_the_page_writes_them():
    assert page_meta_from_html(_page(SOUP, BREAD, SOUP)).stated_ingredients == (
        ("Lentil Soup", ("200 g red lentils", "1 onion")), ("Flatbread", ("300 g flour",)),
    )


def test_an_ingredient_line_is_given_as_a_cook_can_read_it_and_the_database_can_hold_it():
    lines = ["1 &amp;frac12; cups sugar", "2 eggs &amp;amp; 1 yolk", "1 cup milk \ud83c"]
    [stated] = page_meta_from_html(_page({**SOUP, "recipeIngredient": lines})).stated_ingredients
    assert stated.lines == ("1 ½ cups sugar", "2 eggs & 1 yolk", "1 cup milk")


def test_of_one_recipe_stated_twice_the_whole_one_is_given():
    text = page_meta_from_html(_page({**SOUP, "recipeInstructions": []}, SOUP)).stated_recipe
    assert text is not None and text.count("# Lentil Soup") == 1 and "Simmer until soft." in text


def test_a_later_recipe_that_is_not_whole_is_left_out():
    assert _names(_page(SOUP, {**BREAD, "recipeInstructions": []})) == ["# Lentil Soup"]


def test_a_page_whose_first_recipe_is_not_whole_gives_none():
    """Its video, times and pictures are its first Recipe's, and would go on the other dish."""
    assert _names(_page({**BREAD, "recipeInstructions": []}, SOUP)) == []


def test_one_that_cannot_be_read_costs_the_page_nothing_else(caplog):
    with patch("recipeparser.io.readers.url.recipe_json_ld_to_text", side_effect=ValueError("bad")):
        meta = page_meta_from_html(_page({**SOUP, "cookTime": "PT20M"}))
    assert (meta.stated_recipe, meta.stated_ingredients, meta.recipe_name, meta.cook_time) == (
        None, (), "Lentil Soup", "20 min",
    )
    assert "stated recipe" in caplog.text
