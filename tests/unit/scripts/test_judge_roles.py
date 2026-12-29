"""Judging the library's Dish and Component tags (scripts/judge_roles.py), with no model or network.

The runs go through ``main`` against the Supabase double, and a stand-in for the Decisions client
that answers the judge's real questions, so what is asserted is the rows and files left behind.
"""
from __future__ import annotations

import copy
import csv
import json
import logging
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser.decisions import DecisionsAPIError, UnofferedAnswerError
from scripts import judge_roles
from scripts.results_file import fold, write_csv
from scripts.role_plan import PLAN_COLUMNS, PlanLine, read_plan, read_results
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.scripts.role_plan_samples import BOTH, REPAIR_COLUMNS, C, D, json_line, plan_line, to_csv


class Killed(BaseException):
    """The process dying: not an Exception, so no handler in the script may survive it."""


# --- The runs ----------------------------------------------------------------------------------

class FakeDecisions:
    """Answers the judge's questions from ``chances``: a title's (dish, component) chances of yes."""

    def __init__(self) -> None:
        self.chances: Dict[str, Tuple[float, float]] = {}
        self.fail_with: Dict[str, Exception] = {}  # a title that makes its whole request fail
        self.batches: List[List[str]] = []
        self._lock = threading.Lock()

    def create(self, *, model: str, input: Any, questions: Any, timeout: Any = None) -> Dict[str, Any]:  # noqa: A002
        titles = [json.loads(q["instructions"].split("\nRecipe: ", 1)[1])["title"] for q in questions.values()]
        with self._lock:
            self.batches.append(titles[::2])
        for title in titles:
            if title in self.fail_with:
                raise self.fail_with[title]
        answers = {}
        for n, (key, title) in enumerate(zip(questions, titles)):
            chance = self.chances.get(title, (0.9, 0.1))[n % 2]
            answers[key] = {"choice": "yes" if chance >= 0.5 else "no", "confidence": max(chance, 1 - chance)}
        return {"answers": answers}

    def asked(self) -> List[str]:
        return sorted(title for batch in self.batches for title in batch)


def _recipe(rid: str, user: str = "u1", **over: Any) -> Dict[str, Any]:
    return {"id": rid, "user_id": user, "title": f"T {rid}", "ingredient_lines": ["1 egg"], "direction_steps": ["Mix"],
            "used_as": None, "used_as_detected": None, "yield_spec": None, **over}


def _link(rid: str, role: str, user: str = "u1", by: Optional[str] = None) -> Dict[str, Any]:
    by = by or user
    return {"id": f"{rid}-{role}-{by}", "recipe_id": rid, "category_id": f"{user}-{role}", "user_id": by}


def _roles(user: str) -> List[Dict[str, Any]]:
    return [{"id": f"{user}-{role}", "user_id": user, "key": f"role.{role}", "name": role, "parent_id": f"{user}-role"}
            for role in ("dish", "component")]


class World:
    """One database, one model and one folder, and the commands run against them."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        self.tmp, self.db, self.model = tmp_path, FakeSupabase([], []), FakeDecisions()
        self.db.tables.update(categories=[*_roles("u1"), *_roles("u2")], recipe_categories=[])
        self.pauses: List[float] = []
        monkeypatch.setattr(judge_roles, "sleep", self.pauses.append)
        monkeypatch.setattr(judge_roles, "supabase_client", lambda: self.db)
        monkeypatch.setattr(judge_roles, "DecisionsClient", lambda key: self.model)
        monkeypatch.setenv("GOOGLE_API_KEY", "test")
        self.repair = to_csv(tmp_path / "repair.csv", REPAIR_COLUMNS, [["fixed", "Dough", "Component", "", ""]])

    def path(self, name: str) -> str:
        return str(self.tmp / name)

    def add(self, *recipes: Dict[str, Any]) -> None:
        self.db.tables["recipes"].extend(recipes)

    def link(self, *links: Dict[str, Any]) -> None:
        self.db.tables["recipe_categories"].extend(links)

    def tags(self, rid: str) -> str:
        """The recipe's Role links, each as role or role@other-account."""
        rows = [r for r in self.db.tables["recipe_categories"] if r["recipe_id"] == rid]
        return " ".join(sorted(
            r["category_id"].split("-")[1] + ("" if r["category_id"].startswith(r["user_id"]) else f"@{r['user_id']}")
            for r in rows))

    def set_tags(self, rid: str, *roles: str) -> None:
        rows = self.db.tables["recipe_categories"]
        rows[:] = [r for r in rows if r["recipe_id"] != rid] + [_link(rid, role) for role in roles]

    def while_writing(self, rid: str, change: Callable[[], None]) -> None:
        """Have ``change`` happen once, just before the first write to ``rid``."""
        def hook(op: str, row: Dict[str, Any]) -> None:
            if row["recipe_id"] == rid:
                self.db.about_to_write = lambda op, row: None
                change()

        self.db.about_to_write = hook

    def run(self, command: str, *args: str, who: Tuple[str, ...] = ("--all-users",)) -> int:
        repair = () if command == "undo" else ("--undo-file", self.repair)
        return judge_roles.main([*repair, *who, command, *args])

    def plan(self, *args: str, out: str = "plan.csv", **kw: Any) -> int:
        return self.run("plan", "--out", self.path(out), *args, **kw)

    def _new(self, name: str) -> Tuple[str, ...]:
        """--new where the file is not there yet, as the operator gives it."""
        return () if (self.tmp / name).exists() else ("--new",)

    def apply(self, plan: str = "plan.csv", results: str = "results.jsonl", **kw: Any) -> int:
        return self.run("apply", "--plan", self.path(plan), "--results", self.path(results), *self._new(results), **kw)

    def undo(self, results: str = "results.jsonl", out: str = "undo.jsonl", **kw: Any) -> int:
        return self.run("undo", "--results", self.path(results), "--out", self.path(out), *self._new(out), **kw)

    def lines(self, name: str = "plan.csv") -> Dict[str, PlanLine]:
        return {line.recipe_id: line for line in read_plan(self.path(name))}

    def states(self, name: str = "results.jsonl") -> Dict[str, str]:
        return {rid: rec.state for rid, rec in fold(read_results(self.path(name))).items()}

    def write_plan(self, *lines: PlanLine, name: str = "plan.csv") -> None:
        write_csv(self.path(name), PLAN_COLUMNS, [line.row() for line in lines])

    def write_results(self, *lines: str, name: str = "results.jsonl") -> None:
        (self.tmp / name).write_text("".join(lines), encoding="utf-8")


