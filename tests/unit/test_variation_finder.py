"""The variation finder after an import: which recipes it asks about, what it writes, and when it stops."""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser import config
from recipeparser.adapters import suggestion_run
from recipeparser.adapters.suggestion_finder import SuggestionFinder
from recipeparser.adapters.variation_finder import VARIATIONS, insert_suggestion
from recipeparser.core.derived_id import derived_id
from recipeparser.decisions import DecisionsAPIError
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions

COOK = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
JOB = "33333333-3333-4333-8333-333333333333"


def _recipe(rid: str, title: str, **changes: Any) -> Dict[str, Any]:
    return {
        "id": rid, "user_id": COOK, "title": title, "source_key": "book:stews",
        "ingredient_lines": ["1 onion"], "direction_steps": ["Cook it."], "notes": None,
        "created_at": "2026-12-28T10:00:00+00:00", "copied_from_recipe_id": None, **changes,
    }


def _db(*recipes: Dict[str, Any]) -> FakeSupabase:
    db = FakeSupabase(list(recipes), [])
    db.tables.update({"recipe_variations": [], "ai_usage": []})
    return db


def _finder(db: Any, model: Any, *, allowed: bool = True, **kwargs: Any) -> SuggestionFinder:
    return SuggestionFinder(
        passes=(VARIATIONS,), service_client=lambda: db, decisions_client=lambda: model,
        ai_allowed=lambda _user: allowed, **kwargs,
    )


def _pairs(db: FakeSupabase) -> List[tuple]:
    return sorted((row["recipe_id"], row["original_id"]) for row in db.tables["recipe_variations"])


def _summary(caplog: pytest.LogCaptureFixture) -> str:
    (line,) = [r.getMessage() for r in caplog.records if " to ask, " in r.getMessage()]
    return line


# ── what it writes ───────────────────────────────────────────────────────────


def test_it_writes_one_suggested_row_with_the_derived_id() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew"})).run(COOK, JOB, ["a", "b"])
    assert db.tables["recipe_variations"] == [
        {"id": derived_id(COOK, "b"), "user_id": COOK, "recipe_id": "b", "original_id": "a", "state": "suggested"}
    ]


def test_an_original_from_an_earlier_import_is_found_and_only_the_import_is_judged() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    _finder(db, model).run(COOK, JOB, ["b"])
    assert model.judged == [["Stew with Prunes"]]
    assert _pairs(db) == [("b", "a")]


def test_the_model_is_told_an_originals_place_in_the_whole_source() -> None:
    # A hundred recipes stand between the two, more than are offered.
    between = [_recipe(f"s{i:03}", "Soup", created_at=f"2026-12-28T10:{i // 60:02}:{i % 60:02}+00:00")
               for i in range(100)]
    db = _db(
        _recipe("a", "Lamb Stew", created_at="2026-12-28T09:00:00+00:00"), *between,
        _recipe("b", "Stew with Prunes", created_at="2026-12-28T11:00:00+00:00"),
    )
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    _finder(db, model).run(COOK, JOB, ["b"])
    [question] = model.calls[-1]["questions"].values()
    assert question["criteria"]["c0"].startswith("[101 before] Lamb Stew ")
    assert _pairs(db) == [("b", "a")]


@pytest.mark.parametrize("original", ["Beef Stew", None], ids=["not offered", "none"])
def test_a_variation_with_no_original_gets_no_row(original: Optional[str]) -> None:
    db = _db(
        _recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"),
        _recipe("c", "Beef Stew", source_key="book:other"), _recipe("d", "Beef Stew", user_id=OTHER),
    )
    model = VariationDecisions({"Stew with Prunes": original})
    _finder(db, model).run(COOK, JOB, ["b"])
    assert model.picked == ["Stew with Prunes"]
    assert _pairs(db) == []


@pytest.mark.parametrize("state", ["suggested", "linked", "none"])
def test_a_row_already_there_is_unchanged(state: str) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Veal Stew"))
    there = {"id": derived_id(COOK, "b"), "user_id": COOK, "recipe_id": "b", "original_id": "c", "state": state}
    db.tables["recipe_variations"].append(dict(there))
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew"})).run(COOK, JOB, ["b"])
    assert db.tables["recipe_variations"] == [there]


def test_insert_suggestion_says_whether_it_added_the_row() -> None:
    db = _db()
    assert insert_suggestion(db, COOK, "b", "a") is True
    assert insert_suggestion(db, COOK, "b", "c") is False
    assert _pairs(db) == [("b", "a")]


