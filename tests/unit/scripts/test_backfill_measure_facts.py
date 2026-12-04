"""scripts/backfill_measure_facts.py — the plan, the guarded SQL and the undo of the measure-facts backfill.

Every recipe here is invented. Nothing here connects to anything, the last test aside, which runs only against
the local throwaway database ``MEASURE_BACKFILL_TEST_DSN`` names.
"""

from __future__ import annotations

import datetime
import hashlib
import itertools
import json
import os
import re
import sqlite3
from collections import Counter
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

import pytest

from recipeparser.core import measure_facts
from recipeparser.core.measure_facts import FactKey
from recipeparser.core.stored_facts import Reply
from recipeparser.models import MEASURE_FIELDS as FACTS
from recipeparser.models import StructuredIngredient
from scripts import backfill_measure_facts as mod
from scripts import measure_benchmark
from scripts.backfill_measure_facts import ALSO, CLASSES, DENSITY, FOOD, ITEM, STATE, Change, Report, Row

NOON = datetime.datetime(2026, 12, 1, 12, tzinfo=datetime.timezone.utc)
SNAP = {"derived_attempts": 0, "derived_attempts_rev": 0, "facts_claimed_at": None,
        "read_at": "2026-12-01T12:00:00+00:00"}


@pytest.fixture(autouse=True)
def _clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """A microsecond passes each time the time is read: a real clock may stand still between two records."""
    ticks = itertools.count(1)
    monkeypatch.setattr(mod, "_now", lambda: NOON + next(ticks) * datetime.timedelta(microseconds=1))


ID = "00000000-0000-4000-8000-0000000000%02d"


def _line(line: str, amount: Any, unit: Optional[str], **over: Any) -> Dict[str, Any]:
    built = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit=unit, name="x", fallback_string=line)
    return {**built.model_dump(), "amount": amount, **over}


def _row(*lines: Any, n: int = 1, text: Optional[str] = None, **over: Any) -> Row:
    record = {
        "id": ID % n, "text": json.dumps(list(lines)) if text is None else text,
        "body_rev": 3, "derived_rev": 3, "facts_due": False, **SNAP, **over,
    }
    return mod.read_row(record)


def _answer(food: Optional[str] = None, **over: Any) -> Dict[str, object]:
    raw: Dict[str, object] = {"form": None, "also_each": None, "g_per_ml": None, "g_each": None, **over}
    return raw if food is None else {"food": food, **raw}


def _by_text(said: Mapping[str, Any]) -> Dict[str, Any]:
    return {mod.text_key(text): reply for text, reply in said.items()}


FLOUR = FactKey("density", "flour", None, "")
EGG = FactKey("item", "egg", None, "")

ROW = (
    _line("2 cups flour", 2.0, "cups"),
    _line("3 eggs", 3, None),
    _line("1 cup (240 ml) milk", 1, "cup"),
    _line("2 (5-pound) chickens", 2, None),
    {**_line("For the top", None, None), "kind": "heading"},
)
REPLIES = _by_text(
    {
        "2 cups flour": Reply(_answer("flour", g_per_ml=0.9), "cups", 2),
        "3 eggs": Reply(_answer("eggs", g_each=70.0), None, 3),
        "1 cup (240 ml) milk": Reply(_answer("milk", g_per_ml=1.0), "cup", 1),
        "2 (5-pound) chickens": Reply(_answer("chickens", g_each=2270.0), None, 2),
    }
)
SHEET = {FLOUR: 0.53, EGG: Decimal("50.0"), FactKey("item", "chicken", None, ""): 1500.0}


def _plan(
    rows: Sequence[Row], replies: Mapping[str, Any] = REPLIES, sheet: Mapping[FactKey, Any] = SHEET,
    classes: Sequence[int] = CLASSES, report: Optional[Report] = None, allow_unread: int = 10**6,
    allow_queued: int = 10**6, allow_given_up: int = 10**6,
) -> List[Change]:
    return mod.plan(
        rows, replies, sheet, classes, report, allow_unread=allow_unread, allow_given_up=allow_given_up,
        allow_queued=allow_queued,
    )


def _lines(change: Change) -> List[Dict[str, Any]]:
    return json.loads(change.written)


def _moved(before: Mapping[str, Any], after: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in after.items() if k not in before or before[k] != v}


def _one(line: Dict[str, Any], replies: Mapping[str, Any], sheet: Mapping[FactKey, Any] = {}) -> Dict[str, Any]:
    """What a plan moves of one line; the plan over its own result is empty."""
    changes = _plan([_row(line)], replies, sheet)
    if not changes:
        return {}
    again = _row(text=changes[0].written)
    assert _plan([again], replies, sheet) == []
    return _moved(line, _lines(changes[0])[0])


# ---------------------------------------------------------------------------
# Numbers as read
# ---------------------------------------------------------------------------

# As Postgres writes a jsonb array as text: ", " and ": ", no exponent, a scale kept.
NUMBERS = (
    "[1.0, 0.1, 0.0000001, 0.12345678901234567, 123456789012345678901234567890, 1, 0, -2, 0.00, 2.50, "
    '123456789012345678.90, {"a": {"b": [3.0, null, true, false, "x \\" \\\\ \\n"]}}, []]'
)


def test_an_array_is_dumped_as_postgres_wrote_it() -> None:
    assert mod.dump(mod.parse(NUMBERS)) == NUMBERS


@pytest.mark.parametrize("number", ["1e-7", "1E5", "-0.0", "1.50e+3", "1e-30", "12345678901234567e3", "1e400"])
def test_a_number_with_an_exponent_or_a_sign_is_the_same_number(number: str) -> None:
    dumped = mod.dump(mod.parse(f"[{number}]"))[1:-1]
    assert Decimal(dumped).as_tuple() == Decimal(number).as_tuple()
    assert json.loads(dumped) == json.loads(number) or number == "1e400"


def test_numbers_are_parsed_as_decimals_and_integers() -> None:
    [a, b] = mod.parse("[1.0, 1]")
    assert (type(a), type(b)) == (Decimal, int)


def test_a_dump_is_ascii_and_reads_back() -> None:
    value = ["cr\u00e8me \U0001f95a", "it's", {"k\u00e9y": "\u2028\\u00e9"}, 0.53, 1000.0, 1e-05, True, None]
    dumped = mod.dump(value)
    assert dumped.isascii() and json.loads(dumped) == value


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), Decimal("NaN"), Decimal("-Infinity")])
def test_a_number_json_cannot_hold_is_refused(bad: Any) -> None:
    with pytest.raises(ValueError):
        mod.dump([bad])


@pytest.mark.parametrize("bad", [(1,), b"x", {1: 2}, object()])
def test_a_value_that_is_not_json_is_refused(bad: Any) -> None:
    with pytest.raises(TypeError):
        mod.dump(bad)


@pytest.mark.parametrize("text", ["[NaN]", "[Infinity]", "[-Infinity]", "[1", ""])
def test_a_text_that_is_not_json_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        mod.parse(text)


def test_what_is_not_moved_is_written_back_to_the_digit() -> None:
    line = mod.dump(_line("2 cups flour", Decimal("2.0"), "cups"))
    odd = '"x": {"deep": [0.12345678901234567, 1.0, 12345678901234567890]}, "line_index": 4, "converted_amount": 240.10'
    bare = line[:-1].replace('"line_index": null, ', "").replace('"converted_amount": null, ', "")
    text = f"[{bare}, {odd}" + "}]"
    [change] = _plan([_row(text=text)])
    assert odd in change.written
    assert '"amount": 2.0,' in change.written
    assert _moved(mod.parse(text)[0], mod.parse(change.written)[0]) == {
        "measure_food": "flour", "g_per_ml": Decimal("0.53")
    }


def test_a_stored_figure_equal_to_its_keys_is_left_as_read() -> None:
    line = mod.dump(_line("2 cups flour", 2, "cups", measure_food="flour", g_per_ml=Decimal("0.5300")))
    report = Report()
    assert _plan([_row(text=f"[{line}]")], report=report) == []
    assert report.skipped == Counter({"unchanged": 1})


def test_a_key_outside_the_facts_that_moves_stops_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    real = measure_facts.apply_facts

    def bad(line: Mapping[str, object], *args: Any, **kwargs: Any) -> Dict[str, object]:
        return {**real(line, *args, **kwargs), "state": "liquid"}

    monkeypatch.setattr(mod, "apply_facts", bad)
    with pytest.raises(RuntimeError, match=ID % 1):
        _plan([_row(*ROW)])


def test_a_line_lost_stops_the_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "_planned_lines", lambda *a: [])
    with pytest.raises(RuntimeError):
        _plan([_row(*ROW)])


# ---------------------------------------------------------------------------
# A row, and the reading of rows
# ---------------------------------------------------------------------------


def test_a_rows_hash_is_of_its_text_as_read() -> None:
    text = '[{"a": "cr\u00e8me"}]'
    row = _row(text=text)
    assert row.text == text and row.md5 == hashlib.md5(text.encode("utf-8")).hexdigest()
    assert row.lines == [{"a": "cr\u00e8me"}]


@pytest.mark.parametrize(
    "over",
    [{"id": "x'; drop"}, {"id": None}, {"body_rev": "3"}, {"body_rev": True}, {"derived_rev": None}, 
     {"facts_due": None}, {"facts_due": 0}, {"text": 5}, {"text": [1]}, {"text": b"[]"},
     {"derived_attempts": "1"}, {"derived_attempts_rev": None}, {"facts_claimed_at": 5},
     {"read_at": "yesterday"}, {"read_at": "2026-12-01T12:00:00"}],
)
def test_a_row_of_the_wrong_types_is_refused(over: Dict[str, Any]) -> None:
    record = {"id": ID % 1, "text": "[]", "body_rev": 3, "derived_rev": 3, "facts_due": False, **SNAP, **over}
    with pytest.raises((TypeError, ValueError)):
        mod.read_row(record)


class _Query:
    """PostgREST as the reader uses it: a select, a keyset and a limit, whatever the caller asks for capped."""

    def __init__(self, client: "_Client") -> None:
        self._client, self._after, self._limit = client, "", 0

    def select(self, columns: str) -> "_Query":
        self._client.selected.append(columns)
        return self

    def order(self, column: str) -> "_Query":
        assert column == "id"
        return self

    def gt(self, column: str, value: str) -> "_Query":
        assert column == "id"
        self._after = value
        return self

    def limit(self, n: int) -> "_Query":
        assert n == mod.PAGE
        self._limit = n
        return self

    def execute(self) -> Any:
        found = [r for r in sorted(self._client.rows, key=lambda r: r["id"]) if r["id"] > self._after]
        page = found[: min(self._limit, self._client.cap)]
        for step in self._client.between:
            step()
        self._client.between.clear()
        return type("Result", (), {"data": page})()


class _Client:
    """Only reads: it has no update, insert or rpc, so a reader that wrote would raise."""

    def __init__(self, rows: List[Dict[str, Any]], cap: int = 10**6) -> None:
        self.rows, self.cap, self.selected, self.between = rows, cap, [], []

    def table(self, name: str) -> _Query:
        assert name == "recipes"
        return _Query(self)


def _records(count: int) -> List[Dict[str, Any]]:
    ids = range(1, count + 1)
    keys = {k: v for k, v in SNAP.items() if k != "read_at"}  # the database has no read_at
    return [{"id": ID % n, "text": "[]", "body_rev": n, "derived_rev": n, "facts_due": False, **keys} for n in ids]


def _unread(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in r.items() if k != "read_at"} for r in records]


def test_the_snapshot_reads_the_array_as_the_database_writes_it() -> None:
    client = _Client(_records(1))
    assert _unread(mod.snapshot(client)) == _records(1)
    assert client.selected[0] == (
        "id,text:structured_ingredients::text,body_rev,derived_rev,facts_due,derived_attempts,"
        "derived_attempts_rev,facts_claimed_at"
    )


@pytest.mark.parametrize("cap", [1, 2, 10])
def test_the_snapshot_reads_every_page(cap: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "PAGE", 3)
    assert _unread(mod.snapshot(_Client(_records(7), cap))) == _records(7)


def test_a_recipe_deleted_between_pages_hides_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "PAGE", 3)
    client = _Client(_records(7))
    client.between.append(lambda: client.rows.pop(0))
    assert _unread(mod.snapshot(client)) == _records(7)