@pytest.fixture
def w(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


class TestPlan:
    def test_plan_writes_no_data(self, w):
        w.add(_recipe("r1"), _recipe("r2", used_as="dish"))
        w.link(_link("r1", "dish"))
        before = copy.deepcopy(w.db.tables)
        w.model.chances["T r1"] = (0.2, 0.9)
        assert w.plan() == 0
        assert w.db.tables == before and w.db.writes == [] and w.db.rpcs == []
        assert w.lines()["r1"] == PlanLine("u1", "r1", "T r1", D, C, "0.2", "0.9", "", "")

    def test_a_line_records_what_it_rests_on(self, w):
        w.add(_recipe("r1", used_as_detected="component", yield_spec={"kind": "area"}))
        w.plan()
        line = w.lines()["r1"]
        assert (line.roles_now, line.used_as_detected, line.kind) == ((), "component", "area")

    def test_a_plan_open_in_another_program_does_not_end_the_run(self, w, monkeypatch):
        w.add(_recipe("a"), _recipe("b", "u2"))
        moves: List[str] = []
        replace = os.replace

        def in_use_once(source, target):
            moves.append(target)
            if len(moves) == 1:
                raise PermissionError(13, "in use")
            replace(source, target)

        monkeypatch.setattr(os, "replace", in_use_once)
        assert w.plan() == 0
        assert len(moves) == 3 and set(w.lines()) == {"a", "b"}

    def test_plan_leaves_out_recipes_with_no_ingredients(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.add(_recipe("r1"), _recipe("e1", ingredient_lines=[]), _recipe("e2", ingredient_lines=None),
              _recipe("e3", ingredient_lines=["  "], used_as="dish"))
        assert w.plan() == 0
        assert set(w.lines()) == {"r1"}
        assert "3 left out for having no ingredients" in caplog.text

    def test_plan_records_a_cooks_answer_without_asking(self, w):
        w.add(_recipe("r1", used_as="component"), _recipe("fixed", used_as="component"), _recipe("r2"))
        w.plan()
        assert w.lines()["r1"] == PlanLine("u1", "r1", "T r1", (), C, "", "", "", "")
        assert w.lines()["fixed"].p_dish == "0.9"
        assert w.model.asked() == ["T fixed", "T r2"]

    def test_plan_lists_a_batch_that_failed_twice_and_leaves_it_out(self, w, caplog):
        w.add(*[_recipe(f"r{n:02}") for n in range(25)])
        w.model.fail_with["T r12"] = DecisionsAPIError(503, "secret text of a recipe")
        assert w.plan() == 1
        assert list(w.lines()) == [f"r{n:02}" for n in (*range(10), *range(20, 25))]  # in recipe order
        assert sorted(map(len, w.model.batches)) == [5, 10, 10, 10]
        assert all(f"r{n}" in caplog.text for n in range(10, 20))
        assert "503" in caplog.text and "secret" not in caplog.text

    def test_a_batch_that_fails_once_is_asked_again(self, w, monkeypatch):
        w.add(_recipe("r1"))
        answer, calls = w.model.create, []

        def flaky(**kw):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("not JSON")
            return answer(**kw)

        monkeypatch.setattr(w.model, "create", flaky)
        assert w.plan() == 0 and set(w.lines()) == {"r1"}

    @pytest.mark.parametrize("refusal", [DecisionsAPIError(400, "blocked"), UnofferedAnswerError("maybe")])
    def test_only_the_recipe_a_refused_batch_is_refused_for_is_left_out(self, w, caplog, refusal):
        w.add(*[_recipe(f"r{n}") for n in range(10)])
        w.model.fail_with["T r4"] = refusal
        assert w.plan() == 1
        assert list(w.lines()) == [f"r{n}" for n in range(10) if n != 4]
        assert [len(b) for b in w.model.batches] == [10, 10] + [1] * 10  # once each
        assert [r.getMessage().split(": ")[-1] for r in caplog.records if r.levelno == logging.ERROR] == ["r4"]
        assert w.pauses == []

    @pytest.mark.parametrize(("errors", "calls"), [
        ([DecisionsAPIError(503, "")] * 2, 2),
        ([DecisionsAPIError(400, ""), DecisionsAPIError(503, "")], 2),
        ([DecisionsAPIError(503, ""), DecisionsAPIError(400, "")], 2),
        ([DecisionsAPIError(400, ""), DecisionsAPIError(400, ""), DecisionsAPIError(503, "")], 3),
    ])
    def test_an_outage_does_not_multiply_the_calls(self, w, monkeypatch, caplog, errors, calls):
        w.add(*[_recipe(f"r{n}") for n in range(10)])
        made: List[int] = []

        def refuse(**kw):
            made.append(1)
            raise errors[min(len(made), len(errors)) - 1]

        monkeypatch.setattr(w.model, "create", refuse)
        assert w.plan() == 1
        assert len(made) == calls and w.lines() == {}
        assert all(f"r{n}" in caplog.text for n in range(10))

    @pytest.mark.parametrize(("error", "waits"), [
        (DecisionsAPIError(429, ""), True), (DecisionsAPIError(500, ""), True), (DecisionsAPIError(503, ""), True),
        (httpx.ReadTimeout("slow"), True), (httpx.ConnectError("down"), True),
        (DecisionsAPIError(400, ""), False), (DecisionsAPIError(0, ""), False), (ValueError("not JSON"), False),
    ])
    def test_the_second_try_waits_only_for_what_may_pass(self, w, error, waits):
        w.add(_recipe("r1"))
        w.model.fail_with["T r1"] = error
        assert w.plan() == 1
        assert w.pauses == ([judge_roles.RETRY_PAUSE_SECS] if waits else [])
        assert len(w.model.batches) == 2  # a batch of one is not asked a third time

    @pytest.mark.parametrize("column", ["ingredient_lines", "direction_steps"])
    def test_a_malformed_recipe_does_not_sink_its_batch(self, w, caplog, column):
        w.add(*[_recipe(f"r{n}") for n in range(9)], _recipe("bad", **{column: '["a private line"]'}))
        assert w.plan() == 1
        assert set(w.lines()) == {f"r{n}" for n in range(9)} and len(w.model.batches) == 1
        assert "bad" in caplog.text and "private" not in caplog.text

    def test_an_account_without_both_role_rows_is_listed_and_skipped(self, w, caplog):
        w.db.tables["categories"] = [*_roles("u1"), _roles("u2")[0]]
        w.add(_recipe("r1"), _recipe("r2", "u2"), _recipe("r3", "u3"))
        assert w.plan() == 1
        assert set(w.lines()) == {"r1"} and w.model.asked() == ["T r1"]
        assert "u2" in caplog.text and "u3" in caplog.text

    def test_user_id_plans_one_account(self, w):
        w.add(_recipe("r1"), _recipe("r2", "u2"))
        assert w.plan(who=("--user-id", "u2")) == 0
        assert set(w.lines()) == {"r2"}

    def test_the_summary_counts_each_change_and_names_no_recipe(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.add(_recipe("r1"), _recipe("r2"), _recipe("r3"), _recipe("r4", used_as="dish"))
        w.link(_link("r1", "dish"), _link("r2", "dish"), _link("r4", "dish"))
        w.model.chances = {"T r1": (0.9, 0.9), "T r3": (0.1, 0.9)}
        w.plan()
        for part in ("dish -> dish+component: 1", "none -> component: 1", "unchanged: 2", "cooks' answers: 1"):
            assert part in caplog.text
        assert "T r" not in caplog.text

    def test_a_link_another_account_made_is_not_a_tag(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "component", by="u2"), _link("r1", "dish"))
        w.plan()
        assert w.lines()["r1"].roles_now == D

    def test_what_was_judged_is_kept_when_a_later_account_cannot_be_read(self, w, monkeypatch):
        w.add(_recipe("r1"), _recipe("r2", "u2"))
        load = judge_roles.load_account

        def flaky(sb, user_id, **kw):
            if user_id == "u2":
                raise APIError({"message": "timeout", "code": "57014"})
            return load(sb, user_id, **kw)

        monkeypatch.setattr(judge_roles, "load_account", flaky)
        assert w.plan() == 1 and set(w.lines()) == {"r1"}


class TestFurtherPlans:
    def test_update_judges_only_new_recipes_and_moved_tags(self, w):
        same = dict(used_as_detected="dish", yield_spec={"kind": "servings"})
        w.add(*[_recipe(rid, **same) for rid in ("kept", "moved", "detected", "kind", "cook", "uncook", "gone")])
        w.db.tables["recipes"][5]["used_as"] = "dish"
        w.plan(out="old.csv")
        rows = {r["id"]: r for r in w.db.tables["recipes"]}
        w.link(_link("moved", "component"))
        rows["detected"]["used_as_detected"] = "component"
        rows["kind"]["yield_spec"] = {"kind": "area"}
        rows["cook"]["used_as"] = "component"
        rows["uncook"]["used_as"] = None
        w.db.tables["recipes"].remove(rows["gone"])
        w.add(_recipe("new"))
        w.model.batches.clear()
        w.model.chances["T kept"] = (0.1, 0.9)  # would change the answer if it were asked again
        assert w.plan("--update", w.path("old.csv")) == 0
        assert w.model.asked() == ["T detected", "T kind", "T moved", "T new", "T uncook"]
        lines = w.lines()
        assert set(lines) == {"kept", "moved", "detected", "kind", "cook", "uncook", "new"}
        assert lines["kept"] == w.lines("old.csv")["kept"]
        assert (lines["moved"].roles_now, lines["cook"].roles_proposed, lines["cook"].p_dish) == (C, C, "")

    def test_update_refuses_to_lose_other_accounts_lines(self, w):
        w.add(_recipe("r1"), _recipe("r2", "u2"))
        w.plan(out="old.csv")
        with pytest.raises(SystemExit, match="account"):
            w.plan("--update", w.path("old.csv"), who=("--user-id", "u1"))

    def test_update_does_not_overwrite_the_old_plan(self, w):
        w.add(_recipe("r1"))
        w.plan()
        with pytest.raises(SystemExit, match="another file"):
            w.plan("--update", w.path("plan.csv"))

    def test_untagged_ignores_tagged_recipes(self, w):
        w.add(_recipe("r1"), _recipe("r2"), _recipe("r3"), _recipe("empty", ingredient_lines=[]))
        w.link(_link("r1", "dish"), _link("r3", "dish", by="u2"))  # r3's link is not its owner's
        assert w.plan("--untagged") == 0
        assert set(w.lines()) == {"r2", "r3"}

    def test_a_further_pass_takes_only_what_no_plan_holds_or_was_last_sent_back(self, w):
        w.add(*[_recipe(rid) for rid in ("done", "skipped", "back", "settled", "begun", "new")])
        first = ("done", "skipped", "back", "settled", "begun")
        w.write_plan(*[plan_line(rid=rid) for rid in first], name="p1.csv")
        w.write_plan(plan_line(rid="settled"), name="p2.csv")
        w.write_results(json_line("done"), json_line("skipped", "skipped", wrote=None), json_line("begun", "begun"),
                        json_line("back", "rejudge", wrote=None), json_line("settled", "rejudge", wrote=None),
                        name="s1.jsonl")
        w.write_results(json_line("settled"), '{"state": "undone", "undo": "u.jsonl"}\n', name="s2.jsonl")
        assert w.plan("--absent-from", w.path("p1.csv"), w.path("p2.csv"),
                      "--sent-by", w.path("s1.jsonl"), "--sent-by", w.path("s2.jsonl")) == 0
        assert set(w.lines()) == {"back", "new"}

    @pytest.mark.parametrize("args", [
        ("--untagged", "--update", "x"), ("--untagged", "--absent-from", "x", "--sent-by", "y"),
        ("--absent-from", "x"), ("--sent-by", "y"),
    ])
    def test_selections_that_do_not_go_together_are_refused(self, w, args):
        with pytest.raises(SystemExit):
            w.plan(*args)


class TestApply:
    def test_apply_writes_the_plan(self, w):
        w.add(_recipe("r1"), _recipe("r2", "u2"), _recipe("r3"))
        w.link(_link("r1", "dish"), _link("r2", "component", "u2"), _link("r3", "dish"))
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(C, BOTH, "r2", "", "", "u2"),
                     plan_line(D, D, "r3", "", ""))
        assert w.apply() == 0
        assert (w.tags("r1"), w.tags("r2"), w.tags("r3")) == ("component", "component dish", "dish")
        assert w.states() == {"r1": "done", "r2": "done", "r3": "done"}

    def test_a_recipe_already_right_is_recorded_without_a_write(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "component"))
        w.write_plan(plan_line(D, C, detected="", kind=""))

        def refuse(op, row):
            raise AssertionError(f"wrote {op}")

        w.db.about_to_write = refuse
        assert w.apply() == 0
        assert [(r.state, r.found, r.wrote) for r in read_results(w.path("results.jsonl"))] == [("done", C, C)]

    def test_apply_adds_before_it_drops_and_keeps_the_old_tag_when_the_add_fails(self, w):
        w.add(_recipe("r1"), _recipe("r2"))
        w.link(_link("r1", "dish"), _link("r2", "dish"))
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(D, C, "r2", "", ""))

        def refuse(op, row):
            if (op, row["recipe_id"]) == ("add", "r1"):
                raise APIError({"message": "boom", "code": "XX000"})

        w.db.about_to_write = refuse
        assert w.apply() == 1
        assert (w.tags("r1"), w.tags("r2")) == ("dish", "component")
        assert w.states() == {"r1": "begun", "r2": "done"}
        w.db.about_to_write = lambda op, row: None
        assert w.apply() == 0
        assert w.tags("r1") == "component" and w.states()["r1"] == "done"

    def test_the_state_is_on_disk_before_the_write_it_announces(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "dish"))
        w.write_plan(plan_line(D, C, detected="", kind=""))
        seen = []
        w.db.about_to_write = lambda op, row: seen.append((op, w.states()["r1"]))
        w.apply()
        assert seen == [("add", "begun"), ("drop", "begun")]

    @pytest.mark.parametrize("killed_at", ["add", "drop"])
    def test_a_run_cut_between_writes_is_finished(self, w, killed_at):
        w.add(_recipe("r1"), _recipe("r2"))
        w.link(_link("r1", "dish"), _link("r2", "dish"))
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(D, C, "r2", "", ""))

        def kill(op, row):
            if op == killed_at:
                raise Killed

        w.db.about_to_write = kill
        with pytest.raises(Killed):
            w.apply()
        assert w.states() == {"r1": "begun"}
        w.db.about_to_write = lambda op, row: None
        assert w.apply() == 0
        assert (w.tags("r1"), w.tags("r2")) == ("component", "component")
        assert w.states() == {"r1": "done", "r2": "done"}
        assert fold(read_results(w.path("results.jsonl")))["r1"].found == D  # what the undo needs

    @pytest.mark.parametrize("live", [D, BOTH, C])
    def test_a_begun_recipe_on_the_way_is_finished_and_not_weighed_again(self, w, live):
        """Both tags look like a cook's to ``decide``, and are this run's own half-written state."""
        w.add(_recipe("r1"))
        w.set_tags("r1", *live)
        w.write_plan(plan_line(D, C, detected="", kind=""))
        w.write_results(json_line(state="begun"))
        assert w.apply() == 0
        assert w.tags("r1") == "component" and w.states() == {"r1": "done"}

    @pytest.mark.parametrize(("found", "wrote", "live"), [("dish", "component", ()), ("", "dish", C),
                                                          ("", "dish", BOTH), ("dish", "dish+component", C)])
    def test_a_begun_recipe_a_cook_has_changed_is_left_alone(self, w, caplog, found, wrote, live):
        caplog.set_level(logging.INFO)
        w.add(_recipe("r1"))
        w.set_tags("r1", *live)
        w.write_plan(plan_line(D, C, detected="", kind=""))
        w.write_results(json_line(state="begun", found=found, wrote=wrote))
        assert w.apply() == 0
        assert w.tags("r1") == " ".join(sorted(live)) and w.states() == {"r1": "skipped"}
        assert "skipped: recipe r1" in caplog.text

    def test_a_begun_recipe_that_is_gone_is_recorded_gone(self, w):
        w.write_plan(plan_line())
        w.write_results(json_line(state="begun"))
        assert w.apply() == 0
        assert w.states() == {"r1": "gone"}

    def test_a_done_recipe_is_never_written_again(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "dish"))
        w.write_plan(plan_line(D, C, detected="", kind=""))
        w.apply()
        w.set_tags("r1", "dish", "component")  # the cook's own choice, afterwards
        assert w.apply() == 0
        assert w.tags("r1") == "component dish"

    def test_a_run_resumed_after_a_torn_line_leaves_a_readable_file(self, w):
        w.add(_recipe("r1"), _recipe("r2"))
        w.link(_link("r1", "component"), _link("r2", "dish"))
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(D, C, "r2", "", ""))
        w.write_results(json_line("r1"), json_line("r2", "begun")[:40])
        assert w.apply() == 0
        assert w.states() == {"r1": "done", "r2": "done"} and w.tags("r2") == "component"
        assert w.apply() == 0  # and it can be read a third time

    def test_the_other_states_write_nothing_and_are_listed(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.add(_recipe("cook"), _recipe("edited", used_as_detected="component"))
        w.link(_link("cook", "component"), _link("edited", "component"))
        w.write_plan(*[plan_line(D, BOTH, rid, "", "") for rid in ("cook", "edited", "missing")])
        assert w.apply() == 0
        assert w.states() == {"cook": "skipped", "edited": "rejudge", "missing": "gone"}
        assert w.tags("cook") == w.tags("edited") == "component"
        assert all(rid in caplog.text for rid in ("cook", "edited", "missing")) and "Stock" not in caplog.text

    def test_a_results_file_of_another_plan_is_refused(self, w):
        w.add(_recipe("r1"))
        w.write_plan(plan_line())
        w.write_results(json_line("other"))
        with pytest.raises(SystemExit, match="other"):
            w.apply()
        assert w.tags("r1") == ""

    def test_apply_refuses_a_plan_line_whose_recipe_is_not_that_users(self, w, caplog):
        w.add(_recipe("r1", "u2"), _recipe("r2"))
        w.link(_link("r1", "dish", "u2"), _link("r2", "dish"))
        before = [r for r in w.db.tables["recipe_categories"] if r["recipe_id"] == "r1"]
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(D, C, "r2", "", ""))
        assert w.apply() == 1
        assert [r for r in w.db.tables["recipe_categories"] if r["recipe_id"] == "r1"] == before
        assert w.states() == {"r2": "done"} and "r1" in caplog.text

    def test_a_link_another_account_made_is_neither_read_nor_dropped(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "dish", by="u2"), _link("r1", "component"))
        w.write_plan(plan_line(C, C, detected="", kind=""))
        assert w.apply() == 0
        assert w.tags("r1") == "component dish@u2"

    def test_a_tag_another_accounts_link_blocks_does_not_cost_the_recipe_its_old_one(self, w):
        """One link per recipe and category: adding beside the other account's would silently do nothing."""
        w.add(_recipe("r1"))
        w.link(_link("r1", "component", by="u2"), _link("r1", "dish"))
        w.write_plan(plan_line(D, C, detected="", kind=""))
        assert w.apply() == 1
        assert w.tags("r1") == "component@u2 dish" and w.states() == {}

    def test_an_account_without_both_role_rows_is_listed_and_skipped(self, w, caplog):
        w.db.tables["categories"] = _roles("u1")
        w.add(_recipe("r1"), _recipe("r2", "u2"))
        w.write_plan(plan_line(D, C, "r2", "", "", "u2"), plan_line((), C, "r1", "", ""))
        assert w.apply() == 1
        assert w.states() == {"r1": "done"} and "u2" in caplog.text

    def test_user_id_applies_one_accounts_lines(self, w):
        w.add(_recipe("r1"), _recipe("r2", "u2"))
        w.write_plan(plan_line((), C, "r1", "", ""), plan_line((), C, "r2", "", "", "u2"))
        assert w.apply() == 0 and w.states() == {"r1": "done", "r2": "done"}
        assert w.apply(results="one.jsonl", who=("--user-id", "u2")) == 0
        assert w.states("one.jsonl") == {"r2": "done"}
        with pytest.raises(SystemExit, match="u9"):
            w.apply(who=("--user-id", "u9"))


