"""The link writes and paging the operator scripts share (scripts/category_links.py)."""
from __future__ import annotations

import pytest
from postgrest.exceptions import APIError

from scripts.category_links import add_link, drop_link, paged
from tests.unit.scripts.fake_supabase import FakeSupabase


def _db(links=(), recipes=()) -> FakeSupabase:
    db = FakeSupabase(list(recipes), [])
    db.tables["recipe_categories"] = list(links)
    return db


def _link(link_id: str, user_id: str) -> dict:
    return {"id": link_id, "recipe_id": "r1", "category_id": "c1", "user_id": user_id}


def test_add_link_twice_leaves_one():
    db = _db()
    add_link(db, "u1", "r1", "c1")
    add_link(db, "u1", "r1", "c1")
    assert [(r["recipe_id"], r["category_id"], r["user_id"]) for r in db.tables["recipe_categories"]] == [
        ("r1", "c1", "u1")]


def test_drop_link_leaves_another_accounts_link():
    db = _db(links=[_link("l1", "u2")])
    drop_link(db, "u1", "r1", "c1")
    assert db.tables["recipe_categories"] == [_link("l1", "u2")]
    drop_link(db, "u2", "r1", "c1")
    assert db.tables["recipe_categories"] == []


def test_a_write_the_database_refuses_raises():
    db = FakeSupabase([], [])  # no recipe_categories relation
    for write in (add_link, drop_link):
        with pytest.raises(APIError):
            write(db, "u1", "r1", "c1")


def test_paged_reads_past_one_page():
    db = _db(recipes=[{"id": f"{n:04d}"} for n in range(501)])
    assert len(paged(lambda: db.table("recipes").select("id"))) == 501
