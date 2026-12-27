"""core.taxonomy: the one walk from a category to its axis.

This module exists because ingest and bulk recategorise described the same
taxonomy differently until 2026-09-13 — `_build_axes` flattened every
descendant into its ROOT's axis, `resolve_new_axes` read the immediate parent —
and nothing tested a tree deeper than two levels, which is the only shape where
the two answers differ.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from recipeparser.core.taxonomy import (
    axes_from_rows,
    component_excluded_axes,
    component_only,
    descendants_of,
    ids_by_key,
    is_component,
    most_specific,
    parents_from_rows,
    root_of,
    subtree_ids,
    without_app_owned,
)

THREE_DEEP = [
    {"id": "A", "name": "Cuisine", "parent_id": None},
    {"id": "F", "name": "Asian", "parent_id": "A"},
    {"id": "L", "name": "Thai", "parent_id": "F"},
    {"id": "Q", "name": "Quick", "parent_id": None},
]


class TestRootOf:
    def test_a_root_is_its_own_root(self):
        assert root_of("A", THREE_DEEP) == "A"

    def test_a_child_resolves_to_its_root(self):
        assert root_of("F", THREE_DEEP) == "A"

    def test_a_grandchild_resolves_to_the_same_root(self):
        # The case the old code got wrong: it would have answered "F".
        assert root_of("L", THREE_DEEP) == "A"

    def test_an_unknown_id_is_none(self):
        assert root_of("nope", THREE_DEEP) is None

    def test_a_parent_that_is_not_a_row_stops_the_walk(self):
        # An orphan: parent_id points at a row that is gone. The client displays
        # such a node at the root, so treating it as its own root agrees with
        # what the user is looking at.
        rows = [{"id": "x", "name": "Stray", "parent_id": "vanished"}]
        assert root_of("x", rows) == "x"

    def test_a_cycle_terminates(self):
        # Only reachable through a cross-device race, but it must not hang.
        rows = [{"id": "a", "name": "A", "parent_id": "b"},
                {"id": "b", "name": "B", "parent_id": "a"}]
        assert root_of("a", rows) in {"a", "b"}


class TestAxesFromRows:
    def test_every_descendant_flattens_into_its_root(self):
        assert axes_from_rows(THREE_DEEP) == {"Cuisine": ["Asian", "Thai"], "Quick": ["Quick"]}

    def test_a_childless_root_is_a_single_tag_axis(self):
        assert axes_from_rows([{"id": "Q", "name": "Quick", "parent_id": None}]) == {"Quick": ["Quick"]}

    def test_rows_without_a_name_or_id_are_skipped(self):
        rows = THREE_DEEP + [{"id": "", "name": "No id", "parent_id": None},
                             {"id": "z", "name": "  ", "parent_id": None}]
        assert axes_from_rows(rows) == {"Cuisine": ["Asian", "Thai"], "Quick": ["Quick"]}

    def test_tags_are_sorted(self):
        rows = [{"id": "A", "name": "Cuisine", "parent_id": None},
                {"id": "z", "name": "Zebra", "parent_id": "A"},
                {"id": "a", "name": "Apple", "parent_id": "A"}]
        assert axes_from_rows(rows)["Cuisine"] == ["Apple", "Zebra"]


class TestDescendantsOf:
    def test_a_root_offers_its_whole_subtree(self):
        assert descendants_of("A", THREE_DEEP) == ["A", "F", "L"]

    def test_a_mid_level_folder_offers_only_what_is_beneath_it(self):
        assert descendants_of("F", THREE_DEEP) == ["F", "L"]

    def test_a_leaf_offers_itself(self):
        assert descendants_of("L", THREE_DEEP) == ["L"]

    def test_an_unknown_id_offers_nothing(self):
        # This is what lets the endpoint tell "not yours" from "has no children".
        assert descendants_of("nope", THREE_DEEP) == []


def test_build_axes_delegates_and_is_unchanged():
    """SupabaseCategorySource._build_axes had no direct test before 2026-09-13.

    It is the ingest half of the pair that disagreed, so it needs one on the
    same fixture: if the delegation ever changes the flattening, the two paths
    diverge again and only this catches it.
    """
    from recipeparser.io.category_sources.supabase_source import SupabaseCategorySource

    source = SupabaseCategorySource.__new__(SupabaseCategorySource)
    assert source._build_axes(THREE_DEEP) == axes_from_rows(THREE_DEEP)
    assert source._build_axes(THREE_DEEP) == {"Cuisine": ["Asian", "Thai"], "Quick": ["Quick"]}


class TestParentsFromRows:
    """The tree's shape, put back beside the flattened axes (Cayenne F-205)."""

    def test_a_nested_tag_names_its_parent(self):
        assert parents_from_rows(THREE_DEEP) == {"Thai": "Asian"}

    def test_a_tag_directly_under_its_axis_has_no_parent(self):
        # The axis is never a tag offered beside its children, so it is not a parent to show.
        assert "Asian" not in parents_from_rows(THREE_DEEP)

    def test_every_level_of_a_four_deep_tree(self):
        rows = THREE_DEEP + [{"id": "K", "name": "Isan", "parent_id": "L"}]
        assert parents_from_rows(rows) == {"Thai": "Asian", "Isan": "Thai"}

    def test_an_orphan_and_a_blank_name_are_skipped(self):
        rows = THREE_DEEP + [
            {"id": "O", "name": "Orphan", "parent_id": "gone"},
            {"id": "B", "name": "  ", "parent_id": "F"},
        ]
        assert parents_from_rows(rows) == {"Thai": "Asian"}


