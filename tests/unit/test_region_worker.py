"""RegionWorker: region_step_candidates -> a started run row -> the step -> the row's outcome.

Cayenne's regional ingredients slices 3a, 3b and 4a. In shadow the worker writes only region_step_runs; in ``on`` a
first run holds a review of a cook-set recipe's text change, or a question where a forecast changes text, and an
answered question is taken and run, writing no run row.
"""
from __future__ import annotations

import contextlib
import logging
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

import pytest

from recipeparser.adapters import region_worker
from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.region_worker import RegionWorker, region_input
from recipeparser.core.region.convert import Adjustment
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.step import RegionResult
from recipeparser.core.region.table import load_table
from recipeparser.core.region.text import TextMismatch, region_record
from recipeparser.decisions import DecisionsAPIError
from recipeparser.exceptions import RegionDecisionError
from recipeparser.models import StructuredIngredient

TABLE = load_table(Path(__file__).parents[1] / "fixtures" / "region" / "foods_fixture.yaml")
FINISHED = "2026-12-24T12:00:00.000000+00:00"


def _line(text: str, name: str, amount: float, unit: Optional[str], index: int) -> Dict[str, Any]:
    return StructuredIngredient(id=f"ing_{index}", kind="ingredient", name=name, fallback_string=text,
                                amount=amount, unit=unit, line_index=index).model_dump(mode="json")


SCALLIONS = _line("3 scallions", "scallions", 3, None, 0)
FLOUR = _line("2 cups self-rising flour", "self-rising flour", 2, "cups", 1)


def _row(rid: str = "r1", **over: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "id": rid, "user_id": "u1", "created_at": "2026-12-24T10:00:00+00:00",
        "structured_ingredients": [SCALLIONS, FLOUR],
        "title": "Scallion biscuits",
        "ingredient_lines": ["3 scallions", "2 cups self-rising flour"],
        "direction_steps": ["Caramelize the scallions until golden in color, then bake."],
        "notes": "Best warm.",
        "language": "en", "source_region": "US", "source_region_from": None,
        "country": "GB", "base_language": "en-GB", "uom_system": "UK",
        "translated": False, "original_language": None, "original_title": None,
        "original_ingredient_lines": None, "original_direction_steps": None, "original_notes": None,
        "body_rev": 3, "region_adjustment": None,
        "kind": "first", "region_pending": None, "pending_stale": False,
    }
    row.update(over)
    return row


