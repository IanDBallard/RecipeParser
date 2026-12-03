"""A line's second measure, its facts, and the one serialiser (Cayenne's measure facts design, step 2)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pytest

from recipeparser import config, gemini
from recipeparser.core import measure_facts
from recipeparser.core.measure_facts import (
    LineFacts,
    also_measure,
    check_facts,
    due,
    due_dicts,
    dump_lines,
    facts_of,
    fill_dict,
    fill_dicts,
    settle_measures,
)
from recipeparser.core.measure_words import normalise_food, writes_measure
from recipeparser.core.stages.refine import _normalise_headings, _sum_extra_amounts
from recipeparser.exceptions import MeasureFactsError, RecipeParserError
from recipeparser.models import MEASURE_FIELDS, CayenneRefinement, StructuredIngredient

Pair = Tuple[Optional[float], Optional[str], bool]
none: Pair = (None, None, False)


def _line(line: str, amount: Optional[float], unit: Optional[str], **over: Any) -> StructuredIngredient:
    fields = {"id": "i", "kind": "ingredient", "name": "n", "fallback_string": line, "amount": amount, "unit": unit}
    return StructuredIngredient(**{**fields, **over})


def _each(line: str, unit: Optional[str], amount: float, said: Any) -> Optional[str]:
    """The each-or-total stored for a line REFINE has settled, once an answer says this of it."""
    settled = _line(line, amount, unit)
    measure_facts.work_out(settled)
    (filled,) = fill_dicts([settled.model_dump()], {0: gemini.read_measures({"measure_food": "x", "also_each": said})})
    return filled["also_each"]  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# also_measure
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair", "answer"),
    [
        ("1 (5-pound) brisket", None, 1, none, (5, "pound", "each")),  # a count of one is each
        ("2 (5-pound) chickens", None, 2, none, (5, "pound", "each")),
        ("1 can (400 g) tomatoes", "can", 1, none, (400, "g", "each")),
        ("2 x 400 g tins tomatoes", "tins", 2, none, (400, "g", "each")),
        ("3 chicken breasts, 150 g each", None, 3, none, (150, "g", "each")),
        ("1 pound (450 g) beef", "pound", 1, none, (450, "g", None)),
        ("1 cup (240 g) flour", "cup", 1, (240, "g", False), (240, "g", None)),
        ("2 limes (60 ml)", None, 2, none, (60, "ml", None)),  # the words do not settle it
        ("9 large egg whites (about 280-300 gms)", None, 9, none, None),  # a range is not a figure
        ("2 cans (14.5 oz)", "cans", 2, none, (14.5, "oz", None)),  # F-892's counterexample
        ("2 lb chicken breasts (6 oz each)", "lb", 2, none, None),  # each item's, on a weight line
        ("1 lb potatoes (about 4 oz each)", "lb", 1, none, None),
        ("1 (14-ounce/400 g) can", "can", 1, (400, "g", False), (14, "ounce", "each")),  # the words win over the pair
        ("1 dozen (60 g each) eggs", "dozen", 1, none, (60, "g", "each")),  # step 4 multiplies by twelve
        ("60 g (2 oz) coconut cream, plus 100 g extra", "g", 160, none, None),  # the leading figure is not the amount
        ("1 can (400 g), plus 1 extra", "can", 2, none, (400, "g", "each")),
        ("1 ham (about 7 lb) or 2 small (3 lb) hams", None, 1, none, None),
        ("250g/2 cups flour", "g", 250, (2, "cups", False), (2, "cups", None)),
        ("1 cup flour", "cup", 1, (120, "g", True), None),  # the AI's
        ("250g/2 cups flour", "g", 250, (2, "cups", True), None),  # the AI's, though the line writes it
    ],
)
def test_the_writers_second_measure(
    line: str, unit: Optional[str], amount: float, pair: Pair, answer: Optional[Tuple[float, str, Optional[str]]]
) -> None:
    assert also_measure(line, unit, amount, pair) == answer


@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair"),
    [
        ("1 cup flour", "cup", 1, (240, "g", False)),  # a figure the line does not write
        ("1 cup flour (240 g)", "cup", 1, (250, "g", False)),
        ("1 lb potatoes, cut into 2 cm cubes", "lb", 1, (2, "cups", False)),  # F-011
        ("2 limes, juiced, to get 2 1/2 tbsp", "limes", 2, (37.5, "ml", True)),  # F-684
        ("1 can (0 g) tomatoes", "can", 1, none),  # a zero is null
        ("1 cup/0 g flour", "cup", 1, (0, "g", False)),
        ("For the sauce:", None, None, none),  # a heading has nothing
        ("Day 2 (400 g)", None, None, none),
        ("salt to taste (5 g)", None, 0, none),
        ("2 lb chicken breasts (6 oz each)", "lb", 2, (6, "oz", False)),  # each item's, though the pair has it
        ("60 g (2 oz) coconut cream, plus 100 g extra", "g", 160, (2, "oz", False)),
        ("250 g flour", "g", 250, (250, "g", False)),  # the line's own measure is not a second one
        ("1 (2-inch) piece ginger", "piece", 1, none),
        ("1 onion (or 2 shallots)", None, 1, none),
        ("1 cup (120-130 g) flour", "cup", 1, none),  # a range is not a figure
        ("3 breasts, 150-200 g each", None, 3, none),
        ("3 breasts, 1,500 g each", None, 3, none),  # never the end of a longer figure
        ("2 x 1,400 g tins", "tins", 2, none),
        ("3 thighs, 100 g each, or 2 breasts, 150 g each", None, 3, none),  # two say nothing about which is meant
        ("1 ham (7 lb/3 kg) or 2 small (3 lb) hams", None, 1, none),
        ("2 eggs (100 g), plus 1 extra", None, 3, none),  # a total no longer matches
        ("2-3 limes (60 ml)", None, 2, none),  # nor does one of a range of limes
        ("1 cup (3 oz each) pasta nests", "cup", 1, none),
        ("1 dozen eggs (700 g)", None, 1, none),
        ("3 eggs (about 2)", None, 3, (2, None, False)),
        # A mixed number with a hyphen is no range, and a range's ends are no figure, in the pair too.
        ("1 (1-1/2 pound) flank steak", None, 1, none),
        ("2 (1-1/2-pound) steaks", None, 2, none),
        ("1 steak (1-1/2 lb)", None, 1, none),
        ("1 (1-1/2 pound) flank steak", None, 1, (0.5, "pound", False)),
        ("1 (5-5 lb) ham", None, 1, none),
        ("9 large egg whites (about 280-300 gms)", None, 9, (300, "gms", False)),
        ("9 large egg whites (280 to 300 gms)", None, 9, (300, "gms", False)),
        ("9 large egg whites (280 gms to 300 gms)", None, 9, (280, "gms", False)),
        ("9 large egg whites (280–300 gms)", None, 9, (300, "gms", False)),
        ("2 (14-ounce) cans, plus 1 (8-ounce) can", None, 3, none),
        ("1 (14-ounce) can, plus 1 (8-ounce) can", None, 2, none),
        ("2 lb chicken breasts (6 oz each) and 8 oz skin", "lb", 2, (6, "oz", False)),  # the 6 oz is each item's
        ("1 can (" + "9" * 309 + " g) tomatoes", "can", 1, none),  # too big for a float
        ("1 can (400 g total), plus 1 extra", "can", 2, none),  # a total no longer matches
    ],
)
def test_a_line_that_holds_no_second_measure(line: str, unit: Optional[str], amount: Any, pair: Pair) -> None:
    assert also_measure(line, unit, amount, pair) is None


@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair", "answer"),
    [
        # Today's rule: a range's larger figure, where the words settle that it is each item's.
        ("1 (4- to 5-pound) brisket", None, 1, none, (5, "pound", "each")),
        ("1 boneless pork shoulder (4 to 5 lb), tied", None, 1, none, (5, "lb", "each")),
        ("4 bone-in pork chops (about 8 ounces each)", None, 4, none, (8, "ounces", "each")),
        ("2 cans chickpeas (400g each)", "cans", 2, none, (400, "g", "each")),
        ("2 cans (14 oz/400 g each) tomatoes", "cans", 2, none, (14, "oz", "each")),
        ("2 (14-ounce) cans chickpeas", "cans", 2, (400, "g", True), (14, "ounce", "each")),
        ("two (14-ounce) cans chickpeas", "cans", 2, none, (14, "ounce", "each")),
        ("One 14-ounce can chickpeas", "can", 1, (14, "ounce", False), (14, "ounce", "each")),
        ("2 to 3 (5-pound) chickens", None, 3, none, (5, "pound", "each")),
        ("1 1/2 (400g) tins tomatoes", "tins", 1.5, none, (400, "g", "each")),
        ("2 × 400g tins tomatoes", "tins", 2, none, (400, "g", "each")),
        ("1 dozen eggs (60 g each)", None, 12, none, (60, "g", "each")),
        ("3 chicken breasts (1 1/2 pounds total)", None, 3, none, (1.5, "pounds", "total")),
        ("2 onions (300 g in all)", None, 2, none, (300, "g", "total")),
        ("4 cloves garlic, minced (1 tablespoon)", "cloves", 4, none, (1, "tablespoon", None)),
        ("1/2 small head napa cabbage (about 3 1/2 cups)", "head", 0.5, none, (3.5, "cups", None)),
        ("1 1/2 cups (360 ml) milk", "cup", 1.5, none, (360, "ml", None)),
        ("1½ cups (360 ml) milk", "cups", 1.5, none, (360, "ml", None)),
        ("6 fl. oz. (180 ml) cream", "fl oz", 6, none, (180, "ml", None)),
        ("1 pound (450 g/16 oz) beef", "pound", 1, none, (450, "g", None)),
        ("1 ounce (about 1/3 packed cup) pecorino", "ounce", 1, (0.333, "cup", False), (0.333, "cup", None)),
        ("About 1 cup (240 g) flour", "cup", 1, (240, "g", False), (240, "g", None)),
        ("2 cans (14.5 oz)", "cans", 2, (14.5, "oz", False), (14.5, "oz", None)),
        ("1 chicken, about 3 lb", None, 1, (3, "lb", False), (3, "lb", "each")),
        # Several size brackets: the pair keeps its figure, and settles nothing.
        ("1 onion (about 8 oz), diced (1 1/2 cups)", None, 1, (8, "oz", False), (8, "oz", None)),
        ("1 ham (about 7 lb) or 2 small (3 lb) hams", None, 1, (3, "lb", False), (3, "lb", None)),
        ("250 g or 2 cups flour", "g", 250, (2, "cups", False), (2, "cups", None)),  # no range
        ("1 can - 400 g tomatoes", "can", 1, (400, "g", False), (400, "g", "each")),
        ("1/2 cup (1 stick) butter", "cup", 0.5, (1, "stick", False), (1, "stick", None)),
        ("1 can (400 g) tomatoes", "can", 1, (14, "oz", False), (400, "g", "each")),  # the words win
    ],
)
def test_more_lines(
    line: str, unit: Optional[str], amount: float, pair: Pair, answer: Tuple[float, str, Optional[str]]
) -> None:
    assert also_measure(line, unit, amount, pair) == answer


# A dozen is not a count of one: its figure is each item's, or the total, only when the words say so.
@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair", "answer"),
    [
        ("1 dozen (60 g each) eggs", "dozen", 1, none, (60, "g", "each")),
        ("1 dozen eggs (60 g each)", "dozen", 1, none, (60, "g", "each")),
        ("1 dozen eggs, 60 g each", "dozen", 1, none, (60, "g", "each")),
        ("1 doz. (60 g each) eggs", "doz.", 1, none, (60, "g", "each")),
        ("1 dozen (700 g) eggs", "dozen", 1, none, (700, "g", None)),
        ("1 dozen eggs (700 g)", "dozen", 1, none, (700, "g", None)),
        ("1 doz (700 g) eggs", "doz", 1, none, (700, "g", None)),
        ("1 (700 g) dozen eggs", "dozen", 1, none, (700, "g", None)),
        ("2 dozen (1.4 kg) eggs", "dozen", 2, none, (1.4, "kg", None)),
        ("2 dozen eggs (1.4 kg)", "dozen", 2, none, (1.4, "kg", None)),
        ("2 dozen (2-ounce) rolls", "dozen", 2, none, (2, "ounce", None)),
        ("1 dozen (700 g total) eggs", "dozen", 1, none, (700, "g", "total")),
        ("1 dozen eggs (700 g in all)", "dozen", 1, none, (700, "g", "total")),
        ("1 dozen eggs, 700 g", "dozen", 1, (700, "g", False), (700, "g", None)),
        ("1 dozen (50-60 g) eggs", "dozen", 1, none, None),
        # The same however the line's count is held: in figures, in words, or with the dozen multiplied out.
        ("1 dozen eggs (700 g)", None, 12, none, (700, "g", None)),
        ("1 dozen eggs (700 g)", None, 1, none, None),
        ("1 doz eggs (700 g)", None, 12, none, (700, "g", None)),
        ("A dozen eggs (700 g)", "dozen", 1, none, (700, "g", None)),
        ("A dozen eggs (700 g)", None, 12, none, (700, "g", None)),
        ("A dozen eggs (60 g each)", None, 12, none, (60, "g", "each")),
        ("1 half dozen eggs (350 g)", "half dozen", 1, none, (350, "g", None)),
        ("1 half-dozen eggs (350 g)", None, 6, none, (350, "g", None)),
        ("A half dozen eggs (350 g)", None, 6, none, (350, "g", None)),
        ("A half dozen eggs (60 g each)", None, 6, none, (60, "g", "each")),
        ("One and a half dozen eggs (1 kg)", None, 18, none, (1, "kg", None)),
        # A count of one still is: "1", "one", "a", "an".
        ("1 chicken (3 lb)", None, 1, none, (3, "lb", "each")),
        ("One chicken (3 lb)", None, 1, none, (3, "lb", "each")),
        ("A chicken (3 lb)", None, 1, none, (3, "lb", "each")),
        ("An eggplant (1 lb)", None, 1, none, (1, "lb", "each")),
        ("An 8 oz eggplant", None, 1, (8, "oz", False), (8, "oz", "each")),
        ("Two chickens (6 lb)", None, 2, none, (6, "lb", None)),
    ],
)
def test_a_dozen_is_not_a_count_of_one(
    line: str, unit: Optional[str], amount: float, pair: Pair, answer: Optional[Tuple[float, str, Optional[str]]]
) -> None:
    assert also_measure(line, unit, amount, pair) == answer


@pytest.mark.parametrize("said", ["each", "total", "unknown"])
@pytest.mark.parametrize("line", ["1 dozen (700 g) eggs", "1 dozen eggs (700 g)"])
def test_an_answer_fills_what_a_dozens_words_do_not_settle(line: str, said: str) -> None:
    assert _each(line, "dozen", 1, said) == said
    assert _each(line, "dozen", 1, None) is None


def test_an_answer_does_not_replace_what_a_dozens_words_say() -> None:
    assert _each("1 dozen (60 g each) eggs", "dozen", 1, "total") == "each"
    assert _each("1 dozen (700 g total) eggs", "dozen", 1, "each") == "total"


# "a", "an" or "one" may open a longer number ("a couple"), so it is a count of one only when the amount is 1.
@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair", "answer"),
    [
        ("A couple of chicken breasts (300 g)", None, 2, none, (300, "g", None)),
        ("A couple of chicken breasts, 300 g", None, 2, (300, "g", False), (300, "g", None)),
        ("A couple of chicken breasts (150 g each)", None, 2, none, (150, "g", "each")),
        ("A couple of chicken breasts (300 g total)", None, 2, none, (300, "g", "total")),
        ("A couple of chicken breasts (250-300 g)", None, 2, none, None),
        ("A few carrots (200 g)", None, 3, none, (200, "g", None)),
        ("A pair of kippers (300 g)", None, 2, none, (300, "g", None)),
        ("A hundred clams (2 kg)", None, 100, none, (2, "kg", None)),
        ("One hundred clams (2 kg)", None, 100, none, (2, "kg", None)),
        ("One hundred grams butter (3.5 oz)", "grams", 100, none, None),
        ("A half onion (75 g)", None, 0.5, none, (75, "g", None)),
        ("A quarter onion (50 g)", None, 0.25, none, (50, "g", None)),
        ("Half a cabbage (300 g)", None, 0.5, none, None),
        ("One and a half onions (200 g)", None, 1.5, none, (200, "g", None)),
        ("One (14-ounce) can tomatoes", "can", 2, none, (14, "ounce", None)),
        ("A cup (240 g) flour", "cup", 2, none, None),  # a weight or volume line's total no longer matches
        ("One onion (150 g)", None, 1, none, (150, "g", "each")),
        ("A can (400 g) tomatoes", "can", 1, none, (400, "g", "each")),
        ("An onion, 150 g", None, 1, (150, "g", False), (150, "g", "each")),
        ("One (14-ounce) can tomatoes", "can", 1, none, (14, "ounce", "each")),
        ("A pair (400 g) kippers", "pair", 1, none, (400, "g", "each")),
        ("1 can (400 g), plus 1 extra", "can", 2, none, (400, "g", "each")),  # a figure is unaffected
        ("One or two (5-pound) chickens", None, 2, none, (5, "pound", "each")),
    ],
)
def test_a_word_is_a_count_of_one_only_when_the_amount_is(
    line: str, unit: Optional[str], amount: float, pair: Pair, answer: Optional[Tuple[float, str, Optional[str]]]
) -> None:
    assert also_measure(line, unit, amount, pair) == answer


def test_an_answer_fills_what_such_a_word_does_not_settle() -> None:
    line = "A couple of chicken breasts (300 g)"
    assert _each(line, None, 2, "total") == "total"
    assert _each(line, None, 2, None) is None


# A figure 1 is a count of one only when the amount is, or the line's own extra makes it up.
@pytest.mark.parametrize(
    ("line", "unit", "amount", "pair", "answer"),
    [
        ("1 and 1/2 sticks (170 g) butter", "sticks", 1.5, none, (170, "g", None)),
        ("1 & 1/2 onions (200 g)", None, 1.5, none, (200, "g", None)),
        ("1 large or 2 small onions (300 g)", None, 2, none, (300, "g", None)),
        ("1 pair kippers (400 g)", None, 2, none, (400, "g", None)),
        ("1 pair kippers, 400 g", None, 2, (400, "g", False), (400, "g", None)),
        ("1 hundred clams (2 kg)", None, 100, none, (2, "kg", None)),
        ("1 half chicken (1 kg)", None, 0.5, none, (1, "kg", None)),
        ("1 onion, plus 2 to serve (300 g)", None, 3, none, (300, "g", None)),
        ("1 (14-ounce) can tomatoes", "can", 2, none, (14, "ounce", None)),
        ("1 x 400 g tin, or 2 small", "tin", 2, (400, "g", False), (400, "g", None)),
        ("1 can (400 g), plus 2 extra", "can", 2, none, (400, "g", None)),
        ("1 can (400 g), plus 1 extra", "can", 2, none, (400, "g", "each")),
        ("1 can (400 g) and 1 extra", "can", 2, none, (400, "g", "each")),
        ("1 (400 g) can, plus 2 to serve", "can", 3, none, (400, "g", "each")),
        ("1 can, 400 g, plus 1 extra", "can", 2, (400, "g", False), (400, "g", "each")),
        ("1 pair (400 g) kippers", "pair", 1, none, (400, "g", "each")),
        ("1 pair kippers (400 g)", "pair", 1, none, (400, "g", "each")),
        ("1 pair kippers (200 g each)", None, 2, none, (200, "g", "each")),
        ("1 can (400 g), plus 1/0 extra", "can", 2, none, (400, "g", None)),
    ],
)
def test_a_figure_one_is_a_count_of_one_only_when_the_amount_is(
    line: str, unit: Optional[str], amount: float, pair: Pair, answer: Optional[Tuple[float, str, Optional[str]]]
) -> None:
    assert also_measure(line, unit, amount, pair) == answer


@pytest.mark.parametrize("gap", [" " * 4000, " \t\n" * 1400])
@pytest.mark.parametrize("line", ["1{gap}can (400 g) tomatoes", "1 can ({gap}400 g{gap}) tomatoes", "{gap}", "1{gap}"])
def test_a_long_run_of_spaces_is_one_space(line: str, gap: str) -> None:
    start = time.perf_counter()
    found = also_measure(line.format(gap=gap), "can", 1, none)
    assert time.perf_counter() - start < 0.5
    assert found == ((400, "g", "each") if "400" in line else None)


@pytest.mark.parametrize("times", [8, 300])
@pytest.mark.parametrize("figures", ["1 ½ ", "1½ ", "1 ½  ", "1 1 ½ "])
def test_a_long_run_of_figures_with_fractions_is_read_at_once(figures: str, times: int) -> None:
    # A fraction after a space was read as part of the figure before it or as a figure, 2 ** n ways. The eight are
    # few enough to have ended before; what they give has not moved.
    line = figures * times
    start = time.perf_counter()
    assert also_measure(line, None, 1, none) is None
    found = also_measure(line + "(400 g) tins", None, 1.5, none)
    assert found is not None and found[:2] == (400, "g")
    assert check_facts(line, None, 1, {"food": None}).food == normalise_food(line)
    assert time.perf_counter() - start < 2


OLD = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "old_pair_before.json").read_text("utf-8"))


def test_a_stored_writers_pair_is_kept_unless_the_words_say_otherwise() -> None:
    """Every line the old rules leave a writer's pair on has that figure as its second measure."""
    for kind_, _, _, line, *_, amount, unit, also, also_unit, is_ai in OLD:
        # Two lines of test_refine_verbatim.py carry an amount and unit that are not their own.
        not_its_own = unit == "ounce" and line in ("250g/2 cups flour", "4 oz. (1/2 cup) sugar")
        if kind_ == "heading" or also is None or is_ai or not amount or not_its_own:
            continue
        found = also_measure(line, unit, amount, (also, also_unit, is_ai))
        assert found is not None and found[0] == pytest.approx(also, abs=0.01), line


