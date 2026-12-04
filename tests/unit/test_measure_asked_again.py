"""The recompute's rules: which stored line is asked again, and which reply's each or total it takes."""

from __future__ import annotations

from typing import Optional

import pytest

from recipeparser import config
from recipeparser.core.measure_facts import TakenEach, is_asked_again, settle_line, taken_each
from recipeparser.models import StructuredIngredient


def _read(text: str, amount: Optional[float], unit: Optional[str] = None, **over: object) -> StructuredIngredient:
    fields = {"id": "ing_01", "kind": "ingredient", "amount": amount, "unit": unit, "name": text,
              "fallback_string": text, "measure_food": "onion", **over}
    return StructuredIngredient(**fields)


def _held(amount: object, unit: object, each: object) -> dict:
    return {"also_amount": amount, "also_unit": unit, "also_each": each}


def test_a_count_line_with_a_new_figure_left_open_is_asked() -> None:
    read = _read("2 onions (300 g)", 2)
    assert is_asked_again(read, settle_line(read, _held(400, "g", "each")))
    assert is_asked_again(read, settle_line(read, {}))


@pytest.mark.parametrize(
    ("read", "held"),
    [
        (_read("2 onions (300 g)", 2), _held(300, "g", None)),             # open at the same figure
        (_read("2 onions (300 g each)", 2), _held(400, "g", None)),        # the words settle it
        (_read("1 cup (240 ml) milk", 1, "cup"), _held(200, "ml", None)),  # a volume line
        (_read("2 onions (300 g)", 2, measure_food=None), {}),             # due: the worker's
        (_read("2 onions", 2), _held(300, "g", "each")),                   # cleared
        (_read("2 onions (300 g)", 2, kind="heading"), {}),
        (_read("2 onions (300 g) " + "x" * config.MEASURE_LINE_CHARS, 2), {}),  # too long to send
    ],
)
def test_other_lines_are_not_asked(read: StructuredIngredient, held: dict) -> None:
    assert not is_asked_again(read, settle_line(read, held))


def test_a_line_written_once_is_not_asked_again() -> None:
    read = _read("2 onions (300 g)", 2)
    settled = settle_line(read, _held(400, "g", "each"))
    again = read.model_copy(update=settled.fields)
    assert not is_asked_again(again, settle_line(again, settled.fields))


LINE = _read("2 onions (300 g)", 2)


def test_a_reply_that_says_each_is_taken() -> None:
    got = taken_each(LINE, "onion", None, {"also_each": "each"}, None, 2, take_unknown=False)
    assert got == TakenEach("each", None)


@pytest.mark.parametrize(("unit", "amount"), [(None, 4), ("dozen", 2), ("cup", 2)])
def test_a_reply_that_counts_something_else_gives_none(unit: Optional[str], amount: float) -> None:
    got = taken_each(LINE, "onion", None, {"also_each": "each"}, unit, amount, take_unknown=False)
    assert got == TakenEach(None, "its reply counts something else")


def test_unknown_is_taken_only_when_asked_to_be() -> None:
    assert taken_each(LINE, "onion", None, {"also_each": "unknown"}, None, 2, take_unknown=False) == TakenEach(
        None, "unknown")
    assert taken_each(LINE, "onion", None, {"also_each": "unknown"}, None, 2, take_unknown=True) == TakenEach(
        "unknown", None)


@pytest.mark.parametrize("said", [None, "bogus", 5])
def test_a_reply_that_says_neither_gives_none(said: object) -> None:
    got = taken_each(LINE, "onion", None, {"also_each": said}, None, 2, take_unknown=True)
    assert got == TakenEach(None, "it says neither")


def test_with_no_food_as_text_the_guard_withholds_nothing() -> None:
    assert taken_each(LINE, None, None, {"also_each": "each"}, None, 4, take_unknown=False) == TakenEach("each", None)


def test_a_line_that_cannot_count_takes_none() -> None:
    milk = _read("1 cup (240 ml) milk", 1, "cup")
    assert taken_each(milk, "milk", None, {"also_each": "each"}, "cup", 1, take_unknown=True).each is None
