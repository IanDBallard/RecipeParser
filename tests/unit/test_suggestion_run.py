"""The runner under every pass that suggests links: what the passes of one run share, and when it stops.

What the variation finder does with it is in test_variation_finder.py.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple

import httpx
import pytest

from recipeparser import usage
from recipeparser.adapters import suggestion_run
from recipeparser.adapters.suggestion_finder import SuggestionFinder
from recipeparser.adapters.suggestion_run import Asking, Pass, Row, Settled, SuggestionRun
from tests.unit.scripts.fake_supabase import FakeSupabase

COOK = "11111111-1111-4111-8111-111111111111"
JOB = "33333333-3333-4333-8333-333333333333"

AskTen = Callable[[Asking, Sequence[Row]], None]


def _recipe(rid: str, **changes: Any) -> Dict[str, Any]:
    return {
        "id": rid, "user_id": COOK, "title": f"Dish {rid}", "source_key": "book:stews",
        "ingredient_lines": ["1 onion"], "direction_steps": ["Cook it."], "notes": None,
        "created_at": "2026-12-28T10:00:00+00:00", "copied_from_recipe_id": None, **changes,
    }


def _db(*recipes: Dict[str, Any]) -> FakeSupabase:
    db = FakeSupabase(list(recipes), [])
    db.tables["ai_usage"] = []
    return db


def _pass(name: str, ask_ten: AskTen, insert: Callable[..., bool] = lambda *_args: True) -> Pass:
    return Pass(name=name, step_yes=f"said yes to {name}", to_ask=lambda _row: True, ask_ten=ask_ten, insert=insert)


def _run(db: Any, left: Callable[[], float] = lambda: 60.0) -> SuggestionRun:
    return SuggestionRun(sb=db, model=object(), service_client=lambda: db, user_id=COOK, job=f"Job {JOB}", left=left)


def _finder(db: Any, *passes: Pass, **kwargs: Any) -> SuggestionFinder:
    return SuggestionFinder(
        passes=passes, service_client=lambda: db, decisions_client=object, ai_allowed=lambda _user: True, **kwargs)


def _settle_all(asking: Asking, ten: Sequence[Row]) -> None:
    asking.put(Settled(len(ten)))


def _let_threads_end() -> None:
    for thread in threading.enumerate():
        if thread.name.startswith(suggestion_run.WORKER_NAME):
            thread.join(30)
            assert not thread.is_alive()


# ── what the passes of a run share ───────────────────────────────────────────


def test_a_source_read_by_the_first_pass_is_not_read_again_by_the_second() -> None:
    db = _db(_recipe("a"), _recipe("b"))
    reads: List[Mapping[str, Any]] = []
    db.about_to_read = lambda _table, filters: reads.append(filters)
    seen: List[List[str]] = []

    def _read_source(asking: Asking, ten: Sequence[Row]) -> None:
        rows = asking.same_source.of("book:stews")
        assert rows is not None
        seen.append([row["id"] for row in rows])
        asking.put(Settled(len(ten)))

    run = _run(db)
    run.ask(_pass("first", _read_source), [_recipe("a")])
    assert len(reads) == 2  # the page, and the empty one that ends it
    run.ask(_pass("second", _read_source), [_recipe("a")])
    assert len(reads) == 2
    assert seen == [["a", "b"], ["a", "b"]]


def test_nothing_of_the_second_pass_is_asked_before_the_first_has_ended() -> None:
    ids = [f"r{n:02}" for n in range(11)]
    order: List[str] = []
    waiting, release, second_begun = threading.Event(), threading.Event(), threading.Event()

    def _first(asking: Asking, ten: Sequence[Row]) -> None:
        if len(ten) == 1:  # the eleventh recipe's: the first ten are done meanwhile
            waiting.set()
            assert release.wait(30)
            order.append("first")
        asking.put(Settled(len(ten)))

    def _second(asking: Asking, ten: Sequence[Row]) -> None:
        order.append("second")
        second_begun.set()
        asking.put(Settled(len(ten)))

    finder = _finder(_db(*map(_recipe, ids)), _pass("first", _first), _pass("second", _second))
    running = threading.Thread(target=finder.run, args=(COOK, JOB, ids))
    running.start()
    try:
        assert waiting.wait(30)
        assert not second_begun.wait(0.2)
    finally:
        release.set()
        running.join(30)
    assert order == ["first", "second", "second"]


# ── how a run ends ───────────────────────────────────────────────────────────


def test_a_pass_that_ran_out_of_time_ends_the_run() -> None:
    release, asked, written = threading.Event(), [], []
    left = [0.05]

    def _blocked(asking: Asking, _ten: Sequence[Row]) -> None:
        assert release.wait(30)
        asking.put(Settled(1, yes=1, found=("a", "b")))

    def _insert(_sb: Any, *found: str) -> bool:
        written.append(found)
        return True

    run = _run(_db(), lambda: left[0])
    assert run.ask(_pass("first", _blocked, _insert), [_recipe("a")]) == {"not reached": 1}
    left[0] = 60.0  # the wait can end a few milliseconds early: the run has ended all the same
    second = _pass("second", lambda _asking, ten: asked.extend(ten), _insert)
    assert run.ask(second, [_recipe("a"), _recipe("b")]) == {"not reached": 2}
    release.set()
    _let_threads_end()
    assert asked == [] and written == []


def test_a_fault_in_one_pass_is_raised_and_the_threads_are_told() -> None:
    under_way, release = threading.Event(), threading.Event()
    seen: List[Tuple[float, Any]] = []

    def _ask_ten(asking: Asking, ten: Sequence[Row]) -> None:
        if len(ten) == 10:
            assert under_way.wait(30)
            raise KeyError("bug")
        under_way.set()
        assert release.wait(30)
        seen.append((asking.left(), asking.same_source.of("book:stews")))

    db = _db(_recipe("a"))
    db.about_to_read = lambda _table, _filters: pytest.fail("read")
    run = _run(db)
    with pytest.raises(KeyError):
        run.ask(_pass("first", _ask_ten), [_recipe(f"r{n:02}") for n in range(11)])
    release.set()
    _let_threads_end()
    assert seen == [(0.0, None)]
    assert run.ask(_pass("second", _settle_all), [_recipe("a")]) == {"not reached": 1}


def test_a_request_that_outlives_the_run_still_has_its_usage_written() -> None:
    ids = [f"r{n:02}" for n in range(11)]
    db, now = _db(*map(_recipe, ids)), [0.0]
    under_way, release = threading.Event(), threading.Event()

    def _late(asking: Asking, ten: Sequence[Row]) -> None:
        if len(ten) == 1:  # the eleventh recipe's: the time runs out here, and the finding wakes the run
            assert under_way.wait(30)
            now[0] = 61.0
            asking.put(Settled(1))
            return
        under_way.set()
        assert release.wait(30)
        usage.record_interaction("late", "a model", None)

    _finder(db, _pass("first", _late), clock=lambda: now[0]).run(COOK, JOB, ids)
    assert not release.is_set() and db.tables["ai_usage"] == []
    release.set()
    _let_threads_end()
    assert [(u["user_id"], u["action"], u["job_id"], u["step"]) for u in db.tables["ai_usage"]] == [
        (COOK, "variation", JOB, "late")]


# ── what is written, and when ────────────────────────────────────────────────


def test_a_found_line_of_a_recipe_still_being_asked_about_is_written_at_once() -> None:
    written: List[Tuple[Any, ...]] = []
    inserted = threading.Event()

    def _insert(_sb: Any, *found: str) -> bool:
        written.append(found)
        inserted.set()
        return True

    def _ask_ten(asking: Asking, _ten: Sequence[Row]) -> None:
        asking.put(Settled(0, found=("a", "the preceding stew", "b")))
        assert inserted.wait(30)  # nothing else is put before it is written
        asking.put(Settled(1, yes=1))

    tally = _run(_db()).ask(_pass("lines", _ask_ten, _insert), [_recipe("a")])
    assert written == [(COOK, "a", "the preceding stew", "b")]
    assert (tally["yes"], tally["suggested"], tally["not reached"]) == (1, 1, 0)


def test_a_recipe_of_several_lines_is_counted_once_though_one_is_not_written() -> None:
    def _insert(_sb: Any, _user: str, _recipe_id: str, line: str) -> bool:
        if line == "second":
            raise httpx.ReadTimeout("slow")
        return True

    def _ask_ten(asking: Asking, _ten: Sequence[Row]) -> None:
        for line in ("first", "second", "third"):
            asking.put(Settled(0, found=("a", line)))
        asking.put(Settled(1, yes=1))

    tally = _run(_db()).ask(_pass("lines", _ask_ten, _insert), [_recipe("a")])
    assert +tally == {"yes": 1, "suggested": 2, "not written": 1}


def test_a_recipe_whose_time_ran_out_after_some_of_its_lines_is_not_reached_once() -> None:
    left = [60.0]

    def _insert(_sb: Any, *_found: str) -> bool:
        left[0] = 0.0  # the first write uses up the time
        return True

    def _ask_ten(asking: Asking, _ten: Sequence[Row]) -> None:
        for line in ("first", "second", "third"):
            asking.put(Settled(0, found=("a", line)))

    tally = _run(_db(), lambda: left[0]).ask(_pass("lines", _ask_ten, _insert), [_recipe("a")])
    assert (tally["suggested"], tally["not reached"], tally["failed"], tally["yes"]) == (1, 1, 0, 0)


# ── the finder over several passes ───────────────────────────────────────────


def test_a_fault_in_a_later_pass_does_not_cost_the_summary_of_the_earlier(caplog: pytest.LogCaptureFixture) -> None:
    def _faulty(_asking: Asking, _ten: Sequence[Row]) -> None:
        raise KeyError("bug")

    finder = _finder(_db(_recipe("a")), _pass("first", _settle_all), _pass("second", _faulty), clock=lambda: 0.0)
    with caplog.at_level(logging.INFO), pytest.raises(KeyError):
        finder.run(COOK, JOB, ["a"])
    assert [r.getMessage() for r in caplog.records] == [
        f"Job {JOB}: first: 1 to ask, 0 said yes to first, 0 suggested, 0 not reached, 0 failed, 0 s."]


def test_each_pass_has_its_own_recipes_and_its_own_summary(caplog: pytest.LogCaptureFixture) -> None:
    asked: Dict[str, List[str]] = {"first": [], "second": []}

    def _pass_over(name: str, to_ask: Callable[[Row], bool]) -> Pass:
        def _ask_ten(asking: Asking, ten: Sequence[Row]) -> None:
            asked[name] += [row["id"] for row in ten]
            asking.put(Settled(len(ten), yes=1))

        return Pass(name=name, step_yes=f"said yes to {name}", to_ask=to_ask, ask_ten=_ask_ten,
                    insert=lambda *_args: True)

    db = _db(_recipe("a"), _recipe("b"))
    finder = _finder(db, _pass_over("first", lambda _row: True), _pass_over("second", lambda row: row["id"] == "b"),
                     clock=lambda: 0.0)
    with caplog.at_level(logging.INFO):
        finder.run(COOK, None, ["a", "b"])
    assert asked == {"first": ["a", "b"], "second": ["b"]}
    assert [r.getMessage() for r in caplog.records] == [
        "Delivery: first: 2 to ask, 1 said yes to first, 0 suggested, 0 not reached, 0 failed, 0 s.",
        "Delivery: second: 1 to ask, 1 said yes to second, 0 suggested, 0 not reached, 0 failed, 0 s.",
    ]


def test_a_run_can_be_given_less_time_than_the_finder_has() -> None:
    left: List[float] = []

    def _ask_ten(asking: Asking, ten: Sequence[Row]) -> None:
        left.append(asking.left())
        asking.put(Settled(len(ten)))

    finder = _finder(_db(_recipe("a")), _pass("first", _ask_ten), clock=lambda: 0.0, seconds=60.0)
    finder.run(COOK, JOB, ["a"], seconds=7.0)
    finder.run(COOK, JOB, ["a"])
    assert left == [7.0, 60.0]
