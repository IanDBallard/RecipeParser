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
from google.genai import errors as genai_errors

from recipeparser import gemini, usage
from recipeparser.adapters import facts_worker
from recipeparser.adapters.facts_worker import FactsWorker
from recipeparser.core import stored_facts
from recipeparser.core.convention import Convention
from recipeparser.core.regen import build_update
from recipeparser.exceptions import AiPaymentRequiredError, DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import MEASURE_FIELDS, CayenneRefinement, RecipeExtraction, StructuredIngredient

CLAIM = "2026-12-01T10:00:00.123456+00:00"
EN = Convention("en", None)
NEWER = "2026-12-01T10:06:00.654321+00:00"
HELD = "a day ahead"
REFUSED = "Failing row contains (1 cup secret sauce)"  # as Postgres words it


class _Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Query:
    def __init__(self, fake: "FakeSupabase", table: str, params: Optional[Dict[str, Any]] = None) -> None:
        self.fake, self.table, self.params = fake, table, params or {}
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
            return _Result(getattr(self.fake, name)(**self.params))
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
        return _Query(self, f"rpc:{name}", params)

    def claim_due_facts(self, p_limit: int) -> Any:
        return self.claimed

    def facts_failed(self, p_id: str, p_claimed_at: Any) -> None:
        for row in self.table_rows:
            if row["id"] == p_id and row["facts_claimed_at"] == p_claimed_at:
                row["facts_claimed_at"] = HELD


def _line(text: str = "1 cup flour", amount: Any = 1.0, unit: Any = "cup", **over: Any) -> Dict[str, Any]:
    return {"id": "ing_01", "kind": "ingredient", "amount": amount, "unit": unit, "name": "n",
            "fallback_string": text, **dict.fromkeys(MEASURE_FIELDS), **over}


def _row(*lines: Dict[str, Any], rid: str = "r1", **over: Any) -> Dict[str, Any]:
    return {"id": rid, "user_id": "u1", "title": "Cake", "structured_ingredients": list(lines) or [_line()],
            "body_rev": 4, "derived_rev": 4, "facts_claimed_at": CLAIM, "language": "en", "region": None, **over}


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
    assert fake.rpcs == [("claim_due_facts", {"p_limit": 1})]  # no row waits in another's lease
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
        _line("1 cup flour", g_per_ml=0.6, odd="kept"),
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


def test_the_replys_state_is_written_into_a_due_line_with_none() -> None:
    def ask(lines: Any, client: Any) -> Dict[int, Dict[str, object]]:
        return {line.index: {**ANSWER, "food": "milk", "g_per_ml": 1.03, "state": "liquid"} for line in lines}

    fake = FakeSupabase(_row(_line("1 cup milk", state=None)))
    assert _worker(fake, ask).run_once() is True
    (written,) = fake.table_rows[0]["structured_ingredients"]
    assert (written["state"], written["measure_food"], written["g_per_ml"]) == ("liquid", "milk", 1.03)


def test_no_second_measure_is_added_whatever_the_words_give() -> None:
    """Code settled it before the line was stored (REFINE, or the archive reader), and may have dropped it."""
    fake = FakeSupabase(_row(
        _line("2 large flour sacks (500 g each)", 2.0, None),
        _line("1 onion, plus 1 extra (300 g)", 2.0, None),
        _line("1 cup/200 g flour"),
    ))
    _worker(fake, lambda lines, client: {x.index: {**ANSWER, "also_each": "total"} for x in lines}).run_once()
    written = fake.table_rows[0]["structured_ingredients"]
    assert [(x["also_amount"], x["also_unit"], x["also_each"]) for x in written] == [(None, None, None)] * 3
    assert written[0]["g_per_ml"] is None  # a density on a count line is dropped


