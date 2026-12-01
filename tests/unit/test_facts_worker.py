"""FactsWorker: claim_due_facts -> ask_lines -> guarded write-back (Cayenne's measure facts design, *A facts queue*)."""

from __future__ import annotations

import copy
import datetime
import json
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

from recipeparser import usage
from recipeparser.adapters import facts_worker
from recipeparser.adapters.facts_worker import FactsWorker
from recipeparser.core import stored_facts
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import MEASURE_FIELDS

CLAIM = "2026-12-01T10:00:00.123456+00:00"
NEWER = "2026-12-01T10:06:00.654321+00:00"
REFUSED = "Failing row contains (1 cup secret sauce)"  # as Postgres words it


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
        if self.table.startswith("rpc:"):
            name = self.table[4:]
            if name in self.fake.broken:
                raise RuntimeError(f"{name} is down")
            return _Result(self.fake.claimed if name == "claim_due_facts" else None)
        if self.table in self.fake.broken:
            raise RuntimeError(REFUSED)
        # A real row: an update matches only when every filter does.
        (_, (payload,), _), *filters = self.ops
        matched = []
        for row in self.fake.table_rows:
            if all(row.get(args[0]) == args[1] for _, args, _ in filters):
                row.update(copy.deepcopy(payload))
                matched.append({"id": row["id"]})
        return _Result(matched)


class FakeSupabase:
    def __init__(self, *rows: Dict[str, Any], broken: Tuple[str, ...] = ()) -> None:
        self.claimed = copy.deepcopy(list(rows))
        self.table_rows = [{**copy.deepcopy(r), "facts_due": True} for r in rows]
        self.broken = broken
        self.queries: List[_Query] = []
        self.rpcs: List[Any] = []

    def table(self, name: str) -> _Query:
        return _Query(self, name)

    def rpc(self, name: str, params: Dict[str, Any]) -> _Query:
        self.rpcs.append((name, params))
        return _Query(self, f"rpc:{name}")


def _line(text: str = "1 cup flour", amount: Any = 1.0, unit: Any = "cup", **over: Any) -> Dict[str, Any]:
    return {"id": "ing_01", "kind": "ingredient", "amount": amount, "unit": unit, "name": "n",
            "fallback_string": text, "converted_amount": None, "converted_unit": None,
            "is_ai_converted": False, **dict.fromkeys(MEASURE_FIELDS), **over}


def _row(*lines: Dict[str, Any], rid: str = "r1", **over: Any) -> Dict[str, Any]:
    return {"id": rid, "user_id": "u1", "title": "Cake", "structured_ingredients": list(lines) or [_line()],
            "body_rev": 4, "derived_rev": 4, "facts_claimed_at": CLAIM, **over}


ANSWER: Dict[str, object] = {"food": "flour", "form": None, "also_each": None, "g_per_ml": 0.53, "g_each": None}


def _answers(lines: Any, client: Any) -> Dict[int, Dict[str, object]]:
    return {line.index: dict(ANSWER) for line in lines}


def _worker(fake: FakeSupabase, ask: Any = _answers, **kwargs: Any) -> FactsWorker:
    return FactsWorker(fake, MagicMock(), ask_fn=ask, **{"clock": lambda: 0.0, **kwargs})


def _updates(fake: FakeSupabase) -> List[Any]:
    return [q.ops for q in fake.queries if q.table == "recipes"]


def _failed(fake: FakeSupabase) -> List[Any]:
    return [params for name, params in fake.rpcs if name == "facts_failed"]


def _filters(ops: Any) -> Dict[str, Any]:
    assert all(name == "eq" for name, _, _ in ops[1:])
    return {args[0]: args[1] for _, args, _ in ops[1:]}


GUARD = {"id": "r1", "body_rev": 4, "derived_rev": 4, "facts_due": True, "facts_claimed_at": CLAIM}


# ---------------------------------------------------------------------------
# The claim and the write
# ---------------------------------------------------------------------------


