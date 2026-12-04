"""scripts/backfill_measure_facts.py sheet, and the full plan made from it.

Every food, line and answer here is invented, the truth file's rows aside. Nothing is called, paid for or connected to.
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import pytest

from recipeparser.core.measure_facts import FactKey
from recipeparser.core.stored_facts import Reply
from recipeparser.models import StructuredIngredient
from scripts import backfill_measure_facts as mod
from scripts import measure_benchmark
from scripts.backfill_measure_facts import CLASSES, BuiltSheet, RefusedError, Row, SheetRow

ID = "00000000-0000-4000-8000-%012d"
SNAP = {"derived_attempts": 0, "derived_attempts_rev": 0, "facts_claimed_at": None,
        "read_at": "2026-12-01T12:00:00+00:00"}
TRUTH = json.loads(measure_benchmark.TRUTH.read_text(encoding="utf-8"))
NO_TRUTH: Dict[str, Any] = {"densities": [], "items": []}

# Invented foods: no word of them is in the truth file.
GLORP = FactKey("density", "glorp", None, "")
ZAB = FactKey("item", "zab", None, "")


def _line(text: str, amount: Any, unit: Optional[str], **over: Any) -> Dict[str, Any]:
    built = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit=unit, name="x", fallback_string=text)
    return {**built.model_dump(), "amount": amount, **over}


def _row(*lines: Any, n: int = 1, **over: Any) -> Row:
    record = {
        "id": ID % n, "text": json.dumps(list(lines)), "body_rev": 3, "derived_rev": 3, "facts_due": False,
        **SNAP, **over,
    }
    return mod.read_row(record)


def _reply(food: str, unit: Optional[str], amount: Optional[float], **over: Any) -> Reply:
    raw = {"food": food, "form": None, "also_each": None, "g_per_ml": None, "g_each": None, **over}
    return Reply(raw, unit, amount)


def _by_text(said: Mapping[str, Any]) -> Dict[str, Any]:
    return {mod.text_key(text): reply for text, reply in said.items()}


def _cups(*figures: Any, food: str = "glorp", unit: str = "cup") -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """A line of a different text for each figure, "1 cup glorp", "2 cup glorp", ..., and its reply."""
    texts = [f"{n} {unit} {food}" for n in range(1, len(figures) + 1)]
    lines = [_line(text, n, unit) for n, text in enumerate(texts, 1)]
    said = {t: _reply(food, unit, n, g_per_ml=figures[n - 1]) for n, t in enumerate(texts, 1)}
    return lines, _by_text(said)


def _zabs(*figures: Any, food: str = "zab") -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """The same of counted lines, "1 zab", "2 zab", ..."""
    texts = [f"{n} {food}" for n in range(1, len(figures) + 1)]
    lines = [_line(text, n, None) for n, text in enumerate(texts, 1)]
    return lines, _by_text({t: _reply(food, None, n, g_each=figures[n - 1]) for n, t in enumerate(texts, 1)})


def _build(
    lines: Sequence[Dict[str, Any]], replies: Mapping[str, Any], truth: Mapping[str, Any] = NO_TRUTH,
    previous: Sequence[SheetRow] = (),
) -> BuiltSheet:
    return mod.build_sheet([_row(*lines)], replies, truth, previous)


def _only(built: BuiltSheet) -> SheetRow:
    [row] = built.rows
    return row


def _of(built: BuiltSheet, key: FactKey) -> SheetRow:
    [row] = [row for row in built.rows if row.key == key]
    return row


def _tuple(row: SheetRow) -> Tuple[Any, ...]:
    return row.lines, row.texts, row.volume_texts, row.weight_texts, row.median, row.low, row.high, row.source


# ---------------------------------------------------------------------------
# Votes
# ---------------------------------------------------------------------------


def test_a_text_has_one_vote_however_many_lines_hold_it() -> None:
    lines, replies = _cups(0.5, 0.7, 0.9)
    built = _build([*lines, *[lines[2]] * 9, {**lines[2], "fallback_string": "3  CUP glorp"}], replies)
    assert _tuple(_only(built)) == (13, 3, 3, 0, 0.7, 0.5, 0.9, "volume")


@pytest.mark.parametrize(
    ("cups", "expected"),
    [
        ((0.5,), (3, 1, 2, 1.0, 0.5, 1.1, "all")),
        ((0.5, 0.6), (4, 2, 2, 0.8, 0.5, 1.1, "all")),
        ((0.5, 0.6, 0.7), (5, 3, 2, 0.6, 0.5, 0.7, "volume")),
    ],
)
def test_a_density_is_its_volumes_answers_where_three_texts_have_one(cups: Any, expected: Any) -> None:
    lines, replies = _cups(*cups)
    grams, more = _cups(1.0, 1.1, unit="g")
    assert _tuple(_only(_build([*lines, *grams], {**replies, **more})))[1:] == expected


def test_a_weight_alone_is_a_density() -> None:
    assert _tuple(_only(_build(*_cups(0.5, 0.6, 0.8, unit="g")))) == (3, 3, 0, 3, 0.6, 0.5, 0.8, "all")


@pytest.mark.parametrize(
    ("figures", "median"),
    [((1.0,), 1.0), ((1.0, 2.0), 1.5), ((3.0, 1.0, 2.0), 2.0), ((4.0, 1.0, 3.0, 2.0), 2.5), ((10.01, 10.02), 10.02),
     ((1000.0, 1001.0), 1000.0), ((0.1111, 0.1114), 0.1113), ((12344.0, 12346.0), 12340.0)],
)
def test_the_figure_is_the_median_at_four_figures(figures: Any, median: float) -> None:
    assert _only(_build(*_zabs(*figures))).median == pytest.approx(median, rel=1e-12)


@pytest.mark.parametrize(
    "figure", [0, -1.0, 0.0099, 20000.1, None, True, "5", float("nan"), float("inf"), 1e400]
)
def test_an_answer_the_line_cannot_hold_does_not_vote(figure: Any) -> None:
    row = _only(_build(*_zabs(5.0, figure, 7.0)))
    assert (row.lines, row.texts, row.median) == (3, 2, 6.0)


def test_an_answer_of_the_other_fact_does_not_vote() -> None:
    lines, _ = _zabs(1)
    row = _only(_build(lines, _by_text({"1 zab": _reply("zab", None, 1, g_per_ml=0.5)})))
    assert (row.texts, row.median, row.source, row.flags) == (0, None, "none", ["no figure"])


SIZED = ["1 tub zab, 400 g", "1 tub zab (14.5 oz)", "1 2-inch tub zab"]


@pytest.mark.parametrize("text", SIZED)
def test_a_line_whose_words_write_a_size_neither_votes_nor_is_counted(text: str) -> None:
    said = {"1 tub zab": _reply("zab", "tub", 1, g_each=50.0), text: _reply("zab", "tub", 1, g_each=400.0)}
    built = _build([_line("1 tub zab", 1, "tub"), _line(text, 1, "tub")], _by_text(said))
    assert _only(built).key == FactKey("item", "zab", None, "tub")
    assert (_only(built).lines, _only(built).texts, _only(built).median) == (1, 1, 50.0)
    assert built.out == Counter({"its words write a size": 1})


@pytest.mark.parametrize(
    ("unit", "said", "amount"), [("head", "cloves", 2), (None, "dozen", 2), (None, "grams", 2), ("head", "head", 9)]
)
def test_an_answer_that_counts_something_else_does_not_vote_and_is_counted(unit: Any, said: str, amount: float) -> None:
    replies = _by_text({"2 zab": _reply("zab", said, amount, g_each=3.0)})
    line = _line("2 zab", 2, unit)
    built = _build([line, {**line, "measure_food": "zab", "g_each": 4.0}], replies)
    assert built.rows == [] and built.out == Counter({"its reply counts something else": 2})
    assert "lines with no key: its reply counts something else: 2" in built.text()


def test_a_line_whose_shape_gives_no_key_does_not_vote() -> None:
    built = _build([_line("2 ripe zab", 2, None)], _by_text({"2 ripe zab": _reply("zab", None, 2, g_each=3.0)}))
    assert built.rows == [] and built.out == Counter({"it has no key": 1})


def test_a_text_votes_in_the_key_of_each_of_its_lines_with_that_lines_answer() -> None:
    reply = _reply("zab", None, 2, g_each=5.0, g_per_ml=0.5)
    lines = [_line("2 zab", 2, None), _line("2 zab", 2, "cup"), _line("2 zab", 2, "g")]
    built = _build(lines, _by_text({"2 zab": reply}))
    assert _tuple(_of(built, ZAB)) == (1, 1, 0, 0, 5.0, 5.0, 5.0, "all")
    # One text, of a volume and of a weight, is one vote, the volume's.
    assert _tuple(_of(built, FactKey("density", "zab", None, ""))) == (2, 1, 1, 0, 0.5, 0.5, 0.5, "all")


def test_lines_not_answered_not_asked_or_of_a_skipped_recipe_are_in_no_key() -> None:
    lines, replies = _cups(0.5)
    others = [_line("4 cups blen", 4, "cups"), _line("some blen", None, None), {**lines[0], "kind": "heading"}]
    rows = [_row(*lines, *others), _row(*lines, n=2, facts_due=True), _row(*lines, n=3, derived_rev=2)]
    built = mod.build_sheet(rows, replies, NO_TRUTH)
    assert _only(built).lines == 1
    assert built.out == Counter({"not answered": 1}) and built.skipped == Counter({"queued": 1, "stale": 1})


def test_a_text_given_up_is_in_no_key() -> None:
    built = _build([_line("1 cup glorp", 1, "cup")], _by_text({"1 cup glorp": {}}))
    assert built.rows == [] and built.out == Counter({"it has no key": 1})


def test_a_recipe_read_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        mod.build_sheet([_row(), _row()], {}, NO_TRUTH)


# ---------------------------------------------------------------------------
# The worker's answers
# ---------------------------------------------------------------------------


def _worker(text: str, figure: Any, **over: Any) -> Dict[str, Any]:
    return _line(text, 1, "cup", measure_food="glorp", g_per_ml=figure, **over)


def test_a_workers_answer_votes_by_text_beside_the_replies() -> None:
    lines, replies = _cups(0.5, 0.6)
    worker = [_worker("1 cup of glorp", 0.9)] * 3
    assert _tuple(_only(_build([*lines, *worker], replies))) == (5, 3, 3, 0, 0.6, 0.5, 0.9, "volume")


def test_a_texts_workers_answers_are_one_vote() -> None:
    worker = [_worker("1 cup of glorp", figure) for figure in (0.5, 0.9, 0.6)]
    row = _only(_build([*worker, _worker("1 heaped cup glorp", 1.0)], {}))
    assert (row.texts, row.low, row.high, row.median) == (2, 0.6, 1.0, 0.8)


def test_a_workers_figure_is_read_as_a_number_and_checked() -> None:
    text = mod.dump([_worker("1 cup of glorp", None), _worker("1 full cup glorp", None)])
    for figure in ("0.55550000000000000001", "99.5"):
        text = text.replace('"g_per_ml": null', f'"g_per_ml": {figure}', 1)
    record = {"id": ID % 1, "text": text, "body_rev": 3, "derived_rev": 3, "facts_due": False, **SNAP}
    built = mod.build_sheet([mod.read_row(record)], {}, NO_TRUTH)
    assert (_only(built).lines, _only(built).texts, _only(built).median) == (2, 1, 0.5555)


def test_a_reply_is_a_texts_vote_before_the_workers() -> None:
    lines, replies = _cups(0.5)
    built = _build([*lines, {**lines[0], "measure_food": "glorp", "g_per_ml": 0.9}], replies)
    assert (_only(built).texts, _only(built).median) == (1, 0.5)


def test_a_workers_answer_of_another_food_votes_in_its_own_key() -> None:
    line = _line("1 cup red glorp", 1, "cup")
    replies = _by_text({"1 cup red glorp": _reply("red glorp", "cup", 1, g_per_ml=0.5)})
    built = _build([line, {**line, "measure_food": "glorp", "g_per_ml": 0.9}], replies)
    assert _of(built, GLORP).median == 0.9
    assert _of(built, FactKey("density", "red glorp", None, "")).median == 0.5


def test_a_stored_figure_with_no_food_is_no_answer_of_the_workers() -> None:
    built = _build([_line("1 cup glorp", 1, "cup", g_per_ml=0.9)], {})
    assert built.rows == []


# ---------------------------------------------------------------------------
# A later pass
# ---------------------------------------------------------------------------


def _planned(rows: Sequence[Row], replies: Mapping[str, Any], sheet: Any) -> List[mod.Change]:
    return mod.plan(rows, replies, sheet, CLASSES, allow_unread=10**6, allow_queued=10**6)


def _after(row: Row, changes: Sequence[mod.Change]) -> Row:
    [change] = changes
    return mod.read_row({"id": row.id, "text": change.written, "body_rev": 3, "derived_rev": 3, "facts_due": False,
                          **SNAP})


def test_the_replies_vote_as_they_did_once_their_lines_are_written() -> None:
    lines, replies = _cups(0.5, 0.6, 0.9, None)
    row = _row(*lines)
    first = mod.build_sheet([row], replies, NO_TRUTH)
    after = _after(row, _planned([row], replies, mod.figures(first.rows)))
    assert {line["g_per_ml"] for line in after.lines} == {mod.parse("0.6")}
    # The line whose reply gives no figure holds the key's now, and that is no answer.
    assert mod.build_sheet([after], replies, NO_TRUTH).rows == first.rows
    assert _planned([after], replies, mod.figures(first.rows)) == []


def test_a_key_of_the_previous_sheet_is_as_it_was_but_for_its_lines() -> None:
    lines, replies = _cups(0.5, 0.6)
    was = _sheet_row(GLORP, median=2.0, low=1.0, high=3.0, lines=9, flags=["spread"], owner_value="none")
    gone = _sheet_row(FactKey("item", "dorb", None, ""), fdc=50.0, source="fdc", lines=3)
    new, more = _zabs(7.0)
    built = _build([*lines, *new], {**replies, **more}, NO_TRUTH, [was, gone])
    assert [row.key.food for row in built.rows] == ["glorp", "zab", "dorb"]
    assert built.rows[0] == _sheet_row(GLORP, median=2.0, low=1.0, high=3.0, lines=2, flags=["spread"],
                                       owner_value="none")
    assert built.rows[1].median == 7.0
    assert built.rows[2] == _sheet_row(gone.key, fdc=50.0, source="fdc", lines=0)
    said = built.text()
    assert "of them of the previous sheet: 2" in said and "of them of no line now: 1" in said


def test_a_key_the_previous_sheet_had_no_figure_for_has_none_still() -> None:
    lines, replies = _cups(0.5)
    none = _sheet_row(GLORP, median=None, low=None, high=None, source="none")
    assert mod.figures(_build(lines, replies, NO_TRUTH, [none]).rows) == {}


def test_only_the_keys_worked_out_are_scored() -> None:
    lines, replies = _cups(1.0, food="glorp0x")
    more, said = _cups(1.0, food="glorp1x")
    was = _sheet_row(FactKey("density", "glorp0x", None, ""), median=1.0)
    built = _build([*lines, *more], {**replies, **said}, _truth_cups(2), [was])
    assert built.scores[0].rows == 1


def test_a_new_key_is_flagged_beside_a_seeded_one_of_the_previous_sheet() -> None:
    lines, replies = _zabs(60.0, food="blue zab")
    built = _build(lines, replies, NO_TRUTH, [_sheet_row(fdc=50.0, source="fdc")])
    assert [row.flags for row in built.rows] == [["like seeded: zab"], []]


class Library:
    """An invented library, the sheet of its last pass and the passes over it. A pass writes what it plans."""

    def __init__(self, *recipes: Sequence[Dict[str, Any]]) -> None:
        self.rows = {n: _row(*lines, n=n) for n, lines in enumerate(recipes, 1)}
        self.sheet: List[SheetRow] = []

    def put(self, n: int, *lines: Dict[str, Any], **over: Any) -> None:
        self.rows[n] = _row(*lines, n=n, **over)

    def lines(self, n: int) -> List[Dict[str, Any]]:
        return json.loads(self.rows[n].text or "")

    def run(self, replies: Mapping[str, Any], turned: bool = False) -> int:
        rows = list(self.rows.values())[:: -1 if turned else 1]
        self.sheet = mod.build_sheet(rows, replies, NO_TRUTH, self.sheet).rows
        changes = _planned(rows, replies, mod.figures(self.sheet))
        for change in changes:
            n = int(change.id[-3:])
            self.put(n, *json.loads(change.written), facts_due=change.facts_due)
        return len(changes)


@pytest.mark.parametrize("turned", [False, True])
@pytest.mark.parametrize("worker", [0.55, 2.9])
@pytest.mark.parametrize("new_key", [False, True])
def test_later_passes_are_empty_once_the_workers_lines_have_their_keys_figure(
    turned: bool, worker: float, new_key: bool
) -> None:
    lines, replies = _cups(0.5, 0.6, 0.9, 1.0)
    food = "blen" if new_key else "glorp"
    unread = _line(f"9 cups {food}", 9, "cups")
    by_worker = [_worker("1 cup of glorp", 2.0), _worker("1 full cup glorp", 2.5)]
    library = Library(lines[:2], [*lines[2:], unread], by_worker)
    assert library.run(replies, turned) == 3
    assert library.rows[2].facts_due  # queued at pass 2
    figure = {line["g_per_ml"] for line in library.lines(3)}
    assert len(figure) == 1
    assert library.run(replies, turned) == 0
    # The worker has answered it by pass 3, and another recipe beside it.
    answered = {**unread, "measure_food": food, "g_per_ml": worker}
    library.put(2, *library.lines(2)[:-1], answered)
    library.put(4, {**answered, "fallback_string": f"8 cups {food}", "amount": 8, "g_per_ml": 1.5})
    assert library.run(replies, turned) in (1, 2)
    held = {line["g_per_ml"] for n in library.rows for line in library.lines(n) if line["measure_food"] == food}
    assert len(held) == 1 and (new_key or held == figure)
    for again in (turned, not turned):
        assert library.run(replies, again) == 0


# ---------------------------------------------------------------------------
# FoodData Central's items
# ---------------------------------------------------------------------------


def _items(*rows: Tuple[str, Optional[str], str, float]) -> Dict[str, Any]:
    found = [{"food": f, "form": form, "count_word": word, "g_each": g} for f, form, word, g in rows]
    return {"densities": [], "items": found}


SIZES = _items(("zabs", "small", "", 30), ("zabs", "medium", "", 50), ("zabs", "large", "", 80))


@pytest.mark.parametrize(
    ("truth", "form", "word", "seed"),
    [
        (SIZES, "large", "", 80), (SIZES, None, "", 50), (SIZES, "diced", "", None), (SIZES, "extra large", "", None),
        (SIZES, None, "slice", None), (SIZES, "large diced", "", None),
        (_items(("zab", None, "", 7), ("zabs", "medium", "", 50)), None, "", 7),
        (_items(("zabs", "small", "", 30), ("zabs", "large", "", 80)), None, "", None),  # no medium
        (_items(("zabs", "pitted", "", 30)), None, "", None),
        (_items(("zabs", "pitted", "", 30), ("zabs", "medium", "", 50)), None, "", None),  # not sizes only
        (_items(("zabs", "pitted", "", 30)), "pitted", "", 30),
        (_items(("zab", None, "slice", 9), ("zabs", "medium", "", 50)), None, "", 50),
        (_items(("zab", None, "slice", 9), ("zabs", "medium", "", 50)), None, "slice", 9),
        (_items(("zabs", "medium", "slice", 9), ("zabs", "large", "slice", 12)), None, "slice", 9),
        (NO_TRUTH, None, "", None),
    ],
)
def test_the_seed_of_an_item_key(truth: Any, form: Optional[str], word: str, seed: Optional[float]) -> None:
    assert mod.seeds(truth).get(FactKey("item", "zab", form, word)) == seed


def test_the_truth_files_own_rows_are_each_the_seed_of_their_key() -> None:
    seeds = {key: figure for key, figure in mod.seeds(TRUTH).items() if key.kind == "item"}
    assert seeds[FactKey("item", "onion", None, "")] == seeds[FactKey("item", "onion", "medium", "")] == 110
    assert seeds[FactKey("item", "garlic", None, "clove")] == 3
    assert seeds[FactKey("item", "green cabbage", None, "head")] == 908
    assert seeds[FactKey("item", "green cabbage", None, "leaf")] == 15
    assert FactKey("item", "deglet noor date", None, "") not in seeds


@pytest.mark.parametrize(
    ("food", "form"),
    [("egg", None), ("egg", "large"), ("large egg", None), ("egg yolk", None), ("egg yolk", "large"),
     ("egg white", None), ("egg white", "large"), ("yolk", None), ("white", None), ("large white", None),
     ("eggs mix", None), ("duck egg", None), ("yolks of egg", None)],
)
def test_an_egg_key_is_never_seeded(food: str, form: Optional[str]) -> None:
    for word in ("", "piece"):
        key = FactKey("item", food, form, word)
        assert mod.is_egg_key(key) and key not in mod.seeds(_items((food, form, word, 50)))


@pytest.mark.parametrize("food", ["eggplant", "white mushroom", "egret", "white onion", "yolky", "zab"])
def test_a_food_that_is_no_egg_is_seeded(food: str) -> None:
    key = FactKey("item", food, None, "")
    assert not mod.is_egg_key(key) and mod.seeds(_items((food, None, "", 50)))[key] == 50


def test_the_list_of_egg_parts_names_every_one_the_truth_file_and_the_constants_hold() -> None:
    # convert.ts: ``FOODS.eggs`` { whole, yolk, white }.
    assert sorted(mod.EGG_PARTS.values()) == ["white", "whole", "yolk"]
    assert all(mod.is_egg_key(FactKey("item", name, None, "")) for name in mod.EGG_PARTS)
    eggs = {row["food"] for row in TRUTH["items"] if re.search(r"\beggs?\b|yolk|\bwhites?\b", row["food"])}
    eggs.discard("white mushrooms")
    assert eggs == {"eggs", "egg whites", "egg yolks"}
    keys = [key for key in mod.truth_items(TRUTH) if key.food in ("egg", "egg white", "egg yolk")]
    assert len(keys) == 6 and not set(keys) & set(mod.seeds(TRUTH))
    assert not any("egg" in key.food.split() for key in mod.seeds(TRUTH))


def test_the_first_of_two_rows_of_one_item_is_its_figure() -> None:
    assert mod.truth_items(_items(("zab", None, "", 5), ("zabs", None, "", 6))) == {ZAB: 5}


def test_a_seed_is_the_rows_figure_and_its_median_stays() -> None:
    row = _only(_build(*_zabs(60.0, 70.0, 90.0), SIZES))
    assert (row.source, row.fdc, row.median, row.figure) == ("fdc", 50, 70.0, 50)
    assert mod.figures([row]) == {ZAB: 50}


@pytest.mark.parametrize(
    ("answer", "far"), [(75.0, False), (75.1, True), (33.4, False), (33.3, True), (50.0, False)]
)
def test_a_seed_over_one_and_a_half_times_from_the_keys_median_is_flagged(answer: float, far: bool) -> None:
    built = _build(*_zabs(answer), SIZES)
    assert _only(built).flags == (["far from fdc"] if far else [])
    assert ("keys flagged, far from fdc: 1" in built.text()) is far


def test_only_a_seeded_key_can_be_far_from_a_seed() -> None:
    assert _only(_build(*_zabs(900.0))).flags == []


def test_a_key_with_no_answer_is_seeded_too_and_is_not_flagged_for_it() -> None:
    row = _only(_build(*_zabs(None), SIZES))
    assert (row.median, row.figure, row.flags) == (None, 50, [])


def test_an_unseeded_item_that_shares_a_seeded_ones_last_word_is_named() -> None:
    a, said = _zabs(60.0)
    b, more = _zabs(60.0, food="blue zab")
    c, third = _zabs(60.0, food="zab cake")
    d, fourth = _cups(0.5, food="zab")
    built = _build([*a, *b, *c, *d], {**said, **more, **third, **fourth}, SIZES)
    assert [(row.key.food, row.key.kind, row.flags) for row in built.rows if row.flags] == [
        ("blue zab", "item", ["like seeded: zab"])
    ]
    assert "keys flagged, like seeded: 1" in built.text() and "zab" not in built.text()


def test_a_seeded_name_of_several_words_is_met_by_its_last() -> None:
    a, said = _zabs(60.0, food="red zab")
    b, more = _zabs(60.0, food="blue zab")
    built = _build([*a, *b], {**said, **more}, _items(("red zabs", None, "", 50)))
    assert [row.flags for row in built.rows] == [["like seeded: red zab"], []]


# ---------------------------------------------------------------------------
# FoodData Central's densities
# ---------------------------------------------------------------------------


def _densities(*rows: Tuple[str, Optional[str], str, float], state: str = "solid") -> Dict[str, Any]:
    found = [{"food": f, "form": form, "state": state, "g_per_ml": g, "from": of} for f, form, of, g in rows]
    return {"densities": found, "items": []}


GLORPS = _densities(("glorps", None, "tbsp", 0.3), ("glorps", None, "cup", 0.5), ("glorps", None, "tsp", 0.2))


@pytest.mark.parametrize(
    ("truth", "form", "seed"),
    [
        (GLORPS, None, 0.5),  # the cup's, though a spoon's row comes first
        (_densities(("glorps", None, "tbsp", 0.3), ("glorps", None, "tsp", 0.2)), None, 0.3),
        (GLORPS, "ground", None),  # a form the truth's row has not
        (_densities(("glorps", "ground", "cup", 0.4)), None, None),
        (_densities(("glorps", "ground", "cup", 0.4)), "ground", 0.4),
        (_densities(("glorps", None, "cup", 0.5), state="liquid"), None, 0.5),  # the state is not read
        (NO_TRUTH, None, None),
    ],
)
def test_the_seed_of_a_density_key(truth: Any, form: Optional[str], seed: Optional[float]) -> None:
    assert mod.seeds(truth).get(FactKey("density", "glorp", form, "")) == seed


def test_a_density_seeds_no_item_and_an_item_no_density() -> None:
    truth = {"densities": GLORPS["densities"], "items": _items(("zab", None, "", 7))["items"]}
    assert mod.seeds(truth) == {GLORP: 0.5, ZAB: 7}


@pytest.mark.parametrize("food", ["egg whites", "egg yolks", "eggs"])
def test_an_egg_density_is_never_seeded(food: str) -> None:
    assert mod.seeds(_densities((food, None, "cup", 1.027))) == {}


def test_the_truth_files_densities_are_each_the_seed_of_their_key_but_the_eggs() -> None:
    seeded = {key: figure for key, figure in mod.seeds(TRUTH).items() if key.kind == "density"}
    truth = mod.truth_densities(TRUTH)
    eggs = {key for key in truth if mod.is_egg_key(key)}
    assert {key.food for key in eggs} == {"egg white", "egg yolk"}
    assert seeded == {key: figure for key, (_, figure) in truth.items() if key not in eggs}
    assert len(seeded) == len(truth) - 2


def test_a_density_seed_is_the_rows_figure_and_its_median_stays() -> None:
    lines, replies = _cups(0.6, 0.7, 0.8)
    row = _only(_build(lines, replies, GLORPS))
    assert (row.source, row.fdc, row.median, row.figure, row.flags) == ("fdc", 0.5, 0.7, 0.5, [])
    assert "of them seeded: 1" in _build(lines, replies, GLORPS).text()


@pytest.mark.parametrize(("answer", "far"), [(0.75, False), (0.7501, True), (0.3334, False), (0.3333, True)])
def test_a_density_seed_over_one_and_a_half_times_from_its_median_is_flagged(answer: float, far: bool) -> None:
    assert _only(_build(*_cups(answer), GLORPS)).flags == (["far from fdc"] if far else [])


def test_a_seeded_densitys_lines_take_the_seed_in_the_plan() -> None:
    lines, replies = _cups(0.6, 0.7, 0.8)
    row = _row(*lines)
    sheet = mod.figures(mod.build_sheet([row], replies, GLORPS).rows)
    assert sheet == {GLORP: 0.5}
    [change] = _planned([row], replies, sheet)
    assert {line["g_per_ml"] for line in json.loads(change.written)} == {mod.parse("0.5")}


def test_an_owners_value_is_the_figure_over_a_density_seed() -> None:
    row = _only(_build(*_cups(0.6), GLORPS))
    row.owner_value = "0.45"
    assert mod.figures([row]) == {GLORP: 0.45}
    row.owner_value = "none"
    assert mod.figures([row]) == {GLORP: None}


def test_an_unseeded_density_that_shares_a_seeded_ones_last_word_is_named() -> None:
    a, said = _cups(0.6)
    b, more = _cups(0.6, food="blue glorp")
    c, third = _zabs(6.0, food="red glorp")
    built = _build([*a, *b, *c], {**said, **more, **third}, GLORPS)
    assert [(row.key.food, row.key.kind, row.flags) for row in built.rows if row.flags] == [
        ("blue glorp", "density", ["like seeded: glorp"])
    ]


def test_a_previous_sheet_keeps_its_densities_and_a_new_key_is_seeded() -> None:
    lines, replies = _cups(0.6)
    blens, more = _cups(0.9, food="blen")
    dorbs, third = _cups(0.9, food="dorb")
    old = _sheet_row(GLORP, fdc=0.4, source="fdc", median=0.6, low=0.6, high=0.6)
    unseeded = _sheet_row(FactKey("density", "dorb", None, ""), median=0.9, low=0.9, high=0.9)
    truth = _densities(("glorps", None, "cup", 0.5), ("blens", None, "cup", 0.8), ("dorbs", None, "cup", 0.3))
    built = _build([*lines, *blens, *dorbs], {**replies, **more, **third}, truth, [old, unseeded])
    assert _of(built, GLORP) == replace(old, lines=1)
    assert _of(built, unseeded.key) == replace(unseeded, lines=1)
    new = _of(built, FactKey("density", "blen", None, ""))
    assert (new.source, new.fdc, new.figure, new.median) == ("fdc", 0.8, 0.8, 0.9)


def test_seeding_densities_does_not_change_the_score(monkeypatch: pytest.MonkeyPatch) -> None:
    built, _ = _scored(4, 1.0, 1.3, 2.0)
    assert {row.source for row in built.rows} == {"fdc"}
    monkeypatch.setattr(mod, "seeds", lambda truth: {})
    unseeded, _ = _scored(4, 1.0, 1.3, 2.0)
    assert {row.source for row in unseeded.rows} == {"volume"}
    assert built.scores == unseeded.scores
    assert [(s.rows, s.right) for s in built.scores] == [(4, 0), (0, 0), (0, 0)]


def test_the_commonest_key_is_first_and_ties_go_by_name() -> None:
    one, said = _zabs(5.0, food="dorb")
    two, more = _zabs(5.0, 5.0, food="worb")
    three, third = _zabs(5.0, food="blen")
    built = _build([*one, *two, *three], {**said, **more, **third})
    assert [row.key.food for row in built.rows] == ["worb", "blen", "dorb"]


# ---------------------------------------------------------------------------
# Flags
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("high", "flagged"), [(15.0, False), (15.01, True)])
def test_a_spread_over_one_and_a_half_is_flagged(high: float, flagged: bool) -> None:
    assert _only(_build(*_zabs(10.0, high))).flags == (["spread"] if flagged else [])


def test_the_spread_is_of_the_answers_the_median_is_of() -> None:
    lines, replies = _cups(0.5, 0.5, 0.5)
    grams, more = _cups(2.0, unit="g")
    assert _only(_build([*lines, *grams], {**replies, **more})).flags == []


@pytest.mark.parametrize(("texts", "lines", "flagged"), [(2, 20, True), (2, 19, False), (3, 20, False), (0, 20, True)])
def test_a_common_key_of_few_texts_is_flagged(texts: int, lines: int, flagged: bool) -> None:
    made, replies = _cups(*[0.5] * texts) if texts else _cups(None)
    built = _build([*made, *[made[0]] * (lines - len(made))], replies)
    assert ("few texts" in _only(built).flags) is flagged


@pytest.mark.parametrize(
    ("states", "flagged"), [(("solid", "liquid"), True), (("solid", "solid"), False), ((None, "solid"), False)]
)
def test_lines_of_two_stored_states_are_flagged(states: Any, flagged: bool) -> None:
    lines, replies = _cups(0.5, 0.5)
    built = _build([{**line, "state": s} for line, s in zip(lines, states, strict=True)], replies)
    assert _only(built).flags == (["states differ"] if flagged else [])


@pytest.mark.parametrize(
    ("a", "b", "flagged"),
    [
        ("blookies", "blookie", True), ("bliche", "bliches", True), ("red blookies", "red blookie", True),
        ("knaves", "knaf", True), ("blives", "blife", True), ("blozzes", "blozz", True),
        ("red blookies", "blue blookie", False), ("blookies", "blookie cake", False),
        ("gloss", "glos", True), ("glorp", "zab", False),
    ],
)
def test_two_names_a_plural_may_make_one_are_flagged(a: str, b: str, flagged: bool) -> None:
    one, said = _zabs(5.0, food=a)
    two, more = _zabs(5.0, food=b)
    built = _build([*one, *two], {**said, **more})
    foods = [row.key.food for row in built.rows]
    assert len(set(foods)) == 2
    for row in built.rows:
        other = foods[1 - foods.index(row.key.food)]
        assert row.flags == ([f"plural: {other}"] if flagged else [])


def test_names_that_fold_together_are_one_key_and_no_flag() -> None:
    one, said = _zabs(5.0)
    two, more = _zabs(5.0, food="zabs")
    assert (_only(_build([*one, *two], {**said, **more})).flags, 1) == ([], 1)


def test_names_of_two_forms_or_kinds_are_not_flagged() -> None:
    one, said = _zabs(5.0, food="blookies")
    two, more = _cups(0.5, food="blookie")
    assert all(row.flags == [] for row in _build([*one, *two], {**said, **more}).rows)


# ---------------------------------------------------------------------------
# The score
# ---------------------------------------------------------------------------


def _truth_cups(count: int) -> Dict[str, Any]:
    rows = [{"food": f"glorp{n}x", "form": None, "state": "solid", "g_per_ml": 1.0, "from": "cup"}
            for n in range(count)]
    return {"densities": rows, "items": []}


def _scored(count: int, *figures: float) -> Tuple[BuiltSheet, Dict[str, mod.SheetScore]]:
    lines: List[Dict[str, Any]] = []
    replies: Dict[str, Any] = {}
    for n in range(count):
        some, said = _cups(*figures, food=f"glorp{n}x")
        lines += some
        replies.update(said)
    built = _build(lines, replies, _truth_cups(count))
    return built, {score.kind: score for score in built.scores}


def test_the_score_is_of_the_median_and_of_its_own_answers_on_the_same_rows() -> None:
    built, scores = _scored(4, 1.0, 1.1, 2.0)
    assert (scores["cup"].rows, scores["cup"].right, scores["cup"].share) == (4, 4, 1.0)
    assert scores["cup"].own == pytest.approx(2 / 3) and scores["cup"].recorded == 0.774
    assert (scores["spoon"].rows, scores["item"].rows) == (0, 0)
    assert (scores["spoon"].recorded, scores["item"].recorded) == (0.693, 0.582)
    said = built.text()
    assert "cup: the median is right on 4 of 4 rows (100.0%), its own answers on 66.7%; recorded 77.4%" in said
    assert "under 30 cup rows matched: no comparison was possible" in said and "glorp" not in said


@pytest.mark.parametrize(("figure", "right"), [(1.15, 1), (1.16, 0), (0.85, 1), (0.84, 0)])
def test_a_density_is_right_within_fifteen_in_a_hundred(figure: float, right: int) -> None:
    assert _scored(1, figure)[1]["cup"].right == right


@pytest.mark.parametrize(("figure", "right"), [(62.5, 1), (62.6, 0), (37.5, 1), (37.4, 0)])
def test_an_item_is_right_within_a_quarter_and_a_seed_is_not_what_is_scored(figure: float, right: int) -> None:
    lines, replies = _zabs(figure)
    lines = [{**lines[0], "unit": "medium"}]
    built = _build(lines, _by_text({"1 zab": _reply("zab", None, 1, g_each=figure)}), SIZES)
    assert _only(built).source == "fdc"
    assert [(s.kind, s.rows, s.right) for s in built.scores][2] == ("item", 1, right)


def test_each_row_of_the_truth_counts_once_however_many_answers_it_has() -> None:
    a, said = _cups(1.0, food="glorp0x")
    b, more = _cups(2.0, 2.0, 2.0, food="glorp1x")
    [cup, *_] = _build([*a, *b], {**said, **more}, _truth_cups(2)).scores
    assert (cup.rows, cup.right, cup.own) == (2, 1, 0.5)


def test_a_key_of_several_measures_is_one_row_the_cups_and_its_state_is_not_read() -> None:
    def row(of: str, figure: float, state: str) -> Dict[str, Any]:
        return {"food": "glorps", "form": None, "state": state, "g_per_ml": figure, "from": of}

    truth = {"densities": [row("tbsp", 0.1, "solid"), row("cup", 0.5, "liquid"), row("tsp", 0.2, "solid"),
                           row("cup", 0.9, "solid")], "items": []}
    assert mod.truth_densities(truth) == {GLORP: ("cup", 0.5)}
    truth["densities"] = truth["densities"][::2]
    assert mod.truth_densities(truth) == {GLORP: ("spoon", 0.1)}
    built = _build(*_cups(0.1), truth)
    assert [(s.kind, s.rows, s.right) for s in built.scores] == [("cup", 0, 0), ("spoon", 1, 1), ("item", 0, 0)]


def test_the_truth_files_rows_are_one_each() -> None:
    found = Counter(kind for kind, _ in mod.truth_densities(TRUTH).values())
    assert sum(found.values()) == len({(r["food"], r["form"]) for r in TRUTH["densities"]})
    assert found["cup"] == len({(r["food"], r["form"]) for r in TRUTH["densities"] if r["from"] == "cup"})
    assert len(mod.truth_items(TRUTH)) == len(TRUTH["items"])


def test_a_key_with_no_answer_matches_no_row() -> None:
    lines, replies = _cups(None, food="glorp0x")
    assert _build(lines, replies, _truth_cups(1)).scores[0].rows == 0


def _score(rows: int, right: int, own: float) -> List[mod.SheetScore]:
    others = [mod.SheetScore(kind, 100, 0, 1.0, 0.5) for kind in ("spoon", "item")]
    return [mod.SheetScore("cup", rows, right, own, 0.865), *others]


@pytest.mark.parametrize(
    ("rows", "right", "own", "refused"),
    [(100, 80, 0.85, False), (100, 80, 0.851, True), (30, 15, 0.56, True), (29, 0, 1.0, False), (100, 90, 0.5, False),
     (40, 30, 0.8, False), (0, 0, 0.0, False)],
)
def test_medians_over_five_points_under_their_own_answers_are_refused(
    rows: int, right: int, own: float, refused: bool
) -> None:
    if not refused:
        mod.check_scores(_score(rows, right, own))
        return
    with pytest.raises(RefusedError, match="no sheet is written"):
        mod.check_scores(_score(rows, right, own))


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------

MADE = {"snapshot": "a" * 64, "replies": "b" * 64, "truth": "c" * 64, "rules": "d" * 64, "model": "zz-1.5_x"}


def _sheet_row(key: FactKey = ZAB, **over: Any) -> SheetRow:
    values: Dict[str, Any] = {
        "lines": 4, "texts": 2, "volume_texts": 0, "weight_texts": 0, "median": 1.5, "low": 1.0, "high": 2.0,
        "source": "all", "fdc": None, **over,
    }
    return SheetRow(key, **values)


def _written(tmp_path: Path, *rows: SheetRow) -> Path:
    path = tmp_path / "sheet.csv"
    path.unlink(missing_ok=True)
    mod.write_sheet(rows, MADE, path)
    return path


def _cells_of(path: Path) -> List[List[str]]:
    return list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="")))


def _save(path: Path, cells: Sequence[Sequence[str]], encoding: str = "utf-8-sig", delimiter: str = ",") -> None:
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter).writerows(cells)
    path.write_bytes(out.getvalue().encode(encoding))


def test_the_columns_are_the_ones_asked_for_and_fdcs_figure_and_a_check_after_them(tmp_path: Path) -> None:
    path = _written(tmp_path, _sheet_row(FactKey("density", "crème", "cold", ""), flags=["spread", "few texts"]))
    data = path.read_bytes()
    assert data.startswith(b"\xef\xbb\xbf# measure facts sheet snapshot=" + b"a" * 64)
    cells = _cells_of(path)
    assert cells[1] == ["kind", "food", "form", "count_word", "lines", "texts", "volume_texts", "weight_texts",
                        "median", "low", "high", "source", "owner_value", "flag", "fdc", "check"]
    assert cells[2][:-1] == ["density", "crème", "cold", "", "4", "2", "0", "0", "1.5", "1", "2", "all", "",
                             "spread; few texts", ""]
    assert re.fullmatch("r[0-9a-f]{12}", cells[2][-1])
    assert len(cells[0]) == 1


@pytest.mark.parametrize(
    ("number", "text"),
    [(20000.0, "20000"), (0.01, "0.01"), (0.5, "0.5"), (12340.0, "12340"), (1e-05, "0.00001"), (3.0, "3")],
)
def test_a_figure_is_written_plain(number: float, text: str) -> None:
    assert mod._plain(number) == text


ODD = ["=sum(a1)", "+zab", "-zab", "@zab", "'zab", "''zab", "＝zab", "z=ab", 'z"ab, "c"', "zab; blen", "crème",
       "none", "zab x"]


@pytest.mark.parametrize("word", ODD)
def test_a_sheet_reads_back_and_no_cell_is_a_formula(tmp_path: Path, word: str) -> None:
    rows = [_sheet_row(FactKey("item", word, word, word), owner_value="none"), _sheet_row(fdc=50.0, source="fdc"),
            _sheet_row(GLORP, median=None, low=None, high=None, source="none", flags=["no figure"])]
    path = _written(tmp_path, *rows)
    made, read = mod.read_sheet(path)
    assert read == rows and {name: made[name] for name in MADE} == MADE
    for cells in _cells_of(path)[1:]:
        assert not any(cell and cell[0] in "=+-@\t\r＝" for cell in cells)


@pytest.mark.parametrize("cell", ["spread; few texts", "spread;few texts", " spread ;  few texts ;"])
def test_the_flags_are_split_at_each_semicolon_and_stripped(tmp_path: Path, cell: str) -> None:
    path = _written(tmp_path, _sheet_row(flags=["spread", "few texts"]))
    cells = _cells_of(path)
    assert cells[2][13] == "spread; few texts"
    cells[2][13] = cell
    _save(path, cells)
    assert mod.read_sheet(path)[1][0].flags == ["spread", "few texts"]


def test_a_sheet_is_never_written_over(tmp_path: Path) -> None:
    path = _written(tmp_path, _sheet_row())
    with pytest.raises(FileExistsError):
        mod.write_sheet([], MADE, path)


def test_what_the_owner_and_a_spreadsheet_may_change(tmp_path: Path) -> None:
    path = _written(tmp_path, _sheet_row(), _sheet_row(GLORP, flags=["spread"]))
    stamp, columns, one, two = _cells_of(path)
    one[12], one[8] = " NONE ", "1.50"
    two[12] = "0.75"
    # Sorted, the stamp's line padded, an empty line, and no mark.
    _save(path, [stamp + [""] * 15, columns, two, one, [""] * 16], encoding="utf-8")
    _, rows = mod.read_sheet(path)
    assert [row.key for row in rows] == [GLORP, ZAB]
    assert mod.figures(rows) == {GLORP: 0.75, ZAB: None}


@pytest.mark.parametrize(
    ("column", "value"),
    [(1, "zob"), (2, "large"), (3, "tub"), (4, "5"), (5, "9"), (8, "1.6"), (9, "1.1"), (10, "2.1"), (11, "volume"),
     (14, "3"), (0, "density"), (8, ""), (6, "1"), (7, "1"), (13, "looked at"), (13, ""), (13, "few texts"),
     (13, "spread; few texts; x"), (15, ""), (15, "r000000000000")],
)
def test_a_sheet_changed_anywhere_else_is_refused_by_row(tmp_path: Path, column: int, value: str) -> None:
    path = _written(tmp_path, _sheet_row(GLORP), _sheet_row(flags=["spread"]))
    cells = _cells_of(path)
    cells[3][column] = value
    _save(path, cells)
    with pytest.raises(RefusedError, match=r"row 4 \((item|density)\): a cell other than owner_value") as caught:
        mod.read_sheet(path)
    assert "looked" not in str(caught.value) and "zob" not in str(caught.value)


@pytest.mark.parametrize("name", ["snapshot", "replies", "truth", "rules", "model"])
def test_a_stamp_changed_by_hand_is_refused(tmp_path: Path, name: str) -> None:
    path = _written(tmp_path, _sheet_row())
    cells = _cells_of(path)
    other = "other" if name == "model" else "e" * 64
    cells[0] = [cells[0][0].replace(f"{name}={MADE[name]}", f"{name}={other}")]
    _save(path, cells)
    with pytest.raises(RefusedError, match="first line"):
        mod.read_sheet(path)


@pytest.mark.parametrize("change", ["lost", "twice", "no stamp", "columns", "semicolons", "cp1252", "wide"])
def test_a_sheet_that_is_not_whole_is_refused(tmp_path: Path, change: str) -> None:
    path = _written(tmp_path, _sheet_row(FactKey("item", "crème", None, "")), _sheet_row())
    cells = _cells_of(path)
    encoding, delimiter = "utf-8-sig", ","
    if change == "lost":
        cells.pop()
    elif change == "twice":
        cells.append(cells[-1])
    elif change == "no stamp":
        cells = cells[1:]
    elif change == "columns":
        cells[1][4], cells[1][5] = cells[1][5], cells[1][4]
    elif change == "semicolons":
        delimiter = ";"
    elif change == "cp1252":
        encoding = "cp1252"
    else:
        cells[2].append("x")
    _save(path, cells, encoding, delimiter)
    with pytest.raises(RefusedError) as caught:
        mod.read_sheet(path)
    assert "zab" not in str(caught.value) and "crème" not in str(caught.value)


@pytest.mark.parametrize(
    ("rows", "why"),
    [([_sheet_row(), _sheet_row(lines=5)], r"row 4 \(item\): a key that is there twice"),
     ([_sheet_row(FactKey("other", "zab", None, ""))], r"row 3 \(no kind\): no row"),  # type: ignore[arg-type]
     ([_sheet_row(source="owner")], r"row 3 \(item\): no row"),
     ([_sheet_row(FactKey("item", "", None, ""))], r"row 3 \(item\): no row"),
     ([_sheet_row(median=20001.0)], r"row 3 \(item\): not from"),
     ([_sheet_row(lines=-1)], r"row 3 \(item\): a count")],
)
def test_a_row_a_sheet_cannot_hold_is_refused(tmp_path: Path, rows: List[SheetRow], why: str) -> None:
    with pytest.raises(RefusedError, match=why):
        mod.read_sheet(_written(tmp_path, *rows))


@pytest.mark.parametrize("content", [b"", b"\r\n", b"\xef\xbb\xbf", b"\xff\xfe", b"x"])
def test_a_file_that_is_no_sheet_is_refused(tmp_path: Path, content: bytes) -> None:
    (tmp_path / "x.csv").write_bytes(content)
    with pytest.raises(RefusedError):
        mod.read_sheet(tmp_path / "x.csv")


@pytest.mark.parametrize(
    ("key", "value", "figure"),
    [(ZAB, "50", 50.0), (ZAB, " 50.5 ", 50.5), (ZAB, "0.01", 0.01), (ZAB, "20000", 20000.0), (ZAB, "12.3456", 12.35),
     (GLORP, "0.02", 0.02), (GLORP, "3", 3.0), (ZAB, "none", None), (ZAB, "None", None)],
)
def test_an_owners_value_is_the_figure(tmp_path: Path, key: FactKey, value: str, figure: Optional[float]) -> None:
    path = _written(tmp_path, _sheet_row(key, owner_value=value, fdc=7.0 if key is ZAB else None))
    assert mod.figures(mod.read_sheet(path)[1]) == {key: figure}


@pytest.mark.parametrize(
    ("key", "value"),
    [(ZAB, v) for v in ("x", "0,5", "1e3", "nan", "inf", "-5", "=5", "+5", "5 g", "0", "0.009", "20001", "٥", "1/2",
                        "5.", ".5", "null", "1" * 400)]
    + [(GLORP, v) for v in ("3.01", "0.019", "50")],
)
def test_an_owners_value_that_is_no_figure_is_refused_by_row_and_kind(
    tmp_path: Path, key: FactKey, value: str
) -> None:
    path = _written(tmp_path, _sheet_row(FactKey("item", "blen", None, "")), _sheet_row(key))
    cells = _cells_of(path)
    cells[3][12] = value
    _save(path, cells)
    with pytest.raises(RefusedError, match=rf"row 4 \({key.kind}\): owner_value") as caught:
        mod.read_sheet(path)
    assert key.food not in str(caught.value)


def test_an_override_fills_the_row_of_its_key() -> None:
    rows = [_sheet_row(), _sheet_row(GLORP, owner_value="0.5")]
    assert mod.take_overrides(rows, [_sheet_row(GLORP), _sheet_row(owner_value="None", lines=9)]) == []
    assert [row.owner_value for row in rows] == ["None", "0.5"]
    mod.take_overrides(rows, [_sheet_row(owner_value="none")])


@pytest.mark.parametrize("other", [GLORP, FactKey("item", "zab", "large", ""), FactKey("item", "zab", None, "tub")])
def test_an_override_of_a_key_no_line_has_now_is_kept_and_named_by_its_row(other: FactKey) -> None:
    rows = [_sheet_row()]
    overrides = [_sheet_row(), _sheet_row(other, owner_value="0.5", lines=7), _sheet_row(owner_value="2")]
    [warning] = mod.take_overrides(rows, overrides)
    assert f"row 4 ({other.kind}): no line has its key now; it is kept" in warning and other.food not in warning
    assert rows == [_sheet_row(owner_value="2"), _sheet_row(other, owner_value="0.5", lines=0)]
    assert mod.figures(rows) == {ZAB: 2.0, other: 0.5}


def test_an_override_with_no_owners_value_is_not_kept() -> None:
    rows = [_sheet_row()]
    assert mod.take_overrides(rows, [_sheet_row(GLORP)]) == [] and rows == [_sheet_row()]


def test_an_override_that_differs_from_the_sheets_own_is_refused() -> None:
    rows = [_sheet_row(owner_value="5")]
    with pytest.raises(RefusedError, match=r"row 3 \(item\): the sheet has another"):
        mod.take_overrides(rows, [_sheet_row(owner_value="6")])
    assert rows[0].owner_value == "5"


def test_a_key_with_no_figure_is_not_in_the_plans_figures() -> None:
    assert mod.figures([_sheet_row(median=None, source="none")]) == {}
    assert mod.figures([_sheet_row()]) == {ZAB: 1.5}


# ---------------------------------------------------------------------------
# What a plan makes of a key with no figure
# ---------------------------------------------------------------------------


def test_a_key_the_owner_set_to_none_writes_no_figure_and_leaves_a_stored_one() -> None:
    lines, _ = _cups(0.5, 0.9)
    said = {f"{n} cup glorp": _reply("glorp", "cup", n, g_per_ml=0.5, form="cup") for n in (1, 2)}
    replies, key = _by_text(said), FactKey("density", "glorp", "cup", "")
    stored = _worker("1 full cup glorp", 0.7, measure_form="cup")
    row = _row(*lines, stored, {**lines[0], "g_per_ml": 0.8})
    report = mod.Report()
    changes = mod.plan([row], replies, {key: None}, CLASSES, report)
    written = json.loads(changes[0].written)
    assert [line["g_per_ml"] for line in written] == [None, None, 0.7, 0.8]
    assert {(line["measure_food"], line["measure_form"]) for line in written} == {("glorp", "cup")}
    assert report.figures == Counter({"its key has none": 4})
    assert _planned([_after(row, changes)], replies, {key: None}) == []


def test_lines_that_keep_their_own_answer_keep_it_beside_a_key_of_none() -> None:
    sized, keyless = "1 tub zab, 400 g", "2 cloves zab"
    said = {sized: _reply("zab", "tub", 1, g_each=400.0), keyless: _reply("zab", None, 2, g_each=3.0)}
    none = {FactKey("item", "zab", None, word): None for word in ("", "tub", "clove")}
    [change] = _planned([_row(_line(sized, 1, "tub"), _line(keyless, 2, None))], _by_text(said), none)
    assert [line["g_each"] for line in json.loads(change.written)] == [400.0, 3.0]


def test_a_line_not_asked_has_no_figure_whatever_its_text_was_answered() -> None:
    lines, replies = _cups(0.5)
    report = mod.Report()
    mod.plan([_row({**lines[0], "kind": "heading"}, {**lines[0], "amount": None})], replies, {}, CLASSES, report)
    assert +report.figures == Counter()


def test_a_key_the_sheet_does_not_hold_gives_nothing() -> None:
    lines, replies = _cups(0.5)
    report = mod.Report()
    [change] = mod.plan([_row(*lines)], replies, {}, CLASSES, report)
    assert json.loads(change.written)[0]["g_per_ml"] is None
    assert report.figures == Counter({"its key has none": 1})


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


class Files:
    """A snapshot, its replies file, stamped as ``ask`` stamps one, and the two commands over them."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.snapshot, self.replies = folder / "snapshot.jsonl", folder / "replies.jsonl"
        self.out, self.sql, self.record = folder / "sheet.csv", folder / "sql", folder / "record.jsonl"
        self.lines, self.said = _cups(0.5, 0.6, 0.9)
        self.write_snapshot()
        self.write_replies()

    def write_snapshot(self, *rows: Row) -> None:
        rows = rows or (_row(*self.lines),)
        self.snapshot.unlink(missing_ok=True)
        mod.write_lines(
            [{"id": r.id, "text": r.text, "body_rev": r.body_rev, "derived_rev": r.derived_rev,
              "facts_due": r.facts_due, "derived_attempts": r.derived_attempts,
              "derived_attempts_rev": r.derived_attempts_rev, "facts_claimed_at": r.facts_claimed_at,
              "read_at": r.read_at} for r in rows], self.snapshot,
        )

    def write_replies(self, **stamp: Any) -> None:
        records: List[Dict[str, Any]] = [{**measure_benchmark.stamp("refine"), "created": "2026-12-01", **stamp},
                                         {"call": 1, "at": "2026-12-01T12:00:00+00:00"}]
        records += [
            {"key": key, "outcome": "answered", "answer": dict(reply.answer), "unit": reply.unit,
             "amount": reply.amount, "state": "solid", "call": 1, "day": "2026-12-01"}
            for key, reply in self.said.items()
        ]
        self.replies.write_text("".join(json.dumps(r) + "\n" for r in records), "ascii", newline="\n")

    def sheet(self, *more: str, out: Optional[Path] = None, truth: Path = measure_benchmark.TRUTH,
              which: Sequence[str] = ("--first",)) -> int:
        return mod.main(["sheet", "--snapshot", str(self.snapshot), "--replies", str(self.replies),
                         "--truth", str(truth), "--out", str(out or self.out), *which, *more])

    def plan(self, *more: str, classes: str = "1,2,5,6", of: bool = True) -> int:
        inputs = ["--replies", str(self.replies), "--sheet", str(self.out)] if of else []
        return mod.main(["plan", "--snapshot", str(self.snapshot), "--classes", classes, "--sql", str(self.sql),
                         "--record", str(self.record), *inputs, *more])

    def edit(self, value: str, row: int = 2, column: int = 12) -> None:
        cells = _cells_of(self.out)
        cells[row][column] = value
        _save(self.out, cells)

    def figures(self) -> List[Any]:
        [change] = mod.read_record(self.record).changes
        return [line["g_per_ml"] for line in json.loads(change.written)]