def test_a_snapshot_is_written_once_and_read_back(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    records = [{**r, "read_at": SNAP["read_at"]} for r in _records(2)]
    records[0]["text"] = '[{"a": "cr\u00e8me \u2028 1"}]'
    mod.write_lines(records, path)
    assert mod.load_rows(path) == [mod.read_row(r) for r in records]
    with pytest.raises(FileExistsError):
        mod.write_lines(records, path)


@pytest.mark.parametrize(
    "content",
    ['{"id": "x", "lines": []}\n', "[1]\n", "5\n", '{"id": "x"\n', '{"a": "cr\u00e8me"}\n', '[\n{"id": "x"}\n]\n',
     "[" * 100000 + "\n"],
    ids=["other keys", "a list", "a number", "not JSON", "not ASCII", "an array over lines", "deep"],
)
def test_a_file_that_is_no_snapshot_is_refused_and_the_command_is_named(tmp_path: Path, content: str) -> None:
    path = tmp_path / "census.jsonl"
    path.write_text(content, "utf-8")
    with pytest.raises(mod.RefusedError, match="snapshot command"):
        mod.load_rows(path)
    with pytest.raises(SystemExit) as caught:
        mod.main(["plan", "--snapshot", str(path), "--classes", "1", "--sql", str(tmp_path / "sql"),
                  "--record", str(tmp_path / "r.jsonl")])
    assert caught.value.code == 2 and not (tmp_path / "r.jsonl").exists()


def test_a_stale_row_is_listed_with_its_attempts() -> None:
    report = Report()
    _plan([_row(*ROW, derived_rev=2, derived_attempts=3, derived_attempts_rev=3)], report=report)
    assert report.left == [{"id": ID % 1, "why": "stale", "body_rev": 3, "derived_rev": 2,
                            "derived_attempts": 3, "derived_attempts_rev": 3}]


def test_a_line_the_model_refuses_is_listed_by_its_place() -> None:
    report = Report()
    _plan([_row(_line("3 eggs", 3, None), {"id": "a"})], report=report)
    assert report.left == [{"id": ID % 1, "why": "a line the model refuses", "line": 1, "text": None}]


def test_the_snapshot_stamps_each_row_with_when_it_was_read() -> None:
    rows = _records(2)
    got = mod.snapshot(_Client(rows))
    assert _unread(got) == _records(2)
    assert all(mod._TIME.validate_python(r["read_at"]).tzinfo is not None for r in got)
    assert all("read_at" not in r for r in rows)   # the rows read are not changed in place


def test_a_row_read_twice_is_refused() -> None:
    with pytest.raises(ValueError, match="twice"):
        _plan([_row(*ROW), _row(*ROW)])


# ---------------------------------------------------------------------------
# What is planned
# ---------------------------------------------------------------------------


def test_a_row_is_planned_whole() -> None:
    [change] = _plan([_row(*ROW)])
    row = _row(*ROW)
    assert (change.id, change.before, change.md5) == (row.id, row.text, row.md5)
    assert (change.body_rev, change.derived_rev, change.facts_due) == (3, 3, False)
    moved = [_moved(a, b) for a, b in zip(ROW, _lines(change), strict=True)]
    assert moved == [
        {"measure_food": "flour", "g_per_ml": 0.53},  # its key's, not its own 0.9
        {"measure_food": "eggs", "g_each": 50.0},
        {"measure_food": "milk", "also_amount": 240.0, "also_unit": "ml"},  # no figure for its key: none is written
        {"measure_food": "chickens", "also_amount": 5.0, "also_unit": "pound", "also_each": "each", "g_each": 2270.0},
        {},
    ]


def test_a_second_plan_over_the_result_is_empty() -> None:
    [change] = _plan([_row(*ROW)])
    report = Report()
    assert _plan([_row(text=change.written)], report=report) == []
    assert report.skipped == Counter({"unchanged": 1})


def test_each_class_and_each_reason_is_counted_and_no_word_is_kept() -> None:
    report = Report()
    _plan([_row(*ROW)], report=report)
    assert report.lines == Counter({ALSO: 2, FOOD: 4, DENSITY: 1, ITEM: 2})
    assert report.figures == Counter(
        {"its key's": 2, "its key has none": 1, "its own, its words write a size": 1}
    )
    assert report.planned == 1 and report.still_due == 0 and report.skipped == Counter()
    assert not re.search("flour|egg|milk|chicken|pound|top", report.text())
    assert "class 2: 4" in report.text()


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"facts_due": True}, "queued"),
        ({"facts_due": True, "derived_rev": 2}, "stale"),
        ({"facts_due": True, "derived_rev": 2, "facts_claimed_at": "2026-12-02T12:00:00+00:00"}, "stale"),
        ({"facts_due": True, "facts_claimed_at": "2026-12-02T12:00:00+00:00"}, "queued, held"),
        ({"facts_due": True, "facts_claimed_at": "2026-12-01T11:00:00+00:00"}, "queued"),
        ({"derived_rev": 2}, "stale"),
        ({"derived_rev": 4}, "stale"),
        ({"text": None}, "no lines"),
        ({"text": "[]"}, "unchanged"),
        ({"text": '{"a": 1}'}, "not an array"),
        ({"text": "null"}, "not an array"),
        ({"text": "[5]"}, "a line the model refuses"),
        ({"text": '[{"id": "a"}]'}, "a line the model refuses"),
        ({"text": "[" + "9" * 5000 + "]"}, "unreadable"),
        ({"text": '[{"a": -' + "9" * 5000 + "}]"}, "unreadable"),
        ({"text": "[" * 100000 + "]" * 100000}, "unreadable"),
        ({"text": "[" * 150 + "]" * 150}, "unreadable"),
        ({"text": '{"a":' * 150 + "1" + "}" * 150}, "unreadable"),
        ({"text": "[NaN]"}, "unreadable"),
        ({"text": "[1e99999999999999999999]"}, "unreadable"),
        ({"text": "[1"}, "unreadable"),
        ({"text": json.dumps([{**ROW[0], "measure_food": 5}])}, "a food that is not text"),
        ({"text": json.dumps([ROW[0], {**ROW[1], "measure_food": ["eggs"]}])}, "a food that is not text"),
        ({"text": json.dumps([{**ROW[0], "measure_food": False}])}, "a food that is not text"),
        ({"text": json.dumps([{**ROW[0], "measure_food": 1.5}])}, "a food that is not text"),
        ({"text": json.dumps([{**ROW[4], "measure_food": {}}])}, "a food that is not text"),
    ],
)
def test_a_row_that_is_skipped_is_counted(over: Dict[str, Any], reason: str) -> None:
    record = {"id": ID % 1, "text": json.dumps(ROW), "body_rev": 3, "derived_rev": 3, "facts_due": False,
              **SNAP, **over}
    report = Report()
    assert _plan([mod.read_row(record), _row(*ROW, n=2)], report=report)[0].id == ID % 2
    assert report.skipped == Counter({reason: 1}) and report.planned == 1


