"""A line read again is settled against what it held (measure facts step 5 design, goal 2)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Optional

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.measure_facts import (
    _settled_second_measure,
    carry_facts,
    is_counted,
    read_archive_line,
    settle_against_held,
    settle_line,
    work_out,
)
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)


def _line(text: str, amount: Optional[float], unit: Optional[str] = None, **facts: object) -> StructuredIngredient:
    return StructuredIngredient(
        id="ing_01", kind="ingredient", amount=amount, unit=unit, name=text, fallback_string=text, **facts
    )


def _held(amount: object, unit: object, each: object) -> Dict[str, object]:
    return {"also_amount": amount, "also_unit": unit, "also_each": each}


def _as_tuple(got: Dict[str, object]) -> tuple:
    assert set(got) == {"also_amount", "also_unit", "also_each"}
    return got["also_amount"], got["also_unit"], got["also_each"]


def test_an_unchanged_figure_keeps_the_held_each() -> None:
    held = _held(300, "g", "each")
    got = settle_against_held(_line("2 onions (300 g)", 2), held, _BASE)
    assert got["also_amount"] is held["also_amount"]
    assert got["also_unit"] is held["also_unit"]
    assert got["also_each"] is held["also_each"]


def test_a_figure_within_the_tolerance_is_unchanged() -> None:
    held = _held(300.0001, "g.", "total")
    got = settle_against_held(_line("2 onions (300 g)", 2), held, _BASE)
    assert got["also_amount"] is held["also_amount"] and got["also_unit"] is held["also_unit"]
    assert got["also_each"] == "total"


def test_a_changed_figure_opens_each_or_total() -> None:
    got = settle_against_held(_line("2 onions (400 g)", 2), _held(300, "g", "each"), _BASE)
    assert _as_tuple(got) == (400, "g", None)


def test_the_same_figure_in_another_unit_is_a_change() -> None:
    got = settle_against_held(_line("2 onions (300 oz)", 2), _held(300, "g", "each"), _BASE)
    assert _as_tuple(got) == (300, "oz", None)


def test_the_words_settle_over_the_held_value() -> None:
    got = settle_against_held(_line("2 onions (300 g in total)", 2), _held(300, "g", "each"), _BASE)
    assert _as_tuple(got) == (300, "g", "total")
    assert _as_tuple(settle_against_held(_line("2 onions (400 g each)", 2), _held(300, "g", "total"), _BASE)) == (
        400, "g", "each")


def test_no_figure_in_the_words_is_no_second_measure() -> None:
    assert _as_tuple(settle_against_held(_line("2 onions", 2), _held(300, "g", "each"), _BASE)) == (None, None, None)
    heading = _line("ONIONS (300 g)", None).model_copy(update={"kind": "heading"})
    assert _as_tuple(settle_against_held(heading, _held(300, "g", None), _BASE)) == (None, None, None)


def test_nothing_held_takes_the_words() -> None:
    assert _as_tuple(settle_against_held(_line("2 onions (300 g)", 2), {}, _BASE)) == (300, "g", None)
    assert _as_tuple(settle_against_held(_line("2 (5-pound) chickens", 2), {}, _BASE)) == (5, "pound", "each")


@pytest.mark.parametrize(
    "held",
    [
        _held("300", "g", "each"),
        _held(300, 5, "each"),
        _held(Decimal("NaN"), "g", "each"),
        _held(float("nan"), "g", "each"),
        _held(float("inf"), "g", "each"),
        _held(True, "g", "each"),
        _held(300, None, "each"),
        _held(None, "g", "each"),
        _held(300, "\x00g", "each"),
        _held(10**400, "g", "each"),
        _held(["300"], {"g": 1}, ["each"]),
    ],
)
def test_unreadable_held_values_never_raise(held: Dict[str, Any]) -> None:
    """An unreadable held figure or unit counts as nothing held: the words alone, each or total open."""
    assert _as_tuple(settle_against_held(_line("2 onions (300 g)", 2), held, _BASE)) == (300, "g", None)


def test_an_unreadable_held_each_is_no_each() -> None:
    got = settle_against_held(_line("2 onions (300 g)", 2), _held(300, "g", "both"), _BASE)
    assert _as_tuple(got) == (300, "g", None)
    assert _as_tuple(settle_against_held(_line("2 onions (300 g)", 2), _held(300, "g", "unknown"), _BASE)) == (
        300, "g", "unknown")


def test_a_finite_decimal_held_is_read_as_its_number() -> None:
    got = settle_against_held(_line("2 onions (300 g)", 2), _held(Decimal("300"), "g", "each"), _BASE)
    assert _as_tuple(got) == (300, "g", "each")
    assert isinstance(got["also_amount"], float)


def test_the_held_mapping_is_not_changed() -> None:
    held = _held(300, "g", "each")
    settle_against_held(_line("2 onions (400 g)", 2), held, _BASE)
    assert held == _held(300, "g", "each")


# ---------------------------------------------------------------------------
# Regeneration (Review Focus 5)
# ---------------------------------------------------------------------------


def _stored(text: str, amount: float, **facts: object) -> Dict[str, object]:
    return _line(text, amount, None, **facts).model_dump()


def _fresh(text: str, amount: float) -> StructuredIngredient:
    fresh = _line(text, amount, None)
    work_out(fresh, _BASE)
    return fresh


def test_a_regenerated_figure_that_changed_does_not_carry_each() -> None:
    stored = [_stored("2 onions (300 g)", 2, also_amount=300, also_unit="g", also_each="each",
                      measure_food="onions", g_each=150)]
    (out,) = carry_facts([_fresh("2 onions (400 g)", 2)], stored, _BASE)
    assert (out.also_amount, out.also_unit, out.also_each) == (400, "g", None)


def test_a_matched_line_whose_figure_moved_carries_its_facts_and_not_its_each() -> None:
    """The same words, matched, whose stored second measure is not the words' figure: the facts carry, each opens."""
    stored = [_stored("2 onions (400 g)", 2, also_amount=300, also_unit="g", also_each="each",
                      measure_food="onions", g_each=150)]
    (out,) = carry_facts([_fresh("2 onions (400 g)", 2)], stored, _BASE)
    assert (out.also_amount, out.also_unit, out.also_each) == (400, "g", None)
    assert (out.measure_food, out.g_each) == ("onions", 150)