class TestACookActsWhileTheAccountIsBeingWritten:
    """r2 is changed while r1, before it in the same account, is being written."""

    def _two(self, w, now=D, proposed=C) -> None:
        w.add(_recipe("r1"), _recipe("r2"))
        for rid in ("r1", "r2"):
            w.set_tags(rid, *now)
        w.write_plan(plan_line(now, proposed, "r1", "", ""), plan_line(now, proposed, "r2", "", ""))

    def test_apply_leaves_the_cooks_tags(self, w):
        self._two(w)
        w.while_writing("r1", lambda: w.set_tags("r2", "dish", "component"))
        assert w.apply() == 0
        assert (w.tags("r1"), w.tags("r2")) == ("component", "component dish")
        assert w.states() == {"r1": "done", "r2": "skipped"}

    def test_undo_leaves_the_cooks_tags(self, w):
        self._two(w, D, BOTH)
        assert w.apply() == 0
        w.while_writing("r1", lambda: w.set_tags("r2", "component"))  # the undo would drop their only tag
        assert w.undo() == 0
        assert (w.tags("r1"), w.tags("r2")) == ("dish", "component")
        assert w.states("undo.jsonl") == {"r1": "done", "r2": "skipped"}

    @pytest.mark.parametrize("command", ["apply", "undo"])
    def test_a_begun_recipe_is_read_again_too(self, w, command):
        self._two(w)
        begun = json_line("r2", "begun")
        if command == "apply":
            w.write_results(begun)
        else:
            w.set_tags("r1", "component")
            w.set_tags("r2", "component")
            w.write_results(json_line("r1"), json_line("r2"))
            w.write_results(json_line("r2", "begun", found="component", wrote="dish"), name="undo.jsonl")
        w.while_writing("r1", lambda: w.set_tags("r2"))
        assert getattr(w, command)() == 0
        assert w.tags("r2") == ""
        assert w.states("results.jsonl" if command == "apply" else "undo.jsonl")["r2"] == "skipped"

    def test_a_skipped_verdict_rests_on_the_tags_it_is_recorded_for(self, w):
        self._two(w, D, BOTH)
        w.set_tags("r2", "component")
        w.while_writing("r1", lambda: w.set_tags("r2", "dish"))
        assert w.apply() == 0
        assert w.tags("r2") == "component dish" and w.states()["r2"] == "done"

    def test_what_is_recorded_as_found_is_what_was_there(self, w):
        self._two(w, D, BOTH)
        w.while_writing("r1", lambda: w.set_tags("r2", "dish", "component"))
        assert w.apply() == 0
        assert fold(read_results(w.path("results.jsonl")))["r2"].found == BOTH

    def test_a_recipe_deleted_meanwhile_is_gone(self, w):
        self._two(w)
        w.while_writing("r1", lambda: w.db.tables["recipes"].pop())
        assert w.apply() == 0
        assert w.states() == {"r1": "done", "r2": "gone"}

    def test_a_recipe_that_cannot_be_read_again_fails_alone(self, w, caplog):
        self._two(w)

        def fail(table, filters):
            if filters.get("recipe_id") == "r1":
                raise APIError({"message": "timeout", "code": "57014"})

        w.db.about_to_read = fail
        assert w.apply() == 1
        assert (w.tags("r1"), w.tags("r2")) == ("dish", "component")
        assert w.states() == {"r2": "done"} and "r1" in caplog.text