def test_an_insert_the_database_refuses_does_not_cost_the_next(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"))

    def _refuse_b(_op: str, row: Mapping[str, Any]) -> None:
        if row.get("recipe_id") == "b":
            raise APIError({"message": "Lamb Stew is gone", "code": "23503"})

    db.about_to_write = _refuse_b
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew", "Stew with Figs": "Lamb Stew"})
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["b", "c"])
    assert _pairs(db) == [("c", "a")]
    assert "2 to ask, 2 judged variations, 1 suggested, 0 not reached, 1 failed" in _summary(caplog)
    assert "23503" in caplog.text


# ── which recipes it asks about ──────────────────────────────────────────────


@pytest.mark.parametrize("changes", [
    {"source_key": None}, {"copied_from_recipe_id": "x"}, {"ingredient_lines": []}, {"ingredient_lines": [" "]},
    {"user_id": OTHER}, {"ingredient_lines": "[\"1 onion\"]"}, {"direction_steps": "[\"Cook it.\"]"},
    {"created_at": None},
], ids=["no source", "a copy", "no ingredients", "blank ingredients", "another cook's", "lines not a list",
        "steps not a list", "no import time"])
def test_a_recipe_it_may_not_or_cannot_ask_about_is_left_out(changes: Dict[str, Any]) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes", **changes), _recipe("c", "Veal Stew"))
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    _finder(db, model).run(COOK, JOB, ["b", "c"])
    assert model.judged == [["Veal Stew"]]
    assert _pairs(db) == []


@pytest.mark.parametrize("changes", [{"ingredient_lines": "x"}, {"created_at": None}],
                         ids=["lines not a list", "no import time"])
def test_an_unusable_recipe_of_the_same_source_is_not_offered_and_costs_nothing(changes: Dict[str, Any]) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Veal", **changes))
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew"})).run(COOK, JOB, ["b"])
    assert _pairs(db) == [("b", "a")]


def test_nothing_is_asked_where_ai_is_not_allowed() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    _finder(db, model, allowed=False).run(COOK, JOB, ["a", "b"])
    assert model.calls == [] and _pairs(db) == []


@pytest.mark.parametrize("missing", ["database", "model"])
def test_without_a_database_or_a_model_it_ends_and_says_so(caplog: pytest.LogCaptureFixture, missing: str) -> None:
    db, model = _db(_recipe("b", "Stew with Prunes")), VariationDecisions()
    with caplog.at_level(logging.WARNING):
        _finder(None if missing == "database" else db, None if missing == "model" else model).run(COOK, JOB, ["b"])
    assert model.calls == []
    assert JOB in caplog.text


# ── reading ──────────────────────────────────────────────────────────────────


def test_the_original_is_found_on_the_third_page() -> None:
    db = _db(*(_recipe(f"a{n}", f"Dish {n}") for n in range(4)), _recipe("b", "Lamb Stew"),
             _recipe("c", "Stew with Prunes"))
    db.max_rows = 2
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew"})).run(COOK, JOB, ["c"])
    assert _pairs(db) == [("c", "b")]


def test_the_imported_recipes_are_read_a_hundred_at_a_time_and_a_failed_read_costs_only_its_hundred(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ids = [f"r{n:03}" for n in range(250)]
    db = _db(*(_recipe(rid, f"Dish {rid}") for rid in ids))
    asked: List[int] = []

    def _read(table: str, filters: Mapping[str, Any]) -> None:
        if table == "recipes" and "id" in filters:
            asked.append(len(filters["id"]))
            if len(asked) == 2:
                raise httpx.ReadTimeout("slow")

    db.about_to_read = _read
    model = VariationDecisions()
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ids)
    assert asked == [100, 100, 50]
    assert sum(map(len, model.judged)) == 150
    assert "150 to ask, 0 judged variations, 0 suggested, 0 not reached, 100 failed" in _summary(caplog)


def test_a_source_that_cannot_be_read_costs_only_its_own_variations() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"),
             _recipe("c", "Plain Cake", source_key="book:cakes"), _recipe("d", "Fig Cake", source_key="book:cakes"))

    def _read(_table: str, filters: Mapping[str, Any]) -> None:
        if filters.get("source_key") == "book:stews":
            raise APIError({"message": "down", "code": "XX000"})

    db.about_to_read = _read
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew", "Fig Cake": "Plain Cake"})).run(
        COOK, JOB, ["b", "d"])
    assert _pairs(db) == [("d", "c")]


