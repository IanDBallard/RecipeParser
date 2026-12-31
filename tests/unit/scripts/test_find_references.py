"""The pass over existing libraries for lines that name a recipe by its place (scripts/find_references.py), with
no model or network.

What it shares with the variations' pass is tested in test_find_variations.py too; here it is what differs, and
what must hold for each line by itself: planned, stopped, resumed and undone.
"""
from __future__ import annotations

import copy
import json
import logging
import unicodedata
from typing import Any, Callable, Dict, List, Tuple

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser.core.place_references import MAX_LINE_CHARS, reference_id
from recipeparser.decisions import DecisionsAPIError
from scripts import category_links, find_references, find_variations, results_file, suggestion_pass
from scripts.reference_plan import PLAN_COLUMNS, PlanLine, parse_record, read_plan
from scripts.results_file import fold, write_csv
from tests.unit.scripts.test_find_variations import World as VariationWorld
from tests.unit.scripts.test_find_variations import _recipe

FISH, SAUCE, RICE = "1 fish", "The preceding sauce", "2 cups of the preceding rice"
S, R = (reference_id("u1", "b", line) for line in (SAUCE, RICE))


def _line(text: str = SAUCE, target: str = "a", rid: str = "b", user: str = "u1") -> PlanLine:
    return PlanLine(user, rid, f"T {rid}", text, target, f"T {target}", "0.9", "0.8", "0.7")


def _row(text: str = SAUCE, target: str = "a", rid: str = "b", user: str = "u1") -> Dict[str, Any]:
    return {"id": reference_id(user, rid, text), "user_id": user, "recipe_id": rid, "line_text": text,
            "target_id": target}


def _json_line(key: str, state: str, target: str = "a", rid: str = "b", user: str = "u1") -> str:
    return json.dumps({"recipe_id": rid, "user_id": user, "id": key, "target_id": target, "state": state}) + "\n"


class World(VariationWorld):
    """The variations' world, with this script and its table."""

    def __init__(self, tmp_path, monkeypatch) -> None:
        super().__init__(tmp_path, monkeypatch)
        self.db.tables["recipe_uses_suggested"] = []

    def run(self, command: str, *args: str, who: Tuple[str, ...] = ("--all-users",)) -> int:
        return find_references.main([*who, command, *args])

    def library(self, user: str = "u1", **fish: Any) -> None:
        """A sauce ``a``, a rice ``r`` and a fish ``b`` that uses both, as another account's with its name after."""
        end = "" if user == "u1" else user
        self.add(_recipe(f"a{end}", "White Sauce", user), _recipe(f"r{end}", "Boiled Rice", user),
                 _recipe(f"b{end}", "Poached Fish", user, **{"ingredient_lines": [FISH, SAUCE, RICE], **fish}))
        self.model.references = {"Poached Fish": {SAUCE: "White Sauce", RICE: "Boiled Rice"}}

    def ready(self) -> None:
        """The same recipes, and the plan that says so."""
        self.library()
        self.write_plan(_line(SAUCE, "a"), _line(RICE, "r"))

    def applied(self) -> None:
        self.ready()
        assert self.apply() == 0

    def write_plan(self, *lines: PlanLine) -> None:
        write_csv(self.path("plan.csv"), PLAN_COLUMNS, [line.row() for line in lines])

    def pairs(self, name: str = "plan.csv") -> List[Tuple[str, str, str]]:
        return [(line.recipe_id, line.line, line.target_id) for line in read_plan(self.path(name))]

    def states(self, name: str = "results.jsonl") -> Dict[str, str]:
        command = "undo references" if name.startswith("undo") else "apply references"
        return {key: r.state for key, r in
                fold(results_file.read_results(self.path(name), parse_record, command)).items()}

    def write_results(self, *lines: str, name: str = "results.jsonl") -> None:
        (self.tmp / name).write_bytes(("".join(['{"command": "apply references"}\n', *lines])).encode("utf-8"))

    @property
    def rows(self) -> List[Dict[str, Any]]:
        return self.db.tables["recipe_uses_suggested"]

    def suggest(self, *rows: Dict[str, Any]) -> None:
        self.rows.extend(rows)

    def replace(self, row: Dict[str, Any]) -> None:
        self.rows[:] = [r for r in self.rows if r["id"] != row["id"]] + [row]

    def edit(self, *lines: str) -> None:
        """The cook edits the fish's ingredients."""
        next(r for r in self.db.tables["recipes"] if r["id"] == "b")["ingredient_lines"] = list(lines)

    def delete_recipe(self, rid: str) -> None:
        self.db.tables["recipes"][:] = [r for r in self.db.tables["recipes"] if r["id"] != rid]
        self.rows[:] = [r for r in self.rows if rid not in (r["recipe_id"], r["target_id"])]

    def asked(self, step: str) -> List[List[str]]:
        return [about for name, about in self.model.asked if name == step]


