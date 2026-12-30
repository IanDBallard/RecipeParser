"""DeliveryWorker, Translate again, a restore's original and the copy rules over Cayenne's real functions, on a
LOCAL database (foreign-language recipes D3, D6, D7, D12).

Skipped unless ``AI_SEARCH_TEST_ADMIN_DSN`` names a local database; see ``ai_search/local_db.py``. Every test
runs in one transaction, its seed included, and is rolled back: the database is shared and keeps no row of it.
Inside one transaction ``now()`` stands still, so a lease never lapses here and each claim of a row carries the
same ``claimed_at``.

The tests marked ``complete`` need 20261221200000_recipe_originals_complete.sql (``write_recipe`` that never
reads an archive's ``delivery_free``, ``recipe_duplicate_of`` and the two counts), and skip on a database
without it. Until it is live they are run inside a transaction that applies it and is rolled back.
"""
from __future__ import annotations

import gzip
import json
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from unittest.mock import create_autospec

import httpx
import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError
from psycopg import sql

from recipeparser.adapters import translate_api
from recipeparser.adapters.ai_gate import AiGate, Allowance
from recipeparser.adapters.delivery_worker import DeliveryWorker
from recipeparser.core.fsm import PipelineController
from recipeparser.core.pipeline import RecipePipeline
from recipeparser.core.ports import CategorySource
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.translation import translate_recipe
from recipeparser.exceptions import DailyQuotaExhaustedError
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.writers.supabase import write_recipe_to_supabase
from recipeparser.models import ARRIVAL_TEXT_COLUMNS, SOURCE_TEXT_COLUMNS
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


# ── The complete migration: a restore's original, the walk and the counts ────

@pytest.fixture(name="complete")
def complete_fixture(cook: Cook) -> Cook:
    if cook.conn.execute("select to_regproc('public.recipe_duplicate_of') is null").fetchone() == (True,):
        pytest.skip("needs 20261221200000_recipe_originals_complete.sql, not applied to this database")
    return cook


# Trailing and leading spaces, an inner newline, a null note and no steps: what a restore must not tidy.
UNTIDY = {"title": f"Risotto allo {SECRET}  ", "ingredient_lines": [" 320 g di riso", "1,5 dl di vino\n(secco) "],
          "direction_steps": [], "notes": None, "description": "  Un classico. "}


class _NoAiClient:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a restore must not call the AI client ({name})")


def _export(cook: Cook, rid: str) -> Dict[str, Any]:
    """The recipe as Cayenne's export carries it in _cayenne_meta: the master, its language and region, its
    original as the device holds the row."""
    master, original = cook.conn.execute(
        "select to_jsonb(r), to_jsonb(o) from public.recipes r join public.recipe_originals o using (id)"
        " where r.id = %s", (rid,)).fetchone()
    meta = {k: master[k] for k in (*SOURCE_TEXT_COLUMNS, *ARRIVAL_TEXT_COLUMNS,
                                   "language", "source_region", "source_region_from")}
    return {**meta, "structured_ingredients": [], "tokenized_directions": [], "categories": [],
            "grid_categories": {}, "embedding": [0.1] * 1536, "original": original}


