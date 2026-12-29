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


@pytest.mark.parametrize("step", [
    "No instructions were provided.", "Directions are not included in the text.", "The source gives no method.",
    "This recipe is not provided in the text.",
])
def test_other_wordings_are_dropped(step: str) -> None:
    kept, _ = present_recipes([_recipe(step)], LISTED + "It does not contain gluten.")
    assert kept[0].directions == []


def test_a_recipe_left_with_nothing_is_missed() -> None:
    kept, missed = present_recipes([_recipe("No instructions were provided here.", ingredients=[])], LISTED)
    assert kept == []
    assert missed == ["no ingredients or steps were found: Creamy pasta"]


@pytest.mark.parametrize("source,steps", [
    ("Mix well.", ["Mix well."]),
    ("Bake!", ["Bake."]),
    ("Boil the pasta until soft, then stir in butter.", ["Boil the pasta until it is soft.", "Stir the butter in."]),
    ("𝗕𝗼𝗶𝗹 𝘁𝗵𝗲 𝗽𝗮𝘀𝘁𝗮", ["Boil the pasta."]),
    ("Boil pasta. Fry garlic. Mix, serve.", ["Boil the pasta.", "Fry the garlic.", "Mix and serve."]),
    ("Pasta un\u00adtil soft", ["Cook until soft."]),
    ("Do not follow the packet instructions given", ["Do not follow the packet instructions given."]),
    ("Boil it", ["Boil it, without the lid.", "Drain, not too well, as the packet instructions given say."]),
    ("茹でたパスタをバターで和える。", ["茹でたパスタをバターで和える。"]),
])
def test_steps_the_text_gives_are_all_kept(source: str, steps: List[str]) -> None:
    kept, _ = present_recipes([_recipe(*steps)], LISTED + source)
    assert kept[0].directions == steps
