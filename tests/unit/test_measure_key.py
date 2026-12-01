"""The key a measure fact belongs to, and the backfill's write (Cayenne's measure facts design, *The backfill*)."""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
from decimal import Decimal
from typing import Any, Dict, Optional

import pytest

from recipeparser.config import MEASURE_LINE_CHARS
from recipeparser.core import measure_facts
from recipeparser.core.measure_facts import FactKey, apply_facts, dump_lines, fact_key, fill_dicts, key_singular
from recipeparser.core.unit_kinds import SIZE_WORDS, singular
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient
from scripts import measure_benchmark


def _line(line: str, amount: Optional[float], unit: Optional[str], **over: Any) -> StructuredIngredient:
    fields = {"id": "i", "kind": "ingredient", "name": "n", "fallback_string": line, "amount": amount, "unit": unit}
    return StructuredIngredient(**{**fields, **over})


def _key(
    amount: Optional[float], unit: Optional[str], food: str, form: Optional[str] = None, said: Optional[str] = None,
    **over: Any,
) -> Optional[FactKey]:
    return fact_key(_line(f"{amount} {unit} {food}", amount, unit, **over), food, form, said)


# ---------------------------------------------------------------------------
# key_singular
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("many", "one"),
    [
        ("halves", "half"),
        ("loaves", "loaf"),
        ("radishes", "radish"),
        ("boxes", "box"),
        ("dashes", "dash"),
        ("peaches", "peach"),
        ("sandwiches", "sandwich"),
        ("glasses", "glass"),
        ("leaves", "leaf"),
        ("bunches", "bunch"),
        ("berries", "berry"),
        ("potatoes", "potato"),
        ("cloves", "clove"),
        ("slices", "slice"),
        ("Boxes.", "box"),
        ("Halves.", "half"),
    ],
)
def test_a_plural_and_its_singular_are_one_word(many: str, one: str) -> None:
    assert key_singular(many) == key_singular(one) == one


@pytest.mark.parametrize("word", ["", ".", "egg", "eggs", "cookies", "couscous", "Oz.", "oes", "olives", "cherries"])
def test_any_other_word_is_singulars(word: str) -> None:
    assert key_singular(word) == singular(word)


def test_live_parsings_singular_is_not_moved() -> None:
    assert [singular(w) for w in ("halves", "loaves", "boxes", "glass")] == ["halve", "loave", "boxe", "glas"]


# ---------------------------------------------------------------------------
# fact_key
# ---------------------------------------------------------------------------


def test_a_key_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(FactKey("item", "onion", None, ""), "food", "x")


@pytest.mark.parametrize(
    ("amount", "unit", "food", "form", "said", "key"),
    [
        (2, "large", "onions", "large", "large", FactKey("item", "onion", "large", "")),
        (2, "large", "onions", None, None, FactKey("item", "onion", "large", "")),  # the size is then the form
        (2, None, "onions", None, "Large", FactKey("item", "onion", "large", "")),
        (2, "large", "onions", "diced", None, FactKey("item", "onion", "diced", "")),
        (2, "large", "onions", " ", None, FactKey("item", "onion", "large", "")),
        (3, None, "bananas", None, None, FactKey("item", "banana", None, "")),
        (3, "bananas", "banana", None, None, FactKey("item", "banana", None, "")),
        (3, None, "banana", None, "bananas", FactKey("item", "banana", None, "")),
        (2, "boxes", "box", None, None, FactKey("item", "box", None, "")),
        (2, None, "garlic", None, "cloves", FactKey("item", "garlic", None, "clove")),
        (2, "cloves", "garlic", None, None, FactKey("item", "garlic", None, "clove")),
        (2, "cloves", "garlic", None, " ", FactKey("item", "garlic", None, "clove")),
        (2, "Cloves.", "garlic", None, "clove", FactKey("item", "garlic", None, "clove")),
        (2, " ", "garlic", None, "cloves", FactKey("item", "garlic", None, "clove")),
        (2, "cloves", "garlic cloves", None, None, FactKey("item", "garlic clove", None, "clove")),
        (2, "loaves", "bread", None, "loaf", FactKey("item", "bread", None, "loaf")),
        (2, "glasses", "wine", None, "glass", FactKey("item", "wine", None, "glass")),
        (2, "Bay  Leaves", "bay", None, "bay leaf", FactKey("item", "bay", None, "bay leaf")),
        (1, "cup", "almonds", "sliced", None, FactKey("density", "almond", "sliced", "")),
        (1, "cup", "almonds", "sliced", "cloves", FactKey("density", "almond", "sliced", "")),
        (1, "cup", "Red   Onions", " Finely  Diced", None, FactKey("density", "red onion", "finely diced", "")),
        (1, "cup", "crémes", None, None, FactKey("density", "créme", None, "")),  # composed, NFC
        (2, "large", "onions", None, "onions", FactKey("item", "onion", "large", "")),  # both count the food itself
    ],
)
def test_the_key_of_a_line(
    amount: float, unit: Optional[str], food: str, form: Optional[str], said: Optional[str], key: FactKey
) -> None:
    assert _key(amount, unit, food, form, said) == key