class TestWhatStopsARun:
    """r1 fails; r2 in the same account and r3 in the next one come after it."""

    def _failing(self, w, place: str, error: Exception) -> None:
        w.add(_recipe("r1"), _recipe("r2"), _recipe("r3", "u2"))
        w.link(_link("r1", "dish"), _link("r2", "dish"), _link("r3", "dish", "u2"))
        w.write_plan(*[plan_line(D, C, rid, "", "", user) for rid, user in (("r1", "u1"), ("r2", "u1"), ("r3", "u2"))])

        def read(table, filters):
            if (place, table) == ("account", "categories") and filters["user_id"] == "u1":
                raise error
            if place == "recipe" and filters.get("id") == "r1":
                raise error

        def write(op, row):
            if place == "write" and row["recipe_id"] == "r1":
                raise error

        w.db.about_to_read, w.db.about_to_write = read, write

    def _mend(self, w) -> None:
        w.db.about_to_read = lambda table, filters: None
        w.db.about_to_write = lambda op, row: None

    @pytest.mark.parametrize("error", [APIError({"message": "Bad Gateway", "code": "502"}), httpx.ReadTimeout("")])
    @pytest.mark.parametrize("place", ["account", "recipe", "write"])
    def test_an_outage_is_listed_and_the_run_goes_on(self, w, caplog, place, error):
        self._failing(w, place, error)
        assert w.apply() == 1
        assert w.tags("r3") == "component" and w.tags("r2") == ("dish" if place == "account" else "component")
        assert w.tags("r1") == "dish"
        listed = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len(listed) == 1 and type(error).__name__ in listed[0]
        assert ("account u1" if place == "account" else "recipe r1") in listed[0]
        self._mend(w)
        assert w.apply() == 0 and {w.tags(rid) for rid in ("r1", "r2", "r3")} == {"component"}

    @pytest.mark.parametrize("error", [KeyError("used_as"), TypeError("oops"), AssertionError()])
    @pytest.mark.parametrize("place", ["account", "recipe", "write"])
    def test_a_programming_error_stops_the_run_and_a_re_run_finishes(self, w, place, error):
        self._failing(w, place, error)
        with pytest.raises(type(error)):
            w.apply()
        assert w.tags("r3") == "dish"
        self._mend(w)
        assert w.apply() == 0 and {w.tags(rid) for rid in ("r1", "r2", "r3")} == {"component"}


