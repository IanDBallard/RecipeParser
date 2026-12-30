"""A phrase the model wrapped once for each ingredient is written once again (#336).

"Combine all ingredients in a blender" came back as "Combine all ingredients, ingredients, and ingredients in
a blender", with a token for each line of the recipe.
"""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.fat_tokens import collapse_repeats
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection


def _collapse(text, source):
    [direction], collapsed = collapse_repeats([TokenizedDirection(step=1, kind="step", text=text)], source)
    return direction.text, collapsed


def _run(words, count, join=", ", last=", and ", use="all"):
    tokens = ["{{ing_%02d|%s|%s}}" % (n, words, use) for n in range(1, count + 1)]
    return join.join(tokens[:-1]) + last + tokens[-1]


@pytest.mark.parametrize("last", [", and ", " and ", ", ", " ", " & ", " und ", " et ", " ed ", " och ", "、", "と"])
@pytest.mark.parametrize("count", [2, 3, 5])
def test_the_words_are_written_once(count, last):
    text, collapsed = _collapse(
        f"Combine all {_run('ingredients', count, last=last)} in a blender.", "Combine all ingredients in a blender.")
    assert text == "Combine all ingredients in a blender."
    assert len(collapsed) == 1


def test_every_run_of_a_step_and_only_the_runs():
    text, collapsed = _collapse(
        f"Blend all {_run('ingredients', 3)} with {{{{ing_04|ice|none}}}}, or shake all {_run('ingredients', 2)}.",
        "Blend all ingredients with ice, or shake all ingredients.")
    assert text == "Blend all ingredients with {{ing_04|ice|none}}, or shake all ingredients."
    assert len(collapsed) == 2


def test_tokens_without_a_use():
    text, _ = _collapse("Mix the {{ing_01|spices}} and {{ing_02|spices}}.", "Mix the spices.")
    assert text == "Mix the spices."


@pytest.mark.parametrize("text", [
    "Combine all {{ing_01|ingredients|none}} in a blender.",
    "Mix the {{ing_01|flour|all}} and {{ing_02|flour mix|all}}.",
    "Beat the {{ing_01|eggs|1}}, then the {{ing_02|eggs|1}}.",
    "Bake at {{temp:180C,oven|180}} or {{temp:180C,oven|180}}.",
    "Cut into {{yield:16|16}} and {{yield:16|16}}.",
    "Pound the {{ing_01|1 ounce|all}}, {{ing_02|1 ounce|all}} and add the {{ing_03|½ cup|all}}, {{ing_04|½ cup|all}}.",
])
def test_what_is_no_repeat_stays(text):
    assert _collapse(text, "Something else.") == (text, [])


def test_a_repeat_the_source_writes_stays():
    text = "Layer {{ing_01|noodles|none}}, {{ing_02|sauce|all}}, {{ing_01|noodles|none}}, {{ing_03|noodles|none}}."
    assert _collapse(text, "Layer noodles, sauce,\nnoodles; noodles.") == (text, [])


def test_refine_applies_it():
    from recipeparser.core.stages.refine import refine

    names = ["yogurt", "water", "mango"]
    refinement = CayenneRefinement(
        title="Lassi", base_servings=2,
        structured_ingredients=[
            StructuredIngredient(id=f"ing_{n:02d}", kind="ingredient", amount=1, unit="cup", name=name,
                                 fallback_string=f"1 cup {name}", line_index=n - 1)
            for n, name in enumerate(names, 1)
        ],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text=f"Combine all {_run('ingredients', 3)} in a blender.")],
    )
    raw = RecipeExtraction(name="Lassi", ingredients=[f"1 cup {name}" for name in names],
                           directions=["Combine all ingredients in a blender."])
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        result = refine(raw, client=MagicMock(), conv=Convention(DEFAULT_BASE_LANGUAGE, None))
    assert [d.text for d in result.tokenized_directions] == ["Combine all ingredients in a blender."]