def test_nothing_the_line_does_not_write_is_kept() -> None:
    for kind_, amount, unit, line, *pair, _, _, _, _, _ in OLD:
        found = also_measure(line, unit, amount, tuple(pair))
        assert found is None or writes_measure(line, found[0], found[1]), line


# ---------------------------------------------------------------------------
# facts_of
# ---------------------------------------------------------------------------


def test_facts_of_is_the_checks() -> None:
    raw = {"food": "chickens", "form": None, "also_each": "total", "g_per_ml": 1.0, "g_each": 2000}
    assert facts_of("2 (5-pound) chickens", None, 2, raw) == LineFacts(
        food="chickens", form=None, g_per_ml=None, g_each=2000, also_each="total"
    )


@pytest.mark.parametrize("amount", [None, 0])
def test_no_density_without_an_amount(amount: Optional[float]) -> None:
    assert facts_of("flour for dusting", "cup", amount, {"g_per_ml": 0.5}).g_per_ml is None
    assert check_facts("flour for dusting", "cup", amount, {"g_per_ml": 0.5}).g_per_ml is None


def test_the_food_falls_back_only_when_the_answer_named_it() -> None:
    assert facts_of("1 cup sliced almonds", "cup", 1, {"g_per_ml": 0.4}).food is None
    for empty in (None, "", "cashew"):
        assert facts_of("1 cup sliced almonds", "cup", 1, {"food": empty}).food == "sliced almonds"


