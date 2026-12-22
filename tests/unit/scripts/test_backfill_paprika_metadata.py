"""The backfill's decision-making, with no network in sight."""
from __future__ import annotations

from typing import Any, Dict

from scripts.backfill_paprika_metadata import normalise_title, plan_updates

_FIELDS = ("source", "notes", "rating", "nutritional_info", "description", "difficulty")


def _row(title: str = "Chicken Pie", recipe_id: str = "r1", **over: Any) -> Dict[str, Any]:
    """A recipes row as PostgREST returns it: all six null unless stated."""
    row: Dict[str, Any] = {"id": recipe_id, "title": title}
    row.update({field: None for field in _FIELDS})
    row.update(over)
    return row


class TestNormaliseTitle:
    def test_casefolds_and_drops_whitespace(self):
        assert normalise_title("  Chicken   Pie  ") == "chickenpie"
        assert normalise_title("CHICKEN PIE") == "chickenpie"

    def test_survives_a_missing_title(self):
        assert normalise_title(None) == ""
        assert normalise_title("") == ""

    def test_sees_past_the_punctuation_the_pipeline_rewrote(self):
        # All five are real pairs from the 2026-03-23 archive and the live library.
        # The pipeline straightened quotes, spaced an en dash and closed up a hyphen,
        # so 25 of the 82 entries that looked absent were only punctuated differently.
        assert normalise_title("Chongqing \u201cSmall\u201d Noodles") == normalise_title('Chongqing "Small" Noodles')
        assert normalise_title("Leshan \u201cBear\u2019s Paw\u201d Tofu") == normalise_title(
            "Leshan \"Bear's Paw\" Tofu"
        )
        assert normalise_title("brown butter\u2013braised giblets") == normalise_title("brown butter braised giblets")
        assert normalise_title("Homestyle Tofu") == normalise_title("Home-Style Tofu")
        assert normalise_title("all\u2019anziana") == normalise_title("all anziana")

    def test_does_not_see_past_a_real_difference(self):
        # "pasta in brodo" reached the library as "pasta in broro" -- a misread, not
        # punctuation. Matching it would be guessing which recipe the source belongs to.
        assert normalise_title("pasta in brodo") != normalise_title("pasta in broro")


class TestPlanUpdates:
    def test_fills_the_null_columns_from_the_archive(self):
        entries = [{"name": "Chicken Pie", "source": "Bon Appetit", "rating": 4}]

        plan = plan_updates(entries, [_row()])

        assert len(plan.updates) == 1
        assert plan.updates[0].recipe_id == "r1"
        assert plan.updates[0].fields == {"source": "Bon Appetit", "rating": 4}

    def test_never_overwrites_a_value_the_row_already_has(self):
        # The rating is editable from the kitchen page; a backfill that clobbers
        # what the cook set is data loss, not a repair.
        entries = [{"name": "Chicken Pie", "source": "Bon Appetit", "rating": 4}]

        plan = plan_updates(entries, [_row(rating=2)])

        assert plan.updates[0].fields == {"source": "Bon Appetit"}

    def test_a_second_run_changes_nothing(self):
        entries = [{"name": "Chicken Pie", "source": "Bon Appetit", "rating": 4}]

        plan = plan_updates(entries, [_row(source="Bon Appetit", rating=4)])

        assert plan.updates == []
        assert plan.untouched == 1

    def test_absent_in_the_archive_means_absent_here_too(self):
        # "" and 0 are how Paprika writes "nothing"; neither is a value to write.
        entries = [{"name": "Plain", "source": "", "rating": 0, "notes": "   "}]

        plan = plan_updates(entries, [_row(title="Plain")])

        assert plan.updates == []
        assert plan.untouched == 1

    def test_matches_across_case_and_spacing(self):
        entries = [{"name": "chicken   PIE", "source": "Bon Appetit"}]

        plan = plan_updates(entries, [_row(title="Chicken Pie")])

        assert len(plan.updates) == 1

    def test_skips_a_title_that_matches_two_rows(self):
        entries = [{"name": "Chicken Pie", "source": "Bon Appetit"}]
        rows = [_row(recipe_id="r1"), _row(recipe_id="r2")]

        plan = plan_updates(entries, rows)

        assert plan.updates == []
        assert plan.ambiguous == ["Chicken Pie"]

    def test_skips_a_title_that_appears_twice_in_the_archive(self):
        entries = [
            {"name": "Chicken Pie", "source": "Bon Appetit"},
            {"name": "Chicken Pie", "source": "Serious Eats"},
        ]

        plan = plan_updates(entries, [_row()])

        assert plan.updates == []
        assert plan.ambiguous == ["Chicken Pie"]

    def test_reports_an_entry_with_no_row_rather_than_creating_one(self):
        # The twenty recipes the 2026-09-04 import lost are a separate repair.
        entries = [{"name": "Never Imported", "source": "Bon Appetit"}]

        plan = plan_updates(entries, [_row()])

        assert plan.updates == []
        assert plan.unmatched == ["Never Imported"]

    def test_an_entry_with_no_name_is_reported_rather_than_matched(self):
        # A nameless entry has no key at all; it must not collide with a nameless row.
        entries = [{"source": "Bon Appetit"}]

        plan = plan_updates(entries, [_row()])

        assert plan.updates == []
        assert plan.unmatched == [""]


