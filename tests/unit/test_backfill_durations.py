import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "backfill_durations", Path(__file__).parents[2] / "scripts" / "backfill_durations.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def test_plan_backfill_parses_and_flags_note_only():
    rows = [
        {"id": "a", "prep_time": "15 mins", "cook_time": "overnight", "base_servings": 4},
        {"id": "b", "prep_time": None, "cook_time": None, "base_servings": None},
    ]
    plan = mod.plan_backfill(rows)
    assert plan[0][0] == "a"
    assert plan[0][1]["prep_min_minutes"] == 15
    assert plan[0][1]["cook_note"] == "overnight"
    assert plan[0][1]["base_servings"] == 4            # existing value kept
    assert plan[0][2] is True                          # cook text became note-only
    assert plan[1][2] is False
    assert "servings_min" in plan[1][1]


def test_fractional_base_servings_survives_the_backfill():
    # base_servings is a numeric column. int(base) turned 4.5 into 4 and the
    # UPDATE wrote that back, so a --live run silently rewrote every fractional
    # base_servings in the library. The original value must be passed through
    # untouched, and the structured servings columns still seeded from it.
    rows = [{"id": "a", "prep_time": "10 mins", "cook_time": None, "base_servings": 4.5}]
    cols = mod.plan_backfill(rows)[0][1]
    assert cols["base_servings"] == 4.5                # exactly what was read
    assert isinstance(cols["base_servings"], float)    # not coerced to int
    assert cols["servings_min"] is not None            # still seeded


def test_null_base_servings_stays_null():
    rows = [{"id": "a", "prep_time": None, "cook_time": None, "base_servings": None}]
    cols = mod.plan_backfill(rows)[0][1]
    assert cols["base_servings"] is None
    assert cols["servings_min"] is None and cols["servings_max"] is None


def test_servings_text_does_not_truncate():
    assert mod._servings_text(4.5) == "4.5"
    assert mod._servings_text(4.0) == "4"
    assert mod._servings_text(4) == "4"
    assert mod._servings_text(None) is None


# --- D5: the notes are text, corrected on the original through correct_recipe_text -------------

from tests.unit.scripts.fake_supabase import FakeSupabase  # noqa: E402

A = "00000000-0000-0000-0000-00000000000a"
B = "00000000-0000-0000-0000-00000000000b"


def _db():
    """A's cook's copy was retimed and translated; its original still holds the text as found."""
    recipes = [
        {"id": A, "title": "Soupe", "prep_time": "tres vite", "cook_time": "x", "base_servings": 4.5},
        {"id": B, "title": "Tea", "prep_time": None, "cook_time": None, "base_servings": None},
    ]
    originals = [
        {"id": A, "title": "Soup", "prep_time": "15 mins", "cook_time": "overnight",
         "prep_note": None, "cook_note": None},
        {"id": B, "title": "Tea", "prep_time": None, "cook_time": None, "prep_note": None, "cook_note": None},
    ]
    return FakeSupabase(recipes, originals)


def test_a_dry_run_writes_nothing_and_counts_the_recipes_skipped_for_want_of_an_original(capsys):
    db = _db()
    db.tables["recipes"].append({"id": "00000000-0000-0000-0000-00000000000d", "title": "Orphan",
                                 "base_servings": 2, "prep_time": "5 mins", "cook_time": None})
    assert mod.run(db, live=False, verbose=False) == 0
    assert db.rpcs == [] and db.writes == []
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "1 recipe(s) have no original yet and were skipped: run scripts/backfill_originals.py first" in out


def test_a_recipe_with_no_original_is_skipped_whole_on_a_live_run():
    db = _db()
    orphan = "00000000-0000-0000-0000-00000000000d"
    db.tables["recipes"].append({"id": orphan, "title": "Orphan", "base_servings": 2,
                                 "prep_time": "5 mins", "cook_time": None})
    mod.run(db, live=True, verbose=False)
    assert all(rid != orphan for _, rid, _ in db.writes) and all(rid != orphan for rid, _ in db.rpcs)


def test_an_unexpected_answer_from_the_function_stops_the_run():
    import pytest
    db = _db()
    db.outcomes = {A: "sideways"}
    with pytest.raises(ValueError, match="sideways"):
        mod.run(db, live=True, verbose=False)


def test_the_notes_go_through_the_function_planned_from_the_originals_times():
    db = _db()
    assert mod.run(db, live=True, verbose=False) == 0
    # cook "overnight" is a note; prep "15 mins" is minutes, so it has no note to send. B has none at all.
    assert db.rpcs == [(A, {"cook_note": "overnight"})]


def test_the_minute_and_servings_columns_still_go_to_recipes_and_no_text_does():
    db = _db()
    mod.run(db, live=True, verbose=False)
    by_id = {rid: patch for table, rid, patch in db.writes if table == "recipes"}
    assert by_id[A]["prep_min_minutes"] == 15
    assert by_id[A]["base_servings"] == 4.5
    assert not {"prep_note", "cook_note", "servings_note"} & set(by_id[A])


def test_a_missing_original_is_counted_not_failed(capsys):
    db = _db()
    db.outcomes = {A: "not_found"}
    assert mod.run(db, live=True, verbose=False) == 0
    assert "1 recipe(s) have no original yet" in capsys.readouterr().out


def test_one_bad_row_does_not_stop_the_rest(capsys):
    db = _db()
    db.fail_for = {A}
    assert mod.run(db, live=True, verbose=False) == 1
    assert any(rid == B for _, rid, _ in db.writes)
    assert "FAILED" in capsys.readouterr().out
