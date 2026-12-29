"""The rules and the files of the role judging (scripts/role_plan.py)."""
from __future__ import annotations

from typing import Optional

import pytest

from scripts.results_file import fold, mark_undone, write_csv
from scripts.role_plan import (
    PLAN_COLUMNS,
    Live,
    PlanLine,
    Record,
    Results,
    cooks_answer,
    decide,
    decide_undo,
    on_the_way,
    read_plan,
    read_repaired,
    read_results,
    undone_by,
)
from tests.unit.scripts.role_plan_samples import BOTH, REPAIR_COLUMNS, C, D, json_line, plan_line, to_csv

# --- The rules ---------------------------------------------------------------------------------

def _live(roles=D, used_as: Optional[str] = None, detected="dish", kind="servings") -> Live:
    return Live(roles, used_as, detected, kind)


@pytest.mark.parametrize(("live", "repaired", "want"), [
    (None, (), ("gone", None)),
    (_live(D, "component"), (), ("write", C)),
    (_live(D, "component"), ("r1",), ("write", BOTH)),
    (_live(C, "dish"), ("r1",), ("write", D)),
    (_live(D), (), ("write", BOTH)),
    (_live(BOTH), (), ("write", BOTH)),
    (_live(C, detected="component"), (), ("rejudge", None)),
    (_live(C, kind="area"), (), ("rejudge", None)),
    (_live(C), (), ("skipped", None)),
])
def test_decide(live, repaired, want):
    assert decide(plan_line(D, BOTH), live, repaired) == want


def test_a_cooks_answer_wins_over_every_later_rule():
    assert decide(plan_line(D, BOTH), _live(BOTH, "dish", detected="component"), ()) == ("write", D)


def test_cooks_answer():
    assert cooks_answer(None, "r1", {"r1"}) is None
    assert cooks_answer("component", "r1", {"r1"}) is None
    assert cooks_answer("component", "r2", {"r1"}) == "component"
    assert cooks_answer("dish", "r1", {"r1"}) == "dish"
    with pytest.raises(ValueError, match="r1"):
        cooks_answer("garnish", "r1", ())


@pytest.mark.parametrize(("state", "found", "wrote", "live", "want"), [
    ("done", D, C, C, ("write", D)),
    ("done", D, C, BOTH, ("skipped", None)),  # half-way tags on a finished recipe are a cook's
    ("done", D, C, D, ("skipped", None)),
    ("done", (), BOTH, BOTH, ("write", ())),
    ("begun", D, C, D, ("write", D)),  # nothing had been written
    ("begun", D, C, BOTH, ("write", D)),  # added, not yet dropped
    ("begun", D, C, C, ("write", D)),  # written, not yet recorded
    ("begun", D, C, (), ("skipped", None)),  # adding first never leaves it bare: a cook's
    ("begun", BOTH, D, C, ("skipped", None)),
    ("begun", (), BOTH, D, ("write", ())),
    ("begun", (), BOTH, C, ("skipped", None)),  # Dish is added first
])
def test_decide_undo(state, found, wrote, live, want):
    assert decide_undo(Record("r1", "u1", state, found, wrote), _live(live)) == want


@pytest.mark.parametrize(("found", "wrote", "way"), [
    (D, C, [D, BOTH, C]), (C, D, [C, BOTH, D]), (D, BOTH, [D, BOTH]), (BOTH, C, [BOTH, C]),
    ((), BOTH, [(), D, BOTH]), (BOTH, (), [BOTH, C, ()]), (D, D, [D]),
])
def test_only_the_tags_a_write_passes_through_are_on_the_way(found, wrote, way):
    assert [now for now in ((), D, C, BOTH) if on_the_way(now, found, wrote)] == sorted(way, key=((), D, C, BOTH).index)


def test_undo_of_a_recipe_that_is_gone():
    assert decide_undo(Record("r1", "u1", "done", D, C), None) == ("gone", None)


# --- The files ---------------------------------------------------------------------------------

def test_the_repair_file(tmp_path):
    rows = [["r1", "Dough", "Component", "{}", ""], ["r2", "Pie", "Dish", "", ""]]
    path = to_csv(tmp_path / "a.csv", REPAIR_COLUMNS, rows)
    assert read_repaired(path) == {"r1"}