@pytest.mark.parametrize(
    ("amount", "unit", "food", "said"),
    [
        (2, "heads", "garlic", "cloves"),  # two words
        (2, "large", "garlic", "cloves"),
        (2, "cloves", "garlic", "large"),
        (2, "bananas", "bananas", "bunches"),
        (None, None, "salt", None),
        (None, "cup", "flour", None),
        (0, "cup", "flour", None),
        (-1, None, "eggs", None),
        (float("nan"), None, "eggs", None),
        (2, None, "", None),  # no food: a fact of nothing
        (2, "cup", "  ", None),
        (2, "cloves", ".", None),
        (1, None, "tomatoes", "ounces"),  # a measure word is no count word
        (1, None, "flour", "cups"),
        (1, "can", "tomatoes", "oz"),
    ],
)
def test_a_line_with_no_key(amount: Optional[float], unit: Optional[str], food: str, said: Optional[str]) -> None:
    assert _key(amount, unit, food, None, said) is None


def test_a_heading_has_no_key() -> None:
    assert _key(2, None, "eggs", kind="heading") is None
    assert _key(2, None, "eggs") is not None


def test_a_weight_and_a_volume_of_one_food_and_form_share_a_key() -> None:
    assert _key(100, "g", "almonds", "sliced") == _key(1, "cup", "almond", "Sliced", "cup")
    assert _key(100, "g", "almonds", "sliced") != _key(1, "cup", "almonds")


def test_peaches_are_peach_and_cookies_are_not_cookie() -> None:
    assert _key(2, None, "peaches") == _key(1, None, "peach")
    # "ies" is a "y" to singular: the sheet's hand check names such pairs.
    assert _key(2, None, "cookies") != _key(1, None, "cookie")


def test_the_last_word_alone_is_folded() -> None:
    assert _key(2, None, "peaches halves") == FactKey("item", "peaches half", None, "")


@pytest.mark.parametrize("size", sorted(SIZE_WORDS))
def test_a_size_word_is_a_bare_count_and_the_form(size: str) -> None:
    assert _key(2, size, "onions") == FactKey("item", "onion", size, "")


def _truth_key(row: Dict[str, Any], unit: Optional[str]) -> Optional[FactKey]:
    """A truth row's key, by building a line of it: one of its count word, or one measure of it."""
    return fact_key(_line(row["food"], 1, unit), row["food"], row["form"], None)


def test_a_truth_rows_words_give_its_lines_key() -> None:
    truth = json.loads(measure_benchmark.TRUTH.read_text(encoding="utf-8"))
    cases = {(c.line, c.kind): c for c in measure_benchmark.cases(truth)}
    items = [c for c in cases.values() if c.kind == "item"]
    assert len(items) == len(truth["items"])
    for row, case in zip(truth["items"], items, strict=True):
        key = _truth_key(row, row["count_word"] or None)
        assert key is not None and key.count_word == row["count_word"], row
        line = _line(case.line, case.amount, case.unit)
        assert key == fact_key(line, row["food"], row["form"], None)
        # A line whose stored unit is null takes the reply's.
        assert key == fact_key(_line(case.line, case.amount, None), row["food"], row["form"], case.unit)
    for row in truth["densities"]:
        assert _truth_key(row, row["from"]) == _truth_key(row, "g") is not None, row