def test_claims_asks_and_writes_behind_the_whole_guard() -> None:
    fake = FakeSupabase(_row())
    assert _worker(fake).run_once() is True
    assert fake.rpcs == [("claim_due_facts", {"p_limit": 5})]
    (ops,) = _updates(fake)
    filled = _line(measure_food="flour", g_per_ml=0.53)
    payload = {"structured_ingredients": [filled], "facts_due": False, "facts_claimed_at": None}
    assert ops[0] == ("update", (payload,), {})
    assert _filters(ops) == GUARD


def test_the_lines_are_written_as_a_list_not_as_text() -> None:
    fake = FakeSupabase(_row())
    _worker(fake).run_once()
    assert isinstance(fake.table_rows[0]["structured_ingredients"], list)


def test_an_empty_queue_is_idle() -> None:
    fake, ask = FakeSupabase(), MagicMock()
    assert _worker(fake, ask, batch=3).run_once() is False
    assert fake.rpcs == [("claim_due_facts", {"p_limit": 3})]
    ask.assert_not_called()


def test_the_loop_keeps_its_pause() -> None:
    assert FactsWorker.keeps_loop_busy is False


def test_only_due_lines_are_asked_and_only_their_null_fields_written() -> None:
    lines = [
        _line("For the cake:", None, None, kind="heading"),
        _line("Salt", None, None, odd={"kept": [1]}),
        _line("2 cups flour", 2.0, measure_food="white flour"),
        _line("1 cup flour", g_per_ml=0.6, odd="kept", is_ai_converted=True, converted_amount=120, converted_unit="g"),
        {"id": "x", "kind": "ingredient", "amount": "3", "unit": "cup", "name": "n", "fallback_string": "3 cups flour"},
    ]
    before = copy.deepcopy(lines)
    asked: List[Any] = []

    def ask(stored: Any, client: Any) -> Any:
        asked.extend(stored)
        return _answers(stored, client)

    fake = FakeSupabase(_row(*lines))
    assert _worker(fake, ask).run_once() is True
    assert asked == [stored_facts.StoredLine(3, "1 cup flour", "cup", 1.0),
                     stored_facts.StoredLine(4, "3 cups flour", "cup", 3.0)]
    written = fake.table_rows[0]["structured_ingredients"]
    assert written[:3] == before[:3]
    assert written[3] == {**before[3], "measure_food": "flour"}
    assert written[4] == {**before[4], "measure_food": "flour", "g_per_ml": 0.53}


def test_the_lines_own_words_give_the_second_measure() -> None:
    fake = FakeSupabase(_row(_line("2 large flour sacks (500 g each)", 2.0, None)))
    _worker(fake).run_once()
    (line,) = fake.table_rows[0]["structured_ingredients"]
    assert (line["also_amount"], line["also_unit"], line["also_each"]) == (500, "g", "each")
    assert line["g_per_ml"] is None  # a density on a count line is dropped


def test_the_writers_pair_gives_the_second_measure_and_the_ais_does_not() -> None:
    pair = {"converted_amount": 200, "converted_unit": "g"}
    fake = FakeSupabase(_row(_line("1 cup/200 g flour", **pair),
                             _line("1 cup/200 g flour", **pair, is_ai_converted=True)))
    _worker(fake).run_once()
    written = fake.table_rows[0]["structured_ingredients"]
    assert [(x["also_amount"], x["also_unit"]) for x in written] == [(200, "g"), (None, None)]


def test_a_row_with_a_line_still_due_is_held_for_a_day_by_the_same_write() -> None:
    fake = FakeSupabase(_row(_line(), _line("1 cup honey")))
    before = datetime.datetime.now(datetime.timezone.utc)
    assert _worker(fake, lambda lines, client: {0: dict(ANSWER)}).run_once() is True
    after = datetime.datetime.now(datetime.timezone.utc)
    (ops,) = _updates(fake)
    payload = ops[0][1][0]
    assert payload["facts_due"] is True
    assert [x["measure_food"] for x in payload["structured_ingredients"]] == ["flour", None]
    held = datetime.datetime.fromisoformat(payload["facts_claimed_at"])
    ahead = datetime.timedelta(days=1) - datetime.timedelta(minutes=5)
    assert before + ahead <= held <= after + ahead
    assert payload["facts_claimed_at"].endswith("+00:00")
    assert _failed(fake) == []


