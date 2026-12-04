"""The measure fields on a line: read leniently one by one, and never part of REFINE's schema."""

from __future__ import annotations

import json
from typing import Any, Dict

import pytest
from pydantic import ValidationError

from recipeparser import gemini
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient

FIELDS = ("also_amount", "also_unit", "also_each", "g_per_ml", "g_each", "measure_food", "measure_form")
GOOD: Dict[str, Any] = {
    "also_amount": 240.0,
    "also_unit": "g",
    "also_each": "each",
    "g_per_ml": 0.53,
    "g_each": 110.0,
    "measure_food": "flour",
    "measure_form": "sifted",
}


def _row(**over: Any) -> Dict[str, Any]:
    return {"id": "ing_01", "kind": "ingredient", "name": "flour", "fallback_string": "1 cup flour", **over}


def test_the_seven_fields_are_null_by_default() -> None:
    line = StructuredIngredient.model_validate(_row())
    assert MEASURE_FIELDS == FIELDS
    assert {f: getattr(line, f) for f in FIELDS} == dict.fromkeys(FIELDS)


def test_good_fields_are_kept() -> None:
    dumped = StructuredIngredient.model_validate(_row(**GOOD)).model_dump()
    assert {f: dumped[f] for f in FIELDS} == GOOD


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        *((f, bad) for f in ("also_amount", "g_per_ml", "g_each")
          for bad in ("heavy", True, False, "0.5", [1], {}, 10**400, float("nan"), float("inf"))),
        *((f, bad) for f in ("also_unit", "measure_food", "measure_form")
          for bad in (3, True, ["flour"], {}, "\ud800")),
        *(("also_each", bad) for bad in ("both", "", "Each", 1, True, ["each"], {})),
    ],
)
def test_a_bad_field_costs_itself_and_keeps_the_rest(field: str, bad: Any) -> None:
    dumped = StructuredIngredient.model_validate(_row(**{**GOOD, field: bad})).model_dump()
    assert {f: dumped[f] for f in FIELDS} == {**GOOD, field: None}


def test_a_reply_as_json_is_read_the_same() -> None:
    reply = json.dumps(_row(**{**GOOD, "g_per_ml": "0.5", "also_each": "both", "measure_food": 3}))
    line = StructuredIngredient.model_validate_json(reply)
    assert (line.g_per_ml, line.also_each, line.measure_food, line.g_each) == (None, None, None, 110.0)


@pytest.mark.parametrize("bad", [{"kind": "food"}, {"amount": "heavy"}, {"name": 3}, {"state": "wet"}])
def test_every_other_field_is_as_strict_as_it_was(bad: Dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StructuredIngredient.model_validate(_row(**bad))


def test_an_old_pair_key_passes_through_unread() -> None:
    """A stored row or recorded reply still holding the old pair validates, and the line holds none of it."""
    line = StructuredIngredient.model_validate(
        _row(converted_amount=240.0, converted_unit="g", is_ai_converted="maybe")
    )
    assert not {"converted_amount", "converted_unit", "is_ai_converted"} & set(line.model_dump())


def test_a_numeric_string_amount_is_still_read() -> None:
    assert StructuredIngredient.model_validate(_row(amount="1.5")).amount == 1.5


@pytest.mark.parametrize("field", ["measure_food", "measure_form", "also_each", "g_per_ml", "g_each"])
@pytest.mark.parametrize(
    "value",
    ["heavy", "", "both", "each", "total", "unknown", True, "0.5", 0.5, 3, 0, -1, None, [1], {}, 10**400,
     float("inf"), float("nan"), "\ud800"],
)
def test_the_model_reads_a_field_as_read_measures_does(field: str, value: Any) -> None:
    name = {"measure_food": "food", "measure_form": "form"}.get(field, field)
    read = gemini.read_measures({field: value})[name]
    assert getattr(StructuredIngredient.model_validate(_row(**{field: value})), field) == read


def test_read_measures_keeps_an_absent_food_apart_from_a_null_one() -> None:
    assert "food" not in gemini.read_measures({"g_per_ml": 0.5})
    assert gemini.read_measures({"measure_food": None})["food"] is None
    assert gemini.read_measures({"measure_food": ""})["food"] == ""
    assert gemini.read_measures({"measure_food": 3})["food"] is None


def test_refines_schema_has_none_of_them() -> None:
    line = gemini.refine_json_schema()["$defs"]["StructuredIngredient"]
    assert not set(FIELDS) & (set(line["properties"]) | set(line.get("required", [])))
    assert list(line["properties"]) == [
        "id", "kind", "amount", "unit", "name", "fallback_string", "state", "line_index",
    ]


def test_the_scored_schema_is_the_plain_one_and_its_five_fields() -> None:
    line = gemini.refine_measures_schema()["$defs"]["StructuredIngredient"]
    assert list(line["properties"])[-6:] == [
        "line_index", "measure_food", "measure_form", "also_each", "g_per_ml", "g_each",
    ]
    assert "also_amount" not in line["properties"]
    # measure_hash() is held to the record by test_measures_prompt.py.