def test_an_answer_read_from_a_reply_keeps_that() -> None:
    answered = gemini.read_measures({"measure_food": "", "g_per_ml": 0.4})
    silent = gemini.read_measures({"g_per_ml": 0.4})
    assert facts_of("1 cup sliced almonds", "cup", 1, answered).food == "sliced almonds"
    assert facts_of("1 cup sliced almonds", "cup", 1, silent).food is None


@pytest.mark.parametrize(
    ("line", "unit", "amount", "said", "each"),
    [
        ("2 limes (60 ml)", None, 2, "total", "total"),  # the answer fills a null
        ("2 limes (60 ml)", None, 2, "unknown", "unknown"),
        ("2 limes (60 ml)", None, 2, None, None),
        ("2 limes (60 ml)", None, 2, "both", None),
        ("2 (5-pound) chickens", None, 2, "total", "each"),  # and nothing else
        ("3 breasts (1 lb total)", None, 3, "each", "total"),
        ("2 limes", None, 2, "each", None),  # no second measure
        ("1 cup (240 g) flour", "cup", 1, "total", None),  # not a count
    ],
)
def test_each_or_total(line: str, unit: Optional[str], amount: float, said: Any, each: Optional[str]) -> None:
    assert _each(line, unit, amount, said) == each


# ---------------------------------------------------------------------------
# due, fill_dict, dump_lines
# ---------------------------------------------------------------------------