class TestMostSpecific:
    PARENTS = {"Thai": "Asian", "Isan": "Thai"}

    def test_a_parent_beside_its_child_is_dropped(self):
        assert most_specific(["Asian", "Thai"], self.PARENTS) == ["Thai"]

    def test_a_grandparent_is_dropped_too(self):
        assert most_specific(["Isan", "Asian"], self.PARENTS) == ["Isan"]

    def test_unrelated_tags_and_their_order_are_kept(self):
        assert most_specific(["Italian", "Thai"], self.PARENTS) == ["Italian", "Thai"]

    def test_duplicates_are_dropped(self):
        assert most_specific(["Thai", "Thai"], self.PARENTS) == ["Thai"]

    def test_a_parent_alone_is_kept(self):
        assert most_specific(["Asian"], self.PARENTS) == ["Asian"]

    def test_two_tags_on_a_loop_are_both_kept(self):
        # A cross-device race can loop a chain; neither tag is strictly above the other.
        assert most_specific(["A", "B"], {"A": "B", "B": "A"}) == ["A", "B"]


def test_the_supabase_source_loads_parents_from_the_same_rows(monkeypatch):
    from recipeparser.io.category_sources.supabase_source import SupabaseCategorySource

    source = SupabaseCategorySource.__new__(SupabaseCategorySource)
    monkeypatch.setattr(source, "_fetch_categories", lambda user_id: THREE_DEEP)
    assert source.load_parents("u1") == {"Thai": "Asian"}
    monkeypatch.setattr(source, "_fetch_categories", lambda user_id: [])
    assert source.load_parents("u1") == {}


WITH_LISTS = [
    {"id": "ML", "name": "Meal", "parent_id": None, "key": "meal"},
    {"id": "C", "name": "Course", "parent_id": None, "key": "course"},
    {"id": "M", "name": "Main", "parent_id": "C", "key": "course.main"},
    {"id": "LR", "name": "Lists", "parent_id": None, "key": "lists"},
    {"id": "T", "name": "To try", "parent_id": "LR"},
    {"id": "S", "name": "For Sue", "parent_id": "LR"},
    {"id": "B", "name": "Birthday", "parent_id": "S"},
    {"id": "R", "name": "Role", "parent_id": None, "key": "role"},
    {"id": "D", "name": "Dish", "parent_id": "R", "key": "role.dish"},
    {"id": "K", "name": "Component", "parent_id": "R", "key": "role.component"},
    {"id": "TH", "name": "Thai", "parent_id": None},
]


def test_subtree_ids_of_role_is_role_dish_and_component():
    assert subtree_ids("role", WITH_LISTS) == {"R", "D", "K"}


def test_subtree_ids_of_an_absent_key_is_empty():
    assert subtree_ids("nope", WITH_LISTS) == set()


def test_without_app_owned_keeps_course_and_thai_and_drops_lists_and_role():
    kept = [r["id"] for r in without_app_owned(WITH_LISTS)]
    assert kept == ["ML", "C", "M", "TH"]


def test_without_app_owned_counts_a_missing_key_as_not_app_owned():
    assert without_app_owned(THREE_DEEP) == THREE_DEEP


def test_component_excluded_axes_follow_a_rename():
    rows = [
        {"id": "ML", "name": "Meals", "parent_id": None, "key": "meal"},
        {"id": "B", "name": "Breakfast", "parent_id": "ML", "key": "meal.breakfast"},
        {"id": "C", "name": "Course", "parent_id": None, "key": "course"},
        {"id": "M", "name": "Main", "parent_id": "C", "key": "course.main"},
        {"id": "TH", "name": "Thai", "parent_id": None},
    ]
    assert component_excluded_axes(rows) == {"Meals", "Course"}


def test_component_excluded_axes_is_empty_without_the_keyed_roots():
    assert component_excluded_axes(THREE_DEEP) == set()


FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "role_cases.json"
# The same file as Cayenne's cayenne-web/tests/fixtures/role_cases.json; Cayenne's CI pins the same digest.
ROLE_CASES_SHA256 = "b5b1b178ddb8478bb8ddd14b7a47aaad53219ca51966da4565a90c3fa68d9695"


def test_role_cases_is_byte_pinned():
    assert hashlib.sha256(FIXTURE.read_bytes()).hexdigest() == ROLE_CASES_SHA256


@pytest.mark.parametrize("used_as,detected,spec,key", json.loads(FIXTURE.read_text(encoding="utf-8")))
def test_is_component_follows_role_cases(used_as, detected, spec, key):
    assert is_component(used_as, detected, spec) is (key == "role.component")


def test_is_component_is_total():
    # A yield that cannot be read counts as a dish; a Used as outside the two values counts as absent.
    for unreadable in ("component", ["component"], 3, True, [{"kind": "component"}]):
        assert is_component(None, None, unreadable) is False
    assert is_component("bogus", None, {"kind": "component"}) is True

def test_ids_by_key_leaves_out_rows_without_a_key():
    rows = [{"id": "a", "key": "role.dish"}, {"id": "b", "key": None}, {"id": "c"}, {"key": "role.component"}]
    assert ids_by_key(rows) == {"role.dish": "a"}


@pytest.mark.parametrize("roles,expected", [
    (None, False), ([], False), (["dish"], False), (["component"], True), (["dish", "component"], False),
])
def test_component_only_is_a_component_that_is_not_also_a_dish(roles, expected):
    assert component_only(roles) is expected
