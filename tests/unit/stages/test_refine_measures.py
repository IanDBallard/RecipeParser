"""REFINE asks for the measure facts and works them out (Cayenne's measure facts design, step 2)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from recipeparser import gemini
from recipeparser.core.measure_facts import due, dump_lines
from recipeparser.core.stages.refine import refine
from recipeparser.models import MEASURE_FIELDS, CayenneRefinement, RecipeExtraction, StructuredIngredient

NOTHING = dict.fromkeys(MEASURE_FIELDS)


class _Client:
    """A model that replies with these ingredient rows and keeps what it was sent."""

    def __init__(self, *rows: Dict[str, Any]) -> None:
        self.sent: List[Dict[str, Any]] = []
        reply = {"title": "t", "base_servings": None, "structured_ingredients": rows, "tokenized_directions": []}
        text = json.dumps(reply)

        def generate_content(**kwargs: Any) -> Any:
            self.sent.append(kwargs)
            return SimpleNamespace(text=text, usage_metadata=None, candidates=[])

        self.models = SimpleNamespace(generate_content=generate_content)


def _row(line: str, amount: Optional[float], unit: Optional[str], **over: Any) -> Dict[str, Any]:
    row = {"id": "ing_01", "kind": "ingredient", "name": "n", "fallback_string": line, "amount": amount, "unit": unit}
    return {**row, **over}


def _answered(line: str, amount: Optional[float], unit: Optional[str], food: Any, **over: Any) -> Dict[str, Any]:
    """A row that holds every key the schema requires."""
    blank = {"measure_form": None, "also_each": None, "g_per_ml": None, "g_each": None}
    return _row(line, amount, unit, measure_food=food, **{**blank, **over})


def _raw(*lines: str) -> RecipeExtraction:
    return RecipeExtraction(name="t", ingredients=list(lines), directions=["Mix."])


def _refined(*rows: Dict[str, Any]) -> CayenneRefinement:
    """The lines as stored, so that every one of them passes the serialiser too."""
    refined = refine(_raw(*(r["fallback_string"] for r in rows)), _Client(*rows))
    dump_lines(refined.structured_ingredients)
    return refined


def _facts(row: Dict[str, Any]) -> Dict[str, Any]:
    (line,) = _refined(row).structured_ingredients
    return {f: getattr(line, f) for f in MEASURE_FIELDS}


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", [None, "taste.com.au"])
def test_refine_sends_the_prompt_and_schema_that_were_scored(host: Optional[str]) -> None:
    client = _Client(_row("1 cup flour", 1, "cup"))
    raw = _raw("1 cup flour")
    refine(raw, client, source_host=host)
    (sent,) = client.sent
    assert sent["contents"] == gemini.build_refine_prompt(raw, host, measures=True)
    assert sent["config"]["response_json_schema"] == gemini.refine_measures_schema()


# ---------------------------------------------------------------------------
# What is worked out
# ---------------------------------------------------------------------------


def test_a_measure_lines_answer_is_stored_with_its_second_measure() -> None:
    row = _answered("1 cup (120 g) sifted Flour", 1, "cup", "Flour", measure_form="sifted", g_per_ml=0.50719,
                    converted_amount=120, converted_unit="g")
    assert _facts(row) == {**NOTHING, "also_amount": 120, "also_unit": "g", "measure_food": "flour",
                           "measure_form": "sifted", "g_per_ml": 0.5072}


def test_a_counts_size_is_read_from_its_words_and_is_each_items() -> None:
    row = _answered("2 (5-pound) chickens", 2, None, "chickens", also_each="total", g_each=2268)
    assert _facts(row) == {**NOTHING, "also_amount": 5, "also_unit": "pound", "also_each": "each",
                           "measure_food": "chickens", "g_each": 2268}


@pytest.mark.parametrize("each", ["total", "each", "unknown", None, "both"])
def test_the_answers_each_or_total_fills_what_the_words_do_not_settle(each: Any) -> None:
    facts = _facts(_answered("2 limes (60 ml)", 2, None, "limes", also_each=each, g_each=67))
    assert (facts["also_amount"], facts["also_unit"]) == (60, "ml")
    assert facts["also_each"] == (None if each == "both" else each)


def test_a_second_measure_comes_from_the_line_and_never_from_the_reply() -> None:
    row = _answered("2 onions", 2, None, "onions", also_amount=300, also_unit="g", also_each="total", g_each=150)
    assert _facts(row) == {**NOTHING, "measure_food": "onions", "g_each": 150}


def test_the_ais_own_conversion_is_no_second_measure() -> None:
    row = _answered("1 cup flour", 1, "cup", "flour", g_per_ml=0.5,
                    converted_amount=120, converted_unit="g", is_ai_converted=True)
    assert _facts(row) == {**NOTHING, "measure_food": "flour", "g_per_ml": 0.5}


def test_the_pair_is_stored_beside_the_facts_as_before() -> None:
    row = _answered("1 cup flour", 1, "cup", "flour", g_per_ml=0.5,
                    converted_amount=120, converted_unit="g", is_ai_converted=True)
    (line,) = _refined(row).structured_ingredients
    assert (line.converted_amount, line.converted_unit, line.is_ai_converted) == (120, "g", True)


def test_a_count_put_back_by_refine_holds_its_facts() -> None:
    # F-910: the amount the model left out is restored first, and a fact needs one.
    row = _answered("1 (6- to 8-pound) city ham", None, None, "city ham", g_each=3100)
    assert _facts(row) == {**NOTHING, "also_amount": 8, "also_unit": "pound", "also_each": "each",
                           "measure_food": "city ham", "g_each": 3100}


def test_the_pair_read_is_the_one_refines_checks_leave() -> None:
    # The words give two sizes and no one measure; the pair is the size _fill_bracketed_sizes has put there.
    row = _answered("1 (14-ounce) can and 1 (8-ounce) can tomatoes", 2, "can", "tomatoes", also_each="unknown")
    assert _facts(row) == {**NOTHING, "also_amount": 14, "also_unit": "ounce", "also_each": "unknown",
                           "measure_food": "tomatoes"}


def test_a_heading_has_none() -> None:
    row = _answered("Day 2 (400 g)", 2, None, "day", kind="heading", also_each="total", g_each=9)
    assert _facts(row) == NOTHING


# ---------------------------------------------------------------------------
# A row's own line, and no line_index
# ---------------------------------------------------------------------------


def test_each_rows_facts_are_checked_against_its_own_line() -> None:
    rows = [
        _answered("1 cup milk", 1, "cup", "flour", id="ing_01", line_index=1, g_per_ml=1.03),
        _answered("1 cup flour", 1, "cup", "flour", id="ing_02", line_index=0, g_per_ml=0.5),
    ]
    milk, flour = _refined(*rows).structured_ingredients
    assert (milk.measure_food, milk.g_per_ml) == ("milk", 1.03)  # a word of another line: its own text instead
    assert (flour.measure_food, flour.g_per_ml) == ("flour", 0.5)


@pytest.mark.parametrize("index", [None, 99])
def test_a_row_with_no_line_index_keeps_its_facts(index: Optional[int]) -> None:
    row = _answered("1 cup flour", 1, "cup", "flour", g_per_ml=0.5, line_index=index)
    (line,) = _refined(row).structured_ingredients
    assert line.line_index is None
    assert (line.measure_food, line.g_per_ml) == ("flour", 0.5)


# ---------------------------------------------------------------------------
# A row that was not answered
# ---------------------------------------------------------------------------


def test_a_row_without_the_keys_has_null_facts_and_is_due() -> None:
    refined = _refined(_row("1 cup flour", 1, "cup"))
    assert {f: getattr(refined.structured_ingredients[0], f) for f in MEASURE_FIELDS} == NOTHING
    assert due(refined.structured_ingredients)


def test_a_row_without_the_food_stays_due_and_keeps_its_figure() -> None:
    refined = _refined(_row("1 cup flour", 1, "cup", g_per_ml=0.5))
    (line,) = refined.structured_ingredients
    assert (line.measure_food, line.g_per_ml) == (None, 0.5)
    assert due(refined.structured_ingredients)


@pytest.mark.parametrize("food", [None, "", "spelt", 7, ["flour"]])
def test_a_food_the_line_does_not_write_is_the_lines_own_words(food: Any) -> None:
    refined = _refined(_answered("1 cup plain flour", 1, "cup", food))
    assert refined.structured_ingredients[0].measure_food == "plain flour"
    assert not due(refined.structured_ingredients)


# ---------------------------------------------------------------------------
# A bad fact costs itself
# ---------------------------------------------------------------------------


HUGE = pytest.param(10**400, id="huge")


@pytest.mark.parametrize("bad", [0, -1, 1e9, "0.5", True, [], {}, HUGE, float("nan"), float("inf")])
@pytest.mark.parametrize("field", ["g_per_ml", "g_each"])
def test_a_bad_figure_costs_itself(field: str, bad: Any) -> None:
    line, unit = ("1 cup flour", "cup") if field == "g_per_ml" else ("1 flour", None)
    facts = _facts(_answered(line, 1, unit, "flour", **{field: bad}))
    assert facts == {**NOTHING, "measure_food": "flour"}


@pytest.mark.parametrize("form", ["sifted", 3, {}, "flour\x00", "\ud800"])
def test_a_bad_form_costs_itself(form: Any) -> None:
    facts = _facts(_answered("1 cup flour", 1, "cup", "flour", measure_form=form, g_per_ml=0.5))
    assert facts == {**NOTHING, "measure_food": "flour", "g_per_ml": 0.5}


def test_a_food_no_database_can_hold_is_the_lines_own_words() -> None:
    assert _facts(_answered("1 cup flour", 1, "cup", "flour\x00"))["measure_food"] == "flour"


def test_a_fact_of_the_wrong_kind_is_dropped() -> None:
    assert _facts(_answered("1 cup flour", 1, "cup", "flour", g_each=120))["g_each"] is None
    assert _facts(_answered("2 onions", 2, None, "onions", g_per_ml=0.5))["g_per_ml"] is None


# ---------------------------------------------------------------------------
# A count's extra amount
# ---------------------------------------------------------------------------


def test_an_extra_amount_keeps_the_ais_facts_and_an_each() -> None:
    facts = _facts(_answered("1 can (400 g) tomatoes, plus 1 extra", 1, "can", "tomatoes", also_each="total",
                             g_each=400))
    # The unit is "can", so "plus 1 extra" is not its own unit and the amount stays.
    assert (facts["also_amount"], facts["also_each"], facts["g_each"]) == (400, "each", 400)
    facts = _facts(_answered("1 chicken (2 kg), plus 1 extra", 1, None, "chicken", also_each="total", g_each=2000))
    assert (facts["also_amount"], facts["also_unit"], facts["also_each"]) == (2, "kg", "each")
    assert facts["g_each"] == 2000


@pytest.mark.parametrize("each", ["total", "unknown", None])
@pytest.mark.parametrize("line", ["2 limes (60 ml), plus 1 to serve", "1 onion, plus 1 extra (300 g)"])
def test_an_extra_amount_drops_a_second_measure_that_is_not_each(line: str, each: Optional[str]) -> None:
    food = "limes" if "limes" in line else "onion"
    facts = _facts(_answered(line, int(line[0]), None, food, also_each=each, g_each=67))
    assert facts == {**NOTHING, "measure_food": food, "g_each": 67}


def test_a_measure_lines_extra_amount_drops_its_second_measure() -> None:
    row = _answered("60 g (2 oz) coconut cream, plus 100 g extra", 60, "g", "coconut cream", g_per_ml=0.97)
    assert _facts(row) == {**NOTHING, "measure_food": "coconut cream", "g_per_ml": 0.97}


def test_the_reply_is_returned_unchecked_by_the_call_itself() -> None:
    # refine() is the one place the facts are worked out; the call only parses.
    result = gemini.refine_recipe_for_cayenne(_raw("1 cup flour"), _Client(_answered("1 cup flour", 1, "cup", "flour")))
    assert result is not None
    (line,) = result.structured_ingredients
    assert isinstance(line, StructuredIngredient) and "measure_food" in line.model_fields_set