def test_null_fields_are_due_and_stay_due_when_written() -> None:
    lines = [_line("1 cup flour", 1, "cup")]
    assert due(lines)
    assert due([StructuredIngredient.model_validate(d) for d in dump_lines(lines)])


def test_what_is_not_due() -> None:
    assert not due([])
    assert not due([_line("Salt", None, None)])
    assert not due([_line("Day 2", 2, None, kind="heading")])
    assert not due([_line("1 cup flour", 1, "cup", measure_food="flour")])
    assert due([_line("1 cup flour", 1, "cup", measure_food="flour"), _line("2 eggs", 2, None)])


@pytest.mark.parametrize(
    ("text", "unit", "waits"),
    [
        ("1 cup flour".ljust(config.MEASURE_LINE_CHARS, "x"), "cup", True),
        ("1 cup flour".ljust(config.MEASURE_LINE_CHARS + 1, "x"), "cup", False),
        # A run of spaces is read as one, but the model would be sent them all.
        ("1 cup flour".ljust(config.MEASURE_LINE_CHARS + 1), "cup", False),
        ("1 cup flour", "x" * config.MEASURE_LINE_CHARS, True),
        ("1 cup flour", "x" * (config.MEASURE_LINE_CHARS + 1), False),
        ("", "cup", False),
        (" \n", "cup", False),
    ],
    ids=["at the limit", "over it", "over it in spaces", "unit at it", "unit over it", "blank", "spaces"],
)
def test_a_line_whose_answer_could_hold_no_food_is_not_due(text: str, unit: str, waits: bool) -> None:
    stored = _stored(text, 1, unit)
    assert due([_line(text, 1, unit)]) is waits
    assert bool(due_dicts([stored])) is waits
    if not waits:
        assert fill_dicts([stored], {0: ANSWERED}) == [stored]