# --- D5: the text fields are corrected on the original through correct_recipe_text ---------------

import pytest  # noqa: E402

from scripts import backfill_paprika_metadata as mod  # noqa: E402
from tests.unit.scripts.fake_supabase import FakeSupabase  # noqa: E402

OWNER = "00000000-0000-0000-0000-0000000000f1"
A = "00000000-0000-0000-0000-00000000000a"
B = "00000000-0000-0000-0000-00000000000b"


def _db():
    """A's cook changed the title and translated the rest; its original still reads as the archive does."""
    recipes = [
        {"id": A, "user_id": OWNER, "title": "Tarte au poulet", "source": None, "rating": None},
        {"id": B, "user_id": OWNER, "title": "Tea", "source": "Me", "rating": 3},
    ]
    originals = [
        {"id": A, "user_id": OWNER, "title": "Chicken Pie", "notes": None, "nutritional_info": None,
         "description": None, "difficulty": None},
        {"id": B, "user_id": OWNER, "title": "Tea", "notes": "keep", "nutritional_info": None,
         "description": None, "difficulty": None},
    ]
    return FakeSupabase(recipes, originals)


ENTRIES = [
    {"name": "Chicken Pie", "source": "Bon Appetit", "rating": 4, "notes": "Good", "difficulty": "Easy"},
    {"name": "Tea", "notes": "overwritten?", "description": "Hot"},
]


def test_a_dry_run_writes_nothing(caplog):
    caplog.set_level("INFO", logger="backfill")
    db = _db()
    assert mod.run(db, ENTRIES, OWNER, live=False, verbose=False) == 0
    assert db.rpcs == [] and db.writes == []
    assert "DRY RUN" in caplog.text


def test_text_goes_through_the_function_and_source_and_rating_go_to_recipes():
    db = _db()
    assert mod.run(db, ENTRIES, OWNER, live=True, verbose=False) == 0
    assert (A, {"notes": "Good", "difficulty": "Easy"}) in db.rpcs
    assert db.writes == [("recipes", A, {"source": "Bon Appetit", "rating": 4})]


def test_a_recipe_is_matched_by_its_originals_title_not_the_cooks_copy():
    # A's copy reads "Tarte au poulet", which matches no archive entry; its original reads "Chicken Pie".
    db = _db()
    mod.run(db, ENTRIES, OWNER, live=True, verbose=False)
    assert any(rid == A for rid, _ in db.rpcs)


def test_missing_is_decided_from_the_original_so_its_text_is_never_overwritten():
    # B's original already has notes ("keep"), so the archive's are not sent, only the description.
    db = _db()
    mod.run(db, ENTRIES, OWNER, live=True, verbose=False)
    assert (B, {"description": "Hot"}) in db.rpcs


