"""POST /recipes/{id}/adjust-region: the cook's "Adjust for <country>" (Cayenne's regional ingredients slices 3b
and 4a).

Over share_fakes' FakeSupabase, with ``region_step_input`` and the region functions as handlers, and the worker
tests' row and scripted Decisions client: the endpoint runs the same step and the same run's exits the worker does,
and holds what it finds; nothing changes the text until the cook keeps it.
"""
from __future__ import annotations

import contextlib
import logging
import uuid
from typing import Any, Callable, Dict, Iterator, List, Optional
from unittest.mock import create_autospec

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import recipeparser.adapters.api as api
from recipeparser.adapters import adjust_api
from recipeparser.adapters.adjust_api import build_router
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.region_worker import region_input
from recipeparser.core.region.step import RegionResult, adjust_for_region, forecast_for_region
from recipeparser.decisions import DecisionsAPIError
from tests.unit.delivery_fakes import api_error
from tests.unit.share_fakes import FakeSupabase
from tests.unit.test_region_worker import TABLE, TWO_CHANGES, ScriptedDecisions
from tests.unit.test_region_worker import _row as _worker_row

COOK = "11111111-1111-4111-8111-111111111111"
R1 = "55555555-5555-4555-8555-555555555551"
SECRET = "zafferanone"
NOT_COOK_SET = {"source_region": None, "source_region_from": None}
REGION_FUNCTIONS = ("hold_region_step", "clear_region_pending", "adjust_recipe")


def _verify() -> Dict[str, Any]:
    raise AssertionError("the test overrides the auth dependency")


def _row(**over: Any) -> Dict[str, Any]:
    """region_step_input's row: the candidates' columns, with the original's state, ``ready`` and the held value."""
    row = _worker_row(R1, user_id=COOK, master_unchanged=True, ready=True)
    row.update(over)
    return row


def _in_turn(*answers: Any) -> Callable[[Dict[str, Any]], Any]:
    """A handler giving *answers* one call at a time; an exception among them is raised."""
    left = iter(answers)

    def handler(_p: Dict[str, Any]) -> Any:
        answer = next(left)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return handler


def _db(row: Optional[Dict[str, Any]] = None, **answers: Any) -> FakeSupabase:
    """The read answers *row*; each region function answers its entry in *answers* (a value, or a handler of its
    params), else ``held``, ``cleared`` or ``written``."""
    db = FakeSupabase()
    db.rpcs["region_step_input"] = lambda _p: [] if row is None else [row]
    given = {"hold_region_step": "held", "clear_region_pending": "cleared", "adjust_recipe": "written", **answers}
    for name, answer in given.items():
        db.rpcs[name] = answer if callable(answer) else (lambda _p, a=answer: a)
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


def _functions(db: FakeSupabase) -> List[str]:
    """The region functions called, in order: the read and nothing else left out."""
    return [name for name, _ in db.rpc_calls if name in REGION_FUNCTIONS]


def _held(db: FakeSupabase) -> List[Dict[str, Any]]:
    """Each value held, with the value it names."""
    return [{**p["p_pending"], "expect": p["p_expect"]} for p in _called(db, "hold_region_step")]


def _is_uuid(value: Any) -> bool:
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def _value(kind: str, rid: str = "p1", **over: Any) -> Dict[str, Any]:
    """A held value, as region_step_input reads it."""
    return {"id": rid, "kind": kind, "country": "GB", "at": "2026-12-31T10:00:00+00:00", **over}


def _noted(monkeypatch: pytest.MonkeyPatch, row: Dict[str, Any]) -> None:
    """The step finds a note alone for *row*: the second entry, with no line."""
    result = adjust_for_region(region_input(row), ScriptedDecisions(*TWO_CHANGES), TABLE)
    note = result.adjustments[1].model_copy(update={"new_line": None, "added_line": None})
    noted = RegionResult(source=result.source, adjustments=(note,), table_version=TABLE.version, decided=True)
    monkeypatch.setattr(adjust_api, "adjust_for_region", lambda *_a, **_k: noted)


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


def test_a_held_review_is_409_pending() -> None:
    db, gate, decisions = _db(_row(region_pending=_value("review"))), _gate(), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, gate, decisions))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    gate.check.assert_not_called()
    assert _functions(db) == [] and decisions.calls == []


