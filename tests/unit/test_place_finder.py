"""The place references after an import: which lines are asked about, what is written, and what a failure costs.

The runner under it is in test_suggestion_run.py, the questions themselves in test_place_references.py.
"""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser.adapters.place_finder import PLACE_REFERENCES, insert_reference
from recipeparser.adapters.suggestion_finder import SuggestionFinder, untranslated
from recipeparser.adapters.suggestion_run import WORKER_NAME, Asking, Pass, Row
from recipeparser.adapters.variation_finder import VARIATIONS
from recipeparser.core.derived_id import derived_id
from recipeparser.decisions import DecisionsAPIError
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions

COOK = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
JOB = "33333333-3333-4333-8333-333333333333"

LINE = "The preceding risotto"
SAUCE = "1 cup of the sauce in the previous recipe"


def _recipe(rid: str, title: str, *lines: str, **changes: Any) -> Dict[str, Any]:
    return {
        "id": rid, "user_id": COOK, "title": title, "source_key": "book:rice",
        "ingredient_lines": list(lines or ("1 onion",)), "direction_steps": ["Cook it."], "notes": None,
        "created_at": "2026-12-28T10:00:00+00:00", "copied_from_recipe_id": None, **changes,
    }


def _db(*recipes: Dict[str, Any], pending: Sequence[str] = (), done: Sequence[str] = ()) -> FakeSupabase:
    originals = [{"id": rid, "user_id": COOK, "delivery": state}
                 for state, ids in (("pending", pending), ("done", done)) for rid in ids]
    db = FakeSupabase(list(recipes), originals)
    db.tables.update({"recipe_variations": [], "recipe_uses_suggested": [], "ai_usage": []})
    return db


def _book(*lines: str, **changes: Any) -> Tuple[Dict[str, Any], ...]:
    """A risotto, a sauce, and a ring "r" with these lines."""
    return _recipe("a", "Risotto"), _recipe("s", "Sauce"), _recipe("r", "Ring", *(lines or (LINE,)), **changes)


def _finder(db: Any, model: Any, *passes: Pass, **kwargs: Any) -> SuggestionFinder:
    return SuggestionFinder(
        passes=passes or (PLACE_REFERENCES,), service_client=lambda: db, decisions_client=lambda: model,
        ai_allowed=lambda _user: True, **kwargs,
    )


def _found(db: FakeSupabase) -> List[Tuple[str, str, str]]:
    return sorted((row["recipe_id"], row["line_text"], row["target_id"]) for row in db.tables["recipe_uses_suggested"])


def _summary(caplog: pytest.LogCaptureFixture, name: str = "place references") -> str:
    """What the pass's one summary says after its name, without the seconds."""
    messages = [r.getMessage() for r in caplog.records]
    (line,) = [m for m in messages if f"{name}: " in m and " to ask, " in m]
    return line.split(f"{name}: ", 1)[1].rsplit(", ", 1)[0]


def _let_threads_end() -> None:
    """Wait for what the run left under way, so that a request made too late is seen."""
    for thread in threading.enumerate():
        if thread.name.startswith(WORKER_NAME):
            thread.join(30)
            assert not thread.is_alive()


