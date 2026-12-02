"""The shared fixture that keeps Cayenne's line shape and StructuredIngredient from parting (M8)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from recipeparser.core.measure_facts import dump_lines
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CASES = json.loads((_FIXTURES / "measure_facts_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda c: c["name"])
def test_every_case_parses(case: dict) -> None:
    line = StructuredIngredient.model_validate(case["line"])
    assert dump_lines([line]) == [case["line"]]


def test_the_fixture_names_every_measure_field() -> None:
    assert CASES["fields"] == list(MEASURE_FIELDS)
    declared = set(StructuredIngredient.model_fields)
    assert set(MEASURE_FIELDS) <= declared
    for case in CASES["cases"]:
        assert set(case["line"]) == declared, case["name"]


def test_the_cases_cover_what_the_brief_names() -> None:
    names = {case["name"] for case in CASES["cases"]}
    assert len(names) == len(CASES["cases"])
    each = [c["line"]["also_each"] for c in CASES["cases"] if "count" in c["name"]]
    assert {"each", "total", "unknown"} <= set(each)


def test_unit_kinds_has_no_recipeparser_only_word() -> None:
    kinds = json.loads((_FIXTURES / "unit_kinds.json").read_text(encoding="utf-8"))
    assert kinds["recipeparser_only"] == {}