def test_a_fresh_running_is_409_pending() -> None:
    db, gate = _db(_row(region_pending=_value("running"), pending_stale=False)), _gate()
    response = _press(_client(db, gate, ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    gate.check.assert_not_called()
    assert _functions(db) == []


def _assert_cleared_then_ran(row: Dict[str, Any]) -> None:
    """*row*'s held value is cleared after the gate, and the run goes on from nothing held."""
    db, gate = _db(row), _gate()
    response = _press(_client(db, gate, ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (200, {"result": "review"})
    gate.check.assert_called_once_with(COOK, limit="region")
    assert _functions(db) == ["clear_region_pending", "hold_region_step", "hold_region_step"]
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": "p1"}]
    assert _held(db)[0]["expect"] is None


def test_a_question_is_cleared_and_the_call_goes_on() -> None:
    _assert_cleared_then_ran(_row(region_pending=_value("question", proposal="US", basis="text", evidence=None)))


def test_a_stale_running_is_cleared() -> None:
    _assert_cleared_then_ran(_row(region_pending=_value("running"), pending_stale=True))


def test_a_failed_value_is_cleared() -> None:
    _assert_cleared_then_ran(_row(region_pending=_value("failed", reason="unsupported")))


def test_a_value_gone_before_its_clear_is_409_pending() -> None:
    db, decisions = _db(_row(region_pending=_value("failed", reason="error")), clear_region_pending="gone"), \
        ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    assert _functions(db) == ["clear_region_pending"] and decisions.calls == []


@pytest.mark.parametrize("answer", ["maybe", None, "held"])
def test_a_clear_answer_outside_its_list_is_503(answer: Any) -> None:
    db = _db(_row(region_pending=_value("failed", reason="error")), clear_region_pending=answer)
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    assert _functions(db) == ["clear_region_pending"]


def test_a_429_clears_and_holds_nothing() -> None:
    gate, decisions = _gate(), ScriptedDecisions(*TWO_CHANGES)
    gate.check.side_effect = HTTPException(429, detail="You can adjust a recipe for your country again in a minute.")
    db = _db(_row(region_pending=_value("failed", reason="error")))
    response = _press(_client(db, gate, decisions))
    assert _answer(response) == (
        429, {"detail": "You can adjust a recipe for your country again in a minute."})
    assert _functions(db) == [] and decisions.calls == []


def test_a_forecast_without_changes_is_200_unchanged() -> None:
    db = _db(_row(source_region="GB", source_region_from="stated"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (200, {"result": "unchanged"})
    assert _functions(db) == []


def test_a_forecast_with_changes_holds_a_question_and_answers_200_question() -> None:
    row = _row(**NOT_COOK_SET)
    db, decisions = _db(row), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (200, {"result": "question"})
    assert "proposal" not in response.text and "evidence" not in response.text
    f = forecast_for_region(region_input(row), ScriptedDecisions(*TWO_CHANGES), TABLE)
    ((held,),) = [_held(db)]
    assert _is_uuid(held.pop("id"))
    assert held == {"kind": "question", "country": "GB", "proposal": "US", "basis": f.proposal.basis,
                    "evidence": {"stated": None, "measures": None, "votes": {"US": 5, "CA": 1}}, "expect": None}
    assert _functions(db) == ["hold_region_step"]
    assert len(decisions.calls) == 1


@pytest.mark.parametrize("answer, expected", [
    ("pending", (409, {"detail": {"result": "pending"}})),
    ("changed", (409, {"detail": {"result": "changed"}})),
    ("adjusted", (409, {"detail": {"result": "adjusted"}})),
    ("not_found", (404, {"detail": "Recipe not found."})),
    # The cook's country changed since Adjust read it (owner, 2026-12-31): pending, as for any value in the way.
    ("unconfirmed", (409, {"detail": {"result": "pending"}})),
])
def test_a_refused_question_answers_its_refusal(answer: str, expected: tuple) -> None:
    db = _db(_row(**NOT_COOK_SET), hold_region_step=answer)
    assert _answer(_press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))) == expected
    assert _functions(db) == ["hold_region_step"]


def test_a_cook_set_recipe_holds_running_then_a_review() -> None:
    row = _row()
    db, decisions = _db(row), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (200, {"result": "review"})
    running, review = _held(db)
    assert _is_uuid(running["id"])
    assert {k: v for k, v in running.items() if k != "id"} == {"kind": "running", "country": "GB", "expect": None}
    assert review["expect"] == running["id"]
    assert (review["kind"], review["country"], review["source_country"]) == ("review", "GB", "US")
    assert review["table_version"] == TABLE.version
    assert [entry["was"]["fallback_string"] for entry in review["entries"]] == row["ingredient_lines"]
    assert _functions(db) == ["hold_region_step", "hold_region_step"]
    assert len(decisions.calls) == 1
    assert [(u["user_id"], u["action"]) for u in db.tables["ai_usage"]] == [(COOK, "region")]


def test_notes_only_is_200_written(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row()
    _noted(monkeypatch, row)
    db = _db(row)
    response = _press(_client(db, _gate(), ScriptedDecisions()))
    assert _answer(response) == (200, {"result": "written"})
    ((running,),) = [_held(db)]
    ((write,),) = [_called(db, "adjust_recipe")]
    assert write["p_lines"] is None and len(write["p_record"]["lines"]) == 1
    assert write["p_expect"] == running["id"]


def test_unconfirmed_holds_a_question_and_answers_200_question() -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", "unconfirmed", "held"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (200, {"result": "question"})
    running, review, question = _held(db)
    assert review["expect"] == running["id"] and question["expect"] == running["id"]
    assert (question["kind"], question["proposal"], question["basis"], question["evidence"]) == (
        "question", "US", "stated", None)


@pytest.mark.parametrize("answer, expected", [
    ("pending", (409, {"detail": {"result": "pending"}})),
    ("changed", (409, {"detail": {"result": "changed"}})),
    ("adjusted", (409, {"detail": {"result": "adjusted"}})),
    ("not_found", (404, {"detail": "Recipe not found."})),
])
def test_a_refused_review_answers_its_refusal(answer: str, expected: tuple) -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", answer))
    assert _answer(_press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))) == expected
    running, _review = _held(db)
    # A refusal clears what the run holds; pending leaves the value, which is someone else's.
    cleared = [] if answer == "pending" else [{"p_id": R1, "p_expect": running["id"]}]
    assert _called(db, "clear_region_pending") == cleared


def test_a_cook_set_country_lost_under_the_run_is_409_no_country() -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", "unconfirmed"))
    db.rpcs["region_step_input"] = _in_turn([_row()], [_row(country=None)])
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "no_country"}})


