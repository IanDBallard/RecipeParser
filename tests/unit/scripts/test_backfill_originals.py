"""scripts/backfill_originals.py: every existing recipe gets its original (D10)."""
import importlib.util
import socket
from pathlib import Path

import pytest
from postgrest.exceptions import APIError

from tests.unit.scripts.fake_supabase import FakeSupabase

_spec = importlib.util.spec_from_file_location(
    "backfill_originals", Path(__file__).parents[3] / "scripts" / "backfill_originals.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

ID = "00000000-0000-0000-0000-0000000000{:02d}".format
ENGLISH = {
    "title": "Chicken Soup",
    "ingredient_lines": ["2 cups chicken stock", "1 carrot, diced", "salt"],
    "direction_steps": ["Simmer the stock with the carrot and the chicken for twenty minutes."],
    "notes": None, "description": None,
}
ITALIAN = {
    "title": "Pasta al Pomodoro",
    "ingredient_lines": ["400 g di spaghetti", "500 g di pomodori maturi", "un pizzico di sale"],
    "direction_steps": ["Cuocete la pasta in abbondante acqua salata e scolatela al dente."],
    "notes": "Il basilico va aggiunto alla fine.", "description": None,
}


def _recipe(n, body=ENGLISH, body_rev=0, copied=None):
    return {"id": ID(n), "title": body["title"], **{k: body[k] for k in
            ("ingredient_lines", "direction_steps", "notes", "description")},
            "body_rev": body_rev, "copied_from_recipe_id": copied}


def _db(*recipes, originals=()):
    return FakeSupabase(list(recipes), [{"id": i} for i in originals])


def test_kind_follows_body_rev_and_where_the_recipe_was_copied_from():
    assert mod.kind_of({"body_rev": 0, "copied_from_recipe_id": None}) == "found"
    assert mod.kind_of({"body_rev": 0, "copied_from_recipe_id": ID(9)}) == "received"
    assert mod.kind_of({"body_rev": 1, "copied_from_recipe_id": None}) == "as_of_migration"
    assert mod.kind_of({"body_rev": 3, "copied_from_recipe_id": ID(9)}) == "as_of_migration"


def test_each_recipe_is_labelled_with_the_language_of_its_own_words_and_its_kind():
    db = _db(_recipe(1), _recipe(2, ITALIAN, body_rev=4), _recipe(3, copied=ID(7)))
    assert mod.run(db, live=True) == 0
    assert db.backfills == [(ID(1), "en", "found"), (ID(2), "it", "as_of_migration"), (ID(3), "en", "received")]


def test_a_text_the_detector_cannot_decide_is_und_and_is_passed_on():
    short = {**ENGLISH, "title": "Soup", "ingredient_lines": ["salt"], "direction_steps": ["Heat."]}
    db = _db(_recipe(1, short))
    assert mod.run(db, live=True) == 0
    assert db.backfills == [(ID(1), "und", "found")]


def test_a_double_encoded_body_is_a_failure_by_id_and_the_rest_go_on(capsys):
    broken = {**_recipe(1), "ingredient_lines": '["1 egg"]'}
    db = _db(broken, _recipe(2))
    assert mod.run(db, live=True) == 1
    assert [b[0] for b in db.backfills] == [ID(2)]
    out = capsys.readouterr().out
    assert ID(1) in out and "Chicken Soup" not in out


def test_it_repeats_until_a_pass_finds_none(capsys):
    db = _db(_recipe(1), _recipe(2))
    db.fail_for = {ID(2)}
    original_rpc = db.rpc
    calls = {"n": 0}

    def flaky(name, params):
        # The second recipe fails on the first pass only: a second pass is needed, and fills it.
        if name == "backfill_original" and str(params["p_id"]) == ID(2):
            calls["n"] += 1
            if calls["n"] > 1:
                db.fail_for = set()
        return original_rpc(name, params)

    db.rpc = flaky
    assert mod.run(db, live=True) == 0
    assert sorted(b[0] for b in db.backfills) == [ID(1), ID(2)]
    out = capsys.readouterr().out
    assert out.count("pass ") == 3          # fill one and fail one, fill the other, find none
    assert "1 failed" in out


def test_a_pass_that_fills_nothing_while_requests_fail_stops_and_exits_1(capsys):
    db = _db(_recipe(1))
    db.fail_for = {ID(1)}
    assert mod.run(db, live=True) == 1
    assert capsys.readouterr().out.count("pass ") == 1


def test_a_false_answer_is_nothing_to_fill_and_does_not_make_the_loop_endless(capsys):
    db = _db(_recipe(1), _recipe(2))
    db.no_backfill = {ID(1)}                # deleted since the page was read
    assert mod.run(db, live=True) == 1      # it still has no original: not a clean finish
    assert db.backfills == [(ID(2), "en", "found")]
    assert capsys.readouterr().out.count("pass ") == 2


def test_a_recipe_with_an_original_is_left_alone():
    db = _db(_recipe(1), _recipe(2), originals=[ID(1)])
    assert mod.run(db, live=True) == 0
    assert [b[0] for b in db.backfills] == [ID(2)]


def test_a_dry_run_makes_one_pass_writes_nothing_and_prints_what_it_would_write(capsys):
    db = _db(_recipe(1), _recipe(2, ITALIAN, body_rev=2), _recipe(3))
    assert mod.run(db, live=False) == 0
    assert db.backfills == [] and db.rpcs == []
    out = capsys.readouterr().out
    assert out.count("pass ") == 1
    assert "3 recipe(s) without an original" in out
    assert "found: 2" in out and "as_of_migration: 1" in out
    assert "en: 2" in out and "it: 1" in out
    assert "DRY RUN" in out


def test_the_counts_are_per_kind_and_per_language_and_name_no_recipe(capsys):
    db = _db(_recipe(1), _recipe(2, ITALIAN, body_rev=2))
    assert mod.run(db, live=True) == 0
    out = capsys.readouterr().out
    assert "Total" in out and "found: 1" in out and "as_of_migration: 1" in out and "it: 1" in out
    for title in ("Chicken Soup", "Pasta al Pomodoro", "pomodori"):
        assert title not in out


def test_a_library_over_the_row_cap_is_read_whole():
    db = _db(*[_recipe(n) for n in range(1, 8)])
    db.max_rows = 3
    assert mod.run(db, live=True, page=3) == 0
    assert len(db.backfills) == 7


def test_detection_and_the_loop_open_no_socket_of_their_own(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("a network call")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    db = _db(_recipe(1))
    assert mod.run(db, live=True) == 0


def test_a_failure_message_quotes_none_of_the_body(capsys):
    db = _db({**_recipe(1), "direction_steps": '["Simmer the secret stock"]'})
    assert mod.run(db, live=True) == 1
    assert "secret" not in capsys.readouterr().out


def test_a_failed_request_prints_the_id_the_class_and_the_code_and_nothing_the_error_says(capsys):
    db = _db(_recipe(1))
    def refusing(name, params):
        raise APIError({"message": "secret message", "code": "23514", "hint": "secret hint",
                        "details": "Failing row contains (Chicken Soup, 2 cups chicken stock)"})

    db.rpc = refusing
    assert mod.run(db, live=True) == 1
    out = capsys.readouterr().out
    assert ID(1) in out and "APIError" in out and "23514" in out
    for quoted in ("secret", "Chicken Soup", "chicken stock"):
        assert quoted not in out


def test_a_type_error_that_is_not_a_body_column_is_not_called_one(monkeypatch):
    monkeypatch.setattr(mod, "kind_of", lambda recipe: (_ for _ in ()).throw(TypeError("a bug")))
    with pytest.raises(TypeError, match="a bug"):
        mod.run(_db(_recipe(1)), live=True)


def test_a_progress_line_of_counts_is_printed_every_so_many_recipes(monkeypatch, capsys):
    monkeypatch.setattr(mod, "PROGRESS_EVERY", 2)
    db = _db(*[_recipe(n) for n in range(1, 6)])
    assert mod.run(db, live=True) == 0
    out = capsys.readouterr().out
    assert "2 filled so far: found: 2" in out and "4 filled so far: found: 4" in out
    assert "Chicken Soup" not in out


def test_a_dry_run_that_could_not_read_a_recipe_exits_1():
    db = _db({**_recipe(1), "ingredient_lines": '["1 egg"]'}, _recipe(2))
    assert mod.run(db, live=False) == 1


def test_a_run_stopped_by_false_answers_says_how_many_are_left(capsys):
    db = _db(_recipe(1), _recipe(2))
    db.no_backfill = {ID(1), ID(2)}
    assert mod.run(db, live=True) == 1
    assert "2 recipe(s) still have no original" in capsys.readouterr().out


def test_recipe_bodies_are_read_fifty_at_a_time():
    assert mod.BODY_PAGE == 50
    import inspect
    assert inspect.signature(mod.run).parameters["page"].default == 50
