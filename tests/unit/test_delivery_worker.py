"""DeliveryWorker: claim_deliveries -> translate_recipe -> the numbers check -> deliver_recipe (foreign-language
recipes D3), over the strict stand-in of delivery_fakes.py. test_delivery_sql.py drives it over the real functions."""
from __future__ import annotations

import asyncio
import copy
import datetime
import logging
import time
from typing import Any, Callable, Dict, List, Optional, Sequence
from unittest.mock import create_autospec

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser import usage
from recipeparser.adapters import api, delivery_worker
from recipeparser.adapters.ai_gate import AiGate, Allowance
from recipeparser.adapters.delivery_worker import CLAIM_USABLE_SECONDS, DeliveryWorker
from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.regen_worker import run_workers
from recipeparser.config import HTTP_TIMEOUT_SECS
from recipeparser.core.numbers_check import read_side
from recipeparser.core.place_references import reference_id
from recipeparser.core.translation import translate_recipe
from recipeparser.exceptions import (
    AiPaymentRequiredError,
    DailyQuotaExhaustedError,
    JobCancelledError,
    ModelCallError,
    ModelUnavailableError,
    TranslationShapeError,
)
from tests.unit.delivery_fakes import SOURCE_COLUMNS, FakeDeliveryDb, api_error
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions

SECRET = "zafferanone"
ITALIAN = {"title": f"Risotto allo {SECRET}", "ingredient_lines": ["320 g di riso", "1,5 dl di vino"],
           "direction_steps": ["Tostare il riso.", "Cuocere per 18 minuti."]}
ENGLISH = {"title": "Saffron risotto", "ingredient_lines": ["320 g rice", "1.5 dl wine"],
           "direction_steps": ["Toast the rice.", "Cook for 18 minutes."]}
CLIENT = object()


