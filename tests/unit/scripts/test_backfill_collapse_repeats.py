"""scripts/backfill_collapse_repeats.py: the repair of phrases repeated for each ingredient (Cayenne F-1162)."""
import csv
import json
import sys
import types
from typing import Any, Dict, List

import pytest

import scripts.backfill_collapse_repeats as script

REPEATED = "Combine all {{ing_01|ingredients|none}}, {{ing_02|ingredients|none}}, and {{ing_03|ingredients|none}}."
SAID = "ingredients, ingredients, and ingredients"
ONCE = "Combine all ingredients."


def _line(rid: str, name: str, amount: Any = 1) -> Dict[str, Any]:
    return {"id": rid, "kind": "ingredient", "amount": amount, "unit": "cup", "name": name, "fallback_string": name}


def _row(text: str = REPEATED, steps: Any = (ONCE,), rid: str = "r1", **extra: Any) -> Dict[str, Any]:
    return {"id": rid, "title": "Lassi", "direction_steps": list(steps), "body_rev": 4, "derived_rev": 4,
            "tokenized_directions": [{"step": 1, "text": text, "kind": "step"}],
            "structured_ingredients": [_line("ing_01", "milk"), _line("ing_02", "mango"), _line("ing_03", "honey")],
            **extra}


class FakeDb:
    """A recipes table that filters as PostgREST does, and applies an update to the rows that match."""

    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self.rows, self.writes = rows, []

    def table(self, name: str) -> "_Query":
        assert name == "recipes"
        return _Query(self)


class _Query:
    def __init__(self, db: FakeDb) -> None:
        self.db, self.filters, self.patch, self.columns, self.page = db, [], None, [], slice(None)

    def select(self, columns: str) -> "_Query":
        self.columns = columns.split(",")
        return self

    def update(self, patch: Dict[str, Any]) -> "_Query":
        self.patch = patch
        return self

    def eq(self, column: str, value: Any) -> "_Query":
        self.filters.append((column, value))
        return self

    def order(self, column: str) -> "_Query":
        assert column == "id"
        return self

    def range(self, low: int, high: int) -> "_Query":
        self.page = slice(low, high + 1)
        return self

    def execute(self) -> Any:
        found = [r for r in self.db.rows if all(r[c] == v for c, v in self.filters)]
        if self.patch is None:
            return types.SimpleNamespace(data=[{c: r[c] for c in self.columns} for r in found[self.page]])
        assert self.filters, "an update needs a filter"
        for row in found:
            row.update(self.patch)
            self.db.writes.append((row["id"], self.patch))
        return types.SimpleNamespace(data=found)


@pytest.fixture
def run(monkeypatch):
    def _run(db: FakeDb, *argv: Any) -> int:
        monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *_: db))
        monkeypatch.setenv("SUPABASE_URL", "http://x")
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
        monkeypatch.setattr(sys, "argv", ["backfill_collapse_repeats.py", *map(str, argv)])
        return script.main()
    return _run


def test_a_repeat_is_written_once_and_the_rest_of_the_entry_stays():
    row = _row()
    row["tokenized_directions"][0]["extra"] = 7
    row["tokenized_directions"].append({"step": 2, "text": "Add {{ing_04|ice|all}}.", "kind": "step"})
    plan = script.plan_row(row)
    assert (plan.status, plan.collapsed, plan.kept) == ("change", [SAID], 0)
    assert plan.entries == [{"step": 1, "text": ONCE, "kind": "step", "extra": 7}, row["tokenized_directions"][1]]


def test_a_repeat_the_steps_write_stays_and_is_counted():
    plan = script.plan_row(_row(steps=["Combine all ingredients,", "ingredients, and ingredients."]))
    assert (plan.status, plan.kept) == ("unchanged", 1)


CHOCOLATE = "Melt the {{ing_01|chocolate|all}} and {{ing_02|chocolate|all}}."


def test_a_repeat_that_shows_an_amount_stays_and_is_counted():
    lines = [_line("ing_01", "dark chocolate"), _line("ing_02", "white chocolate")]
    plan = script.plan_row(_row(CHOCOLATE, ["Melt the chocolate."], structured_ingredients=lines))
    assert (plan.status, plan.amounts, plan.kept, plan.lost_words) == ("unchanged", 1, 0, 0)
    bare = [_line("ing_01", "dark chocolate", None), _line("ing_02", "white chocolate", None)]
    plan = script.plan_row(_row(CHOCOLATE, ["Melt the chocolate."], structured_ingredients=bare))
    assert (plan.status, plan.amounts, plan.entries[0]["text"]) == ("change", 0, "Melt the chocolate.")


def test_an_ingredient_changed_meanwhile_is_planned_afresh():
    bare = [_line("ing_01", "dark chocolate", None), _line("ing_02", "white chocolate", None)]
    read = _row(CHOCOLATE, ["Melt the chocolate."], structured_ingredients=bare)
    given = [_line("ing_01", "dark chocolate", 2), _line("ing_02", "white chocolate", None)]
    db = FakeDb([_row(CHOCOLATE, ["Melt the chocolate."], structured_ingredients=given, body_rev=5, derived_rev=5)])
    assert script.write_planned(db, read, lambda row: None) == "unchanged"
    assert db.writes == []


