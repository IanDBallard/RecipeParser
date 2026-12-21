"""scripts/original_text.py: the one call every correction script makes, and its count."""
import pytest

from scripts import original_text
from tests.unit.scripts.fake_supabase import FakeSupabase

A = "00000000-0000-0000-0000-00000000000a"


def _db(outcome="both"):
    return FakeSupabase([], [], {A: outcome})


def test_only_values_that_differ_from_the_original_are_sent():
    db, counts = _db(), original_text.Outcomes()
    original = {"id": A, "title": "Soup", "notes": "old"}
    original_text.correct(db, A, original, {"title": "Soup", "notes": "new"}, counts)
    assert db.rpcs == [(A, {"notes": "new"})]


def test_no_call_is_made_when_nothing_differs():
    db, counts = _db(), original_text.Outcomes()
    original_text.correct(db, A, {"id": A, "title": "Soup"}, {"title": "Soup"}, counts)
    assert db.rpcs == [] and counts.total == 0


@pytest.mark.parametrize("answer", ["both", "original", "not_found"])
def test_each_answer_is_counted(answer):
    db, counts = _db(answer), original_text.Outcomes()
    original_text.correct(db, A, {"id": A, "title": "x"}, {"title": "y"}, counts)
    assert getattr(counts, answer) == 1 and counts.total == 1


def test_an_answer_the_function_does_not_give_fails_loudly():
    db, counts = _db("sideways"), original_text.Outcomes()
    with pytest.raises(ValueError, match="sideways"):
        original_text.correct(db, A, {"id": A, "title": "x"}, {"title": "y"}, counts)


def test_a_key_that_is_not_source_text_is_refused_by_the_database_double():
    from postgrest.exceptions import APIError
    db, counts = _db(), original_text.Outcomes()
    with pytest.raises(APIError):
        original_text.correct(db, A, {"id": A, "rating": 1}, {"rating": 5}, counts)


def test_read_originals_pages_through_every_row():
    originals = [{"id": f"00000000-0000-0000-0000-{i:012d}", "title": str(i)} for i in range(1, 8)]
    db = FakeSupabase([], originals)
    assert [r["title"] for r in original_text.read_originals(db, "id,title", page=3)] == [str(i) for i in range(1, 8)]
