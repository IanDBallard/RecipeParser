"""POST /recipes/{id}/adjust-region: the cook's "Adjust for <country>" (Cayenne's regional ingredients slice 3b).

Over share_fakes' FakeSupabase, with ``region_step_input`` and ``adjust_recipe`` as handlers, and the worker tests'
row and scripted Decisions client: the endpoint runs the same step, forecast and write the worker does.
"""
from __future__ import annotations

import contextlib
import logging
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import create_autospec

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import recipeparser.adapters.api as api
from recipeparser.adapters import adjust_api
from recipeparser.adapters.adjust_api import build_router
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.region_worker import region_input
from recipeparser.core.region.step import adjust_for_region
from recipeparser.core.region.text import adjusted_lines, region_record
from recipeparser.decisions import DecisionsAPIError
from tests.unit.delivery_fakes import api_error
from tests.unit.share_fakes import FakeSupabase
from tests.unit.test_region_worker import TABLE, TWO_CHANGES, ScriptedDecisions
from tests.unit.test_region_worker import _row as _worker_row

COOK = "11111111-1111-4111-8111-111111111111"
R1 = "55555555-5555-4555-8555-555555555551"
SECRET = "zafferanone"
NOT_COOK_SET = {"source_region": None, "source_region_from": None}


def _verify() -> Dict[str, Any]:
    raise AssertionError("the test overrides the auth dependency")


def _row(**over: Any) -> Dict[str, Any]:
    """region_step_input's row: the candidates' columns, with the original's state and ``ready``."""
    row = _worker_row(R1, user_id=COOK, master_unchanged=True, ready=True)
    row.update(over)
    return row


def _db(row: Optional[Dict[str, Any]] = None, answer: Any = "written") -> FakeSupabase:
    db = FakeSupabase()
    db.rpcs["region_step_input"] = lambda _p: [] if row is None else [row]
    db.rpcs["adjust_recipe"] = lambda _p: answer
    return db


def _gate() -> Any:
    return create_autospec(AiGate, instance=True)


def _client(db: Any, gate: Any, decisions: Any, *, mode: str = "on") -> TestClient:
    app = FastAPI()
    app.include_router(build_router(_verify, gate, lambda: db, lambda: decisions, mode=lambda: mode, table=TABLE))
    app.dependency_overrides[_verify] = lambda: {"sub": COOK}
    return TestClient(app)


def _press(client: TestClient, rid: str = R1, **kw: Any) -> Any:
    return client.post(f"/recipes/{rid}/adjust-region", **kw)


def _answer(response: Any) -> tuple:
    return response.status_code, response.json()


def _called(db: FakeSupabase, name: str) -> List[Dict[str, Any]]:
    return [params for called, params in db.rpc_calls if called == name]


# ── the answers, in their order ──────────────────────────────────────────────

def test_off_is_409_off() -> None:
    db, decisions = _db(_row()), ScriptedDecisions(*TWO_CHANGES)
    for mode in ("off", "shadow"):
        response = _press(_client(db, _gate(), decisions, mode=mode))
        assert _answer(response) == (409, {"detail": {"result": "off"}})
    assert db.rpc_calls == [] and decisions.calls == []


def test_another_cooks_recipe_is_404() -> None:
    db, gate = _db(None), _gate()
    response = _press(_client(db, gate, ScriptedDecisions()))
    assert _answer(response) == (404, {"detail": "Recipe not found."})
    gate.check.assert_not_called()


def test_no_country_is_409() -> None:
    db = _db(_row(country=None, region_adjustment={"country": "GB"}, master_unchanged=False, ready=False))
    response = _press(_client(db, _gate(), ScriptedDecisions()))
    assert _answer(response) == (409, {"detail": {"result": "no_country"}})


def test_an_adjusted_master_is_409_adjusted() -> None:
    db = _db(_row(region_adjustment={"country": "GB"}, master_unchanged=False, ready=False))
    response = _press(_client(db, _gate(), ScriptedDecisions()))
    assert _answer(response) == (409, {"detail": {"result": "adjusted"}})