@pytest.fixture(name="files")
def files_fixture(tmp_path: Path) -> Files:
    return Files(tmp_path)


Out = pytest.CaptureFixture[str]


def test_a_sheet_is_built_and_a_plan_is_made_of_it(files: Files, capsys: Out) -> None:
    assert files.sheet() == 0
    made, [row] = mod.read_sheet(files.out)
    assert _tuple(row) == (3, 3, 3, 0, 0.6, 0.5, 0.9, "volume")
    assert made["snapshot"] == mod._sha(files.snapshot) and made["replies"] == mod._sha(files.replies)
    stamp = measure_benchmark.stamp("refine")
    assert {name: made[name] for name in ("truth", "rules", "model")} == {
        name: stamp[name] for name in ("truth", "rules", "model")}
    said = capsys.readouterr().out
    for count in ("keys: 1 (1 densities, 0 items)", "of them with a figure: 1", "of them seeded: 0",
                  "texts unread: 0 of 3", "texts given up: 0 of 3", "lines with a key: 3",
                  "of the 300 commonest keys: 3", "keys flagged, spread: 1"):
        assert count in said
    assert files.plan() == 0
    assert files.figures() == [0.6, 0.6, 0.6]
    said += capsys.readouterr().out
    assert "a line's figure: its key's: 3" in said and "glorp" not in said