# ---------------------------------------------------------------------------
# apply_facts
# ---------------------------------------------------------------------------

ANSWER: Dict[str, object] = {"food": "flour", "form": None, "also_each": None, "g_per_ml": 0.6, "g_each": 40.0}


def _stored(line: str, amount: Any, unit: Optional[str], **over: Any) -> Dict[str, Any]:
    return {**_line(line, 1, unit).model_dump(), "amount": amount, **over}


def _applied(
    stored: Dict[str, Any], answer: Dict[str, object], figure: Optional[float] = None, keep_own: bool = False
) -> Dict[str, Any]:
    """What ``apply_facts`` changes; applied twice it is the same, and the line it was given is not touched."""
    before = copy.deepcopy(stored)
    once = apply_facts(stored, answer, figure=figure, keep_own=keep_own)
    assert stored == before
    assert apply_facts(once, answer, figure=figure, keep_own=keep_own) == once
    assert set(before) <= set(once)
    return {k: v for k, v in once.items() if k not in before or before[k] != v}


def test_a_line_takes_its_keys_figure_and_its_answers_food_and_form() -> None:
    stored = _stored("1 cup sifted flour", 1, "cup")
    assert _applied(stored, {**ANSWER, "form": "Sifted"}, 0.53) == {
        "measure_food": "flour", "measure_form": "sifted", "g_per_ml": 0.53
    }


def test_a_counted_line_takes_the_weight_of_one() -> None:
    assert _applied(_stored("2 onions", 2, None), {**ANSWER, "food": "onions"}, 110.0) == {
        "measure_food": "onions", "g_each": 110.0
    }


def test_the_figure_is_not_the_answers() -> None:
    assert _applied(_stored("1 cup flour", 1, "cup"), ANSWER) == {"measure_food": "flour"}
    assert _applied(_stored("2 onions", 2, None), {**ANSWER, "food": "onions"}) == {"measure_food": "onions"}


def test_the_figure_overwrites_the_lines_own() -> None:
    stored = _stored("1 cup flour", 1, "cup", measure_food="flour", g_per_ml=0.6)
    assert _applied(stored, ANSWER, 0.53) == {"g_per_ml": 0.53}
    assert _applied(stored, {}, 0.53) == {"g_per_ml": 0.53}


def test_no_figure_leaves_the_stored_one() -> None:
    stored = _stored("1 cup flour", 1, "cup", measure_food="flour", g_per_ml=0.7)
    assert _applied(stored, ANSWER) == {}


def test_a_figure_has_four_figures() -> None:
    assert _applied(_stored("1 cup flour", 1, "cup"), ANSWER, 0.530719)["g_per_ml"] == 0.5307


CAN = ("1 can (14.5 oz) tomatoes", 1, "can")
TOMATOES: Dict[str, object] = {"food": "tomatoes", "form": None, "also_each": "total", "g_per_ml": 1.0, "g_each": 411.0}
OF_THE_CAN = {"also_amount": 14.5, "also_unit": "oz", "also_each": "each", "measure_food": "tomatoes"}


def test_a_line_that_keeps_its_own_takes_its_answers_figure_and_not_its_keys() -> None:
    assert _applied(_stored(*CAN), TOMATOES, 400.0, keep_own=True) == {**OF_THE_CAN, "g_each": 411.0}
    assert _applied(_stored(*CAN), TOMATOES, None, keep_own=True) == {**OF_THE_CAN, "g_each": 411.0}
    assert _applied(_stored(*CAN), TOMATOES, 400.0) == {**OF_THE_CAN, "g_each": 400.0}