def _english(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
    return {**text, **copy.deepcopy(ENGLISH)}


def _translate(side_effect: Any = _english) -> Any:
    return create_autospec(translate_recipe, side_effect=side_effect)


class _Clock:
    def __init__(self, *readings: float) -> None:
        self._readings = list(readings)

    def __call__(self) -> float:
        return self._readings.pop(0) if len(self._readings) > 1 else self._readings[0]


def _db(*rids: str, slots: Optional[int] = 3, **over: Any) -> FakeDeliveryDb:
    db = FakeDeliveryDb()
    db.slots["u1"] = slots
    for rid in rids or ("r1",):
        db.add(rid, ITALIAN, **over)
    return db


def _worker(db: FakeDeliveryDb, translate: Any = None, **over: Any) -> DeliveryWorker:
    options: Dict[str, Any] = {"clock": lambda: 0.0, "allowance": db.allowance, "usage_client": lambda: db, **over}
    return DeliveryWorker(db, CLIENT, translate=translate or _translate(), **options)


def _state(db: FakeDeliveryDb, rid: str = "r1") -> tuple[Any, ...]:
    o = db.originals[rid]
    return o["delivery"], o["delivery_error"], o["delivery_attempts"]


# ── the poll ─────────────────────────────────────────────────────────────


def test_a_waiting_recipe_is_translated_and_delivered_for_one_slot() -> None:
    db, translate = _db(region="CH"), _translate()
    lease = db.now.isoformat()
    assert _worker(db, translate).run_once() == 1
    original = {**dict.fromkeys(SOURCE_COLUMNS), **ITALIAN}
    translate.assert_called_once_with(original, "it", "en", CLIENT)
    assert db.calls == [
        ("claim_deliveries", {"p_limit": 5}),
        ("deliver_recipe", {"p_id": "r1", "p_claimed_at": lease, "p_text": {**original, **ENGLISH}}),
    ]
    assert _state(db) == ("done", None, 0)
    assert (db.recipes["r1"]["title"], db.recipes["r1"]["language"]) == ("Saffron risotto", "en")
    assert db.slots["u1"] == 2


def test_an_empty_queue_claims_nothing() -> None:
    db = FakeDeliveryDb()
    assert _worker(db).run_once() == 0
    assert db.calls == [("claim_deliveries", {"p_limit": 5})]


def test_the_batch_is_what_the_claim_is_asked_for() -> None:
    db = _db("r1", "r2", "r3")
    assert _worker(db, batch=2).run_once() == 2
    assert db.called("claim_deliveries") == [{"p_limit": 2}]


def test_a_backlog_keeps_its_pause_between_polls() -> None:
    assert vars(DeliveryWorker)["keeps_loop_busy"] is False


# ── steps 1 to 5: nothing is paid for ────────────────────────────────────


def test_a_changed_master_is_reported_without_an_ai_call() -> None:
    db, translate = _db(), _translate()
    db.edit("r1", title="My risotto")
    db.regenerated("r1")
    _worker(db, translate, ai_allowed=lambda _u: False, allowance=lambda _u: None).run_once()  # step 1 comes first
    translate.assert_not_called()
    assert [c["p_text"] for c in db.called("deliver_recipe")] == [None]
    assert _state(db) == ("done", "master_changed", 0)
    assert db.slots["u1"] == 3


@pytest.mark.parametrize("text", [{"title": 7}, {"title": "Torta", "notes": {"it": SECRET}}])
def test_an_original_of_another_shape_stops_the_delivery_before_the_ai_call(
    text: Dict[str, Any], caplog: pytest.LogCaptureFixture,
) -> None:
    db, translate = FakeDeliveryDb(), _translate()
    db.slots["u1"] = 3
    db.add("r1", text)
    with caplog.at_level(logging.DEBUG):
        assert _worker(db, translate).run_once() == 1
    translate.assert_not_called()
    assert _state(db) == ("stopped", "not_translatable", 0)
    assert "TypeError" in caplog.text and SECRET not in _everything_logged(caplog)


def test_an_original_the_check_cannot_read_stops_the_delivery_before_the_ai_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, translate = _db(region="CH"), _translate()
    reader = create_autospec(read_side, side_effect=ValueError("unreadable"))
    monkeypatch.setattr(delivery_worker, "read_side", reader)
    _worker(db, translate).run_once()
    translate.assert_not_called()
    assert _state(db) == ("stopped", "not_translatable", 0)
    (text, conv), _ = reader.call_args
    assert (conv.language, conv.region) == ("it", "CH") and text["title"] == ITALIAN["title"]


@pytest.mark.parametrize("language, target, step", [
    ("it", "en", "Tagliate le uova sode in mezzo."),
    ("it", "en", "Aggiungete un terzo bicchiere di vino."),
    ("fr", "en", "Ajoutez un troisième œuf."),
    ("en", "it", "Add the third of the eggs."),
    ("de", "en", "3/0 Tassen Mehl unterheben."),
])
def test_an_original_the_check_doubts_stops_before_the_allowance_and_the_call(
    language: str, target: str, step: str, caplog: pytest.LogCaptureFixture,
) -> None:
    """Refused whatever the translation says, so each paid try would be wasted."""
    db, translate = FakeDeliveryDb(), _translate()
    db.slots["u1"] = 3
    db.add("r1", {"title": "Torta", "direction_steps": ["Servire.", step]}, language=language, target=target)
    allowance = create_autospec(AiGate.allowance)
    with caplog.at_level(logging.DEBUG):
        assert _worker(db, translate, allowance=allowance).run_once() == 1
    translate.assert_not_called()
    allowance.assert_not_called()
    assert _state(db) == ("stopped", "not_translatable", 0)
    assert db.slots["u1"] == 3
    assert "direction_steps" in caplog.text and step not in _everything_logged(caplog)


def test_a_clean_original_is_still_translated() -> None:
    db, translate = _db(), _translate()
    _worker(db, translate).run_once()
    translate.assert_called_once()
    assert _state(db) == ("done", None, 0)


def test_a_language_that_is_not_translated_stops_the_delivery() -> None:
    db, translate = _db(language="pt", slots=0), _translate()  # and before the allowance is asked
    _worker(db, translate).run_once()
    translate.assert_not_called()
    assert _state(db) == ("stopped", "not_translatable", 0)


@pytest.mark.parametrize("allowance", [Allowance(2000, False, 0), None], ids=["none-left", "no-row"])
def test_no_slot_left_stops_the_delivery_before_the_ai_call(allowance: Optional[Allowance]) -> None:
    db, translate = _db(), _translate()
    _worker(db, translate, allowance=lambda _u: allowance, ai_allowed=lambda _u: False).run_once()
    translate.assert_not_called()
    assert _state(db) == ("stopped", "no_allowance", 0)


def test_an_exempt_account_is_never_out_of_slots() -> None:
    db = _db(slots=None)
    _worker(db).run_once()
    assert _state(db) == ("done", None, 0)
    assert db.slots["u1"] is None


def test_a_free_delivery_asks_for_no_allowance() -> None:
    db = _db(free=True)
    del db.slots["u1"]
    allowance = create_autospec(AiGate.allowance)
    _worker(db, allowance=allowance).run_once()
    allowance.assert_not_called()
    assert _state(db) == ("done", None, 0)


def test_a_paused_ai_leaves_the_lease_to_lapse() -> None:
    db, translate, asked = _db(), _translate(), []
    lease = db.now.isoformat()
    worker = _worker(db, translate, ai_allowed=lambda u: asked.append(u) or False)
    assert worker.run_once() == 1
    translate.assert_not_called()
    assert asked == ["u1"]
    assert _state(db) == ("pending", "ai_unavailable", 0)
    assert db.originals["r1"]["claimed_at"] == lease
    assert worker.run_once() == 0  # not claimed at every poll
    db.now += datetime.timedelta(minutes=6)
    assert worker.run_once() == 1


_LAST_START = CLAIM_USABLE_SECONDS - HTTP_TIMEOUT_SECS  # the call's own timeout, and the margin, fit the lease


def test_a_translation_starts_only_while_its_call_still_fits_the_lease() -> None:
    assert _LAST_START == 60.0


@pytest.mark.parametrize("age, translated", [(_LAST_START, 1), (_LAST_START + 0.5, 0), (239.0, 0)])
def test_a_claim_near_its_lease_s_end_is_left_alone(age: float, translated: int) -> None:
    db, translate = _db(), _translate()
    _worker(db, translate, clock=_Clock(0.0, age)).run_once()
    assert translate.call_count == translated
    if not translated:
        assert [name for name, _ in db.calls] == ["claim_deliveries"]
        assert _state(db) == ("pending", None, 0)


# ── steps 6 to 8 ─────────────────────────────────────────────────────────


def test_the_call_is_recorded_under_translate_for_the_owner() -> None:
    db = _db(owner="u9", slots=0)
    db.slots["u9"] = 1

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        usage.record("translate", "a-model", None)
        return _english(text)

    _worker(db, _translate(translate)).run_once()
    assert [(r["user_id"], r["action"], r["step"]) for r in db.usage] == [("u9", "translate", "translate")]
    assert usage.ai_context.get() is None


def test_a_changed_number_is_a_counted_try_and_the_log_names_the_columns(caplog: pytest.LogCaptureFixture) -> None:
    db = _db()
    translate = _translate(lambda text, *_, **__: {**_english(text), "ingredient_lines": ["32 g rice", "1.5 dl wine"]})
    with caplog.at_level(logging.DEBUG):
        _worker(db, translate).run_once()
    assert db.called("delivery_failed")[0]["p_error"] == "numbers_changed"
    assert db.called("deliver_recipe") == []
    assert _state(db) == ("pending", None, 1)
    assert "ingredient_lines" in caplog.text
    assert "direction_steps" not in caplog.text and "rice" not in caplog.text


def test_the_original_is_read_under_its_region_and_the_translation_under_none() -> None:
    db = FakeDeliveryDb()
    db.slots["u1"] = 1
    db.add("r1", {"title": "Pane", "ingredient_lines": ["1'500 g di farina"]}, region="CH")
    bread = {"title": "Bread", "ingredient_lines": ["1,500 g flour"]}
    _worker(db, _translate(lambda text, *_, **__: {**text, **bread})).run_once()
    assert _state(db) == ("done", None, 0)


def test_the_third_refusal_stops_the_delivery() -> None:
    db = _db()
    worker = _worker(db, _translate(lambda text, *_, **__: {**text, "title": "3 risottos"}))
    for _ in range(3):
        assert worker.run_once() == 1
    assert _state(db) == ("stopped", "numbers_changed", 3)
    assert worker.run_once() == 0


def test_what_the_database_cannot_hold_is_taken_out_before_the_numbers_are_checked() -> None:
    db = _db()
    # Without its NUL the line reads 320, which is what is stored and so what is checked.
    lines = ["3\x0020 g rice", "1.5 dl wine"]
    _worker(db, _translate(lambda text, *_, **__: {**_english(text), "ingredient_lines": lines})).run_once()
    assert _state(db) == ("done", None, 0)
    assert db.recipes["r1"]["ingredient_lines"][0] == "320 g rice"


def test_an_edit_during_the_translation_wins(caplog: pytest.LogCaptureFixture) -> None:
    db = _db()
    db.before["deliver_recipe"] = lambda: db.edit("r1", title="My risotto")
    with caplog.at_level(logging.INFO):
        _worker(db).run_once()
    assert _state(db) == ("done", "master_changed", 0)
    assert db.recipes["r1"]["title"] == "My risotto" and db.slots["u1"] == 3
    assert "r1" in caplog.text and "master_changed" in caplog.text


def test_a_region_corrected_during_the_translation_waits_for_the_next_claim(caplog: pytest.LogCaptureFixture) -> None:
    """The original was read under the wrong region: the paid text is dropped, and neither a try nor a slot is."""
    db = _db()
    db.before["deliver_recipe"] = lambda: db.edit("r1", source_region="CH")
    worker = _worker(db)
    with caplog.at_level(logging.INFO):
        assert worker.run_once() == 1
    assert any("r1" in m and "lost" in m for m in caplog.messages)
    assert _state(db) == ("pending", None, 0)
    assert db.originals["r1"]["claimed_at"] is None and db.slots["u1"] == 3
    assert worker.run_once() == 0  # not before its regeneration
    db.regenerated("r1")
    assert worker.run_once() == 1
    assert _state(db) == ("done", None, 0) and db.slots["u1"] == 2


def test_an_edit_undone_before_it_is_reported_leaves_the_row_waiting(caplog: pytest.LogCaptureFixture) -> None:
    db, translate = _db(), _translate()
    db.edit("r1", title="My risotto")
    db.regenerated("r1")
    db.before["deliver_recipe"] = lambda: db.edit("r1", title=ITALIAN["title"])
    with caplog.at_level(logging.INFO):
        assert _worker(db, translate).run_once() == 1
    translate.assert_not_called()
    assert db.called("deliver_recipe")[0]["p_text"] is None
    assert any("r1" in m and "lost" in m for m in caplog.messages)
    assert _state(db) == ("pending", None, 0)
    assert db.originals["r1"]["claimed_at"] is None and db.slots["u1"] == 3


def test_the_last_slot_spent_during_the_translation(caplog: pytest.LogCaptureFixture) -> None:
    db = _db(slots=1)
    db.before["deliver_recipe"] = lambda: db.slots.update(u1=0)
    with caplog.at_level(logging.INFO):
        _worker(db).run_once()
    assert _state(db) == ("stopped", "no_allowance", 0)
    assert "no_allowance" in caplog.text


def test_recipe_deleted_mid_claim(caplog: pytest.LogCaptureFixture) -> None:
    """Review Focus 5: deliver_recipe answers lost, and the worker goes on to the next row."""
    db = _db("r1", "r2")
    db.before["deliver_recipe"] = lambda: db.delete("r1")
    with caplog.at_level(logging.INFO):
        assert _worker(db, concurrency=1).run_once() == 2
    assert "r1" not in db.originals
    assert any("r1" in m and "lost" in m for m in caplog.messages)
    assert _state(db, "r2") == ("done", None, 0)
    assert db.slots["u1"] == 2


def test_a_recipe_deleted_before_its_failure_is_recorded_is_lost_too(caplog: pytest.LogCaptureFixture) -> None:
    db = _db("r1", "r2")
    db.before["delivery_failed"] = lambda: db.delete("r1")
    with caplog.at_level(logging.INFO):
        assert _worker(db, _translate(ModelCallError("ReadTimeout")), concurrency=1).run_once() == 2
    assert any("r1" in m and "lost" in m for m in caplog.messages)
    assert _state(db, "r2") == ("pending", None, 1)


# ── failures ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("error", [
    ModelCallError("ReadTimeout"), ModelCallError("ClientError"), ModelCallError("ConnectError"),
    TranslationShapeError("a key is missing"),
])
def test_a_failed_or_malformed_reply_is_a_counted_try(error: Exception) -> None:
    db = _db()
    assert _worker(db, _translate(error)).run_once() == 1
    assert db.called("delivery_failed")[0]["p_error"] == "failed"
    assert _state(db) == ("pending", None, 1)
    assert db.originals["r1"]["claimed_at"] is None