class ScriptedDecisions:
    """client.create answering the given choices in order (or raising *error*), keeping every call."""

    def __init__(self, *answers: tuple, error: Optional[Exception] = None) -> None:
        self.answers = answers
        self.error = error
        self.calls: List[Dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {"answers": {f"q{i}": {"choice": c, "confidence": p} for i, (c, p) in enumerate(self.answers)}}


TWO_CHANGES = (("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9))


class _Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Query:
    def __init__(self, fake: "FakeSupabase", table: str) -> None:
        self.fake, self.table = fake, table
        self.ops: List[Any] = []

    def __getattr__(self, name: str) -> Callable[..., "_Query"]:
        def _op(*args: Any, **kwargs: Any) -> "_Query":
            self.ops.append((name, args, kwargs))
            return self

        return _op

    def execute(self) -> _Result:
        self.fake.queries.append(self)
        verb = self.ops[0][0]
        if verb in self.fake.broken:
            raise RuntimeError("Failing row contains (1 cup secret sauce)")
        if verb == "update" and any(op[:2] == ("eq", ("id", run)) for op in self.ops for run in self.fake.lost):
            return _Result([])
        if verb == "upsert":
            if self.ops[0][1][0]["recipe_id"] in self.fake.lost:
                return _Result([])
            return _Result([{"id": f"run-{len(self.fake.writes('upsert'))}"}])
        return _Result([{"id": "run-1"}])


ANSWERS: Dict[str, Any] = {"adjust_recipe": "written", "hold_region_step": "held",
                           "take_region_question": "taken", "clear_region_pending": "cleared"}
READS = ("region_step_input", "region_step_candidates")


class FakeSupabase:
    def __init__(self, *rows: Dict[str, Any], broken: tuple = (), lost: tuple = (),
                 answers: Dict[str, Any] | None = None) -> None:
        self.rows = list(rows)
        self.answers = {**ANSWERS, **(answers or {})}
        self.broken = broken
        self.lost = lost
        self.queries: List[_Query] = []
        self.rpcs: List[Any] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)

    def rpc(self, name: str, params: Dict[str, Any]) -> Any:
        self.rpcs.append((name, params))
        data = self.rows if name in READS else self.answers[name]
        if callable(data):
            data = data(params)
        return type("Rpc", (), {"execute": lambda _self: _Result(data)})()

    def writes(self, verb: str) -> List[_Query]:
        return [q for q in self.queries if q.ops and q.ops[0][0] == verb]


@pytest.fixture(autouse=True)
def _straight_through(monkeypatch: pytest.MonkeyPatch) -> None:
    from recipeparser.adapters import heavy_slot

    monkeypatch.setattr(heavy_slot, "run_holding_slot", lambda body, idle: body())
    monkeypatch.setattr(region_worker, "utc_timestamp", lambda: FINISHED)


def _in_turn(*answers: Any) -> Callable[[Dict[str, Any]], Any]:
    """An answer for FakeSupabase that gives *answers* one call at a time."""
    left = iter(answers)
    return lambda _params: next(left)


def _worker(fake: FakeSupabase, client: Any, mode: Literal["shadow", "on"] = "shadow") -> RegionWorker:
    return RegionWorker(fake, client, table=TABLE, mode=mode)


def _update(fake: FakeSupabase, run_id: str = "run-1") -> Dict[str, Any]:
    (query,) = fake.writes("update")
    (_, (payload,), _), *filters = query.ops
    assert query.table == "region_step_runs"
    # The finish names the state it leaves.
    assert [(name, args) for name, args, _ in filters] == [("eq", ("id", run_id)), ("eq", ("outcome", "started"))]
    return payload


def _no_secret(caplog: pytest.LogCaptureFixture, secret: str) -> None:
    for record in caplog.records:
        assert secret not in record.getMessage()
        assert record.exc_info is None
    assert secret not in caplog.text


# --- region_input ---------------------------------------------------------------------------------------------

def test_same_language_input() -> None:
    inp = region_input(_row())

    assert list(inp.lines) == [StructuredIngredient.model_validate(SCALLIONS),
                               StructuredIngredient.model_validate(FLOUR)]
    assert inp.language == "en"
    assert inp.recipe_text == (
        "Scallion biscuits\n\nIngredients:\n3 scallions\n2 cups self-rising flour\n\n"
        "Directions:\nCaramelize the scallions until golden in color, then bake.\n\nNotes:\nBest warm."
    )
    assert inp.original_lines is None and inp.original_language is None
    assert (inp.source_region, inp.source_region_from) == ("US", None)
    assert inp.cook_set
    assert (inp.target_country, inp.target_language, inp.uom_system) == ("GB", "en-GB", "UK")


@pytest.mark.parametrize("notes", [None, ""])
def test_input_without_notes_leaves_the_part_out(notes: Optional[str]) -> None:
    inp = region_input(_row(notes=notes))

    assert "Notes:" not in inp.recipe_text
    assert inp.recipe_text.endswith("then bake.")


def test_translated_input_reads_original() -> None:
    row = _row(
        translated=True, source_region="DE", source_region_from="measures",
        original_language="de-DE", original_title="Frühlingszwiebel-Brötchen",
        original_ingredient_lines=["3 Frühlingszwiebeln", "250 g Mehl"],
        original_direction_steps=["Backen."], original_notes=None,
    )

    inp = region_input(row)

    assert inp.recipe_text == (
        "Frühlingszwiebel-Brötchen\n\nIngredients:\n3 Frühlingszwiebeln\n250 g Mehl\n\nDirections:\nBacken."
    )
    assert list(inp.original_lines or []) == row["original_ingredient_lines"]
    assert inp.original_language == "de-DE"
    assert (inp.source_region, inp.source_region_from) == ("DE", "measures")
    assert list(inp.lines) == [StructuredIngredient.model_validate(SCALLIONS),
                               StructuredIngredient.model_validate(FLOUR)]
    assert inp.language == "en"
    assert (inp.target_country, inp.target_language, inp.uom_system) == ("GB", "en-GB", "UK")


# --- the outcomes ---------------------------------------------------------------------------------------------

def test_ran_row_shape() -> None:
    fake = FakeSupabase(_row())
    client = ScriptedDecisions(*TWO_CHANGES)

    wrote = _worker(fake, client).run_once()

    assert wrote is True
    assert fake.rpcs == [("region_step_candidates", {"p_limit": 5, "p_on": False})]
    (insert,) = fake.writes("upsert")
    assert insert.table == "region_step_runs"
    (_, (started,), options) = insert.ops[0]
    assert started == {"recipe_id": "r1", "user_id": "u1", "translated": False, "mode": "shadow",
                       "outcome": "started"}
    assert options == {"on_conflict": "recipe_id", "ignore_duplicates": True}
    expected = region_worker.adjust_for_region(region_input(_row()), ScriptedDecisions(*TWO_CHANGES), TABLE)
    assert len(expected.adjustments) == 2
    assert _update(fake) == {
        "outcome": "ran",
        "target_country": "GB", "target_language": "en-GB", "uom_system": "UK",
        "source_country": "US", "source_basis": "stated",
        "decided": True,
        "adjustments": [a.model_dump(mode="json") for a in expected.adjustments],
        "table_version": TABLE.version,
        "finished_at": FINISHED,
    }
    assert len(client.calls) == 1


def test_no_country_makes_no_call() -> None:
    fake = FakeSupabase(_row(country=None))
    client = ScriptedDecisions()

    assert _worker(fake, client).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "no_country"
    assert update["target_country"] is None
    assert update["table_version"] == TABLE.version
    assert update["finished_at"] == FINISHED
    assert client.calls == []


def test_quota_outcome(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSupabase(_row("r1"), _row("r2"))
    client = ScriptedDecisions(error=DecisionsAPIError(429, "quota-secret-text"))

    assert _worker(fake, client).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "quota"
    assert update["decided"] is True
    assert update["table_version"] == TABLE.version
    assert "quota-secret-text" not in repr(update)
    (insert,) = fake.writes("upsert")
    assert insert.ops[0][1][0]["recipe_id"] == "r1"
    assert len(client.calls) == 1
    assert caplog.records
    _no_secret(caplog, "quota-secret-text")


def test_other_decisions_error_is_failed(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSupabase(_row())
    client = ScriptedDecisions(error=DecisionsAPIError(500, "secret text"))

    assert _worker(fake, client).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == "RegionDecisionError, caused by DecisionsAPIError"
    assert update["table_version"] == TABLE.version
    assert update.get("decided") is None
    assert "secret text" not in repr(update)
    _no_secret(caplog, "secret text")


def test_unexpected_exception_is_failed(caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.DEBUG)
    error = ValueError("1 cup secret sauce")

    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr(region_worker, "adjust_for_region", boom)
    fake = FakeSupabase(_row())

    assert _worker(fake, ScriptedDecisions()).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == error_name(error) == "ValueError"
    assert update["table_version"] == TABLE.version
    assert update.get("decided") is None
    _no_secret(caplog, "secret sauce")


def test_bare_region_decision_error_is_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: Any, **_kwargs: Any) -> Any:
        raise RegionDecisionError("no answer")

    monkeypatch.setattr(region_worker, "adjust_for_region", boom)
    fake = FakeSupabase(_row())

    assert _worker(fake, ScriptedDecisions()).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == "RegionDecisionError"
    assert update.get("decided") is None


def test_update_error_leaves_started(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSupabase(_row("r1"), _row("r2"), broken=("update",))

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES)).run_once() is True

    assert len(fake.writes("upsert")) == 1
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == region_worker.__name__]
    assert len(warnings) == 1
    assert "r1" in warnings[0].getMessage()
    _no_secret(caplog, "secret sauce")


def test_records_usage_under_cook(monkeypatch: pytest.MonkeyPatch) -> None:
    entered: List[Any] = []
    usage_client = object()

    @contextlib.contextmanager
    def attributed(*args: Any, **kwargs: Any) -> Any:
        entered.append((args, kwargs))
        yield None

    monkeypatch.setattr(region_worker.usage, "attributed", attributed)
    fake = FakeSupabase(_row())
    worker = RegionWorker(fake, ScriptedDecisions(*TWO_CHANGES), table=TABLE, usage_client=lambda: usage_client)

    worker.run_once()

    ((args, kwargs),) = entered
    assert args == ("u1", "region", None)
    assert kwargs["get_client"]() is usage_client


def test_no_candidates_writes_nothing() -> None:
    fake = FakeSupabase()

    assert _worker(fake, ScriptedDecisions()).run_once() is False
    assert fake.queries == []


# --- the poll, the lease and the pause ------------------------------------------------------------------------

def test_paused_poll_reads_nothing() -> None:
    fake = FakeSupabase(_row())
    client = ScriptedDecisions(*TWO_CHANGES)

    assert RegionWorker(fake, client, table=TABLE, paused=lambda: True).run_once() is False

    assert fake.rpcs == []
    assert fake.queries == []
    assert client.calls == []


def test_empty_poll() -> None:
    fake = FakeSupabase()

    assert _worker(fake, ScriptedDecisions()).run_once() is False

    assert fake.writes("upsert") == []
    assert fake.writes("update") == []


def test_lost_insert_makes_no_call() -> None:
    fake = FakeSupabase(_row("r1"), _row("r2"), lost=("r1",))
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client).run_once() is True

    assert [q.ops[0][1][0]["recipe_id"] for q in fake.writes("upsert")] == ["r1", "r2"]
    assert len(client.calls) == 1
    assert _update(fake, "run-2")["outcome"] == "ran"