def test_an_unreadable_row_costs_no_other(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    bad = {**_records(1)[0], "text": "[" + "9" * 5000 + "]"}
    mod.write_lines([{**r, "read_at": SNAP["read_at"]} for r in [bad, *_records(2)[1:]]], path)
    assert [r.id for r in mod.load_rows(path)] == [ID % 1, ID % 2]


def test_an_array_nested_a_hundred_deep_is_read_and_written() -> None:
    nested = _line("2 cups flour", 2, "cups") | {"x": mod.parse("[" * 90 + "]" * 90)}
    assert "[" * 90 in _plan([_row(nested)])[0].written


def test_a_row_with_one_line_the_model_refuses_is_left_whole() -> None:
    report = Report()
    assert _plan([_row(*ROW, {**_line("1 egg", 1, None), "amount": "some"})], report=report) == []
    assert report.skipped == Counter({"a line the model refuses": 1})


def test_a_line_nobody_answered_gains_its_second_measure_and_keeps_its_row_due() -> None:
    rows = [_row(_line("1 cup (240 ml) milk", 1, "cup"), _line("2 cups flour", 2, "cups"))]
    report = Report()
    [change] = _plan(rows, _by_text({"2 cups flour": REPLIES[mod.text_key("2 cups flour")]}), report=report)
    assert _moved(_line("1 cup (240 ml) milk", 1, "cup"), _lines(change)[0]) == {
        "also_amount": 240.0, "also_unit": "ml"
    }
    assert change.facts_due is True and report.still_due == 1
    assert report.figures["not answered"] == 1


def test_a_row_where_nothing_moves_but_a_line_was_never_read_is_queued() -> None:
    report = Report()
    row = _row(_line("2 cups flour", 2.0, "cups"), _line("salt", None, None))
    [change] = _plan([row], {}, report=report)
    assert change.facts_due is True and mod.parse(change.written) == row.lines and not change.moves_lines
    assert (report.planned, report.flag_alone, report.still_due) == (1, 1, 1)
    assert report.figures == Counter({"not answered": 1}) and report.lines == Counter() == report.skipped
    assert "flag alone: 1" in report.text()
    assert _plan([_row(text=change.written, facts_due=True)], {}) == []


def test_class_one_queues_nothing() -> None:
    report = Report()
    assert _plan([_row(_line("2 cups flour", 2, "cups"))], {}, classes=[ALSO], report=report) == []
    assert report.skipped == Counter({"unchanged": 1})


# ---------------------------------------------------------------------------
# Too many texts never read
# ---------------------------------------------------------------------------


def _many(read: int, unread: int) -> tuple[List[Row], Dict[str, Any]]:
    texts = [f"{n} cups flour" for n in range(1, read + unread + 1)]
    said = {t: Reply(_answer("flour"), "cups", n) for n, t in enumerate(texts[:read], 1)}
    return [_row(*(_line(t, n, "cups") for n, t in enumerate(texts, 1)))], _by_text(said)


@pytest.mark.parametrize(
    ("read", "unread", "allowed", "refused"),
    [(99, 1, 0, False), (98, 1, 0, True), (98, 1, 1, False), (97, 2, 1, True), (97, 2, 2, False), (97, 2, 9, False),
     (0, 1, 0, True), (1, 0, 0, False), (0, 0, 0, False), (198, 2, 0, False), (197, 3, 0, True), (197, 3, 2, True)],
)
def test_a_full_plan_with_more_than_one_in_a_hundred_unread_is_refused(
    read: int, unread: int, allowed: int, refused: bool
) -> None:
    rows, replies = _many(read, unread)
    if not refused:
        _plan(rows, replies, allow_unread=allowed)
        return
    with pytest.raises(mod.TooManyUnreadError, match=rf"{unread} of {read + unread} texts") as caught:
        _plan(rows, replies, allow_unread=allowed)
    assert f"--allow-unread {unread}" in str(caught.value) and "flour" not in str(caught.value)


@pytest.mark.parametrize(
    ("read", "unread", "given_up", "allowed", "named"),
    [
        (198, 1, 1, (0, 0), []), (197, 1, 2, (0, 0), ["unread 1", "given-up 2"]), (197, 0, 3, (0, 0), ["given-up 3"]),
        (197, 1, 2, (1, 0), ["given-up 2"]), (197, 1, 2, (0, 2), ["unread 1"]), (197, 1, 2, (1, 2), []),
        (197, 1, 2, (3, 0), ["given-up 2"]), (197, 1, 2, (0, 3), ["unread 1"]), (197, 1, 2, (1, 1), ["given-up 2"]),
        (97, 3, 0, (2, 9), ["unread 3"]),
    ],
)
def test_the_unread_and_the_given_up_have_one_limit_and_each_its_allowance(
    read: int, unread: int, given_up: int, allowed: tuple[int, int], named: List[str]
) -> None:
    rows, replies = _many(read, unread + given_up)
    for n in range(read + 1, read + given_up + 1):
        replies[mod.text_key(f"{n} cups flour")] = {}
    replies[mod.text_key("a text of no line now")] = {}
    report = Report()
    if not named:
        _plan(rows, replies, report=report, allow_unread=allowed[0], allow_given_up=allowed[1])
    else:
        with pytest.raises(mod.TooManyUnreadError) as caught:
            _plan(rows, replies, report=report, allow_unread=allowed[0], allow_given_up=allowed[1])
        said = str(caught.value)
        assert re.findall(r"--allow-(\S+ \d+)", said) == named
        assert f"{unread} of {read + unread + given_up} texts" in said and f"{given_up} were given up" in said
    assert (report.unread, report.given_up) == (unread, given_up)
    assert f"texts given up: {given_up} of {read + unread + given_up}" in report.text()


def test_no_given_up_text_is_allowed_unless_said() -> None:
    with pytest.raises(mod.TooManyUnreadError, match="--allow-given-up 1"):
        mod.plan([_row(_line("2 cups flour", 2, "cups"))], _by_text({"2 cups flour": {}}), {}, CLASSES)


def _sharing(count: int, queued: int) -> tuple[List[Row], Dict[str, Any]]:
    """Recipes of two hundred texts, the first ``queued`` of them with one more text, the same one, never read."""
    texts = {f"{n} cups flour": n for n in range(1, 201)}
    rows = []
    for n in range(count):
        text = f"{n % 200 + 1} cups flour"
        unread = [_line("9 cups rye", 9, "cups")] if n < queued else []
        rows.append(_row(_line(text, texts[text], "cups"), *unread, id=f"00000000-0000-4000-8000-{n:012d}"))
    return rows, _by_text({t: Reply(_answer("flour"), "cups", n) for t, n in texts.items()})


def test_one_text_that_would_queue_every_recipe_is_refused() -> None:
    rows, replies = _sharing(5000, 5000)
    report = Report()
    with pytest.raises(mod.TooManyUnreadError) as caught:
        mod.plan(rows, replies, {}, CLASSES, report)
    said = str(caught.value)
    assert "1 of 201 texts" in said and "5000 of 5000 recipes" in said and "--allow-queued 5000" in said
    assert "--allow-unread" not in said  # the texts are within their own limit
    assert (report.still_due, report.planned, report.unread) == (5000, 5000, 1)


@pytest.mark.parametrize(
    ("count", "queued", "allowed", "refused"),
    [(100, 2, 0, False), (100, 3, 0, True), (100, 3, 2, True), (100, 3, 3, False), (100, 0, 0, False), (1, 1, 0, True),
     (200, 4, 0, False), (200, 5, 0, True)],
)
def test_more_than_two_recipes_in_a_hundred_queued_is_refused(
    count: int, queued: int, allowed: int, refused: bool
) -> None:
    rows, replies = _sharing(count, queued)
    if refused:
        with pytest.raises(mod.TooManyUnreadError, match=f"{queued} of {count} recipes"):
            _plan(rows, replies, {}, allow_queued=allowed)
    else:
        assert len(_plan(rows, replies, {}, allow_queued=allowed)) == count


def test_a_recipe_the_plan_only_queues_is_one_of_those_planned_and_queued() -> None:
    rows = [_row(_line("9 cups rye", 9, "cups"))]
    with pytest.raises(mod.TooManyUnreadError, match="1 of 1 recipes"):
        _plan(rows, {}, {}, allow_queued=0)


def test_both_limits_are_named_when_both_are_passed() -> None:
    with pytest.raises(mod.TooManyUnreadError) as caught:
        mod.plan([_row(_line("9 cups rye", 9, "cups"))], {}, {}, CLASSES)
    assert "--allow-unread 1" in str(caught.value) and "--allow-queued 1" in str(caught.value)


def test_no_unread_text_is_allowed_unless_said() -> None:
    rows, replies = _many(1, 1)
    with pytest.raises(mod.TooManyUnreadError):
        mod.plan(rows, replies, {}, CLASSES, allow_queued=9)


def test_class_one_reads_no_reply_and_is_never_refused() -> None:
    rows, _ = _many(0, 5)
    assert _plan(rows, {}, classes=[ALSO], allow_unread=0) == []


def test_unread_texts_are_counted_once_and_of_the_rows_planned_alone() -> None:
    report = Report()
    flour = _line("2 cups flour", 2, "cups")
    rows = [
        _row(flour, {**flour, "fallback_string": "2  CUPS flour"}),
        _row(flour, n=2),
        _row(_line("3 cups rye", 3, "cups"), n=3, facts_due=True),  # the worker's
        _row(_line("4 cups rye", 4, "cups"), n=4, derived_rev=2),
        _row(_line("5 cups rye", 5, "cups", measure_food="rye"), n=5),  # answered
        _row(_line("salt", None, None), {**_line("For it", 1, None), "kind": "heading"}, n=6),  # never asked
        _row(_line("6 cups rye", 6, "cups", measure_food=""), n=7),  # settled, and no reply gives it a food
        _row(_line("7 cups rye", 7, "cups"), n=8),
    ]
    with pytest.raises(mod.TooManyUnreadError, match="1 of 2 texts"):
        _plan(rows, _by_text({"7 cups rye": {}}), report=report, allow_unread=0)
    assert (report.needed, report.unread) == (2, 1) and "unread: 1 of 2" in report.text()


RYE = "6 cups rye"


@pytest.mark.parametrize(
    ("line", "reply", "counts"),
    [
        ({"measure_food": ""}, None, (0, 0, 0)), ({"measure_food": ""}, {}, (0, 0, 0)),
        ({"measure_food": ""}, Reply(_answer(), "cups", 6), (0, 0, 0)),
        ({"measure_food": ""}, Reply(_answer("wheat"), "cups", 6), (1, 0, 0)),  # what is stored is of the line's words
        ({"measure_food": ""}, Reply(_answer("rye"), "cups", 6), (1, 0, 0)),
        ({"measure_food": "", "amount": None}, Reply(_answer("rye"), "cups", 6), (0, 0, 0)),
        ({"measure_food": "", "kind": "heading"}, Reply(_answer("rye"), "cups", 6), (0, 0, 0)),
        ({"measure_food": "rye"}, None, (0, 0, 0)),
        ({}, None, (1, 1, 0)), ({}, {}, (1, 0, 1)), ({}, Reply(_answer(), "cups", 6), (1, 0, 0)),
        ({}, Reply(_answer("rye"), "cups", 6), (1, 0, 0)),
    ],
    ids=str,
)
def test_only_a_text_the_plan_would_settle_or_queue_needs_an_answer(
    line: Dict[str, Any], reply: Any, counts: Tuple[int, int, int]
) -> None:
    report = Report()
    _plan([_row({**_line(RYE, 6, "cups"), **line})], {} if reply is None else _by_text({RYE: reply}), report=report)
    assert (report.needed, report.unread, report.given_up) == counts


def test_a_text_settled_on_one_line_and_not_on_another_needs_an_answer_once() -> None:
    report = Report()
    lines = [_line(RYE, 6, "cups", measure_food=""), _line(RYE, 6, "cups")]
    _plan([_row(*lines), _row(*lines[::-1], n=2)], {}, report=report)
    assert (report.needed, report.unread) == (1, 1)


@pytest.mark.parametrize("counted", ["unread", "given_up", "still_due"])
def test_a_plan_of_no_recipe_is_never_refused(counted: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "_count_unread", lambda rows, replies, report: setattr(report, counted, 9))
    report = Report()
    rows = [_row(_line(RYE, 6, "cups", measure_food=""))]
    assert mod.plan(rows, {}, {}, CLASSES, report) == []
    assert report.planned == 0 and report.skipped == Counter({"unchanged": 1})


def test_a_line_given_up_is_settled_with_no_food() -> None:
    assert _one(_line("2 cups flour", 2, "cups"), _by_text({"2 cups flour": {}}), SHEET) == {"measure_food": ""}


def test_an_empty_food_is_filled_and_one_with_no_reply_is_left() -> None:
    stored = _line("2 cups flour", 2, "cups", measure_food="")
    assert _one(stored, REPLIES, SHEET) == {"measure_food": "flour", "g_per_ml": 0.53}
    assert _one(stored, {}, SHEET) == {}


def test_a_line_the_worker_answered_keeps_its_food_and_takes_its_keys_figure() -> None:
    stored = _line("2 cups plain flour", 2, "cups", measure_food="plain flour", g_per_ml=0.6)
    replies = _by_text({"2 cups plain flour": Reply(_answer("flour", form="plain", g_per_ml=0.9), "cups", 2)})
    sheet = {FLOUR: 0.1, FactKey("density", "plain flour", None, ""): 0.5}
    assert _one(stored, replies, sheet) == {"g_per_ml": 0.5}
    assert _one(stored, {}, sheet) == {"g_per_ml": 0.5}


def test_the_key_is_of_the_stored_form() -> None:
    stored = _line("1 cup sliced almonds", 1, "cup", measure_food="almonds", measure_form="sliced")
    sheet = {FactKey("density", "almond", "sliced", ""): 0.39, FactKey("density", "almond", None, ""): 0.6}
    assert _one(stored, {}, sheet) == {"g_per_ml": 0.39}


def test_a_line_the_worker_answered_takes_nothing_else_of_a_reply() -> None:
    stored = _line("2 cans (14 oz) beans", 2, "cans", measure_food="beans", also_amount=14.0, also_unit="oz")
    replies = _by_text({"2 cans (14 oz) beans": Reply(_answer("beans", also_each="each", g_each=400.0), "cans", 2)})
    assert _one(stored, replies) == {}


def test_a_worded_unit_of_the_reply_is_in_the_key_on_this_plan_and_the_next() -> None:
    # The stored unit is null: without the reply's "cloves" the key would be of a head, or of none.
    replies = _by_text({"2 cloves garlic": Reply(_answer("garlic", g_each=9.0), "cloves", 2)})
    sheet = {FactKey("item", "garlic", None, "clove"): 5.0, FactKey("item", "garlic", None, ""): 40.0}
    assert _one(_line("2 cloves garlic", 2, None), replies, sheet) == {"measure_food": "garlic", "g_each": 5.0}


GARLIC = {FactKey("item", "garlic", None, w): 5.0 for w in ("", "clove", "head", "dozen", "bunch")}


def test_a_line_whose_shape_gives_no_key_keeps_its_own_answer() -> None:
    replies = _by_text({"2 ripe garlic": Reply(_answer("garlic", g_each=9.0), None, 2)})
    assert _one(_line("2 ripe garlic", 2, None), replies, GARLIC) == {"measure_food": "garlic", "g_each": 9.0}


DISAGREE = [
    ("12 eggs", 12, None, "eggs", "dozen", 1), ("1 bunch scallions (about 6)", 1, "bunch", "scallions", "bunch", 6),
    ("2 heads garlic", 2, "heads", "garlic", "cloves", 2), ("2 garlic", 2, None, "garlic", "dozen", 2),
    ("2 garlic", 2, None, "garlic", "ounces", 2), ("2 garlic", 2, None, "garlic", None, 24),
    ("2 ripe garlic", 2, None, "garlic", None, 24),
    ("12 eggs (about 600 g)", 12, None, "eggs", "dozen", 1),  # its words write a size too
]


@pytest.mark.parametrize(("text", "amount", "unit", "food", "said", "reply"), DISAGREE)
def test_no_figure_is_written_from_a_reply_that_counts_something_else(
    text: str, amount: float, unit: Optional[str], food: str, said: Optional[str], reply: float
) -> None:
    replies = _by_text({text: Reply(_answer(food, g_each=600.0), said, reply)})
    sheet = {**GARLIC, EGG: 50.0, **{FactKey("item", f, None, w): 5.0 for f in ("egg", "scallion")
                                     for w in ("dozen", "bunch")}}
    report = Report()
    _plan([_row(_line(text, amount, unit))], replies, sheet, report=report)
    assert report.figures == Counter({"none, its reply counts something else": 1})
    moved = _one(_line(text, amount, unit), replies, sheet)
    assert moved["measure_food"] == food and "g_each" not in moved
    # One that is stored is left, on a line that waits and on one the worker answered.
    assert "g_each" not in _one(_line(text, amount, unit, g_each=45.0), replies, sheet)
    stored = _line(text, amount, unit, measure_food=food, g_each=45.0)
    assert not {"g_each", "measure_food"} & _one(stored, replies, sheet).keys()


def test_a_reply_that_counts_something_else_gives_its_food_and_form_and_no_each_or_total() -> None:
    line = _line("12 small eggs", 12, None, also_amount=600.0, also_unit="g")
    said = _answer("eggs", form="small", also_each="each", g_each=600.0)
    replies = _by_text({"12 small eggs": Reply(said, "dozen", 1)})
    assert _one(line, replies, SHEET) == {"measure_food": "eggs", "measure_form": "small"}


def test_a_line_with_no_key_keeps_a_figure_it_has() -> None:
    replies = _by_text({"2 heads garlic": Reply(_answer("garlic", g_each=9.0), "cloves", 2)})
    stored = _line("2 heads garlic", 2, "heads", measure_food="garlic", g_each=45.0)
    assert _one(stored, replies, {FactKey("item", "garlic", None, "head"): 5.0}) == {}


SIZED = [
    "1 14.5-oz can beans", "1 can beans, 400g", "1 can beans, about half a pound", "1 can beans (14\u00bd ounce)",
    "1 can (14.5 oz) beans", "1 can beans, 14 fl. oz.", "1 can beans, two pounds", "1 can beans, 1 LB.",
    "1 can beans, 5\u2011pound", "1 can beans, \uff15 kg", "1 pound can beans", "1 half-pound can beans",
    "1 can beans, 1 1\u20442 pints",
]
NOT_SIZED = ["1 can beans", "1 can beans, 7-grain", "1 can beans, 2 in all", "1 can gluten beans", "1 can beans, 100%"]


@pytest.mark.parametrize(("text", "figure"), [*((t, 9.0) for t in SIZED), *((t, 5.0) for t in NOT_SIZED)])
def test_a_counted_line_whose_words_write_a_size_keeps_its_own_answer(text: str, figure: float) -> None:
    replies = _by_text({text: Reply(_answer("beans", g_each=9.0), "can", 1)})
    moved = _one(_line(text, 1, "can"), replies, {FactKey("item", "bean", None, "can"): 5.0})
    assert moved["g_each"] == figure and moved["measure_food"] == "beans"


LENGTHS = [
    "2-inch piece ginger", "1 (2-inch) piece ginger", "2 inch piece ginger", "1 2-inch piece ginger",
    "1 piece ginger, 2 inches long", "1 piece ginger (2 in.)", "1 2-in piece ginger", "1 2in piece ginger",
    '1 2" piece ginger', "1 2\u2033 piece ginger", "1 2\u201d piece ginger", "1 2'' piece ginger",
    "1 5cm piece ginger", "1 5 CM piece ginger", "1 50-mm piece ginger", "1 2\u00bd-inch piece ginger",
    "1 piece ginger, a half-inch thick", "1 piece ginger, an inch long", "1 piece ginger, cut in 1\u2011inch dice",
    "1 piece ginger, 5 centimetres", "1 piece ginger, two-inch",
]
NO_LENGTH = [
    "1 piece ginger", "1 piece ginger, 2 in all", '1 piece "fresh" ginger', "1 piece ginger, cut in 2",
    "1 piece ginger, 2 mmm", "1 piece ginger, inch by inch", '1 piece ginger, 2 "large" slices',
]


@pytest.mark.parametrize(("text", "figure"), [*((t, 9.0) for t in LENGTHS), *((t, 5.0) for t in NO_LENGTH)])
def test_a_length_a_counted_line_writes_is_a_size(text: str, figure: float) -> None:
    replies = _by_text({text: Reply(_answer("ginger", g_each=9.0), "piece", 1)})
    moved = _one(_line(text, 1, "piece"), replies, {FactKey("item", "ginger", None, "piece"): 5.0})
    assert moved == {"measure_food": "ginger", "g_each": figure}


@pytest.mark.parametrize(
    ("text", "amount", "unit", "sized"),
    [
        ("2 inches ginger", 2, "inches", False),
        ("2 inch piece ginger", 2, "inch piece", False),  # the leading amount, of inch pieces
        ("1\u00bd inch piece ginger", 1.5, "inch piece", False),
        ("2 cm ginger", 2, "cm", False),
        ("2 inch piece ginger", 2, "piece", True),  # two pieces, or one of two inches: nobody can say
        ("2 inch piece ginger", 1, "inch piece", True),
        ("2-inch piece ginger", 2, "inch piece", True),  # joined, so it is not the amount
        ("2inch piece ginger", 2, "inch piece", True),
        ("1 to 2 inch piece ginger", 2, "inch piece", True),
        ("2 inch piece ginger, 1 inch thick", 2, "inch piece", True),
        ("2 inch piece ginger", 2, None, True),
    ],
)
def test_a_length_that_is_the_lines_own_amount_is_no_size(
    text: str, amount: float, unit: Optional[str], sized: bool
) -> None:
    line = _line(text, amount, unit)
    assert mod.writes_size(line, StructuredIngredient.model_validate(line)) is sized


def test_a_second_measure_that_class_one_adds_is_a_size(monkeypatch: pytest.MonkeyPatch) -> None:
    # A pair and no figure the pattern reads: the second measure alone says it.
    monkeypatch.setattr(mod, "_MEASURE_FIGURE", re.compile("(?!)"))
    replies = _by_text({"1 can beans (400 g)": Reply(_answer("beans", g_each=9.0), "can", 1)})
    moved = _one(_line("1 can beans (400 g)", 1, "can"), replies, {FactKey("item", "bean", None, "can"): 5.0})
    assert moved["g_each"] == 9.0


@pytest.mark.parametrize("held", ["400", "400.0"])
def test_a_stored_second_measure_is_a_size_as_a_number_of_either_kind(held: str) -> None:
    line = mod.dump(_line("1 can beans", 1, "can", measure_food="beans", also_amount=None, also_unit="g", g_each=9.0))
    text = "[" + line.replace('"also_amount": null', f'"also_amount": {held}') + "]"
    assert _plan([_row(text=text)], {}, {FactKey("item", "bean", None, "can"): 5.0}) == []


def test_a_measured_lines_second_measure_is_no_size_and_it_takes_its_key() -> None:
    replies = _by_text({"1 pound (450 g) flour": Reply(_answer("flour", g_per_ml=0.9), "pound", 1)})
    assert _one(_line("1 pound (450 g) flour", 1, "pound"), replies, SHEET)["g_per_ml"] == 0.53


def test_lines_of_one_text_are_one_reply() -> None:
    assert mod.text_key("2  Cups\u00a0Flour ") == mod.text_key("2 cups flour") != mod.text_key("3 cups flour")
    assert "flour" not in mod.text_key("2 cups flour")
    assert _one(_line("2  CUPS flour", 2, "cups"), REPLIES, SHEET)["g_per_ml"] == 0.53


def test_a_key_the_owner_set_to_none_leaves_the_figure() -> None:
    stored = _line("2 cups flour", 2, "cups", measure_food="flour", g_per_ml=0.6)
    assert _one(stored, {}, {FLOUR: None}) == {}
    assert _one(_line("2 cups flour", 2, "cups"), REPLIES, {FLOUR: None}) == {"measure_food": "flour"}


# ---------------------------------------------------------------------------
# Some classes alone
# ---------------------------------------------------------------------------


def _by_class(classes: Sequence[int]) -> tuple[List[Dict[str, Any]], Change, Report]:
    report = Report()
    [change] = _plan([_row(*ROW)], classes=classes, report=report)
    return [_moved(a, b) for a, b in zip(ROW, _lines(change), strict=True)], change, report


def test_class_one_alone_adds_second_measures_and_writes_no_flag() -> None:
    moved, change, report = _by_class([ALSO])
    assert moved[:2] == [{}, {}] and moved[4] == {}
    assert moved[2] == {"also_amount": 240.0, "also_unit": "ml"}
    assert moved[3] == {"also_amount": 5.0, "also_unit": "pound", "also_each": "each"}
    assert change.facts_due is None and report.lines == Counter() and report.outcomes == Counter({"gained": 2})
    assert report.still_due == 0 and report.figures == Counter()


def _onion(**over: Any) -> Dict[str, Any]:
    return _line("2 onions (300 g)", 2, None, measure_food="onion", **over)


def test_class_one_counts_by_outcome_and_writes_only_the_second_measure() -> None:
    report = Report()
    changes = _plan(
        [_row(
            _onion(also_amount=400, also_unit="g", also_each="each"),
            _line("2 onions", 2, None, measure_food="onion", also_amount=9, also_unit="g", also_each=None),
        )],
        {}, classes=(ALSO,), report=report,
    )
    written = json.loads(changes[0].written)
    assert (written[0]["also_amount"], written[0]["also_unit"], written[0]["also_each"]) == (300, "g", None)
    assert (written[1]["also_amount"], written[1]["also_unit"], written[1]["also_each"]) == (None, None, None)
    assert report.outcomes == Counter({"figure or unit changed": 1, "cleared": 1})
    assert report.to_ask == {mod.text_key("2 onions (300 g)")}
    assert {e["why"] for e in report.left} == {"not answered"} and report.lines == Counter()
    assert "lines cleared: 1" in report.text() and "texts to ask: 1" in report.text()


def test_an_unchanged_line_is_written_as_read_to_the_digit() -> None:
    text = json.dumps([_onion(also_amount="HELD", also_unit="g")]).replace('"HELD"', "300.0")
    row = _row(text=text)
    assert isinstance(row.lines[0]["also_amount"], Decimal)
    report = Report()
    assert _plan([row], classes=(ALSO,), report=report) == [] and report.skipped["unchanged"] == 1


def test_a_line_with_no_second_measure_keys_gains_none() -> None:
    bare = {k: v for k, v in _line("2 onions", 2, None, measure_food="onion").items() if not k.startswith("also_")}
    assert _plan([_row(bare)], {}, classes=(ALSO,)) == []


@pytest.mark.parametrize(
    ("reply", "each", "why"),
    [
        (Reply(_answer("onion", also_each="each"), None, 2), "each", None),
        (Reply(_answer("onion", also_each="each"), None, 4), None, "its reply counts something else"),
        (Reply(_answer("onion", also_each="unknown"), None, 2), None, "unknown"),
        ({}, None, "given up"),
    ],
)
def test_an_asked_line_takes_only_its_replys_each_or_total(reply: Any, each: Optional[str], why: Optional[str]) -> None:
    report = Report()
    held = _onion(also_amount=400, also_unit="g", also_each="each", g_each=150.0)
    changes = _plan([_row(held)], _by_text({"2 onions (300 g)": reply}), classes=(ALSO,), report=report)
    line = json.loads(changes[0].written)[0]
    assert (line["also_amount"], line["also_unit"], line["also_each"]) == (300, "g", each)
    assert line["g_each"] == 150.0 and line["measure_food"] == "onion"
    assert [e["why"] for e in report.left] == ([why] if why else [])
    assert report.outcomes[mod.TAKEN] == (1 if each else 0)


def test_an_each_or_total_beside_a_stored_second_measure_is_class_twos() -> None:
    stored = _line("2 cans (14 oz) beans", 2, "cans", also_amount=14.0, also_unit="oz")
    replies = _by_text({"2 cans (14 oz) beans": Reply(_answer("beans", also_each="each"), "cans", 2)})
    assert _one(stored, replies) == {"measure_food": "beans", "also_each": "each"}
    assert mod._classes_moved(stored, {**stored, "also_each": "each"}) == [FOOD]


@pytest.mark.parametrize(
    "classes",
    [
        [], [2], [5], [6], [1, 2], [2, 5, 6], [1, 5, 6], [1, 2, 5], [1, 1], [1, 2, 5, 6, 7], [1, 3], [3, 3],
        [1, 2, 3, 5, 6],
    ],
)
def test_a_class_there_is_not_is_refused(classes: Sequence[int]) -> None:
    with pytest.raises(ValueError, match="class"):
        _plan([_row(*ROW)], classes=classes)


# ---------------------------------------------------------------------------
# Class 3: a null state from its text's stored reply
# ---------------------------------------------------------------------------


def _stated(states: Mapping[str, Optional[str]], given_up: Sequence[str] = ()) -> mod.Replies:
    """Replies whose texts were answered, each with its state (None: the reply gave none), and some given up."""
    replies = mod.Replies({})
    for text, state in states.items():
        replies.said[mod.text_key(text)] = Reply(_answer("x"), None, None)
        if state is not None:
            replies.states[mod.text_key(text)] = state
    for text in given_up:
        replies.said[mod.text_key(text)] = {}
    return replies


def _but_state(lines: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [{k: v for k, v in line.items() if k != "state"} for line in lines]


def test_class_3_fills_a_null_state_from_its_texts_reply() -> None:
    report = Report()
    row = _row(_line("1 cup milk", 1, "cup"))
    changes = mod.plan([row], _stated({"1 cup milk": "liquid"}), {}, (STATE,), report)
    assert mod.parse(changes[0].written)[0]["state"] == "liquid"
    assert changes[0].facts_due is None and report.lines[STATE] == 1
    assert report.figures == Counter({"state liquid": 1}) and report.planned == 1
    assert "lines of class 3: 1" in report.text()


def test_class_3_moves_nothing_else_and_leaves_a_line_with_no_reply() -> None:
    report = Report()
    row = _row(text=mod.dump([_line("1.50 cups milk", Decimal("1.50"), "cups"), _line("200 g flour", 200, "g")]))
    [change] = mod.plan([row], _stated({"1.50 cups milk": "liquid"}), {}, (STATE,), report)
    written = mod.parse(change.written)
    assert [line["state"] for line in written] == ["liquid", None]
    assert _but_state(written) == _but_state(row.lines)
    assert mod.dump(_but_state(written)) == mod.dump(_but_state(row.lines))  # to the digit
    assert report.figures["state: no reply"] == 1 and report.lines[STATE] == 1


def test_class_3_counts_a_given_up_text_as_no_reply_and_an_answer_with_no_state_as_neither() -> None:
    report = Report()
    row = _row(_line("1 cup milk", 1, "cup"), _line("2 tbsp butter", 2, "tbsp"))
    assert mod.plan([row], _stated({"2 tbsp butter": None}, given_up=["1 cup milk"]), {}, (STATE,), report) == []
    assert report.figures == Counter({"state: no reply": 1}) and report.skipped["unchanged"] == 1


def test_class_3_never_writes_a_counted_line_or_a_known_state() -> None:
    report = Report()
    row = _row(_line("2 eggs", 2, None), _line("1 cup milk", 1, "cup", state="solid"))
    replies = _stated({"2 eggs": "solid", "1 cup milk": "liquid"})
    assert mod.plan([row], replies, {}, (STATE,), report) == []
    assert report.skipped["unchanged"] == 1 and report.lines[STATE] == 0


def test_class_3_leaves_a_line_with_no_amount_and_writes_no_fact() -> None:
    row = _row(_line("milk, to taste", None, "cup"), _line("1 cup flour", 1, "cup"))
    replies = _stated({"milk, to taste": "liquid", "1 cup flour": "solid"})
    [change] = mod.plan([row], replies, {}, (STATE,), Report())
    written = mod.parse(change.written)
    assert [line["state"] for line in written] == [None, "solid"]
    assert [{k: line[k] for k in FACTS} for line in written] == [{k: line[k] for k in FACTS} for line in row.lines]


def test_class_3_needs_the_replies_states() -> None:
    with pytest.raises(TypeError, match="class 3"):
        mod.plan([_row(_line("1 cup milk", 1, "cup"))], {}, {}, (STATE,), Report())


def test_class_3_stops_where_more_than_a_state_would_move(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "_planned_state", lambda line, replies, report: {**line, "name": "y", "state": "solid"})
    with pytest.raises(RuntimeError, match=f"recipe {ID % 1}: the plan moves more than a line's state"):
        mod.plan([_row(_line("1 cup milk", 1, "cup"))], _stated({}), {}, (STATE,), Report())


def _replies_file(path: Path, *texts: Mapping[str, Any]) -> Path:
    at = NOON.isoformat()
    records = [{"model": "x"}, {"call": 1, "at": at}, *texts]
    path.write_bytes(b"".join(json.dumps(record).encode("ascii") + b"\n" for record in records))
    return path


def _text(text: str, state: Optional[str], outcome: str = "answered") -> Dict[str, Any]:
    answered = outcome == "answered"
    return {
        "key": mod.text_key(text), "outcome": outcome, "answer": _answer("x") if answered else {}, "unit": None,
        "amount": None, "state": state, "call": 1, "day": "2026-12-01",
    }


def test_replies_keep_each_answered_texts_state(tmp_path: Path) -> None:
    path = _replies_file(
        tmp_path / "replies.jsonl", _text("1 cup milk", "liquid"), _text("1 cup flour", None),
        _text("2 tbsp butter", None, "given_up"),
    )
    held = mod.read_replies(path)
    assert held.states == {mod.text_key("1 cup milk"): "liquid"}
    assert len(held.said) == 3


def _state_argv(tmp_path: Path, *more: str) -> List[str]:
    snapshot = _snapshot(tmp_path, _row(_line("1 cup milk", 1, "cup")))
    return ["plan", "--snapshot", str(snapshot), "--classes", "3", "--sql", str(tmp_path / "sql"),
            "--record", str(tmp_path / "r.jsonl"), *more]


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ((), "--classes 3 needs --replies"),
        (("--replies", "R", "--sheet", "S"), "leave out --sheet"),
        (("--replies", "R", "--allow-unread", "1"), "leave out --allow-unread"),
    ],
)
def test_class_3_refuses_a_sheet_and_needs_replies(
    tmp_path: Path, more: Sequence[str], why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    replies = _replies_file(tmp_path / "replies.jsonl", _text("1 cup milk", "liquid"))
    sheet = tmp_path / "sheet.csv"
    sheet.write_text("x", encoding="utf-8")
    argv = _state_argv(tmp_path, *[{"R": str(replies), "S": str(sheet)}.get(m, m) for m in more])
    with pytest.raises(SystemExit) as raised:
        mod.main(argv)
    assert raised.value.code == 2 and why in capsys.readouterr().err
    assert not (tmp_path / "r.jsonl").exists() and not (tmp_path / "sql").exists()


def test_class_3_plan_command_writes_the_state_and_its_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    replies = _replies_file(tmp_path / "replies.jsonl", _text("1 cup milk", "liquid"))
    assert mod.main(_state_argv(tmp_path, "--replies", str(replies), "--commit")) == 0
    [change] = mod.read_record(tmp_path / "r.jsonl").changes
    assert mod.parse(change.written)[0]["state"] == "liquid" and change.facts_due is None
    sql = (tmp_path / "sql" / "001.sql").read_text("ascii")
    assert sql == mod.render_sql([change], commit=True) and "facts_due =" not in sql.split("where")[0]
    said = capsys.readouterr().out
    assert "lines of class 3: 1" in said and "state liquid: 1" in said and "milk" not in said


# ---------------------------------------------------------------------------
# The SQL
# ---------------------------------------------------------------------------


def _change(n: int = 1, **over: Any) -> Change:
    before = '[{"a": 1.0}]'
    fields: Dict[str, Any] = {
        "id": ID % n, "before": before, "md5": hashlib.md5(before.encode()).hexdigest(),
        "written": '[{"a": 1.0, "b": "it\'s"}]', "body_rev": 3, "derived_rev": 3, "facts_due": False, **over,
    }
    return Change(**fields)


#: The row was written by the transaction that asks.
HERE = "r.xmin = pg_current_xact_id()::xid"


def _flat(sql: str) -> str:
    return " ".join(sql.split())


def test_each_statement_is_guarded_by_what_was_read() -> None:
    c = _change(body_rev=7, derived_rev=8, facts_due=True)
    assert (
        "update public.recipes set structured_ingredients = '[{\"a\": 1.0, \"b\": \"it''s\"}]'::jsonb, "
        f"facts_due = true where id = '{c.id}'::uuid and md5(structured_ingredients::text) = '{c.md5}' "
        "and body_rev = 7 and derived_rev = 8 and not facts_due;"
    ) in _flat(mod.render_sql([c], commit=False))
    assert "facts_due = false where" in _flat(mod.render_sql([_change()], commit=False))


def test_a_plan_that_writes_no_flag_still_guards_on_it() -> None:
    sql = _flat(mod.render_sql([_change(facts_due=None)], commit=False))
    assert "'::jsonb where id = " in sql and "and not facts_due;" in sql and "facts_due =" not in sql


def test_the_verification_is_of_what_the_database_now_holds() -> None:
    sql = _flat(mod.render_sql([_change(1), _change(2)], commit=False))
    one = "(r.id = '%s'::uuid and md5(r.structured_ingredients::text) = " \
          "md5('[{\"a\": 1.0, \"b\": \"it''s\"}]'::jsonb::text) " \
          f"and r.body_rev = 3 and r.derived_rev = 3 and not r.facts_due and {HERE})"
    assert (
        f"select (select count(*) from public.recipes r where {one % (ID % 1)} or {one % (ID % 2)}) as changed, "
        "2 as planned; rollback;"
    ) in sql


@pytest.mark.parametrize(("commit", "end"), [(False, "rollback;"), (True, "commit;")])
@pytest.mark.parametrize("render", [mod.render_sql, mod.render_undo])
def test_a_transaction_ends_in_rollback_unless_it_is_to_commit(render: Any, commit: bool, end: str) -> None:
    sql = render([_change()], commit=commit)
    assert sql.startswith("begin;") and sql.rstrip().endswith(end)
    assert len(re.findall(r"^(?:rollback|commit);$", sql, re.M)) == 1


def test_an_undo_rolls_back_unless_told() -> None:
    assert mod.render_undo([_change()]).rstrip().endswith("rollback;")


@pytest.mark.parametrize(("count", "sizes"), [(1, [1]), (100, [100]), (101, [100, 1]), (250, [100, 100, 50])])
@pytest.mark.parametrize("render", [mod.render_sql, mod.render_undo])
def test_each_hundred_is_a_transaction_of_its_own(render: Any, count: int, sizes: List[int]) -> None:
    changes = [_change(n % 100, id=f"00000000-0000-4000-8000-{n:012d}") for n in range(count)]
    sql = render(changes, commit=True)
    parts = [p for p in re.split(r"(?m)^begin;$", sql) if p.strip()]
    assert [p.count("update public.recipes") for p in parts] == sizes
    assert all(p.rstrip().endswith("commit;") for p in parts)
    assert [int(n) for n in re.findall(r"(\d+) as planned", sql)] == sizes
    assert [c.id for c in changes] == re.findall(r"where id = '([^']+)'::uuid", sql)


def test_nothing_to_do_is_no_sql() -> None:
    assert mod.render_sql([], commit=True) == "" and mod.render_undo([], commit=True) == ""


def test_a_flag_alone_writes_no_array_and_is_verified_by_its_flag() -> None:
    c = _change(before='[{"a": 1.0, "b": "\u00e9"}]', written='[{"a": 1.0, "b": "\\u00e9"}]', facts_due=True)
    sql = _flat(mod.render_sql([c], commit=False))
    assert f"update public.recipes set facts_due = true where id = '{c.id}'::uuid and md5(" in sql
    assert "set structured_ingredients" not in sql
    # Its array is the one it had: the revisions and the flag tell a row that was left.
    assert f"and r.body_rev = 3 and r.derived_rev = 3 and r.facts_due and {HERE})" in sql
    assert f"= '{c.md5}' and body_rev = 3 and derived_rev = 3 and not facts_due;" in sql


def test_the_guard_count_reads_and_never_writes() -> None:
    sql = _flat(mod.guards_sql([_change(1, body_rev=7), _change(2)]))
    assert sql.startswith("select (select count(*) from public.recipes r where (r.id = ")
    assert sql.endswith("2 as planned;")
    guard = "(r.id = '%s'::uuid and md5(r.structured_ingredients::text) = '%s' and r.body_rev = %d " \
            "and r.derived_rev = 3 and not r.facts_due)"
    assert f"{guard % (ID % 1, _change().md5, 7)} or {guard % (ID % 2, _change().md5, 3)}" in sql
    assert not re.search(r"\b(update|begin|commit|delete|insert)\b", sql)


def test_the_guard_count_of_nothing_is_nothing() -> None:
    assert "where false" in _flat(mod.guards_sql([])) and "0 as planned" in mod.guards_sql([])


def test_the_undo_is_guarded_by_what_was_written_and_restores_the_text() -> None:
    before = '[{"a": "cr\u00e8me it\'s \\\\ 1.0"}]'
    c = _change(before=before, md5=hashlib.md5(before.encode()).hexdigest(), facts_due=True, body_rev=7, derived_rev=8)
    sql = mod.render_undo([c])
    assert sql.isascii()
    old = "U&'[{\"a\": \"cr\\00e8me it''s \\\\\\\\ 1.0\"}]'::jsonb"
    assert (
        f"update public.recipes set structured_ingredients = {old}, facts_due = false, facts_claimed_at = null "
        f"where id = '{c.id}'::uuid "
        "and md5(structured_ingredients::text) = md5('[{\"a\": 1.0, \"b\": \"it''s\"}]'::jsonb::text) "
        "and body_rev = 7 and derived_rev = 8 and facts_due;"
    ) in _flat(sql)
    # The text it restores is the one whose hash was read, and it is this transaction that did.
    held = (
        f"(r.id = '{c.id}'::uuid and md5(r.structured_ingredients::text) = '{c.md5}' "
        f"and r.body_rev = 7 and r.derived_rev = 8 and not r.facts_due and {HERE})"
    )
    assert held in _flat(sql)


@pytest.mark.parametrize(("flag", "guard", "sets"), [
    (True, "and facts_due;", True), (False, "and not facts_due;", True), (None, "and not facts_due;", False),
])
def test_the_undo_is_of_the_flag_that_was_written(flag: Optional[bool], guard: str, sets: bool) -> None:
    sql = _flat(mod.render_undo([_change(facts_due=flag)]))
    assert f"and derived_rev = 3 {guard}" in sql and ("facts_due = false" in sql) is sets


def test_the_undo_of_a_flag_alone_moves_the_flag_alone() -> None:
    c = _change(written='[{"a": 1.0}]', facts_due=True)
    assert "update public.recipes set facts_due = false, facts_claimed_at = null where" in _flat(mod.render_undo([c]))


@pytest.mark.parametrize("render", [mod.render_sql, mod.render_undo])
def test_each_transaction_reads_its_literals_as_they_are_written(render: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "CHUNK", 1)
    sql = render([_change(1), _change(2)], commit=True)
    assert len(re.findall(r"(?m)^begin;\nset local standard_conforming_strings = on;$", sql)) == 2


def test_only_the_undo_of_a_row_that_was_queued_takes_its_claim_off() -> None:
    assert "facts_due = false, facts_claimed_at = null where" in _flat(mod.render_undo([_change(facts_due=True)]))
    for flag in (False, None):
        assert "facts_claimed_at" not in mod.render_undo([_change(facts_due=flag)])
    assert "facts_claimed_at" not in mod.render_sql([_change(facts_due=True)], commit=True)


def test_a_campaigns_undo_is_numbered_newest_first_and_each_file_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mod, "CHUNK", 2)
    records = [[_change(n) for n in (1, 2, 3)], [], [_change(n) for n in (4, 5, 6, 7, 8)]]
    files = mod.undo_files(records)
    assert [name for name, _ in files] == [f"undo-0{n}.sql" for n in range(1, 6)]
    ids = [re.findall(r"where id = '([^']+)'::uuid", sql) for _, sql in files]
    assert ids == [[ID % n for n in part] for part in ([8], [6, 7], [4, 5], [3], [1, 2])]
    for (name, sql), of in zip(files, ["003.sql of pass 3", "002.sql of pass 3", "001.sql of pass 3",
                                       "002.sql of pass 1", "001.sql of pass 1"], strict=True):
        assert f"-- {name} of 5: takes back {of} of 3." in sql and sql.rstrip().endswith("rollback;")
        assert "in the order of their numbers: the newest write is undone first" in sql
    assert all(sql.rstrip().endswith("commit;") for _, sql in mod.undo_files(records, commit=True))
    assert "newest" not in mod.render_sql([_change()], commit=False)