def test_a_regenerated_figure_that_did_not_change_carries_each() -> None:
    stored = [_stored("2 onions (300 g)", 2, also_amount=300, also_unit="g", also_each="each", measure_food="onions")]
    (out,) = carry_facts([_fresh("3 onions (300 g)", 3)], stored, _BASE)
    assert (out.also_amount, out.also_unit, out.also_each) == (300, "g", "each")


def test_a_regenerated_line_whose_words_settle_it_takes_the_words() -> None:
    stored = [_stored("2 onions (300 g)", 2, also_amount=300, also_unit="g", also_each="each", measure_food="onions")]
    (out,) = carry_facts([_fresh("2 onions (300 g in total)", 2)], stored, _BASE)
    assert out.also_each == "total"


def test_words_that_say_what_was_held_return_the_held_each() -> None:
    held = _held(300, "g", "each")
    got = settle_against_held(_line("2 onions (300 g each)", 2), held, _BASE)
    assert all(got[name] is held[name] for name in held)

ALSO = ("also_amount", "also_unit", "also_each")


@pytest.mark.parametrize(
    ("text", "held", "outcome"),
    [
        ("2 onions (300 g)", _held(300, "g", "each"), "unchanged"),
        ("2 onions (300 g)", _held(Decimal("300.0"), "g", "each"), "unchanged"),
        ("2 onions (300 g)", _held(300.0001, "g.", "total"), "unchanged"),
        ("2 onions (300 g)", {}, "gained"),
        ("2 onions (300 g)", _held(None, None, None), "gained"),
        ("2 onions (400 g)", _held(300, "g", "each"), "figure or unit changed"),
        ("2 onions (300 oz)", _held(300, "g", "each"), "figure or unit changed"),
        ("2 onions (300 g in total)", _held(300, "g", "each"), "each or total changed"),
        ("2 onions", _held(300, "g", "each"), "cleared"),
        ("2 onions", {}, "unchanged"),
    ],
)
def test_a_line_is_settled_with_its_outcome(text: str, held: Dict[str, object], outcome: str) -> None:
    got = settle_line(_line(text, 2), held, _BASE)
    assert got.outcome == outcome
    assert got.fields == settle_against_held(_line(text, 2), held, _BASE)


@pytest.mark.parametrize(
    ("text", "amount", "unit"),
    [("2 onions (300 g)", 2, None), ("2 (5-pound) chickens", 2, None), ("2 onions", 2, None),
     ("1 cup (240 ml) milk", 1, "cup")],
)
def test_nothing_held_is_the_words_as_a_new_import_stores_them(text: str, amount: float, unit: Optional[str]) -> None:
    read = _line(text, amount, unit)
    words = _settled_second_measure(read, _BASE)
    assert settle_line(read, {}, _BASE).fields == {name: words.get(name) for name in ALSO}


def test_restore_flags_only_a_held_second_measure_that_moved() -> None:
    base = _line("2 onions (400 g)", 2).model_dump()
    assert read_archive_line({**base, **_held(300, "g", "each")})[1] is True
    assert read_archive_line({**base, **_held(400, "g", "each")})[1] is False
    assert read_archive_line({**base, **_held(Decimal("400"), "g", "each")})[1] is False  # by value
    assert read_archive_line({**base, **dict.fromkeys(MEASURE_FIELDS), "measure_food": "onion"})[1] is False


@pytest.mark.parametrize(
    ("unit", "amount", "counted"),
    [(None, 2, True), ("clove", 2, True), ("cup", 2, False), ("g", 2, False), (None, 0, False),
     (None, None, False), (None, -1, False)],
)
def test_the_counted_test(unit: Optional[str], amount: Optional[float], counted: bool) -> None:
    assert is_counted(unit, amount) is counted
