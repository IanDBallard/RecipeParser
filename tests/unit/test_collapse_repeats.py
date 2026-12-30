"""A phrase the model wrapped once for each ingredient is written once again (#336).

"Combine all ingredients in a blender" came back as "Combine all ingredients, ingredients, and ingredients in
a blender", with a token for each line of the recipe.
"""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.fat_tokens import collapse_repeats
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection


def _lines(*names, amount=1):
    return [StructuredIngredient(id=f"ing_{n:02d}", kind="ingredient", amount=amount, unit=amount and "cup",
                                 name=name, fallback_string=f"1 cup {name}", line_index=n - 1)
            for n, name in enumerate(names, 1)]


FOODS = _lines("yogurt", "water", "mango", "salt", "honey")


def _collapse(text, source, ingredients=FOODS, kind="step"):
    [direction], collapsed = collapse_repeats([TokenizedDirection(step=1, kind=kind, text=text)], source, ingredients)
    return direction.text, collapsed


def _run(words, count, join=", ", last=", and ", use="none"):
    tokens = ["{{ing_%02d|%s|%s}}" % (n, words, use) for n in range(1, count + 1)]
    return join.join(tokens[:-1]) + last + tokens[-1]


@pytest.mark.parametrize("last", [", and ", " and ", ", ", " ", " & ", " und ", " et ", " ed ", " och ", "、", "と"])
@pytest.mark.parametrize("count", [2, 3, 5])
def test_the_words_are_written_once(count, last):
    text, collapsed = _collapse(
        f"Combine all {_run('ingredients', count, last=last)} in a blender.", "Combine all ingredients in a blender.")
    assert text == "Combine all ingredients in a blender."
    assert len(collapsed) == 1


@pytest.mark.parametrize("use", ["all", "1 cup", "none"])
@pytest.mark.parametrize("words", [
    "ingredients", "marinade ingredients", "rest of the ingredients", "first 3 ingredients", "Zutaten",
    "ingr\u00e9dients secs", "ingredientes", "ingredienti", "droge ingredi\u00ebnten",
    "ingrediensene", "ingredienser", "sk\u0142adniki", "\u6750\u6599",
    "\u0438\u043d\u0433\u0440\u0435\u0434\u0438\u0435\u043d\u0442\u044b", "sauce", "the mixture",
])
def test_words_for_all_of_them_carry_no_amount(words, use):
    assert _collapse(f"Mix {_run(words, 3, use=use)}.", "Mix.")[0] == f"Mix {words}."


def test_a_line_without_an_amount_shows_none():
    text = f"Add a choice of {_run('vegetables', 3, use='all')}."
    assert _collapse(text, "Add.", _lines("carrots", "peas", "leeks", amount=None))[0] == "Add a choice of vegetables."
    assert _collapse(text, "Add.", _lines("carrots", "peas", "leeks"))[0] == text


@pytest.mark.parametrize("use", ["|all", ""])
def test_a_general_word_in_the_foods_own_name_keeps_its_amount(use):
    text = "Knead the {{ing_01|dough%s}} and {{ing_02|dough%s}}." % (use, use)
    assert _collapse(text, "Knead.", _lines("pizza dough", "bread dough")) == (text, [])


def test_a_heading_shows_no_amount():
    text = f"For the {_run('spices', 3, use='all')}"
    assert _collapse(text, "Mix.", kind="heading")[0] == "For the spices"


def test_every_run_of_a_step_and_only_the_runs():
    text, collapsed = _collapse(
        f"Blend all {_run('ingredients', 3)} with {{{{ing_04|ice|none}}}}, or shake all {_run('ingredients', 2)}.",
        "Blend all ingredients with ice, or shake all ingredients.")
    assert text == "Blend all ingredients with {{ing_04|ice|none}}, or shake all ingredients."
    assert len(collapsed) == 2


def test_tokens_without_a_use():
    # The app shows an amount on such a token by a rule of its own, but never on words like these.
    text, _ = _collapse("Mix the {{ing_01|ingredients}} and {{ing_02|ingredients}}.", "Mix the ingredients.")
    assert text == "Mix the ingredients."


@pytest.mark.parametrize("text", [
    "Combine all {{ing_01|ingredients|none}} in a blender.",
    "Mix the {{ing_01|flour|none}} and {{ing_02|flour mix|none}}.",
    # An amount on any of them tells two foods apart.
    "Melt the {{ing_01|chocolate|all}} and {{ing_02|chocolate|all}}.",
    "Soak the {{ing_01|chiles|none}}, {{ing_02|chiles|all}} and {{ing_03|chiles|none}}.",
    "Add the {{ing_01|sugar|none}} and {{ing_02|sugar|rest}}.",
    "Mix the {{ing_01|spices}} and {{ing_02|spices}}.",
    # A use where the words belong: the step has lost them, and one "all" would hide it.
    "Mix {{ing_01|all}} and {{ing_02|all}}.",
    "Mix {{ing_01|All|none}} and {{ing_02|all|none}}.",
    "Add {{ing_01|rest|none}}, {{ing_02|rest|none}}.",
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


COMBINE, COMBINED = "Combine all {} in a blender.", "Combine all ingredients in a blender."
CHOCOLATE = "Melt the {{ing_01|chocolate|all}}, and {{ing_02|chocolate|all}}."


@pytest.mark.parametrize("ingredients,run,step,wanted", [
    (_lines("yogurt", "water", "mango"), _run("ingredients", 3, use="all"), COMBINE, COMBINED),
    # A token too many, or one for a line that is a heading, does not break the run.
    (_lines("yogurt", "water"), _run("ingredients", 3, use="all"), COMBINE, COMBINED),
    ([_lines("For the lassi")[0].model_copy(update={"kind": "heading", "amount": None, "unit": None}),
      *_lines("-", "yogurt", "water")[1:]], _run("ingredients", 3, use="all"), COMBINE, COMBINED),
    (_lines("dark chocolate", "milk chocolate"), _run("chocolate", 2, use="all"), "Melt the {}.", CHOCOLATE),
    # Ids that are late: the words say which line they mean.
    (_lines("salt", "pepper", amount=None) + _lines("-", "-", "chocolate")[2:], _run("chocolate", 2, use="all"),
     "Melt the {}.", "Melt the {{ing_03|chocolate|all}}, and {{ing_03|chocolate|none}}."),
    # An id written another way, and an amount that only the line still has, are put right first.
    (_lines("dark chocolate", "milk chocolate"), _run("chocolate", 2, use="all").replace("ing_0", "ing_"),
     "Melt the {}.", CHOCOLATE),
    ([i.model_copy(update={"amount": None, "unit": None, "fallback_string": f"1 (6-ounce) bar {i.name}"})
      for i in _lines("dark chocolate", "milk chocolate")], _run("chocolate", 2, use="all"), "Melt the {}.", CHOCOLATE),
])
def test_refine_applies_it(ingredients, run, step, wanted):
    from recipeparser.core.stages.refine import refine

    refinement = CayenneRefinement(
        title="Lassi", base_servings=2,
        structured_ingredients=[i.model_copy() for i in ingredients],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text=step.format(run))],
    )
    raw = RecipeExtraction(name="Lassi", ingredients=[i.fallback_string for i in ingredients],
                           directions=[step.format("them")])
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        result = refine(raw, client=MagicMock(), conv=Convention(DEFAULT_BASE_LANGUAGE, None))
    assert [d.text for d in result.tokenized_directions] == [wanted]