class TestUndo:
    def _applied(self, w, now=D, proposed=C) -> None:
        w.add(_recipe("r1"))
        w.set_tags("r1", *now)
        w.write_plan(plan_line(now, proposed, detected="", kind=""))
        assert w.apply() == 0

    @pytest.mark.parametrize(("now", "proposed"), [(D, C), ((), BOTH), (BOTH, D)])
    def test_undo_restores_what_was_found(self, w, now, proposed):
        self._applied(w, now, proposed)
        assert w.undo() == 0
        assert w.tags("r1") == " ".join(sorted(now)) and w.states("undo.jsonl") == {"r1": "done"}

    def test_undo_leaves_a_recipe_a_cook_changed(self, w):
        self._applied(w)
        w.set_tags("r1", "dish", "component")
        assert w.undo() == 0
        assert w.tags("r1") == "component dish" and w.states("undo.jsonl") == {"r1": "skipped"}

    @pytest.mark.parametrize("killed_at", ["add", "drop"])
    def test_undo_restores_a_recipe_the_apply_left_half_written(self, w, killed_at):
        def kill(op, row):
            if op == killed_at:
                raise Killed

        w.db.about_to_write = kill
        with pytest.raises(Killed):
            self._applied(w)
        w.db.about_to_write = lambda op, row: None
        assert w.undo() == 0
        assert w.tags("r1") == "dish" and w.states("undo.jsonl") == {"r1": "done"}

    def test_an_undo_cut_short_is_finished_and_not_repeated(self, w):
        self._applied(w)

        def kill(op, row):
            if op == "drop":
                raise Killed

        w.db.about_to_write = kill
        with pytest.raises(Killed):
            w.undo()
        w.db.about_to_write = lambda op, row: None
        assert w.undo() == 0 and w.tags("r1") == "dish"
        w.set_tags("r1", "component")  # what apply wrote, chosen by the cook this time
        assert w.undo() == 0 and w.tags("r1") == "component"

    def test_an_undo_cut_short_leaves_a_recipe_a_cook_has_changed_since(self, w):
        w.add(_recipe("r1"))
        w.write_results(json_line("r1"))
        w.write_results(json_line("r1", "begun", found="component", wrote="dish"), name="undo.jsonl")
        assert w.undo() == 0
        assert w.tags("r1") == "" and w.states("undo.jsonl") == {"r1": "skipped"}

    def test_undo_takes_only_what_was_written(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "component"))
        w.write_results(json_line("r1", "skipped", found="component", wrote=None))
        assert w.undo() == 0
        assert w.states("undo.jsonl") == {} and w.tags("r1") == "component"

    def _undone_after_a_kill(self, w) -> None:
        """An apply of two recipes killed between r1's add and its drop, then undone."""
        w.add(_recipe("r1"), _recipe("r2"))
        w.link(_link("r1", "dish"), _link("r2", "dish"))
        w.write_plan(plan_line(D, C, "r1", "", ""), plan_line(D, C, "r2", "", ""))

        def kill(op, row):
            if op == "drop":
                raise Killed

        w.db.about_to_write = kill
        with pytest.raises(Killed):
            w.apply()
        w.db.about_to_write = lambda op, row: None
        assert w.undo() == 0

    def test_an_apply_that_was_undone_does_not_resume(self, w):
        """It would write r2 after the undo, and running the undo again would pass over it."""
        self._undone_after_a_kill(w)
        before = (w.tmp / "results.jsonl").read_bytes()
        with pytest.raises(SystemExit, match="new plan and a new results file"):
            w.apply()
        assert (w.tags("r1"), w.tags("r2")) == ("dish", "dish")
        assert (w.tmp / "results.jsonl").read_bytes() == before
        assert w.undo() == 0 and w.tags("r1") == "dish"

    def test_undo_marks_the_results_file_once_and_before_it_writes(self, w):
        self._applied(w)
        results = w.tmp / "results.jsonl"
        before, seen = results.read_bytes(), []
        w.db.about_to_write = lambda op, row: seen.append(results.read_bytes())
        assert w.undo() == 0 and w.undo() == 0
        after = results.read_bytes()
        assert after.startswith(before) and seen == [after, after]
        assert [json.loads(line) for line in after[len(before):].splitlines()] == [
            {"state": "undone", "undo": str((w.tmp / "undo.jsonl").resolve())}]

    def test_a_second_undo_file_is_refused(self, w):
        self._undone_after_a_kill(w)
        before = (w.tmp / "results.jsonl").read_bytes()
        with pytest.raises(SystemExit, match="undo.jsonl"):
            w.undo(out="other.jsonl")
        assert not (w.tmp / "other.jsonl").exists() and (w.tmp / "results.jsonl").read_bytes() == before

    def test_an_undo_that_is_refused_leaves_no_mark(self, w):
        self._applied(w)
        before = (w.tmp / "results.jsonl").read_bytes()
        w.write_results(json_line("stranger"), name="undo.jsonl")
        with pytest.raises(SystemExit, match="stranger"):
            w.undo()
        assert (w.tmp / "results.jsonl").read_bytes() == before

    def test_the_mark_is_readable_after_a_torn_line(self, w):
        w.add(_recipe("r1"))
        w.link(_link("r1", "component"))
        w.write_results(json_line("r1"), json_line("r2", "begun")[:40])
        assert w.undo() == 0 and w.undo() == 0
        assert w.tags("r1") == "dish" and w.states() == {"r1": "done"}

    def test_undo_does_not_keep_its_states_in_the_results_file(self, w):
        self._applied(w)
        with pytest.raises(SystemExit, match="another file"):
            w.undo(out="results.jsonl")

    def test_undo_needs_a_results_file(self, w):
        with pytest.raises(SystemExit, match="absent.jsonl"):
            w.undo(results="absent.jsonl")