def test_a_source_is_read_once_for_all_its_variations() -> None:
    db = _db(_recipe("a", "Lamb Stew"), *(_recipe(f"b{n:02}", f"Stew {n}") for n in range(25)))
    reads: List[int] = []
    db.about_to_read = lambda _table, filters: reads.append(1) if "source_key" in filters else None
    ids = [f"b{n:02}" for n in range(25)]
    _finder(db, VariationDecisions({f"Stew {n}": "Lamb Stew" for n in range(25)})).run(COOK, JOB, ids)
    assert len(_pairs(db)) == 25
    assert len(reads) == 2  # the page, and the empty one that ends it


def test_a_source_that_could_not_be_read_is_not_read_again(caplog: pytest.LogCaptureFixture) -> None:
    """Three tens in three threads need it: those that wait for the first read fail with it."""
    ids = [f"b{n:02}" for n in range(25)]
    db = _db(_recipe("a", "Lamb Stew"), *(_recipe(rid, f"Stew {rid}") for rid in ids))
    reads: List[int] = []

    def _read(_table: str, filters: Mapping[str, Any]) -> None:
        if "source_key" in filters:
            reads.append(1)
            raise httpx.ReadTimeout("slow")

    db.about_to_read = _read
    model = VariationDecisions({f"Stew {rid}": "Lamb Stew" for rid in ids})
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ids)
    assert len(reads) == 1
    assert model.picked == [] and _pairs(db) == []
    assert "25 to ask, 25 judged variations, 0 suggested, 0 not reached, 25 failed" in _summary(caplog)
    assert caplog.text.count("ReadTimeout") == 25


def test_a_slow_read_of_one_source_does_not_hold_another() -> None:
    db = _db(_recipe("a", "Lamb Stew"), *(_recipe(f"b{n}", f"Stew {n}") for n in range(10)),
             _recipe("c", "Plain Cake", source_key="book:cakes"), _recipe("d", "Fig Cake", source_key="book:cakes"))
    cakes_done = threading.Event()
    waited: List[bool] = []

    def _read(_table: str, filters: Mapping[str, Any]) -> None:
        if filters.get("source_key") == "book:stews" and not waited:
            waited.append(cakes_done.wait(5))

    def _write(_op: str, row: Mapping[str, Any]) -> None:
        if row.get("recipe_id") == "d":
            cakes_done.set()

    db.about_to_read, db.about_to_write = _read, _write
    # The cake is in the second ten, so another thread asks about it.
    _finder(db, VariationDecisions({**{f"Stew {n}": "Lamb Stew" for n in range(10)}, "Fig Cake": "Plain Cake"})).run(
        COOK, JOB, [*(f"b{n}" for n in range(10)), "d"])
    assert waited == [True]
    assert ("d", "c") in _pairs(db) and len(_pairs(db)) == 11


# ── failures ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("error", [
    DecisionsAPIError(429, "Dish r00 is too much"), httpx.ReadTimeout("slow"), ValueError("not JSON"),
], ids=["refused", "timeout", "not JSON"])
def test_a_failed_batch_costs_its_ten_and_is_not_asked_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception,
) -> None:
    monkeypatch.setattr(suggestion_run, "VARIATIONS_WORKERS", 1)  # so the first ten are the first call
    ids = [f"r{n:02}" for n in range(15)]
    db = _db(_recipe("a", "Lamb Stew"), *(_recipe(rid, f"Dish {rid}") for rid in ids))
    model = VariationDecisions({f"Dish {rid}": "Lamb Stew" for rid in ids}, errors=[error])
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ids)
    assert [rid for rid, _ in _pairs(db)] == ids[10:]
    assert len(model.calls) == 7  # the ten once, the five once, and an original for each of the five
    assert "15 to ask, 5 judged variations, 5 suggested, 0 not reached, 10 failed" in _summary(caplog)


def test_a_failed_question_for_the_original_costs_only_that_recipe() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"))
    model = VariationDecisions(
        {"Stew with Prunes": "Lamb Stew", "Stew with Figs": "Lamb Stew"},
        errors=[None, DecisionsAPIError(500, "down")],
    )
    _finder(db, model).run(COOK, JOB, ["b", "c"])
    assert _pairs(db) == [("c", "a")]
    assert len(model.calls) == 3


def test_an_unforeseen_error_is_not_swallowed() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    with pytest.raises(KeyError):
        _finder(db, VariationDecisions(errors=[KeyError("bug")])).run(COOK, JOB, ["b"])


# ── the time ─────────────────────────────────────────────────────────────────