def test_adjust_recipe_not_found_is_404() -> None:
    db = _db(_row(), hold_region_step="not_found")
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (404, {"detail": "Recipe not found."})
    assert _functions(db) == ["hold_region_step"]


def test_adjust_recipe_adjusted_is_409() -> None:
    # A worker run wrote the recipe between the read and this hold: only one writes.
    db = _db(_row(), hold_region_step="adjusted")
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "adjusted"}})
    assert _functions(db) == ["hold_region_step"]


def test_a_refused_running_hold_is_409_pending() -> None:
    db, decisions = _db(_row(), hold_region_step="pending"), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    assert _functions(db) == ["hold_region_step"] and decisions.calls == []


def test_a_running_hold_for_another_country_is_409_pending() -> None:
    db, decisions = _db(_row(), hold_region_step="unconfirmed"), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    assert _functions(db) == ["hold_region_step"] and decisions.calls == []


def test_an_exit_question_for_another_country_is_409_pending_and_clears_r() -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", "unconfirmed", "unconfirmed"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "pending"}})
    running, _review, _question = _held(db)
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": running["id"]}]


@pytest.mark.parametrize("answer", ["maybe", None, ["written"]])
def test_a_running_hold_answer_outside_its_list_is_503(answer: Any) -> None:
    db, decisions = _db(_row(), hold_region_step=answer), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    assert _functions(db) == ["hold_region_step"] and decisions.calls == []


def _assert_held_failed(db: FakeSupabase) -> None:
    running, *_rest, failed = _held(db)
    assert running["kind"] == "running"
    assert {k: v for k, v in failed.items() if k != "id"} == {
        "kind": "failed", "country": "GB", "reason": "error", "expect": running["id"]}


@pytest.mark.parametrize("answer", ["maybe", None, ["written"]])
def test_an_answer_adjust_recipe_does_not_give_is_503(answer: Any) -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", answer, "held"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    assert "maybe" not in response.text
    _assert_held_failed(db)


def test_a_value_error_from_the_exit_is_503_and_held_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def exit_(*_a: Any, **_k: Any) -> Any:
        raise ValueError("a region function gave an answer the run does not know")

    monkeypatch.setattr(adjust_api, "cook_set_exit", exit_)
    db = _db(_row())
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (503, {"detail": adjust_api.UNREACHABLE})
    assert _functions(db) == ["hold_region_step", "hold_region_step"]
    _assert_held_failed(db)


def test_a_decisions_failure_holds_failed_and_is_503() -> None:
    db = _db(_row())
    response = _press(_client(db, _gate(), ScriptedDecisions(error=DecisionsAPIError(500, "down"))))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    _assert_held_failed(db)
    assert len(_held(db)) == 2


def test_a_forecast_failure_holds_nothing_and_is_503() -> None:
    db = _db(_row(**NOT_COOK_SET))
    response = _press(_client(db, _gate(), ScriptedDecisions(error=DecisionsAPIError(500, "down"))))
    assert _answer(response) == (503, {"detail": adjust_api.UNREACHABLE})
    assert _functions(db) == []


