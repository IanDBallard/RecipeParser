"""The pass over existing libraries for variations (scripts/find_variations.py), with no model or network.

The runs go through ``main`` against the Supabase double and a stand-in for the Decisions client that
answers the finder's real questions, so what is asserted is the rows and files left behind.
"""
from __future__ import annotations

import copy
import json
import logging
import os
from typing import Any, Callable, Dict, List, Tuple

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser.core.derived_id import derived_id
from recipeparser.decisions import DecisionsAPIError
from scripts import find_variations, results_file, suggestion_pass
from scripts.results_file import fold, write_csv
from scripts.suggestion_rules import Answer, Live, decide, decide_undo
from scripts.variation_plan import PLAN_COLUMNS, PlanLine, Record, parse_record, read_plan
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions


def read_results(path: str, command: str) -> List[Record]:
    return results_file.read_results(path, parse_record, command)


class Killed(BaseException):
    """The process dying: not an Exception, so no handler in the script may survive it."""


def _recipe(rid: str, title: str = "", user: str = "u1", **over: Any) -> Dict[str, Any]:
    return {"id": rid, "user_id": user, "title": title or f"T {rid}", "source_key": "book:stews",
            "ingredient_lines": ["1 onion"], "direction_steps": ["Cook it."], "notes": None,
            "created_at": "2026-12-28T10:00:00+00:00", "copied_from_recipe_id": None, **over}


def _row(rid: str, original: str = "a", state: str = "suggested", user: str = "u1") -> Dict[str, Any]:
    return {"id": derived_id(user, rid), "user_id": user, "recipe_id": rid, "original_id": original, "state": state}


def _line(rid: str = "b", original: str = "a", user: str = "u1") -> PlanLine:
    return PlanLine(user, rid, f"T {rid}", original, f"T {original}", "0.9", "0.8")


def _header(command: str = "apply") -> str:
    return json.dumps({"command": command}) + "\n"


def _json_line(rid: str = "b", state: str = "done", original: str = "a", user: str = "u1") -> str:
    return json.dumps({"recipe_id": rid, "user_id": user, "state": state, "original_id": original}) + "\n"


class World:
    """One database, one model and one folder, and the commands run against them."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.tmp, self.db, self.model = tmp_path, FakeSupabase([], []), VariationDecisions()
        self.db.tables.update(recipe_variations=[], ai_settings=[{"id": True, "paused": False}], ai_allowance=[])
        self.pauses: List[float] = []
        self._patch = monkeypatch
        monkeypatch.setattr(suggestion_pass, "sleep", self.pauses.append)
        monkeypatch.setattr(suggestion_pass, "supabase_client", lambda: self.db)
        monkeypatch.setattr(suggestion_pass, "DecisionsClient", lambda key: self.model)
        monkeypatch.setattr(suggestion_pass, "VARIATIONS_WORKERS", 1)  # so the calls come in order
        monkeypatch.setenv("GOOGLE_API_KEY", "test")

    def path(self, name: str) -> str:
        return str(self.tmp / name)

    def add(self, *recipes: Dict[str, Any]) -> None:
        self.db.tables["recipes"].extend(recipes)

    def pause(self, *exempt: str) -> None:
        """Pause AI for every account but the ``exempt``. The double sorts by an id, which the real table lacks."""
        self.db.tables["ai_settings"][0]["paused"] = True
        self.db.tables["ai_allowance"] = [
            {"id": user, "user_id": user, "recipe_cap": 2000, "exempt": user in exempt, "allowance_left": None}
            for user in ("u1", "u2", "u3")]

    def answers(self) -> Dict[str, Tuple[str, str]]:
        return {r["recipe_id"]: (r["original_id"], r["state"]) for r in self.db.tables["recipe_variations"]}

    def answer(self, rid: str, original: str, state: str) -> None:
        """The app's own write: the whole row again, as another object."""
        self.forget(rid)
        self.db.tables["recipe_variations"].append(_row(rid, original, state))

    def forget(self, rid: str) -> None:
        rows = self.db.tables["recipe_variations"]
        rows[:] = [r for r in rows if r["recipe_id"] != rid]

    def delete_recipe(self, rid: str) -> None:
        """With the rows that go with it, as the database's cascades do."""
        recipes, rows = self.db.tables["recipes"], self.db.tables["recipe_variations"]
        recipes[:] = [r for r in recipes if r["id"] != rid]
        rows[:] = [r for r in rows if rid not in (r["recipe_id"], r["original_id"])]

    def while_writing(self, rid: str, change: Callable[[], None]) -> None:
        """Have ``change`` happen once, just before the first write to ``rid`` lands."""
        def hook(op: str, row: Dict[str, Any]) -> None:
            if row["recipe_id"] == rid:
                self.db.about_to_write = lambda op, row: None
                change()

        self.db.about_to_write = hook

    def killed(self, command: Callable[[], int], at: str) -> None:
        """Run ``command`` and kill it "before the write" of its first row, or "after the write", before its record."""
        with self._patch.context() as patch, pytest.raises(Killed):
            if at == "before the write":
                def die(op, row):
                    raise Killed
                patch.setattr(self.db, "about_to_write", die)
            else:
                record = results_file.Results.record

                def die_at_done(results, entry):
                    if entry.state == "done":
                        raise Killed
                    record(results, entry)
                patch.setattr(results_file.Results, "record", die_at_done)
            command()

    def run(self, command: str, *args: str, who: Tuple[str, ...] = ("--all-users",)) -> int:
        return find_variations.main([*who, command, *args])

    def plan(self, out: str = "plan.csv", **kw: Any) -> int:
        return self.run("plan", "--out", self.path(out), **kw)

    def _new(self, name: str) -> Tuple[str, ...]:
        return () if (self.tmp / name).exists() else ("--new",)

    def apply(self, plan: str = "plan.csv", results: str = "results.jsonl", **kw: Any) -> int:
        return self.run("apply", "--plan", self.path(plan), "--results", self.path(results), *self._new(results), **kw)

    def undo(self, results: str = "results.jsonl", out: str = "undo.jsonl", **kw: Any) -> int:
        return self.run("undo", "--results", self.path(results), "--out", self.path(out), *self._new(out), **kw)

    def pairs(self, name: str = "plan.csv") -> List[Tuple[str, str]]:
        return [(line.recipe_id, line.original_id) for line in read_plan(self.path(name))]

    def states(self, name: str = "results.jsonl") -> Dict[str, str]:
        command = "undo" if name.startswith("undo") else "apply"
        return {rid: rec.state for rid, rec in fold(read_results(self.path(name), command)).items()}

    def write_plan(self, *lines: PlanLine) -> None:
        write_csv(self.path("plan.csv"), PLAN_COLUMNS, [line.row() for line in lines])

    def write_results(self, *lines: str, name: str = "results.jsonl") -> None:
        command = "undo" if name.startswith("undo") else "apply"
        (self.tmp / name).write_bytes((_header(command) + "".join(lines)).encode("utf-8"))

    def ready(self, *rids: str) -> None:
        """An original ``a``, variations of it, and the plan that says so."""
        self.add(_recipe("a"), *(_recipe(rid) for rid in rids))
        self.write_plan(*(_line(rid) for rid in rids))

    def applied(self, *rids: str) -> None:
        self.ready(*rids)
        assert self.apply() == 0