@pytest.mark.parametrize(("count", "first"), [(99, "undo-01.sql"), (100, "undo-001.sql")])
def test_the_undo_files_names_sort_in_the_order_they_are_run(
    count: int, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "CHUNK", 1)
    names = [name for name, _ in mod.undo_files([[_change() for _ in range(count)]])]
    assert names[0] == first and names == sorted(names)


class Table:
    """
    A recipes table in memory that takes the rendered SQL as it is, its casts and its transaction test aside. Its
    arrays are text, so it is no test of what Postgres makes of one.
    """

    def __init__(self, *rows: Row) -> None:
        self._db = sqlite3.connect(":memory:", isolation_level=None)
        self._db.create_function("md5", 1, lambda text: hashlib.md5(text.encode()).hexdigest(), deterministic=True)
        self._db.execute("attach ':memory:' as public")
        self._db.execute("create table public.recipes (id text primary key, structured_ingredients text, "
                         "body_rev integer, derived_rev integer, facts_due integer, facts_claimed_at text)")
        self._db.executemany("insert into public.recipes values (?, ?, ?, ?, ?, null)",
                             [(r.id, r.text, r.body_rev, r.derived_rev, r.facts_due) for r in rows])

    def run(self, sql: str) -> List[Any]:
        """Runs a script and gives the ids of the recipes it moved."""
        before = self.state()
        sql = re.sub(r"::(?:uuid|jsonb|text)\b", "", sql).replace("r.xmin = pg_current_xact_id()::xid", "true")
        self._db.executescript(sql.replace("set local standard_conforming_strings = on;", ""))
        return [int(id_[-2:]) for id_, row in self.state().items() if row != before[id_]]

    def set(self, n: int, what: str) -> None:
        self._db.execute(f"update public.recipes set {what} where id = ?", (ID % n,))

    def state(self) -> Dict[str, Any]:
        return {row[0]: row[1:] for row in self._db.execute("select * from public.recipes order by id")}

    def rows(self) -> List[Row]:
        names = ("text", "body_rev", "derived_rev", "facts_due")
        return [
            mod.read_row({"id": id_, **SNAP, **dict(zip(names, (*row[:3], bool(row[3])), strict=True))})
            for id_, row in self.state().items()
        ]

    def write(self, changes: Sequence[Change]) -> List[Any]:
        return self.run(mod.render_sql(changes, commit=True))