FACTS = LineFacts("limes", "large", None, 67.0, "total")


def test_fill_writes_only_null_fields_and_keeps_every_other_key() -> None:
    stored = {"id": "i", "odd": [1], "amount": "2", "measure_food": "lime", "g_each": None, "converted_amount": 5}
    before = json.loads(json.dumps(stored))
    assert fill_dict(stored, FACTS) == {
        **before, "g_each": 67.0, "measure_form": "large"
    }
    assert stored == before


def test_a_fact_nobody_gave_leaves_the_line_as_read() -> None:
    nothing = LineFacts(None, None, None, None, None)
    assert fill_dict({"id": "i", "g_each": None}, nothing) == {"id": "i", "g_each": None}


@pytest.mark.parametrize(
    ("stored", "each"),
    [
        ((60, "ml", None), "total"),  # a whole second measure whose each-or-total nobody has said
        ((60, "ml", "each"), "each"),
        ((60, "ml", "unknown"), "unknown"),
        ((None, None, None), None),  # no second measure: none is added
        ((60, None, None), None),
        ((None, "ml", None), None),
    ],
)
def test_an_answer_says_each_or_total_of_a_stored_second_measure_and_adds_none(stored: Any, each: Any) -> None:
    line = dict(zip(("also_amount", "also_unit", "also_each"), stored, strict=True))
    filled = fill_dict(line, FACTS)
    assert (filled["also_amount"], filled["also_unit"], filled["also_each"]) == (*stored[:2], each)


