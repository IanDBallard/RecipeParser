"""A token that holds its use where its words belong gets the words back from the source (Cayenne F-1163).

"Combine all ingredients in a bowl" came back as "Combine {{ing_01|all}}, {{ing_02|all}} and {{ing_03|all}} in a
bowl": the kitchen reads "Combine all, all and all in a bowl".
"""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.lost_words import restore_lost_words
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection


def _lines(*names):
    return [StructuredIngredient(id=f"ing_{n:02d}", kind="ingredient", amount=1, unit="cup", name=name,
                                 fallback_string=f"1 cup {name}", line_index=n - 1)
            for n, name in enumerate(names, 1)]


FOODS = _lines("raw almonds", "crystallized ginger", "red wine vinegar", "large eggs", "all-purpose flour")


def _restore(text, *source, ingredients=FOODS, kind="step"):
    return restore_lost_words([TokenizedDirection(step=1, kind=kind, text=text)], source, ingredients)


def _text(text, *source, **kw):
    result = _restore(text, *source, **kw)
    assert result.left == 0
    return result.directions[0].text


ALL_THREE = "{{ing_01|all}}, {{ing_02|all}} and {{ing_03|all}}"


@pytest.mark.parametrize("words", ["all ingredients", "all of the cake ingredients", "everything"])
def test_a_run_becomes_the_words_the_source_has_there(words):
    source = f"In a bowl, combine {words} until smooth."
    result = _restore(f"In a bowl, combine {ALL_THREE} until smooth.", source)
    assert result.directions[0].text == source
    assert (len(result.restored), result.left) == (1, 0)


def test_a_use_after_the_keyword_makes_no_difference():
    text = "Beat in {{ing_01|rest|none}}, {{ing_02|rest|none}} and {{ing_03|rest|none}} and strain."
    assert _text(text, "Beat in rest of ingredients, and strain.") == "Beat in rest of ingredients, and strain."


def test_a_run_the_source_has_nothing_for_goes():
    assert _text(f"Boil the broth ingredients ({ALL_THREE}) in a pot.", "Boil the broth ingredients in a pot.") \
        == "Boil the broth ingredients in a pot."
    assert _text("Add the seasonings {{ing_01|all}} {{ing_02|all}} to the jar.", "Add the seasonings to the jar.") \
        == "Add the seasonings to the jar."
    assert _text(f"Mix {ALL_THREE}.", "Mix.") == "Mix."


def test_a_food_the_source_names_gets_its_token():
    assert _text("Mix the {{ing_01|all}}, {{ing_02|all}}, and salt.", "Mix the almonds, ginger, and salt.") \
        == "Mix the {{ing_01|almonds|all}}, {{ing_02|ginger|all}}, and salt."


def test_a_food_the_source_names_after_the_keyword_gets_its_token():
    assert _text("Whisk the {{ing_04|all}} egg, then add {{ing_03|all}} vinegar and salt.",
                 "Whisk the egg, then add vinegar and salt.") \
        == "Whisk the {{ing_04|egg|all}}, then add {{ing_03|vinegar|all}} and salt."


def test_words_that_do_not_name_the_line_carry_no_token():
    assert _text("Toast the {{ing_01|all}} well.", "Toast the bread well.") == "Toast the bread well."
    # "all" is a word of "all-purpose flour", and the words still name every line.
    assert _text("Combine {{ing_05|all}} well.", "Combine all ingredients well.") == "Combine all ingredients well."


def test_an_amount_shown_at_another_mention_stays_there():
    steps = [TokenizedDirection(step=1, kind="step", text="Chop the {{ing_01|all}} well."),
             TokenizedDirection(step=2, kind="step", text="Add the {{ing_01|almonds|all}}.")]
    result = restore_lost_words(steps, ["Chop the almonds well.", "Add the almonds."], FOODS)
    assert [d.text for d in result.directions] == ["Chop the {{ing_01|almonds|none}} well.", steps[1].text]


@pytest.mark.parametrize("text, source", [
    ("Add the {{ing_01|rest|none}} of the almonds.", "Add the rest of the almonds."),
    ("Add the {{ing_01|rest|none}} of the almonds.", "Heat the oven. Add the rest of the raw almonds."),
    ("Mix {{ing_01|all}} together.", "Mix ALL together."),
])
def test_a_word_the_source_has_stays(text, source):
    result = _restore(text, source)
    assert (result.directions[0].text, result.restored, result.left) == (text, [], 0)


@pytest.mark.parametrize("text, source", [
    ("Combine {{ing_01|all}} and {{ing_02|all}}.", ["Ungrouped"]),          # the source has no such step
    ("Combine {{ing_01|all}} and {{ing_02|all}}.", []),
    ("Pour in the {{ing_03|rest|none}} of the vinegar.", ["Pour in the remaining vinegar."]),  # written another way
    ("Heat the oven and mix {{ing_01|all}}", ["Heat the oven and mix the nuts. Bake for an hour."]),
    ("Mix the {{ing_01|all}} well.", ["Mix the {{x|y}} well."]),
])
def test_a_step_that_cannot_be_lined_up_is_left_and_counted(text, source):
    result = _restore(text, *source)
    assert (result.directions[0].text, result.restored, result.left) == (text, [], 1)


def test_the_rest_of_the_step_is_not_touched():
    before = "Heat to {{temp:180C,oven|180°C}}, add the {{ing_04|large eggs|all}}, then stir in "
    source = "Heat to 180°C, add the eggs, then stir in everything slowly."
    assert _text(before + "{{ing_01|all}} and {{ing_02|all}} slowly.", "Bake.", source) == before + "everything slowly."


def test_a_heading_carries_no_token():
    assert _text("For the {{ing_01|all}} layer", "For the almonds layer", kind="heading") == "For the almonds layer"


def test_a_step_without_such_a_token_is_the_same_object():
    step = TokenizedDirection(step=1, kind="step", text="Mix the {{ing_01|almonds|all}}.")
    assert restore_lost_words([step], ["Something else."], FOODS).directions[0] is step


def _refine(directions, tokenized):
    from recipeparser.core.stages.refine import refine
    raw = RecipeExtraction(name="Nuts", ingredients=[i.fallback_string for i in FOODS], directions=directions)
    result = CayenneRefinement(title="Nuts", base_servings=2, structured_ingredients=[i.model_copy() for i in FOODS],
                               tokenized_directions=[TokenizedDirection(step=1, kind="step", text=tokenized)])
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=result):
        return refine(raw, MagicMock(), conv=Convention(DEFAULT_BASE_LANGUAGE, None)).tokenized_directions[0].text


def test_an_import_takes_the_words_back():
    assert _refine(["Combine all ingredients in a bowl."], f"Combine {ALL_THREE} in a bowl.") \
        == "Combine all ingredients in a bowl."
    # Ids are put right first.
    assert _refine(["Mix the almonds well."], "Mix the {{ing_1|all}} well.") == "Mix the {{ing_01|almonds|all}} well."


def test_an_import_says_which_words_it_could_not_find(caplog):
    text = "Combine {{ing_01|all|none}} and {{ing_02|all|none}}."
    assert _refine(["Ungrouped"], text) == text
    assert "lost" in caplog.text