def test_a_stored_second_measures_null_each_or_total_is_filled_and_a_stored_one_kept() -> None:
    also = {"also_amount": 400, "also_unit": "g"}
    fake = FakeSupabase(_row(_line("2 (400 g) cans tomatoes", 2.0, "cans", **also),
                             _line("2 (400 g) cans tomatoes", 2.0, "cans", **also, also_each="total")))
    _worker(fake, lambda lines, client: {x.index: {**ANSWER, "also_each": "each"} for x in lines}).run_once()
    written = fake.table_rows[0]["structured_ingredients"]
    assert [(x["also_amount"], x["also_unit"], x["also_each"]) for x in written] == [(400, "g", "each"),
                                                                                  (400, "g", "total")]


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


NO_FOOD: Dict[str, object] = {"form": None, "g_per_ml": 0.53}


def test_an_answer_that_does_not_name_the_food_is_still_an_answer() -> None:
    """Its line has been asked and has no food, which is stored as none: the recipe does not wait for ever."""
    fake = FakeSupabase(_row())
    assert _worker(fake, lambda lines, client: {0: dict(NO_FOOD)}).run_once() is True
    row = fake.table_rows[0]
    assert row["facts_due"] is False and row["facts_claimed_at"] is None
    (line,) = row["structured_ingredients"]
    assert line["g_per_ml"] == 0.53 and line["measure_food"] == ""


def test_a_line_whose_calls_failed_holds_a_recipe_whose_other_line_is_settled() -> None:
    fake, asked = FakeSupabase(_row(_line(), _line("1 cup honey"), _line("1 cup salt"))), []

    def ask(lines: Any, client: Any) -> Dict[int, Dict[str, object]]:
        asked.append([x.index for x in lines])
        return {0: dict(NO_FOOD), 1: {}} if len(asked) == 1 else {}

    _worker(fake, ask).run_once()
    row = fake.table_rows[0]
    assert row["facts_due"] is True and row["facts_claimed_at"] not in (None, CLAIM)
    fake.claimed = copy.deepcopy(fake.table_rows)  # a day on
    _worker(fake, ask).run_once()
    assert asked == [[0, 1, 2], [2]]  # the settled lines are not paid for again


def test_a_line_given_up_is_stored_settled_with_no_facts(caplog: pytest.LogCaptureFixture) -> None:
    fake = FakeSupabase(_row(_line("1 cup secret sauce"), _line(), _line("1 cup salt")))
    with caplog.at_level("INFO"):
        assert _worker(fake, lambda lines, client: {0: {}, 1: dict(ANSWER), 2: {}}).run_once() is True
    row = fake.table_rows[0]
    assert row["facts_due"] is False and row["facts_claimed_at"] is None
    assert row["structured_ingredients"][0] == _line("1 cup secret sauce", measure_food="")
    (ops,) = _updates(fake)
    assert _filters(ops) == GUARD and _failed(fake) == []
    said = [r.getMessage() for r in caplog.records if r.name == "recipeparser.adapters.facts_worker"]
    assert said[-1] == "facts: r1: 3 lines due, 1 answered, 2 given up, 0 still due."
    assert "secret" not in caplog.text


@pytest.mark.parametrize("text", ["1 cup flour " + "x" * 1_000_000, "1 cup flour" + " " * 1_000_000, " "],
                         ids=["words", "spaces", "blank"])
def test_a_line_no_answer_can_settle_is_never_asked_and_holds_nothing(text: str) -> None:
    alone, client = FakeSupabase(_row(_line(text))), _model("flour1")
    assert FactsWorker(alone, client).run_once() is True
    assert client.prompts == []
    assert alone.table_rows[0]["facts_due"] is False and alone.table_rows[0]["facts_claimed_at"] is None
    assert alone.table_rows[0]["structured_ingredients"] == [_line(text)]
    fake = FakeSupabase(_row(_line(text), _line(LONG[0])))
    assert FactsWorker(fake, client).run_once() is True
    (prompt,) = client.prompts
    only = RecipeExtraction(name="Pantry", ingredients=[LONG[0]], directions=["Put everything away."])
    assert prompt == gemini.build_refine_prompt(only, None, measures=True)
    row = fake.table_rows[0]
    assert row["facts_due"] is False and row["structured_ingredients"][0] == _line(text)
    assert row["structured_ingredients"][1]["measure_food"] == "flour1"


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
        {"facts_due": False, "facts_claimed_at": None},  # a regeneration filled it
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