@pytest.mark.parametrize(("value", "figures"), [("0.7", [0.7] * 3), ("none", [None] * 3)])
def test_the_owners_value_in_the_sheet_is_what_is_planned(files: Files, value: str, figures: List[float]) -> None:
    files.sheet()
    files.edit(value)
    assert files.plan() == 0 and files.figures() == figures


def test_an_overrides_file_is_taken_by_the_first_sheet_alone(files: Files, capsys: Out) -> None:
    files.sheet()
    files.edit("0.7")
    checked = files.folder / "checked.csv"
    files.out.rename(checked)
    files.sheet("--overrides", str(checked))
    assert mod.read_sheet(files.out)[1][0].owner_value == "0.7"
    assert "unrecognized arguments: --overrides" in _refused(capsys, lambda: files.plan("--overrides", str(checked)))
    assert not files.record.exists() and not files.sql.exists()
    assert files.plan() == 0 and files.figures() == [0.7] * 3


def test_an_override_of_a_key_that_has_gone_is_warned_of_and_a_malformed_row_refuses(files: Files, capsys: Out) -> None:
    files.write_snapshot(_row(*files.lines, {**_worker("1 cup blen", 0.4), "measure_food": "blen"}))
    files.sheet()
    files.edit("0.7", row=3)
    checked = files.out.rename(files.folder / "checked.csv")
    files.write_snapshot()
    capsys.readouterr()
    assert files.sheet("--overrides", str(checked)) == 0
    said = capsys.readouterr().out
    assert "the overrides' row 4 (density): no line has its key now; it is kept" in said and "blen" not in said
    assert "of them of no line now: 1" in said
    _, rows = mod.read_sheet(files.out)
    assert [(row.key.food, row.lines, row.owner_value) for row in rows] == [("glorp", 3, ""), ("blen", 0, "0.7")]
    assert files.plan() == 0
    checked.write_bytes(checked.read_bytes().replace(b"0.7", b"lots"))
    files.out.unlink()
    assert "row 4 (density): owner_value" in _refused(capsys, lambda: files.sheet("--overrides", str(checked)))
    assert not files.out.exists()


