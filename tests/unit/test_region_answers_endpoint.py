"""POST /region/answers: the cook's Keep or Don't adjust (Cayenne's regional ingredients slice 4a).

Over share_fakes' FakeSupabase, with ``region_step_input``, ``adjust_recipe`` and ``clear_region_pending`` as
handlers: a Keep writes what the cook kept of the held review, through the worker's one writer; a dismiss clears a
held question or failed value. No model is called.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Iterator, List, Optional

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import recipeparser.adapters.api as api
from recipeparser.adapters import region_answers_api
from recipeparser.adapters.region_answers_api import build_router
from recipeparser.core.region.convert import Adjustment
from recipeparser.models import StructuredIngredient
from tests.unit.delivery_fakes import api_error
from tests.unit.share_fakes import FakeSupabase
from tests.unit.test_region_worker import FLOUR, SCALLIONS
from tests.unit.test_region_worker import _row as _worker_row

COOK = "11111111-1111-4111-8111-111111111111"
R1 = "55555555-5555-4555-8555-555555555551"
R2 = "55555555-5555-4555-8555-555555555552"
R3 = "55555555-5555-4555-8555-555555555553"
REVIEW = "66666666-6666-4666-8666-666666666661"
OTHER = "66666666-6666-4666-8666-666666666662"
SECRET = "zafferanone"
WRITES = ("adjust_recipe", "clear_region_pending")


def _verify() -> Dict[str, Any]:
    raise AssertionError("the test overrides the auth dependency")


def _adjustment(kind: str, was: Dict[str, Any], *, new_line: Optional[StructuredIngredient] = None,
                added_line: Optional[StructuredIngredient] = None, note: Optional[str] = None) -> Dict[str, Any]:
    """One review entry, as the held value carries it (the record's ``lines``)."""
    return Adjustment(
        line_index=was["line_index"], concept_id="cay:scallion", source_country="US", target_country="GB",
        kind=kind, was=StructuredIngredient.model_validate(was), new_line=new_line, added_line=added_line,
        note=note, table_version="t-entry",
    ).model_dump(mode="json")


ONIONS = StructuredIngredient(id="ing_0", kind="ingredient", name="spring onions", fallback_string="3 spring onions",
                              amount=3, unit=None, line_index=0)
SALT = StructuredIngredient(id="ing_2", kind="ingredient", name="salt", fallback_string="1 tsp salt",
                            amount=1, unit="tsp", line_index=1)
RENAME = _adjustment("rename", SCALLIONS, new_line=ONIONS)
NOTE = _adjustment("keep_note", FLOUR, note="Self-raising flour is the same.")
ADD = _adjustment("convert", FLOUR, added_line=SALT, note="Add salt.")
ENTRIES = [RENAME, NOTE, ADD]


def _review(rid: str = REVIEW, entries: Optional[List[Dict[str, Any]]] = None, **over: Any) -> Dict[str, Any]:
    value = {"id": rid, "kind": "review", "country": "GB", "at": "2026-12-31T10:00:00+00:00",
             "source_country": "US", "table_version": "t-review", "entries": ENTRIES if entries is None else entries}
    value.update(over)
    return value


def _value(kind: str, rid: str = REVIEW, **over: Any) -> Dict[str, Any]:
    return {"id": rid, "kind": kind, "country": "GB", "at": "2026-12-31T10:00:00+00:00", **over}


def _row(rid: str = R1, held: Optional[Dict[str, Any]] = None, **over: Any) -> Dict[str, Any]:
    """region_step_input's row, holding *held* (a review by default)."""
    row = _worker_row(rid, user_id=COOK, master_unchanged=True, ready=True,
                      region_pending=_review() if held is None else held)
    row.update(over)
    return row


def _db(*rows: Dict[str, Any], **answers: Any) -> FakeSupabase:
    """The read answers each row by its id (nothing for any other); ``adjust_recipe`` and
    ``clear_region_pending`` answer their entry in *answers* (a value, or a handler of its params), else
    ``written`` and ``cleared``."""
    db = FakeSupabase()
    by_id = {row["id"]: row for row in rows}
    db.rpcs["region_step_input"] = lambda p: [by_id[p["p_id"]]] if p["p_id"] in by_id else []
    given = {"adjust_recipe": "written", "clear_region_pending": "cleared", **answers}
    for name, answer in given.items():
        db.rpcs[name] = answer if callable(answer) else (lambda _p, a=answer: a)
    return db


def _raising(error: Exception) -> Callable[[Dict[str, Any]], Any]:
    def handler(_p: Dict[str, Any]) -> Any:
        raise error

    return handler


def _client(db: Any, *, mode: str = "on") -> TestClient:
    app = FastAPI()
    app.include_router(build_router(_verify, lambda: db, mode=lambda: mode))
    app.dependency_overrides[_verify] = lambda: {"sub": COOK}
    return TestClient(app)


def _send(client: TestClient, *answers: Dict[str, Any]) -> Any:
    return client.post("/region/answers", json={"answers": list(answers)})


def _keep(keep: List[int], rid: str = R1, review: str = REVIEW) -> Dict[str, Any]:
    return {"recipe_id": rid, "review": review, "keep": keep}


def _dismiss(rid: str = R1, value: str = REVIEW) -> Dict[str, Any]:
    return {"recipe_id": rid, "dismiss": value}


def _results(response: Any) -> List[str]:
    assert response.status_code == 200, response.text
    return [r["result"] for r in response.json()["results"]]


def _called(db: FakeSupabase, name: str) -> List[Dict[str, Any]]:
    return [params for called, params in db.rpc_calls if called == name]


def _names(db: FakeSupabase) -> List[str]:
    return [name for name, _ in db.rpc_calls]


# ── the guards ───────────────────────────────────────────────────────────────

def test_off_is_409_off() -> None:
    db = _db(_row())
    for mode in ("off", "shadow"):
        response = _send(_client(db, mode=mode), _keep([0]))
        assert (response.status_code, response.json()) == (409, {"detail": {"result": "off"}})
    assert db.rpc_calls == []


def test_a_server_with_no_database_is_503() -> None:
    response = _send(_client(None), _keep([0]))
    assert response.status_code == 503


# ── keep ─────────────────────────────────────────────────────────────────────

def test_a_keep_writes_only_the_kept_changes_and_every_note() -> None:
    db = _db(_row())
    response = _send(_client(db), _keep([2]))
    assert response.json() == {"results": [{"recipe_id": R1, "result": "written"}]}
    ((write,),) = [_called(db, "adjust_recipe")]
    assert write["p_lines"] == ["3 scallions", "2 cups self-rising flour", "1 tsp salt"]
    assert write["p_record"]["lines"] == [NOTE, ADD]
    assert write["p_expect"] == REVIEW
    assert write["p_id"] == R1
    assert _called(db, "clear_region_pending") == []


def test_a_keep_of_a_rename_and_a_repeated_index_writes_it_once() -> None:
    db = _db(_row())
    assert _results(_send(_client(db), _keep([0, 0]))) == ["written"]
    ((write,),) = [_called(db, "adjust_recipe")]
    assert write["p_lines"] == ["3 spring onions", "2 cups self-rising flour"]
    assert write["p_record"]["lines"] == [RENAME, NOTE]


def test_the_record_takes_the_review_s_countries_not_the_row_s() -> None:
    held = _review(country="IE", source_country="CA", table_version="t-old")
    db = _db(_row(held=held, country="GB", source_region="US"))
    assert _results(_send(_client(db), _keep([0]))) == ["written"]
    ((write,),) = [_called(db, "adjust_recipe")]
    record = write["p_record"]
    assert (record["country"], record["source_country"], record["table_version"]) == ("IE", "CA", "t-old")


def test_an_empty_keep_writes_notes_alone() -> None:
    db = _db(_row())
    assert _results(_send(_client(db), _keep([]))) == ["written"]
    ((write,),) = [_called(db, "adjust_recipe")]
    assert write["p_lines"] is None
    assert write["p_record"]["lines"] == [NOTE]
    assert write["p_expect"] == REVIEW


def test_a_keep_after_an_amount_override_writes() -> None:
    db = _db(_row(body_rev=9, master_unchanged=True))
    assert _results(_send(_client(db), _keep([0, 2]))) == ["written"]
    ((write,),) = [_called(db, "adjust_recipe")]
    assert write["p_body_rev"] == 9
    assert write["p_lines"] == ["3 spring onions", "2 cups self-rising flour", "1 tsp salt"]


def test_adjusted_passes_through_and_clears_nothing() -> None:
    db = _db(_row(), adjust_recipe="adjusted")
    assert _results(_send(_client(db), _keep([0]))) == ["adjusted"]
    assert _called(db, "clear_region_pending") == []


@pytest.mark.parametrize("held", [
    None,
    _review(OTHER),
    _value("question", REVIEW, proposal="US", basis="stated", evidence=None),
    _value("running", REVIEW),
], ids=["nothing", "another-review", "a-question", "running"])
def test_an_old_review_is_gone(held: Optional[Dict[str, Any]]) -> None:
    row = _row()
    row["region_pending"] = held
    db = _db(row)
    assert _results(_send(_client(db), _keep([0]))) == ["gone"]
    assert _names(db) == ["region_step_input"]


@pytest.mark.parametrize("index", [-1, len(ENTRIES)])
def test_an_index_outside_the_review_is_invalid_and_clears_nothing(index: int) -> None:
    db = _db(_row())
    assert _results(_send(_client(db), _keep([0, index]))) == ["invalid"]
    assert _names(db) == ["region_step_input"]


@pytest.mark.parametrize("answer", ["changed", "unconfirmed"])
def test_a_changed_master_clears_the_review(answer: str) -> None:
    db = _db(_row(), adjust_recipe=answer)
    assert _results(_send(_client(db), _keep([0]))) == [answer]
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": REVIEW}]
    assert _names(db) == ["region_step_input", "adjust_recipe", "clear_region_pending"]


@pytest.mark.parametrize("cleared", ["cleared", "gone"])
def test_a_changed_master_answers_changed_whether_or_not_the_clear_finds_it(cleared: str) -> None:
    db = _db(_row(), adjust_recipe="changed", clear_region_pending=cleared)
    assert _results(_send(_client(db), _keep([0]))) == ["changed"]


def test_a_text_mismatch_clears_the_review_and_answers_changed() -> None:
    db = _db(_row(ingredient_lines=["4 scallions", "2 cups self-rising flour"]))
    assert _results(_send(_client(db), _keep([0]))) == ["changed"]
    assert _names(db) == ["region_step_input", "clear_region_pending"]
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": REVIEW}]


@pytest.mark.parametrize("answer", ["pending", "not_found"])
def test_pending_from_adjust_recipe_is_gone(answer: str) -> None:
    db = _db(_row(), adjust_recipe=answer)
    assert _results(_send(_client(db), _keep([0]))) == ["gone"]
    assert _called(db, "clear_region_pending") == []


# ── dismiss ──────────────────────────────────────────────────────────────────

def test_a_dismiss_of_a_question_is_dismissed() -> None:
    db = _db(_row(held=_value("question", REVIEW, proposal="US", basis="stated", evidence=None)))
    assert _results(_send(_client(db), _dismiss())) == ["dismissed"]
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": REVIEW}]
    assert _called(db, "adjust_recipe") == []


def test_a_dismiss_of_a_failed_value_is_dismissed() -> None:
    db = _db(_row(held=_value("failed", REVIEW, reason="unsupported")))
    assert _results(_send(_client(db), _dismiss())) == ["dismissed"]
    assert _called(db, "clear_region_pending") == [{"p_id": R1, "p_expect": REVIEW}]


def test_a_dismiss_the_clear_does_not_find_is_gone() -> None:
    db = _db(_row(held=_value("failed", REVIEW, reason="error")), clear_region_pending="gone")
    assert _results(_send(_client(db), _dismiss())) == ["gone"]


@pytest.mark.parametrize("held", [
    _review(),
    _value("running", REVIEW),
    _value("question", OTHER, proposal=None, basis="unknown", evidence=None),
], ids=["a-review", "running", "another-question"])
def test_a_dismiss_of_a_review_is_gone(held: Dict[str, Any]) -> None:
    db = _db(_row(held=held))
    assert _results(_send(_client(db), _dismiss())) == ["gone"]
    assert _names(db) == ["region_step_input"]


def test_a_dismiss_with_nothing_held_is_gone() -> None:
    row = _row()
    row["region_pending"] = None
    db = _db(row)
    assert _results(_send(_client(db), _dismiss())) == ["gone"]
    assert _names(db) == ["region_step_input"]


# ── each answer on its own ───────────────────────────────────────────────────

def test_another_cook_s_recipe_is_gone() -> None:
    db = _db()
    assert _results(_send(_client(db), _keep([0]), _dismiss())) == ["gone", "gone"]
    assert _called(db, "region_step_input") == [{"p_caller": COOK, "p_id": R1}] * 2
    assert _names(db) == ["region_step_input", "region_step_input"]


def test_each_answer_is_answered_on_its_own_in_order() -> None:
    question = _value("question", OTHER, proposal="US", basis="stated", evidence=None)
    db = _db(_row(R1), _row(R3, held=question))
    response = _send(_client(db), _keep([0], R1), _dismiss(R2, OTHER), _dismiss(R3, OTHER))
    assert response.json() == {"results": [
        {"recipe_id": R1, "result": "written"},
        {"recipe_id": R2, "result": "gone"},
        {"recipe_id": R3, "result": "dismissed"},
    ]}
    assert [p["p_id"] for p in _called(db, "region_step_input")] == [R1, R2, R3]
    assert _names(db) == ["region_step_input", "adjust_recipe", "region_step_input", "region_step_input",
                          "clear_region_pending"]


# ── the body ─────────────────────────────────────────────────────────────────

def test_2001_answers_are_422() -> None:
    db = _db(_row())
    assert _send(_client(db), *[_dismiss()] * 2000).status_code == 200
    db.rpc_calls.clear()
    assert _send(_client(db), *[_dismiss()] * 2001).status_code == 422
    assert db.rpc_calls == []


@pytest.mark.parametrize("body", [
    {"answers": [{**_keep([0]), "extra": 1}]},
    {"answers": [{**_dismiss(), "keep": [0]}]},
    {"answers": [{"recipe_id": R1}]},
    {"answers": [_keep([0])], "extra": True},
    {"answers": [{**_keep([0]), "recipe_id": "r1"}]},
], ids=["keep-extra", "keep-and-dismiss", "neither", "top-extra", "not-a-uuid"])
def test_an_unknown_key_is_422(body: Dict[str, Any]) -> None:
    db = _db(_row())
    assert _client(db).post("/region/answers", json=body).status_code == 422
    assert db.rpc_calls == []


def test_no_model_is_called_and_no_usage_is_recorded() -> None:
    db = _db(_row())
    assert _results(_send(_client(db), _keep([0]))) == ["written"]
    assert db.tables.get("ai_usage", []) == []
    assert set(_names(db)) <= {"region_step_input", *WRITES}
    assert not hasattr(region_answers_api, "usage")


# ── failures ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("where, error", [
    ("region_step_input", api_error("08006", f"connection lost reading {SECRET}")),
    ("adjust_recipe", api_error("23514", f"new row violates a check: {SECRET}", f"Failing row ({SECRET})")),
    ("adjust_recipe", httpx.ConnectError(f"no route to {SECRET}")),
    ("clear_region_pending", api_error("08006", f"lost {SECRET}")),
], ids=["read-api", "write-api", "write-http", "clear-api"])
def test_a_database_error_is_503_and_logs_no_secret(where: str, error: Exception,
                                                     caplog: pytest.LogCaptureFixture) -> None:
    db = _db(_row(), adjust_recipe="changed")
    db.rpcs[where] = _raising(error)
    with caplog.at_level(logging.DEBUG):
        response = _send(_client(db), _keep([0]))
    assert (response.status_code, response.json()["detail"]) == (503, region_answers_api.UNREACHABLE)
    assert caplog.records
    for record in caplog.records:
        assert SECRET not in record.getMessage()
        assert record.exc_info is None
    assert SECRET not in caplog.text and SECRET not in response.text


