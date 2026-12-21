"""DeliveryWorker over Cayenne's real functions, on a LOCAL database (foreign-language recipes D3).

Skipped unless ``AI_SEARCH_TEST_ADMIN_DSN`` names a local database; see ``ai_search/local_db.py``. Every test
runs in one transaction, its seed included, and is rolled back: the database is shared and keeps no row of it.
Inside one transaction ``now()`` stands still, so a lease never lapses here and each claim of a row carries the
same ``claimed_at``.
"""
from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any, Callable, Dict, Optional
from unittest.mock import create_autospec

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError
from psycopg import sql

from recipeparser.adapters import translate_api
from recipeparser.adapters.ai_gate import AiGate, Allowance
from recipeparser.adapters.delivery_worker import DeliveryWorker
from recipeparser.core.translation import translate_recipe
from recipeparser.exceptions import DailyQuotaExhaustedError
from tests.unit.ai_search.local_db import EMBEDDING, admin_dsn

SECRET = "zafferanone"
ITALIAN = {"title": f"Risotto allo {SECRET}", "ingredient_lines": ["320 g di riso", "1,5 dl di vino"],
           "direction_steps": ["Tostare il riso.", "Cuocere per 18 minuti."]}
ENGLISH = {"title": "Saffron risotto", "ingredient_lines": ["320 g rice", "1.5 dl wine"],
           "direction_steps": ["Toast the rice.", "Cook for 18 minutes."]}


class _Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Call:
    def __init__(self, run: Callable[[], Any]) -> None:
        self._run = run

    def execute(self) -> _Result:
        return _Result(self._run())


class LocalRpc:
    """``.rpc(name, params).execute().data`` over one connection, as PostgREST answers it: the parameters read
    from the JSON body by the function's own names and types, the answer made JSON by the database, each call
    under a savepoint and as ``service_role``, and an error raised as the ``APIError`` the client raises."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn
        self.before: Dict[str, Callable[[], Any]] = {}  # what happens just before a function runs, once

    def rpc(self, name: str, params: Dict[str, Any]) -> _Call:
        return _Call(lambda: self._run(name, params))

    def _run(self, name: str, params: Dict[str, Any]) -> Any:
        if name in self.before:
            self.before.pop(name)()
        found = self._conn.execute(
            "select p.proretset, p.prorettype = 'void'::regtype,"
            "       (select jsonb_object_agg(p.proargnames[i], format_type(p.proargtypes[i - 1], null))"
            "          from generate_series(1, p.pronargs) i), p.pronargs - p.pronargdefaults"
            "  from pg_proc p where p.pronamespace = 'public'::regnamespace and p.proname = %s", (name,),
        ).fetchall()
        if len(found) != 1 or not set(params) <= set(found[0][2]) or len(params) < found[0][3]:
            raise APIError({"code": "PGRST202", "message": f"no function public.{name} with these parameters"})
        returns_set, returns_void, types, _ = found[0]
        query = sql.SQL(
            "select {answer} from json_to_record(%s::json) as body({columns}), lateral public.{name}({arguments}) as f"
        ).format(
            answer=sql.SQL("count(*)" if returns_void else "coalesce(json_agg(to_json(f)), '[]')"),
            columns=sql.SQL(", ").join(sql.SQL("{} {}").format(sql.Identifier(p), sql.SQL(types[p])) for p in params),
            name=sql.Identifier(name),
            arguments=sql.SQL(", ").join(sql.SQL("{0} => body.{0}").format(sql.Identifier(p)) for p in params),
        )
        try:
            with self._conn.transaction():
                self._conn.execute("set local role service_role")
                row = self._conn.execute(query, (json.dumps(params),)).fetchone()
                self._conn.execute("reset role")
        except psycopg.Error as exc:
            raise APIError({"code": exc.sqlstate, "message": exc.diag.message_primary, "hint": None,
                            "details": exc.diag.message_detail}) from None
        assert row is not None
        if returns_void:
            return []
        return row[0] if returns_set else row[0][0]


class Cook:
    """One seeded cook, whose base language is English, and what the tests read of their rows."""

    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self.conn, self.id, self.sb = conn, str(uuid.uuid4()), LocalRpc(conn)
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (self.id, f"{self.id}@example.test"))

    def add(self, *, free: bool, text: Optional[Dict[str, Any]] = None) -> str:
        """An Italian recipe, written with its original as an import writes it."""
        row = {"user_id": self.id, "structured_ingredients": [], "tokenized_directions": [], "embedding": EMBEDDING,
               **(text or ITALIAN)}
        rid = self.sb.rpc("write_recipe", {
            "p_row": row, "p_language": "it", "p_source_region": None, "p_source_region_from": None,
            "p_ai_processed": free,
        }).execute().data
        assert self.original(rid) == ("pending", None, 0, False)
        return str(rid)

    def original(self, rid: str) -> Any:
        """The delivery's state, error and tries, and whether it is leased."""
        return self.conn.execute(
            "select delivery, delivery_error, delivery_attempts, claimed_at is not null"
            "  from public.recipe_originals where id = %s", (rid,)).fetchone()

    def master(self, rid: str) -> Any:
        return self.conn.execute("select title, language from public.recipes where id = %s", (rid,)).fetchone()

    def spent(self) -> int:
        row = self.conn.execute(
            "select recipes_processed from public.ai_allowance where user_id = %s", (self.id,)).fetchone()
        assert row is not None
        return int(row[0])

    def allowance(self, user_id: str) -> Optional[Allowance]:
        row = self.conn.execute(
            "select a.recipe_cap, a.exempt, public.allowance_left(a) from public.ai_allowance a where a.user_id = %s",
            (user_id,)).fetchone()
        return Allowance(*row) if row else None

    def poll(self, translate: Any, **over: Any) -> int:
        # First in the queue, so a poll of one row claims this cook's and no other's.
        self.conn.execute("update public.recipe_originals set updated_at = '2000-01-01' where user_id = %s", (self.id,))
        return DeliveryWorker(self.sb, None, translate=translate, batch=1, concurrency=1,
                              allowance=self.allowance, **over).run_once()