def test_insert_error_ends_poll_without_call(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSupabase(_row("r1"), _row("r2"), broken=("upsert",))
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client).run_once() is False

    assert [q.ops[0][1][0]["recipe_id"] for q in fake.writes("upsert")] == ["r1"]
    assert fake.writes("update") == []
    assert client.calls == []
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == region_worker.__name__]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "r1" in message
    assert "RuntimeError" in message
    _no_secret(caplog, "secret sauce")


def test_one_call_per_poll() -> None:
    fake = FakeSupabase(_row("r1"), _row("r2"), _row("r3"))
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client).run_once() is True

    assert [q.ops[0][1][0]["recipe_id"] for q in fake.writes("upsert")] == ["r1"]
    assert len(fake.writes("update")) == 1
    assert len(client.calls) == 1


def test_candidates_limit() -> None:
    fake = FakeSupabase()

    _worker(fake, ScriptedDecisions()).run_once()

    assert fake.rpcs == [("region_step_candidates", {"p_limit": 5, "p_on": False})]


@pytest.mark.parametrize(("mode", "on"), [("shadow", False), ("on", True)])
def test_candidates_are_read_with_p_on(mode: Literal["shadow", "on"], on: bool) -> None:
    fake = FakeSupabase()

    _worker(fake, ScriptedDecisions(), mode).run_once()

    assert fake.rpcs == [("region_step_candidates", {"p_limit": 5, "p_on": on})]


# --- on: a first run holds, and an answered question is taken -------------------------------------------------

NOT_COOK_SET = {"source_region": None, "source_region_from": None}


def _names(fake: FakeSupabase) -> List[str]:
    return [name for name, _ in fake.rpcs]


def _held(fake: FakeSupabase, at: int = -1) -> Dict[str, Any]:
    """The ``hold_region_step`` call at *at*: its params."""
    name, params = fake.rpcs[at]
    assert name == "hold_region_step"
    return params


def test_on_holds_a_review_on_a_first_run() -> None:
    fake = FakeSupabase(_row())
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    result = region_worker.adjust_for_region(region_input(_row()), ScriptedDecisions(*TWO_CHANGES), TABLE)
    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    params = _held(fake)
    assert (params["p_id"], params["p_expect"]) == ("r1", None)
    review = params["p_pending"]
    assert (review["kind"], review["country"], review["source_country"]) == ("review", "GB", "US")
    assert review["entries"] == region_record("GB", "US", result.table_version, result.adjustments)["lines"]
    (insert,) = fake.writes("upsert")
    assert insert.ops[0][1][0]["mode"] == "on"
    update = _update(fake)
    assert update["outcome"] == "held"
    assert update["adjustments"] == [a.model_dump(mode="json") for a in result.adjustments]
    assert len(client.calls) == 1


def test_shadow_never_calls_adjust_recipe() -> None:
    fake = FakeSupabase(_row())

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES)).run_once() is True

    assert _names(fake) == ["region_step_candidates"]
    assert _update(fake)["outcome"] == "ran"


@pytest.mark.parametrize("over", [{}, NOT_COOK_SET], ids=["cook_set", "forecast"])
def test_shadow_holds_nothing(over: Dict[str, Any]) -> None:
    fake = FakeSupabase(_row(**over))

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES)).run_once() is True

    assert _names(fake) == ["region_step_candidates"]
    assert _update(fake)["outcome"] == "ran"