def _foods(count: int, food: Any = "glorp", **over: Any) -> Row:
    return _row(*[_line("1 cup glorp", 1, "cup", measure_food=food)] * count, n=2, **over)


@pytest.mark.parametrize(
    ("rows", "refused"),
    [([_foods(501)], True), ([_foods(500)], False), ([_foods(501, "")], False), ([_foods(501, None)], False),
     ([_foods(501, 5)], False), ([_foods(300), _row(*_foods(201).lines, n=3)], True),
     ([_foods(501, facts_due=True)], True), ([_row(5, n=4), _row(n=5, text=None), _foods(500)], False)],
    ids=["501", "500", "empty", "null", "no text", "two recipes", "queued", "odd recipes"],
)
def test_a_first_sheet_of_a_library_that_looks_written_is_refused(
    files: Files, rows: List[Row], refused: bool, capsys: Out
) -> None:
    files.write_snapshot(*rows)
    if not refused:
        assert files.sheet() == 0
        return
    said = _refused(capsys, files.sheet)
    assert "501 lines of the snapshot have a food" in said and "pass --previous" in said
    assert not files.out.exists()
    assert files.sheet("--really-first") == 0


def test_a_later_sheet_is_made_of_a_library_that_was_written(files: Files, capsys: Out) -> None:
    files.sheet()
    files.edit("0.7")
    first = files.out.rename(files.folder / "first.csv")
    files.write_snapshot(_row(*files.lines), _foods(501))
    assert "pass --previous" in _refused(capsys, files.sheet)
    assert files.sheet(which=["--previous", str(first)]) == 0
    [row] = mod.read_sheet(files.out)[1]
    assert (row.owner_value, row.lines) == ("0.7", 504)