def _regenerated(text: str, rev: int, amount: Optional[float] = 1.0) -> Dict[str, Any]:
    """What RegenWorker's own update writes of a recipe whose one line is now this."""
    line = StructuredIngredient(id="ing_01", kind="ingredient", name="n", amount=amount, unit="cup" if amount else None,
                                fallback_string=text)
    ref = CayenneRefinement(title="t", base_servings=None, structured_ingredients=[line], tokenized_directions=[])
    return build_update(ref, [0.1], read_rev=rev, conv=EN)


def test_a_regeneration_while_the_calls_run_is_not_overwritten_and_is_asked_afterwards() -> None:
    fake, asked = FakeSupabase(_row()), []

    def ask(lines: Any, client: Any) -> Any:
        asked.append([x.line for x in lines])
        if len(asked) == 1:  # the cook's edit, and the regeneration that follows it
            fake.table_rows[0].update(body_rev=5)
            fake.table_rows[0].update(copy.deepcopy(_regenerated("1 cup rye flour", 5)))
        return _answers(lines, client)

    assert _worker(fake, ask).run_once() is False
    row = fake.table_rows[0]
    assert [x["fallback_string"] for x in row["structured_ingredients"]] == ["1 cup rye flour"]
    assert row["structured_ingredients"][0]["measure_food"] is None
    assert row["facts_due"] is True and row["facts_claimed_at"] is None  # the claim is void, and it waits
    assert _failed(fake) == []

    row["facts_claimed_at"] = NEWER  # the next poll's claim
    fake.claimed = copy.deepcopy(fake.table_rows)
    assert _worker(fake, ask).run_once() is True
    assert asked == [["1 cup flour"], ["1 cup rye flour"]]
    assert row["structured_ingredients"][0]["measure_food"] == "flour"
    assert row["facts_due"] is False and row["facts_claimed_at"] is None


@pytest.mark.parametrize("also_moved", ["derived_rev", "facts_claimed_at"])
def test_either_half_of_a_regenerations_mark_alone_stops_the_write(also_moved: str) -> None:
    """A regeneration of the same body (a cook's Retry) moves no body_rev: each other mark must hold by itself."""
    fake = FakeSupabase(_row())
    regenerated = _regenerated("1 cup rye flour", 5)
    fake.table_rows[0][also_moved] = regenerated[also_moved]
    assert _worker(fake).run_once() is False
    assert fake.table_rows[0]["structured_ingredients"] == [_line()]


def test_a_regeneration_whose_lines_have_no_amount_is_not_asked() -> None:
    fake = FakeSupabase(_row())
    fake.table_rows[0].update(_regenerated("Flour, for dusting", 4, None))
    assert fake.table_rows[0]["facts_due"] is False and fake.table_rows[0]["facts_claimed_at"] is None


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
    # Its calls were paid for: the row is held for a day, never asked again at the lease's end.
    assert _failed(fake) == ([] if wrote else [{"p_id": "r1", "p_claimed_at": CLAIM}])
    assert wrote or fake.table_rows[0]["facts_claimed_at"] == HELD


def test_a_slow_row_a_newer_worker_has_is_not_held() -> None:
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] = 400.0
        return _answers(lines, client)

    fake = FakeSupabase(_row())
    fake.table_rows[0]["facts_claimed_at"] = NEWER
    assert _worker(fake, ask, clock=lambda: now[0]).run_once() is False
    assert fake.table_rows[0]["facts_claimed_at"] == NEWER