def test_on_holds_a_question_where_the_forecast_changes_text() -> None:
    row = _row(**NOT_COOK_SET)
    fake = FakeSupabase(row)
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    forecast = region_worker.forecast_for_region(region_input(row), ScriptedDecisions(*TWO_CHANGES), TABLE)
    assert forecast.changes_text
    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    params = _held(fake)
    assert (params["p_id"], params["p_expect"]) == ("r1", None)
    question = dict(params["p_pending"])
    assert _is_uuid(question.pop("id"))
    assert question == {"kind": "question", "country": "GB", "proposal": "US", "basis": "text",
                        "evidence": forecast.evidence.as_json()}
    assert question["evidence"] == {"stated": None, "measures": None, "votes": {"US": 5, "CA": 1}}
    assert _update(fake) == {
        "outcome": "asked",
        "target_country": "GB", "target_language": "en-GB", "uom_system": "UK",
        "source_country": "US", "source_basis": "text",
        "decided": True,
        "adjustments": [a.model_dump(mode="json") for a in forecast.adjustments or ()],
        "table_version": TABLE.version,
        "finished_at": FINISHED,
    }
    assert len(client.calls) == 1


@pytest.mark.parametrize(("answer", "error"), [("pending", "pending"), ("changed", "changed"),
                                               ("not_found", "not_found"), ("unconfirmed", "unconfirmed")])
def test_a_question_the_hold_refuses_is_refused(answer: str, error: str) -> None:
    fake = FakeSupabase(_row(**NOT_COOK_SET), answers={"hold_region_step": answer})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    update = _update(fake)
    assert (update["outcome"], update["error"]) == ("refused", error)


def test_shadow_records_ran_where_on_would_ask() -> None:
    fake = FakeSupabase(_row(**NOT_COOK_SET))

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES)).run_once() is True

    update = _update(fake)
    assert update["outcome"] == "ran"
    assert "evidence" not in update
    assert update["source_country"] == "US"
    assert _names(fake) == ["region_step_candidates"]


def test_on_records_ran_where_the_forecast_changes_no_text() -> None:
    fake = FakeSupabase(_row(source_region="GB", source_region_from="stated"))
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    update = _update(fake)
    assert update["outcome"] == "ran"
    assert "evidence" not in update
    assert update["adjustments"] == []
    assert client.calls == []
    assert _names(fake) == ["region_step_candidates"]


def test_a_forecast_with_no_proposal_records_null_adjustments() -> None:
    fake = FakeSupabase(_row(**NOT_COOK_SET, title="Biscuits", ingredient_lines=["3 scallions"],
                             direction_steps=["Bake."], notes=None,
                             structured_ingredients=[SCALLIONS], language="de"))

    assert _worker(fake, ScriptedDecisions(("cay:scallion", 0.9)), "on").run_once() is True

    update = _update(fake)
    assert update["source_country"] is None
    assert update["adjustments"] is None


@pytest.mark.parametrize("answer", ["adjusted", "not_found"])
def test_adjusted_is_refused_with_the_answer(answer: str) -> None:
    fake = FakeSupabase(_row(), answers={"hold_region_step": answer})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    # A first run holds nothing, so nothing is cleared.
    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    update = _update(fake)
    assert update["outcome"] == "refused"
    assert update["error"] == answer
    assert update["source_country"] == "US"
    assert len(update["adjustments"]) == 2


def test_changed_is_recorded() -> None:
    fake = FakeSupabase(_row(), answers={"hold_region_step": "changed"})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    update = _update(fake)
    assert update["outcome"] == "changed"
    assert "error" not in update
    assert update["table_version"] == TABLE.version


def test_a_first_run_that_meets_pending_is_refused() -> None:
    fake = FakeSupabase(_row(), answers={"hold_region_step": "pending"})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    update = _update(fake)
    assert (update["outcome"], update["error"]) == ("refused", "pending")


@pytest.mark.parametrize(("second", "outcome", "error"), [("held", "asked", None), ("pending", "refused", "pending")])
def test_unconfirmed_on_a_first_run_holds_a_question_and_records_asked(
    second: str, outcome: str, error: Optional[str],
) -> None:
    fake = FakeSupabase(_row(), answers={"hold_region_step": _in_turn("unconfirmed", second)})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "hold_region_step", "region_step_input", "hold_region_step"]
    params = _held(fake)
    assert params["p_expect"] is None
    assert {k: v for k, v in params["p_pending"].items() if k != "id"} == {
        "kind": "question", "country": "GB", "proposal": "US", "basis": "stated", "evidence": None}
    update = _update(fake)
    assert update["outcome"] == outcome
    assert update.get("error") == error


def test_an_unknown_answer_fails() -> None:
    fake = FakeSupabase(_row(), answers={"hold_region_step": "surprise"})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == "ValueError"


@pytest.mark.parametrize("answer", ["surprise", None, "written"])
def test_a_forecast_question_the_run_does_not_know_fails(answer: Any) -> None:
    fake = FakeSupabase(_row(**NOT_COOK_SET), answers={"hold_region_step": answer})

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "hold_region_step"]
    update = _update(fake)
    assert (update["outcome"], update["error"]) == ("failed", "ValueError")


def test_a_text_mismatch_fails_and_writes_nothing() -> None:
    fake = FakeSupabase(_row(ingredient_lines=["3 green onions", "2 cups self-rising flour"]))

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates"]
    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == "TextMismatch"


def test_on_writes_notes_only_on_a_first_run(monkeypatch: pytest.MonkeyPatch) -> None:
    result = region_worker.adjust_for_region(region_input(_row()), ScriptedDecisions(*TWO_CHANGES), TABLE)
    note = result.adjustments[1].model_copy(update={"new_line": None, "added_line": None})
    noted = RegionResult(source=result.source, adjustments=(note,), table_version=TABLE.version, decided=True)
    monkeypatch.setattr(region_worker, "adjust_for_region", lambda *_a, **_k: noted)
    fake = FakeSupabase(_row())

    assert _worker(fake, ScriptedDecisions(), "on").run_once() is True

    (name, params) = fake.rpcs[-1]
    assert name == "adjust_recipe"
    assert params["p_lines"] is None
    assert params["p_expect"] is None
    assert len(params["p_record"]["lines"]) == 1
    assert _update(fake)["outcome"] == "ran"