@pytest.mark.parametrize("reply", [
    pytest.param({"title": "Risotto"}, id="ValueError"),
    pytest.param({**dict.fromkeys(SOURCE_COLUMNS), "title": 7}, id="TypeError"),
])
def test_a_numbers_check_that_raises_is_a_counted_try(reply: Dict[str, Any]) -> None:
    db = _db()
    assert _worker(db, _translate(lambda *_, **__: reply)).run_once() == 1
    assert _state(db) == ("pending", None, 1)
    assert db.called("delivery_failed")[0]["p_error"] == "failed"


@pytest.mark.parametrize("error", [api_error("57014", "statement timeout"), httpx.ReadTimeout("too slow")])
def test_an_error_from_deliver_recipe_is_a_counted_try_that_spends_no_slot(error: Exception) -> None:
    db = _db()
    db.down["deliver_recipe"] = error
    assert _worker(db).run_once() == 1
    assert _state(db) == ("pending", None, 1)
    assert db.slots["u1"] == 3


def test_a_delivery_that_landed_and_lost_its_reply_stays_landed(caplog: pytest.LogCaptureFixture) -> None:
    db = _db()
    db.reply_lost["deliver_recipe"] = httpx.ReadTimeout("too slow")
    with caplog.at_level(logging.INFO):
        assert _worker(db).run_once() == 1
    assert _state(db) == ("done", None, 0)
    assert db.slots["u1"] == 2
    assert any("r1" in m and "lost" in m for m in caplog.messages)