FLOUR_LINE, RYE_LINE = _line("2 cups flour", 2.0, "cups"), _line(RYE, 6, "cups")


def _dumped(n: int, *lines: Dict[str, Any]) -> Row:
    return _row(text=mod.dump(list(lines)), n=n)


def test_a_dry_run_of_an_undo_moves_nothing() -> None:
    table = Table(_dumped(1, FLOUR_LINE))
    changes = _plan(table.rows())
    assert table.write(changes) == [1]
    [(_, sql)] = mod.undo_files([changes])
    assert table.run(sql) == []


def test_a_row_an_older_pass_never_wrote_is_taken_back_by_the_newer_alone() -> None:
    table = Table(*(_dumped(n, FLOUR_LINE) for n in (1, 2)))
    first = table.state()
    one = _plan(table.rows())
    table.set(2, "facts_due = true")  # queued before the write, so pass 1 leaves it
    assert table.write(one) == [1]
    table.set(2, "facts_due = false")
    two = _plan(table.rows())
    assert table.write(two) == [2]
    # What pass 2 wrote of it is what pass 1 would have, so nothing but the order tells the two apart.
    wrong = Table(*table.rows())
    assert wrong.run(mod.render_undo(one, commit=True)) == [1, 2]
    newest, oldest = [sql for _, sql in mod.undo_files([one, two], commit=True)]
    assert table.run(newest) == [2] and table.run(oldest) == [1]
    assert table.state() == first


def test_a_campaign_undone_in_order_is_the_first_state(tmp_path: Path) -> None:
    table = Table(
        _dumped(1, FLOUR_LINE), _dumped(2, FLOUR_LINE), _dumped(3, FLOUR_LINE, RYE_LINE), _dumped(4, RYE_LINE),
        _dumped(5, _line("3 eggs", 3, None)), _dumped(6, _line("3 eggs", 3, None, measure_food="eggs", g_each=50.0)),
    )
    first = table.state()
    one = _plan(table.rows())
    assert [c.facts_due for c in one] == [False, False, True, True, False] and not one[3].moves_lines
    table.set(2, "facts_due = true, facts_claimed_at = '2026-12-01T12:00:00+00:00'")  # queued, and claimed
    assert table.write(one) == [1, 3, 4, 5]
    table.set(2, "facts_due = false, facts_claimed_at = null")
    for n in (3, 4):  # queued by pass 1; the worker's ask failed, so it holds the claim
        table.set(n, "facts_claimed_at = '2026-12-02T12:00:00+00:00'")
    table.set(1, "facts_due = true")  # queued after pass 1 wrote it, and settled since with nothing to write
    table.set(1, "facts_due = false")
    two = _plan(table.rows(), sheet={**SHEET, EGG: 60.0})
    assert [int(c.id[-2:]) for c in two] == [2, 5, 6] and table.write(two) == [2, 5, 6]
    three = _plan(table.rows(), sheet={**SHEET, FLOUR: 0.6, EGG: 60.0})
    assert table.write(three) == [1, 2]
    assert _plan(table.rows(), sheet={**SHEET, FLOUR: 0.6, EGG: 60.0}) == []
    paths = [tmp_path / f"{n}.jsonl" for n in (1, 2, 3)]
    for path, record in zip(paths, (one, two, three), strict=True):
        mod.write_record(record, path)
    out = tmp_path / "undo"
    assert mod.main(["undo", *map(str, paths), "--out", str(out), "--commit"]) == 0
    moved = [table.run(path.read_text("ascii")) for path in sorted(out.iterdir())]
    assert moved == [[1, 2], [2, 5, 6], [1, 3, 4, 5]]
    assert table.state() == first
    assert [table.run(path.read_text("ascii")) for path in sorted(out.iterdir())] == [[], [], []]


def test_an_undo_leaves_what_the_worker_wrote_since() -> None:
    table = Table(_dumped(1, FLOUR_LINE, RYE_LINE), _dumped(2, FLOUR_LINE))
    first = table.state()
    one = _plan(table.rows())
    table.write(one)
    answered = json.loads(table.rows()[0].text or "")
    answered[1]["measure_food"] = "rye"
    table.set(1, f"structured_ingredients = '{mod.dump(answered)}', facts_due = false, facts_claimed_at = null")
    worker = table.state()[ID % 1]
    two = _plan(table.rows(), sheet={FLOUR: 0.7})
    assert table.write(two) == [1, 2]
    for _, sql in mod.undo_files([one, two], commit=True):
        table.run(sql)
    assert table.state() == {ID % 1: worker, ID % 2: first[ID % 2]}