def _restore(cook: Cook, meta: Dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The archive through the real reader, pipeline and writer, whose one HTTP call reaches the local function."""
    path = tmp_path / "restore.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("r.paprikarecipe", gzip.compress(json.dumps({"name": "r", "_cayenne_meta": meta}).encode()))
    monkeypatch.setenv("SUPABASE_URL", "https://local.invalid")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "local-only")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")

    def post(url: str, *, headers: Any, json: Dict[str, Any], timeout: float) -> httpx.Response:
        assert url == "https://local.invalid/rest/v1/rpc/write_recipe"
        return httpx.Response(200, json=cook.sb.rpc("write_recipe", json).execute().data)

    monkeypatch.setattr("recipeparser.io.writers.supabase.httpx.post", post)
    written: List[str] = []
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(client=_NoAiClient(), controller=PipelineController(),
                              category_source=create_autospec(CategorySource, instance=True), rpm=9999)
    pipeline.run(PaprikaReader().read(str(path)), base_language="en",
                 on_result=lambda recipe, ai: written.append(
                     write_recipe_to_supabase(recipe, cook.id, ai_processed=ai)))
    (rid,) = written
    return rid


def _restored(cook: Cook, rid: str) -> Any:
    """Whether the master is as delivered, by the trigger's flag and by the hash, and the delivery's state."""
    return cook.conn.execute(
        "select o.master_unchanged, o.delivered_hash = public.recipe_text_hash(r), o.delivery, o.delivery_error,"
        "       o.delivery_free, o.kind"
        "  from public.recipes r join public.recipe_originals o using (id) where r.id = %s", (rid,)).fetchone()


def test_a_restored_unchanged_recipe_comes_back_unchanged_and_its_delivery_is_never_free(
    complete: Cook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cook = complete
    rid = cook.add(free=True, text=UNTIDY)
    meta = _export(cook, rid)
    assert meta["original"]["delivery_free"] is True  # the archive says free; the database must not believe it
    cook.conn.execute("delete from public.recipes where id = %s", (rid,))  # so the claim below reaches the copy
    new = _restore(cook, meta, tmp_path, monkeypatch)
    assert _restored(cook, new) == (True, True, "pending", None, False, "found")
    text = cook.conn.execute(
        "select title, ingredient_lines, direction_steps, notes, description from public.recipes where id = %s",
        (new,)).fetchone()
    assert dict(zip(UNTIDY, text)) == UNTIDY
    cook.conn.execute("update public.recipe_originals set updated_at = '2000-01-01' where id = %s", (new,))
    (claimed,) = cook.sb.rpc("claim_deliveries", {"p_limit": 1}).execute().data
    assert (claimed["id"], claimed["delivery_free"], claimed["master_unchanged"]) == (new, False, True)


def test_a_restored_changed_recipe_comes_back_changed(
    complete: Cook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cook = complete
    meta = {**_export(cook, cook.add(free=False, text=UNTIDY)), "title": "Il mio risotto"}  # edited, then exported
    assert _restored(cook, _restore(cook, meta, tmp_path, monkeypatch)) == (
        False, False, "pending", None, False, "found")


def test_a_restore_is_recorded_as_one_and_keeps_its_region_record(
    complete: Cook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    cook = complete
    record = {"country": "GB", "source_country": "US", "table_version": "2026-12-27.1", "lines": []}
    meta = _export(cook, cook.add(free=False, text=UNTIDY))
    meta["original"]["region_adjustment"] = record
    new = _restore(cook, meta, tmp_path, monkeypatch)
    assert cook.conn.execute(
        "select mode, outcome, translated from public.region_step_runs where recipe_id = %s", (new,),
    ).fetchall() == [("restore", "restored", False)]
    assert cook.conn.execute(
        "select region_adjustment from public.recipe_originals where id = %s", (new,)).fetchone() == (record,)


@pytest.mark.parametrize("delivery, error", [("stopped", "failed"), ("done", "master_changed"), ("done", None)])
def test_a_restored_delivery_keeps_its_state(
    complete: Cook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, delivery: str, error: Optional[str],
) -> None:
    cook = complete
    rid = cook.add(free=False, text=UNTIDY)
    cook.conn.execute("update public.recipe_originals set delivery = %s, delivery_error = %s where id = %s",
                      (delivery, error, rid))
    new = _restore(cook, _export(cook, rid), tmp_path, monkeypatch)
    assert _restored(cook, new) == (True, True, delivery, error, False, "found")


def _copy_for(cook: Cook, recipient: Cook, source: str) -> str:
    """The recipient's unchanged copy of ``source``, as copy_shared_item leaves it: copied_from_recipe_id set and
    a received original of the same text."""
    meta = _export(cook, source)
    row = {"user_id": recipient.id, "copied_from_recipe_id": source, "structured_ingredients": [],
           "tokenized_directions": [], "embedding": EMBEDDING, **{c: meta[c] for c in SOURCE_TEXT_COLUMNS}}
    return str(cook.sb.rpc("write_recipe", {
        "p_row": row, "p_language": "it", "p_source_region": None, "p_source_region_from": None,
        "p_ai_processed": False, "p_archive": {**meta["original"], "kind": "received"},
    }).execute().data)


def _duplicate_of(cook: Cook, source: str, recipient: str) -> Optional[str]:
    return cook.sb.rpc("recipe_duplicate_of", {"p_source": source, "p_recipient": recipient}).execute().data


def test_recipe_duplicate_of_walks_back_only_through_copies_known_unchanged(complete: Cook) -> None:
    a = complete
    b, c = Cook(a.conn), Cook(a.conn)
    x = a.add(free=False)
    y = _copy_for(a, b, x)
    assert _duplicate_of(a, x, b.id) == y        # the copy b has of it
    assert _duplicate_of(a, x, a.id) == x        # a's own
    assert _duplicate_of(a, y, a.id) == x        # b's unchanged copy, shared back to a: the walk
    assert _duplicate_of(a, y, c.id) is None     # c has neither
    a.conn.execute("update public.recipe_originals set kind = 'as_of_migration' where id = %s", (y,))
    assert _duplicate_of(a, y, a.id) is None     # not known to be unchanged: the walk stops
    a.conn.execute("update public.recipe_originals set kind = 'received' where id = %s", (y,))
    a.conn.execute("update public.recipes set title = 'Il risotto di B' where id = %s", (y,))
    assert _duplicate_of(a, y, a.id) is None     # b changed it


def _left(cook: Cook) -> Optional[int]:
    row = cook.conn.execute("select public.allowance_left(a) from public.ai_allowance a where a.user_id = %s",
                            (cook.id,)).fetchone()
    return row[0] if row else 0


def test_the_share_count_counts_what_the_accept_would_send_for_translation(complete: Cook) -> None:
    a = complete
    b = Cook(a.conn)
    x = a.add(free=False)
    share = a.sb.rpc("create_recipe_share", {
        "p_sender": a.id, "p_sender_email": f"{a.id}@example.test", "p_recipient": b.id,
        "p_recipient_email": f"{b.id}@example.test", "p_recipe_ids": [x]}).execute().data
    (item,) = a.conn.execute("select id from public.recipe_share_items where share_id = %s", (share,)).fetchone()

    def count(caller: str, skip: Optional[List[str]] = None) -> Any:
        return a.sb.rpc("share_translation_count",
                        {"p_caller": caller, "p_share": share, "p_skip": skip or []}).execute().data

    assert count(b.id) == [{"needs_translation": 1, "slots": 1, "slots_left": _left(b)}]
    assert count(b.id, [str(item)]) == [{"needs_translation": 0, "slots": 0, "slots_left": _left(b)}]
    assert count(a.id) == []                     # not the recipient: no row, which the endpoint answers 404
    a.conn.execute("update public.ai_allowance set exempt = true where user_id = %s", (b.id,))
    assert count(b.id)[0]["slots_left"] is None  # exempt
    a.conn.execute("delete from public.ai_allowance where user_id = %s", (b.id,))
    assert count(b.id)[0]["slots_left"] == 0     # no allowance row
    _copy_for(a, b, x)
    assert count(b.id)[0]["needs_translation"] == 0  # b has it already
    a.conn.execute("update public.recipe_shares set status = 'declined' where id = %s", (share,))
    assert count(b.id) == []                     # no longer pending: no row, which the endpoint answers 409


def test_the_household_count_answers_only_a_member_who_may_copy(complete: Cook) -> None:
    a = complete
    b, c = Cook(a.conn), Cook(a.conn)
    x = a.add(free=False)
    a.conn.execute("insert into public.household_links (viewer_id, member_id) values (%s, %s)", (b.id, a.id))
    a.conn.execute("insert into public.household_shared_recipes (viewer_id, recipe_id) values (%s, %s)", (b.id, x))

    def count(caller: str) -> Any:
        return a.sb.rpc("household_translation_count", {"p_caller": caller, "p_recipe": x}).execute().data

    assert count(b.id) == [{"needs_translation": 1, "slots": 1, "slots_left": _left(b)}]
    assert count(c.id) == []                     # no row, which the endpoint answers 404