def test_a_country_the_table_does_not_hold_writes_nothing() -> None:
    fake = FakeSupabase(_row(source_region="JP"))
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    assert _names(fake) == ["region_step_candidates"]
    update = _update(fake)
    assert update["outcome"] == "ran"
    assert (update["source_country"], update["source_basis"]) == (None, "unknown")
    assert update["adjustments"] == []
    assert client.calls == []


def test_a_translated_master_is_written_in_its_own_lines() -> None:
    row = _row(
        translated=True, original_language="en-US", original_title="Scallion biscuits",
        original_ingredient_lines=["3 scallions (original)", "2 cups self-rising flour (original)"],
        original_direction_steps=["Bake."], original_notes=None,
    )
    fake = FakeSupabase(row)

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    # The review is checked against the master's own lines: the original's would be a TextMismatch.
    review = _held(fake)["p_pending"]
    assert review["kind"] == "review"
    assert [entry["was"]["fallback_string"] for entry in review["entries"]] == row["ingredient_lines"]
    assert _update(fake)["outcome"] == "held"


# Every outcome the worker reaches, each with the fake and the worker that reach it.
_OUTCOMES: Dict[str, Callable[[], tuple]] = {
    "ran": lambda: (FakeSupabase(_row()), ScriptedDecisions(*TWO_CHANGES), "shadow"),
    "asked": lambda: (FakeSupabase(_row(**NOT_COOK_SET)), ScriptedDecisions(*TWO_CHANGES), "on"),
    "held": lambda: (FakeSupabase(_row()), ScriptedDecisions(*TWO_CHANGES), "on"),
    "changed": lambda: (FakeSupabase(_row(), answers={"hold_region_step": "changed"}),
                        ScriptedDecisions(*TWO_CHANGES), "on"),
    "refused": lambda: (FakeSupabase(_row(), answers={"hold_region_step": "pending"}),
                        ScriptedDecisions(*TWO_CHANGES), "on"),
    "no_country": lambda: (FakeSupabase(_row(country=None)), ScriptedDecisions(), "on"),
    "quota": lambda: (FakeSupabase(_row()), ScriptedDecisions(error=DecisionsAPIError(429, "q")), "on"),
    "failed": lambda: (FakeSupabase(_row(ingredient_lines=MISMATCHED)), ScriptedDecisions(*TWO_CHANGES), "on"),
}


@pytest.mark.parametrize("outcome", list(_OUTCOMES))
def test_no_outcome_writes_evidence(outcome: str) -> None:
    fake, client, mode = _OUTCOMES[outcome]()

    assert _worker(fake, client, mode).run_once() is True

    update = _update(fake)
    assert update["outcome"] == outcome
    assert "evidence" not in update


# --- an answered question ----------------------------------------------------------------------------------------

QUESTION = {"id": "q1", "kind": "question", "country": "GB", "at": "2026-12-30T10:00:00+00:00",
            "proposal": "US", "basis": "text", "evidence": None}


def _answered(rid: str = "r1", **over: Any) -> Dict[str, Any]:
    return _row(rid, kind="answered", region_pending={**QUESTION, "id": f"q-{rid}"}, **over)


def _take(fake: FakeSupabase, at: int = 1) -> Dict[str, Any]:
    name, params = fake.rpcs[at]
    assert name == "take_region_question"
    return params


def test_an_answered_question_is_taken_and_writes_no_run_row() -> None:
    fake = FakeSupabase(_answered())
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "take_region_question", "hold_region_step"]
    take = _take(fake)
    assert (take["p_id"], take["p_expect"]) == ("r1", "q-r1")
    running = dict(take["p_running"])
    assert _is_uuid(running.pop("id"))
    assert running == {"kind": "running", "country": "GB"}
    hold = _held(fake)
    assert hold["p_expect"] == take["p_running"]["id"]
    assert hold["p_pending"]["kind"] == "review"
    assert fake.writes("upsert") == []
    assert fake.writes("update") == []
    assert len(client.calls) == 1


def test_an_answered_notes_only_run_writes_naming_what_it_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    result = region_worker.adjust_for_region(region_input(_row()), ScriptedDecisions(*TWO_CHANGES), TABLE)
    note = result.adjustments[1].model_copy(update={"new_line": None, "added_line": None})
    noted = RegionResult(source=result.source, adjustments=(note,), table_version=TABLE.version, decided=True)
    monkeypatch.setattr(region_worker, "adjust_for_region", lambda *_a, **_k: noted)
    fake = FakeSupabase(_answered())

    assert _worker(fake, ScriptedDecisions(), "on").run_once() is True

    name, params = fake.rpcs[-1]
    assert name == "adjust_recipe"
    assert params["p_expect"] == _take(fake)["p_running"]["id"]
    assert fake.writes("upsert") == [] and fake.writes("update") == []


def test_an_answered_question_another_worker_took_is_skipped() -> None:
    fake = FakeSupabase(_answered("r1"), _answered("r2"),
                        answers={"take_region_question": _in_turn("pending", "taken")})
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "take_region_question", "take_region_question",
                            "hold_region_step"]
    assert _take(fake, 1)["p_id"] == "r1"
    assert _take(fake, 2)["p_id"] == "r2"
    assert _held(fake)["p_id"] == "r2"
    assert len(client.calls) == 1