def test_an_answer_that_does_not_name_the_food_leaves_its_line_due() -> None:
    fake = FakeSupabase(_row())
    _worker(fake, lambda lines, client: {0: {"form": None, "g_per_ml": 0.53}}).run_once()
    row = fake.table_rows[0]
    assert row["facts_due"] is True and row["structured_ingredients"][0]["g_per_ml"] == 0.53


def test_no_answer_at_all_writes_the_lines_as_read_and_holds_the_row() -> None:
    fake = FakeSupabase(_row())
    _worker(fake, lambda lines, client: {}).run_once()
    row = fake.table_rows[0]
    assert row["structured_ingredients"] == [_line()] and row["facts_due"] is True
    assert row["facts_claimed_at"] not in (None, CLAIM)
    assert _failed(fake) == []


def test_nothing_due_clears_the_flag_behind_the_guard_with_no_call() -> None:
    fake, ask = FakeSupabase(_row(_line(measure_food="flour"))), MagicMock()
    assert _worker(fake, ask).run_once() is True
    ask.assert_not_called()
    (ops,) = _updates(fake)
    assert ops[0][1][0] == {"facts_due": False, "facts_claimed_at": None}
    assert _filters(ops) == GUARD


# ---------------------------------------------------------------------------
# A row that is no longer this claim's
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "moved",
    [
        {"body_rev": 5},  # an edit
        {"derived_rev": 5},  # a regeneration
        {"facts_due": False, "facts_claimed_at": None},  # a regeneration or the backfill filled it
        {"facts_claimed_at": NEWER},  # a newer claim
        {"facts_due": False},
    ],
)
@pytest.mark.parametrize("due", [True, False])
def test_a_lost_guard_writes_releases_and_fails_nothing(moved: Dict[str, Any], due: bool) -> None:
    fake = FakeSupabase(_row() if due else _row(_line(measure_food="flour")))
    fake.table_rows[0].update(moved)
    now = copy.deepcopy(fake.table_rows)
    assert _worker(fake).run_once() is False
    assert fake.table_rows == now
    assert len(_updates(fake)) == 1 and _failed(fake) == []


def test_one_lost_row_does_not_make_a_poll_that_wrote_idle() -> None:
    fake = FakeSupabase(_row(rid="a"), _row(rid="b"))
    fake.table_rows[0]["body_rev"] = 9
    assert _worker(fake).run_once() is True
    assert fake.table_rows[1]["facts_due"] is False


@pytest.mark.parametrize(("age", "wrote"), [(239.0, True), (240.0, False)])
def test_a_claim_near_the_end_of_its_lease_is_lost_before_the_write(age: float, wrote: bool) -> None:
    assert facts_worker.CLAIM_LEASE_SECONDS - facts_worker.CLAIM_MARGIN_SECONDS == 240.0
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] = age
        return _answers(lines, client)

    fake = FakeSupabase(_row())
    assert _worker(fake, ask, clock=lambda: now[0]).run_once() is wrote
    assert len(_updates(fake)) == (1 if wrote else 0)
    assert _failed(fake) == []


def test_a_row_whose_claim_is_already_lost_is_not_asked() -> None:
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] += 240.0
        return _answers(lines, client)

    spy = MagicMock(side_effect=ask)
    fake = FakeSupabase(_row(rid="a"), _row(rid="b"))
    assert _worker(fake, spy, clock=lambda: now[0]).run_once() is False
    assert spy.call_count == 1
    assert _updates(fake) == [] and _failed(fake) == []


