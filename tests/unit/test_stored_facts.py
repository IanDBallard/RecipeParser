"""Stored lines asked by REFINE's frame (Cayenne's measure facts design, *One ask*)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Union

import httpx
import pytest

from recipeparser import gemini, usage
from recipeparser.config import GEMINI_MODEL
from recipeparser.core.stored_facts import BATCH, StoredLine, ask_lines, batches
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import RecipeExtraction

Rows = List[Any]
Reply = Union[Rows, str, None, Exception]


class _Client:
    """Answers each call with the next reply: a list of rows, or the reply's own text. Keeps what was sent."""

    def __init__(self, *replies: Reply) -> None:
        self.sent: List[Dict[str, Any]] = []
        self._replies = list(replies)
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, **kwargs: Any) -> Any:
        self.sent.append(kwargs)
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = json.dumps({"structured_ingredients": reply}) if isinstance(reply, list) else reply
        return SimpleNamespace(text=text, usage_metadata=None, candidates=[])


def _lines(*texts: str) -> List[StoredLine]:
    """Lines whose caller numbers them 100, 101, ...: the numbers are the caller's, not places in a batch."""
    return [StoredLine(100 + n, text, "cup", 1.0) for n, text in enumerate(texts)]


def _prompt(texts: Sequence[str]) -> str:
    recipe = RecipeExtraction(name="Pantry", ingredients=list(texts), directions=["Put everything away."])
    return gemini.build_refine_prompt(recipe, None, measures=True)


def _density(answers: Dict[int, Dict[str, object]]) -> Dict[int, object]:
    return {index: facts["g_per_ml"] for index, facts in answers.items()}


def _row(g_per_ml: float, line_index: Any = None, text: Optional[Any] = None) -> Dict[str, Any]:
    row: Dict[str, Any] = {"g_per_ml": g_per_ml}
    if line_index is not None:
        row["line_index"] = line_index
    if text is not None:
        row["fallback_string"] = text
    return row


# ---------------------------------------------------------------------------
# What is sent
# ---------------------------------------------------------------------------


def test_a_batch_is_sent_as_refine_sends_a_recipe() -> None:
    client = _Client([_row(0.5, 0), _row(1.4, 1)])
    ask_lines(_lines("1 cup flour", "1 cup honey"), client)
    (call,) = client.sent
    assert call["model"] == GEMINI_MODEL
    assert call["contents"] == _prompt(["1 cup flour", "1 cup honey"])
    assert call["config"]["response_mime_type"] == "application/json"
    assert call["config"]["response_json_schema"] == gemini.refine_measures_schema()


def test_twenty_lines_go_to_a_call_in_strides() -> None:
    texts = [f"{n} cups flour" for n in range(45)]
    asked = _lines(*texts)
    client = _Client(*[[_row(0.5, place) for place in range(15)]] * 3)
    assert set(ask_lines(asked, client)) == {line.index for line in asked}
    assert BATCH == 20
    assert [c["contents"] for c in client.sent] == [_prompt(texts[n::3]) for n in range(3)]
    assert [len(b) for b in batches(asked, BATCH)] == [15, 15, 15]


def test_no_lines_make_no_call() -> None:
    client = _Client()
    assert ask_lines([], client) == {}
    assert client.sent == []


def test_a_call_is_recorded_under_its_own_step() -> None:
    written = SimpleNamespace(table=lambda _: SimpleNamespace(insert=lambda _: SimpleNamespace(execute=lambda: None)))
    with usage.attributed("user", "regen", get_client=lambda: written) as context:
        ask_lines(_lines("1 cup flour"), _Client([_row(0.5, 0)]))
        assert [r["step"] for r in context.snapshot()] == ["Measures"]


def test_each_call_takes_one_slot() -> None:
    order: List[str] = []
    client = _Client([], [_row(0.5, 0)])
    answer = client.models.generate_content

    def generate(**kwargs: Any) -> Any:
        order.append("call")
        return answer(**kwargs)

    client.models.generate_content = generate
    limiter: Any = SimpleNamespace(wait_then_record_start=lambda: order.append("slot"))
    ask_lines(_lines("1 cup flour"), client, limiter=limiter)
    assert order == ["slot", "call", "slot", "call"]


def test_a_retry_takes_a_slot_too(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini, "BACKOFF_BASE_SECS", 0)
    monkeypatch.setattr(gemini, "_is_rate_limit_error", lambda exc: str(exc) == "busy")
    slots: List[int] = []
    limiter: Any = SimpleNamespace(wait_then_record_start=lambda: slots.append(1))
    client = _Client(RuntimeError("busy"), [_row(0.5, 0)])
    assert _density(ask_lines(_lines("1 cup flour"), client, limiter=limiter)) == {100: 0.5}
    assert len(slots) == 2


# ---------------------------------------------------------------------------
# Which row is a line's
# ---------------------------------------------------------------------------


def test_the_answer_is_the_row_as_read_measures_reads_it() -> None:
    row = {"line_index": 0, "measure_food": "flour", "measure_form": 5, "g_per_ml": 0.5, "amount": 1, "unit": "cup"}
    assert ask_lines(_lines("1 cup flour"), _Client([row])) == {100: gemini.read_measures(row)}