def _give_up(files: Files, text: str) -> None:
    with files.replies.open("a", encoding="ascii", newline="\n") as out:
        out.write(json.dumps({"key": mod.text_key(text), "outcome": "given_up", "answer": {}, "unit": None,
                              "amount": None, "state": None, "call": 1, "day": "2026-12-01"}) + "\n")


def test_the_passes_end_by_an_empty_plan_where_a_text_is_given_up_for_good(files: Files, capsys: Out) -> None:
    files.write_snapshot(_row(*files.lines, _line("7 cups blen", 7, "cups")))
    _give_up(files, "7 cups blen")
    which, planned = ["--first"], []
    for n in (1, 2, 3):
        files.out, files.sql, files.record = (files.folder / f"{name}-{n}" for name in ("sheet", "sql", "record"))
        assert files.sheet(which=which) == 0
        if n == 1:
            assert "pass --allow-given-up 1" in _refused(capsys, files.plan)
        capsys.readouterr()
        assert files.plan(*(["--allow-given-up", "1"] if n == 1 else [])) == 0
        planned.append("recipes planned: 0" in capsys.readouterr().out)
        changes = mod.read_record(files.record).changes
        if changes:
            files.write_snapshot(_after(_row(), changes))
        which = ["--previous", str(files.out)]
    assert planned == [False, True, True]


