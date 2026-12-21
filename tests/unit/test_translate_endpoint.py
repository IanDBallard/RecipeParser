"""POST /recipes/{id}/translate: the cook's Translate again (foreign-language recipes D3, D11).

Over the strict stand-in of ``translate_again`` in delivery_fakes.py; test_delivery_sql.py runs the endpoint's
code over the real function.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Iterator, Optional
from unittest.mock import create_autospec

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import recipeparser.adapters.api as api
from recipeparser.adapters import ai_gate
from recipeparser.adapters.ai_gate import AiGate, Allowance
from recipeparser.adapters.translate_api import build_router
from tests.unit.delivery_fakes import FakeDeliveryDb, api_error
from tests.unit.share_fakes import FakeSupabase

COOK = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
R1 = "55555555-5555-4555-8555-555555555551"
SECRET = "zafferanone"
ITALIAN = {"title": f"Risotto allo {SECRET}", "ingredient_lines": ["320 g di riso"], "direction_steps": ["Tostare."]}


def _verify() -> Dict[str, Any]:
    raise AssertionError("the test overrides the auth dependency")


def _db(delivery: str = "stopped", error: Optional[str] = "failed", slots: Optional[int] = 3) -> FakeDeliveryDb:
    db = FakeDeliveryDb()
    db.add(R1, ITALIAN, owner=COOK)
    db.originals[R1].update(delivery=delivery, delivery_error=error)
    db.slots[COOK] = slots
    return db


def _gate() -> Any:
    return create_autospec(AiGate, instance=True)


def _client(db: Any, gate: Any, caller: str = COOK) -> TestClient:
    app = FastAPI()
    app.include_router(build_router(_verify, gate, lambda: db))
    app.dependency_overrides[_verify] = lambda: {"sub": caller}
    return TestClient(app)


def _press(client: TestClient, rid: str = R1, **kw: Any) -> Any:
    return client.post(f"/recipes/{rid}/translate", **kw)


# ── the answers ──────────────────────────────────────────────────────────────

def test_a_stopped_recipe_is_queued_again_for_the_caller_in_the_token() -> None:
    db, gate = _db(), _gate()
    response = _press(_client(db, gate))
    assert (response.status_code, response.json()) == (200, {"result": "queued"})
    assert db.called("translate_again") == [{"p_caller": COOK, "p_id": R1}]
    assert db.originals[R1]["delivery"] == "pending"
    gate.check.assert_called_once_with(COOK, limit="translate")


def test_a_master_changed_since_delivery_is_queued_again() -> None:
    db = _db(delivery="done", error="master_changed")
    assert _press(_client(db, _gate())).json() == {"result": "queued"}


def test_an_edited_master_is_changed_and_nothing_moves() -> None:
    db = _db()
    db.edit(R1, title="Il mio risotto")
    assert _press(_client(db, _gate())).json() == {"result": "changed"}
    assert db.originals[R1]["delivery"] == "stopped"


@pytest.mark.parametrize("slots", [0, "no row"])
def test_a_cook_with_no_slot_left_is_told_so(slots: Any) -> None:
    db = _db(slots=None if slots == "no row" else slots)
    if slots == "no row":
        del db.slots[COOK]
    assert _press(_client(db, _gate())).json() == {"result": "no_allowance"}


def test_an_exempt_cook_always_has_a_slot() -> None:
    assert _press(_client(_db(slots=None), _gate())).json() == {"result": "queued"}


@pytest.mark.parametrize("delivery, error", [("pending", None), ("done", None), ("pending", "ai_unavailable")])
def test_a_recipe_that_is_not_stopped_is_refused(delivery: str, error: Optional[str]) -> None:
    db = _db(delivery=delivery, error=error)
    assert _press(_client(db, _gate())).json() == {"result": "refused"}
    assert db.originals[R1]["delivery"] == delivery


def test_another_cooks_recipe_is_404_whatever_the_request_says() -> None:
    db = _db()
    client = _client(db, _gate(), caller=OTHER)
    response = _press(client, json={"p_caller": COOK, "user_id": COOK}, params={"p_caller": COOK})
    assert response.status_code == 404
    assert db.called("translate_again") == [{"p_caller": OTHER, "p_id": R1}]
    assert db.originals[R1]["delivery"] == "stopped"


def test_a_recipe_that_is_gone_is_404() -> None:
    db = _db()
    db.delete(R1)
    assert _press(_client(db, _gate())).status_code == 404


def test_an_id_that_is_not_a_uuid_is_422_and_asks_nothing() -> None:
    db = _db()
    assert _press(_client(db, _gate()), rid="r1").status_code == 422
    assert db.called("translate_again") == []


# ── what is not an answer ────────────────────────────────────────────────────

@pytest.mark.parametrize("answer", ["maybe", None, ["queued"], {"result": "queued"}])
def test_an_answer_that_is_none_of_the_five_is_503_and_not_passed_on(answer: Any) -> None:
    fake = FakeSupabase()
    fake.rpcs["translate_again"] = lambda _p: answer
    response = _press(_client(fake, _gate()))
    assert response.status_code == 503
    assert "maybe" not in response.text


def test_a_database_error_is_503_and_logs_its_type_and_code_never_its_text(caplog: pytest.LogCaptureFixture) -> None:
    db = _db()
    db.down["translate_again"] = api_error("23514", f"new row violates a check: {SECRET}", f"Failing row ({SECRET})")
    with caplog.at_level(logging.DEBUG):
        response = _press(_client(db, _gate()))
    assert response.status_code == 503
    assert "APIError (23514)" in caplog.text
    assert SECRET not in caplog.text and SECRET not in response.text


def test_a_server_with_no_database_is_503() -> None:
    assert _press(_client(None, _gate())).status_code == 503


# ── the gate comes first ─────────────────────────────────────────────────────

@pytest.mark.parametrize("code, detail", [(503, ai_gate.PAUSED_DETAIL), (429, "You can translate again in a minute.")])
def test_the_gate_refuses_before_the_database_is_asked(code: int, detail: str) -> None:
    db, gate = _db(), _gate()
    gate.check.side_effect = HTTPException(code, detail=detail)
    response = _press(_client(db, gate))
    assert (response.status_code, response.json()["detail"]) == (code, detail)
    assert db.called("translate_again") == []


def _real_gate(paused: bool, row: Optional[Dict[str, Any]]) -> AiGate:
    """An AiGate over a stand-in of ai_allowance and ai_settings."""
    settings = FakeSupabase()
    settings.tables["ai_allowance"] = [] if row is None else [{"user_id": COOK, **row}]
    settings.tables["ai_settings"] = [{"id": True, "paused": paused}]
    return AiGate(lambda: settings, clock=lambda: 1000.0)


@pytest.mark.parametrize("paused", [True, False], ids=["paused", "running"])
def test_a_caller_with_no_allowance_row_is_told_no_allowance_not_paused(paused: bool) -> None:
    db = _db()
    response = _press(_client(db, _real_gate(paused, None)))
    assert (response.status_code, response.json()) == (200, {"result": "no_allowance"})
    assert db.called("translate_again") == []


def test_no_allowance_row_is_answered_before_the_gate_s_check() -> None:
    db, gate = _db(), _gate()
    gate.allowance.return_value = None
    assert _press(_client(db, gate)).json() == {"result": "no_allowance"}
    gate.check.assert_not_called()
    assert db.called("translate_again") == []


@pytest.mark.parametrize("paused, row, answer", [
    (True, {"recipe_cap": 0, "exempt": True, "allowance_left": None}, (200, "queued")),
    (False, {"recipe_cap": 0, "exempt": True, "allowance_left": None}, (200, "queued")),
    (True, {"recipe_cap": 50, "exempt": False, "allowance_left": 10}, (503, ai_gate.PAUSED_DETAIL)),
    (False, {"recipe_cap": 50, "exempt": False, "allowance_left": 10}, (200, "queued")),
], ids=["exempt-paused", "exempt", "ordinary-paused", "ordinary"])
def test_an_exempt_and_an_ordinary_cook_meet_the_gate_as_before(paused: bool, row: Dict[str, Any], answer: Any) -> None:
    response = _press(_client(_db(slots=None), _real_gate(paused, row)))
    body = response.json()
    assert (response.status_code, body.get("result", body.get("detail"))) == answer


def test_an_allowance_that_cannot_be_read_is_503_and_asks_nothing() -> None:
    db, gate = _db(), _gate()
    gate.allowance.side_effect = api_error("08006", f"connection lost reading {SECRET}")
    response = _press(_client(db, gate))
    assert response.status_code == 503 and SECRET not in response.text
    assert db.called("translate_again") == []


def test_the_eleventh_press_in_an_hour_is_429_with_retry_after() -> None:
    allowance = FakeSupabase()
    allowance.tables["ai_allowance"] = [{"user_id": COOK, "recipe_cap": 50, "exempt": False, "allowance_left": 50}]
    allowance.tables["ai_settings"] = [{"id": True, "paused": False}]
    db = _db(slots=None)
    client = _client(db, AiGate(lambda: allowance, clock=lambda: 1000.0))
    for _ in range(10):
        db.originals[R1].update(delivery="stopped", delivery_error="failed")
        assert _press(client).json() == {"result": "queued"}
    response = _press(client)
    assert response.status_code == 429
    assert response.json()["detail"].startswith("You can translate again in ")
    assert int(response.headers["Retry-After"]) > 0
    assert len(db.called("translate_again")) == 10


# ── the app ──────────────────────────────────────────────────────────────────

@pytest.fixture
def app_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    api.app.dependency_overrides[api.verify_supabase_jwt] = lambda: {"sub": COOK}
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_the_app_serves_the_endpoint_behind_its_gate(app_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    db, seen = _db(), []
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: db)
    monkeypatch.setattr(api._ai_gate, "allowance", lambda user_id: Allowance(50, False, 10))
    monkeypatch.setattr(api._ai_gate, "check", lambda user_id, **kw: seen.append((user_id, kw)))
    assert _press(app_client).json() == {"result": "queued"}
    assert seen == [(COOK, {"limit": "translate"})]
