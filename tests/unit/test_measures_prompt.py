"""The measure rules, what the facts ask sends of them, and their recorded score (Cayenne's measure facts design)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict

import pytest

from recipeparser import gemini
from recipeparser.models import RecipeExtraction

FACT_FIELDS = ["measure_food", "measure_form", "also_each", "g_per_ml", "g_each"]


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
    assert not re.search(r"\b(236|237|240|250|14\.8|15) ?ml\b", gemini._MEASURE_RULES)


def test_the_rules_hold_no_figure_of_the_benchmarks() -> None:
    # Example words are the rules' own; a figure in them would be copied. Water's is the scale, and plain
    # flour's cup is the volume hint's example: the benchmark's flour rule checks the flours are not all on it.
    figures = re.findall(r"\d+(?:\.\d+)?", gemini._MEASURE_RULES)
    assert figures == "1 2 1 2 5 2 300 1 1 120 2 3 4 5 10 1 1".split()
    assert "USDA FoodData Central" in gemini._MEASURE_RULES


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize(
    ("host", "measures", "sha"),
    [
        (None, True, "62fdb2905dc8e01b4609b4df89fe82370f9ca0d55e856b3025d026cca6127a2f"),
        ("taste.com.au", True, "7f0c563ab7ed25580e55efc9eb1be9ced5128d4790d62659218419a6e52a849c"),
        (None, False, "82b526127223eff030f0ae4309c8c2c9e5818e0573ffa3dd561c57077b53e43d"),
        ("taste.com.au", False, "c76fba4763c4ebeba44b667b4d3f7017eb2643d23aa9662ad8e97f1d751ae6b3"),
    ],
)
def test_the_prompts_are_byte_identical_to_the_ones_scored(host: Any, measures: bool, sha: str) -> None:
    # Taken when the old pair left the prompt (measure facts step 5): the facts ask, and REFINE's own.
    raw = RecipeExtraction(name="Pantry", ingredients=["1 cup flour", "2 onions"], directions=["Put everything away."])
    assert _sha(gemini.build_refine_prompt(raw, host, measures=measures)) == sha


# ---------------------------------------------------------------------------
# The schemas
# ---------------------------------------------------------------------------


def test_refines_schema_is_byte_identical_to_the_one_before_the_lines_held_facts() -> None:
    # Measure facts step 5's, without the old pair. The snapshot compares values, and the order of the keys is
    # sent too.
    assert _sha(json.dumps(gemini.refine_json_schema())) == (
        "574e02acb344dd176f3bb4771009f8664a7a594d76fce2e91a65c4b9211e4a96"
    )


def test_the_facts_asks_schema_is_byte_identical_to_the_one_scored() -> None:
    assert _sha(json.dumps(gemini.refine_measures_schema())) == (
        "57ee3feffaaa6b95fa4051b52f2f198d750661a64370a389d06e64ca68851c62"
    )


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


# ---------------------------------------------------------------------------
# Reading a line's answer
# ---------------------------------------------------------------------------


def test_a_lines_answer_is_read_under_the_checks_names() -> None:
    row = {"line_index": 0, "measure_food": "flour", "measure_form": "sifted", "also_each": None, "g_per_ml": 0.53}
    assert gemini.read_measures(row) == {
        "food": "flour",
        "form": "sifted",
        "also_each": None,
        "g_per_ml": 0.53,
        "g_each": None,
    }


@pytest.mark.parametrize("bad", ["heavy", True, [1], {}])
def test_a_bad_figure_costs_its_field_and_keeps_the_rest(bad: Any) -> None:
    row = {"measure_food": "flour", "measure_form": 3, "g_per_ml": bad, "g_each": 3}
    assert gemini.read_measures(row) == {
        "food": "flour",
        "form": None,
        "also_each": None,
        "g_per_ml": None,
        "g_each": 3,
    }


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


#: The ingredient rules a score is of too, and the text of REFINE's that is not scored.
SCORED = ("_STATE_RULE", "_DUAL_MEASURES_RULE")
UNSCORED = ("_TINS_RULES_TEXT", "_MENTION_USES")


@pytest.mark.parametrize("name", SCORED)
def test_the_hash_changes_with_refines_rules_on_states_and_second_measures(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    hashed, sent = gemini.measure_hash(), gemini.build_refine_prompt("RAW", None, measures=True)
    assert sent.count(getattr(gemini, name)) == 1
    monkeypatch.setattr(gemini, name, getattr(gemini, name) + " Guess.")
    assert gemini.build_refine_prompt("RAW", None, measures=True) != sent  # the text hashed is the text sent
    assert gemini.measure_hash() != hashed


def test_the_two_paragraphs_are_whole_and_stand_together() -> None:
    state, dual = (getattr(gemini, name) for name in SCORED)
    starts = [text.split(":", 1)[0].strip(" -") for text in (state, dual)]
    assert starts == ["STATE", "DUAL MEASURES"]
    after = gemini.build_refine_prompt("RAW", None).split(f"{state}\n{dual}\n")[1]
    assert after.startswith("   - Never change a number")
    assert "_CONVERSION_RULE" not in vars(gemini)


@pytest.mark.parametrize("name", UNSCORED)
def test_the_hash_ignores_the_tins_yield_and_token_text(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    hashed, sent = gemini.measure_hash(), gemini.build_refine_prompt("RAW", None, measures=True)
    monkeypatch.setattr(gemini, name, getattr(gemini, name) + " Other.")
    assert gemini.build_refine_prompt("RAW", None, measures=True) != sent
    assert gemini.measure_hash() == hashed


def test_the_text_the_hash_ignores_holds_the_yield_rules() -> None:
    assert gemini._YIELD_RULES_TEXT in gemini._TINS_RULES_TEXT


def _renamed(line: Dict[str, Any]) -> None:
    line["properties"] = {("weight" if k == "g_each" else k): v for k, v in line["properties"].items()}


def _reordered(line: Dict[str, Any]) -> None:
    line["properties"]["measure_food"] = line["properties"].pop("measure_food")


def _redescribed(line: Dict[str, Any]) -> None:
    line["properties"]["g_per_ml"]["description"] += " Guess."


@pytest.mark.parametrize("change", [_renamed, _reordered, _redescribed])
def test_the_hash_changes_with_a_fact_field(
    monkeypatch: pytest.MonkeyPatch, change: Callable[[Dict[str, Any]], None]
) -> None:
    before = gemini.measure_hash()
    real = gemini.refine_measures_schema

    def changed() -> Dict[str, Any]:
        schema = json.loads(json.dumps(real()))
        change(schema["$defs"]["StructuredIngredient"])
        return schema

    monkeypatch.setattr(gemini, "refine_measures_schema", changed)
    assert gemini.measure_hash() != before


def test_the_hash_ignores_the_schemas_other_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    before = gemini.measure_hash()
    real = gemini.refine_measures_schema

    def changed() -> Dict[str, Any]:
        schema = real()
        schema["$defs"]["StructuredIngredient"]["properties"]["name"]["description"] = "Other."
        return schema

    monkeypatch.setattr(gemini, "refine_measures_schema", changed)
    assert gemini.measure_hash() == before