def test_the_lease_is_measured_from_before_the_claim_is_asked_for() -> None:
    now = [0.0]
    fake, ask = FakeSupabase(_row()), MagicMock()
    rpc = fake.rpc

    def slow(name: str, params: Dict[str, Any]) -> _Query:
        now[0] = 240.0
        return rpc(name, params)

    fake.rpc = slow  # type: ignore[method-assign]
    assert _worker(fake, ask, clock=lambda: now[0]).run_once() is False
    ask.assert_not_called()


# ---------------------------------------------------------------------------
# The owner: the pause and the usage
# ---------------------------------------------------------------------------


def test_a_paused_owners_claim_is_left_to_lapse() -> None:
    fake, ask = FakeSupabase(_row()), MagicMock()
    assert _worker(fake, ask, ai_allowed=lambda _u: False).run_once() is False
    ask.assert_not_called()
    assert _updates(fake) == [] and _failed(fake) == []


def test_one_paused_owner_does_not_hold_the_others() -> None:
    fake = FakeSupabase(_row(rid="a", user_id="paused"), _row(rid="b", user_id="other"))
    assert _worker(fake, ai_allowed=lambda u: u == "other").run_once() is True
    assert [r["facts_due"] for r in fake.table_rows] == [True, False]


def test_calls_are_attributed_to_the_rows_owner() -> None:
    seen: List[Any] = []

    def ask(lines: Any, client: Any) -> Any:
        ctx = usage.ai_context.get()
        assert ctx is not None
        seen.append((ctx.user_id, ctx.action))
        usage.record("Measures", "m", None)
        return _answers(lines, client)

    ledger = MagicMock()
    _worker(FakeSupabase(_row(user_id="u9")), ask, usage_client=lambda: ledger).run_once()
    assert seen == [("u9", "facts")]
    (inserted,) = ledger.table.return_value.insert.call_args.args
    assert [(r["user_id"], r["action"]) for r in inserted] == [("u9", "facts")]
    assert usage.ai_context.get() is None


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stop", [DailyQuotaExhaustedError(3600), JobCancelledError("cancelled")])
def test_quota_and_cancel_release_their_own_claim_and_go_on_up(stop: Exception) -> None:
    fake = FakeSupabase(_row())
    with pytest.raises(type(stop)):
        _worker(fake, MagicMock(side_effect=stop)).run_once()
    (ops,) = _updates(fake)
    assert ops[0][1][0] == {"facts_claimed_at": None}
    assert _filters(ops) == {"id": "r1", "facts_claimed_at": CLAIM}
    assert fake.table_rows[0]["facts_claimed_at"] is None and fake.table_rows[0]["facts_due"] is True
    assert _failed(fake) == []


def test_a_newer_claim_is_not_released() -> None:
    fake = FakeSupabase(_row())
    fake.table_rows[0]["facts_claimed_at"] = NEWER
    with pytest.raises(DailyQuotaExhaustedError):
        _worker(fake, MagicMock(side_effect=DailyQuotaExhaustedError(3600))).run_once()
    assert fake.table_rows[0]["facts_claimed_at"] == NEWER


def test_a_claim_whose_lease_may_have_gone_is_left_to_it() -> None:
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] = 240.0
        raise DailyQuotaExhaustedError(3600)

    fake = FakeSupabase(_row())
    with pytest.raises(DailyQuotaExhaustedError):
        _worker(fake, ask, clock=lambda: now[0]).run_once()
    assert _updates(fake) == []


def test_a_failed_release_does_not_hide_the_quota() -> None:
    fake = FakeSupabase(_row(), broken=("recipes",))
    with pytest.raises(DailyQuotaExhaustedError):
        _worker(fake, MagicMock(side_effect=DailyQuotaExhaustedError(3600))).run_once()


def test_any_other_failure_is_recorded_with_the_claims_own_value_and_the_batch_goes_on() -> None:
    fake = FakeSupabase(_row(rid="a"), _row(rid="b", facts_claimed_at=NEWER))
    ask = MagicMock(side_effect=[RuntimeError("boom"), {0: dict(ANSWER)}])
    assert _worker(fake, ask).run_once() is True
    assert _failed(fake) == [{"p_id": "a", "p_claimed_at": CLAIM}]
    assert [r["facts_due"] for r in fake.table_rows] == [True, False]
    assert len(_updates(fake)) == 1  # nothing released