CLEAN = [
    _line("For the cake:", None, None, kind="heading"),
    _line("1 cup flour", 1, "cup", g_per_ml=0.53, measure_food="flour", converted_amount=120, converted_unit="g",
          is_ai_converted=True),
    _line("2 limes (60 ml)", 2, None, g_each=67, also_amount=60, also_unit="ml", also_each="unknown"),
    _line("Salt", None, None),
]


def test_a_clean_list_is_dumped_as_the_model_dumps_it() -> None:
    assert dump_lines(CLEAN) == [x.model_dump() for x in CLEAN]


@pytest.mark.parametrize(
    "bad",
    [
        _line("2 limes", 2, None, g_per_ml=1.0),
        _line("1 cup flour", 1, "cup", g_each=100),
        _line("1 lb flour", 1, "lb", g_each=100),
        _line("For the cake:", None, None, kind="heading", g_each=100),
        _line("1 cup flour", 1, "cup", g_per_ml=3.1),
        _line("1 cup flour", 1, "cup", g_per_ml=0),
        _line("2 limes", 2, None, g_each=20001),
        _line("2 limes", 2, None, also_amount=60),
        _line("2 limes", 2, None, also_amount=60, also_unit=" "),
    ],
)
def test_what_a_check_should_have_dropped_is_refused(bad: StructuredIngredient) -> None:
    with pytest.raises(MeasureFactsError):
        dump_lines([*CLEAN, bad])


@pytest.mark.parametrize("field", ["g_per_ml", "also_amount"])
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_a_figure_that_is_not_finite_is_refused(field: str, value: float) -> None:
    line = _line("1 cup flour", 1, "cup", also_unit="g")
    setattr(line, field, value)  # the model reads one as null
    with pytest.raises(MeasureFactsError):
        dump_lines([line])


def test_the_refusal_is_one_of_ours() -> None:
    assert issubclass(MeasureFactsError, RecipeParserError)


# ---------------------------------------------------------------------------
# settle_measures: a heading, and an amount that changed
# ---------------------------------------------------------------------------

ALL: Dict[str, Any] = {
    "also_amount": 60, "also_unit": "ml", "also_each": "total", "g_per_ml": 0.9, "g_each": 67, "measure_food": "limes",
    "measure_form": "large",
}


def _refinement(*lines: StructuredIngredient) -> CayenneRefinement:
    return CayenneRefinement(
        title="t", base_servings=None, structured_ingredients=list(lines), tokenized_directions=[]
    )


def _fields(line: StructuredIngredient) -> Dict[str, Any]:
    return {f: getattr(line, f) for f in MEASURE_FIELDS}


def test_a_heading_has_nothing() -> None:
    heading = _line("Day 2", 2, None, kind="heading", **ALL)
    _normalise_headings(_refinement(heading))
    assert _fields(heading) == dict.fromkeys(MEASURE_FIELDS)


@pytest.mark.parametrize("each", ["total", "unknown", None])
def test_an_extra_amount_drops_a_second_measure_that_is_not_each(each: Optional[str]) -> None:
    limes = _line("2 limes (60 ml), plus 1 to serve", 2, None, **{**ALL, "also_each": each})
    _sum_extra_amounts(_refinement(limes))
    assert limes.amount == 3
    assert _fields(limes) == {**ALL, "also_amount": None, "also_unit": None, "also_each": None}


def test_an_extra_amount_keeps_an_each_and_the_ais_facts() -> None:
    cans = _line("1 can (400 g), plus 1 extra", 1, None, **{**ALL, "also_each": "each"})
    _sum_extra_amounts(_refinement(cans))
    assert cans.amount == 2
    assert _fields(cans) == {**ALL, "also_each": "each"}


def test_an_unchanged_amount_drops_nothing() -> None:
    limes = _line("2 limes (60 ml)", 2, None, **ALL)
    _sum_extra_amounts(_refinement(limes))
    assert _fields(limes) == ALL


def test_one_helper_does_both() -> None:
    heading, limes = _line("A", None, None, kind="heading", **ALL), _line("2 limes", 2, None, **ALL)
    for line in (heading, limes):
        settle_measures(line)
    assert _fields(heading) == dict.fromkeys(MEASURE_FIELDS)
    assert _fields(limes)["also_amount"] is None and _fields(limes)["g_each"] == 67