def test_a_row_whose_claim_is_already_old_is_released_and_not_asked() -> None:
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] += 240.0
        return _answers(lines, client)

    spy = MagicMock(side_effect=ask)
    fake = FakeSupabase(_row(rid="a"), _row(rid="b"))
    assert _worker(fake, spy, batch=2, clock=lambda: now[0]).run_once() is False
    assert spy.call_count == 1
    assert _failed(fake) == [{"p_id": "a", "p_claimed_at": CLAIM}]
    (ops,) = _updates(fake)
    assert ops[0][1][0] == {"facts_claimed_at": None}
    assert _filters(ops) == {"id": "b", "facts_claimed_at": CLAIM}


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


@pytest.mark.parametrize(
    "stop", [DailyQuotaExhaustedError(3600), AiPaymentRequiredError(), JobCancelledError("cancelled")]
)
def test_quota_payment_and_cancel_release_their_own_claim_and_go_on_up(stop: Exception) -> None:
    fake = FakeSupabase(_row())
    with pytest.raises(type(stop)):
        _worker(fake, MagicMock(side_effect=stop)).run_once()
    (ops,) = _updates(fake)
    assert ops[0][1][0] == {"facts_claimed_at": None}
    assert _filters(ops) == {"id": "r1", "facts_claimed_at": CLAIM}
    assert fake.table_rows[0]["facts_claimed_at"] is None and fake.table_rows[0]["facts_due"] is True
    assert _failed(fake) == []


def test_a_402_from_gemini_leaves_the_recipe_queued_after_one_call() -> None:
    """Through the real ask: on 2026-12-12 each 402 took a minute of retries, then held its recipe for a day."""
    fake, client = FakeSupabase(_row()), MagicMock()
    client.models.generate_content.side_effect = genai_errors.ClientError(
        402, {"error": {"code": 402, "status": "RESOURCE_EXHAUSTED", "message": "Payment required."}}
    )
    with pytest.raises(AiPaymentRequiredError):
        FactsWorker(fake, client).run_once()
    assert client.models.generate_content.call_count == 1
    assert fake.table_rows[0]["facts_claimed_at"] is None and fake.table_rows[0]["facts_due"] is True
    assert _failed(fake) == []


def test_a_newer_claim_is_not_released() -> None:
    fake = FakeSupabase(_row())
    fake.table_rows[0]["facts_claimed_at"] = NEWER
    with pytest.raises(DailyQuotaExhaustedError):
        _worker(fake, MagicMock(side_effect=DailyQuotaExhaustedError(3600))).run_once()
    assert fake.table_rows[0]["facts_claimed_at"] == NEWER


def test_an_old_claim_is_released_only_while_it_is_still_the_rows() -> None:
    now = [0.0]

    def ask(lines: Any, client: Any) -> Any:
        now[0] = 400.0
        raise DailyQuotaExhaustedError(3600)

    fake = FakeSupabase(_row())
    with pytest.raises(DailyQuotaExhaustedError):
        _worker(fake, ask, clock=lambda: now[0]).run_once()
    assert fake.table_rows[0]["facts_claimed_at"] is None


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
    # An answer with a form and figures no line can hold.
    bad = {**ANSWER, "form": "secret form", "g_per_ml": "secret", "g_each": "secret"}
    _worker(FakeSupabase(_row()), lambda lines, client: {0: bad}).run_once()
    assert "r7" in caplog.text and "ValidationError" in caplog.text
    for dropped in ("form", "g_per_ml", "g_each"):
        assert f"dropped {dropped}" in caplog.text
    assert "secret" not in caplog.text


# ---------------------------------------------------------------------------
# What a recipe costs
# ---------------------------------------------------------------------------

LONG = [f"{n} cups flour{n}" for n in range(1, 46)]


def _model(food: Optional[str]) -> Any:
    """A client that answers each call with a row for every line it was sent, or with no row."""
    sent: List[int] = []
    prompts: List[str] = []

    def generate(**kwargs: Any) -> Any:
        texts = [t for t in LONG if repr(t) in kwargs["contents"]]
        sent.append(len(texts))
        prompts.append(kwargs["contents"])
        rows = [{"fallback_string": t, "measure_food": food, "g_per_ml": 0.53} for t in texts] if food else []
        return SimpleNamespace(text=json.dumps({"structured_ingredients": rows}), usage_metadata=None, candidates=[])

    return SimpleNamespace(models=SimpleNamespace(generate_content=generate), sent=sent, prompts=prompts)