def test_a_line_that_keeps_its_own_keeps_a_stored_figure() -> None:
    stored = _stored(*CAN, measure_food="tomatoes", g_each=420)
    assert "g_each" not in _applied(stored, TOMATOES, 400.0, keep_own=True)


@pytest.mark.parametrize("keep_own", [True, False])
def test_a_fact_a_line_cannot_hold_is_dropped(keep_own: bool) -> None:
    bad: Dict[str, object] = {**ANSWER, "g_per_ml": 50.0, "g_each": 40.0}
    assert _applied(_stored("1 cup flour", 1, "cup"), bad, 99.0, keep_own) == {"measure_food": "flour"}
    many: Dict[str, object] = {**ANSWER, "food": "onions", "g_each": 1e6}
    assert _applied(_stored("2 onions", 2, None), many, 1e6, keep_own) == {"measure_food": "onions"}
    assert _applied(_stored("0 cups flour", 0, "cup"), ANSWER, 0.53, keep_own) == {"measure_food": "flour"}


@pytest.mark.parametrize("figure", [0.0, -1.0, float("nan"), float("inf"), 10**400, True])
def test_a_figure_out_of_range_is_dropped_and_the_stored_one_stays(figure: Any) -> None:
    stored = _stored("1 cup flour", 1, "cup", g_per_ml=0.7)
    changed = _applied(stored, ANSWER, figure)
    assert changed == {"measure_food": "flour"}


def test_a_figure_the_serialiser_would_refuse_is_never_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # The checks drop these first; this is the last one, so the checks are made to fail.
    bad = measure_facts.LineFacts("flour", None, 99.0, 40.0, None)
    monkeypatch.setattr(measure_facts, "facts_of", lambda *a: bad)
    for over in ({}, {"g_per_ml": 0.7}):
        stored = _stored("1 cup flour", 1, "cup", **over)
        assert _applied(stored, ANSWER, 0.53) == {"measure_food": "flour"}


def test_an_empty_food_and_form_are_replaced() -> None:
    stored = _stored("1 cup sifted flour", 1, "cup", measure_food="", measure_form="")
    assert _applied(stored, {**ANSWER, "form": "sifted"}, 0.53) == {
        "measure_food": "flour", "measure_form": "sifted", "g_per_ml": 0.53
    }
    assert _applied(stored, {}) == {}  # no answer: as read, and not null


def test_a_workers_food_form_and_key_are_kept_and_its_figure_replaced() -> None:
    stored = _stored("1 cup sliced blanched almonds", 1, "cup", measure_food="almonds", measure_form="sliced",
                     g_per_ml=0.5)
    answer: Dict[str, object] = {"food": "blanched almonds", "form": "blanched", "g_per_ml": 0.4}
    assert _applied(stored, answer, 0.39) == {"g_per_ml": 0.39}
    after = StructuredIngredient.model_validate(apply_facts(stored, answer, figure=0.39, keep_own=False))
    key = fact_key(after, after.measure_food or "", after.measure_form, None)
    assert key == FactKey("density", "almond", "sliced", "")


@pytest.mark.parametrize("answer", [{}, {"form": None, "g_per_ml": 0.5}])
def test_a_line_whose_answer_names_no_food_is_settled(answer: Dict[str, object]) -> None:
    assert _applied(_stored("1 cup flour", 1, "cup"), answer) == {"measure_food": ""}
    assert _applied(_stored("1 cup flour", 1, "cup"), answer, 0.53) == {"measure_food": "", "g_per_ml": 0.53}


def test_a_food_the_line_does_not_write_is_the_lines_own_words() -> None:
    assert _applied(_stored("1 cup plain flour", 1, "cup"), {"food": "spelt"}) == {"measure_food": "plain flour"}


def test_the_writers_second_measure_is_added_where_there_is_none() -> None:
    pair = {"converted_amount": 200, "converted_unit": "g"}
    stored = _stored("1 cup/200 g flour", 1, "cup", **pair)
    assert _applied(stored, {}) == {"also_amount": 200, "also_unit": "g", "measure_food": ""}
    by_the_ai = {**stored, "is_ai_converted": True}
    assert _applied(by_the_ai, {}) == {"measure_food": ""}


