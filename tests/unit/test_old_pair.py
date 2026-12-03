"""The old pair (converted_*) is written exactly as before the measure facts (Cayenne's design, step 2).

``old_pair_before.json`` was recorded at 5f59797, before the written-measure check and the bracketed
size moved to ``measure_facts``: every line of test_refine_verbatim.py, test_readers.py and the golden
replies, as [kind, amount, unit, line, the model's pair] and then [amount, unit, pair] after REFINE's
passes. It goes with the pair, at step 5.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from recipeparser.core import measure_facts, measure_words
from recipeparser.core.stages.refine import (
    _check_conversions,
    _fill_bracketed_sizes,
    _normalise_headings,
    _restore_dropped_counts,
    _sum_extra_amounts,
)
from recipeparser.models import CayenneRefinement, StructuredIngredient

ROWS = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "old_pair_before.json").read_text("utf-8"))
FIELDS = ("kind", "amount", "unit", "fallback_string", "converted_amount", "converted_unit", "is_ai_converted")


def test_the_pair_is_what_it_was() -> None:
    assert len(ROWS) > 1600
    for row in ROWS:
        given, expected = row[:7], row[7:]
        ing = StructuredIngredient(id="i", name="n", **dict(zip(FIELDS, given)))
        refinement = CayenneRefinement(
            title="t", base_servings=None, structured_ingredients=[ing], tokenized_directions=[]
        )
        for step in (
            _normalise_headings,
            _restore_dropped_counts,
            _sum_extra_amounts,
            _check_conversions,
            _fill_bracketed_sizes,
        ):
            step(refinement)
        got = refinement.structured_ingredients[0]
        assert [
            got.amount,
            got.unit,
            got.converted_amount,
            got.converted_unit,
            got.is_ai_converted,
        ] == expected, given


@pytest.mark.parametrize("name", ["_size_value", "_tolerance", "_writes_unit", "writes_measure"])
def test_the_moved_rules_live_in_measure_words(name: str) -> None:
    assert getattr(measure_words, name).__module__ == "recipeparser.core.measure_words"


def test_the_bracketed_size_lives_in_measure_facts() -> None:
    assert measure_facts._bracketed_size.__module__ == "recipeparser.core.measure_facts"


def test_measure_facts_imports_nothing_from_refine() -> None:
    tree = ast.parse(Path(measure_facts.__file__).read_text("utf-8"))
    named = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    named += [a.name for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names]
    assert not [n for n in named if "refine" in n or "stages" in n]


def test_refine_holds_no_copy_of_them() -> None:
    refine_py = Path(measure_facts.__file__).parent / "stages" / "refine.py"
    defined = {n.name for n in ast.walk(ast.parse(refine_py.read_text("utf-8"))) if isinstance(n, ast.FunctionDef)}
    assert not defined & {"_size_value", "_tolerance", "_writes_unit", "_bracketed_size"}
    assert "_SIZE_NUM =" not in refine_py.read_text("utf-8")