def test_answers_written_before_a_failure_stay_written() -> None:
    db = _db(_row(R1), _row(R2))
    db.rpcs["adjust_recipe"] = lambda p: "written" if p["p_id"] == R1 else _raising(httpx.ConnectError("x"))(p)
    response = _send(_client(db), _keep([0], R1), _keep([0], R2))
    assert response.status_code == 503
    assert [p["p_id"] for p in _called(db, "adjust_recipe")] == [R1, R2]


@pytest.mark.parametrize("answer", ["maybe", None, ["written"]])
def test_an_answer_adjust_recipe_does_not_give_is_503(answer: Any) -> None:
    db = _db(_row(), adjust_recipe=lambda _p: answer)
    response = _send(_client(db), _keep([0]))
    assert (response.status_code, response.json()["detail"]) == (503, region_answers_api.UNREACHABLE)
    assert _called(db, "clear_region_pending") == []


@pytest.mark.parametrize("answer", ["maybe", None, ["cleared"]])
def test_an_answer_clear_region_pending_does_not_give_is_503(answer: Any) -> None:
    for db, body in (
        (_db(_row(held=_value("failed", REVIEW, reason="error")), clear_region_pending=lambda _p: answer),
         _dismiss()),
        (_db(_row(), adjust_recipe="changed", clear_region_pending=lambda _p: answer), _keep([0])),
    ):
        response = _send(_client(db), body)
        assert (response.status_code, response.json()["detail"]) == (503, region_answers_api.UNREACHABLE)


# ── the app ──────────────────────────────────────────────────────────────────

@pytest.fixture
def app_client() -> Iterator[TestClient]:
    api.app.dependency_overrides[api.verify_supabase_jwt] = lambda: {"sub": COOK}
    yield TestClient(api.app)
    api.app.dependency_overrides.clear()


def test_the_app_serves_the_endpoint_under_region_step(app_client: TestClient,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    db = _db()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: db)
    monkeypatch.delenv("REGION_STEP", raising=False)
    response = _send(app_client, _keep([0]))
    assert (response.status_code, response.json()) == (409, {"detail": {"result": "off"}})
    monkeypatch.setenv("REGION_STEP", "on")
    assert _results(_send(app_client, _keep([0]))) == ["gone"]
    assert _called(db, "region_step_input") == [{"p_caller": COOK, "p_id": R1}]
