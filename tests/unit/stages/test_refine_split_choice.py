"""refine() keeps one entry for a line that offers a choice ("3 Tb coffee beans OR, 1 Tb instant coffee")."""
import logging
from unittest.mock import MagicMock, patch

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.stages.refine import refine
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection

CHOICE = "3 Tb coffee beans OR, 1 Tb instant coffee"


def _line(n, text, name, amount=None, unit=None, index=None):
    return StructuredIngredient(id=f"ing_{n:02d}", kind="ingredient", amount=amount, unit=unit, name=name,
                                fallback_string=text, line_index=index)


def _run(lines, entries, step):
    got = CayenneRefinement(title="Soufflé", base_servings=2, structured_ingredients=entries,
                            tokenized_directions=[TokenizedDirection(step=1, kind="step", text=step)])
    raw = RecipeExtraction(name="S", ingredients=lines, directions=["Add the coffee beans or the instant coffee."])
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=got):
        return refine(raw, client=MagicMock(), conv=Convention(DEFAULT_BASE_LANGUAGE, None))


def test_the_first_entry_stays_and_a_chip_of_the_second_names_it(caplog):
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    beans = _line(1, CHOICE, "coffee beans", 3, "Tb", 0)
    instant = _line(2, CHOICE, "instant coffee", 1, "Tb", 0)
    vanilla = _line(3, "1 Tb vanilla extract", "vanilla extract", 1, "Tb", 1)
    out = _run([CHOICE, "1 Tb vanilla extract"], [beans, instant, vanilla],
               "Add the {{ing_01|coffee beans|all}} or the {{ing_02|instant coffee|all}}.")
    assert [(i.id, i.name) for i in out.structured_ingredients] == [
        ("ing_01", "coffee beans"), ("ing_03", "vanilla extract")]
    assert "ing_02" not in out.tokenized_directions[0].text
    assert "instant coffee" in out.tokenized_directions[0].text
    assert "one entry" in caplog.text


def test_a_choice_the_source_writes_twice_keeps_both():
    out = _run(["butter or oil", "butter or oil"],
               [_line(1, "butter or oil", "butter", index=0), _line(2, "butter or oil", "butter", index=1)], "Add it.")
    assert len(out.structured_ingredients) == 2


def test_a_line_with_no_choice_is_left_as_the_model_gave_it():
    entries = [_line(1, "salt and pepper", "salt"), _line(2, "salt and pepper", "pepper")]
    out = _run(["salt and pepper"], entries, "Add it.")
    assert [i.name for i in out.structured_ingredients] == ["salt", "pepper"]