def _long_recipe() -> FakeSupabase:
    return FakeSupabase(_row(*[_line(text, float(n)) for n, text in enumerate(LONG, 1)]))


def test_a_recipe_of_45_lines_is_three_calls() -> None:
    fake, client = _long_recipe(), _model("cups")
    assert FactsWorker(fake, client).run_once() is True
    assert client.sent == [15, 15, 15]
    assert fake.table_rows[0]["facts_due"] is False


def test_a_batch_with_no_row_is_asked_once_more_then_given_up() -> None:
    fake, client = _long_recipe(), _model(None)
    assert FactsWorker(fake, client).run_once() is True
    assert client.sent == [15] * 6
    row = fake.table_rows[0]
    assert row["facts_due"] is False and row["facts_claimed_at"] is None
    assert {x["measure_food"] for x in row["structured_ingredients"]} == {""}
    fake.claimed = copy.deepcopy(fake.table_rows)  # were it claimed again, nothing would be asked
    FactsWorker(fake, client).run_once()
    assert len(client.sent) == 6


def _replies(*replies: Any) -> Any:
    """A client that gives each call the next reply: its text, its rows for the lines sent, or an error."""
    sent: List[int] = []
    left = list(replies)

    def generate(**kwargs: Any) -> Any:
        texts = [t for t in LONG if repr(t) in kwargs["contents"]]
        sent.append(len(texts))
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps({"structured_ingredients": reply})
        return SimpleNamespace(text=text, usage_metadata=None, candidates=[])

    return SimpleNamespace(models=SimpleNamespace(generate_content=generate), sent=sent)


@pytest.mark.parametrize("again", [ValueError("boom"), "", "not json"], ids=["raises", "empty", "unreadable"])
def test_a_re_ask_that_fails_gives_nothing_up_and_holds_the_row(again: Any) -> None:
    fake = FakeSupabase(_row(_line(LONG[0])))
    FactsWorker(fake, _replies([], again)).run_once()
    row = fake.table_rows[0]
    assert row["facts_due"] is True and row["structured_ingredients"] == [_line(LONG[0])]
    assert row["facts_claimed_at"] not in (None, CLAIM)
    assert len(_failed(fake)) == isinstance(again, Exception)


@pytest.mark.parametrize("third", [ValueError("boom"), "not json"], ids=["raises", "unreadable"])
def test_one_batch_is_given_up_and_one_that_fails_keeps_the_row_due(third: Any) -> None:
    fake = _long_recipe()
    FactsWorker(fake, _replies([], [], third, "not json", "not json", "not json")).run_once()
    row = fake.table_rows[0]
    foods = [x["measure_food"] for x in row["structured_ingredients"]]
    assert foods == ["" if n % 3 == 0 else None for n in range(45)]
    assert row["facts_due"] is True and row["facts_claimed_at"] not in (None, CLAIM)
    assert all(_filters(ops) == GUARD for ops in _updates(fake))


def test_a_row_held_after_an_unreadable_reply_is_held_for_a_day() -> None:
    fake = FakeSupabase(_row(_line(LONG[0])))
    FactsWorker(fake, _replies("not json", "not json")).run_once()
    row = fake.table_rows[0]
    assert row["facts_due"] is True
    assert datetime.datetime.fromisoformat(row["facts_claimed_at"]) > datetime.datetime.now(
        datetime.timezone.utc) + datetime.timedelta(hours=23)


# ---------------------------------------------------------------------------
# No paid question is asked again without the day's hold
# ---------------------------------------------------------------------------

HUNDRED = [f"{n} cups flour" for n in range(1, 101)]