class _Blocked(VariationDecisions):
    """Answers as its parent does, but the calls *blocks* picks wait until ``release`` is set."""

    def __init__(self, originals: Mapping[str, str], blocks: Callable[[Mapping[str, Any]], bool]) -> None:
        super().__init__(originals)
        self.blocks, self.release = blocks, threading.Event()

    def create(self, **kwargs: Any) -> Dict[str, Any]:
        if self.blocks(kwargs["questions"]):
            assert self.release.wait(30)
        return super().create(**kwargs)

    def let_go(self) -> None:
        """Release every blocked call and wait for the finder's threads to end."""
        self.release.set()
        for thread in threading.enumerate():
            if thread.name.startswith(suggestion_run.WORKER_NAME):
                thread.join(30)
                assert not thread.is_alive()


def _asks_whether(questions: Mapping[str, Any]) -> bool:
    return set(questions["q0"]["criteria"]) == {"yes", "no"}


@pytest.mark.parametrize("blocked_at", ["whether", "which"])
def test_a_blocked_model_does_not_hold_the_import_and_its_late_answer_is_not_written(
    caplog: pytest.LogCaptureFixture, blocked_at: str,
) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    model = _Blocked({"Stew with Prunes": "Lamb Stew"}, lambda q: _asks_whether(q) is (blocked_at == "whether"))
    sources_read: List[str] = []
    db.about_to_read = lambda _table, f: sources_read.append(f["source_key"]) if "source_key" in f else None
    started = time.monotonic()
    with caplog.at_level(logging.INFO):
        # "whether" has the brief's 0.05 s; "which" needs time to be reached first.
        _finder(db, model, seconds=0.05 if blocked_at == "whether" else 1.0).run(COOK, JOB, ["b"])
    assert time.monotonic() - started < 10
    assert not model.release.is_set()
    judged = 0 if blocked_at == "whether" else 1
    assert f"1 to ask, {judged} judged variations, 0 suggested, 1 not reached, 0 failed" in _summary(caplog)
    assert len(db.tables["ai_usage"]) == judged
    model.let_go()
    assert _pairs(db) == []
    # Nor was its source read, only to drop the answer.
    assert bool(sources_read) is (blocked_at == "which")
    # The late request was billed, so it is recorded, once, as the job's.
    steps = ["variation"] if blocked_at == "whether" else ["variation", "variation_original"]
    assert [(u["user_id"], u["action"], u["job_id"], u["step"]) for u in db.tables["ai_usage"]] == [
        (COOK, "variation", JOB, step) for step in steps
    ]
    # Released after the time, "whether" was answered yes, and the second question was still not asked.
    assert model.picked == ([] if blocked_at == "whether" else ["Stew with Prunes"])


def test_the_rows_written_before_the_time_ran_out_stand() -> None:
    ids = [f"r{n:02}" for n in range(20)]
    db = _db(_recipe("a", "Lamb Stew"), *(_recipe(rid, f"Dish {rid}") for rid in ids))
    model = _Blocked({f"Dish {rid}": "Lamb Stew" for rid in ids}, lambda q: "Dish r10" in q["q0"]["instructions"])
    _finder(db, model, seconds=1.0).run(COOK, JOB, ids)
    assert [rid for rid, _ in _pairs(db)] == ids[:10]
    model.let_go()
    assert [rid for rid, _ in _pairs(db)] == ids[:10]


def test_an_original_found_before_a_slow_question_of_the_same_ten_is_written(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"),
             _recipe("d", "Veal Stew"))
    model = _Blocked(
        {"Stew with Prunes": "Lamb Stew", "Stew with Figs": "Lamb Stew"},
        lambda q: not _asks_whether(q) and "Stew with Figs" in q["q0"]["instructions"],
    )
    with caplog.at_level(logging.INFO):
        _finder(db, model, seconds=1.0).run(COOK, JOB, ["b", "c", "d"])
    assert _pairs(db) == [("b", "a")]
    assert "3 to ask, 2 judged variations, 1 suggested, 1 not reached, 0 failed" in _summary(caplog)
    model.let_go()
    assert _pairs(db) == [("b", "a")]


