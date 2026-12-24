"""RegionWorker: region_step_candidates -> a started run row -> adjust_for_region in shadow -> the row's outcome.

Cayenne's regional ingredients slice 3a. The worker writes only region_step_runs, never a recipe.
"""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

from recipeparser.adapters import region_worker
from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.region_worker import RegionWorker, region_input
from recipeparser.core.region.table import load_table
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
        "language": "en", "source_region": "US", "source_region_from": "stated",
        "country": "GB", "base_language": "en-GB", "uom_system": "UK",
        "translated": False, "original_language": None, "original_title": None,
        "original_ingredient_lines": None, "original_direction_steps": None, "original_notes": None,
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
        if verb == "upsert":
            if self.ops[0][1][0]["recipe_id"] in self.fake.lost:
                return _Result([])
            return _Result([{"id": f"run-{len(self.fake.writes('upsert'))}"}])
        return _Result([{"id": "run-1"}])


class FakeSupabase:
    def __init__(self, *rows: Dict[str, Any], broken: tuple = (), lost: tuple = ()) -> None:
        self.rows = list(rows)
        self.broken = broken
        self.lost = lost
        self.queries: List[_Query] = []
        self.rpcs: List[Any] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)

    def rpc(self, name: str, params: Dict[str, Any]) -> Any:
        self.rpcs.append((name, params))
        rows = self.rows
        return type("Rpc", (), {"execute": lambda _self: _Result(rows)})()

    def writes(self, verb: str) -> List[_Query]:
        return [q for q in self.queries if q.ops and q.ops[0][0] == verb]


@pytest.fixture(autouse=True)
def _straight_through(monkeypatch: pytest.MonkeyPatch) -> None:
    from recipeparser.adapters import heavy_slot

    monkeypatch.setattr(heavy_slot, "run_holding_slot", lambda body, idle: body())
    monkeypatch.setattr(region_worker, "utc_timestamp", lambda: FINISHED)


def _worker(fake: FakeSupabase, client: Any) -> RegionWorker:
    return RegionWorker(fake, client, table=TABLE)


def _update(fake: FakeSupabase, run_id: str = "run-1") -> Dict[str, Any]:
    (query,) = fake.writes("update")
    (_, (payload,), _), *filters = query.ops
    assert query.table == "region_step_runs"
    assert [(name, args) for name, args, _ in filters] == [("eq", ("id", run_id))]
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
    assert (inp.source_region, inp.source_region_from) == ("US", "stated")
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
    assert fake.rpcs == [("region_step_candidates", {"p_limit": 5})]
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

    assert fake.rpcs == [("region_step_candidates", {"p_limit": 5})]
