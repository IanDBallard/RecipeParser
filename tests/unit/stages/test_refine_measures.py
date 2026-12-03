"""REFINE asks as it did before the measure facts, and stores none of the AI's (Cayenne's measure facts design).

It works out a line's second measure from the line's words and the reply's pair; the facts worker asks for the rest.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from recipeparser import gemini
from recipeparser.core.measure_facts import apply_facts, due, dump_lines, read_archive_line
from recipeparser.core.stages.refine import refine
from recipeparser.models import MEASURE_FIELDS, CayenneRefinement, RecipeExtraction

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


def _also(amount: float, unit: str, each: Optional[str] = None) -> Dict[str, Any]:
    return {**NOTHING, "also_amount": amount, "also_unit": unit, "also_each": each}


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("host", [None, "taste.com.au"])
def test_refine_sends_the_plain_prompt_and_schema(host: Optional[str]) -> None:
    client = _Client(_row("1 cup flour", 1, "cup"))
    raw = _raw("1 cup flour")
    refine(raw, client, source_host=host)
    (sent,) = client.sent
    assert sent["contents"] == gemini.build_refine_prompt(raw, host)
    assert sent["config"]["response_json_schema"] == gemini.refine_json_schema()
    assert gemini._MEASURE_RULES not in sent["contents"]
    assert not [f for f in MEASURE_FIELDS if f in sent["contents"] or f in json.dumps(sent["config"])]


# ---------------------------------------------------------------------------
# The AI's facts: none, whatever the reply holds
# ---------------------------------------------------------------------------

#: Every one of these fields, as a reply could carry it, of every kind of line.
CARRIED = {"measure_food": "flour", "measure_form": "sifted", "also_each": "total", "g_per_ml": 0.5, "g_each": 40.0,
           "also_amount": 125, "also_unit": "g"}


@pytest.mark.parametrize(("line", "unit"), [("2 cups sifted flour", "cup"), ("2 g sifted flour", "g"),
                                            ("2 sifted flour", None), ("2 sacks sifted flour", "sacks")])
def test_a_fact_a_reply_carries_is_not_stored(line: str, unit: Optional[str]) -> None:
    refined = _refined(_row(line, 2, unit, **CARRIED))
    (stored,) = dump_lines(refined.structured_ingredients)
    assert {f: stored[f] for f in MEASURE_FIELDS} == NOTHING
    assert due(refined.structured_ingredients)


HUGE = pytest.param(10**400, id="huge")


@pytest.mark.parametrize("field", sorted(CARRIED))
@pytest.mark.parametrize("bad", [0, -1, 1e9, "x", True, [], {}, float("nan"), HUGE])
def test_a_stray_fact_never_costs_the_recipe(field: str, bad: Any) -> None:
    assert _facts(_row("1 cup flour", 1, "cup", **{field: bad})) == NOTHING


def test_a_replys_each_or_total_fills_nothing() -> None:
    assert _facts(_row("2 limes (60 ml)", 2, None, also_each="total")) == _also(60, "ml")


def test_a_heading_has_none() -> None:
    assert _facts(_row("Day 2 (400 g)", 2, None, kind="heading", **CARRIED)) == NOTHING


# ---------------------------------------------------------------------------
# The second measure, from the words and the pair
# ---------------------------------------------------------------------------


def test_a_measure_lines_second_measure_is_the_writers() -> None:
    row = _row("1 cup (120 g) sifted Flour", 1, "cup", converted_amount=120, converted_unit="g")
    assert _facts(row) == _also(120, "g")


def test_a_pair_the_line_writes_outside_brackets_is_the_second_measure() -> None:
    row = _row("2 cups/250 g plain flour", 2, "cups", converted_amount=250, converted_unit="g")
    assert _facts(row) == _also(250, "g")


def test_a_counts_size_is_read_from_its_words_and_is_each_items() -> None:
    assert _facts(_row("2 (5-pound) chickens", 2, None)) == _also(5, "pound", "each")


def test_a_second_measure_comes_from_the_line_and_never_from_the_reply() -> None:
    assert _facts(_row("2 onions", 2, None, also_amount=300, also_unit="g", also_each="total")) == NOTHING


def test_the_ais_own_conversion_is_no_second_measure() -> None:
    row = _row("1 cup flour", 1, "cup", converted_amount=120, converted_unit="g", is_ai_converted=True)
    assert _facts(row) == NOTHING


def test_the_pair_is_stored_beside_the_second_measure_as_before() -> None:
    row = _row("1 cup flour", 1, "cup", converted_amount=120, converted_unit="g", is_ai_converted=True, **CARRIED)
    (line,) = _refined(row).structured_ingredients
    assert (line.converted_amount, line.converted_unit, line.is_ai_converted) == (120, "g", True)


def test_a_count_put_back_by_refine_has_its_second_measure_and_is_due() -> None:
    # F-910: the amount the model left out is restored first.
    row = _row("1 (6- to 8-pound) city ham", None, None)
    assert _facts(row) == _also(8, "pound", "each")
    assert due(_refined(row).structured_ingredients)


def test_the_pair_read_is_the_one_refines_checks_leave() -> None:
    # The words give two sizes and no one measure; the pair is the size _fill_bracketed_sizes has put there.
    assert _facts(_row("1 (14-ounce) can and 1 (8-ounce) can tomatoes", 2, "can")) == _also(14, "ounce")


# ---------------------------------------------------------------------------
# What is due
# ---------------------------------------------------------------------------


def test_a_line_with_an_amount_is_due() -> None:
    assert due(_refined(_row("1 cup flour", 1, "cup")).structured_ingredients)
    heading, chickens = _row("Day 2", None, None, kind="heading"), _row("2 (5-pound) chickens", 2, None, id="ing_02")
    assert due(_refined(heading, chickens).structured_ingredients)


def test_a_list_with_no_amount_is_not_due() -> None:
    heading, salt = _row("Day 2", 2, None, kind="heading"), _row("Salt, to taste", None, None, id="ing_02")
    assert not due(_refined(heading, salt).structured_ingredients)


# ---------------------------------------------------------------------------
# A count's extra amount
# ---------------------------------------------------------------------------


def test_an_extra_amount_keeps_an_each() -> None:
    # The unit is "can", so "plus 1 extra" is not its own unit and the amount stays.
    assert _facts(_row("1 can (400 g) tomatoes, plus 1 extra", 1, "can")) == _also(400, "g", "each")
    assert _facts(_row("1 chicken (2 kg), plus 1 extra", 1, None)) == _also(2, "kg", "each")


@pytest.mark.parametrize("line", ["2 limes (60 ml), plus 1 to serve", "1 onion, plus 1 extra (300 g)"])
def test_an_extra_amount_drops_a_second_measure_that_is_not_each(line: str) -> None:
    assert _facts(_row(line, int(line[0]), None, also_each="total")) == NOTHING


def test_a_measure_lines_extra_amount_drops_its_second_measure() -> None:
    assert _facts(_row("60 g (2 oz) coconut cream, plus 100 g extra", 60, "g")) == NOTHING


# ---------------------------------------------------------------------------
# The backfill gives a stored line what REFINE gives a new one
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "amount", "unit", "pair", "each"),
    [
        ("2 limes (60 ml), plus 1 to serve", 2, None, None, None),
        ("2 limes (60 ml total), plus 1 to serve", 2, None, None, None),
        ("1 onion, plus 1 extra (300 g)", 1, None, None, None),
        ("1 onion, plus 2 to serve (300 g)", 1, None, None, None),
        ("60 g (2 oz) coconut cream, plus 100 g extra", 60, "g", None, None),
        ("1 cup/240 ml milk, plus 1 cup more", 1, "cup", (240, "ml"), None),
        ("1 chicken, 2 kg, plus 1 extra", 1, None, (2, "kg"), None),
        ("1 chicken (2 kg), plus 1 extra", 1, None, None, "each"),
        ("2 (5-pound) chickens, plus 1 extra", 2, None, None, "each"),
        ("1 (400 g) can, plus 2 to serve", 1, None, None, "each"),
        ("2 steaks, 150 g each, plus 1 extra", 2, None, None, "each"),
        ("1 onion, plus 1 extra (300 g)", 4, None, None, "kept"),  # neither its first figure nor the sum
        # Not summed: the extra is of another thing, or of another unit, or the figure is not the amount.
        ("1 can (400 g) tomatoes, plus 1 extra", 1, "can", None, "each"),
        ("2 eggs (100 g) plus 1 yolk", 2, None, None, "kept"),
        ("1 cup (200 g) sugar plus 2 tablespoons", 1, "cup", None, "kept"),
        ("2 limes (60 ml) and 1 extra", 2, None, None, "kept"),
        ("2 limes (60 ml)", 2, None, None, "kept"),
        ("a lime (60 ml), plus 1 to serve", 1, None, None, "each"),
        ("0 (60 ml) limes, plus 1 extra", 0, None, None, None),  # REFINE sums no amount of nothing
    ],
)
def test_the_backfills_second_measure_of_a_summed_line_is_refines(
    line: str, amount: float, unit: Optional[str], pair: Any, each: Optional[str]
) -> None:
    held = {} if pair is None else {"converted_amount": pair[0], "converted_unit": pair[1], "is_ai_converted": False}
    (new,) = dump_lines(_refined(_row(line, amount, unit, **held)).structured_ingredients)
    also = {f: new[f] for f in ("also_amount", "also_unit", "also_each")}
    assert (also["also_amount"] is not None, also["also_each"]) == (
        each is not None, each if each == "each" else None
    )
    # As it is stored now, its amount summed; and as an older one is, from before REFINE summed.
    for stored in ({**new, **NOTHING}, {**new, **NOTHING, **held, "amount": amount}):
        filled = apply_facts(stored, None, figure=None, keep_own=False)
        assert {f: filled[f] for f in also} == also
        assert apply_facts(filled, None, figure=None, keep_own=False) == filled


@pytest.mark.parametrize("line", ["1/0 limes (60 ml), plus 1 to serve", "2 limes (60 ml), plus 1/0 to serve"])
def test_a_figure_that_is_no_number_never_raises(line: str) -> None:
    row = {**_row(line, 2, None), **NOTHING}
    assert apply_facts(row, None, figure=None, keep_own=False)["fallback_string"] == line


def test_the_archive_readers_second_measure_is_settled_as_a_new_imports() -> None:
    """A summed line with no facts keeps only a second measure that is each item's, as REFINE leaves a new one."""
    for amount in (2, 3):  # from before REFINE summed, and summed
        stored = {**_row("2 plums (90 ml), plus 1 to serve", amount, None), **NOTHING}
        read, reread = read_archive_line(stored)
        assert [read[f] for f in ("also_amount", "also_unit", "also_each")] == [None, None, None]
        assert reread is False
        each = {**_row("2 plums (90 g each), plus 1 to serve", amount, None), **NOTHING}
        read, _ = read_archive_line(each)
        assert [read[f] for f in ("also_amount", "also_unit", "also_each")] == [90, "g", "each"]
