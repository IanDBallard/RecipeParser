"""refine() normalises heading entries (Cayenne ingredient headings design D3)."""
import logging
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

RAW = RecipeExtraction(name="Shrimp", ingredients=["For the marinade:", "1/4 tsp salt", "Day 2"], directions=["Mix."])


def _run(refinement):
    from recipeparser.core.stages.refine import refine
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        return refine(RAW, client=MagicMock(), conv=_BASE)


def _refinement(ingredients, steps=("Mix.",)):
    return CayenneRefinement(
        title="Shrimp", base_servings=2, structured_ingredients=ingredients,
        tokenized_directions=[TokenizedDirection(step=n, kind="step", text=t) for n, t in enumerate(steps, 1)],
    )


def test_kind_is_required():
    with pytest.raises(ValidationError):
        StructuredIngredient(id="ing_01", name="salt", fallback_string="salt")


def test_kind_rejects_other_values():
    with pytest.raises(ValidationError):
        StructuredIngredient(id="ing_01", name="salt", fallback_string="salt", kind="section")


def test_a_heading_loses_every_quantity_and_gets_a_clean_name():
    heading = StructuredIngredient(
        id="ing_03", kind="heading", amount=2, unit="day", name="Day 2", fallback_string="**Day 2:**",
        state="solid", line_index=2, also_amount=48, also_unit="h",
    )
    salt = StructuredIngredient(id="ing_02", kind="ingredient", amount=0.25, unit="tsp", name="salt",
                                fallback_string="1/4 tsp salt", line_index=1)
    result = _run(_refinement([salt, heading]))
    h = result.structured_ingredients[1]
    assert (h.amount, h.unit, h.also_amount, h.also_unit, h.state) == (None, None, None, None, None)
    assert h.name == "Day 2"
    assert h.fallback_string == "**Day 2:**"
    assert h.line_index == 2
    assert result.structured_ingredients[0].amount == 0.25  # an ingredient is untouched


def test_a_token_naming_a_heading_is_unwrapped_to_its_words(caplog):
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    heading = StructuredIngredient(
        id="ing_01", kind="heading", name="For the marinade", fallback_string="For the marinade:", line_index=0
    )
    salt = StructuredIngredient(
        id="ing_02", kind="ingredient", amount=0.25, unit="tsp", name="salt",
        fallback_string="1/4 tsp salt", line_index=1,
    )
    result = _run(
        _refinement([heading, salt], steps=("Combine {{ing_01|the marinade|all}} with {{ing_02|salt|all}}.",))
    )
    assert result.tokenized_directions[0].text == "Combine the marinade with {{ing_02|salt|all}}."
    assert "ing_01" in caplog.text


def _run_directions(directions, entries):
    raw = RecipeExtraction(name="Shrimp", ingredients=["1/4 tsp salt"], directions=directions)
    salt = StructuredIngredient(id="ing_01", kind="ingredient", amount=0.25, unit="tsp", name="salt",
                                fallback_string="1/4 tsp salt", line_index=0)
    refinement = CayenneRefinement(
        title="Shrimp", base_servings=2, structured_ingredients=[salt],
        tokenized_directions=[TokenizedDirection(step=n, kind=k, text=t) for n, (k, t) in enumerate(entries, 1)],
    )
    from recipeparser.core.stages.refine import refine
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        return refine(raw, client=MagicMock(), conv=_BASE)


def test_bold_heading_keeps_its_words():
    result = _run_directions(["**Phase 1**", "Mix."], [("heading", "**Phase 1**"), ("step", "Mix.")])
    assert [(d.kind, d.text) for d in result.tokenized_directions] == [("heading", "Phase 1"), ("step", "Mix.")]


def test_plain_heading_keeps_its_words():
    result = _run_directions(["For the sauce:", "Mix."], [("heading", "For the sauce:"), ("step", "Mix.")])
    assert result.tokenized_directions[0].text == "For the sauce"


def test_heading_takes_no_temperature():
    text = "**Day 2: oven at 180°C**"
    result = _run_directions([text, "Bake."], [("heading", text), ("step", "Bake.")])
    assert result.tokenized_directions[0].text == "Day 2: oven at 180°C"
    assert "{{temp:" not in result.tokenized_directions[0].text


def test_heading_token_unwrapped():
    result = _run_directions(["**Add {{ing_01|flour}}**"], [("heading", "**Add {{ing_01|flour}}**")])
    text = result.tokenized_directions[0].text
    assert "flour" in text and "{{" not in text