def test_nothing_is_asked_or_written_once_the_time_is_up(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    now = [0.0]

    def _slow_read(_table: str, _filters: Mapping[str, Any]) -> None:
        now[0] = 61.0

    db.about_to_read = _slow_read
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    with caplog.at_level(logging.INFO):
        _finder(db, model, clock=lambda: now[0]).run(COOK, JOB, ["b"])
    assert model.calls == [] and _pairs(db) == []
    assert "1 not reached" in _summary(caplog)


def test_no_further_read_is_begun_once_the_time_is_up(caplog: pytest.LogCaptureFixture) -> None:
    ids = [f"r{n:03}" for n in range(250)]
    db = _db(*(_recipe(rid, f"Dish {rid}") for rid in ids))
    now, reads = [0.0], []

    def _slow_read(_table: str, _filters: Mapping[str, Any]) -> None:
        now[0] = 61.0
        reads.append(1)

    db.about_to_read = _slow_read
    with caplog.at_level(logging.INFO):
        _finder(db, VariationDecisions(), clock=lambda: now[0]).run(COOK, JOB, ids)
    assert len(reads) == 1
    assert "100 to ask, 0 judged variations, 0 suggested, 250 not reached, 0 failed" in _summary(caplog)


def test_no_further_page_of_a_source_is_read_once_the_time_is_up(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*(_recipe(f"a{n}", f"Dish {n}") for n in range(9)), _recipe("b", "Stew with Prunes"))
    db.max_rows = 2
    now, pages = [0.0], []

    def _slow_page(_table: str, filters: Mapping[str, Any]) -> None:
        if "source_key" in filters:
            now[0] += 31.0
            pages.append(1)

    db.about_to_read = _slow_page
    model = VariationDecisions({"Stew with Prunes": "Dish 0"})
    with caplog.at_level(logging.INFO):
        _finder(db, model, clock=lambda: now[0]).run(COOK, JOB, ["b"])
    assert len(pages) == 2
    assert model.picked == [] and _pairs(db) == []
    assert "1 to ask, 1 judged variations, 0 suggested, 1 not reached, 0 failed" in _summary(caplog)


def test_a_thread_that_waited_past_the_time_for_a_source_does_not_read_it() -> None:
    db = _db(_recipe("a", "Lamb Stew"))
    db.about_to_read = lambda _table, _filters: pytest.fail("read")
    left = [1.0]

    class _HeldUntilTheTimeIsUp:
        def __enter__(self) -> None:
            left[0] = 0.0

        def __exit__(self, *_exc: object) -> None:
            pass

    same_source = suggestion_run.SameSource(lambda: db, COOK, lambda: left[0])
    same_source._locks["book:stews"] = _HeldUntilTheTimeIsUp()  # type: ignore[assignment]
    assert same_source.of("book:stews") is None


def test_no_further_row_is_written_once_the_time_is_up(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"))
    now = [0.0]

    def _slow_write(_op: str, _row: Mapping[str, Any]) -> None:
        now[0] = 61.0

    db.about_to_write = _slow_write
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew", "Stew with Figs": "Lamb Stew"})
    with caplog.at_level(logging.INFO):
        _finder(db, model, clock=lambda: now[0]).run(COOK, JOB, ["b", "c"])
    assert _pairs(db) == [("b", "a")]
    assert "2 to ask, 2 judged variations, 1 suggested, 1 not reached, 0 failed" in _summary(caplog)


@pytest.mark.parametrize("seconds,expected", [
    (1000.0, config.VARIATIONS_TIMEOUT_SECS), (7.0, 7.0),
], ids=["its own bound", "the time left"])
def test_a_request_waits_no_longer_than_its_bound_and_the_time_left(seconds: float, expected: float) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    model = VariationDecisions({"Stew with Prunes": "Lamb Stew"})
    _finder(db, model, clock=lambda: 0.0, seconds=seconds).run(COOK, JOB, ["b"])
    assert [call["timeout"] for call in model.calls] == [expected, expected]


# ── the books ────────────────────────────────────────────────────────────────


def test_each_request_is_recorded_as_the_jobs_variation_usage() -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
    _finder(db, VariationDecisions({"Stew with Prunes": "Lamb Stew"})).run(COOK, JOB, ["b"])
    assert [(u["user_id"], u["action"], u["job_id"], u["step"]) for u in db.tables["ai_usage"]] == [
        (COOK, "variation", JOB, "variation"), (COOK, "variation", JOB, "variation_original"),
    ]


def test_no_title_or_line_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"),
             _recipe("d", "Stew Unread", ingredient_lines="1 onion"))
    db.about_to_write = _refusing("Lamb Stew: 1 onion")
    model = VariationDecisions(
        {"Stew with Prunes": "Lamb Stew", "Stew with Figs": "Lamb Stew"},
        errors=[None, DecisionsAPIError(400, "Stew with Prunes: 1 onion")],
    )
    with caplog.at_level(logging.DEBUG):
        _finder(db, model).run(COOK, JOB, ["b", "c", "d"])
    assert "2 failed" in _summary(caplog)
    assert "Stew" not in caplog.text and "onion" not in caplog.text


def _refusing(message: str) -> Callable[[str, Mapping[str, Any]], None]:
    def _refuse(_op: str, _row: Mapping[str, Any]) -> None:
        raise APIError({"message": message, "code": "23503"})

    return _refuse