class _Asked:
    """Answers each batch after its delay, or raises. Keeps how many lines each call had."""

    def __init__(self, *steps: Any) -> None:
        self.now, self.sizes, self._steps = 0.0, [], list(steps)  # type: ignore[var-annotated]

    def __call__(self, lines: Any, client: Any) -> Any:
        self.sizes.append(len(lines))
        step = self._steps.pop(0)
        if isinstance(step, Exception):
            raise step
        self.now += step
        return _answers(lines, client)


def _hundred(ask: _Asked) -> Tuple[FakeSupabase, FactsWorker]:
    fake = FakeSupabase(_row(*[_line(text, float(n)) for n, text in enumerate(HUNDRED, 1)]))
    return fake, _worker(fake, ask, clock=lambda: ask.now)


def _filled(fake: FakeSupabase) -> int:
    return sum(x["measure_food"] is not None for x in fake.table_rows[0]["structured_ingredients"])


def test_a_hundred_lines_are_five_batches_and_one_lease() -> None:
    ask = _Asked(*[10.0] * 5)
    fake, worker = _hundred(ask)
    assert worker.run_once() is True
    assert ask.sizes == [20] * 5 and _filled(fake) == 100
    assert fake.table_rows[0]["facts_due"] is False and fake.table_rows[0]["facts_claimed_at"] is None


def test_each_batch_is_written_behind_the_guard_under_the_same_claim() -> None:
    ask = _Asked(*[10.0] * 5)
    fake, worker = _hundred(ask)
    worker.run_once()
    updates = _updates(fake)
    assert [set(ops[0][1][0]) for ops in updates[:-1]] == [{"structured_ingredients"}] * 4
    assert all(_filters(ops) == GUARD for ops in updates)


def test_a_batch_that_may_not_fit_is_not_started_and_the_answers_are_kept() -> None:
    ask = _Asked(90.0, 90.0)
    fake, worker = _hundred(ask)
    assert worker.run_once() is True
    row = fake.table_rows[0]
    assert ask.sizes == [20, 20] and _filled(fake) == 40
    assert row["facts_due"] is True
    assert datetime.datetime.fromisoformat(row["facts_claimed_at"]) > datetime.datetime.now(
        datetime.timezone.utc) + datetime.timedelta(hours=23)
    assert _failed(fake) == []


def test_a_batch_that_turns_out_too_slow_costs_itself_and_holds_the_row() -> None:
    ask = _Asked(10.0, 250.0)
    fake, worker = _hundred(ask)
    worker.run_once()
    assert ask.sizes == [20, 20] and _filled(fake) == 20
    assert fake.table_rows[0]["facts_claimed_at"] == HELD and fake.table_rows[0]["facts_due"] is True


def test_a_failure_part_way_keeps_what_was_answered_and_holds_the_row() -> None:
    ask = _Asked(10.0, 10.0, RuntimeError("boom"))
    fake, worker = _hundred(ask)
    worker.run_once()
    assert _filled(fake) == 40 and fake.table_rows[0]["facts_claimed_at"] == HELD


def test_a_quota_stop_part_way_keeps_what_was_answered_then_releases() -> None:
    ask = _Asked(10.0, 10.0, DailyQuotaExhaustedError(3600))
    fake, worker = _hundred(ask)
    with pytest.raises(DailyQuotaExhaustedError):
        worker.run_once()
    row = fake.table_rows[0]
    assert _filled(fake) == 40
    assert row["facts_due"] is True and row["facts_claimed_at"] is None
    assert _failed(fake) == []


def test_a_guard_lost_part_way_stops_the_asking() -> None:
    ask = _Asked(*[10.0] * 5)
    fake, worker = _hundred(ask)
    fake.table_rows[0]["body_rev"] = 5
    assert worker.run_once() is False
    assert ask.sizes == [20] and _filled(fake) == 0 and _failed(fake) == []