def _unquoted(literal: str) -> str:
    """What Postgres reads of a literal, with standard_conforming_strings on."""
    if literal.startswith("U&"):
        body = literal[3:-1].replace("''", "'")
        return re.sub(
            r"\\(?:(\\)|\+([0-9A-F]{6})|([0-9a-f]{4}))",
            lambda m: "\\" if m[1] else chr(int(m[2] or m[3], 16)), body,
        )
    return literal[1:-1].replace("''", "'")


@pytest.mark.parametrize(
    ("text", "literal"),
    [
        ("plain", "'plain'"),
        ("it's", "'it''s'"),
        ("a\\nb", "'a\\nb'"),
        ("\u00e9", "U&'\\00e9'"),
        ("\u00e9's", "U&'\\00e9''s'"),
        ("\u00e9\\u00e9", "U&'\\00e9\\\\u00e9'"),
        ("\U0001f95a", "U&'\\+01F95A'"),
        ("\uffff", "U&'\\ffff'"),
        ("", "''"),
    ],
)
def test_a_literal_is_ascii_and_reads_back(text: str, literal: str) -> None:
    assert mod._quote(text) == literal and literal.isascii() and _unquoted(literal) == text


def test_planned_sql_is_ascii() -> None:
    line = _line("2 cups cr\u00e8me fra\u00eeche's \U0001f95a", 2, "cups")
    replies = _by_text({line["fallback_string"]: Reply(_answer("cr\u00e8me"), "cups", 2)})
    changes = _plan([_row(text=json.dumps([line], ensure_ascii=False))], replies)
    assert mod.render_sql(changes, commit=False).isascii() and mod.render_undo(changes).isascii()
    literal = re.search(r"structured_ingredients = ('.*?')::jsonb, facts_due", mod.render_sql(changes, False))
    assert literal and _unquoted(literal[1]) == changes[0].written


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def test_a_record_holds_the_before_image_its_hash_and_what_was_written(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    changes = [_change(1, before='["\u2028\u00e9"]', md5=hashlib.md5('["\u2028\u00e9"]'.encode()).hexdigest()),
               _change(2, facts_due=None)]
    mod.write_record(changes, path)
    header, *held = [json.loads(line) for line in path.read_text("ascii").split("\n") if line]
    assert header["created"] == "2026-12-01T12:00:00.000001+00:00" and re.fullmatch("[0-9a-f]{32}", header["record"])
    record = mod.read_record(path)
    assert (record.id, record.created.isoformat()) == (header["record"], header["created"])
    assert [(h["before"], h["md5"], h["written"]) for h in held] == [(c.before, c.md5, c.written) for c in changes]
    assert mod.read_record(path).changes == changes


def test_a_record_is_never_written_over(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    mod.write_record([_change(1)], path)
    with pytest.raises(FileExistsError):
        mod.write_record([_change(2)], path)
    assert mod.read_record(path).changes == [_change(1)]


def test_a_record_whose_text_is_not_its_hashs_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    mod.write_record([_change(1, before='[{"a": 2.0}]')], path)
    with pytest.raises(ValueError, match="hash"):
        mod.read_record(path)


@pytest.mark.parametrize("over", [{"body_rev": "3 or true"}, {"derived_rev": None}, {"id": "x"}])
def test_a_record_of_the_wrong_types_is_refused(over: Dict[str, Any], tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    mod.write_record([_change(**over)], path)
    with pytest.raises((TypeError, ValueError)):
        mod.read_record(path)


def test_a_record_cut_short_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    mod.write_record([_change(1), _change(2)], path)
    path.write_text(path.read_text("ascii")[:-9], "ascii")
    with pytest.raises(ValueError):
        mod.read_record(path)


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


def _snapshot(tmp_path: Path, *rows: Row) -> Path:
    path = tmp_path / "snapshot.jsonl"
    mod.write_lines(
        [{"id": r.id, "text": r.text, "body_rev": r.body_rev, "derived_rev": r.derived_rev, "facts_due": r.facts_due,
          "derived_attempts": r.derived_attempts, "derived_attempts_rev": r.derived_attempts_rev,
          "facts_claimed_at": r.facts_claimed_at, "read_at": r.read_at}
         for r in rows], path,
    )
    return path


def _argv(tmp_path: Path, *more: str) -> List[str]:
    snapshot = _snapshot(tmp_path, _row(*ROW))
    return ["plan", "--snapshot", str(snapshot), "--classes", "1", "--sql", str(tmp_path / "sql"),
            "--record", str(tmp_path / "r.jsonl"), *more]


def test_plan_writes_a_file_for_each_chunk_and_the_record(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "CHUNK", 1)
    snapshot = _snapshot(tmp_path, _row(*ROW), _row(*ROW, n=2), _row(*ROW, n=3, facts_due=True))
    out = tmp_path / "sql"
    assert mod.main(["plan", "--snapshot", str(snapshot), "--classes", "1", "--sql", str(out),
                     "--record", str(tmp_path / "r.jsonl")]) == 0
    record = mod.read_record(tmp_path / "r.jsonl").changes
    assert [c.id for c in record] == [ID % 1, ID % 2]
    assert sorted(p.name for p in out.iterdir()) == ["001.sql", "002.sql", "guards-001.sql", "guards-002.sql"]
    assert (out / "002.sql").read_text("ascii") == mod.render_sql([record[1]], commit=False)
    assert (out / "guards-002.sql").read_text("ascii") == mod.guards_sql([record[1]])
    said = capsys.readouterr().out
    assert "queued: 1" in said and "lines gained: 4" in said and not re.search("flour|egg|milk|chicken", said)


def _stamped_replies(path: Path, *texts: Mapping[str, Any]) -> Path:
    """A replies file as ``ask`` starts one: this model's and prompt's stamp, then a call and its texts."""
    stamp = {**measure_benchmark.stamp("refine"), "created": "2026-12-01"}
    records = [stamp, {"call": 1, "at": NOON.isoformat()}, *texts]
    path.write_bytes(b"".join(json.dumps(record).encode("ascii") + b"\n" for record in records))
    return path


def _said(text: str, each: Optional[str], amount: Optional[float]) -> Dict[str, Any]:
    return {"key": mod.text_key(text), "outcome": "answered", "answer": _answer("onion", also_each=each),
            "unit": None, "amount": amount, "state": None, "call": 1, "day": "2026-12-01"}


def test_class_one_reads_its_own_replies_and_writes_the_keys_and_the_listing(tmp_path: Path) -> None:
    snap = _snapshot(tmp_path, _row(_onion(also_amount=400, also_unit="g", also_each="each")))
    replies = _stamped_replies(tmp_path / "recompute-replies.jsonl", _said("2 onions (300 g)", "each", 2))
    assert mod.main(["plan", "--snapshot", str(snap), "--classes", "1", "--replies", str(replies),
                     "--sql", str(tmp_path / "dry"), "--record", str(tmp_path / "dry.jsonl"),
                     "--to-ask", str(tmp_path / "ask.txt"), "--listing", str(tmp_path / "listing.jsonl")]) == 0
    assert (tmp_path / "ask.txt").read_text().split() == [mod.text_key("2 onions (300 g)")]
    listing = [json.loads(x) for x in (tmp_path / "listing.jsonl").read_text().splitlines()]
    assert listing == [{"kind": "moved", "id": ID % 1, "line": 0, "text": mod.text_key("2 onions (300 g)"),
                        "outcome": "figure or unit changed", "taken": "each"}]


def test_class_one_refuses_a_replies_file_of_another_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    snap = _snapshot(tmp_path, _row(_onion()))
    replies = _replies_file(tmp_path / "replies.jsonl")      # the existing helper: stamped {"model": "x"}
    with pytest.raises(SystemExit) as caught:
        mod.main(["plan", "--snapshot", str(snap), "--classes", "1", "--replies", str(replies),
                  "--sql", str(tmp_path / "dry"), "--record", str(tmp_path / "dry.jsonl")])
    err = " ".join(capsys.readouterr().err.split())
    assert caught.value.code == 2 and "replies.jsonl was made with" in err and "and this run is of" in err
    assert not (tmp_path / "dry").exists() and not (tmp_path / "dry.jsonl").exists()


@pytest.mark.parametrize("extra", [["--to-ask", "x.txt"], ["--listing", "x.jsonl"]])
def test_the_keys_and_the_listing_are_class_ones(extra: List[str]) -> None:
    args = mod.argparse.Namespace(classes=CLASSES, replies=Path("r"), sheet=Path("s"), allow_unread=None,
                                  allow_given_up=None, allow_queued=None, to_ask=None, listing=None)
    setattr(args, extra[0][2:].replace("-", "_"), Path(extra[1]))
    assert mod._why_not_planned(args) == "--to-ask and --listing are class 1's"


def test_plan_command_without_the_keys_and_the_listing_is_not_refused_for_them(tmp_path: Path) -> None:
    assert mod.main(_argv(tmp_path)) == 0


def test_plan_commits_only_when_told(tmp_path: Path) -> None:
    assert mod.main(_argv(tmp_path, "--commit")) == 0
    assert (tmp_path / "sql" / "001.sql").read_text("ascii").rstrip().endswith("commit;")


def test_undo_writes_the_records_undo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mod.main(_argv(tmp_path))
    record, empty = tmp_path / "r.jsonl", tmp_path / "e.jsonl"
    mod.write_record([], empty)
    for n, more in enumerate(([], ["--commit"])):
        out = tmp_path / f"undo-{n}"
        assert mod.main(["undo", str(record), str(empty), "--out", str(out), *more]) == 0
        [file] = out.iterdir()
        files = mod.undo_files([mod.read_record(record).changes, []], bool(more))
        assert [(file.name, file.read_text("ascii"))] == files
        said = capsys.readouterr().out
        assert "pass 1: 1 recipes to undo" in said and "pass 2: 0 recipes" in said and "the newest write first" in said


def _records_of(tmp_path: Path, *records: Sequence[Change]) -> List[str]:
    paths = [tmp_path / f"{n}.jsonl" for n, _ in enumerate(records)]
    for path, record in zip(paths, records, strict=True):
        path.unlink(missing_ok=True)
        mod.write_record(record, path)
    return [str(path) for path in paths]


HEADER = {"record": "a" * 32, "created": "2026-12-01T12:00:00+00:00"}
NO_HEADER: List[Any] = [
    asdict(_change()), {**HEADER, "x": 1}, {"record": "a" * 32}, {"created": HEADER["created"]},
    *({**HEADER, "record": bad} for bad in ("A" * 32, "a" * 31, "a" * 33, "", 5, None)),
    *({**HEADER, "created": bad} for bad in ("2026-12-01", "2026-12-01T12:00:00", "2026-12-01T12:00:00+01:00", "", 5,
                                             None)),
]


def _undo_refused(tmp_path: Path, paths: Sequence[str], capsys: pytest.CaptureFixture[str]) -> str:
    with pytest.raises(SystemExit) as caught:
        mod.main(["undo", *paths, "--out", str(tmp_path / "undo")])
    assert caught.value.code == 2 and not (tmp_path / "undo").exists()
    return " ".join(capsys.readouterr().err.split())


@pytest.mark.parametrize(
    "content",
    [None, "", "x", "[1]\n", "5\n", '{"id": "x"}\n', json.dumps(_records(1)[0]) + "\n", '{"a": "cr\u00e8me"}\n',
     *(json.dumps(x) + "\n" for x in NO_HEADER)],
    ids=["missing", "empty", "no JSON", "a list", "a number", "other keys", "a snapshot", "not ASCII",
         *(f"header {n}" for n, _ in enumerate(NO_HEADER))],
)
def test_an_undo_refuses_what_is_no_record(
    tmp_path: Path, content: Optional[str], capsys: pytest.CaptureFixture[str]
) -> None:
    [good] = _records_of(tmp_path, [_change()])
    bad = tmp_path / "bad.jsonl"
    if content is not None:
        bad.write_text(content, "utf-8")
    assert "bad.jsonl is not a whole record of a plan" in _undo_refused(tmp_path, [good, str(bad)], capsys)


def test_an_undo_refuses_a_record_that_is_there_twice(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    paths = _records_of(tmp_path, [_change()], [_change()], [])
    copy = tmp_path / "copy.jsonl"
    copy.write_bytes((tmp_path / "0.jsonl").read_bytes())
    for twice in ([paths[0]] * 2, [paths[0], str(copy)], [paths[2]] * 2, [paths[0], paths[1], str(copy)]):
        assert "give each once" in _undo_refused(tmp_path, twice, capsys)
    # Two plans alike, and one that had nothing to write, are three.
    assert mod.main(["undo", *paths, "--out", str(tmp_path / "undo")]) == 0


def _wrote(before: str, written: str, rev: int = 3, n: int = 1) -> Change:
    """Of arrays named by a letter."""
    was = json.dumps([{"a": before}])
    return _change(n, before=was, md5=hashlib.md5(was.encode()).hexdigest(), written=json.dumps([{"a": written}]),
                   body_rev=rev, derived_rev=rev)


THREE = ([_wrote("A", "B")], [_wrote("B", "C"), _change(2)], [_wrote("C", "D")])


@pytest.mark.parametrize("order", [p for n in (2, 3) for p in itertools.permutations(range(3), n)], ids=str)
@pytest.mark.parametrize("records", [THREE, ([], [_change()], []), ([_change(1)], [_change(2)], [_change(3)])],
                         ids=["one row", "empty", "no row in common"])
def test_records_in_any_order_but_their_times_are_refused(
    tmp_path: Path, records: Any, order: Tuple[int, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _records_of(tmp_path, *records)
    given = [paths[n] for n in order]
    if list(order) == sorted(order):
        assert mod.main(["undo", *given, "--out", str(tmp_path / "undo")]) == 0
        return
    said = _undo_refused(tmp_path, given, capsys)
    assert "was not made after the record before it: give the records oldest first" in said


def test_records_of_one_time_are_refused_either_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(mod, "_now", lambda: NOON)
    paths = _records_of(tmp_path, [_change(1)], [_change(2)])
    for given in (paths, paths[::-1]):
        assert "was not made after" in _undo_refused(tmp_path, given, capsys)


@pytest.mark.parametrize(
    ("revisions", "refused"),
    [((3, 3, 3), False), ((3, 4, 5), False), ((4, 3, 5), True), ((3, 4, 3), True), ((4, None, 3), True),
     ((3, None, 4), False)],
)
def test_a_record_that_read_a_lower_revision_than_one_before_it_is_refused(
    tmp_path: Path, revisions: Any, refused: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _records_of(tmp_path, *([_wrote("A", "B", rev), _change(2)] if rev else [_change(2)] for rev in revisions))
    if refused:
        assert f"read recipe {ID % 1} before a record before it did" in _undo_refused(tmp_path, paths, capsys)
    else:
        assert mod.main(["undo", *paths, "--out", str(tmp_path / "undo")]) == 0


def test_a_campaign_undone_and_begun_again_is_undone_by_the_records_since(tmp_path: Path) -> None:
    table = Table(*(_dumped(n, FLOUR_LINE) for n in (1, 2)))
    first = table.state()
    old = _plan(table.rows())
    table.write(old)
    for _, sql in mod.undo_files([old], commit=True):
        table.run(sql)
    again = _plan(table.rows())
    table.write(again)
    [_, since] = _records_of(tmp_path, old, again)
    assert mod.main(["undo", since, "--out", str(tmp_path / "undo"), "--commit"]) == 0
    for path in sorted((tmp_path / "undo").iterdir()):
        table.run(path.read_text("ascii"))
    assert table.state() == first


def test_the_undos_help_says_to_give_every_record(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        mod.main(["undo", "--help"])
    said = " ".join(capsys.readouterr().out.split())
    assert "The record of every pass of the campaign, oldest first" in said and "Give them all" in said


@pytest.mark.parametrize("what", ["--sql", "--record"])
def test_plan_refuses_a_folder_that_is_not_there(
    tmp_path: Path, what: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _argv(tmp_path)
    argv[argv.index(what) + 1] = str(tmp_path / "recrods" / "x")
    with pytest.raises(SystemExit) as caught:
        mod.main(argv)
    assert caught.value.code == 2 and "recrods does not exist" in capsys.readouterr().err
    assert not (tmp_path / "recrods").exists() and not (tmp_path / "r.jsonl").exists()


def test_plan_refuses_a_snapshot_that_is_not_there(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = _argv(tmp_path)
    (tmp_path / "snapshot.jsonl").unlink()
    with pytest.raises(SystemExit) as caught:
        mod.main(argv)
    assert caught.value.code == 2 and "snapshot.jsonl does not exist" in capsys.readouterr().err


def test_no_file_is_written_over(tmp_path: Path) -> None:
    argv = _argv(tmp_path)
    mod.main(argv)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    with pytest.raises(SystemExit):
        mod.main(argv)
    with pytest.raises(SystemExit):  # another record, the same SQL
        mod.main([*argv[:-1], str(tmp_path / "other.jsonl")])
    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_the_command_makes_no_full_plan_of_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    argv = _argv(tmp_path)
    argv[argv.index("1")] = "1,2,5,6"
    with pytest.raises(SystemExit):
        mod.main(argv)
    assert "needs --replies and --sheet" in capsys.readouterr().err
    assert not (tmp_path / "r.jsonl").exists() and not (tmp_path / "sql").exists()


@pytest.mark.parametrize(
    "classes",
    ["x", "", "2", "5", "6", "1,2", "2,5,6", "1,5,6", "6,5,2,1", "1,1", "01", "1,", "1, 2,5,6", "1,3", "03", "3,"],
)
def test_the_command_refuses_any_other_classes_and_says_why(
    tmp_path: Path, classes: str, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = _argv(tmp_path)
    argv[argv.index("1")] = classes
    with pytest.raises(SystemExit):
        mod.main(argv)
    said = " ".join(capsys.readouterr().err.split())
    assert "1 or 1,2,5,6" in said and "each-or-total" in said and "own figure" in said
    assert not (tmp_path / "r.jsonl").exists()


@pytest.mark.parametrize("what", ["--sql", "--record"])
def test_nothing_is_written_inside_a_repository(tmp_path: Path, what: str) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    argv = _argv(tmp_path)
    argv[argv.index(what) + 1] = str(repo / "deep" / "x")
    with pytest.raises(SystemExit):
        mod.main(argv)
    assert not (repo / "deep").exists() and not (tmp_path / "r.jsonl").exists()


def test_a_snapshot_is_never_written_inside_a_repository_or_over_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client(*_a: Any) -> Any:
        raise AssertionError("connected")

    monkeypatch.setattr(mod, "_database", no_client)
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".git").write_text("gitdir: x")  # a worktree's
    (tmp_path / "held").write_text("x")
    for out in (tmp_path / "repo" / "s", tmp_path / "held", tmp_path / "recrods" / "s"):
        with pytest.raises(SystemExit) as caught:
            mod.main(["snapshot", "--out", str(out), "--env-file", str(_env(tmp_path))])
        assert caught.value.code == 2
    assert not (tmp_path / "recrods").exists()


def _env(tmp_path: Path, **over: Optional[str]) -> Path:
    path = tmp_path / "db.env"
    held = {"SUPABASE_URL": "https://zzref.example.co", "SUPABASE_SERVICE_ROLE_KEY": "zzservicekey", **over}
    path.write_text("".join(f"{k}={v}\n" for k, v in held.items() if v is not None), "ascii")
    return path


@pytest.fixture(name="connected")
def connected_fixture(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """What was connected to. The process has keys of its own, which are nobody's."""
    made: List[Any] = []
    monkeypatch.setattr(mod, "_database", lambda *keys: made.append(keys) or _Client(_records(3)))
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"):
        monkeypatch.setenv(name, "https://zzprocess.example.co")
    return made


def test_a_snapshot_is_of_the_env_files_project_and_says_which(
    tmp_path: Path, connected: List[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["snapshot", "--out", str(tmp_path / "s.jsonl"), "--env-file", str(_env(tmp_path))]
    assert mod.main(argv) == 0
    assert len(mod.load_rows(tmp_path / "s.jsonl")) == 3
    assert connected == [("https://zzref.example.co", "zzservicekey")]
    said = capsys.readouterr().out
    assert "project: zzref\n" in said and "3 recipes read" in said and "zzservicekey" not in said


def test_a_snapshot_needs_an_env_file(
    tmp_path: Path, connected: List[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        mod.main(["snapshot", "--out", str(tmp_path / "s.jsonl")])
    assert caught.value.code == 2 and "--env-file" in capsys.readouterr().err and connected == []


@pytest.mark.parametrize("name", ["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"])
@pytest.mark.parametrize("instead", [None, "", "' '"])
def test_a_snapshots_env_file_that_lacks_a_name_is_refused(
    tmp_path: Path, connected: List[Any], name: str, instead: Optional[str], capsys: pytest.CaptureFixture[str]
) -> None:
    env = _env(tmp_path, **{name: instead})
    with pytest.raises(SystemExit) as caught:
        mod.main(["snapshot", "--out", str(tmp_path / "s.jsonl"), "--env-file", str(env)])
    assert caught.value.code == 2 and f"db.env has no {name}" in capsys.readouterr().err
    assert connected == [] and not (tmp_path / "s.jsonl").exists()


def test_a_snapshots_env_file_that_is_not_there_is_refused(
    tmp_path: Path, connected: List[Any], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as caught:
        mod.main(["snapshot", "--out", str(tmp_path / "s.jsonl"), "--env-file", str(tmp_path / "gone.env")])
    assert caught.value.code == 2 and "gone.env does not exist" in capsys.readouterr().err and connected == []


# ---------------------------------------------------------------------------
# Against Postgres: a throwaway local database, or skipped
# ---------------------------------------------------------------------------

ENV = "MEASURE_BACKFILL_TEST_DSN"


@pytest.fixture(name="pg")
def pg_fixture() -> Iterator[Any]:
    """
    A connection to the database ``MEASURE_BACKFILL_TEST_DSN`` names, with a recipes table of its own. It must be
    local, its name must hold "throwaway", and it must have no recipes table: the fixture never touches another's.
    """
    dsn = os.environ.get(ENV, "").strip()
    if not dsn:
        pytest.skip(f"{ENV} is not set: no throwaway database to test against")
    import psycopg  # noqa: PLC0415
    from psycopg.conninfo import conninfo_to_dict  # noqa: PLC0415

    parts = conninfo_to_dict(dsn)
    if parts.get("hostaddr") or parts.get("service") or parts.get("host") not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail(f"{ENV} must name a local host")
    if "throwaway" not in str(parts.get("dbname") or ""):
        pytest.fail(f'{ENV} must name a database with "throwaway" in its name')
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "create table public.recipes (id uuid primary key, structured_ingredients jsonb, "
            "body_rev integer not null, derived_rev integer not null, facts_due boolean not null default false, "
            "facts_claimed_at timestamptz)"
        )  # raises where there is one
        try:
            yield conn
        finally:
            conn.execute("drop table public.recipes")


PG_ODD = (
    '"x": {"deep": [0.12345678901234567, 1.0, 0.1, 0.0000001, 12345678901234567890]}, '
    '"y": "cr\u00e8me \U0001f95a it\'s \\\\ \\""'
)


def _pg_insert(conn: Any, n: int) -> None:
    text = "[" + json.dumps(_line("2 cups flour", 2.0, "cups"))[:-1] + ", " + PG_ODD + "}]"
    conn.execute("insert into public.recipes values (%s, %s::jsonb, 3, 3, false)", (ID % n, text))


def _pg_rows(conn: Any) -> Dict[str, Row]:
    cur = conn.execute(
        "select id::text, structured_ingredients::text, body_rev, derived_rev, facts_due from public.recipes "
        "order by id"
    )
    names = ("id", "text", "body_rev", "derived_rev", "facts_due")
    return {r[0]: mod.read_row({**SNAP, **dict(zip(names, r, strict=True))}) for r in cur.fetchall()}


def _pg_run(conn: Any, sql: str) -> Any:
    """The last rows a script of statements gives: its verification, or its guard count."""
    found, cur = None, conn.execute(sql)
    while True:
        if cur.description is not None:
            found = cur.fetchall()
        if not cur.nextset():
            return found


def _pg_undo(conn: Any, changes: List[Change], tmp_path: Path) -> Any:
    mod.write_record(changes, tmp_path / "pg.jsonl")
    return _pg_run(conn, mod.render_undo(mod.read_record(tmp_path / "pg.jsonl").changes, commit=True))


def test_postgres_takes_the_plan_and_gives_it_back(pg: Any, tmp_path: Path) -> None:
    for n in (1, 2):
        _pg_insert(pg, n)
    first = _pg_rows(pg)
    for row in first.values():
        assert row.md5 == pg.execute(
            "select md5(structured_ingredients::text) from public.recipes where id = %s", (row.id,)
        ).fetchone()[0]
        assert json.loads(mod.dump(row.lines), parse_float=Decimal) == json.loads(row.text, parse_float=Decimal)
        # What is dumped is the array read, to Postgres too, text and all.
        assert pg.execute("select (%s::jsonb)::text", (mod.dump(row.lines),)).fetchone()[0] == row.text
    changes = _plan(list(first.values()))
    assert _pg_run(pg, mod.guards_sql(changes)) == [(2, 2)]
    assert _pg_run(pg, mod.render_sql(changes, commit=False)) == [(2, 2)]
    assert _pg_rows(pg) == first  # a rehearsal writes nothing
    assert _pg_run(pg, mod.render_sql(changes, commit=True)) == [(2, 2)]
    second = _pg_rows(pg)
    for change in changes:
        assert mod.parse(change.written) == second[change.id].lines
        held = pg.execute("select structured_ingredients = %s::jsonb from public.recipes where id = %s",
                          (change.written, change.id)).fetchone()[0]
        assert held is True
        assert "0.12345678901234567, 1.0, 0.1, 0.0000001, 12345678901234567890" in second[change.id].text
    assert _plan(list(second.values())) == []
    assert _pg_undo(pg, changes, tmp_path) == [(2, 2)]
    assert _pg_rows(pg) == first


@pytest.mark.parametrize(
    "edit",
    [
        "structured_ingredients = structured_ingredients || '[{\"n\": 1}]'::jsonb",
        "structured_ingredients = jsonb_set(structured_ingredients, '{0,amount}', '2.00')",  # equal as jsonb
        "body_rev = 4", "derived_rev = 4", "facts_due = true",
    ],
)
def test_postgres_leaves_a_row_that_moved_and_says_so(pg: Any, edit: str) -> None:
    for n in (1, 2):
        _pg_insert(pg, n)
    changes = _plan(list(_pg_rows(pg).values()))
    pg.execute(f"update public.recipes set {edit} where id = '{ID % 1}'")
    moved = _pg_rows(pg)[ID % 1]
    assert _pg_run(pg, mod.guards_sql(changes)) == [(1, 2)]
    assert _pg_run(pg, mod.render_sql(changes, commit=True)) == [(1, 2)]
    assert _pg_rows(pg)[ID % 1] == moved


def test_postgres_undoes_no_row_that_was_written_since(pg: Any, tmp_path: Path) -> None:
    for n in (1, 2):
        _pg_insert(pg, n)
    first = _pg_rows(pg)
    changes = _plan(list(first.values()))
    _pg_run(pg, mod.render_sql(changes, commit=True))
    pg.execute(f"update public.recipes set structured_ingredients = '[]' where id = '{ID % 1}'")
    assert _pg_undo(pg, changes, tmp_path) == [(1, 2)]
    after = _pg_rows(pg)
    assert after[ID % 1].text == "[]" and after[ID % 2] == first[ID % 2]


@pytest.mark.parametrize("edit", [None, "body_rev = 4", "derived_rev = 4"])
def test_postgres_queues_a_row_by_its_flag_alone(pg: Any, tmp_path: Path, edit: Optional[str]) -> None:
    _pg_insert(pg, 1)
    first = _pg_rows(pg)
    changes = _plan(list(first.values()), {})
    assert [c.moves_lines for c in changes] == [False]
    if edit:
        pg.execute(f"update public.recipes set {edit}")
    assert _pg_run(pg, mod.render_sql(changes, commit=True)) == [(0 if edit else 1, 1)]
    held = _pg_rows(pg)[ID % 1]
    assert held.text == first[ID % 1].text and held.facts_due is (edit is None)
    assert _pg_undo(pg, changes, tmp_path) == [(0 if edit else 1, 1)]  # a row never written is not undone
    assert _pg_rows(pg) == ({ID % 1: held} if edit else first)


def test_postgres_undoes_no_class_one_row_queued_since(pg: Any, tmp_path: Path) -> None:
    for n in (1, 2, 3):
        pg.execute("insert into public.recipes values (%s, %s::jsonb, 3, 3, false)", (ID % n, json.dumps([ROW[2]])))
    ones = _plan(list(_pg_rows(pg).values()), {}, classes=[ALSO])
    assert _pg_run(pg, mod.render_sql(ones, commit=True)) == [(3, 3)]
    full = _plan([_pg_rows(pg)[ID % 1]], {})  # queued by a full pass, by its flag alone
    assert [c.moves_lines for c in full] == [False]
    assert _pg_run(pg, mod.render_sql(full, commit=True)) == [(1, 1)]
    pg.execute(f"update public.recipes set facts_due = true where id = '{ID % 2}'")  # and by something else
    now = _pg_rows(pg)
    assert _pg_undo(pg, ones, tmp_path) == [(1, 3)]
    after = _pg_rows(pg)
    assert [after[ID % n] for n in (1, 2)] == [now[ID % n] for n in (1, 2)] and after[ID % 3] != now[ID % 3]
    # Newest first, the pass that queued it and then the one before.
    assert _pg_run(pg, mod.render_undo(full, commit=True)) == [(1, 1)]
    assert _pg_run(pg, mod.render_undo(ones, commit=True)) == [(1, 3)]
    assert _pg_rows(pg)[ID % 1].text == ones[0].before


@pytest.mark.parametrize(
    "edit",
    [
        "structured_ingredients = jsonb_set(structured_ingredients, '{1,measure_food}', '\"milk\"'), facts_due = false",
        "body_rev = 4",  # an edit
        "body_rev = 4, derived_rev = 4",  # an edit and its regeneration, the array the same
        "derived_rev = 4",
        "facts_due = false",  # the worker, with nothing due
    ],
)
def test_postgres_undoes_no_row_that_moved_since(pg: Any, tmp_path: Path, edit: str) -> None:
    for n in (1, 2):
        pg.execute(
            "insert into public.recipes values (%s, %s::jsonb, 3, 3, false)",
            (ID % n, json.dumps([ROW[0], _line("9 cups rye", 9, "cups")])),
        )
    first = _pg_rows(pg)
    changes = _plan(list(first.values()))
    assert [c.facts_due for c in changes] == [True, True]
    assert _pg_run(pg, mod.render_sql(changes, commit=True)) == [(2, 2)]
    pg.execute(f"update public.recipes set {edit} where id = '{ID % 1}'")
    now = _pg_rows(pg)
    assert _pg_undo(pg, changes, tmp_path) == [(1, 2)]
    assert _pg_rows(pg) == {ID % 1: now[ID % 1], ID % 2: first[ID % 2]}


def test_postgres_undo_of_a_partial_commit_counts_what_was_written(
    pg: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in (1, 2, 3):
        _pg_insert(pg, n)
    first = _pg_rows(pg)
    changes = _plan(list(first.values()))
    pg.execute(f"update public.recipes set body_rev = 4 where id = '{ID % 1}'")
    moved = _pg_rows(pg)[ID % 1]
    # The second of three was never run, and the first was left by its guard.
    assert _pg_run(pg, mod.render_sql([changes[0], changes[2]], commit=True)) == [(1, 2)]
    assert _pg_undo(pg, changes, tmp_path) == [(1, 3)]
    assert _pg_rows(pg) == {**first, ID % 1: moved}


def test_postgres_takes_a_campaign_back_in_the_order_of_the_files(pg: Any) -> None:
    for n in (1, 2):
        _pg_insert(pg, n)
    pg.execute("insert into public.recipes values (%s, %s::jsonb, 3, 3, false)", (ID % 3, json.dumps([RYE_LINE])))
    first = _pg_rows(pg)
    one = _plan(list(first.values()))
    pg.execute(f"update public.recipes set facts_due = true where id = '{ID % 2}'")
    assert _pg_run(pg, mod.render_sql(one, commit=True)) == [(2, 3)]
    pg.execute(f"update public.recipes set facts_due = false where id = '{ID % 2}'")
    pg.execute(f"update public.recipes set facts_claimed_at = now() + interval '1 day' where id = '{ID % 3}'")
    two = _plan(list(_pg_rows(pg).values()), sheet={FLOUR: 0.6})
    assert _pg_run(pg, mod.render_sql(two, commit=True)) == [(2, 2)]
    assert [_pg_run(pg, sql) for _, sql in mod.undo_files([one, two], commit=True)] == [[(2, 2)], [(2, 3)]]
    assert _pg_rows(pg) == first
    assert pg.execute("select count(facts_claimed_at) from public.recipes").fetchone() == (0,)


HOSTILE = [
    "it's ''two'' \"q\" \\ \\\\ \\' \\n \\u0041 \\0041",
    "\\! echo x\n\\q\n\\copy\r\n\\",
    ":var :'var' :\"var\" ::text ; -- /* */ ;rollback; commit;",
    "$$ $a$ $1 ${x} %s %(x)s %% %",
    "\u2028 \u2029 \u00a0 \ufeff \u200b \u202e \x7f \x01",
    "\U0001f95a \U00010000 \U0010ffff \U0001f468\u200d\U0001f469 e\u0301 \u00e9 \uffff U&'\\+01F95A'",
    "x" * 3000 + "'\\\u00e9",
]


@pytest.mark.parametrize("text", HOSTILE, ids=range(len(HOSTILE)))
@pytest.mark.parametrize("where", ["fallback_string", "name", "key"])
def test_postgres_keeps_a_hostile_text(pg: Any, tmp_path: Path, text: str, where: str) -> None:
    line = {**ROW[0], text: text} if where == "key" else {**ROW[0], where: text}
    pg.execute(
        "insert into public.recipes values (%s, %s::jsonb, 3, 3, false)", (ID % 1, json.dumps([line, ROW[0]]))
    )
    first = _pg_rows(pg)
    assert first[ID % 1].lines[0] == line
    changes = _plan(list(first.values()), {mod.text_key(line["fallback_string"]): {}, **REPLIES})
    sql = mod.render_sql(changes, commit=True)
    assert sql.isascii() and _pg_run(pg, sql) == [(1, 1)]
    [held, flour] = _pg_rows(pg)[ID % 1].lines
    assert {k: v for k, v in held.items() if k not in FACTS} == {k: v for k, v in line.items() if k not in FACTS}
    assert flour["measure_food"] == "flour"
    assert _pg_undo(pg, changes, tmp_path) == [(1, 1)]
    assert _pg_rows(pg) == first


def test_class_3_sql_writes_the_state_and_its_undo_takes_it_back(pg: Any, tmp_path: Path) -> None:
    text = "[" + json.dumps(_line("1 cup milk", 1, "cup"))[:-1] + ", " + PG_ODD + "}]"
    pg.execute("insert into public.recipes values (%s, %s::jsonb, 3, 3, false)", (ID % 1, text))
    first = _pg_rows(pg)
    changes = mod.plan(list(first.values()), _stated({"1 cup milk": "liquid"}), {}, (STATE,), Report())
    assert _pg_run(pg, mod.guards_sql(changes)) == [(1, 1)]
    assert _pg_run(pg, mod.render_sql(changes, commit=True)) == [(1, 1)]
    held = pg.execute("select structured_ingredients->0->>'state', facts_due from public.recipes").fetchone()
    assert held == ("liquid", False)
    assert _pg_rows(pg)[ID % 1].lines == mod.parse(changes[0].written)
    assert mod.plan(list(_pg_rows(pg).values()), _stated({"1 cup milk": "liquid"}), {}, (STATE,)) == []
    assert _pg_undo(pg, changes, tmp_path) == [(1, 1)]
    assert _pg_rows(pg)[ID % 1].text == first[ID % 1].text and _pg_rows(pg) == first


KEY = mod.text_key("2 onions (300 g)")


def test_keys_are_resolved_against_the_snapshot() -> None:
    texts = mod.keyed_texts([_row(_onion())], [KEY])
    assert list(texts) == [KEY] and texts[KEY].fallback_string == "2 onions (300 g)"


def test_a_key_of_no_line_is_refused() -> None:
    with pytest.raises(mod.RefusedError, match="1 keys are of no line"):
        mod.keyed_texts([_row(_onion())], [KEY, "0" * 64])


def test_a_key_of_a_line_in_a_skipped_row_is_of_no_line() -> None:
    with pytest.raises(mod.RefusedError, match="1 keys are of no line"):
        mod.keyed_texts([_row(_onion(), derived_rev=2)], [KEY])


def test_a_keys_file_drops_blanks_and_repeats_and_refuses_a_bad_line(tmp_path: Path) -> None:
    path = tmp_path / "ask.txt"
    path.write_text(f"{KEY}\n\n{KEY}\n", encoding="ascii")
    assert mod.read_keys(path) == [KEY]
    path.write_text(f"{KEY}\nonions\n", encoding="ascii")
    with pytest.raises(mod.RefusedError, match="line 2 is no text's key"):
        mod.read_keys(path)


def test_ask_with_keys_asks_only_them(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    snap = _snapshot(tmp_path, _row(_onion(), _line("3 eggs", 3, None)))
    (tmp_path / "ask.txt").write_text(KEY + "\n", encoding="ascii")
    assert mod.main(["ask", "--snapshot", str(snap), "--replies", str(tmp_path / "recompute-replies.jsonl"),
                     "--max-calls", "4", "--keys", str(tmp_path / "ask.txt")]) == mod.DONE
    assert "1 texts to ask of 1" in capsys.readouterr().out


def test_ask_with_a_missing_keys_file_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    snap = _snapshot(tmp_path, _row(_onion()))
    with pytest.raises(SystemExit):
        mod.main(["ask", "--snapshot", str(snap), "--replies", str(tmp_path / "r.jsonl"),
                  "--max-calls", "4", "--keys", str(tmp_path / "none.txt")])
    assert f"{tmp_path / 'none.txt'} does not exist" in " ".join(capsys.readouterr().err.split())


def test_a_keys_file_with_a_utf8_bom_is_read(tmp_path: Path) -> None:
    path = tmp_path / "ask.txt"
    path.write_bytes(b"\xef\xbb\xbf" + f"{KEY}\r\n".encode("ascii"))
    assert mod.read_keys(path) == [KEY]


@pytest.mark.parametrize("raw", [f"{KEY}\n".encode("utf-16"), b"\xe9\n"], ids=["utf-16", "latin-1"])
def test_a_keys_file_that_is_not_text_is_refused_by_name(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "ask.txt"
    path.write_bytes(raw)
    with pytest.raises(mod.RefusedError, match="ask.txt is not ASCII text"):
        mod.read_keys(path)


def test_a_keys_file_of_other_characters_is_refused_as_no_key(tmp_path: Path) -> None:
    path = tmp_path / "ask.txt"
    path.write_bytes("é\n".encode("utf-8"))
    with pytest.raises(mod.RefusedError, match="line 1 is no text's key"):
        mod.read_keys(path)


@pytest.mark.parametrize(
    ("first", "second"),
    [("--to-ask", "--listing"), ("--to-ask", "--record"), ("--listing", "--record"), ("--to-ask", "--sql"),
     ("--listing", "--sql"), ("--record", "--sql")],
)
def test_plan_refuses_two_outputs_that_are_one_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], first: str, second: str
) -> None:
    snap = _snapshot(tmp_path, _row(_onion()))
    paths = {"--sql": tmp_path / "sql", "--record": tmp_path / "r.jsonl", "--to-ask": tmp_path / "ask.txt",
             "--listing": tmp_path / "listing.jsonl"}
    paths[second] = tmp_path / "sub" / ".." / paths[first].name        # the same path, written another way
    argv = ["plan", "--snapshot", str(snap), "--classes", "1"]
    for flag, path in paths.items():
        argv += [flag, str(path)]
    with pytest.raises(SystemExit) as caught:
        mod.main(argv)
    err = capsys.readouterr().err
    assert caught.value.code == 2 and "must be different paths" in err and first in err and second in err
    assert "Traceback" not in err
    assert sorted(p.name for p in tmp_path.iterdir()) == ["snapshot.jsonl"]


def test_only_the_second_measure_may_move() -> None:
    row = _row(_onion(also_amount=400, also_unit="g"))
    ok = mod.dump([{**row.lines[0], "also_amount": 300}])
    mod._only_also_moves(row, ok)
    with pytest.raises(RuntimeError, match="more than a line's second measure"):
        mod._only_also_moves(row, mod.dump([{**row.lines[0], "measure_food": "shallot"}]))


def test_a_no_food_marker_line_takes_its_replys_each_and_keeps_its_marker() -> None:
    held = _line("2 onions (300 g)", 2, None, measure_food="", also_amount=400, also_unit="g", also_each="each")
    reply = Reply(_answer("onion", also_each="each"), None, 2)
    changes = _plan([_row(held)], _by_text({"2 onions (300 g)": reply}), classes=(ALSO,))
    line = json.loads(changes[0].written)[0]
    assert (line["also_amount"], line["also_each"], line["measure_food"]) == (300, "each", "")


def test_a_line_with_no_food_marker_is_read_by_its_replys_food() -> None:
    reply = Reply(_answer("onion", also_each="each"), None, 2)
    assert mod._food_of(_line("2 onions (300 g)", 2, None, measure_food=""), reply) == "onion"
    assert mod._food_of(_line("2 onions (300 g)", 2, None, measure_food="shallot"), reply) == "shallot"


def test_the_recompute_stuck_message_names_class_one(capsys: pytest.CaptureFixture[str]) -> None:
    replies = mod.Replies({}, tried=Counter({KEY: 9}))
    mod._say_stuck({KEY: StructuredIngredient.model_validate(_onion())}, replies, recompute=True)
    assert "go on to plan --classes 1 with these replies" in capsys.readouterr().out


def test_the_full_plan_stuck_message_is_unchanged(capsys: pytest.CaptureFixture[str]) -> None:
    replies = mod.Replies({}, tried=Counter({KEY: 9}))
    mod._say_stuck({KEY: StructuredIngredient.model_validate(_onion())}, replies, recompute=False)
    assert "go on to sheet and plan" in capsys.readouterr().out