def test_the_second_measure_is_the_archive_readers() -> None:
    stored = _stored(*CAN)
    reader = measure_facts.from_old_pair(stored)
    written = apply_facts(stored, {}, figure=None, keep_own=False)
    assert [written[n] for n in measure_facts._ALSO] == [reader[n] for n in measure_facts._ALSO] == [14.5, "oz", "each"]


@pytest.mark.parametrize("held", [{"also_amount": 400}, {"also_unit": "g"}, {"also_each": "total"},
                                  {"also_amount": 400, "also_unit": "g", "also_each": "total"}])
def test_a_stored_second_measure_is_kept(held: Dict[str, Any]) -> None:
    changed = _applied(_stored(*CAN, **held), TOMATOES)
    assert not set(changed) & set(measure_facts._ALSO)


def test_an_answer_fills_a_null_each_beside_a_second_measure_and_nothing_else() -> None:
    limes: Dict[str, object] = {"food": "limes", "also_each": "total"}
    bare = _stored("2 limes (60 ml)", 2, None)
    added = {"also_amount": 60, "also_unit": "ml", "also_each": "total", "measure_food": "limes"}
    assert _applied(bare, limes) == added  # beside one just added
    held = {**bare, "also_amount": 60, "also_unit": "ml"}
    assert _applied(held, limes) == {"also_each": "total", "measure_food": "limes"}
    for said in ("each", "unknown"):
        assert _applied({**held, "also_each": said}, limes) == {"measure_food": "limes"}
    assert _applied(_stored("2 limes", 2, None), limes) == {"measure_food": "limes"}
    flour: Dict[str, object] = {"food": "flour", "also_each": "total"}
    assert "also_each" not in _applied(_stored("1 cup (120 g) flour", 1, "cup"), flour)


def test_a_pair_of_zero_is_no_second_measure() -> None:
    for pair in ({"converted_amount": 0, "converted_unit": "g"}, {"converted_amount": 0.0, "converted_unit": "ml"}):
        assert _applied(_stored("1 cup/0 g flour", 1, "cup", **pair), {}) == {"measure_food": ""}


def test_missing_keys_are_read_as_null_and_only_what_is_written_is_added() -> None:
    bare = {k: v for k, v in _stored(*CAN).items() if k not in MEASURE_FIELDS}
    assert _applied(bare, TOMATOES, 400.0) == {**OF_THE_CAN, "g_each": 400.0}
    flour = {k: v for k, v in _stored("1 cup flour", 1, "cup").items() if k not in MEASURE_FIELDS}
    assert _applied(flour, ANSWER) == {"measure_food": "flour"}
    for absent in ("state", "converted_amount", "converted_unit", "is_ai_converted", "line_index", "unit", "amount"):
        one = {k: v for k, v in _stored("2 limes (60 ml)", 2, None).items() if k != absent}
        assert absent not in apply_facts(one, ANSWER, figure=None, keep_own=False)


def test_a_string_amount_gains_what_the_words_give() -> None:
    stored = _stored(CAN[0], "1", CAN[2])
    assert _applied(stored, TOMATOES, 400.0) == {**OF_THE_CAN, "g_each": 400.0}
    assert apply_facts(stored, TOMATOES, figure=400.0, keep_own=False)["amount"] == "1"


REFUSED = [
    _stored("a couple of eggs", "a couple", None),
    _stored("1 cup flour", 1, "cup", kind="note"),
    _stored("1 cup flour", 1, "cup", state="thick"),
    {**_stored("1 cup flour", 1, "cup"), "unit": 5},
    {"amount": 1, "unit": "cup"},
    {},
]


@pytest.mark.parametrize("stored", REFUSED, ids=lambda _: "")
def test_a_line_the_model_refuses_is_returned_as_read(stored: Dict[str, Any]) -> None:
    assert _applied(stored, ANSWER, 0.53) == {}
    assert apply_facts(stored, ANSWER, figure=0.53, keep_own=True) is not stored