def test_a_row_is_matched_by_its_line_index_and_never_by_its_place() -> None:
    client = _Client([_row(1.4, 1), _row(0.5, 0)])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5, 101: 1.4}


@pytest.mark.parametrize("line_index", [None, True, "0", 0.0, -1, 2])
def test_a_row_with_no_line_index_of_the_batch_is_matched_by_its_exact_text(line_index: Any) -> None:
    client = _Client([_row(1.4, line_index, "1 cup honey"), _row(0.5, line_index, "1 cup flour")])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5, 101: 1.4}
    assert len(client.sent) == 1


@pytest.mark.parametrize("text", [None, "1 Cup flour", "1 cup flour ", "flour", ["1 cup flour"]])
def test_a_row_with_no_index_and_other_text_is_no_line_s(text: Any) -> None:
    client = _Client([_row(0.5, None, text)], [_row(0.5, None, text)])
    assert ask_lines(_lines("1 cup flour"), client) == {}


def test_the_text_is_matched_among_lines_not_yet_claimed() -> None:
    rows = [_row(0.5, 0, "1 cup flour"), _row(0.6, None, "1 cup flour"), _row(0.7, None, "1 cup flour")]
    client = _Client(rows)
    assert _density(ask_lines(_lines("1 cup flour", "1 cup flour"), client)) == {100: 0.5, 101: 0.6}


FOUR = ("1 cup flour", "1 cup honey", "1 cup salt", "1 cup oats")
OF_FOUR = {100: 0.5, 101: 1.4, 102: 1.2, 103: 0.4}


def _of_four(*line_index: Any) -> Rows:
    """A row for each of ``FOUR``, its text right, under the given indexes."""
    return [_row(OF_FOUR[100 + n], index, FOUR[n]) for n, index in enumerate(line_index)]


def _said(caplog: pytest.LogCaptureFixture) -> List[str]:
    return [f"{r.levelname} {r.getMessage()}" for r in caplog.records if r.name == "recipeparser.core.stored_facts"]


@pytest.mark.parametrize(
    ("indexes", "conflicts"),
    [((1, 0, 3, 2), 4), ((1, 2, 3, 0), 4), ((1, 2, 3, 4), 3), ((0, 1, 3, 2), 2), ((0, 0, 0, 0), 3)],
)
def test_the_text_wins_over_an_index_that_names_another_line(
    indexes: Any, conflicts: int, caplog: pytest.LogCaptureFixture
) -> None:
    client = _Client(_of_four(*indexes))
    with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
        assert _density(ask_lines(_lines(*FOUR), client)) == OF_FOUR
    assert _said(caplog) == [f"INFO Measures: {conflicts} rows of a batch of 4 name one line and repeat another"]


def test_conflicts_are_logged_once_for_a_batch_s_two_calls(caplog: pytest.LogCaptureFixture) -> None:
    client = _Client(_of_four(1, 0), [_row(0.4, 0, "1 cup oats"), _row(1.2, 1, "1 cup salt")])
    with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
        assert _density(ask_lines(_lines(*FOUR), client)) == OF_FOUR
    assert _said(caplog) == ["INFO Measures: 4 rows of a batch of 4 name one line and repeat another"]


def test_rows_that_agree_are_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
        ask_lines(_lines(*FOUR), _Client([*_of_four(0, 1, None), _row(0.4, 3, "oats, a cup")]))
    assert _said(caplog) == []


def test_a_text_of_no_line_keeps_a_good_index() -> None:
    client = _Client([_row(1.4, 1, "honey, 1 cup"), _row(0.5, 0, ["1 cup flour"])])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5, 101: 1.4}


@pytest.mark.parametrize("reworded", [0, 1, 2, 3])
def test_a_reworded_row_of_a_1_based_reply_puts_its_fact_on_no_other_line(reworded: int) -> None:
    rows = _of_four(1, 2, 3, 4)
    rows[reworded]["fallback_string"] = "reworded"
    client = _Client(rows, [])
    of_the_rest = {index: density for index, density in OF_FOUR.items() if index != 100 + reworded}
    assert _density(ask_lines(_lines(*FOUR), client)) == of_the_rest
    assert client.sent[1]["contents"] == _prompt([FOUR[reworded]])


def test_a_line_s_text_is_taken_before_an_earlier_row_s_index_alone() -> None:
    client = _Client([_row(0.9, 0, "reworded"), _row(0.8, 0), _row(0.5, None, "1 cup flour")])
    assert _density(ask_lines(_lines("1 cup flour"), client)) == {100: 0.5}


def test_an_earlier_text_does_not_claim_a_line_a_later_row_names_by_both() -> None:
    client = _Client([_row(0.9, None, "1 cup flour"), _row(0.8, 1, "1 cup flour"), _row(0.5, 0, "1 cup flour")], [])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5}