def test_the_passes_end_by_an_empty_plan_where_the_worker_settled_a_text_never_read(files: Files, capsys: Out) -> None:
    files.write_snapshot(_row(*files.lines, _line("7 cups blen", 7, "cups")))
    files.sheet()
    assert files.plan("--allow-unread", "1", "--allow-queued", "1") == 0
    [change] = mod.read_record(files.record).changes
    lines = json.loads(change.written)
    files.write_snapshot(_row(*lines[:3], {**lines[3], "measure_food": ""}))  # the worker gave it up
    first = files.out.rename(files.folder / "first.csv")
    files.sql, files.record = files.folder / "sql-2", files.folder / "record-2"
    capsys.readouterr()
    assert files.sheet(which=["--previous", str(first)]) == 0 and files.plan() == 0
    assert "texts unread: 0 of 0" in (said := capsys.readouterr().out) and "recipes planned: 0" in said


@pytest.mark.parametrize("name", ["snapshot", "replies", "sheet", "truth", "previous", "overrides"])
def test_a_file_that_is_not_there_is_refused_by_name(files: Files, name: str, capsys: Out) -> None:
    files.sheet()
    gone = files.folder / "gone"
    made = files.out
    files.out = files.folder / "other.csv"
    if name in ("snapshot", "replies"):
        setattr(files, name, gone)
        run = files.sheet
    elif name == "sheet":
        files.out = gone
        run = files.plan
    elif name == "truth":
        def run() -> int:
            return files.sheet(truth=gone)
    else:
        def run() -> int:
            which = ["--first", "--overrides"] if name == "overrides" else ["--previous"]
            return files.sheet(which=[*which, str(gone)])
    assert "gone does not exist" in _refused(capsys, run) and made.exists()


