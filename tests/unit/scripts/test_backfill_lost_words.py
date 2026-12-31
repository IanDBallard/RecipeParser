"""scripts/backfill_lost_words.py: the repair of steps that say "all" for their words (Cayenne F-1163)."""
import csv
import json
import sys
import types
from typing import Any, Dict, List

import pytest

import scripts.backfill_lost_words as script

LOST = "Combine {{ing_01|all}}, {{ing_02|all}}, and {{ing_03|all}} in a jug."
SOURCE = "Combine all ingredients in a jug."


def _line(rid: str, name: str, amount: Any = 1) -> Dict[str, Any]:
    return {"id": rid, "kind": "ingredient", "amount": amount, "unit": "cup", "name": name, "fallback_string": name}


def _row(text: str = LOST, steps: Any = (SOURCE,), rid: str = "r1", **extra: Any) -> Dict[str, Any]:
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
        monkeypatch.setattr(sys, "argv", ["backfill_lost_words.py", *map(str, argv)])
        return script.main()
    return _run


def test_the_words_come_back_and_the_rest_of_the_entry_stays():
    row = _row()
    row["tokenized_directions"][0]["extra"] = 7
    row["tokenized_directions"].append({"step": 2, "text": "Add the {{ing_01|milk|all}}.", "kind": "step"})
    plan = script.plan_row(row)
    assert (plan.status, len(plan.restored), plan.kept, plan.left) == ("change", 1, 0, 0)
    assert plan.entries == [{"step": 1, "text": SOURCE, "kind": "step", "extra": 7}, row["tokenized_directions"][1]]


def test_a_word_the_source_has_and_a_step_it_lacks_are_counted_apart():
    plan = script.plan_row(_row("Add the {{ing_01|rest|none}} of the milk.", ["Add the rest of the milk."]))
    assert (plan.status, plan.kept, plan.left) == ("unchanged", 1, 0)
    plan = script.plan_row(_row(steps=["Ungrouped"]))
    assert (plan.status, plan.kept, plan.left) == ("unchanged", 0, 1)


def test_a_stale_row_is_left_to_its_regeneration():
    assert script.plan_row(_row(body_rev=5)).status == "stale"
    assert script.plan_row(_row(SOURCE, body_rev=5)).status == "unchanged"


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


def test_a_dry_run_writes_nothing_and_quotes_no_recipe(run, capsys):
    db = FakeDb([_row(), _row(rid="r2"), _row(SOURCE, rid="r3"), _row(rid="r4", body_rev=5)])
    assert run(db) == 0
    out = capsys.readouterr().out
    assert db.writes == []
    assert "4 recipes read; 3 hold" in out and "2 to change" in out and "1 stale" in out and "DRY RUN" in out
    assert not any(private in out for private in ("Lassi", "r1", "Combine", "milk"))


def test_live_writes_only_the_changed_rows_and_the_record_takes_them_back(run, tmp_path):
    db = FakeDb([_row(), _row(SOURCE, rid="r2")])
    record = tmp_path / "before.csv"
    assert run(db, "--live", "--record", record) == 0
    assert db.writes == [("r1", {"tokenized_directions": [{"step": 1, "text": SOURCE, "kind": "step"}]})]
    assert run(db, "--live", "--record", tmp_path / "again.csv") == 0
    assert len(db.writes) == 1  # a second run finds nothing
    assert run(db, "--restore", record) == 0
    assert len(db.writes) == 1  # a restore without --live is a dry run
    assert run(db, "--restore", record, "--live") == 0
    assert db.rows[0]["tokenized_directions"][0]["text"] == LOST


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
    assert line["id"] == "r1" and json.loads(line["tokenized_directions"])[0]["text"] == LOST


@pytest.mark.parametrize("argv", [["--live"], ["--record", "b.csv"], ["--restore", "a.csv", "--live", "--record", "b"]])
def test_a_command_line_that_could_lose_the_way_back_is_refused(run, argv):
    with pytest.raises(SystemExit, match="--record"):
        run(FakeDb([_row()]), *argv)


def test_a_malformed_row_fails_the_run(run, capsys):
    assert run(FakeDb([_row(direction_steps=None)])) == 1
    assert "MALFORMED r1" in capsys.readouterr().out