def test_of_two_identical_lines_an_index_decides_and_else_the_first_unclaimed() -> None:
    same = _lines("1 cup flour", "1 cup honey", "1 cup flour")
    both = [_row(0.7, 2, "1 cup flour"), _row(1.4, 1, "1 cup honey"), _row(0.5, 0, "1 cup flour")]
    assert _density(ask_lines(same, _Client(both))) == {100: 0.5, 101: 1.4, 102: 0.7}
    one = [_row(0.5, None, "1 cup flour"), _row(0.7, 1, "1 cup flour"), _row(1.4, None, "1 cup honey")]
    assert _density(ask_lines(same, _Client(one))) == {100: 0.5, 101: 1.4, 102: 0.7}


@pytest.mark.parametrize(
    "late",
    [
        _row(0.9, 0, "1 cup flour"),
        _row(0.9, None, "1 cup flour"),
        _row(0.9, 1, "1 cup flour"),  # its index is free, and its text is a line already answered
        _row(0.9, 0, "something else"),
        _row(0.9, 0),
    ],
)
def test_a_row_of_a_line_already_claimed_is_dropped(late: Dict[str, Any]) -> None:
    client = _Client([_row(0.5, 0, "1 cup flour"), late], [])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5}


def test_a_second_agreeing_row_does_not_take_the_other_identical_line() -> None:
    client = _Client([_row(0.5, 0, "1 cup flour"), _row(0.9, 0, "1 cup flour")], [])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup flour"), client)) == {100: 0.5}


def test_a_row_that_is_not_one_is_passed_over() -> None:
    client = _Client([None, "row", 5, [], _row(0.5, 0)])
    assert _density(ask_lines(_lines("1 cup flour"), client)) == {100: 0.5}


# ---------------------------------------------------------------------------
# A line with no row
# ---------------------------------------------------------------------------


def test_the_lines_with_no_row_are_asked_once_more_in_one_call_of_their_own() -> None:
    texts = ["1 cup flour", "1 cup honey", "1 cup salt"]
    client = _Client([_row(1.4, 1)], [_row(1.2, 1), _row(0.5, 0)])
    assert _density(ask_lines(_lines(*texts), client)) == {100: 0.5, 101: 1.4, 102: 1.2}
    assert [c["contents"] for c in client.sent] == [_prompt(texts), _prompt(["1 cup flour", "1 cup salt"])]


def test_a_line_with_no_row_twice_has_no_answer() -> None:
    client = _Client([_row(0.5, 0)], [])
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5}
    assert len(client.sent) == 2


def test_the_second_call_is_of_its_batch_alone() -> None:
    asked = _lines(*[f"{n} cups flour" for n in range(40)])
    whole = [_row(0.5, place) for place in range(20)]
    client = _Client(whole[:19], [], whole[:18], [_row(0.6, 0), _row(0.7, 1)])
    answers = ask_lines(asked, client)
    assert 138 not in answers
    assert [answers[index]["g_per_ml"] for index in (137, 139)] == [0.6, 0.7]
    assert len(answers) == 39 and len(client.sent) == 4


@pytest.mark.parametrize(
    "reply",
    [
        "not json",
        "",
        None,
        "[]",
        "5",
        "{}",
        '{"structured_ingredients": 5}',
        '{"structured_ingredients": null}',
        '{"structured_ingredients": {"a": 1}}',
        '{"structured_ingredients": [{"line_index": 0,',
        "[" * 100_000,
    ],
)
def test_an_unreadable_reply_costs_its_call(reply: Optional[str]) -> None:
    asked = _lines("1 cup flour")
    client = _Client(reply, [_row(0.5, 0)])
    assert _density(ask_lines(asked, client)) == {100: 0.5}
    again = _Client(reply, reply)
    assert ask_lines(asked, again) == {}
    assert len(again.sent) == 2


def test_an_unreadable_second_reply_keeps_the_first_s_answers() -> None:
    client = _Client([_row(0.5, 0)], "not json")
    assert _density(ask_lines(_lines("1 cup flour", "1 cup honey"), client)) == {100: 0.5}


# ---------------------------------------------------------------------------
# A call that fails
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        DailyQuotaExhaustedError(None),
        JobCancelledError("The import was cancelled."),
        httpx.ReadTimeout("slow"),
        ValueError("a refused call"),
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_a_call_that_fails_propagates(error: Exception, first: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client(error) if first else _Client("not json", error)
    monkeypatch.setattr(gemini, "_call_with_retry", lambda client, **kwargs: client.models.generate_content(**kwargs))
    with pytest.raises(type(error)):
        ask_lines(_lines("1 cup flour"), client)


def test_the_benchmark_asks_by_the_same_code() -> None:
    from recipeparser.core import stored_facts
    from scripts import measure_benchmark

    assert measure_benchmark.batches is stored_facts.batches
    assert measure_benchmark.BATCH is stored_facts.BATCH
    assert measure_benchmark.PACKING is stored_facts.PACKING
    case = measure_benchmark.Case(0, "1 cup flour", "cup", 1, "cup", "flour", 0.5)
    ours, theirs = _Client([_row(0.5, 0)]), _Client([_row(0.5, 0)])
    ask_lines(_lines("1 cup flour"), ours)
    assert measure_benchmark._ask("refine", [case], theirs) == [_row(0.5, 0)]
    assert ours.sent == theirs.sent
