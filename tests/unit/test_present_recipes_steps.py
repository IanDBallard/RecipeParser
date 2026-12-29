"""A step the model wrote itself, where the text gives none, is not kept (a YouTube short, 2026-12-29)."""
from __future__ import annotations

from typing import List

import pytest

from recipeparser.core.present_recipes import present_recipes
from recipeparser.models import RecipeExtraction

LISTED = "Creamy pasta\n2 cups cooked pasta\n1 tablespoon butter\n"


def _recipe(*steps: str, ingredients: List[str] = ["2 cups cooked pasta", "1 tablespoon butter"]) -> RecipeExtraction:
    return RecipeExtraction(name="Creamy pasta", ingredients=ingredients, directions=list(steps))


def test_a_sentence_saying_there_are_no_steps_is_dropped() -> None:
    made_up = _recipe("The text provided does not contain step-by-step cooking instructions.")
    kept, missed = present_recipes([made_up], LISTED)
    assert [r.directions for r in kept] == [[]]
    assert kept[0].ingredients == made_up.ingredients
    assert missed == []


def test_a_recipe_left_with_nothing_is_missed() -> None:
    kept, missed = present_recipes([_recipe("No instructions were provided here.", ingredients=[])], LISTED)
    assert kept == []
    assert missed == ["no ingredients or steps were found: Creamy pasta"]


@pytest.mark.parametrize("source,steps", [
    ("Mix well.", ["Mix well."]),
    ("Bake!", ["Bake."]),
    ("Boil the pasta until soft, then stir in butter.", ["Boil the pasta until it is soft.", "Stir the butter in."]),
    ("茹でたパスタをバターで和える。", ["茹でたパスタをバターで和える。"]),
])
def test_steps_the_text_gives_are_all_kept(source: str, steps: List[str]) -> None:
    kept, _ = present_recipes([_recipe(*steps)], LISTED + source)
    assert kept[0].directions == steps
