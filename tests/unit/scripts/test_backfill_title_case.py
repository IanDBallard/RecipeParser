"""scripts/backfill_title_case.py: titles are corrected on the original, through correct_recipe_text (D5)."""
import importlib.util
from pathlib import Path

from tests.unit.scripts.fake_supabase import FakeSupabase

_spec = importlib.util.spec_from_file_location(
    "backfill_title_case", Path(__file__).parents[3] / "scripts" / "backfill_title_case.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

A = "00000000-0000-0000-0000-00000000000a"
B = "00000000-0000-0000-0000-00000000000b"
C = "00000000-0000-0000-0000-00000000000c"
D = "00000000-0000-0000-0000-00000000000d"


def _db(**outcomes):
    """The cook's copy of A was retitled and translated; the original still holds what the source said."""
    recipes = [{"id": A, "title": "Boeuf Bourguignon"}, {"id": B, "title": "Beef Stew"}, {"id": C, "title": "X"},
               {"id": D, "title": "NO ORIGINAL YET"}]
    originals = [{"id": A, "title": "BEEF BOURGUIGNON"}, {"id": B, "title": "Beef Stew"},
                 {"id": C, "title": "MOM'S MEATLOAF"}]
    return FakeSupabase(recipes, originals, outcomes)


def test_only_titles_whose_case_changes_are_planned():
    rows = [{"id": A, "title": "MOM'S MEATLOAF"}, {"id": B, "title": "Beef Stew"}]
    assert mod.plan_titles(rows) == [(A, "MOM'S MEATLOAF", "Mom's Meatloaf")]


def test_a_dry_run_reads_and_writes_nothing(capsys):
    db = _db()
    assert mod.run(db, live=False) == 0
    assert db.rpcs == [] and db.writes == []
    out = capsys.readouterr().out
    assert "2 of 3 title(s) would change" in out and "DRY RUN" in out
    # A recipe with no original is skipped whole, and the dry run says so as the live run does.
    assert "1 recipe(s) have no original yet and were skipped: run scripts/backfill_originals.py first" in out


def test_live_corrects_the_original_titles_through_the_function_and_never_the_recipe(capsys):
    db = _db()
    assert mod.run(db, live=True) == 0
    # Planned from the ORIGINAL's title: the cook's copy of A reads differently and is not consulted.
    assert db.rpcs == [(A, {"title": "Beef Bourguignon"}), (C, {"title": "Mom's Meatloaf"})]
    assert db.writes == []
    assert "2 recipe(s) corrected in the original and the cook's copy" in capsys.readouterr().out


def test_the_outcomes_are_counted_and_a_missing_original_is_not_a_failure(capsys):
    db = _db()
    db.outcomes = {A: "original", C: "not_found"}
    assert mod.run(db, live=True) == 0
    out = capsys.readouterr().out
    assert "0 recipe(s) corrected in the original and the cook's copy" in out
    assert "1 recipe(s) corrected in the original only" in out
    assert "2 recipe(s) have no original yet and were skipped" in out  # D has none, C answered not_found


def test_one_bad_row_does_not_stop_the_rest(capsys):
    db = _db()
    db.fail_for = {A}
    assert mod.run(db, live=True) == 1
    assert db.rpcs == [(C, {"title": "Mom's Meatloaf"})]
    out = capsys.readouterr().out
    assert "FAILED" in out and "1 failed" in out


def test_the_script_no_longer_renders_sql_or_touches_the_trigger():
    source = (Path(__file__).parents[3] / "scripts" / "backfill_title_case.py").read_text(encoding="utf-8")
    code = source.split('"""', 2)[2]
    assert "disable trigger" not in code and "render_sql" not in code and "--commit" not in code
    assert "body revision" in source and "--live" in source


def test_an_unexpected_answer_from_the_function_stops_the_run():
    import pytest
    db = _db()
    db.outcomes = {A: "sideways"}
    with pytest.raises(ValueError, match="sideways"):
        mod.run(db, live=True)