class TestSample:
    def test_sample_judges_twice_and_counts_what_differed(self, w, caplog, monkeypatch):
        caplog.set_level(logging.INFO)
        w.add(_recipe("r1"), _recipe("r2", "u2"), _recipe("r3"), _recipe("cook", used_as="dish"))
        before = copy.deepcopy(w.db.tables)
        answer, seen = w.model.create, set()

        def second_thoughts(**kw):
            title = json.loads(kw["questions"]["q0"]["instructions"].split("\nRecipe: ", 1)[1])["title"]
            w.model.chances["T r2"] = (0.4, 0.8) if title in seen else (0.9, 0.1)
            seen.add(title)
            return answer(**kw)

        monkeypatch.setattr(w.model, "create", second_thoughts)
        (w.tmp / "ids.txt").write_text("r2\n\nr1\ncook\nr2\n", encoding="utf-8")
        assert w.run("sample", "--recipes", w.path("ids.txt"), "--out", w.path("s.csv")) == 0
        with open(w.path("s.csv"), newline="", encoding="utf-8") as f:
            rows = {r["recipe_id"]: r for r in csv.DictReader(f)}
        assert set(rows) == {"r1", "r2", "cook"}
        r2 = rows["r2"]
        assert (r2["roles_proposed"], r2["p_dish"], r2["roles_proposed_2"], r2["p_dish_2"], r2["p_component_2"]) == (
            "dish", "0.9", "component", "0.4", "0.8")
        assert (rows["cook"]["roles_proposed"], rows["cook"]["p_dish"], rows["cook"]["p_dish_2"]) == ("dish", "", "")
        assert "1 of 2 answers differed" in caplog.text and "T r" not in caplog.text
        assert w.db.tables == before

    def test_an_id_that_is_not_there_is_listed(self, w, caplog):
        w.add(_recipe("r1"))
        (w.tmp / "ids.txt").write_text("r1\nnowhere\n", encoding="utf-8")
        assert w.run("sample", "--recipes", w.path("ids.txt"), "--out", w.path("s.csv")) == 1
        assert "nowhere" in caplog.text