@pytest.fixture(name="cook")
def cook_fixture() -> Iterator[Cook]:
    with psycopg.connect(admin_dsn()) as conn:
        try:
            yield Cook(conn)
        finally:
            conn.rollback()


def _translate(side_effect: Any = None) -> Any:
    return create_autospec(translate_recipe, side_effect=side_effect or (lambda text, *_, **__: {**text, **ENGLISH}))


@pytest.mark.parametrize("free, spent", [(True, 0), (False, 1)])
def test_a_waiting_italian_recipe_lands_in_english(cook: Cook, free: bool, spent: int) -> None:
    rid, translate = cook.add(free=free), _translate()
    assert cook.poll(translate) == 1
    (text, source, target, _), _ = translate.call_args
    assert (source, target, len(text)) == ("it", "en", 10)
    assert cook.original(rid) == ("done", None, 0, False)
    assert cook.master(rid) == ("Saffron risotto", "en")
    assert cook.spent() == spent


def test_no_slot_left_stops_a_paid_delivery_unasked(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    cook.conn.execute("update public.ai_allowance set recipes_processed = recipe_cap where user_id = %s", (cook.id,))
    assert cook.poll(translate) == 1
    translate.assert_not_called()
    assert cook.original(rid) == ("stopped", "no_allowance", 0, False)


def test_numbers_refused_three_times_stop_the_delivery(cook: Cook) -> None:
    rid = cook.add(free=False)
    translate = _translate(lambda text, *_, **__: {**text, **ENGLISH, "title": "3 risottos"})
    for tries, state in ((1, "pending"), (2, "pending"), (3, "stopped")):
        assert cook.poll(translate) == 1
        assert cook.original(rid) == (state, "numbers_changed" if state == "stopped" else None, tries, False)
    assert translate.call_count == 3 and cook.spent() == 0


def test_a_master_edited_during_the_translation_keeps_the_edit(cook: Cook) -> None:
    rid = cook.add(free=False)

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        cook.conn.execute("update public.recipes set title = 'Il mio risotto' where id = %s", (rid,))
        return {**text, **ENGLISH}

    assert cook.poll(_translate(translate)) == 1
    assert cook.original(rid) == ("done", "master_changed", 0, False)
    assert cook.master(rid) == ("Il mio risotto", "it")
    assert cook.spent() == 0


def test_a_master_edited_before_the_claim_costs_no_call(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    cook.conn.execute(  # as regeneration leaves an edited recipe: its derivation caught up
        "update public.recipes set title = 'Il mio risotto' where id = %s", (rid,))
    cook.conn.execute("update public.recipes set derived_rev = body_rev where id = %s", (rid,))
    assert cook.poll(translate) == 1
    translate.assert_not_called()
    assert cook.original(rid) == ("done", "master_changed", 0, False)


def test_a_region_corrected_during_the_translation_drops_the_text_and_spends_nothing(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    cook.sb.before["deliver_recipe"] = lambda: cook.conn.execute(
        "update public.recipes set source_region = 'CH' where id = %s", (rid,))
    assert cook.poll(translate) == 1
    assert translate.call_count == 1
    assert cook.original(rid) == ("pending", None, 0, False)
    assert cook.master(rid) == (ITALIAN["title"], "it")
    assert cook.spent() == 0


def test_an_edit_undone_before_it_is_reported_leaves_the_row_waiting(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    retitle = "update public.recipes set title = %s where id = %s"
    cook.conn.execute(retitle, ("Il mio risotto", rid))
    cook.conn.execute("update public.recipes set derived_rev = body_rev where id = %s", (rid,))
    cook.sb.before["deliver_recipe"] = lambda: cook.conn.execute(retitle, (ITALIAN["title"], rid))
    assert cook.poll(translate) == 1
    translate.assert_not_called()
    assert "deliver_recipe" not in cook.sb.before  # it was reported
    assert cook.original(rid) == ("pending", None, 0, False)
    assert cook.spent() == 0


def test_a_recipe_deleted_during_the_translation_is_lost(cook: Cook, caplog: pytest.LogCaptureFixture) -> None:
    rid = cook.add(free=False)

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        cook.conn.execute("delete from public.recipes where id = %s", (rid,))
        return {**text, **ENGLISH}

    with caplog.at_level("INFO"):
        assert cook.poll(_translate(translate)) == 1
    assert cook.original(rid) is None
    assert any(rid in m and "lost" in m for m in caplog.messages)
    assert cook.spent() == 0


def test_a_text_the_table_refuses_is_a_counted_try_and_spends_no_slot(
    cook: Cook, caplog: pytest.LogCaptureFixture,
) -> None:
    rid = cook.add(free=False)
    with caplog.at_level("DEBUG"):
        assert cook.poll(_translate(lambda text, *_, **__: {**text, **ENGLISH, "title": None})) == 1
    assert cook.original(rid) == ("pending", None, 1, False)
    assert cook.master(rid) == (ITALIAN["title"], "it")
    assert cook.spent() == 0
    assert "APIError (23502)" in caplog.text
    assert SECRET not in caplog.text and "rice" not in caplog.text


def test_a_used_up_quota_clears_the_lease_and_counts_no_try(cook: Cook) -> None:
    rid = cook.add(free=False)
    with pytest.raises(DailyQuotaExhaustedError):
        cook.poll(_translate(DailyQuotaExhaustedError(3600)))
    assert cook.original(rid) == ("pending", "ai_unavailable", 0, False)
    assert cook.poll(_translate()) == 1
    assert cook.original(rid) == ("done", None, 0, False)


def test_a_paused_ai_keeps_the_lease_so_the_row_is_not_claimed_at_once(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    assert cook.poll(translate, ai_allowed=lambda _u: False) == 1
    translate.assert_not_called()
    assert cook.original(rid) == ("pending", "ai_unavailable", 0, True)
    held = cook.sb.rpc("claim_deliveries", {"p_limit": 1}).execute().data
    assert rid not in [row["id"] for row in held]


# ── Translate again, through the endpoint's code ─────────────────────────────


def _verify() -> Dict[str, Any]:
    raise AssertionError("the test overrides the auth dependency")


def _press(sb: LocalRpc, caller: str, rid: str) -> Any:
    app = FastAPI()
    app.include_router(translate_api.build_router(_verify, create_autospec(AiGate, instance=True), lambda: sb))
    app.dependency_overrides[_verify] = lambda: {"sub": caller}
    return TestClient(app).post(f"/recipes/{rid}/translate")


def test_translate_again_queues_a_stopped_delivery_only_with_a_slot(cook: Cook) -> None:
    rid, translate = cook.add(free=False), _translate()
    used_up = "update public.ai_allowance set recipes_processed = recipe_cap where user_id = %s"
    cook.conn.execute(used_up, (cook.id,))
    assert cook.poll(translate) == 1
    assert cook.original(rid) == ("stopped", "no_allowance", 0, False)
    assert _press(cook.sb, cook.id, rid).json() == {"result": "no_allowance"}
    cook.conn.execute("update public.ai_allowance set recipes_processed = 0 where user_id = %s", (cook.id,))
    assert _press(cook.sb, cook.id, rid).json() == {"result": "queued"}
    assert cook.original(rid) == ("pending", None, 0, False)
    assert _press(cook.sb, cook.id, rid).json() == {"result": "refused"}  # already waiting
    assert cook.poll(translate) == 1
    assert cook.original(rid) == ("done", None, 0, False)
    assert _press(cook.sb, cook.id, rid).json() == {"result": "refused"}  # landed


def test_translate_again_answers_changed_for_a_master_edited_since_its_delivery(cook: Cook) -> None:
    rid = cook.add(free=False)
    cook.conn.execute("update public.recipes set title = 'Il mio risotto' where id = %s", (rid,))
    cook.conn.execute("update public.recipes set derived_rev = body_rev where id = %s", (rid,))
    assert cook.poll(_translate()) == 1
    assert cook.original(rid) == ("done", "master_changed", 0, False)
    assert _press(cook.sb, cook.id, rid).json() == {"result": "changed"}
    assert cook.original(rid) == ("done", "master_changed", 0, False)


def test_translate_again_of_another_cooks_recipe_is_404(cook: Cook) -> None:
    rid, other = cook.add(free=False), Cook(cook.conn)
    cook.conn.execute("update public.recipe_originals set delivery = 'stopped', delivery_error = 'failed'"
                      " where id = %s", (rid,))
    assert _press(cook.sb, other.id, rid).status_code == 404
    assert _press(cook.sb, other.id, str(uuid.uuid4())).status_code == 404
    assert cook.original(rid) == ("stopped", "failed", 0, False)
