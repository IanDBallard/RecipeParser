"""A Fat Token whose words are another ingredient's name, and not its own, names that ingredient.

gutenberg-multi.epub on gemini-3.1-flash-lite: in "Crane or Duck with Turnips" the model gave
coriander a second id in step 5, so every token after it was one id late: "{{ing_12|coriander}}"
pointed at laser root, "{{ing_13|laser root}}" at vinegar, and "{{ing_15|roux}}" at no ingredient,
which failed the recipe. "Crane or Duck" had the same slip one id short of failing, so it was kept
with three wrong chips. Over every recorded refine (6,634 tokens) no other token matches the rule.
"""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

NAMES = ["pepper", "coriander", "laser root", "vinegar", "roux"]
RAW = RecipeExtraction(name="Sauce", ingredients=[n.capitalize() for n in NAMES], directions=["x"])


def _ing(index: int, name: str) -> StructuredIngredient:
    return StructuredIngredient(id=f"ing_{index + 1:02d}", kind="ingredient", amount=None, unit=None,
                                name=name, fallback_string=name.capitalize(), line_index=index)


def _refine(step: str, names=NAMES):
    from recipeparser.core.stages.refine import refine
    refinement = CayenneRefinement(
        title="Sauce", base_servings=None, structured_ingredients=[_ing(i, n) for i, n in enumerate(names)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text=step)],
    )
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        return refine(RAW, client=MagicMock(), conv=_BASE)


def test_a_run_of_late_ids_is_read_by_their_words():
    result = _refine("{{ing_01|pepper|all}}, {{ing_03|coriander|all}}, {{ing_04|laser root|all}} moistened "
                     "with {{ing_05|vinegar|all}}; thicken with {{ing_06|roux|all}}.")
    assert result.tokenized_directions[0].text == (
        "{{ing_01|pepper|all}}, {{ing_02|coriander|all}}, {{ing_03|laser root|all}} moistened "
        "with {{ing_04|vinegar|all}}; thicken with {{ing_05|roux|all}}."
    )


def test_words_that_are_part_of_their_own_ingredient_stay():
    # "pepper" is part of "black pepper"'s name: the token is its own ingredient's, whatever else is called pepper.
    result = _refine("Add the {{ing_01|pepper|all}}.", names=["black pepper", "pepper"])
    assert result.tokenized_directions[0].text == "Add the {{ing_01|pepper|all}}."


def test_words_that_name_two_other_ingredients_are_left_alone():
    with pytest.raises(ValueError, match="unknown ingredient ID 'ing_04'"):
        _refine("Add the {{ing_04|oil|all}}.", names=["oil", "oil", "salt"])


def test_words_that_name_no_ingredient_are_left_alone():
    result = _refine("Pour over the {{ing_04|sauce|none}}.")
    assert result.tokenized_directions[0].text == "Pour over the {{ing_04|sauce|none}}."