@pytest.fixture
def w(tmp_path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


class TestPlan:
    def test_plan_writes_a_line_for_each_reference_with_a_target_and_no_data(self, w):
        w.library()
        w.model.references["Poached Fish"]["1 fish"] = None  # a result of no recipe here
        before = copy.deepcopy(w.db.tables)
        w.db.about_to_write = lambda op, row: pytest.fail("wrote to the database")
        assert w.plan() == 0
        assert w.db.tables == before and w.db.writes == [] and w.db.rpcs == []
        assert read_plan(w.path("plan.csv")) == [
            PlanLine("u1", "b", "Poached Fish", SAUCE, "a", "White Sauce", "0.9", "0.9", "0.9"),
            PlanLine("u1", "b", "Poached Fish", RICE, "r", "Boiled Rice", "0.9", "0.9", "0.9")]
        assert (w.tmp / "plan.csv").read_text(encoding="utf-8").splitlines()[0] == (
            "user_id,recipe_id,title,line,target_id,target_title,p_recipe,p_line,p_target")

    def test_a_recipe_with_one_suggested_line_and_one_without_is_asked_about_the_second(self, w):
        w.library(ingredient_lines=[SAUCE, RICE])
        w.suggest(_row(SAUCE))
        assert w.plan() == 0
        assert w.asked("uses_lines") == [[RICE]] and w.asked("uses_recipe") == [[RICE]]
        assert w.pairs() == [("b", RICE, "r")]

    def test_a_recipe_whose_every_line_has_a_row_is_not_judged(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.library(ingredient_lines=[SAUCE, " ", RICE, "x" * (MAX_LINE_CHARS + 1)])
        w.suggest(_row(SAUCE), _row(RICE, "z"))
        assert w.plan() == 0
        assert w.asked("uses_judge") == [["White Sauce", "Boiled Rice"]] and w.pairs() == []
        assert "2 asked" in caplog.text and "1 with no line left to ask" in caplog.text

    def test_a_reworded_line_is_asked_about(self, w):
        w.library(ingredient_lines=[SAUCE])
        w.suggest(_row("The previous sauce"))
        assert w.plan() == 0 and w.pairs() == [("b", SAUCE, "a")]

    def test_another_accounts_row_does_not_stand_for_this_one(self, w):
        w.library(ingredient_lines=[SAUCE])
        w.suggest(_row(SAUCE, user="u2"))
        assert w.plan() == 0 and w.pairs() == [("b", SAUCE, "a")]

    @pytest.mark.parametrize(("changes", "pending", "count"), [
        ({"source_key": None}, False, "1 left out"),
        ({"copied_from_recipe_id": "x"}, False, "1 left out"),
        ({"ingredient_lines": []}, False, "1 left out"),
        ({}, True, "1 still to be translated"),
    ], ids=["no source", "received", "no ingredients", "to be translated"])
    def test_what_is_not_asked_about_is_left_out_and_counted(self, w, caplog, changes, pending, count):
        caplog.set_level(logging.INFO)
        w.library(**changes)
        if pending:
            w.db.tables["recipe_originals"].append({"id": "b", "user_id": "u1", "delivery": "pending"})
        assert w.plan() == 0
        assert w.asked("uses_judge") == [["White Sauce", "Boiled Rice"]] and w.pairs() == []
        assert count in caplog.records[-1].getMessage()

    def test_a_recipe_whose_translation_has_landed_is_asked_about(self, w):
        w.library()
        w.db.tables["recipe_originals"].append({"id": "b", "user_id": "u1", "delivery": "done"})
        assert w.plan() == 0 and len(w.pairs()) == 2

    def test_what_waits_for_its_translation_is_read_a_hundred_at_a_time(self, w):
        w.add(*(_recipe(f"r{n:03}") for n in range(150)))
        w.db.tables["recipe_originals"].append({"id": "r149", "user_id": "u1", "delivery": "pending"})
        read = []
        w.db.about_to_read = lambda table, filters: read.append(filters) if table == "recipe_originals" else None
        assert w.plan() == 0
        assert [len(filters["id"]) for filters in read] == [100, 50]
        assert sum(map(len, w.asked("uses_judge"))) == 149

    def test_an_account_whose_waiting_translations_cannot_be_read_is_not_asked_about(self, w, caplog):
        w.library()
        w.library("u2")

        def fail(table, filters):
            if table == "recipe_originals" and filters["user_id"] == "u1":
                raise APIError({"message": SAUCE, "code": "57014"})

        w.db.about_to_read = fail
        assert w.plan() == 1
        assert {rid for rid, _, _ in w.pairs()} == {"bu2"} and "account u1 skipped" in caplog.text
        assert "sauce" not in caplog.text

    def test_the_rows_already_there_are_read_past_one_page(self, w, monkeypatch):
        monkeypatch.setattr(category_links, "PAGE", 2)
        w.db.max_rows = 2
        texts = sorted((f"The preceding sauce {n}" for n in range(5)), key=lambda text: reference_id("u1", "b", text))
        w.library(ingredient_lines=[*texts, RICE])
        w.suggest(*(_row(text) for text in texts))
        assert w.plan() == 0
        assert w.asked("uses_lines") == [[RICE]] and w.pairs() == [("b", RICE, "r")]

    def test_the_same_line_twice_is_one_plan_line(self, w):
        w.library(ingredient_lines=[SAUCE, FISH, SAUCE])
        assert w.plan() == 0
        assert w.asked("uses_lines") == [[SAUCE, FISH]] and w.pairs() == [("b", SAUCE, "a")]

    def test_the_target_is_of_the_same_cook_and_source(self, w):
        w.add(_recipe("x", "White Sauce", "u2"), _recipe("y", "White Sauce", source_key="book:other"),
              _recipe("z", "Veal"), _recipe("b", "Poached Fish", ingredient_lines=[SAUCE]))
        w.model.references = {"Poached Fish": {SAUCE: "White Sauce"}}
        assert w.plan() == 0
        assert w.asked("uses_recipe") == [[SAUCE]] and w.pairs() == []

    def test_it_prints_counts_and_never_a_title_or_a_line(self, w, caplog):
        caplog.set_level(logging.DEBUG)
        w.library()
        w.model.references["Poached Fish"][FISH] = None
        w.add(_recipe("bad", "Fish Unread", ingredient_lines=SAUCE), _recipe("e", "Fish Unsourced", source_key=None))
        assert w.plan() == 1  # bad
        assert ("account u1: 3 asked, 1 with such a line, 3 lines found, 2 with a target, 1 without, "
                "0 with no line left to ask, 0 still to be translated, 1 left out, 1 failed") in caplog.text
        assert "2 lines; 3 asked" in caplog.records[-1].getMessage() and "bad" in caplog.text
        assert not any(word in caplog.text.lower() for word in ("fish", "sauce", "rice"))

    def test_an_account_with_ai_off_is_not_read(self, w):
        w.library()
        w.library("u2")
        w.pause("u2")
        assert w.plan() == 0 and {rid for rid, _, _ in w.pairs()} == {"bu2"}


class TestTheModelFails:
    def test_only_the_recipe_a_refused_ten_is_refused_for_is_left_out(self, w, caplog):
        w.library(ingredient_lines=[SAUCE])
        w.add(_recipe("c", "Blocked"))
        answer = w.model.create

        def refuse(**kw):
            if any("Blocked" in q["instructions"] for q in kw["questions"].values()):
                raise DecisionsAPIError(400, "blocked")
            return answer(**kw)

        w.model.create = refuse
        assert w.plan() == 1
        assert w.pairs() == [("b", SAUCE, "a")]
        assert w.asked("uses_judge") == [["White Sauce"], ["Poached Fish"], ["Boiled Rice"]]
        assert [r.getMessage().split(": ")[-1] for r in caplog.records if r.levelno == logging.ERROR] == ["c"]

    def test_a_question_about_the_lines_that_fails_twice_costs_its_recipe(self, w, caplog):
        w.library()
        w.model.errors = [None, *[DecisionsAPIError(500, SAUCE)] * 2]
        assert w.plan() == 1
        assert w.pairs() == [] and "sauce" not in caplog.text
        assert [r.getMessage().split(": ")[-1] for r in caplog.records if r.levelno == logging.ERROR] == ["b"]

    def test_a_target_that_is_not_answered_is_listed_and_its_line_is_asked_about_at_the_next_run(self, w, caplog):
        caplog.set_level(logging.INFO)
        w.library()
        w.model.errors = [None, None, *[DecisionsAPIError(500, SAUCE)] * 2]
        assert w.plan() == 1
        assert w.pairs() == [("b", RICE, "r")]
        [listed] = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert S in listed and listed.endswith(": b") and "sauce" not in caplog.text
        assert "2 lines found, 1 with a target, 0 without" in caplog.text
        assert "1 failed" in caplog.records[-1].getMessage()
        assert w.apply() == 0
        w.model.asked.clear()
        assert w.plan("plan2.csv") == 0
        assert w.asked("uses_lines") == [[FISH, SAUCE]] and w.pairs("plan2.csv") == [("b", SAUCE, "a")]

    def test_a_request_that_fails_once_is_asked_again(self, w):
        w.library()
        busy = DecisionsAPIError(503, "")
        w.model.errors = [busy, None, busy, None, busy]
        assert w.plan() == 0
        assert len(w.pairs()) == 2 and len(w.pauses) == 3


class TestApply:
    def test_apply_suggests_what_the_plan_says(self, w):
        w.library()
        w.library("u2")
        w.write_plan(_line(SAUCE, "a"), _line(RICE, "r"), _line(SAUCE, "au2", "bu2", "u2"))
        assert w.apply() == 0
        assert w.rows == [_row(SAUCE, "a"), _row(RICE, "r"), _row(SAUCE, "au2", "bu2", "u2")]
        assert set(w.states().values()) == {"done"} and w.model.calls == []

    def test_the_results_file_holds_ids_and_states_alone(self, w):
        w.applied()
        assert (w.tmp / "results.jsonl").read_text("utf-8") == '{"command": "apply references"}\n' + "".join(
            _json_line(key, state, target) for key, target in ((S, "a"), (R, "r")) for state in ("begun", "done"))

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_two_lines_of_one_recipe_are_planned_stopped_resumed_and_undone_each_by_itself(self, w, at):
        written = at == "after the write"
        w.library()
        assert w.plan() == 0
        w.killed(w.apply, at)
        assert w.states() == {S: "begun"} and w.rows == ([_row(SAUCE, "a")] if written else [])
        assert w.apply() == 0
        assert w.states() == {S: "done", R: "done"} and w.rows == [_row(SAUCE, "a"), _row(RICE, "r")]
        w.killed(w.undo, at)
        assert w.states("undo.jsonl") == {S: "begun"}
        assert w.rows == [*([] if written else [_row(SAUCE, "a")]), _row(RICE, "r")]
        assert w.undo() == 0
        assert w.states("undo.jsonl") == {S: "done", R: "done"} and w.rows == []

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_the_undo_of_an_apply_that_was_killed_takes_only_the_line_it_wrote(self, w, at):
        w.ready()
        w.killed(w.apply, at)
        w.suggest(_row(RICE, "r"))  # the finder's: that apply never began it
        assert w.undo() == 0
        assert w.rows == [_row(RICE, "r")]
        assert w.states("undo.jsonl") == {S: "done" if at == "after the write" else "skipped"}

    @pytest.mark.parametrize("second", [SAUCE, "cr\u00e8me"], ids=["the same", "composed otherwise"])
    def test_a_plan_that_names_one_id_twice_is_refused(self, w, second):
        w.library()
        w.write_plan(_line(unicodedata.normalize("NFD", second)), _line(second))
        with pytest.raises(SystemExit, match="line 2 .* second one") as refused:
            w.apply()
        assert second not in str(refused.value) and w.rows == [] and not (w.tmp / "results.jsonl").exists()

    @pytest.mark.parametrize("line", [
        _line(rid=""), _line(user=""), _line(target=""), _line(" "), _line("x" * (MAX_LINE_CHARS + 1)),
        _line(target="b"),
    ], ids=["no recipe", "no account", "no target", "blank", "too long", "itself"])
    def test_a_bad_plan_line_is_refused(self, w, line):
        w.write_plan(line)
        with pytest.raises(SystemExit, match="line 1"):
            w.apply()

    @pytest.mark.parametrize("missing", ["a", "b"])
    @pytest.mark.parametrize("why", ["deleted", "another cook's"])
    def test_a_recipe_or_target_that_is_gone_or_another_cooks_is_gone(self, w, missing, why):
        w.library()
        w.write_plan(_line())
        if why == "deleted":
            w.delete_recipe(missing)
        else:
            next(r for r in w.db.tables["recipes"] if r["id"] == missing)["user_id"] = "u2"
        w.db.about_to_write = lambda op, row: pytest.fail("wrote")
        assert w.apply() == 0
        assert w.rows == [] and w.states() == {S: "gone"}

    @pytest.mark.parametrize("now", [
        "The sauce of page 12", "2 cups of the preceding sauce", None], ids=["reworded", "another amount", "removed"])
    def test_a_line_the_recipe_no_longer_holds_is_gone(self, w, now):
        w.ready()
        w.edit(FISH, *([now] if now else []), RICE)
        assert w.apply() == 0
        assert w.rows == [_row(RICE, "r")] and w.states() == {S: "gone", R: "done"}
        assert w.undo() == 0 and w.rows == [] and w.states("undo.jsonl") == {R: "done"}

    def test_a_line_altered_in_the_plan_is_gone(self, w):
        w.library()
        w.write_plan(_line(SAUCE + " "), _line(RICE, "r"))
        assert w.apply() == 0
        assert w.rows == [_row(RICE, "r")]
        assert w.states() == {reference_id("u1", "b", SAUCE + " "): "gone", R: "done"}

    def test_a_line_whose_accents_alone_are_composed_otherwise_is_still_there(self, w):
        planned = unicodedata.normalize("NFC", "The preceding cr\u00e8me")
        w.library(ingredient_lines=[unicodedata.normalize("NFD", planned)])
        w.write_plan(_line(planned))
        assert w.apply() == 0 and w.rows == [_row(planned)]

    @pytest.mark.parametrize("at", ["before the write", "after the write"])
    def test_a_line_edited_after_a_kill_is_done_where_its_row_was_written_and_can_be_undone(self, w, at):
        w.ready()
        w.killed(w.apply, at)
        w.edit(FISH, RICE)
        assert w.apply() == 0
        written = at == "after the write"
        assert w.states() == {S: "done" if written else "gone", R: "done"}
        assert w.rows == [*([_row(SAUCE, "a")] if written else []), _row(RICE, "r")]
        assert w.undo() == 0 and w.rows == []

    @pytest.mark.parametrize("column", [json.dumps([SAUCE]), None], ids=["a string", "null"])
    def test_a_recipe_whose_ingredients_are_no_list_any_more_holds_no_line(self, w, caplog, column):
        w.library()
        w.write_plan(_line())
        next(r for r in w.db.tables["recipes"] if r["id"] == "b")["ingredient_lines"] = column
        assert w.apply() == 0 and w.rows == [] and w.states() == {S: "gone"}
        assert "sauce" not in caplog.text

    @pytest.mark.parametrize("target", ["a", "z"])
    def test_a_row_that_appeared_since_the_plan_is_skipped(self, w, target):
        w.ready()
        w.suggest(_row(SAUCE, target))
        assert w.apply() == 0
        assert w.rows == [_row(SAUCE, target), _row(RICE, "r")] and w.states() == {S: "skipped", R: "done"}

    def test_a_row_that_appears_between_the_read_and_the_write_is_skipped_and_never_undone(self, w):
        w.ready()
        self._once(w, S, lambda: w.suggest(_row(SAUCE, "a")))
        assert w.apply() == 0
        assert w.states() == {S: "skipped", R: "done"}
        assert w.undo() == 0 and w.rows == [_row(SAUCE, "a")]

    def test_another_target_after_a_kill_stands(self, w):
        w.ready()
        w.killed(w.apply, "before the write")
        w.suggest(_row(SAUCE, "z"))
        assert w.apply() == 0
        assert w.rows == [_row(SAUCE, "z"), _row(RICE, "r")] and w.states() == {S: "skipped", R: "done"}

    def test_a_done_line_is_never_written_again(self, w):
        w.applied()
        w.rows.clear()
        assert w.apply() == 0 and w.rows == []

    @pytest.mark.parametrize("error", [APIError({"message": SAUCE, "code": "23503"}), httpx.ReadTimeout(SAUCE)])
    @pytest.mark.parametrize("place", ["read", "write"])
    def test_a_database_failure_costs_one_line_until_the_next_run(self, w, caplog, place, error):
        caplog.set_level(logging.INFO)
        w.ready()

        def read(table, filters):
            if place == "read" and filters.get("id") == S:
                raise error

        def write(op, row):
            if place == "write" and row["id"] == S:
                raise error

        w.db.about_to_read, w.db.about_to_write = read, write
        assert w.apply() == 1
        assert w.rows == [_row(RICE, "r")]
        assert w.states() == ({R: "done"} if place == "read" else {S: "begun", R: "done"})
        assert "recipe b" in caplog.text and S in caplog.text and "sauce" not in caplog.text
        assert "now 1 done, 0 skipped, 0 gone; 1 lines FAILED" in caplog.text
        w.db.about_to_read, w.db.about_to_write = (lambda table, filters: None), (lambda op, row: None)
        assert w.apply() == 0
        assert w.rows == [_row(RICE, "r"), _row(SAUCE, "a")] and w.states() == {S: "done", R: "done"}

    @pytest.mark.parametrize("stranger", [
        _json_line("another line", "done"), _json_line(S, "begun", "z"), _json_line(S, "done", user="u2")])
    def test_a_results_file_of_another_plan_is_refused(self, w, stranger):
        w.ready()
        w.write_results(stranger)
        with pytest.raises(SystemExit, match="another run") as refused:
            w.apply()
        assert w.rows == [] and f"recipe b, id {json.loads(stranger)['id']}" in str(refused.value)

    def test_user_id_applies_and_undoes_one_accounts_lines(self, w):
        w.library()
        w.library("u2")
        w.write_plan(_line(), _line(SAUCE, "au2", "bu2", "u2"))
        assert w.apply(who=("--user-id", "u2")) == 0 and [r["user_id"] for r in w.rows] == ["u2"]
        assert w.apply() == 0 and w.undo(who=("--user-id", "u2")) == 0
        assert w.rows == [_row()]

    def _once(self, w, key: str, change: Callable[[], None]) -> None:
        """Have ``change`` happen just before the first write to the row ``key`` lands."""
        def hook(op: str, row: Dict[str, Any]) -> None:
            if row["id"] == key:
                w.db.about_to_write = lambda op, row: None
                change()

        w.db.about_to_write = hook


class TestUndo:
    def test_an_undo_leaves_another_runs_row(self, w):
        w.applied()
        answers = [{"id": "x", "user_id": "u1", "recipe_id": "b", "target_id": "a"}]
        w.db.tables["recipe_uses"] = copy.deepcopy(answers)
        w.replace(_row(SAUCE, "z"))
        assert w.undo() == 0
        assert w.rows == [_row(SAUCE, "z")] and w.states("undo.jsonl") == {S: "skipped", R: "done"}
        assert w.db.tables["recipe_uses"] == answers

    def test_a_row_replaced_between_undos_read_and_its_delete_stays(self, w):
        w.applied()

        def replace(op: str, row: Dict[str, Any]) -> None:
            if row["id"] == S:
                w.db.about_to_write = lambda op, row: None
                w.replace(_row(SAUCE, "z"))

        w.db.about_to_write = replace
        assert w.undo() == 0
        assert w.rows == [_row(SAUCE, "z")] and w.states("undo.jsonl") == {S: "skipped", R: "done"}

    def test_the_delete_names_the_id_the_account_and_the_target(self, w):
        """Rows the table could not hold beside each other would show a missing filter."""
        w.applied()
        others = [{**_row(SAUCE, "a"), "user_id": "u2"}, {**_row(SAUCE, "a"), "id": "x"}, _row(SAUCE, "z")]
        w.suggest(*others)
        w.rows.sort(key=lambda r: r["target_id"])  # so that the run's own row is the one read
        assert w.undo() == 0
        assert w.rows == others

    def test_undo_takes_only_what_was_written(self, w):
        w.ready()
        w.suggest(_row(SAUCE, "a"), _row(RICE, "r"))
        w.write_results(_json_line(S, "skipped"), _json_line(R, "gone", "r"))
        assert w.undo() == 0
        assert len(w.rows) == 2 and w.states("undo.jsonl") == {}

    def test_the_row_of_a_line_edited_since_is_deleted(self, w):
        w.applied()
        w.edit(FISH)
        assert w.undo() == 0
        assert w.rows == [] and w.states("undo.jsonl") == {S: "done", R: "done"}

    def test_an_apply_that_was_undone_does_not_resume(self, w):
        w.ready()
        w.killed(w.apply, "after the write")
        assert w.undo() == 0
        with pytest.raises(SystemExit, match="new plan and a new results file"):
            w.apply()
        assert w.rows == []


class TestTheFiles:
    @pytest.mark.parametrize("command", ["apply", "undo"])
    def test_each_script_refuses_the_others_files_by_their_first_line(self, w, tmp_path, monkeypatch, command):
        w.applied()
        folder = tmp_path / "variations"
        folder.mkdir()
        other = VariationWorld(folder, monkeypatch)
        other.applied("b")
        monkeypatch.setattr(suggestion_pass, "supabase_client", lambda: pytest.fail("connected"))
        for script, theirs, plan in (
            (find_references, folder / "results.jsonl", w.path("plan.csv")),
            (find_variations, w.tmp / "results.jsonl", other.path("plan.csv")),
        ):
            before = theirs.read_bytes()
            args = ["--plan", plan, "--results", str(theirs)] if command == "apply" else [
                "--results", str(theirs), "--out", str(tmp_path / "new.jsonl"), "--new"]
            with pytest.raises(SystemExit, match="The first line of"):
                script.main(["--all-users", command, *args])
            assert theirs.read_bytes() == before
        assert not (tmp_path / "new.jsonl").exists()

    @pytest.mark.parametrize("script", [find_references, find_variations])
    def test_a_plan_may_not_stand_in_a_git_checkout(self, w, monkeypatch, script):
        """It holds titles and lines. A worktree's ``.git`` is a file."""
        w.library()
        (w.tmp / "repo" / "deep").mkdir(parents=True)
        (w.tmp / "repo" / ".git").write_text("gitdir: elsewhere", "utf-8")
        monkeypatch.setattr(suggestion_pass, "supabase_client", lambda: pytest.fail("connected"))
        monkeypatch.setattr(suggestion_pass, "DecisionsClient", lambda key: pytest.fail("a client was made"))
        with pytest.raises(SystemExit, match="git checkout"):
            script.main(["--all-users", "plan", "--out", str(w.tmp / "repo" / "deep" / "plan.csv")])
        assert list((w.tmp / "repo" / "deep").iterdir()) == []

    def test_the_other_scripts_plan_is_refused(self, w, tmp_path, monkeypatch):
        folder = tmp_path / "variations"
        folder.mkdir()
        VariationWorld(folder, monkeypatch).ready("b")
        with pytest.raises(SystemExit, match="columns"):
            w.run("apply", "--plan", str(folder / "plan.csv"), "--results", w.path("results.jsonl"), "--new")

    def test_a_line_as_it_is_really_written_is_known_when_torn(self, w):
        w.applied()
        path = w.tmp / "results.jsonl"
        header, *lines = path.read_bytes().splitlines(keepends=True)
        for start, line in ((b"", header), *((header, line) for line in lines)):
            for length in range(len(line)):
                path.write_bytes(start + line[:length])
                assert w.states() == {}

    @pytest.mark.parametrize("line", [
        _json_line(S, "undoing"), _json_line("", "done"), _json_line(S, "done", ""), _json_line(S, "done", rid=""),
        _json_line(S, "done", user=""), '{"recipe_id": "b", "user_id": "u1", "state": "done", "original_id": "a"}\n'])
    def test_a_record_that_is_not_ours_is_refused(self, w, line):
        w.write_results(line)
        with pytest.raises(ValueError, match="Line 2"):
            w.states()

    def test_the_plan_round_trips_any_line(self, w):
        line = _line('He said "=1+1", \r\nthen\n\u00fc, ')
        w.write_plan(line)
        assert read_plan(w.path("plan.csv")) == [line]


def test_the_help_says_that_a_changed_line_is_passed_over(capsys):
    with pytest.raises(SystemExit):
        find_references.main(["--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "Passes over a line that the recipe no longer holds, even if only its amount has changed" in text
    assert "the next plan picks it up" in text


def test_the_plans_help_says_what_is_asked_again(capsys):
    with pytest.raises(SystemExit) as stopped:
        find_references.main(["--all-users", "plan", "--help"])
    assert stopped.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "judged not a reference leaves no row and is asked about again at the next run" in text
    assert "asks nothing about an account for which AI is off" in text
