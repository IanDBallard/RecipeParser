"""The measure rules and the ask of stored lines (Cayenne's measure facts design, slice 1)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest

from recipeparser import gemini

FACT_FIELDS = ["measure_food", "measure_form", "also_each", "g_per_ml", "g_each"]


class _Client:
    """A Gemini client that gives one reply and keeps what it was sent."""

    def __init__(self, text: str) -> None:
        self.sent: Dict[str, Any] = {}

        def generate_content(**kwargs: Any) -> Any:
            self.sent = kwargs
            return SimpleNamespace(text=text, usage_metadata=None, candidates=[])

        self.models = SimpleNamespace(generate_content=generate_content)


def _reply(answers: List[Any]) -> _Client:
    return _Client(json.dumps({"answers": answers}))


def _answer(index: int, **fields: Any) -> Dict[str, Any]:
    return {"index": index, **dict.fromkeys(FACT_FIELDS), **fields}


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


def test_the_measures_switch_adds_the_rules_and_changes_nothing_else() -> None:
    plain = gemini.build_refine_prompt("RAW", "taste.com.au")
    both = gemini.build_refine_prompt("RAW", "taste.com.au", measures=True)
    assert "6. MEASURES" not in plain
    assert both.replace(f"\n\n6. MEASURES:\n{gemini._MEASURE_RULES}", "") == plain
    assert both.count(gemini._MEASURE_RULES) == 1


def test_the_rules_state_no_unit_size() -> None:
    for rules in (gemini._MEASURE_RULES, gemini._MEASURE_RULES_PER_100_ML):
        assert not re.search(r"\b(236|237|240|250|14\.8|15) ?ml\b", rules)


def test_the_two_phrasings_differ_only_in_the_density() -> None:
    per_ml = gemini._MEASURE_RULES.splitlines()
    per_100 = gemini._MEASURE_RULES_PER_100_ML.splitlines()
    assert len(per_ml) == len(per_100)
    changed = [(a, b) for a, b in zip(per_ml, per_100) if a != b]
    assert changed
    assert all("g_per_ml" in a and "g_per_100_ml" in b for a, b in changed)
    assert "100" not in gemini._MEASURE_RULES


def test_the_stored_lines_prompt_holds_the_rules_and_each_line_with_its_index() -> None:
    prompt = gemini.build_measures_prompt(["1 cup flour", "2 onions"])
    assert gemini._MEASURE_RULES in prompt
    assert "\n0: 1 cup flour\n1: 2 onions" in prompt


def test_the_stored_lines_prompt_takes_the_other_phrasing() -> None:
    prompt = gemini.build_measures_prompt(["1 cup flour"], per_100_ml=True)
    assert gemini._MEASURE_RULES_PER_100_ML in prompt
    assert gemini._MEASURE_RULES not in prompt


# ---------------------------------------------------------------------------
# The schemas
# ---------------------------------------------------------------------------


def test_refines_schema_gains_the_fact_fields_and_changes_nothing_else() -> None:
    plain = gemini.refine_json_schema()
    facts = gemini.refine_measures_schema()
    line = facts["$defs"]["StructuredIngredient"]
    assert list(line["properties"])[-5:] == FACT_FIELDS
    assert line["required"][-5:] == FACT_FIELDS
    for name in FACT_FIELDS:
        line["properties"].pop(name)
        line["required"].remove(name)
    assert facts == plain


def test_the_other_phrasing_names_its_own_field() -> None:
    line = gemini.refine_measures_schema(per_100_ml=True)["$defs"]["StructuredIngredient"]
    assert "g_per_100_ml" in line["properties"] and "g_per_ml" not in line["properties"]
    assert "g_per_100_ml" in line["required"]


# ---------------------------------------------------------------------------
# The ask
# ---------------------------------------------------------------------------


def test_the_answers_are_keyed_by_index() -> None:
    client = _reply([_answer(1, measure_food="onions", g_each=110), _answer(0, measure_food="flour", g_per_ml=0.53)])
    assert gemini.ask_measures(["1 cup flour", "2 onions"], client) == {
        0: {"food": "flour", "form": None, "also_each": None, "g_per_ml": 0.53, "g_each": None},
        1: {"food": "onions", "form": None, "also_each": None, "g_per_ml": None, "g_each": 110},
    }
    assert client.sent["contents"] == gemini.build_measures_prompt(["1 cup flour", "2 onions"])


@pytest.mark.parametrize("index", [-1, 2, "0", 0.5, True, None])
def test_an_index_that_is_not_a_lines_is_dropped(index: Any) -> None:
    client = _reply([_answer(0, g_per_ml=0.5), _answer(index, g_per_ml=0.9)])
    assert list(gemini.ask_measures(["1 cup flour", "1 cup milk"], client)) == [0]


def test_the_first_of_two_answers_is_kept() -> None:
    client = _reply([_answer(0, g_per_ml=0.5), _answer(0, g_per_ml=0.9)])
    assert gemini.ask_measures(["1 cup flour"], client)[0]["g_per_ml"] == 0.5


def test_a_bad_figure_costs_its_field_and_keeps_the_rest() -> None:
    client = _reply([_answer(0, measure_food="flour", g_per_ml="heavy", g_each=3)])
    assert gemini.ask_measures(["1 cup flour"], client) == {
        0: {"food": "flour", "form": None, "also_each": None, "g_per_ml": None, "g_each": 3}
    }


def test_an_answer_that_is_not_an_object_costs_that_answer() -> None:
    client = _reply(["flour", None, _answer(1, g_per_ml=1.0)])
    assert list(gemini.ask_measures(["1 cup flour", "1 cup milk"], client)) == [1]


def test_grams_per_100_ml_come_back_as_grams_per_millilitre() -> None:
    answer = _answer(0, measure_food="flour")
    del answer["g_per_ml"]
    client = _reply([{**answer, "g_per_100_ml": 53}])
    assert gemini.ask_measures(["1 cup flour"], client, per_100_ml=True)[0]["g_per_ml"] == pytest.approx(0.53)
    assert "g_per_100_ml" in json.dumps(client.sent["config"])


@pytest.mark.parametrize("text", ["", "  ", "not json", "[]", "{}", '{"answers": null}'])
def test_a_reply_with_no_answers_raises(text: str) -> None:
    with pytest.raises(ValueError):
        gemini.ask_measures(["1 cup flour"], _Client(text))


# ---------------------------------------------------------------------------
# The record: a change to what the model is sent needs a recorded score
# ---------------------------------------------------------------------------

RECORD = Path(__file__).resolve().parents[2] / "config" / "architecture" / "measure_benchmark.json"


def test_the_record_is_of_the_rules_as_they_are() -> None:
    record = json.loads(RECORD.read_text(encoding="utf-8"))
    assert gemini.measure_hash() == record["hash"], (
        "The measure rules or a fact field changed: run scripts/measure_benchmark.py and record its scores."
    )
    assert record["status"] in ("candidate", "passed")
    assert (record["status"] == "passed") == ("scores" in record)


def test_the_hash_changes_with_the_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    before = gemini.measure_hash()
    monkeypatch.setattr(gemini, "_MEASURE_RULES", gemini._MEASURE_RULES + " ")
    assert gemini.measure_hash() != before


def _renamed(line: Dict[str, Any]) -> None:
    line["properties"] = {("weight" if k == "g_each" else k): v for k, v in line["properties"].items()}


def _reordered(line: Dict[str, Any]) -> None:
    line["properties"]["measure_food"] = line["properties"].pop("measure_food")


def _redescribed(line: Dict[str, Any]) -> None:
    line["properties"]["g_per_ml"]["description"] += " Guess."


@pytest.mark.parametrize("change", [_renamed, _reordered, _redescribed])
@pytest.mark.parametrize("name", ["StructuredIngredient", "MeasureAnswer"])
def test_the_hash_changes_with_a_fact_field_in_either_schema(
    monkeypatch: pytest.MonkeyPatch, name: str, change: Callable[[Dict[str, Any]], None]
) -> None:
    before = gemini.measure_hash()
    builder = "refine_measures_schema" if name == "StructuredIngredient" else "_measures_schema"
    real = getattr(gemini, builder)

    def changed(**kwargs: Any) -> Dict[str, Any]:
        schema = json.loads(json.dumps(real(**kwargs)))
        change(schema["$defs"][name])
        return schema

    monkeypatch.setattr(gemini, builder, changed)
    assert gemini.measure_hash() != before


def test_the_hash_ignores_refines_other_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    before = gemini.measure_hash()
    real = gemini.refine_measures_schema

    def changed(**kwargs: Any) -> Dict[str, Any]:
        schema = real(**kwargs)
        schema["$defs"]["StructuredIngredient"]["properties"]["name"]["description"] = "Other."
        return schema

    monkeypatch.setattr(gemini, "refine_measures_schema", changed)
    assert gemini.measure_hash() == before