def test_a_sheet_whose_folder_is_not_there_is_refused(files: Files, capsys: Out) -> None:
    files.out = files.folder / "recrods" / "sheet.csv"
    assert "recrods does not exist" in _refused(capsys, files.sheet) and not files.out.parent.exists()


def test_the_sheet_prints_the_unread_and_the_given_up(files: Files, capsys: Out) -> None:
    files.write_snapshot(_row(*files.lines, *(_line(f"{n} cups blen", n, "cups") for n in (7, 8, 9))))
    with files.replies.open("a", encoding="ascii", newline="\n") as out:
        out.write(json.dumps({"key": mod.text_key("7 cups blen"), "outcome": "given_up", "answer": {}, "unit": None,
                              "amount": None, "state": None, "call": 1, "day": "2026-12-01"}) + "\n")
    files.sheet()
    said = capsys.readouterr().out
    assert "texts unread: 2 of 6" in said and "texts given up: 1 of 6" in said


def _refused(capsys: Out, run: Any) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as caught:
        run()
    assert caught.value.code == 2
    said = capsys.readouterr()
    assert "glorp" not in said.out + said.err
    return " ".join(said.err.split())


@pytest.mark.parametrize("name", ["model", "rules", "truth", "batch", "kind", "packing"])
def test_replies_of_another_stamp_are_refused_by_both_commands(files: Files, name: str, capsys: Out) -> None:
    files.sheet()
    files.write_replies(**{name: "other"})
    assert "was made with" in _refused(capsys, lambda: files.sheet(out=files.folder / "other.csv"))
    assert "was made with" in _refused(capsys, files.plan)
    assert not (files.folder / "other.csv").exists() and not files.sql.exists()


def test_another_truth_file_is_refused(files: Files, capsys: Out) -> None:
    truth = files.folder / "truth.json"
    truth.write_text(json.dumps(NO_TRUTH), "utf-8")
    assert "was made with" in _refused(capsys, lambda: files.sheet(truth=truth))
    assert not files.out.exists()