@pytest.mark.parametrize("error", [DailyQuotaExhaustedError(3600), AiPaymentRequiredError(), JobCancelledError("x")])
def test_a_used_up_quota_or_a_cancel_releases_the_claim_and_ends_the_poll(error: Exception) -> None:
    db = _db()
    lease = db.now.isoformat()
    with pytest.raises(type(error)):
        _worker(db, _translate(error)).run_once()
    assert db.called("delivery_release") == [{"p_id": "r1", "p_claimed_at": lease, "p_clear_lease": True}]
    assert db.called("delivery_failed") == []
    assert _state(db) == ("pending", "ai_unavailable", 0)
    assert db.originals["r1"]["claimed_at"] is None


def test_a_service_that_will_not_answer_leaves_the_lease_to_lapse_and_counts_no_try() -> None:
    db = _db(slots=1, free=True)
    lease = db.now.isoformat()
    worker = _worker(db, _translate(ModelUnavailableError("ServerError")))
    assert worker.run_once() == 1
    assert db.called("delivery_release") == [{"p_id": "r1", "p_claimed_at": lease, "p_clear_lease": False}]
    assert db.called("delivery_failed") == []
    assert _state(db) == ("pending", "ai_unavailable", 0)
    assert db.originals["r1"]["claimed_at"] == lease
    assert worker.run_once() == 0  # not claimed at every poll