def test_a_hold_of_this_process_alone_is_forgotten_once_it_has_ended() -> None:
    now = [0.0]
    ask = MagicMock(side_effect=[RuntimeError("boom"), {0: dict(ANSWER)}])
    fake = FakeSupabase(_row(), broken=("facts_failed",))
    worker = _worker(fake, ask, clock=lambda: now[0])
    worker.run_once()
    assert list(worker._held) == ["r1"]
    now[0] = 86399.0
    worker.run_once()
    assert list(worker._held) == ["r1"] and ask.call_count == 1
    now[0] = 86400.0
    assert worker.run_once() is True
    assert worker._held == {}


class _Queue(FakeSupabase):
    """The queue's SQL on a clock: a five-minute lease, and facts_failed's day."""

    def __init__(self, *rows: Dict[str, Any], broken: Tuple[str, ...] = ()) -> None:
        super().__init__(*rows, broken=broken)
        self.now = 0.0
        self.table_rows[0]["facts_claimed_at"] = None
        self.lease = -1e9

    def _stamp(self, seconds: float) -> None:
        self.lease = seconds
        self.table_rows[0]["facts_claimed_at"] = f"at {seconds}"

    def claim_due_facts(self, p_limit: int) -> Any:
        row = self.table_rows[0]
        if not row["facts_due"] or (row["facts_claimed_at"] is not None and self.lease >= self.now - 300):
            return []
        self._stamp(self.now)
        return [copy.deepcopy(row)]

    def facts_failed(self, p_id: str, p_claimed_at: Any) -> None:
        if self.table_rows[0]["facts_claimed_at"] == p_claimed_at:
            self._stamp(self.now + 86400 - 300)


@pytest.mark.parametrize("broken", [(), ("facts_failed",), ("recipes",), ("recipes", "facts_failed")])
@pytest.mark.parametrize("takes", [250.0, 400.0])
def test_a_recipe_always_too_slow_is_paid_for_at_most_once_a_day(takes: float, broken: Tuple[str, ...]) -> None:
    fake = _Queue(_row(), broken=broken)
    paid: List[float] = []

    def ask(lines: Any, client: Any) -> Any:
        paid.append(fake.now)
        fake.now += takes
        return _answers(lines, client)

    worker = _worker(fake, ask, clock=lambda: fake.now)
    while fake.now < 2.9 * 86400:
        worker.run_once()
        fake.now += 60
    assert len(paid) == 3  # it is tried again, a day on
    assert all(later - earlier >= 86400 for earlier, later in zip(paid, paid[1:]))


def test_the_default_ask_reads_the_rows_state():
    ask = FactsWorker(MagicMock(), MagicMock())._ask
    assert ask.func is stored_facts.ask_lines
    assert ask.keywords["read"] is gemini.read_measures_and_state
    assert gemini.read_measures_and_state({"measure_food": "milk", "state": "liquid"})["state"] == "liquid"
    assert gemini.read_measures_and_state({"state": "frozen"})["state"] is None


# ---------------------------------------------------------------------------
# The claim's convention
# ---------------------------------------------------------------------------


def test_the_claims_convention_reads_the_line() -> None:
    """A food the line does not name falls back to the line's own words, after its whole figure."""
    line = _line("1'500 g Mehl", 1500.0, "g")

    def ask(lines: Any, client: Any) -> Dict[int, Dict[str, object]]:
        return {x.index: {**ANSWER, "food": "butter"} for x in lines}

    fake = FakeSupabase(_row(line, language="de", region="CH"))
    assert _worker(fake, ask).run_once() is True
    assert fake.table_rows[0]["structured_ingredients"][0]["measure_food"] == "mehl"


@pytest.mark.parametrize("language", [None, ""])
def test_a_claim_without_a_language_fails_before_anything_is_asked(language: Optional[str]) -> None:
    fake, ask = FakeSupabase(_row(language=language)), MagicMock()
    assert _worker(fake, ask).run_once() is False
    ask.assert_not_called()
    assert _updates(fake) == []
    assert _failed(fake) == [{"p_id": "r1", "p_claimed_at": CLAIM}]