def test_a_changed_master_is_409_changed() -> None:
    db = _db(_row(master_unchanged=False, ready=False))
    response = _press(_client(db, _gate(), ScriptedDecisions()))
    assert _answer(response) == (409, {"detail": {"result": "changed"}})


def test_not_ready_is_409() -> None:
    db, decisions = _db(_row(ready=False)), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (409, {"detail": {"result": "not_ready"}})
    assert decisions.calls == []


def test_a_forecast_without_changes_is_200_unchanged() -> None:
    db = _db(_row(source_region="GB", source_region_from="stated"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (200, {"result": "unchanged"})
    assert _called(db, "adjust_recipe") == []


def test_a_forecast_with_changes_is_409_unconfirmed_with_its_reasons() -> None:
    db, decisions = _db(_row(**NOT_COOK_SET)), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (409, {"detail": {
        "result": "unconfirmed", "proposal": "US",
        "evidence": {"stated": None, "measures": None, "votes": {"US": 5, "CA": 1}},
    }})
    assert _called(db, "adjust_recipe") == []
    assert len(decisions.calls) == 1


def test_a_cook_set_recipe_is_written() -> None:
    row = _row()
    db, decisions = _db(row), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (200, {"result": "written"})
    result = adjust_for_region(region_input(row), ScriptedDecisions(*TWO_CHANGES), TABLE)
    assert _called(db, "adjust_recipe") == [{
        "p_id": R1, "p_body_rev": 3,
        "p_lines": adjusted_lines(row["ingredient_lines"], result.adjustments),
        "p_record": region_record("GB", "US", result.table_version, result.adjustments),
        "p_expect": None,
    }]
    assert _called(db, "adjust_recipe")[0]["p_lines"] == [
        "3 spring onions", "2 cups plain flour", "3.25 tsp baking powder"]
    assert len(decisions.calls) == 1
    assert [(u["user_id"], u["action"]) for u in db.tables["ai_usage"]] == [(COOK, "region")]


@pytest.mark.parametrize("answer", ["changed", "unconfirmed"])
def test_adjust_recipe_s_other_answers_are_200(answer: str) -> None:
    response = _press(_client(_db(_row(), answer), _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (200, {"result": answer})


def test_adjust_recipe_not_found_is_404() -> None:
    response = _press(_client(_db(_row(), "not_found"), _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (404, {"detail": "Recipe not found."})


def test_adjust_recipe_adjusted_is_409() -> None:
    # A worker run wrote the recipe between the read and this write: only one writes (Review Focus 5).
    response = _press(_client(_db(_row(), "adjusted"), _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "adjusted"}})


@pytest.mark.parametrize("answer", ["maybe", None, ["written"]])
def test_an_answer_adjust_recipe_does_not_give_is_503(answer: Any) -> None:
    response = _press(_client(_db(_row(), answer), _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert response.status_code == 503
    assert "maybe" not in response.text


def test_a_cook_set_country_the_table_does_not_hold_is_unchanged() -> None:
    db, decisions = _db(_row(source_region="ZZ")), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (200, {"result": "unchanged"})
    assert _called(db, "adjust_recipe") == []


def test_a_text_mismatch_is_409_not_ready() -> None:
    db = _db(_row(ingredient_lines=["3 green onions", "2 cups self-rising flour"]))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "not_ready"}})
    assert _called(db, "adjust_recipe") == []


# ── who, what it spends, what it records ─────────────────────────────────────

def test_the_caller_comes_from_the_token() -> None:
    db, gate = _db(_row()), _gate()
    _press(_client(db, gate, ScriptedDecisions(*TWO_CHANGES)), json={"p_caller": "someone"},
           params={"p_caller": "someone"})
    assert _called(db, "region_step_input") == [{"p_caller": COOK, "p_id": R1}]
    gate.check.assert_called_once_with(COOK, limit="region")


def test_refusals_spend_no_window() -> None:
    gate = _gate()
    _press(_client(_db(_row(region_adjustment={"country": "GB"})), gate, ScriptedDecisions()))
    gate.check.assert_not_called()


def test_the_gate_refuses_before_any_call() -> None:
    from fastapi import HTTPException

    gate, decisions = _gate(), ScriptedDecisions(*TWO_CHANGES)
    gate.check.side_effect = HTTPException(429, detail="You can adjust a recipe for your country again in a minute.")
    response = _press(_client(_db(_row()), gate, decisions))
    assert response.status_code == 429
    assert decisions.calls == []


def test_the_call_is_recorded_under_region(monkeypatch: pytest.MonkeyPatch) -> None:
    entered: List[Any] = []

    @contextlib.contextmanager
    def attributed(*args: Any, **kwargs: Any) -> Any:
        entered.append((args, kwargs))
        yield None

    db = _db(_row())
    monkeypatch.setattr(adjust_api.usage, "attributed", attributed)
    _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    ((args, kwargs),) = entered
    assert args == (COOK, "region", None)
    assert kwargs["get_client"]() is db


def test_a_server_with_no_database_is_503() -> None:
    assert _press(_client(None, _gate(), ScriptedDecisions())).status_code == 503


def test_a_server_with_no_decisions_client_is_503() -> None:
    db = _db(_row())
    assert _press(_client(db, _gate(), None)).status_code == 503
    assert _called(db, "adjust_recipe") == []


def test_an_id_that_is_not_a_uuid_is_422_and_asks_nothing() -> None:
    db = _db(_row())
    assert _press(_client(db, _gate(), ScriptedDecisions()), rid="r1").status_code == 422
    assert db.rpc_calls == []


# ── failures ─────────────────────────────────────────────────────────────────

def _raising(error: Exception) -> Any:
    def handler(_p: Dict[str, Any]) -> Any:
        raise error

    return handler


@pytest.mark.parametrize("where, error", [
    ("region_step_input", api_error("08006", f"connection lost reading {SECRET}")),
    ("adjust_recipe", api_error("23514", f"new row violates a check: {SECRET}", f"Failing row ({SECRET})")),
    ("adjust_recipe", httpx.ConnectError(f"no route to {SECRET}")),
    ("decisions", DecisionsAPIError(500, f"the model read {SECRET}")),
    ("decisions", DecisionsAPIError(429, f"quota for {SECRET}")),
], ids=["input-api", "write-api", "write-http", "decisions", "quota"])
def test_no_secret_is_logged(where: str, error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_row())
    decisions = ScriptedDecisions(*TWO_CHANGES)
    if where == "decisions":
        decisions = ScriptedDecisions(error=error)
    else:
        db.rpcs[where] = _raising(error)
    with caplog.at_level(logging.DEBUG):
        response = _press(_client(db, _gate(), decisions))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    assert caplog.records
    for record in caplog.records:
        assert SECRET not in record.getMessage()
        assert record.exc_info is None
    assert SECRET not in caplog.text and SECRET not in response.text


# ── the app ──────────────────────────────────────────────────────────────────

@pytest.fixture
def app_client() -> Iterator[TestClient]:
    api.app.dependency_overrides[api.verify_supabase_jwt] = lambda: {"sub": COOK}
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_the_app_serves_the_endpoint_under_region_step(app_client: TestClient,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    db = _db(_row(region_adjustment={"country": "GB"}))
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: db)
    monkeypatch.setattr(api, "_role_judge_client", lambda: ScriptedDecisions())
    monkeypatch.delenv("REGION_STEP", raising=False)
    assert _answer(_press(app_client)) == (409, {"detail": {"result": "off"}})
    monkeypatch.setenv("REGION_STEP", "on")
    assert _answer(_press(app_client)) == (409, {"detail": {"result": "adjusted"}})
    assert _called(db, "region_step_input") == [{"p_caller": COOK, "p_id": R1}]