@pytest.fixture
def w(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


@pytest.mark.parametrize(("answer", "apply", "resumed", "undo", "undo_resumed"), [
    (None, "write", "write", "skipped", "done"),
    (("a", "suggested"), "skipped", "done", "write", "write"),
    (("c", "suggested"), "skipped", "skipped", "skipped", "skipped"),
    (("a", "linked"), "skipped", "skipped", "skipped", "skipped"),
    (("a", "none"), "skipped", "skipped", "skipped", "skipped"),
])
def test_the_rules(answer, apply, resumed, undo, undo_resumed):
    live = Live(True, Answer(*answer) if answer else None)
    assert [rule("a", live, begun=begun) for rule in (decide, decide_undo) for begun in (False, True)] == [
        apply, resumed, undo, undo_resumed]
    gone = live._replace(both_there=False)
    assert {rule("a", gone, begun=begun) for rule in (decide, decide_undo) for begun in (False, True)} == {"gone"}


class TestPlan:
    def test_plan_writes_a_line_for_each_variation_with_an_original_and_no_data(self, w):
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew", "Stew with Figs": None}
        before = copy.deepcopy(w.db.tables)
        w.db.about_to_write = lambda op, row: pytest.fail("wrote to the database")
        assert w.plan() == 0
        assert w.db.tables == before and w.db.writes == [] and w.db.rpcs == []
        assert read_plan(w.path("plan.csv")) == [
            PlanLine("u1", "b", "Stew with Prunes", "a", "Lamb Stew", "0.9", "0.9")]
        assert (w.tmp / "plan.csv").read_text(encoding="utf-8").splitlines()[0] == (
            "user_id,recipe_id,title,original_id,original_title,p_variation,p_original")

    def test_it_prints_counts_and_never_a_title(self, w, caplog):
        caplog.set_level(logging.DEBUG)
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Stew with Figs"),
              _recipe("d", "Stew Unread", ingredient_lines="1 onion"), _recipe("e", "Stew Unsourced", source_key=None),
              _recipe("f", "Lamb Stew", "u2"), _recipe("g", "Stew with Prunes", "u2"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew", "Stew with Figs": None}
        assert w.plan() == 1  # d
        assert "account u1: 3 asked, 2 variations, 1 with an original, 1 without, 1 left out, 1 failed" in caplog.text
        assert "account u2: 2 asked, 1 variations, 1 with an original, 0 without, 0 left out, 0 failed" in caplog.text
        assert "2 lines; 5 asked, 3 variations" in caplog.text
        assert "Stew" not in caplog.text and "onion" not in caplog.text

    @pytest.mark.parametrize("state", ["suggested", "linked", "none"])
    def test_a_recipe_with_an_answer_is_not_asked_about(self, w, state):
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        w.answer("b", "a", state)
        assert w.plan() == 0
        assert w.model.judged == [["Lamb Stew"]] and w.pairs() == []

    @pytest.mark.parametrize("changes", [
        {"source_key": None}, {"copied_from_recipe_id": "x"}, {"ingredient_lines": []}, {"ingredient_lines": [" "]},
    ], ids=["no source", "a copy", "no ingredients", "blank ingredients"])
    def test_what_the_finder_does_not_ask_about_is_left_out(self, w, changes):
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes", **changes))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        assert w.plan() == 0
        assert w.model.judged == [["Lamb Stew"]] and w.pairs() == []

    @pytest.mark.parametrize("changes", [
        {"ingredient_lines": '["a private line"]'}, {"direction_steps": '["a private line"]'}, {"created_at": None}])
    def test_a_recipe_that_cannot_be_read_is_listed_and_costs_no_other(self, w, caplog, changes):
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("bad", **changes))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        assert w.plan() == 1
        assert w.pairs() == [("b", "a")]
        assert "bad" in caplog.text and "private" not in caplog.text

    def test_the_original_is_of_the_same_cook_and_source(self, w):
        w.add(_recipe("x", "Lamb Stew", "u2"), _recipe("y", "Lamb Stew", source_key="book:other"),
              _recipe("b", "Stew with Prunes"), _recipe("c", "Veal Stew"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        assert w.plan() == 0
        assert w.model.picked == ["Stew with Prunes"] and w.pairs() == []

    def test_a_received_copy_can_be_the_original(self, w):
        w.add(_recipe("a", "Lamb Stew", copied_from_recipe_id="x"), _recipe("b", "Stew with Prunes"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        assert w.plan() == 0 and w.pairs() == [("b", "a")]

    def test_user_id_plans_one_account_and_an_unknown_one_is_refused(self, w):
        w.add(*(_recipe(rid, title, user) for user in ("u1", "u2")
                for rid, title in ((f"a{user}", "Lamb Stew"), (f"b{user}", "Stew with Prunes"))))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        assert w.plan(who=("--user-id", "u2")) == 0
        assert w.pairs() == [("bu2", "au2")]
        with pytest.raises(SystemExit, match="u9"):
            w.plan(out="other.csv", who=("--user-id", "u9"))

    def test_an_account_that_cannot_be_read_is_listed_and_the_others_are_kept(self, w, caplog):
        w.add(*(_recipe(rid, title, user) for user in ("u1", "u2", "u3")
                for rid, title in ((f"a{user}", "Lamb Stew"), (f"b{user}", "Stew with Prunes"))))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}

        def fail(table, filters):
            if filters.get("user_id") == "u2":
                raise APIError({"message": "Lamb Stew", "code": "57014"})

        w.db.about_to_read = fail
        assert w.plan() == 1
        assert w.pairs() == [("bu1", "au1"), ("bu3", "au3")]
        assert "u2" in caplog.text and "57014" in caplog.text and "Stew" not in caplog.text

    def test_what_was_planned_is_on_disk_when_a_later_account_kills_the_run(self, w):
        w.add(_recipe("a", "Lamb Stew"), _recipe("b", "Stew with Prunes"), _recipe("c", "Veal", "u2"))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        w.model.errors = [None, None, Killed()]
        with pytest.raises(Killed):
            w.plan()
        assert w.pairs() == [("b", "a")]


    def _in_use(self, w, monkeypatch, *times: int) -> None:
        """The plan is open in another program at these of its writes, counted from 1."""
        moves, replace = [], os.replace

        def move(source, target):
            moves.append(target)
            if len(moves) in times:
                raise PermissionError(13, "in use")
            replace(source, target)

        monkeypatch.setattr(os, "replace", move)

    def _two_accounts(self, w) -> None:
        w.add(*(_recipe(rid, title, user) for user in ("u1", "u2")
                for rid, title in ((f"a{user}", "Lamb Stew"), (f"b{user}", "Stew with Prunes"))))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}

    def test_a_plan_open_in_another_program_after_an_account_does_not_end_the_run(self, w, monkeypatch, caplog):
        self._two_accounts(w)
        self._in_use(w, monkeypatch, 1, 2)
        assert w.plan() == 0
        assert w.pairs() == [("bu1", "au1"), ("bu2", "au2")]
        assert caplog.text.count("another program") == 2 and "Stew" not in caplog.text

    def test_a_plan_still_open_at_the_end_is_whole_in_its_part_file(self, w, monkeypatch):
        self._two_accounts(w)
        self._in_use(w, monkeypatch, 2, 3)
        with pytest.raises(SystemExit, match=r"plan\.csv\.part"):
            w.plan()
        assert w.pairs() == [("bu1", "au1")]
        assert w.pairs("plan.csv.part") == [("bu1", "au1"), ("bu2", "au2")]


class TestAiIsOff:
    def _accounts(self, w) -> List[str]:
        """Three accounts with a variation each; returns the accounts whose recipes are read, as they are."""
        w.add(*(_recipe(rid, title, user) for user in ("u1", "u2", "u3")
                for rid, title in ((f"a{user}", "Lamb Stew"), (f"b{user}", "Stew with Prunes"))))
        w.model.originals = {"Stew with Prunes": "Lamb Stew"}
        read: List[str] = []

        def note(table, filters):
            if table in ("recipes", "recipe_variations") and "user_id" in filters:
                read.append(filters["user_id"])

        w.db.about_to_read = note
        return read

    def test_only_an_exempt_account_is_read_and_asked_about_while_ai_is_paused(self, w, caplog):
        caplog.set_level(logging.INFO)
        read = self._accounts(w)
        w.pause("u2")
        assert w.plan() == 0
        assert w.pairs() == [("bu2", "au2")] and set(read) == {"u2"} and len(w.model.calls) == 2
        assert "account u1: AI is off" in caplog.text and "account u3: AI is off" in caplog.text
        closing = caplog.records[-1].getMessage()
        assert "1 lines; 2 asked" in closing and "0 failed" in closing
        assert "2 accounts left out, AI is off; 0 accounts FAILED" in closing

    def test_a_pause_that_begins_during_an_account_stops_the_next(self, w, caplog):
        caplog.set_level(logging.INFO)
        read = self._accounts(w)
        answer = w.model.create

        def pause_and_answer(**kw):
            w.pause()
            return answer(**kw)

        w.model.create = pause_and_answer
        assert w.plan() == 0
        assert w.pairs() == [("bu1", "au1")] and set(read) == {"u1"}
        assert "2 accounts left out, AI is off" in caplog.records[-1].getMessage()

    def test_user_id_of_an_account_with_ai_off_is_refused(self, w):
        read = self._accounts(w)
        w.pause("u2")
        with pytest.raises(SystemExit, match="AI is off for account u1"):
            w.plan(who=("--user-id", "u1"))
        assert read == [] and w.model.calls == [] and not (w.tmp / "plan.csv").exists()
        assert w.plan(who=("--user-id", "u2")) == 0 and w.pairs() == [("bu2", "au2")]

    @pytest.mark.parametrize("table", ["ai_settings", "ai_allowance"])
    @pytest.mark.parametrize("error", [httpx.ConnectError("down"), APIError({"message": "x", "code": "57014"})])
    def test_an_account_whose_switch_cannot_be_read_has_failed_and_is_not_asked_about(self, w, caplog, table, error):
        """The first account's read fails, and the later ones, exempt or not paused, are still planned."""
        caplog.set_level(logging.INFO)
        read = self._accounts(w)
        if table == "ai_allowance":
            w.pause("u1", "u2", "u3")
        note, errors = w.db.about_to_read, [error]

        def fail_once(name, filters):
            if name == table and errors:
                raise errors.pop()
            note(name, filters)

        w.db.about_to_read = fail_once
        assert w.plan() == 1
        assert w.pairs() == [("bu2", "au2"), ("bu3", "au3")]
        assert set(read) == {"u2", "u3"} and len(w.model.calls) == 4
        assert "account u1 skipped: " in caplog.text and "AI is off, nothing asked" not in caplog.text
        assert "0 accounts left out, AI is off; 1 accounts FAILED" in caplog.records[-1].getMessage()

    def test_an_account_with_no_allowance_row_has_failed_while_ai_is_paused(self, w, caplog):
        caplog.set_level(logging.INFO)
        read = self._accounts(w)
        w.pause("u2")
        w.db.tables["ai_allowance"] = [r for r in w.db.tables["ai_allowance"] if r["user_id"] != "u1"]
        assert w.plan() == 1
        assert w.pairs() == [("bu2", "au2")] and set(read) == {"u2"}
        assert "account u1 skipped: NoAllowanceError" in caplog.text
        assert "1 accounts left out, AI is off; 1 accounts FAILED" in caplog.records[-1].getMessage()

    def test_user_id_does_not_say_ai_is_off_when_the_switch_cannot_be_read(self, w, caplog):
        read = self._accounts(w)

        def fail(table, filters):
            raise httpx.ConnectError("down")

        w.db.about_to_read = fail
        assert w.plan(who=("--user-id", "u1")) == 1
        assert "account u1 skipped: " in caplog.text and "AI is off for" not in caplog.text
        assert read == [] and w.model.calls == []

    def test_apply_and_undo_do_not_look_at_the_switch(self, w):
        w.ready("b")
        w.pause()

        def no_switch(table, filters):
            assert table not in ("ai_settings", "ai_allowance")

        w.db.about_to_read = no_switch
        assert w.apply() == 0 and w.answers() == {"b": ("a", "suggested")}
        assert w.undo() == 0 and w.answers() == {}


class TestTheModelFails:
    def _library(self, w, count: int = 12) -> None:
        """An original and ``count`` variations of it, r00 and so on. The first ten asked are a and r00 to r08."""
        w.add(_recipe("a", "Lamb Stew"), *(_recipe(f"r{n:02}", f"Dish {n:02}") for n in range(count)))
        w.model.originals = {f"Dish {n:02}": "Lamb Stew" for n in range(count)}

    @pytest.mark.parametrize(("error", "waits"), [
        (DecisionsAPIError(429, ""), True), (DecisionsAPIError(503, ""), True), (httpx.ReadTimeout("slow"), True),
        (DecisionsAPIError(400, ""), False), (ValueError("not JSON"), False),
    ])
    @pytest.mark.parametrize("question", ["whether", "of which"])
    def test_a_request_that_fails_once_is_asked_again(self, w, question, error, waits):
        self._library(w, 1)
        w.model.errors = [error] if question == "whether" else [None, error]
        assert w.plan() == 0
        assert w.pairs() == [("r00", "a")] and len(w.model.calls) == 3
        assert w.pauses == ([suggestion_pass.RETRY_PAUSE_SECS] if waits else [])

    def test_ten_that_fail_twice_are_listed_and_the_next_are_asked(self, w, caplog):
        self._library(w)
        w.model.errors = [DecisionsAPIError(503, "Dish 03 is private")] * 2
        assert w.plan() == 1
        assert [rid for rid, _ in w.pairs()] == ["r09", "r10", "r11"]
        assert all(f"r{n:02}" in caplog.text for n in range(9))
        assert "503" in caplog.text and "Dish" not in caplog.text

    def test_only_the_recipe_a_refused_ten_is_refused_for_is_left_out(self, w, caplog):
        self._library(w)
        answer = w.model.create

        def refuse(**kw):
            if any("Dish 04" in q["instructions"] for q in kw["questions"].values()):
                raise DecisionsAPIError(400, "blocked")
            return answer(**kw)

        w.model.create = refuse
        assert w.plan() == 1
        assert [rid for rid, _ in w.pairs()] == [f"r{n:02}" for n in range(12) if n != 4]
        assert [r.getMessage().split(": ")[-1] for r in caplog.records if r.levelno == logging.ERROR] == ["r04"]

    def test_an_outage_after_a_refusal_does_not_multiply_the_calls(self, w, caplog):
        self._library(w, 9)
        refused, down = DecisionsAPIError(400, ""), DecisionsAPIError(503, "")
        w.model.errors = [refused, refused, None, down]
        assert w.plan() == 1
        assert len(w.model.calls) == 4 and w.pairs() == []  # the ten twice, a, then r00
        assert all(f"r{n:02}" in caplog.text for n in range(9))

    def test_a_question_of_which_that_fails_twice_costs_only_its_recipe(self, w, caplog):
        caplog.set_level(logging.INFO)
        self._library(w, 2)
        w.model.errors = [None, *[DecisionsAPIError(500, "Dish 00")] * 2]
        assert w.plan() == 1
        assert w.pairs() == [("r01", "a")]
        assert "r00" in caplog.text and "Dish" not in caplog.text
        assert "3 asked, 2 variations, 1 with an original, 0 without, 0 left out, 1 failed" in caplog.text

    def test_a_fault_of_ours_stops_the_run(self, w):
        self._library(w, 1)
        w.model.errors = [KeyError("bug")]
        with pytest.raises(KeyError):
            w.plan()

    def test_a_fault_of_ours_is_raised_where_it_happened_even_as_a_value_error(self, w, monkeypatch):
        """Only the script's own refusals are cut down to their message."""
        self._library(w, 1)

        def fault(*_args):
            raise ValueError("bug")

        monkeypatch.setattr(find_variations, "candidates", fault)
        with pytest.raises(ValueError, match="bug"):
            w.plan()


class TestApply:
    def test_apply_suggests_what_the_plan_says(self, w):
        w.add(_recipe("a"), _recipe("b"), _recipe("x", user="u2"), _recipe("y", user="u2"))
        w.write_plan(_line("b", "a"), _line("y", "x", "u2"))
        assert w.apply() == 0
        assert w.db.tables["recipe_variations"] == [_row("b", "a"), _row("y", "x", user="u2")]
        assert w.states() == {"b": "done", "y": "done"} and w.model.calls == []

    def test_the_state_is_on_disk_before_the_write_it_announces(self, w):
        w.ready("b")
        seen = []
        w.db.about_to_write = lambda op, row: seen.append(w.states())
        w.apply()
        assert seen == [{"b": "begun"}]

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_a_run_killed_between_begun_and_done_is_finished(self, w, at):
        w.ready("b", "c")
        w.killed(w.apply, at)
        assert w.states() == {"b": "begun"}
        assert w.answers() == ({} if at == "before the write" else {"b": ("a", "suggested")})
        assert w.apply() == 0
        assert w.answers() == {"b": ("a", "suggested"), "c": ("a", "suggested")}
        assert w.states() == {"b": "done", "c": "done"}

    @pytest.mark.parametrize("answer", [("a", "linked"), ("a", "none"), ("c", "linked"), ("c", "suggested")])
    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_an_answer_given_after_a_kill_stands(self, w, at, answer):
        w.ready("b", "c")
        w.killed(w.apply, at)
        w.answer("b", *answer)
        assert w.apply() == 0
        assert w.answers()["b"] == answer and w.states() == {"b": "skipped", "c": "done"}

    @pytest.mark.parametrize("answer", [("a", "suggested"), ("a", "linked"), ("a", "none"), ("c", "linked")])
    def test_a_row_that_appeared_since_the_plan_is_skipped(self, w, answer):
        w.ready("b")
        w.answer("b", *answer)
        w.db.about_to_write = lambda op, row: pytest.fail("wrote")
        assert w.apply() == 0
        assert w.answers() == {"b": answer} and w.states() == {"b": "skipped"}

    def test_a_row_that_appears_between_the_read_and_the_write_is_skipped(self, w):
        w.ready("b")
        w.while_writing("b", lambda: w.answer("b", "a", "none"))
        assert w.apply() == 0
        assert w.answers() == {"b": ("a", "none")} and w.states() == {"b": "skipped"}

    @pytest.mark.parametrize("missing", ["a", "b"])
    @pytest.mark.parametrize("why", ["deleted", "another owner's"])
    def test_a_recipe_or_original_that_is_gone_or_not_the_cooks_is_gone(self, w, missing, why):
        w.ready("b")
        if why == "deleted":
            w.delete_recipe(missing)
        else:
            next(r for r in w.db.tables["recipes"] if r["id"] == missing)["user_id"] = "u2"
        assert w.apply() == 0
        assert w.answers() == {} and w.states() == {"b": "gone"}

    def test_a_recipe_deleted_after_a_kill_is_gone(self, w):
        w.ready("b")
        w.killed(w.apply, "after the write")
        w.delete_recipe("b")
        assert w.apply() == 0 and w.states() == {"b": "gone"}

    def test_a_done_recipe_is_never_written_again(self, w):
        w.applied("b")
        w.forget("b")
        assert w.apply() == 0
        assert w.answers() == {} and w.states() == {"b": "done"}

    @pytest.mark.parametrize("error", [APIError({"message": "T b", "code": "23503"}), httpx.ReadTimeout("T b")])
    @pytest.mark.parametrize("place", ["read", "write"])
    def test_a_database_failure_costs_one_recipe_until_the_next_run(self, w, caplog, place, error):
        w.ready("b", "c")

        def read(table, filters):
            if place == "read" and filters.get("recipe_id") == "b":
                raise error

        def write(op, row):
            if place == "write" and row["recipe_id"] == "b":
                raise error

        w.db.about_to_read, w.db.about_to_write = read, write
        assert w.apply() == 1
        assert w.answers() == {"c": ("a", "suggested")}
        assert w.states() == ({"c": "done"} if place == "read" else {"b": "begun", "c": "done"})
        [listed] = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert "recipe b" in listed and type(error).__name__ in listed and "T b" not in listed
        w.db.about_to_read, w.db.about_to_write = (lambda table, filters: None), (lambda op, row: None)
        assert w.apply() == 0
        assert w.answers()["b"] == ("a", "suggested") and w.states() == {"b": "done", "c": "done"}

    def test_a_run_resumed_after_a_torn_line_leaves_a_readable_file(self, w):
        w.ready("b", "c")
        w.write_results(_json_line("b"), _json_line("c", "begun")[:30])
        assert w.apply() == 0 and w.apply() == 0
        assert w.states() == {"b": "done", "c": "done"} and w.answers() == {"c": ("a", "suggested")}

    @pytest.mark.parametrize("stranger", [_json_line("z"), _json_line("b", "begun", "z"), _json_line("b", user="u2")])
    def test_a_results_file_of_another_plan_is_refused(self, w, stranger):
        w.ready("b")
        w.write_results(stranger)
        with pytest.raises(SystemExit, match="another run"):
            w.apply()
        assert w.answers() == {}

    def test_user_id_applies_one_accounts_lines(self, w):
        w.add(_recipe("a"), _recipe("b"), _recipe("x", user="u2"), _recipe("y", user="u2"))
        w.write_plan(_line("b", "a"), _line("y", "x", "u2"))
        assert w.apply(who=("--user-id", "u2")) == 0
        assert w.answers() == {"y": ("x", "suggested")}
        with pytest.raises(SystemExit, match="u9"):
            w.apply(who=("--user-id", "u9"))

    def test_the_log_counts_the_states_and_names_no_title(self, w, caplog):
        caplog.set_level(logging.DEBUG)
        w.ready("b", "c", "d")
        w.answer("c", "a", "none")
        w.db.tables["recipes"][-1]["user_id"] = "u2"
        assert w.apply() == 0
        assert "0 settled before this run; now 1 done, 1 skipped, 1 gone; 0 recipes FAILED" in caplog.text
        assert "T " not in caplog.text


class TestUndo:
    def test_undo_deletes_what_the_apply_added(self, w):
        w.applied("b", "c")
        assert w.undo() == 0
        assert w.answers() == {} and w.states("undo.jsonl") == {"b": "done", "c": "done"}

    @pytest.mark.parametrize("answer", [("a", "linked"), ("a", "none"), ("c", "suggested"), ("c", "linked")])
    def test_undo_leaves_what_is_no_longer_the_applys(self, w, answer):
        w.applied("b", "c")
        w.answer("b", *answer)
        assert w.undo() == 0
        assert w.answers() == {"b": answer} and w.states("undo.jsonl") == {"b": "skipped", "c": "done"}

    @pytest.mark.parametrize("answer", [("a", "linked"), ("a", "none"), ("c", "suggested")])
    def test_an_answer_between_undos_read_and_its_delete_is_kept(self, w, answer):
        w.applied("b", "c")
        w.while_writing("b", lambda: w.answer("b", *answer))
        assert w.undo() == 0
        assert w.answers() == {"b": answer} and w.states("undo.jsonl") == {"b": "skipped", "c": "done"}

    def test_the_delete_names_the_account_the_recipe_the_original_and_the_state(self, w):
        """Another account's row for the same pair, which the rules never make, would show a missing filter."""
        w.applied("b")
        others = [_row("b", user="u2"), _row("c")]
        w.db.tables["recipe_variations"].extend(others)
        assert w.undo() == 0
        assert w.db.tables["recipe_variations"] == others

    def test_undo_takes_only_what_was_written(self, w):
        w.ready("b", "c")
        for rid in ("b", "c"):
            w.answer(rid, "a", "suggested")
        w.write_results(_json_line("b", "skipped"), _json_line("c", "gone"))
        assert w.undo() == 0
        assert set(w.answers()) == {"b", "c"} and w.states("undo.jsonl") == {}

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_undo_settles_a_recipe_the_apply_was_killed_at(self, w, at):
        w.ready("b", "c")
        w.killed(w.apply, at)
        assert w.undo() == 0
        assert w.answers() == {}
        assert w.states("undo.jsonl") == {"b": "skipped" if at == "before the write" else "done"}

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_an_undo_killed_between_begun_and_done_is_finished_and_not_repeated(self, w, at):
        w.applied("b", "c")
        w.killed(w.undo, at)
        assert w.states("undo.jsonl") == {"b": "begun"}
        assert w.undo() == 0
        assert w.answers() == {} and w.states("undo.jsonl") == {"b": "done", "c": "done"}
        w.answer("b", "a", "suggested")
        assert w.undo() == 0 and w.answers() == {"b": ("a", "suggested")}

    def test_an_answer_given_after_the_undo_was_killed_stands(self, w):
        w.applied("b")
        w.killed(w.undo, "before the write")
        w.answer("b", "a", "linked")
        assert w.undo() == 0
        assert w.answers() == {"b": ("a", "linked")} and w.states("undo.jsonl") == {"b": "skipped"}

    @pytest.mark.parametrize("missing", ["a", "b"])
    def test_undo_of_a_recipe_or_original_that_is_gone(self, w, missing):
        w.applied("b")
        w.delete_recipe(missing)
        assert w.undo() == 0 and w.states("undo.jsonl") == {"b": "gone"}

    def test_an_apply_that_was_undone_does_not_resume(self, w):
        w.ready("b", "c")
        w.killed(w.apply, "after the write")
        assert w.undo() == 0
        before = (w.tmp / "results.jsonl").read_bytes()
        with pytest.raises(SystemExit, match="new plan and a new results file"):
            w.apply()
        assert w.answers() == {} and (w.tmp / "results.jsonl").read_bytes() == before
        with pytest.raises(SystemExit, match="undo.jsonl"):
            w.undo(out="other.jsonl")
        assert not (w.tmp / "other.jsonl").exists()

    def test_undo_marks_the_results_file_once_and_before_it_deletes(self, w):
        w.applied("b")
        results = w.tmp / "results.jsonl"
        before, seen = results.read_bytes(), []
        w.db.about_to_write = lambda op, row: seen.append(results.read_bytes())
        assert w.undo() == 0 and w.undo() == 0
        after = results.read_bytes()
        assert after.startswith(before) and seen == [after]
        assert json.loads(after[len(before):]) == {"state": "undone", "undo": str((w.tmp / "undo.jsonl").resolve())}

    def test_an_undo_that_is_refused_leaves_no_mark(self, w):
        w.applied("b")
        before = (w.tmp / "results.jsonl").read_bytes()
        w.write_results(_json_line("stranger"), name="undo.jsonl")
        with pytest.raises(SystemExit, match="stranger"):
            w.undo()
        assert (w.tmp / "results.jsonl").read_bytes() == before and w.answers() == {"b": ("a", "suggested")}


    @pytest.mark.parametrize("killed", ["before its first record", "before the write", "after the write"])
    def test_an_apply_refuses_the_file_of_a_killed_undo_which_then_finishes(self, w, monkeypatch, killed):
        w.applied("b", "c")
        if killed == "before its first record":
            with monkeypatch.context() as patch, pytest.raises(Killed):
                def die(*_args):
                    raise Killed
                patch.setattr(suggestion_pass, "mark_undone", die)
                w.undo()
        else:
            w.killed(w.undo, killed)
        undo, answers = (w.tmp / "undo.jsonl").read_bytes(), w.answers()
        with pytest.raises(SystemExit, match="undo.jsonl"):
            w.apply(results="undo.jsonl")
        assert (w.tmp / "undo.jsonl").read_bytes() == undo and w.answers() == answers
        assert w.undo() == 0
        assert w.answers() == {} and w.states("undo.jsonl") == {"b": "done", "c": "done"}

    def test_an_undo_refuses_an_applys_file_as_its_own(self, w):
        w.applied("b")
        w.write_results(_json_line("b", "begun"), name="other.jsonl")
        files = [w.tmp / name for name in ("results.jsonl", "other.jsonl")]
        before = [file.read_bytes() for file in files]
        with pytest.raises(SystemExit, match="other.jsonl"):
            w.undo(out="other.jsonl")
        assert [file.read_bytes() for file in files] == before and w.answers() == {"b": ("a", "suggested")}

    def test_an_undos_file_cannot_be_undone(self, w):
        w.applied("b")
        assert w.undo() == 0
        before = (w.tmp / "undo.jsonl").read_bytes()
        with pytest.raises(SystemExit, match="undo.jsonl"):
            w.undo(results="undo.jsonl", out="undo2.jsonl")
        assert (w.tmp / "undo.jsonl").read_bytes() == before and not (w.tmp / "undo2.jsonl").exists()


class TestTheFiles:
    def test_a_line_as_it_is_really_written_is_known_when_torn(self, w):
        w.applied("b")
        path = w.tmp / "results.jsonl"
        header, *lines = path.read_bytes().splitlines(keepends=True)
        for start, line in ((b"", header), *((header, line) for line in lines)):
            for length in range(len(line)):
                path.write_bytes(start + line[:length])
                assert read_results(str(path), "apply") == []

    @pytest.mark.parametrize("line", [
        _json_line(state="undoing"), _json_line(""), _json_line(user=""), _json_line(original=""),
        '{"recipe_id": "b", "user_id": "u1", "state": "done", "found": "dish", "wrote": "dish"}\n'])
    def test_a_line_that_is_not_ours_is_refused(self, w, line):
        w.write_results(line)
        with pytest.raises(ValueError, match="Line 2"):
            read_results(w.path("results.jsonl"), "apply")

    @pytest.mark.parametrize("lines", [
        [_line("")], [_line(user="")], [_line(original="")], [_line("b", "b")], [_line(), _line()]],
        ids=["no recipe", "no account", "no original", "its own original", "twice"])
    def test_a_bad_plan_line_is_refused(self, w, lines):
        w.write_plan(*lines)
        with pytest.raises(SystemExit, match="line"):
            w.apply()

    def test_an_output_that_is_already_there_is_refused_untouched(self, w):
        w.ready("b")
        before = (w.tmp / "plan.csv").read_bytes()
        with pytest.raises(SystemExit, match="plan.csv"):
            w.plan()
        assert (w.tmp / "plan.csv").read_bytes() == before and w.model.calls == []

    @pytest.mark.parametrize("command", ["apply", "undo"])
    def test_a_results_file_is_started_only_with_new(self, w, command):
        w.ready("b")
        args = ("--plan", w.path("plan.csv"), "--results", w.path("results.jsonl"))
        if command == "undo":
            w.apply()
            args = ("--results", w.path("results.jsonl"), "--out", w.path("undo.jsonl"))
        before = w.answers()
        with pytest.raises(SystemExit, match="--new"):
            w.run(command, *args)
        assert w.answers() == before
        assert w.run(command, *args, "--new") == 0
        with pytest.raises(SystemExit, match="--new"):
            w.run(command, *args, "--new")
        assert w.run(command, *args) == 0

    def test_a_run_does_not_write_the_file_it_reads(self, w):
        w.applied("b")
        with pytest.raises(SystemExit, match="another file"):
            w.undo(out="results.jsonl")
        with pytest.raises(SystemExit, match="another file"):
            w.apply(results="plan.csv")

    def test_a_folder_that_is_not_there_is_refused_before_anything_is_asked(self, w):
        w.add(_recipe("a"))
        with pytest.raises(SystemExit, match="folder"):
            w.plan(out="nowhere/plan.csv")
        assert w.model.calls == []

    @pytest.mark.parametrize("missing", ["plan.csv", "results.jsonl"])
    def test_a_source_that_is_not_there_is_a_message(self, w, missing):
        with pytest.raises(SystemExit, match=missing):
            w.apply() if missing == "plan.csv" else w.undo()


#: The apply's file of the pass of 2026-12-30, with other ids: its form to the byte, and a run killed at ``c``.
DECEMBER_RESULTS = (
    b'{"command": "apply"}\n'
    b'{"recipe_id": "b", "user_id": "u1", "state": "begun", "original_id": "a"}\n'
    b'{"recipe_id": "b", "user_id": "u1", "state": "done", "original_id": "a"}\n'
    b'{"recipe_id": "e", "user_id": "u1", "state": "skipped", "original_id": "a"}\n'
    b'{"recipe_id": "c", "user_id": "u1", "state": "begun", "original_id": "a"}\n'
)


def test_the_december_results_file_is_read_resumed_and_undone(w):
    """That pass may still have to be undone, from the file it left. Do not change this test to make it pass."""
    w.ready("b", "e", "c", "d")
    w.db.tables["recipe_variations"] += [_row("b"), _row("c"), _row("e", state="none")]
    plan, results, undo = (w.tmp / name for name in ("plan.csv", "results.jsonl", "undo.jsonl"))
    results.write_bytes(DECEMBER_RESULTS)

    assert find_variations.main(["--all-users", "apply", "--plan", str(plan), "--results", str(results)]) == 0
    applied = DECEMBER_RESULTS + (
        b'{"recipe_id": "c", "user_id": "u1", "state": "done", "original_id": "a"}\n'
        b'{"recipe_id": "d", "user_id": "u1", "state": "begun", "original_id": "a"}\n'
        b'{"recipe_id": "d", "user_id": "u1", "state": "done", "original_id": "a"}\n'
    )
    assert results.read_bytes() == applied
    assert w.answers() == {**{rid: ("a", "suggested") for rid in "bcd"}, "e": ("a", "none")}

    undoing = ["--all-users", "undo", "--results", str(results), "--out", str(undo)]
    assert find_variations.main([*undoing, "--new"]) == 0
    assert w.answers() == {"e": ("a", "none")}
    mark = json.dumps({"state": "undone", "undo": str(undo.resolve())}).encode()
    assert results.read_bytes() == applied + mark + b"\n"
    undone = b'{"command": "undo"}\n' + b"".join(
        b'{"recipe_id": "%s", "user_id": "u1", "state": "%s", "original_id": "a"}\n' % (rid, state)
        for rid in (b"b", b"c", b"d") for state in (b"begun", b"done"))
    assert undo.read_bytes() == undone
    assert find_variations.main(undoing) == 0 and undo.read_bytes() == undone


def test_the_plans_help_says_what_is_asked_again_and_that_ai_must_be_on(capsys):
    with pytest.raises(SystemExit) as stopped:
        find_variations.main(["--all-users", "plan", "--help"])
    assert stopped.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "judged not a variation leaves no row and is asked about again next time" in text
    assert "asks nothing about an account for which AI is off" in text
    assert "asks also while AI is paused" not in text


def test_planning_needs_the_models_key(w, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GOOGLE_API_KEY")
    w.add(_recipe("a"))
    with pytest.raises(SystemExit, match="GOOGLE_API_KEY"):
        w.plan()
    assert not (w.tmp / "plan.csv").exists()