@pytest.mark.parametrize(("header", "rows"), [
    (["recipe_id", "title"], [["r1", "Dough"]]),
    (REPAIR_COLUMNS, [["r1", "Pie", "Dish", "", ""]]),
    (REPAIR_COLUMNS, []),
])
def test_a_repair_file_that_would_lose_the_repair_is_refused(tmp_path, header, rows):
    with pytest.raises(ValueError):
        read_repaired(to_csv(tmp_path / "a.csv", header, rows))


def test_the_plan_round_trips_any_title(tmp_path):
    path = str(tmp_path / "plan.csv")
    lines = [PlanLine("u1", "r1", 'He said "=1+1", \r\nthen\nü 🥘, ', (), BOTH, "0.9", "0.8", "", ""),
             PlanLine("u1", "r2", "", BOTH, D, "", "", "dish", "area")]
    write_csv(path, PLAN_COLUMNS, [line.row() for line in lines])
    assert read_plan(path) == lines


@pytest.mark.parametrize("rows", [
    [["u1", "r1", "T", "dish", "", "0.1", "0.2", "", ""]],
    [["u1", "r1", "T", "dish", "garnish", "0.1", "0.2", "", ""]],
    [["u1", "r1", "T", "starter", "dish", "0.1", "0.2", "", ""]],
    [["u1", "r1", "T", "dish", "dish", "", "", "", ""]] * 2,
    [["u1", "", "T", "dish", "dish", "", "", "", ""]],
    [["", "r1", "T", "dish", "dish", "", "", "", ""]],
    [["u1", "r1", "T", "dish", "dish"]],
])
def test_a_bad_plan_line_is_refused(tmp_path, rows):
    with pytest.raises(ValueError, match="[Ll]ine"):
        read_plan(to_csv(tmp_path / "plan.csv", PLAN_COLUMNS, rows))


def test_a_file_with_other_columns_is_not_a_plan(tmp_path):
    with pytest.raises(ValueError, match="columns"):
        read_plan(to_csv(tmp_path / "plan.csv", ["action", "user_id"], [["add", "u1"]]))


def test_a_recipes_last_line_is_its_state(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text(json_line(state="begun") + json_line("r2", "begun") + json_line(), encoding="utf-8")
    assert {rid: rec.state for rid, rec in fold(read_results(str(path))).items()} == {"r1": "done", "r2": "begun"}


@pytest.mark.parametrize("torn", [
    *(json_line("r2")[:n] for n in (1, 8, 40)), json_line("r2").rstrip("\n"),
    '{"state": "un', '{"state": "undone", "undo": "C:'])
def test_only_the_beginning_of_our_own_line_is_a_torn_one(tmp_path, torn):
    path = tmp_path / "r.jsonl"
    path.write_text(json_line() + torn, encoding="utf-8")
    assert [rec.recipe_id for rec in read_results(str(path))] == ["r1"]
    path.write_text(json_line() + "x" + torn, encoding="utf-8")
    with pytest.raises(ValueError, match="r.jsonl"):
        read_results(str(path))


def test_a_line_as_it_is_really_written_is_known_when_torn(tmp_path):
    path = tmp_path / "r.jsonl"
    with Results(str(path), new=True) as results:
        results.record(Record("r1", "u1", "gone", None, None))
    mark_undone(str(path), "u.jsonl")
    record, mark = path.read_bytes().splitlines(keepends=True)
    assert undone_by(str(path)) == "u.jsonl"
    for line in (record, mark):
        for length in range(len(line)):
            path.write_bytes(line[:length])
            assert read_results(str(path)) == [] and undone_by(str(path)) is None


def test_a_torn_last_line_is_passed_over_and_any_other_stops_the_run(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text(json_line() + json_line("r2")[:30], encoding="utf-8")
    assert [rec.recipe_id for rec in read_results(str(path))] == ["r1"]
    path.write_text(json_line("r2")[:30] + "\n" + json_line(), encoding="utf-8")
    with pytest.raises(ValueError, match="[Ll]ine 1"):
        read_results(str(path))
    path.write_text(json_line(state="finished"), encoding="utf-8")
    with pytest.raises(ValueError, match="[Ll]ine 1"):
        read_results(str(path))
    path.write_text(json_line(wrote=None), encoding="utf-8")  # done, and does not say what was written
    with pytest.raises(ValueError, match="[Ll]ine 1"):
        read_results(str(path))