class _Model(VariationDecisions):
    """Tells *about_to_ask* the first question of each request before it answers."""

    def __init__(self, about_to_ask: Callable[[str], None], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._about_to_ask = about_to_ask

    def create(self, **kwargs: Any) -> Dict[str, Any]:
        self._about_to_ask(next(iter(kwargs["questions"].values()))["instructions"])
        return super().create(**kwargs)


# ── what it writes ───────────────────────────────────────────────────────────


def test_it_writes_one_row_for_the_line_with_the_derived_id() -> None:
    db = _db(*_book("  The preceding risotto ", "1 egg"))
    model = VariationDecisions(references={"Ring": {"  The preceding risotto ": "Risotto"}})
    _finder(db, model).run(COOK, JOB, ["a", "r"])
    # No created_at: the database's own default writes it.
    assert db.tables["recipe_uses_suggested"] == [{
        "id": derived_id(COOK, "r\n  The preceding risotto "), "user_id": COOK, "recipe_id": "r",
        "line_text": "  The preceding risotto ", "target_id": "a",
    }]


def test_two_lines_of_one_recipe_give_two_rows(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*_book(LINE, "1 egg", SAUCE))
    model = VariationDecisions(references={"Ring": {LINE: "Risotto", SAUCE: "Sauce"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["r"])
    assert _found(db) == [("r", SAUCE, "s"), ("r", LINE, "a")]
    assert _summary(caplog) == (
        "1 to ask, 1 judged to use another recipe, 2 suggested, 0 not reached, 0 failed")


def test_a_row_already_there_is_left_as_it_is() -> None:
    db = _db(*_book())
    there = {"id": derived_id(COOK, f"r\n{LINE}"), "user_id": COOK, "recipe_id": "r", "line_text": LINE,
             "target_id": "s", "created_at": "2026-12-01T00:00:00+00:00"}
    db.tables["recipe_uses_suggested"].append(dict(there))
    _finder(db, VariationDecisions(references={"Ring": {LINE: "Risotto"}})).run(COOK, JOB, ["r"])
    assert db.tables["recipe_uses_suggested"] == [there]


def test_insert_reference_says_whether_it_added_the_row() -> None:
    db = _db()
    assert insert_reference(db, COOK, "r", LINE, "a") is True
    assert insert_reference(db, COOK, "r", LINE, "s") is False
    assert insert_reference(db, COOK, "r", SAUCE, "s") is True
    assert _found(db) == [("r", SAUCE, "s"), ("r", LINE, "a")]


def test_a_suggestion_never_names_another_cooks_recipe() -> None:
    """The database does not check it, so nothing but the reading of the source holds it."""
    db = _db(_recipe("0", "Risotto", user_id=OTHER), _recipe("1", "Sauce", user_id=OTHER),
             _recipe("a", "Risotto"), _recipe("r", "Ring", LINE, SAUCE))
    model = VariationDecisions(references={"Ring": {LINE: "Risotto", SAUCE: "Sauce"}})
    _finder(db, model).run(COOK, JOB, ["r"])
    offered = [list(call["questions"]["q0"]["criteria"].values()) for call in model.calls[2:]]
    assert offered == [["[1 before] Risotto \u2014 1 onion", "None of these"]] * 2
    assert _found(db) == [("r", LINE, "a")]


# ── what it asks ─────────────────────────────────────────────────────────────


def test_a_recipe_with_no_such_line_is_asked_nothing_more(caplog: pytest.LogCaptureFixture) -> None:
    db, model = _db(*_book()), VariationDecisions()
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["a", "r"])
    assert model.asked == [("uses_judge", ["Risotto", "Ring"])]
    assert _summary(caplog) == (
        "2 to ask, 0 judged to use another recipe, 0 suggested, 0 not reached, 0 failed")


def test_where_no_line_means_a_result_no_recipe_is_asked_for() -> None:
    db, model = _db(*_book(LINE, "1 egg")), VariationDecisions(references={"Ring": {}})
    db.about_to_read = lambda _table, filters: pytest.fail("read") if "source_key" in filters else None
    _finder(db, model).run(COOK, JOB, ["r"])
    assert model.asked == [("uses_judge", ["Ring"]), ("uses_lines", [LINE, "1 egg"])]
    assert _found(db) == []


@pytest.mark.parametrize("target", ["Pilaf", None], ids=["not offered", "none"])
def test_a_line_that_means_nothing_offered_gets_no_row(target: Optional[str]) -> None:
    db, model = _db(*_book()), VariationDecisions(references={"Ring": {LINE: target}})
    _finder(db, model).run(COOK, JOB, ["r"])
    assert model.asked[-1] == ("uses_recipe", [LINE])
    assert _found(db) == []


def test_a_line_that_stands_twice_or_is_too_long_is_not_asked_about_again() -> None:
    db = _db(*_book(LINE, "x" * 2001, LINE))
    model = VariationDecisions(references={"Ring": {LINE: "Risotto"}})
    _finder(db, model).run(COOK, JOB, ["r"])
    assert model.asked[1:] == [("uses_lines", [LINE]), ("uses_recipe", [LINE])]


@pytest.mark.parametrize("changes", [
    {"source_key": None}, {"copied_from_recipe_id": "x"}, {"user_id": OTHER}, {"ingredient_lines": [" "]},
], ids=["no source", "received from another cook", "another cook's", "no ingredients"])
def test_a_recipe_the_finder_leaves_out_is_left_out_here_too(changes: Dict[str, Any]) -> None:
    db = _db(*_book(**changes))
    model = VariationDecisions(references={"Ring": {LINE: "Risotto"}})
    _finder(db, model).run(COOK, JOB, ["r", "s"])
    assert model.asked == [("uses_judge", ["Sauce"])]
    assert _found(db) == []


@pytest.mark.parametrize("questions,steps", [
    (VARIATIONS, ["variation", "variation_original"]),
    (PLACE_REFERENCES, ["uses_judge", "uses_lines", "uses_recipe"]),
], ids=["variations", "place references"])
def test_with_one_switch_on_only_that_passs_questions_are_asked(questions: Pass, steps: List[str]) -> None:
    db = _db(*_book(), pending=["s"])
    tables: List[str] = []
    db.about_to_read = lambda table, _filters: tables.append(table)
    model = VariationDecisions({"Ring": "Risotto"}, references={"Ring": {LINE: "Risotto"}})
    _finder(db, model, questions).run(COOK, JOB, ["r"])
    assert [step for step, _ in model.asked] == steps
    assert ("recipe_originals" in tables) is (questions is PLACE_REFERENCES)
    assert [(u["user_id"], u["action"], u["job_id"], u["step"]) for u in db.tables["ai_usage"]] == [
        (COOK, "variation", JOB, step) for step in steps]


# ── a recipe still to be translated ──────────────────────────────────────────


def test_a_recipe_still_to_be_translated_is_not_asked_about_but_the_variation_pass_asks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = _db(*_book(), pending=["r"], done=["s"])
    model = VariationDecisions(references={"Ring": {LINE: "Risotto"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model, VARIATIONS, PLACE_REFERENCES).run(COOK, JOB, ["a", "s", "r"])
    assert model.asked == [("variation", ["Risotto", "Ring", "Sauce"]), ("uses_judge", ["Risotto", "Sauce"])]
    assert _summary(caplog, "variations").startswith("3 to ask, ")
    assert _summary(caplog).startswith("2 to ask, ")


def test_untranslated_names_the_cooks_pending_recipes_among_those_given() -> None:
    db = _db(pending=["a", "b"], done=["c"])
    db.tables["recipe_originals"].append({"id": "d", "user_id": OTHER, "delivery": "pending"})
    assert untranslated(db, COOK, ["a", "c", "d", "e"]) == {"a"}


def test_recipes_whose_translation_cannot_be_read_are_not_asked_about_and_count_as_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ids = [f"r{n:03}" for n in range(150)]
    db = _db(*(_recipe(rid, f"Dish {rid}") for rid in ids))
    reads: List[int] = []

    def _read(table: str, filters: Mapping[str, Any]) -> None:
        if table == "recipe_originals":
            reads.append(len(filters["id"]))
            if len(reads) == 1:
                raise httpx.ReadTimeout("slow")

    db.about_to_read = _read
    model = VariationDecisions()
    with caplog.at_level(logging.INFO):
        _finder(db, model, VARIATIONS, PLACE_REFERENCES).run(COOK, JOB, ids)
    assert reads == [100, 50]
    asked = [title for step, titles in model.asked if step == "uses_judge" for title in titles]
    assert sorted(asked) == [f"Dish {rid}" for rid in ids[100:]]
    assert sum(map(len, model.judged)) == 150
    assert _summary(caplog, "variations") == (
        "150 to ask, 0 judged variations, 0 suggested, 0 not reached, 0 failed")
    assert _summary(caplog) == (
        "150 to ask, 0 judged to use another recipe, 0 suggested, 0 not reached, 100 failed")
    assert "ReadTimeout" in caplog.text


# ── failures: each recipe counts once ────────────────────────────────────────


def test_a_failed_first_question_costs_its_ten(caplog: pytest.LogCaptureFixture) -> None:
    db, model = _db(*_book()), VariationDecisions(errors=[DecisionsAPIError(500, "down")])
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["a", "r"])
    assert len(model.calls) == 1
    assert _summary(caplog) == (
        "2 to ask, 0 judged to use another recipe, 0 suggested, 0 not reached, 2 failed")


def test_a_failed_second_question_costs_its_recipe(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*_book(), _recipe("t", "Tart", SAUCE))
    model = VariationDecisions(
        references={"Ring": {LINE: "Risotto"}, "Tart": {SAUCE: "Sauce"}}, errors=[None, httpx.ReadTimeout("slow")])
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["r", "t"])
    assert _found(db) == [("t", SAUCE, "s")]
    assert _summary(caplog) == (
        "2 to ask, 1 judged to use another recipe, 1 suggested, 0 not reached, 1 failed")


def test_a_failed_third_question_costs_its_line_and_the_recipe_fails_once(caplog: pytest.LogCaptureFixture) -> None:
    more = ["The rice of the master recipe", "The broth above"]
    db = _db(*_book(LINE, *more, SAUCE))
    model = VariationDecisions(
        references={"Ring": {LINE: "Risotto", more[0]: "Risotto", more[1]: "Risotto", SAUCE: "Sauce"}},
        errors=[None, None, None, DecisionsAPIError(500, "down"), ValueError("not JSON")])
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["r"])
    assert _found(db) == [("r", SAUCE, "s"), ("r", LINE, "a")]
    assert _summary(caplog) == (
        "1 to ask, 0 judged to use another recipe, 2 suggested, 0 not reached, 1 failed")


def test_a_source_that_cannot_be_read_costs_its_recipe(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*_book(), _recipe("p", "Pastry", source_key="book:tarts"),
             _recipe("t", "Tart", SAUCE, source_key="book:tarts"))

    def _read(_table: str, filters: Mapping[str, Any]) -> None:
        if filters.get("source_key") == "book:rice":
            raise APIError({"message": "down", "code": "XX000"})

    db.about_to_read = _read
    model = VariationDecisions(references={"Ring": {LINE: "Risotto"}, "Tart": {SAUCE: "Pastry"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["r", "t"])
    assert _found(db) == [("t", SAUCE, "p")]
    assert _summary(caplog) == (
        "2 to ask, 1 judged to use another recipe, 1 suggested, 0 not reached, 1 failed")


def test_a_line_that_cannot_be_written_is_a_number_of_its_own(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*_book(LINE, SAUCE))

    def _refuse(_op: str, row: Mapping[str, Any]) -> None:
        if row.get("line_text") == LINE:
            raise APIError({"message": "Risotto is gone", "code": "23503"})

    db.about_to_write = _refuse
    model = VariationDecisions(references={"Ring": {LINE: "Risotto", SAUCE: "Sauce"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model).run(COOK, JOB, ["r"])
    assert _found(db) == [("r", SAUCE, "s")]
    assert _summary(caplog) == (
        "1 to ask, 1 judged to use another recipe, 1 suggested, 1 not written, 0 not reached, 0 failed")
    assert "the suggestion for recipe r was not written" in caplog.text and "23503" in caplog.text


# ── the time ─────────────────────────────────────────────────────────────────


def test_a_run_that_is_cut_short_loses_the_second_pass_not_the_first(caplog: pytest.LogCaptureFixture) -> None:
    ids = [f"r{n:02}" for n in range(25)]
    db = _db(_recipe("a", "Risotto"), *(_recipe(rid, f"Dish {rid}", LINE) for rid in ids))
    now = [0.0]

    def _slow(question: str) -> None:
        if question.startswith("Does an ingredient line"):
            now[0] = 61.0

    titles = [f"Dish {rid}" for rid in ids]
    model = _Model(_slow, originals=dict.fromkeys(titles, "Risotto"),
                   references={title: {LINE: "Risotto"} for title in titles})
    with caplog.at_level(logging.INFO):
        _finder(db, model, VARIATIONS, PLACE_REFERENCES, clock=lambda: now[0]).run(COOK, JOB, ids)
    _let_threads_end()
    assert "uses_judge" in [step for step, _ in model.asked]
    assert "uses_lines" not in [step for step, _ in model.asked]
    assert sorted(row["recipe_id"] for row in db.tables["recipe_variations"]) == ids
    assert _found(db) == []
    assert _summary(caplog, "variations") == (
        "25 to ask, 25 judged variations, 25 suggested, 0 not reached, 0 failed")
    assert _summary(caplog) == (
        "25 to ask, 0 judged to use another recipe, 0 suggested, 25 not reached, 0 failed")


def test_with_the_time_up_between_the_passes_the_second_asks_and_reads_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, now, late_reads = _db(*_book()), [0.0], []

    def _slow_write(_op: str, _row: Mapping[str, Any]) -> None:
        now[0] = 61.0

    db.about_to_write = _slow_write
    db.about_to_read = lambda table, _filters: late_reads.append(table) if now[0] else None
    model = VariationDecisions({"Ring": "Risotto"}, references={"Ring": {LINE: "Risotto"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model, VARIATIONS, PLACE_REFERENCES, clock=lambda: now[0]).run(COOK, JOB, ["a", "r"])
    assert [step for step, _ in model.asked] == ["variation", "variation_original"]
    assert late_reads == []
    assert _summary(caplog, "variations") == (
        "2 to ask, 1 judged variations, 1 suggested, 0 not reached, 0 failed")
    assert _summary(caplog) == (
        "2 to ask, 0 judged to use another recipe, 0 suggested, 2 not reached, 0 failed")


def test_after_a_pass_that_did_not_end_whole_nothing_is_read_though_the_clock_has_time(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """As when the wait for the first pass ends a few milliseconds early."""
    def _settle_nothing(_asking: Asking, _ten: Sequence[Row]) -> None:
        return

    db, tables = _db(*_book()), []
    db.about_to_read = lambda table, _filters: tables.append(table)
    first = Pass(name="first", step_yes="yes", to_ask=lambda _row: True, ask_ten=_settle_nothing,
                 insert=lambda *_args: True)
    model = VariationDecisions()
    with caplog.at_level(logging.INFO):
        _finder(db, model, first, PLACE_REFERENCES, clock=lambda: 0.0).run(COOK, JOB, ["r"])
    assert tables == ["recipes"] and model.calls == []
    assert _summary(caplog) == (
        "1 to ask, 0 judged to use another recipe, 0 suggested, 1 not reached, 0 failed")


def test_a_recipe_whose_time_ran_out_after_a_line_keeps_that_line_and_is_not_reached(
    caplog: pytest.LogCaptureFixture,
) -> None:
    db, now = _db(*_book(LINE, SAUCE, "The broth above")), [0.0]
    first_being_written, second_found = threading.Event(), threading.Event()

    def _write(_op: str, _row: Mapping[str, Any]) -> None:
        # Held until the second finding waits to be written: else the run could stop waiting before it came.
        first_being_written.set()
        assert second_found.wait(30)

    db.about_to_write = _write

    def _slow(question: str) -> None:
        if question.startswith("An ingredient line") and SAUCE in question.split("\nRecipe: ")[0]:
            assert first_being_written.wait(30)
            now[0] = 61.0

    def _clock() -> float:
        # The asking thread next looks at the time once it has handed over the second finding.
        if now[0] and threading.current_thread().name.startswith(WORKER_NAME):
            second_found.set()
        return now[0]

    model = _Model(_slow, references={"Ring": {LINE: "Risotto", SAUCE: "Sauce", "The broth above": "Sauce"}})
    with caplog.at_level(logging.INFO):
        _finder(db, model, clock=_clock).run(COOK, JOB, ["r"])
    _let_threads_end()
    assert _found(db) == [("r", LINE, "a")]
    assert model.asked[2:] == [("uses_recipe", [LINE]), ("uses_recipe", [SAUCE])]
    # The second line's answer came too late to be written; the third was not asked about.
    assert _summary(caplog) == (
        "1 to ask, 0 judged to use another recipe, 1 suggested, 1 not written, 1 not reached, 0 failed")


@pytest.mark.parametrize("seconds,expected", [(1000.0, 30.0), (7.0, 7.0)], ids=["its own bound", "the time left"])
def test_a_request_waits_no_longer_than_its_bound_and_the_time_left(seconds: float, expected: float) -> None:
    db, model = _db(*_book()), VariationDecisions(references={"Ring": {LINE: "Risotto"}})
    _finder(db, model, clock=lambda: 0.0, seconds=seconds).run(COOK, JOB, ["r"])
    assert [call["timeout"] for call in model.calls] == [expected] * 3


# ── the log ──────────────────────────────────────────────────────────────────


def test_no_title_or_line_reaches_the_log(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(*_book(LINE, SAUCE), _recipe("t", "Risotto Tart", LINE), _recipe("u", "Risotto Cakes", LINE))
    secret = "Risotto: The preceding risotto, 1 cup of the sauce"
    unread: List[int] = []

    def _read(table: str, _filters: Mapping[str, Any]) -> None:
        if table == "recipe_originals" and not unread:
            unread.append(1)
            raise APIError({"message": secret, "code": "XX000"})

    def _refuse(_op: str, _row: Mapping[str, Any]) -> None:
        raise APIError({"message": secret, "code": "23503"})

    db.about_to_read, db.about_to_write = _read, _refuse
    lines = {LINE: "Risotto", SAUCE: "Sauce"}
    model = VariationDecisions(
        references={"Ring": lines, "Risotto Tart": lines, "Risotto Cakes": lines},
        # The second run: the first question, then the ring's lines refused; its tart's recipe refused.
        errors=[None, DecisionsAPIError(400, secret), None, DecisionsAPIError(400, secret), None, None,
                DecisionsAPIError(400, secret)],
    )
    with caplog.at_level(logging.DEBUG):
        for _ in range(3):  # unread; a refusal of each later question and of a write; the first one refused
            _finder(db, model).run(COOK, JOB, ["r", "t", "u"])
    assert model.errors == []
    said = caplog.text
    assert all(code in said for code in ("XX000", "23503", "400"))
    assert not [word for word in ("isotto", "Ring", "auce", "preceding", "Tart", "Cakes") if word in said]