def test_an_outage_of_the_service_never_stops_a_delivery() -> None:
    db = _db()
    outage = [ModelUnavailableError("ServerError")] * 5

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        if outage:
            raise outage.pop()
        return _english(text)

    worker = _worker(db, _translate(translate))
    for _ in range(5):
        assert worker.run_once() == 1
        assert _state(db) == ("pending", "ai_unavailable", 0)
        db.now += datetime.timedelta(minutes=6)
    assert worker.run_once() == 1
    assert _state(db) == ("done", None, 0) and db.slots["u1"] == 2


def test_a_release_that_cannot_be_recorded_after_an_unavailable_service_is_an_outage() -> None:
    db = _db()
    db.down["delivery_release"] = httpx.ConnectError("no route")
    with pytest.raises(httpx.ConnectError):
        _worker(db, _translate(ModelUnavailableError("ServerError"))).run_once()
    assert db.called("delivery_failed") == []
    assert _state(db) == ("pending", None, 0)


def test_an_error_nobody_named_is_counted_and_then_propagates() -> None:
    db = _db()
    with pytest.raises(KeyError):
        _worker(db, _translate(KeyError("a bug"))).run_once()
    assert db.called("delivery_failed")[0]["p_error"] == "failed"
    assert _state(db) == ("pending", None, 1)


@pytest.mark.parametrize("function, prepare", [
    ("claim_deliveries", lambda db: None),
    ("deliver_recipe", lambda db: (db.edit("r1", title="Mine"), db.regenerated("r1"))),
    ("delivery_failed", lambda db: db.originals["r1"].update(language="pt")),
])
def test_an_outage_before_the_ai_call_propagates_and_counts_no_try(
    function: str, prepare: Callable[[FakeDeliveryDb], None],
) -> None:
    db, translate = _db(), _translate()
    prepare(db)
    db.down[function] = httpx.ConnectError("no route")
    with pytest.raises(httpx.ConnectError):
        _worker(db, translate).run_once()
    translate.assert_not_called()
    assert _state(db) == ("pending", None, 0)


def test_an_allowance_that_cannot_be_read_is_an_outage() -> None:
    db, translate = _db(), _translate()

    def allowance(_user: str) -> Optional[Allowance]:
        raise httpx.ConnectError("no route")

    with pytest.raises(httpx.ConnectError):
        _worker(db, translate, allowance=allowance).run_once()
    translate.assert_not_called()
    assert _state(db) == ("pending", None, 0)


def test_a_pause_that_cannot_be_recorded_is_an_outage() -> None:
    db = _db()
    db.down["delivery_release"] = httpx.ConnectError("no route")
    with pytest.raises(httpx.ConnectError):
        _worker(db, ai_allowed=lambda _u: False).run_once()


def test_a_failure_that_cannot_be_recorded_is_an_outage() -> None:
    db = _db()
    db.down["delivery_failed"] = httpx.ConnectError("no route")
    with pytest.raises(httpx.ConnectError):
        _worker(db, _translate(ModelCallError("ServerError"))).run_once()
    assert _state(db) == ("pending", None, 0)
    assert db.originals["r1"]["claimed_at"] is not None  # the lease retries it


@pytest.mark.parametrize("concurrency", [1, 2])
def test_one_rows_error_never_stops_the_others(concurrency: int) -> None:
    db = _db("r1", "r2", "r3", "r4", "r5", slots=None)
    db.originals["r1"]["title"] = "the bad one"

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        if text["title"] == "the bad one":
            raise KeyError("a bug")
        time.sleep(0.05)  # the rows behind it are still queued when the first one raises
        return _english(text)

    with pytest.raises(KeyError):
        _worker(db, _translate(translate), concurrency=concurrency).run_once()
    assert _state(db, "r1") == ("pending", None, 1)
    assert [_state(db, r)[0] for r in ("r2", "r3", "r4", "r5")] == ["done"] * 4