def test_a_model_that_was_not_scored_is_refused(files: Files, capsys: Out, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod.gemini, "GEMINI_MODEL", "other")
    assert "was scored" in _refused(capsys, files.sheet)


def test_a_sheet_of_another_snapshot_is_refused(files: Files, capsys: Out) -> None:
    files.sheet()
    files.write_snapshot(_row(*files.lines, body_rev=4, derived_rev=4))
    assert "another snapshot" in _refused(capsys, files.plan)
    assert not files.record.exists() and not files.sql.exists()


def test_a_sheet_of_other_replies_is_refused(files: Files, capsys: Out) -> None:
    files.sheet()
    with files.replies.open("a", encoding="ascii", newline="\n") as out:
        out.write(json.dumps({"call": 2, "at": "2026-12-01T13:00:00+00:00"}) + "\n")
    assert "another replies" in _refused(capsys, files.plan)


def test_a_sheet_of_another_truth_file_is_refused(files: Files, capsys: Out) -> None:
    files.sheet()
    made, rows = mod.read_sheet(files.out)
    files.out.unlink()
    for name in ("truth", "rules", "model"):
        mod.write_sheet(rows, {**{name: made[name] for name in MADE}, name: "c" * 64}, files.out)
        assert f"another {name}" in _refused(capsys, files.plan)
        previous = ["--previous", str(files.out)]
        out = files.folder / "other.csv"
        assert f"another {name}" in _refused(capsys, lambda: files.sheet(which=previous, out=out))  # noqa: B023
        assert not out.exists()
        files.out.unlink()


@pytest.mark.parametrize(
    ("which", "why"),
    [([], "one of the arguments --first --previous is required"),
     (["--first", "--previous", "x"], "not allowed with argument"),
     (["--previous", "x", "--overrides", "y"], "--overrides is for --first"),
     (["--previous", "x", "--really-first"], "--really-first is for --first"),
     (["--first", "--written", "x"], "unrecognized arguments")],
)
def test_a_sheet_is_the_first_or_has_one_before_it(files: Files, which: List[str], why: str, capsys: Out) -> None:
    assert why in _refused(capsys, lambda: files.sheet(which=which))
    assert not files.out.exists()


def test_a_previous_sheet_that_was_changed_is_refused(files: Files, capsys: Out) -> None:
    files.sheet()
    files.edit("looked at", column=13)
    out = files.folder / "other.csv"
    which = ["--previous", str(files.out)]
    assert "row 3 (density): a cell other" in _refused(capsys, lambda: files.sheet(which=which, out=out))
    files.out.write_text("x")
    assert "stamp" in _refused(capsys, lambda: files.sheet(which=which, out=out))


def test_a_previous_sheet_of_another_snapshot_and_replies_keeps_its_figures(files: Files) -> None:
    files.sheet()
    files.edit("0.7")
    first = files.out.rename(files.folder / "first.csv")
    files.said = _cups(2.0, 2.1, 2.2)[1]
    files.write_replies()
    files.write_snapshot(_row(*files.lines, _line("1 heap glorp", 1, "heap")))
    assert files.sheet(which=["--previous", str(first)]) == 0
    [row] = mod.read_sheet(files.out)[1]
    assert (row.median, row.owner_value, row.lines) == (0.6, "0.7", 3)


def test_a_bad_owners_value_stops_the_plan_by_row(files: Files, capsys: Out) -> None:
    files.sheet()
    files.edit("lots")
    assert "row 3 (density): owner_value is not a plain number" in _refused(capsys, files.plan)
    assert not files.record.exists()


def test_replies_that_are_no_replies_file_are_refused(files: Files, capsys: Out) -> None:
    files.replies.write_text("x\n", "ascii")
    assert "malformed" in _refused(capsys, files.sheet)


def test_replies_another_run_holds_are_refused(files: Files, capsys: Out) -> None:
    with mod.lock(files.replies):
        assert "another run holds it" in _refused(capsys, files.sheet)


def test_a_cut_reply_is_not_read_and_is_said(files: Files, capsys: Out) -> None:
    with files.replies.open("a", encoding="ascii") as out:
        out.write('{"key": "')
    assert files.sheet() == 0 and "1 cut line" in capsys.readouterr().out


def test_a_sheet_whose_medians_are_worse_is_printed_and_not_written(
    files: Files, capsys: Out, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "COMPARABLE", 1)
    real = mod.build_sheet

    def worse(*args: Any) -> BuiltSheet:
        built = real(*args)
        built.scores[:] = _score(40, 10, 0.9)
        return built

    monkeypatch.setattr(mod, "build_sheet", worse)
    with pytest.raises(SystemExit):
        files.sheet()
    said = capsys.readouterr()
    assert "10 of 40 rows" in said.out and "no sheet is written" in said.err and not files.out.exists()


def test_a_sheet_is_not_written_in_a_repository_or_over_a_file(files: Files, capsys: Out) -> None:
    (files.folder / "repo" / ".git").mkdir(parents=True)
    assert "repository" in _refused(capsys, lambda: files.sheet(out=files.folder / "repo" / "s.csv"))
    files.out.write_text("x")
    assert "never written over" in _refused(capsys, files.sheet)


def test_replies_in_a_repository_are_refused(files: Files, capsys: Out) -> None:
    (files.folder / ".git").mkdir()
    files.out = files.folder.parent / f"{files.folder.name}-sheet.csv"
    assert "replies.jsonl is inside a repository" in _refused(capsys, files.sheet)
    assert not (files.folder / "replies.jsonl.lock").exists()


@pytest.mark.parametrize("missing", ["--replies", "--sheet", "both"])
def test_a_full_plan_needs_the_replies_and_the_sheet(files: Files, missing: str, capsys: Out) -> None:
    files.sheet()
    more = {"both": [], "--sheet": ["--replies", str(files.replies)], "--replies": ["--sheet", str(files.out)]}
    assert "needs --replies and --sheet" in _refused(capsys, lambda: files.plan(*more[missing], of=False))


@pytest.mark.parametrize(
    "more", [["--replies", "r"], ["--sheet", "s"], ["--allow-unread", "0"],
             ["--allow-given-up", "0"], ["--allow-queued", "0"]]
)
def test_class_one_takes_none_of_the_full_plans_options(files: Files, more: List[str], capsys: Out) -> None:
    assert f"leave out {more[0]}" in _refused(capsys, lambda: files.plan(*more, classes="1", of=False))


@pytest.mark.parametrize(("more", "refused"), [([], True), (["--allow-unread", "1"], True), (["--allow-queued", "1"],
                         True), (["--allow-unread", "1", "--allow-queued", "1"], False)])
def test_a_plan_with_too_much_unread_is_refused_unless_allowed(
    files: Files, more: List[str], refused: bool, capsys: Out
) -> None:
    files.write_snapshot(_row(*files.lines, _line("9 cups blen", 9, "cups")))
    files.sheet()
    if not refused:
        assert files.plan(*more) == 0
        return
    assert "never read" in _refused(capsys, lambda: files.plan(*more))
    assert not files.record.exists() and not files.sql.exists()


@pytest.mark.parametrize(("allowed", "refused"), [("0", True), ("1", False)])
def test_a_given_up_text_past_the_limit_is_allowed_by_its_own_option(
    files: Files, allowed: str, refused: bool, capsys: Out
) -> None:
    files.write_snapshot(_row(*files.lines, _line("7 cups blen", 7, "cups")))
    with files.replies.open("a", encoding="ascii", newline="\n") as out:
        out.write(json.dumps({"key": mod.text_key("7 cups blen"), "outcome": "given_up", "answer": {}, "unit": None,
                              "amount": None, "state": None, "call": 1, "day": "2026-12-01"}) + "\n")
    files.sheet()
    more = ["--allow-unread", "9", "--allow-given-up", allowed]
    if refused:
        assert "pass --allow-given-up 1" in _refused(capsys, lambda: files.plan(*more))
    else:
        assert files.plan(*more) == 0


@pytest.mark.parametrize("option", ["--allow-unread", "--allow-given-up", "--allow-queued"])
def test_an_allowance_below_nothing_is_refused(files: Files, option: str, capsys: Out) -> None:
    assert "not below 0" in _refused(capsys, lambda: files.plan(option, "-1"))


@pytest.mark.parametrize(
    ("value", "figures"), [("", [0.75] * 4), ("0.7", [0.7] * 4), ("none", [None, None, None, 2.0])]
)
def test_the_second_pass_from_the_checked_sheet_plans_nothing(
    files: Files, value: str, figures: List[Any], capsys: Out
) -> None:
    files.write_snapshot(_row(*files.lines, _worker("1 cup of glorp", 2.0)))
    files.sheet()
    files.edit(value)
    files.plan()
    assert files.figures() == figures
    [change] = mod.read_record(files.record).changes
    files.write_snapshot(_after(_row(), [change]))
    files.record.unlink()
    for path in files.sql.iterdir():
        path.unlink()
    files.sql.rmdir()
    first = files.out.rename(files.folder / "first.csv")
    files.sheet(which=["--previous", str(first)])
    assert mod.read_sheet(files.out)[1][0].owner_value == value
    capsys.readouterr()
    assert files.plan() == 0 and "recipes planned: 0" in capsys.readouterr().out


def test_the_help_says_what_none_is(capsys: Out) -> None:
    with pytest.raises(SystemExit) as caught:
        mod.main(["plan", "--help"])
    assert caught.value.code == 0
    said = " ".join(capsys.readouterr().out.split())
    assert '"none" there gives the key no figure: none is written on its lines, and one stored is left' in said