def test_a_heading_is_returned_equal() -> None:
    heading = _stored("2 limes (60 ml)", 2, None, kind="heading")
    assert _applied(heading, {"food": "limes", "also_each": "total"}, 67.0) == {}
    assert _applied(heading, {"food": "limes", "g_each": 67.0}, None, keep_own=True) == {}


@pytest.mark.parametrize(
    "stored",
    [
        _stored("salt to taste", None, None),
        _stored("", 1, "cup"),
        _stored(" \n", 1, "cup"),
        _stored("1 cup flour".ljust(MEASURE_LINE_CHARS + 1, "x"), 1, "cup"),
    ],
    ids=["no amount", "blank", "spaces", "too long"],
)
def test_a_line_nobody_can_ask_about_is_returned_equal(stored: Dict[str, Any]) -> None:
    # What the facts worker never asks or settles (``due``), the backfill does not either.
    assert fill_dicts([stored], {0: ANSWER}) == [stored]
    assert _applied(stored, ANSWER, 0.53) == {}
    assert _applied(stored, ANSWER, 0.53, keep_own=True) == {}


def test_every_other_key_is_as_read() -> None:
    exact = {
        "converted_amount": Decimal("78.123456789012345"), "converted_unit": "g",
        "is_ai_converted": True, "state": None, "odd": [1, {"a": Decimal("1.0")}], "line_index": 3, "name": " N ",
        "g_each": Decimal("12.34567890123456789"),
    }
    stored = _stored("1/3 cup flour", Decimal("0.33333333333333331"), "cup", **exact)
    written = apply_facts(stored, ANSWER, figure=0.53, keep_own=False)
    assert {k: v for k, v in written.items() if k not in ("g_per_ml", "measure_food")} == {
        k: v for k, v in stored.items() if k not in ("g_per_ml", "measure_food")
    }
    assert all(written[k] is stored[k] for k in (*exact, "amount"))
    assert str(written["g_each"]) == "12.34567890123456789"


def test_numbers_read_as_decimals_are_read_and_an_equal_figure_is_left_as_read() -> None:
    # The backfill reads stored numbers as Decimal, so that they are written back to the last digit.
    can = _stored(CAN[0], Decimal("1.0"), CAN[2])
    assert _applied(can, TOMATOES, 400.0) == {**OF_THE_CAN, "g_each": 400.0}
    for same in (Decimal("0.530"), Decimal("0.53000000000000003"), 0.53):
        flour = _stored("1 cup flour", Decimal("1.0"), "cup", measure_food="flour", g_per_ml=same)
        assert apply_facts(flour, ANSWER, figure=0.53, keep_own=False)["g_per_ml"] is same
    for other in (Decimal("0.531"), True, "0.53", 1, 10**400, Decimal("NaN")):
        flour = _stored("1 cup flour", 1, "cup", measure_food="flour", g_per_ml=other)
        assert apply_facts(flour, ANSWER, figure=0.53, keep_own=False)["g_per_ml"] == 0.53


def test_true_is_not_one() -> None:
    stored = _stored("1 cup water", 1, "cup", measure_food="water", g_per_ml=True)
    assert apply_facts(stored, {}, figure=1.0, keep_own=False)["g_per_ml"] is not True


def test_what_is_written_is_what_the_serialiser_takes() -> None:
    for stored, answer, figure in (
        (_stored(*CAN), TOMATOES, 400.0), (_stored("1 cup flour", 1, "cup"), ANSWER, 0.53),
        (_stored("2 limes (60 ml)", 2, None), {"food": "limes", "also_each": "each"}, 67.0),
    ):
        written = apply_facts(stored, answer, figure=figure, keep_own=False)
        assert dump_lines([StructuredIngredient.model_validate(written)]) == [written]


def test_a_dropped_fact_is_logged_by_no_word_of_its_line(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        apply_facts(_stored("1 cup secret flour", 1, "cup"), {**ANSWER, "form": "hidden"}, figure=99.0, keep_own=False)
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "dropped form" in said and "dropped g_per_ml" in said
    assert "secret" not in said and "hidden" not in said and "g_each" not in said