# ── once a translation has landed ────────────────────────────────────────


class _Landed:
    """The callback ``landed``: keeps what it is handed, then does ``then()``."""

    def __init__(self, then: Callable[[], None] = lambda: None) -> None:
        self.calls: List[tuple[str, List[str], float]] = []
        self._then = then

    def __call__(self, user_id: str, recipe_ids: Sequence[str], seconds: float) -> None:
        self.calls.append((user_id, list(recipe_ids), seconds))
        self._then()


def _changed_before_the_claim(db: FakeDeliveryDb) -> None:
    db.edit("r1", title="My risotto")
    db.regenerated("r1")


@pytest.mark.parametrize("prepare, state", [
    (_changed_before_the_claim, ("done", "master_changed", 0)),
    (lambda db: db.before.update(deliver_recipe=lambda: db.edit("r1", title="Mine")), ("done", "master_changed", 0)),
    (lambda db: db.before.update(deliver_recipe=lambda: db.edit("r1", source_region="CH")), ("pending", None, 0)),
    (lambda db: db.before.update(deliver_recipe=lambda: db.slots.update(u1=0)), ("stopped", "no_allowance", 0)),
], ids=["master_changed-unasked", "master_changed", "lost", "no_allowance"])
def test_only_a_recipe_answered_done_is_handed_on(
    prepare: Callable[[FakeDeliveryDb], None], state: tuple[Any, ...],
) -> None:
    db, landed = _db("r1"), _Landed()
    db.add("r2", ITALIAN, free=True)
    prepare(db)
    assert _worker(db, concurrency=1, landed=landed).run_once() == 2
    assert _state(db) == state
    assert landed.calls == [("u1", ["r2"], 30.0)]


def test_a_delivery_whose_reply_was_lost_is_not_handed_on() -> None:
    db, landed = _db(), _Landed()
    db.reply_lost["deliver_recipe"] = httpx.ReadTimeout("too slow")
    assert _worker(db, landed=landed).run_once() == 1
    assert _state(db) == ("done", None, 0)
    assert landed.calls == []


def test_a_poll_that_lands_nothing_hands_nothing_on() -> None:
    landed = _Landed()
    assert _worker(FakeDeliveryDb(), landed=landed).run_once() == 0
    assert _worker(_db(), _translate(ModelCallError("ReadTimeout")), landed=landed).run_once() == 1
    assert _worker(_db(language="pt"), landed=landed).run_once() == 1
    assert landed.calls == []


def _two_cooks() -> FakeDeliveryDb:
    """Three recipes in the order of the claim, the second another cook's."""
    db = _db("r1")
    db.slots["u2"] = 3
    db.add("r2", ITALIAN, owner="u2")
    db.add("r3", ITALIAN)
    return db


def test_two_cooks_recipes_in_one_poll_share_the_seconds() -> None:
    now = [100.0]

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        now[0] += 15.0  # the deliveries' own time does not come off the questions'
        return _english(text)

    landed = _Landed(lambda: now.__setitem__(0, now[0] + 12.0))
    worker = _worker(_two_cooks(), _translate(translate), concurrency=1, clock=lambda: now[0], landed=landed)
    assert worker.run_once() == 3
    assert landed.calls == [("u1", ["r1", "r3"], 30.0), ("u2", ["r2"], 18.0)]


def test_no_cook_is_begun_with_no_seconds_left(caplog: pytest.LogCaptureFixture) -> None:
    now = [0.0]
    landed = _Landed(lambda: now.__setitem__(0, now[0] + 5.0))
    worker = _worker(_two_cooks(), clock=lambda: now[0], landed=landed, landed_seconds=5.0)
    with caplog.at_level(logging.INFO):
        assert worker.run_once() == 3
    assert landed.calls == [("u1", ["r1", "r3"], 5.0)]
    assert any("r2" in m and "u2" in m and "no time" in m for m in caplog.messages)


@pytest.mark.parametrize("error", [KeyError("a bug"), DailyQuotaExhaustedError(3600)])
def test_it_is_asked_after_every_row_is_settled_and_before_the_poll_s_error(error: Exception) -> None:
    db = _db("r1", "r2")
    db.originals["r2"]["title"] = "the bad one"

    def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        if text["title"] == "the bad one":
            time.sleep(0.05)  # r1 has landed long before
            raise error
        return _english(text)

    seen: List[Any] = []
    landed = _Landed(lambda: seen.append((_state(db)[0], db.originals["r2"]["claimed_at"], heavy_slot.locked())))
    with pytest.raises(type(error)) as raised:
        _worker(db, _translate(translate), landed=landed).run_once()
    assert raised.value is error
    assert landed.calls == [("u1", ["r1"], 30.0)]
    assert seen == [("done", None, True)]