def test_a_missing_original_is_counted_not_failed(caplog):
    caplog.set_level("INFO", logger="backfill")
    db = _db()
    db.outcomes = {A: "not_found", B: "original"}
    assert mod.run(db, ENTRIES, OWNER, live=True, verbose=False) == 0
    out = caplog.text
    assert "1 recipe(s) have no original yet" in out and "1 recipe(s) corrected in the original only" in out


def test_a_recipe_with_no_original_is_skipped_whole_and_its_entry_is_not_called_missing(caplog):
    caplog.set_level("INFO", logger="backfill")
    db = _db()
    orphan = "00000000-0000-0000-0000-00000000000d"
    db.tables["recipes"].append({"id": orphan, "user_id": OWNER, "title": "Lamb Stew", "source": None, "rating": None})
    entries = [*ENTRIES, {"name": "Lamb Stew", "source": "Nigella", "rating": 5}, {"name": "Never Imported"}]
    assert mod.run(db, entries, OWNER, live=True, verbose=False) == 0
    assert all(rid != orphan for rid, _ in db.rpcs) and all(rid != orphan for _, rid, _ in db.writes)
    assert "1 recipe(s) have no original yet and were skipped: run scripts/backfill_originals.py first" in caplog.text
    assert "1 not in the library" in caplog.text  # only "Never Imported"


def test_the_skipped_count_is_printed_on_a_dry_run_too(caplog):
    caplog.set_level("INFO", logger="backfill")
    db = _db()
    db.tables["recipes"].append({"id": "00000000-0000-0000-0000-00000000000d", "user_id": OWNER,
                                 "title": "Lamb Stew", "source": None, "rating": None})
    mod.run(db, ENTRIES, OWNER, live=False, verbose=False)
    assert "1 recipe(s) have no original yet and were skipped" in caplog.text


def test_an_unexpected_answer_from_the_function_stops_the_run():
    db = _db()
    db.outcomes = {A: "sideways"}
    with pytest.raises(ValueError, match="sideways"):
        mod.run(db, ENTRIES, OWNER, live=True, verbose=False)


def test_recipes_past_the_thousand_row_cap_are_all_read_so_none_looks_missing():
    # 1,200 recipes: past PostgREST's 1,000-row cap an unpaged read drops the rest, and a real
    # source or rating would look missing and be overwritten.
    n = 1200
    ids = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, n + 1)]
    recipes = [{"id": i, "user_id": OWNER, "title": f"R{k}", "source": "kept", "rating": 5} for k, i in enumerate(ids)]
    originals = [{"id": i, "user_id": OWNER, "title": f"R{k}", "notes": None, "nutritional_info": None,
                  "description": None, "difficulty": None} for k, i in enumerate(ids)]
    db = FakeSupabase(recipes, originals)
    rows = mod.fetch_rows(db, OWNER)
    assert len(rows) == n and all(r["source"] == "kept" and r["rating"] == 5 for r in rows)
    entries = [{"name": "R1199", "source": "Overwrite?", "rating": 1}]
    mod.run(db, entries, OWNER, live=True, verbose=False)
    assert db.writes == []  # the row's source and rating are present, so nothing is filled


def test_a_missing_recipe_row_is_an_error_not_an_empty_one():
    db = _db()
    db.tables["recipes"].pop(0)
    with pytest.raises(RuntimeError, match="no recipe row"):
        mod.fetch_rows(db, OWNER)


def test_one_bad_row_does_not_stop_the_rest():
    db = _db()
    db.fail_for = {A}
    assert mod.run(db, ENTRIES, OWNER, live=True, verbose=False) == 1
    assert (B, {"description": "Hot"}) in db.rpcs


def test_only_the_owners_library_is_read():
    db = _db()
    db.tables["recipe_originals"].append({"id": "00000000-0000-0000-0000-00000000000c", "user_id": "someone-else",
                                          "title": "Chicken Pie", "notes": None, "nutritional_info": None,
                                          "description": None, "difficulty": None})
    mod.run(db, ENTRIES, OWNER, live=True, verbose=False)
    assert all(rid != "00000000-0000-0000-0000-00000000000c" for rid, _ in db.rpcs)