def test_equal_amounts_stay():
    plan = script.plan_row(_row("Pound the {{ing_01|1 ounce|all}}, {{ing_02|1 ounce|all}}.", ["Pound."]))
    assert (plan.status, plan.kept) == ("unchanged", 0)


@pytest.mark.parametrize("words", ["all", "rest", "None"])
def test_a_step_whose_words_were_lost_stays_and_the_others_change(words):
    text = f"Mix the {{{{ing_01|{words}}}}}, {{{{ing_02|{words}}}}} and {{{{ing_03|{words}}}}}."
    row = _row(text, ["Mix the oats.", ONCE])
    lost = row["tokenized_directions"][0]
    assert (script.plan_row(row).status, script.plan_row(row).lost_words) == ("unchanged", 1)
    row["tokenized_directions"].append({"step": 2, "text": REPEATED, "kind": "step"})
    plan = script.plan_row(row)
    assert (plan.status, plan.collapsed, plan.lost_words) == ("change", [SAID], 1)
    assert plan.entries == [lost, {"step": 2, "text": ONCE, "kind": "step"}]


def test_words_that_only_start_with_a_keyword_are_written_once():
    row = _row("Add {{ing_01|all spices|none}} and {{ing_02|all spices|none}}.", ["Add all spices."])
    assert script.plan_row(row).entries[0]["text"] == "Add all spices."


def test_a_stale_row_is_left_to_its_regeneration():
    assert script.plan_row(_row(body_rev=5)).status == "stale"
    assert script.plan_row(_row(ONCE, body_rev=5)).status == "unchanged"


@pytest.mark.parametrize("broken", [
    {"tokenized_directions": "text"},
    {"tokenized_directions": [{"step": 1, "text": "Mix."}]},
    {"direction_steps": None},
    {"direction_steps": [1]},
    {"structured_ingredients": None},
    {"structured_ingredients": [{"id": "ing_01", "name": "milk"}]},
])
def test_a_malformed_row_is_not_planned(broken):
    assert script.plan_row(_row() | broken).status == "malformed"


def test_a_dry_run_writes_nothing_and_names_no_recipe(run, capsys):
    db = FakeDb([_row(), _row(rid="r2"), _row(ONCE, rid="r3"), _row(rid="r4", body_rev=5)])
    assert run(db) == 0
    out = capsys.readouterr().out
    assert db.writes == []
    assert "4 recipes read; 2 to change, 2 phrases" in out and f"2 x {SAID}" in out and "1 stale" in out
    assert "DRY RUN" in out and "Lassi" not in out and "r1" not in out


def test_live_writes_only_the_changed_rows_and_the_record_takes_them_back(run, tmp_path):
    db = FakeDb([_row(), _row(ONCE, rid="r2")])
    record = tmp_path / "before.csv"
    assert run(db, "--live", "--record", record) == 0
    assert db.writes == [("r1", {"tokenized_directions": [{"step": 1, "text": ONCE, "kind": "step"}]})]
    assert run(db, "--live", "--record", tmp_path / "again.csv") == 0
    assert len(db.writes) == 1  # a second run finds nothing
    assert run(db, "--restore", record) == 0
    assert len(db.writes) == 1  # a restore without --live is a dry run
    assert run(db, "--restore", record, "--live") == 0
    assert db.rows[0]["tokenized_directions"][0]["text"] == REPEATED


def test_an_edit_made_meanwhile_wins():
    read = _row()
    edited = _row("Shake.", ["Shake."], body_rev=5, derived_rev=5)
    db = FakeDb([edited])
    assert script.write_planned(db, read, lambda row: None) == "unchanged"
    assert db.writes == []


def test_a_row_that_moved_is_planned_afresh():
    db = FakeDb([_row(body_rev=5, derived_rev=5)])
    recorded = []
    assert script.write_planned(db, _row(), recorded.append) == "written"
    assert [r["body_rev"] for r in recorded] == [4, 5]


def test_a_row_deleted_or_always_moving_is_reported():
    assert script.write_planned(FakeDb([]), _row(), lambda row: None) == "gone"
    assert script.write_planned(FakeDb([]), _row(), lambda row: None, reread=lambda *_: _row()) == "moved"


def test_the_old_value_is_recorded_before_the_write(run, tmp_path, monkeypatch):
    def stopped(*_: Any) -> bool:
        raise KeyboardInterrupt

    monkeypatch.setattr(script, "write_row", stopped)
    record = tmp_path / "before.csv"
    with pytest.raises(KeyboardInterrupt):
        run(FakeDb([_row()]), "--live", "--record", record)
    with record.open(newline="", encoding="utf-8") as fh:
        [line] = csv.DictReader(fh)
    assert line["id"] == "r1" and json.loads(line["tokenized_directions"])[0]["text"] == REPEATED


@pytest.mark.parametrize("argv", [["--live"], ["--record", "b.csv"], ["--restore", "a.csv", "--live", "--record", "b"]])
def test_a_command_line_that_could_lose_the_way_back_is_refused(run, argv):
    with pytest.raises(SystemExit, match="--record"):
        run(FakeDb([_row()]), *argv)


def test_a_malformed_row_fails_the_run(run, capsys):
    assert run(FakeDb([_row(direction_steps=None)])) == 1
    assert "MALFORMED r1" in capsys.readouterr().out