def test_refine_names_none_of_the_fields() -> None:
    refine_py = Path(measure_facts.__file__).parent / "stages" / "refine.py"
    text = refine_py.read_text("utf-8")
    assert not [f for f in MEASURE_FIELDS if f in text]


# ---------------------------------------------------------------------------
# Stored lines, as the facts worker reads and writes them
# ---------------------------------------------------------------------------


def _stored(line: str, amount: Optional[float], unit: Optional[str], **over: Any) -> Dict[str, Any]:
    return {**_line(line, amount, unit).model_dump(), **over}


ANSWERED: Dict[str, object] = {"food": "flour", "form": None, "also_each": None, "g_per_ml": 0.53, "g_each": 40.0}


def test_due_dicts_is_due_for_lines_as_stored() -> None:
    lines = [_stored("A", None, None, kind="heading"), _stored("Salt", None, None), _stored("1 cup flour", 1, "cup"),
             _stored("1 cup flour", 1, "cup", measure_food="flour"), _stored("2 eggs", 2, None, odd=1)]
    assert {i: line.fallback_string for i, line in due_dicts(lines).items()} == {2: "1 cup flour", 4: "2 eggs"}
    assert due_dicts([]) == {}


def test_fill_dicts_writes_the_answers_and_keeps_every_other_line_as_read() -> None:
    lines = [_stored("2 cups flour", 2, "cup", measure_food="white flour", odd=1), _stored("1 cup flour", 1, "cup"),
             _stored("3 cups flour", 3, "cup")]
    before = json.loads(json.dumps(lines))
    filled = fill_dicts(lines, {0: ANSWERED, 1: ANSWERED})
    assert filled == [before[0], {**before[1], "measure_food": "flour", "g_per_ml": 0.53}, before[2]]
    assert lines == before


def test_a_fact_the_serialiser_would_refuse_is_dropped_and_never_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    # The checks drop these first; this is the last one, so the checks are made to fail.
    bad = LineFacts("flour", None, 99.0, 40.0, None)
    monkeypatch.setattr(measure_facts, "facts_of", lambda *a: bad)
    stored = _stored("1 cup flour", 1, "cup")
    bare = {k: v for k, v in stored.items() if k not in MEASURE_FIELDS}
    assert fill_dicts([stored], {0: ANSWERED}) == [{**stored, "measure_food": "flour"}]
    assert fill_dicts([bare], {0: ANSWERED}) == [{**bare, "measure_food": "flour"}]


@pytest.mark.parametrize("ending", ["\x00", "\ud800"])
def test_a_word_no_database_can_hold_is_never_stored(ending: str) -> None:
    stored = _stored("1 cup sifted flour", 1, "cup")
    answer = {**ANSWERED, "food": f"flour{ending}", "form": f"sifted{ending}"}
    assert fill_dicts([stored], {0: answer}) == [{**stored, "measure_food": "sifted flour", "g_per_ml": 0.53}]


@pytest.mark.parametrize("answer", [{}, {"form": "x", "g_per_ml": None}])
def test_a_line_answered_with_no_food_is_settled_and_never_filled_again(answer: Dict[str, object]) -> None:
    stored = _stored("1 cup flour", 1, "cup")
    (settled,) = fill_dicts([stored], {0: answer})
    assert settled == {**stored, "measure_food": ""}
    assert due_dicts([settled]) == {}
    assert fill_dicts([settled], {0: ANSWERED}) == [settled]


def test_a_second_measure_in_an_answer_is_never_stored() -> None:
    answer = {**ANSWERED, "also_amount": 125, "also_unit": "g"}
    stored = _stored("1 cup flour", 1, "cup")
    assert fill_dicts([stored], {0: answer}) == [{**stored, "measure_food": "flour", "g_per_ml": 0.53}]


def test_a_heading_has_no_second_measure_whatever_its_words_and_amount() -> None:
    heading = _line("2 limes (60 ml)", 2, None, kind="heading", **ALL)
    measure_facts.work_out(heading)
    assert _fields(heading) == dict.fromkeys(MEASURE_FIELDS)


def test_work_out_keeps_the_second_measure_and_reads_no_fact() -> None:
    line = _line("2 limes (60 ml)", 2, None, **ALL)
    for _ in range(2):
        measure_facts.work_out(line)
        assert _fields(line) == {**dict.fromkeys(MEASURE_FIELDS), "also_amount": 60, "also_unit": "ml"}


@pytest.mark.parametrize(("by_the_ai", "also"), [(False, (200, "g")), (True, (None, None))])
def test_a_pair_the_ai_worked_out_is_not_the_writers_whatever_the_line_holds(by_the_ai: bool, also: Any) -> None:
    line = _line("1 cup/200 g flour", 1, "cup", converted_amount=200, converted_unit="g", is_ai_converted=by_the_ai)
    measure_facts.work_out(line)
    assert (line.also_amount, line.also_unit) == also


# An answer, from a reply's row to the stored line: a bad fact costs itself.


def _filled(line: str, amount: Optional[float], unit: Optional[str], **row: Any) -> Dict[str, Any]:
    """What is stored of a reply's row for a line REFINE has settled, by the code the worker runs."""
    settled = _line(line, amount, unit)
    measure_facts.work_out(settled)
    (filled,) = fill_dicts([settled.model_dump()], {0: gemini.read_measures(row)})
    dump_lines([StructuredIngredient.model_validate(filled)])
    return {f: filled[f] for f in MEASURE_FIELDS}