@pytest.mark.parametrize("error", [api_error("08006", "connection lost"), httpx.ConnectError("no route")],
                         ids=["api", "http"])
def test_a_raise_from_the_review_hold_leaves_r_and_is_503(error: Exception) -> None:
    # Spec, Adjust: a raise from the exit call itself leaves R, which is stale after 5 minutes.
    db = _db(_row(), hold_region_step=_in_turn("held", error))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (503, {"detail": adjust_api.UNREACHABLE})
    assert _functions(db) == ["hold_region_step", "hold_region_step"]
    assert [value["kind"] for value in _held(db)] == ["running", "review"]


@pytest.mark.parametrize("error", [api_error("08006", "connection lost"), httpx.ConnectError("no route")],
                         ids=["api", "http"])
def test_a_raise_from_adjust_recipe_leaves_r_and_is_503(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row()
    _noted(monkeypatch, row)
    db = _db(row, adjust_recipe=_in_turn(error))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (503, {"detail": adjust_api.UNREACHABLE})
    assert _functions(db) == ["hold_region_step", "adjust_recipe"]
    assert [value["kind"] for value in _held(db)] == ["running"]


def test_an_unsupported_country_whose_failed_hold_is_refused_clears_r() -> None:
    db = _db(_row(source_region="ZZ"), hold_region_step=_in_turn("held", "changed"))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "changed"}})
    assert _functions(db) == ["hold_region_step", "hold_region_step", "clear_region_pending"]
    running, _failed = _held(db)
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": running["id"]}]


@pytest.mark.parametrize("error", [api_error("08006", "connection lost"), httpx.ConnectError("no route")],
                         ids=["api", "http"])
def test_a_failure_hold_that_raises_is_still_503(error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_row(), hold_region_step=_in_turn("held", error))
    with caplog.at_level(logging.WARNING):
        response = _press(_client(db, _gate(), ScriptedDecisions(error=DecisionsAPIError(500, "down"))))
    assert (response.status_code, response.json()["detail"]) == (503, adjust_api.UNREACHABLE)
    assert type(error).__name__ in caplog.text
    assert len(_held(db)) == 2


def test_an_unsupported_country_is_200_unchanged_and_held_failed() -> None:
    db, decisions = _db(_row(source_region="ZZ")), ScriptedDecisions(*TWO_CHANGES)
    response = _press(_client(db, _gate(), decisions))
    assert _answer(response) == (200, {"result": "unchanged"})
    running, failed = _held(db)
    assert {k: v for k, v in failed.items() if k != "id"} == {
        "kind": "failed", "country": "GB", "reason": "unsupported", "expect": running["id"]}
    assert _called(db, "adjust_recipe") == []


def test_a_text_mismatch_is_409_not_ready_and_held_failed() -> None:
    db = _db(_row(ingredient_lines=["3 green onions", "2 cups self-rising flour"]))
    response = _press(_client(db, _gate(), ScriptedDecisions(*TWO_CHANGES)))
    assert _answer(response) == (409, {"detail": {"result": "not_ready"}})
    _assert_held_failed(db)
    assert len(_held(db)) == 2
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
    gate, decisions = _gate(), ScriptedDecisions(*TWO_CHANGES)
    gate.check.side_effect = HTTPException(429, detail="You can adjust a recipe for your country again in a minute.")
    db = _db(_row())
    response = _press(_client(db, gate, decisions))
    assert response.status_code == 429
    assert decisions.calls == [] and _functions(db) == []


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
    db = _db(_row(region_pending=_value("failed", reason="error")))
    assert _press(_client(db, _gate(), None)).status_code == 503
    assert _functions(db) == []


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
    ("hold_region_step", api_error("23514", f"new row violates a check: {SECRET}", f"Failing row ({SECRET})")),
    ("hold_region_step", httpx.ConnectError(f"no route to {SECRET}")),
    ("decisions", DecisionsAPIError(500, f"the model read {SECRET}")),
    ("decisions", DecisionsAPIError(429, f"quota for {SECRET}")),
], ids=["input-api", "write-api", "write-http", "decisions", "quota"])
def test_no_secret_is_logged(where: str, error: Exception, caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_row())
    decisions = ScriptedDecisions(*TWO_CHANGES)
    if where == "decisions":
        decisions = ScriptedDecisions(error=error)
    elif where == "hold_region_step":
        # The review's hold raises (adjust_recipe is not reached for a review); R is left, with no failure held.
        db.rpcs[where] = _in_turn("held", error)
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