def test_a_failed_write_is_recorded() -> None:
    fake = FakeSupabase(_row(), broken=("recipes",))
    assert _worker(fake).run_once() is False
    assert _failed(fake) == [{"p_id": "r1", "p_claimed_at": CLAIM}]


def test_a_failure_that_cannot_be_recorded_does_not_escape() -> None:
    fake = FakeSupabase(_row(), broken=("facts_failed",))
    assert _worker(fake, MagicMock(side_effect=RuntimeError("boom"))).run_once() is False
    assert len(_failed(fake)) == 1


@pytest.mark.parametrize("column", [json.dumps([_line()]), None, {"0": _line()}, [json.dumps(_line())]])
def test_a_column_that_is_not_a_list_of_lines_is_a_failure(column: Any) -> None:
    # A double-encoded jsonb column arrives as text (EmbedWorker's case): never guessed at, never written.
    fake, ask = FakeSupabase(_row(structured_ingredients=column)), MagicMock()
    assert _worker(fake, ask).run_once() is False
    ask.assert_not_called()
    assert _updates(fake) == [] and _failed(fake) == [{"p_id": "r1", "p_claimed_at": CLAIM}]


def test_a_malformed_row_does_not_abandon_the_batch() -> None:
    bad = _row(rid="a")
    del bad["body_rev"]
    fake = FakeSupabase(bad, _row(rid="b"))
    assert _worker(fake).run_once() is True
    assert _failed(fake) == [{"p_id": "a", "p_claimed_at": CLAIM}]


def test_the_log_holds_no_recipe_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    secret = _line("1 cup secret sauce", kind="no such kind")
    _worker(FakeSupabase(_row(secret, rid="r7"))).run_once()
    _worker(FakeSupabase(_row(_line("1 cup secret sauce"), rid="r8"), broken=("recipes",))).run_once()
    _worker(FakeSupabase(_row(structured_ingredients='["secret"]', title="secret")), MagicMock()).run_once()
    _worker(FakeSupabase(_row(_line("1 cup secret sauce"))), lambda lines, client: {}).run_once()
    assert "r7" in caplog.text and "ValidationError" in caplog.text
    assert "secret" not in caplog.text


# ---------------------------------------------------------------------------
# What a recipe costs
# ---------------------------------------------------------------------------

LONG = [f"{n} cups flour{n}" for n in range(1, 46)]


def _model(food: Optional[str]) -> Any:
    """A client that answers each call with a row for every line it was sent, or with no row."""
    sent: List[int] = []

    def generate(**kwargs: Any) -> Any:
        texts = [t for t in LONG if repr(t) in kwargs["contents"]]
        sent.append(len(texts))
        rows = [{"fallback_string": t, "measure_food": food, "g_per_ml": 0.53} for t in texts] if food else []
        return SimpleNamespace(text=json.dumps({"structured_ingredients": rows}), usage_metadata=None, candidates=[])

    return SimpleNamespace(models=SimpleNamespace(generate_content=generate), sent=sent)


def _long_recipe() -> FakeSupabase:
    return FakeSupabase(_row(*[_line(text, float(n)) for n, text in enumerate(LONG, 1)]))


def test_a_recipe_of_45_lines_is_three_calls() -> None:
    fake, client = _long_recipe(), _model("cups")
    assert FactsWorker(fake, client).run_once() is True
    assert client.sent == [15, 15, 15]
    assert fake.table_rows[0]["facts_due"] is False


def test_a_batch_with_no_row_is_asked_once_more_and_no_more() -> None:
    fake, client = _long_recipe(), _model(None)
    assert FactsWorker(fake, client).run_once() is True
    assert client.sent == [15] * 6
    assert fake.table_rows[0]["facts_due"] is True and fake.table_rows[0]["facts_claimed_at"] > CLAIM