NOTHING: Dict[str, Any] = dict.fromkeys(MEASURE_FIELDS)
HUGE = pytest.param(10**400, id="huge")


def test_a_row_is_stored_whole() -> None:
    row = {"measure_food": "Flour", "measure_form": "sifted", "g_per_ml": 0.50719}
    assert _filled("1 cup (120 g) sifted Flour", 1, "cup", **row) == {
        **NOTHING, "also_amount": 120, "also_unit": "g", "measure_food": "flour", "measure_form": "sifted",
        "g_per_ml": 0.5072,
    }


@pytest.mark.parametrize("each", ["total", "each", "unknown", None, "both"])
def test_a_rows_each_or_total_fills_what_the_words_do_not_settle(each: Any) -> None:
    facts = _filled("2 limes (60 ml)", 2, None, measure_food="limes", also_each=each, g_each=67)
    assert (facts["also_amount"], facts["also_unit"]) == (60, "ml")
    assert facts["also_each"] == (None if each == "both" else each)


def test_a_rows_each_or_total_fills_a_null_refine_left_and_nothing_else() -> None:
    limes = _stored("2 limes (60 ml)", 2, None, also_amount=60, also_unit="ml")
    chickens = _stored("2 (5-pound) chickens", 2, None, also_amount=5, also_unit="pound", also_each="each")
    answer = gemini.read_measures({"measure_food": "x", "also_each": "total"})
    assert [x["also_each"] for x in fill_dicts([limes, chickens], {0: answer, 1: answer})] == ["total", "each"]


@pytest.mark.parametrize("said", ["each", "total", "unknown", None])
@pytest.mark.parametrize(
    ("line", "amount", "unit", "pair"),
    [
        ("1 onion, plus 1 extra (300 g)", 2, None, {}),  # REFINE summed it, and dropped a total that no longer matches
        ("2 (5-pound) chickens", 2, None, {}),
        ("1 cup/200 g flour", 1, "cup", {"converted_amount": 200, "converted_unit": "g"}),
    ],
)
def test_the_worker_adds_no_second_measure(line: str, amount: float, unit: Any, pair: Any, said: Any) -> None:
    stored = _stored(line, amount, unit, **pair)
    answer = gemini.read_measures({"measure_food": "x", "also_each": said})
    (filled,) = fill_dicts([stored], {0: answer})
    assert [filled[name] for name in ("also_amount", "also_unit", "also_each")] == [None] * 3
    assert filled["measure_food"]


@pytest.mark.parametrize(("stored", "each"), [(None, "each"), ("total", "total"), ("unknown", "unknown")])
def test_the_worker_fills_a_stored_second_measures_null_each(stored: Any, each: str) -> None:
    line = _stored("2 (400 g) cans tomatoes", 2, "cans", also_amount=400, also_unit="g", also_each=stored)
    answer = gemini.read_measures({"measure_food": "tomatoes", "also_each": "each"})
    assert fill_dicts([line], {0: answer}) == [{**line, "measure_food": "tomatoes", "also_each": each}]


def test_a_dropped_pair_is_logged_by_no_word_of_it(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    measure_facts.work_out(_line("1 cup flour", 1, "cup", converted_amount=5, converted_unit="secret jar"))
    assert "dropped a second measure" in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("food", [None, "", "spelt", 7, ["flour"], "plain flour\x00"])
def test_a_food_the_line_does_not_write_is_the_lines_own_words(food: Any) -> None:
    assert _filled("1 cup plain flour", 1, "cup", measure_food=food)["measure_food"] == "plain flour"


@pytest.mark.parametrize("bad", [0, -1, 1e9, "0.5", True, [], {}, HUGE, float("nan"), float("inf")])
@pytest.mark.parametrize("field", ["g_per_ml", "g_each"])
def test_a_bad_figure_costs_itself(field: str, bad: Any) -> None:
    line, unit = ("1 cup flour", "cup") if field == "g_per_ml" else ("1 flour", None)
    assert _filled(line, 1, unit, measure_food="flour", **{field: bad}) == {**NOTHING, "measure_food": "flour"}


@pytest.mark.parametrize("form", ["sifted", 3, {}, "flour\x00", "\ud800"])
def test_a_bad_form_costs_itself(form: Any) -> None:
    facts = _filled("1 cup flour", 1, "cup", measure_food="flour", measure_form=form, g_per_ml=0.5)
    assert facts == {**NOTHING, "measure_food": "flour", "g_per_ml": 0.5}


def test_a_fact_of_the_wrong_kind_is_dropped() -> None:
    assert _filled("1 cup flour", 1, "cup", measure_food="flour", g_each=120)["g_each"] is None
    assert _filled("2 onions", 2, None, measure_food="onions", g_per_ml=0.5)["g_per_ml"] is None


def test_a_stored_fact_is_kept_as_read_whatever_it_is() -> None:
    stored = _stored("1 cup flour", 1, "cup", g_each=12)
    assert fill_dicts([stored], {0: ANSWERED}) == [{**stored, "measure_food": "flour", "g_per_ml": 0.53}]


def test_the_facts_worker_names_none_of_the_fields() -> None:
    adapter = Path(measure_facts.__file__).parents[1] / "adapters" / "facts_worker.py"
    text = adapter.read_text("utf-8")
    assert not [f for f in MEASURE_FIELDS if f in text]