def test_a_take_that_raises_ends_the_poll(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    def boom(_params: Dict[str, Any]) -> Any:
        raise RuntimeError("Failing row contains (1 cup secret sauce)")

    fake = FakeSupabase(_answered("r1"), _answered("r2"), answers={"take_region_question": boom})
    client = ScriptedDecisions(*TWO_CHANGES)

    assert _worker(fake, client, "on").run_once() is False

    assert _names(fake) == ["region_step_candidates", "take_region_question"]
    assert client.calls == []
    _no_secret(caplog, "secret sauce")


@pytest.mark.parametrize("case", ["decisions_error", "quota", "text_mismatch"])
def test_an_answered_run_that_fails_holds_failed(case: str) -> None:
    row = _answered(ingredient_lines=MISMATCHED) if case == "text_mismatch" else _answered()
    client = {
        "decisions_error": ScriptedDecisions(error=DecisionsAPIError(500, "secret")),
        "quota": ScriptedDecisions(error=DecisionsAPIError(429, "secret")),
        "text_mismatch": ScriptedDecisions(*TWO_CHANGES),
    }[case]
    fake = FakeSupabase(row)

    assert _worker(fake, client, "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "take_region_question", "hold_region_step"]
    hold = _held(fake)
    assert hold["p_expect"] == _take(fake)["p_running"]["id"]
    assert {k: v for k, v in hold["p_pending"].items() if k != "id"} == {
        "kind": "failed", "country": "GB", "reason": "error"}
    assert fake.writes("upsert") == [] and fake.writes("update") == []


def test_an_answered_run_whose_failed_hold_raises_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    import httpx

    caplog.set_level(logging.DEBUG)

    def boom(_params: Dict[str, Any]) -> Any:
        raise httpx.ConnectError("1 cup secret sauce")

    fake = FakeSupabase(_answered(), answers={"hold_region_step": boom})

    assert _worker(fake, ScriptedDecisions(error=DecisionsAPIError(500, "x")), "on").run_once() is True

    assert _names(fake) == ["region_step_candidates", "take_region_question", "hold_region_step"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and r.name == region_worker.__name__]
    assert any("ConnectError" in r.getMessage() for r in warnings)
    _no_secret(caplog, "secret sauce")


def test_a_row_that_does_not_validate_fails() -> None:
    fake = FakeSupabase(_row(structured_ingredients=[{"kind": "nonsense"}]))

    assert _worker(fake, ScriptedDecisions(), "on").run_once() is True

    assert _update(fake)["outcome"] == "failed"


def test_a_finish_that_finds_its_row_moved_says_so(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeSupabase(_row(), lost=("run-1",))

    with caplog.at_level(logging.WARNING, logger=region_worker.log.name):
        assert _worker(fake, ScriptedDecisions(*TWO_CHANGES)).run_once() is True

    assert "no longer started" in caplog.text


def test_null_master_lines_fail_loud() -> None:
    fake = FakeSupabase(_row(ingredient_lines=None))

    assert _worker(fake, ScriptedDecisions(*TWO_CHANGES), "on").run_once() is True

    assert [name for name, _ in fake.rpcs] == ["region_step_candidates"]
    update = _update(fake)
    assert update["outcome"] == "failed"
    assert update["error"] == "TypeError"


# --- prepared_adjustment, the one writer, and the holds ------------------------------------------------------

def _step(row: Dict[str, Any] | None = None) -> RegionResult:
    return region_worker.adjust_for_region(region_input(row or _row()), ScriptedDecisions(*TWO_CHANGES), TABLE)


def _noted(result: RegionResult, *, line_index: Optional[int] = 1) -> RegionResult:
    """*result* with its second entry a note alone, its ``was`` at *line_index*."""
    entry = result.adjustments[1]
    note = entry.model_copy(update={"new_line": None, "added_line": None,
                                    "was": entry.was.model_copy(update={"line_index": line_index})})
    return RegionResult(source=result.source, adjustments=(note,), table_version=result.table_version, decided=True)


MISMATCHED = ["3 green onions", "2 cups self-rising flour"]


def _is_uuid(value: Any) -> bool:
    return isinstance(value, str) and str(uuid.UUID(value)) == value


def test_prepared_adjustment_builds_lines_and_record() -> None:
    result = _step()

    lines, record = region_worker.prepared_adjustment(
        _row()["ingredient_lines"], "GB", "US", result.table_version, result.adjustments)

    assert lines == ["3 spring onions", "2 cups plain flour", "3.25 tsp baking powder"]
    assert record == region_record("GB", "US", result.table_version, result.adjustments)


def test_prepared_adjustment_takes_the_countries_it_is_given() -> None:
    row, result = _row(country="US"), _step()

    _, record = region_worker.prepared_adjustment(
        row["ingredient_lines"], "GB", "FR", result.table_version, result.adjustments)

    assert (record["country"], record["source_country"]) == ("GB", "FR")


def _adjustment(index: int, was: str, *, new: Optional[str] = None, added: Optional[str] = None) -> Adjustment:
    def line(text: str) -> StructuredIngredient:
        return StructuredIngredient(id=f"ing_{index}", kind="ingredient", name=text, fallback_string=text,
                                    line_index=index)

    return Adjustment(line_index=index, concept_id="cay:test", source_country="US", target_country="GB",
                      kind="convert" if added else "rename", was=line(was),
                      new_line=line(new) if new else None, added_line=line(added) if added else None,
                      note=None, table_version=TABLE.version)


def test_a_subset_drops_an_added_line_and_keeps_a_later_rename() -> None:
    lines = ["2 cups self-rising flour", "3 scallions"]
    add = _adjustment(0, lines[0], new="2 cups plain flour", added="3.25 tsp baking powder")
    rename = _adjustment(1, lines[1], new="3 spring onions")

    kept, record = region_worker.prepared_adjustment(lines, "GB", "US", TABLE.version, [rename])

    assert kept == ["2 cups self-rising flour", "3 spring onions"]
    assert [entry["was"]["line_index"] for entry in record["lines"]] == [1]
    both, _ = region_worker.prepared_adjustment(lines, "GB", "US", TABLE.version, [rename, add])
    assert both == ["2 cups plain flour", "3.25 tsp baking powder", "3 spring onions"]


def test_write_adjustment_names_what_it_holds() -> None:
    row, result = _row(), _step()
    fake = FakeSupabase()

    answer = region_worker.write_adjustment(fake, row, result.adjustments, country="GB", source_country="US",
                                            table_version=result.table_version, expect="h1")

    assert answer == "written"
    assert fake.rpcs == [("adjust_recipe", {
        "p_id": "r1", "p_body_rev": 3,
        "p_lines": ["3 spring onions", "2 cups plain flour", "3.25 tsp baking powder"],
        "p_record": region_record("GB", "US", result.table_version, result.adjustments),
        "p_expect": "h1",
    })]


def test_a_review_is_checked_against_the_text_first() -> None:
    result = _step()
    fake = FakeSupabase()

    with pytest.raises(TextMismatch):
        region_worker.prepared_adjustment(MISMATCHED, "GB", "US", result.table_version, result.adjustments)
    with pytest.raises(TextMismatch):
        region_worker.write_adjustment(fake, _row(ingredient_lines=MISMATCHED), result.adjustments, country="GB",
                                       source_country="US", table_version=result.table_version, expect=None)

    assert fake.rpcs == []


def test_new_pending_has_an_id_and_no_at() -> None:
    value = region_worker.new_pending("failed", "GB", reason="error")

    assert set(value) == {"id", "kind", "country", "reason"}
    assert _is_uuid(value["id"])
    assert (value["kind"], value["country"], value["reason"]) == ("failed", "GB", "error")
    assert region_worker.new_pending("running", "GB")["id"] != value["id"]


def test_hold_names_what_it_expects() -> None:
    fake = FakeSupabase()
    value = region_worker.new_pending("running", "GB")

    assert region_worker.hold(fake, "r1", "h1", value) == "held"

    assert fake.rpcs == [("hold_region_step", {"p_id": "r1", "p_expect": "h1", "p_pending": value})]


def test_hold_question_holds_its_proposal_basis_and_evidence() -> None:
    fake = FakeSupabase()
    evidence = {"stated": None, "measures": None, "votes": {"US": 5}}

    region_worker.hold_question(fake, "r1", None, "GB", proposal="US", basis="text", evidence=evidence)

    ((name, params),) = fake.rpcs
    assert name == "hold_region_step"
    assert (params["p_id"], params["p_expect"]) == ("r1", None)
    pending = params["p_pending"]
    assert _is_uuid(pending.pop("id"))
    assert pending == {"kind": "question", "country": "GB", "proposal": "US", "basis": "text",
                       "evidence": evidence}


def test_hold_review_holds_the_record_lines_as_entries() -> None:
    row, result = _row(), _step()
    fake = FakeSupabase()
    prepared = region_worker.prepared_adjustment(row["ingredient_lines"], "GB", "US", result.table_version,
                                                 result.adjustments)

    region_worker.hold_review(fake, row, prepared, country="GB", source_country="US",
                              table_version=result.table_version, expect="h1")

    ((name, params),) = fake.rpcs
    assert name == "hold_region_step"
    assert (params["p_id"], params["p_expect"]) == ("r1", "h1")
    pending = params["p_pending"]
    assert _is_uuid(pending["id"])
    assert "at" not in pending
    assert pending["kind"] == "review"
    assert (pending["country"], pending["source_country"]) == ("GB", "US")
    assert pending["table_version"] == result.table_version
    assert pending["entries"] == prepared[1]["lines"]
    assert len(pending["entries"]) == 2


def test_hold_failed_holds_an_error() -> None:
    fake = FakeSupabase()

    region_worker.hold_failed(fake, _row(), "h1")

    ((name, params),) = fake.rpcs
    assert (name, params["p_id"], params["p_expect"]) == ("hold_region_step", "r1", "h1")
    assert {k: v for k, v in params["p_pending"].items() if k != "id"} == {
        "kind": "failed", "country": "GB", "reason": "error"}


# --- a run's exits ---------------------------------------------------------------------------------------------

def _pending(fake: FakeSupabase, at: int = -1) -> Dict[str, Any]:
    name, params = fake.rpcs[at]
    assert name == "hold_region_step"
    return params["p_pending"]


def test_exit_text_change_holds_a_review() -> None:
    fake = FakeSupabase()

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "held"

    assert [name for name, _ in fake.rpcs] == ["hold_region_step"]
    assert fake.rpcs[0][1]["p_expect"] == "h1"
    pending = _pending(fake)
    assert (pending["kind"], pending["country"], pending["source_country"]) == ("review", "GB", "US")


def test_exit_notes_only_writes() -> None:
    fake = FakeSupabase()

    assert region_worker.cook_set_exit(fake, _row(), _noted(_step()), None) == "written"

    ((name, params),) = fake.rpcs
    assert name == "adjust_recipe"
    assert params["p_lines"] is None
    assert len(params["p_record"]["lines"]) == 1
    assert params["p_expect"] is None


def test_exit_a_change_with_no_line_index_writes() -> None:
    result = _step()
    entry = result.adjustments[0]
    loose = entry.model_copy(update={"was": entry.was.model_copy(update={"line_index": None})})
    fake = FakeSupabase()

    exit_ = region_worker.cook_set_exit(
        fake, _row(), RegionResult(source=result.source, adjustments=(loose,), table_version=TABLE.version,
                                   decided=True), "h1")

    assert exit_ == "written"
    ((name, params),) = fake.rpcs
    assert name == "adjust_recipe"
    assert (params["p_lines"], params["p_record"]["lines"], params["p_expect"]) == (None, [], "h1")


UNSUPPORTED = RegionResult(source=SourceCountry(None, "unknown"), adjustments=(), table_version=TABLE.version,
                           decided=False)


def test_exit_unsupported_holds_failed_where_it_holds() -> None:
    fake = FakeSupabase()

    assert region_worker.cook_set_exit(fake, _row(), UNSUPPORTED, "h1") == "unsupported"

    ((_, params),) = fake.rpcs
    assert params["p_expect"] == "h1"
    assert {k: v for k, v in _pending(fake).items() if k != "id"} == {
        "kind": "failed", "country": "GB", "reason": "unsupported"}


def test_exit_unsupported_on_a_first_run_holds_nothing() -> None:
    fake = FakeSupabase()

    assert region_worker.cook_set_exit(fake, _row(), UNSUPPORTED, None) == "unsupported"

    assert fake.rpcs == []


@pytest.mark.parametrize("holding", ["h1", None])
def test_exit_mismatch_holds_failed_error(holding: Optional[str]) -> None:
    fake = FakeSupabase()

    assert region_worker.cook_set_exit(fake, _row(ingredient_lines=MISMATCHED), _step(), holding) == "mismatch"

    if holding is None:
        assert fake.rpcs == []
        return
    ((_, params),) = fake.rpcs
    assert params["p_expect"] == "h1"
    assert (_pending(fake)["kind"], _pending(fake)["reason"]) == ("failed", "error")


@pytest.mark.parametrize("answer", ["changed", "adjusted", "not_found", "unconfirmed"])
@pytest.mark.parametrize("case", ["unsupported", "mismatch"])
def test_exit_a_refused_failed_hold_clears_what_it_holds(case: str, answer: str) -> None:
    fake = FakeSupabase(answers={"hold_region_step": answer})
    row, result = (_row(), UNSUPPORTED) if case == "unsupported" else (_row(ingredient_lines=MISMATCHED), _step())

    assert region_worker.cook_set_exit(fake, row, result, "h1") == answer

    assert [name for name, _ in fake.rpcs] == ["hold_region_step", "clear_region_pending"]
    assert _pending(fake, 0)["kind"] == "failed"
    assert fake.rpcs[1] == ("clear_region_pending", {"p_id": "r1", "p_expect": "h1"})


@pytest.mark.parametrize("case", ["unsupported", "mismatch"])
def test_exit_a_failed_hold_answering_pending_leaves_the_value(case: str) -> None:
    fake = FakeSupabase(answers={"hold_region_step": "pending"})
    row, result = (_row(), UNSUPPORTED) if case == "unsupported" else (_row(ingredient_lines=MISMATCHED), _step())

    assert region_worker.cook_set_exit(fake, row, result, "h1") == case

    assert [name for name, _ in fake.rpcs] == ["hold_region_step"]


def test_exit_unconfirmed_holds_a_fresh_question() -> None:
    # The re-read finds the country the cook has now, and the source country the recipe has now.
    fake = FakeSupabase(_row(country="FR", source_region="DE"),
                        answers={"hold_region_step": _in_turn("unconfirmed", "held")})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "asked"

    assert [name for name, _ in fake.rpcs] == ["hold_region_step", "region_step_input", "hold_region_step"]
    assert fake.rpcs[1][1] == {"p_caller": "u1", "p_id": "r1"}
    assert fake.rpcs[2][1]["p_expect"] == "h1"
    question = _pending(fake)
    assert _is_uuid(question.pop("id"))
    assert question == {"kind": "question", "country": "FR", "proposal": "DE", "basis": "stated",
                        "evidence": None}


def test_exit_unconfirmed_whose_question_is_refused_passes_the_answer() -> None:
    fake = FakeSupabase(_row(country="FR"), answers={"adjust_recipe": "unconfirmed", "hold_region_step": "pending"})

    assert region_worker.cook_set_exit(fake, _row(), _noted(_step()), None) == "pending"

    assert [name for name, _ in fake.rpcs] == ["adjust_recipe", "region_step_input", "hold_region_step"]


def test_exit_unconfirmed_with_no_country_holds_nothing() -> None:
    fake = FakeSupabase(_row(country=None), answers={"hold_region_step": "unconfirmed"})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "no_country"

    assert [name for name, _ in fake.rpcs] == ["hold_region_step", "region_step_input"]


def test_exit_unconfirmed_with_no_row_is_not_found() -> None:
    fake = FakeSupabase(answers={"hold_region_step": "unconfirmed"})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "not_found"

    assert [name for name, _ in fake.rpcs] == ["hold_region_step", "region_step_input", "clear_region_pending"]
    assert fake.rpcs[-1][1] == {"p_id": "r1", "p_expect": "h1"}


@pytest.mark.parametrize("answer", ["changed", "adjusted", "not_found"])
def test_exit_refusal_clears_what_it_holds(answer: str) -> None:
    fake = FakeSupabase(answers={"hold_region_step": answer})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == answer

    assert fake.rpcs[1:] == [("clear_region_pending", {"p_id": "r1", "p_expect": "h1"})]
    first_run = FakeSupabase(answers={"adjust_recipe": answer})
    assert region_worker.cook_set_exit(first_run, _row(), _noted(_step()), None) == answer
    assert [name for name, _ in first_run.rpcs] == ["adjust_recipe"]


def test_exit_a_refused_fresh_question_clears_what_it_holds() -> None:
    fake = FakeSupabase(_row(country="FR"), answers={"hold_region_step": _in_turn("unconfirmed", "changed")})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "changed"

    assert fake.rpcs[-1] == ("clear_region_pending", {"p_id": "r1", "p_expect": "h1"})


def test_exit_a_fresh_question_for_another_country_clears_what_it_holds() -> None:
    # The cook's country changed again between the re-read and the hold (owner, 2026-12-31).
    fake = FakeSupabase(_row(country="FR"), answers={"hold_region_step": _in_turn("unconfirmed", "unconfirmed")})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "unconfirmed"

    assert fake.rpcs[-1] == ("clear_region_pending", {"p_id": "r1", "p_expect": "h1"})


def test_exit_pending_does_nothing() -> None:
    fake = FakeSupabase(answers={"hold_region_step": "pending"})

    assert region_worker.cook_set_exit(fake, _row(), _step(), "h1") == "pending"

    assert [name for name, _ in fake.rpcs] == ["hold_region_step"]


@pytest.mark.parametrize("answers", [
    {"hold_region_step": "surprise"},
    {"hold_region_step": "written"},
    {"adjust_recipe": "held"},
    {"hold_region_step": None},
])
def test_exit_an_unknown_answer_raises(answers: Dict[str, Any]) -> None:
    fake = FakeSupabase(_row(), answers=answers)
    result = _noted(_step()) if "adjust_recipe" in answers else _step()

    with pytest.raises(ValueError):
        region_worker.cook_set_exit(fake, _row(), result, "h1")