class TestTheFilesARunIsGiven:
    def _ready(self, w) -> None:
        w.add(_recipe("r1"))
        w.link(_link("r1", "dish"))
        w.write_plan(plan_line(D, C, detected="", kind=""))

    @pytest.mark.parametrize("content", [b"a letter to a friend", b"recipe_id,title", b'{"other": 1', b"\x00\x01"])
    @pytest.mark.parametrize("command", ["apply", "undo"])
    def test_a_file_that_is_not_ours_is_refused_untouched(self, w, command, content):
        self._ready(w)
        name = "results.jsonl" if command == "apply" else "undo.jsonl"
        w.write_results(json_line())
        (w.tmp / name).write_bytes(content)
        with pytest.raises(SystemExit, match=name):
            getattr(w, command)()
        assert (w.tmp / name).read_bytes() == content and w.tags("r1") == "dish"

    @pytest.mark.parametrize("command", ["plan", "sample"])
    def test_an_output_that_is_already_there_is_refused_untouched(self, w, command):
        self._ready(w)
        (w.tmp / "ids.txt").write_text("r1", encoding="utf-8")
        before = (w.tmp / "plan.csv").read_bytes()  # the plan the owner approved, say
        args = ("--recipes", w.path("ids.txt")) if command == "sample" else ()
        with pytest.raises(SystemExit, match="plan.csv"):
            w.run(command, *args, "--out", w.path("plan.csv"))
        assert (w.tmp / "plan.csv").read_bytes() == before and w.model.batches == []

    def test_a_results_file_is_started_only_with_new(self, w):
        self._ready(w)
        args = ("--plan", w.path("plan.csv"), "--results", w.path("results.jsonl"))
        with pytest.raises(SystemExit, match="--new"):
            w.run("apply", *args)
        assert not (w.tmp / "results.jsonl").exists() and w.tags("r1") == "dish"
        assert w.run("apply", *args, "--new") == 0
        before = (w.tmp / "results.jsonl").read_bytes()
        with pytest.raises(SystemExit, match="--new"):
            w.run("apply", *args, "--new")
        assert (w.tmp / "results.jsonl").read_bytes() == before
        assert w.run("apply", *args) == 0

    def test_an_undo_file_is_started_only_with_new(self, w):
        self._ready(w)
        w.apply()
        before = (w.tmp / "results.jsonl").read_bytes()
        args = ("--results", w.path("results.jsonl"), "--out", w.path("undo.jsonl"))
        with pytest.raises(SystemExit, match="--new"):
            w.run("undo", *args)
        assert not (w.tmp / "undo.jsonl").exists() and (w.tmp / "results.jsonl").read_bytes() == before
        assert w.run("undo", *args, "--new") == 0
        with pytest.raises(SystemExit, match="--new"):
            w.run("undo", *args, "--new")
        assert w.run("undo", *args) == 0

    def test_a_run_killed_before_its_first_record_is_gone_on_with(self, w):
        self._ready(w)
        (w.tmp / "results.jsonl").write_bytes(b"")
        assert w.apply() == 0 and w.tags("r1") == "component"

    def test_a_csv_that_cannot_be_read_is_a_message_and_not_a_traceback(self, w):
        self._ready(w)
        with open(w.path("plan.csv"), "a", encoding="utf-8") as f:
            f.write('u1,r2,"never closed')
        with pytest.raises(SystemExit, match="plan.csv"):
            w.apply()

    def test_the_repair_marks_and_the_cooks_answers_are_counted(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.add(_recipe("r1", used_as="dish"), _recipe("r2", used_as="component"), _recipe("fixed", used_as="component"))
        w.link(_link("r1", "dish"))
        w.plan()
        assert "1 repaired marks" in caplog.text and "cooks' answers: 2" in caplog.text
        caplog.clear()
        w.apply()
        assert "1 repaired marks" in caplog.text and "cooks' answers: 2" in caplog.text


class TestTheCommandLine:
    def test_every_command_but_undo_needs_the_repair_file(self, w):
        for args in (["plan", "--out", "x"], ["apply", "--plan", "x", "--results", "y"],
                     ["sample", "--recipes", "x", "--out", "y"]):
            with pytest.raises(SystemExit):
                judge_roles.main(["--all-users", *args])

    def test_a_folder_that_is_not_there_is_refused_before_anything_is_asked(self, w):
        w.add(_recipe("r1"))
        with pytest.raises(SystemExit, match="folder"):
            w.plan(out="nowhere/plan.csv")
        assert w.model.batches == []
