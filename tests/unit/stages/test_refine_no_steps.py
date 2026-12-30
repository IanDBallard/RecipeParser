"""REFINE cannot write steps for a recipe whose source gives none (a YouTube short, 2026-12-29)."""
from __future__ import annotations

from typing import List
from unittest.mock import patch

import pytest

from recipeparser.core.stages.refine import refine
from recipeparser.models import RecipeExtraction, StructuredIngredient
from tests.unit.stages.test_refine_headings import _BASE, _refinement


@pytest.mark.parametrize("raw_steps,expected", [([], []), (["  "], []), (["Mix."], ["Mix."])])
def test_steps_are_only_the_source_s(raw_steps: List[str], expected: List[str]) -> None:
    raw = RecipeExtraction(name="Pasta", ingredients=["2 cups pasta"], directions=raw_steps)
    pasta = StructuredIngredient(id="ing_01", name="pasta", fallback_string="2 cups pasta", kind="ingredient")
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=_refinement([pasta])):
        result = refine(raw, client=None, conv=_BASE)
    assert [step.text for step in result.tokenized_directions] == expected