def test_a_recipe_that_has_landed_is_asked_about_as_translated_and_one_whose_delivery_stopped_is_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker, what the API joins to it and the finder with its real pass, over one set of rows."""
    line = "The preceding risotto"
    book = {"source_key": "book:rice", "created_at": "2026-12-28T10:00:00+00:00"}
    text = {"title": "Corona", "ingredient_lines": ["Il risotto precedente"], "direction_steps": ["Servire."]}
    db = FakeDeliveryDb()
    db.slots["u1"] = 3
    db.add("landed", text)
    db.add("stopped", {**text, "title": "Coroa", "ingredient_lines": [line]}, language="pt")
    risotto = {**db.recipes["landed"], "id": "risotto", "title": "Risotto", "ingredient_lines": ["Rice"]}
    rows = [risotto, *db.recipes.values()]
    for row in rows:
        row.update(book)
    # The same row objects behind the delivery's functions and the finder's queries.
    tables = FakeSupabase(rows, list(db.originals.values()))
    tables.tables.update(recipe_uses_suggested=[], ai_usage=[])
    model = VariationDecisions(references={title: {line: "Risotto"} for title in ("Ring", "Coroa")})
    monkeypatch.setenv("PLACE_REFERENCES_ENABLED", "1")
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda **_: tables)
    monkeypatch.setattr(api, "_role_judge_client", lambda: model)
    monkeypatch.setattr(api._ai_gate, "ai_allowed", lambda _user: True)

    def translate(original: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        return {**original, "title": "Ring", "ingredient_lines": [line], "direction_steps": ["Serve."]}

    assert _worker(db, _translate(translate), landed=api._asking_after_delivery()).run_once() == 2
    assert (_state(db, "landed")[0], _state(db, "stopped")[0]) == ("done", "stopped")
    assert model.asked == [("uses_judge", ["Ring"]), ("uses_lines", [line]), ("uses_recipe", [line])]
    assert tables.tables["recipe_uses_suggested"] == [{
        "id": reference_id("u1", "landed", line), "user_id": "u1", "recipe_id": "landed", "line_text": line,
        "target_id": "risotto",
    }]


@pytest.mark.parametrize("fault", [
    RuntimeError(f"cannot read {SECRET}"), api_error("23514", f"refused: {SECRET}"),
    DailyQuotaExhaustedError(3600), JobCancelledError("x"),
], ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("own_error", [None, KeyError("a bug")], ids=["poll-ends", "poll-raises"])
def test_a_fault_in_the_questions_changes_nothing(
    fault: Exception, own_error: Optional[Exception], caplog: pytest.LogCaptureFixture,
) -> None:
    def poll(**over: Any) -> tuple[Any, ...]:
        db = _two_cooks()
        db.originals["r3"]["title"] = "the last one"

        def translate(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
            if own_error is not None and text["title"] == "the last one":
                raise own_error
            return _english(text)

        ended: Any
        try:
            ended = _worker(db, _translate(translate), concurrency=1, **over).run_once()
        except KeyError as exc:
            assert exc.__context__ is None
            ended = exc
        return ended, db.calls, db.originals, db.recipes, db.slots

    def fail() -> None:
        raise fault

    landed = _Landed(fail)
    without = poll()
    with caplog.at_level(logging.DEBUG):
        assert poll(landed=landed) == without
    assert without[0] == (own_error or 3)
    assert [user for user, _, _ in landed.calls] == ["u1", "u2"]  # one cook's fault does not cost the next
    faults = [r.getMessage() for r in caplog.records if type(fault).__name__ in r.getMessage()]
    assert len(faults) == 2 and "u1" in faults[0] and "u2" in faults[1]
    assert SECRET not in _everything_logged(caplog)


# ── the logs ─────────────────────────────────────────────────────────────


def _everything_logged(caplog: pytest.LogCaptureFixture) -> str:
    """Every record as a handler would write it, its traceback and its arguments included."""
    formatter = logging.Formatter()
    return "\n".join([*(formatter.format(r) for r in caplog.records), *(repr(vars(r)) for r in caplog.records)])


def _quoting() -> APIError:
    return api_error("23514", f"refused: {SECRET}", f"Failing row contains (r1, {SECRET})")


@pytest.mark.parametrize("function", ["claim_deliveries", "delivery_failed", "deliver_recipe"])
def test_no_log_record_holds_the_recipe_s_text(function: str, caplog: pytest.LogCaptureFixture) -> None:
    """Through run_workers, whose log is where an error the worker raises ends up."""
    db = _db()
    db.down["deliver_recipe"] = _quoting()  # so that delivery_failed's error has this one behind it
    db.down[function] = _quoting()
    _poll_through_the_loop(_worker(db), caplog)
    logged = _everything_logged(caplog)
    assert "APIError" in logged and "23514" in logged
    assert SECRET not in logged


def test_an_unnamed_error_s_message_is_in_no_log_record(caplog: pytest.LogCaptureFixture) -> None:
    _poll_through_the_loop(_worker(_db(), _translate(RuntimeError(f"cannot read {SECRET}"))), caplog)
    logged = _everything_logged(caplog)
    assert "RuntimeError" in logged and "r1" in logged
    assert SECRET not in logged


def test_a_numbers_check_s_message_is_in_no_log_record(caplog: pytest.LogCaptureFixture) -> None:
    reply = {**dict.fromkeys(SOURCE_COLUMNS), "title": {"it": SECRET}}  # its TypeError quotes the value
    _poll_through_the_loop(_worker(_db(), _translate(lambda *_, **__: reply)), caplog)
    logged = _everything_logged(caplog)
    assert "TypeError" in logged
    assert SECRET not in logged


def _poll_through_the_loop(worker: DeliveryWorker, caplog: pytest.LogCaptureFixture) -> None:
    async def one_round() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(run_workers([worker], stop, poll_seconds=0.01))
        await asyncio.sleep(0.2)
        stop.set()
        await task

    with caplog.at_level(logging.DEBUG):
        asyncio.run(one_round())


@pytest.mark.parametrize("error", [DailyQuotaExhaustedError(3600), AiPaymentRequiredError(), JobCancelledError("x")])
def test_a_quota_or_a_cancel_is_no_fault_in_the_worker_s_log(
    error: Exception, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG), pytest.raises(type(error)):
        _worker(_db(), _translate(error)).run_once()
    records = [r for r in caplog.records if r.name == "recipeparser.adapters.delivery_worker"]
    assert {r.levelno for r in records} == {logging.INFO}
    (ending,) = [r.getMessage() for r in records if type(error).__name__ in r.getMessage()]
    assert "r1" in ending and "File " not in ending


def test_every_error_of_a_poll_is_logged_not_only_the_one_raised(caplog: pytest.LogCaptureFixture) -> None:
    errors: List[Exception] = [KeyError("a"), IndexError("b")]
    with caplog.at_level(logging.INFO), pytest.raises(KeyError):
        _worker(_db("r1", "r2"), _translate(errors), concurrency=1).run_once()
    assert "KeyError" in caplog.text and "IndexError" in caplog.text


# ── the stand-in is as strict as the database ────────────────────────────


@pytest.mark.parametrize("name, params", [
    ("claim_delivery", {"p_limit": 1}),
    ("claim_deliveries", {}),
    ("claim_deliveries", {"p_limit": 1, "p_owner": "u1"}),
    ("deliver_recipe", {"p_id": "r1", "p_claimed": None, "p_text": None}),
    ("delivery_failed", {"p_id": "r1", "p_claimed_at": None, "p_error": "timeout"}),
    ("deliver_recipe", {"p_id": "r1", "p_claimed_at": None, "p_text": {"title": "x"}}),
])
def test_the_fake_refuses_what_the_database_refuses(name: str, params: Dict[str, Any]) -> None:
    with pytest.raises(APIError):
        _db().rpc(name, params).execute()


# ── old measures ─────────────────────────────────────────────────────────

DUTCH = {"title": "Gehaktballen", "ingredient_lines": ["1 pond gehakt", "3 ons ui"], "direction_steps": ["Bak 1 pond."]}


def _dutch_db() -> FakeDeliveryDb:
    db = FakeDeliveryDb()
    db.slots["u1"] = 3
    db.add("r1", DUTCH, language="nl")
    return db


def test_a_pond_is_translated_and_checked_in_grams_and_the_original_is_kept() -> None:
    db = _dutch_db()
    seen: List[Dict[str, Any]] = []

    def grams(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        seen.append(text)
        return {**text, "title": "Meatballs", "ingredient_lines": ["500 g mince", "300 g onion"],
                "direction_steps": ["Fry 500 g."]}

    _worker(db, _translate(grams)).run_once()
    assert seen[0]["ingredient_lines"] == ["500 g gehakt", "300 g ui"]
    assert _state(db)[0] == "done" and db.recipes["r1"]["ingredient_lines"] == ["500 g mince", "300 g onion"]
    assert db.originals["r1"]["ingredient_lines"] == DUTCH["ingredient_lines"]


def test_a_pond_translated_as_a_pound_is_refused() -> None:
    db = _dutch_db()

    def pounds(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
        return {**text, "title": "Meatballs", "ingredient_lines": ["1 pound mince", "3 ounces onion"],
                "direction_steps": ["Fry 1 pound."]}

    _worker(db, _translate(pounds)).run_once()
    assert _state(db) == ("pending", None, 1)
