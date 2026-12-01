"""Stored lines asked by REFINE's frame (Cayenne's measure facts design, *One ask*)."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence, Union

import httpx
import pytest

from recipeparser import gemini, usage
from recipeparser.config import GEMINI_MODEL
from recipeparser.core import stored_facts
from recipeparser.core.stored_facts import BATCH, Reply, StoredLine, ask_lines, batches, read_reply
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import RecipeExtraction

FLOUR, HONEY = "1 cup flour", "1 cup honey"
Rows = List[Any]
Sent = Union[Rows, str, None, Exception]


class _Client:
    """Answers each call with the next reply: a list of rows, or the reply's own text. Keeps what was sent."""

    def __init__(self, *replies: Sent) -> None:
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
    return {index: facts["g_per_ml"] for index, facts in answers.items() if facts}


def _given_up(answers: Dict[int, Dict[str, object]]) -> List[int]:
    return [index for index, facts in answers.items() if facts == {}]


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


def test_a_batch_is_sent_with_the_prompt_and_schema_that_were_scored() -> None:
    client = _Client([_row(0.5, 0, FLOUR), _row(1.4, 1, HONEY)])
    ask_lines(_lines("1 cup flour", "1 cup honey"), client)
    (call,) = client.sent
    assert call["model"] == GEMINI_MODEL
    assert call["contents"] == _prompt(["1 cup flour", "1 cup honey"])
    assert call["config"]["response_mime_type"] == "application/json"
    assert call["config"]["response_json_schema"] == gemini.refine_measures_schema()


def test_twenty_lines_go_to_a_call_in_strides() -> None:
    texts = [f"{n} cups flour" for n in range(45)]
    asked = _lines(*texts)
    client = _Client(*[[_row(0.5, n, text) for n, text in enumerate(texts[k::3])] for k in range(3)])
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
        ask_lines(_lines("1 cup flour"), _Client([_row(0.5, 0, FLOUR)]))
        assert [r["step"] for r in context.snapshot()] == ["Measures"]


def test_each_call_takes_one_slot() -> None:
    order: List[str] = []
    client = _Client([], [_row(0.5, 0, FLOUR)])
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
    client = _Client(RuntimeError("busy"), [_row(0.5, 0, FLOUR)])
    assert _density(ask_lines(_lines("1 cup flour"), client, limiter=limiter)) == {100: 0.5}
    assert len(slots) == 2


# ---------------------------------------------------------------------------
# Which row is a line's
# ---------------------------------------------------------------------------


def test_the_answer_is_the_row_as_read_measures_reads_it() -> None:
    row = {**_row(0.5, 0, FLOUR), "measure_food": "flour", "measure_form": 5, "amount": 1, "unit": "cup"}
    assert ask_lines(_lines("1 cup flour"), _Client([row])) == {100: gemini.read_measures(row)}


def test_the_caller_says_what_is_kept_of_a_row() -> None:
    row = {**_row(3.0, 0, "2 cloves garlic"), "measure_food": "garlic", "unit": "cloves", "amount": 2}
    rows = [row, _row(9.0, 1, "reworded")]
    ours, default = _Client(rows), _Client(rows)
    asked = [StoredLine(7, "2 cloves garlic", None, 2.0)]
    assert ask_lines(asked, ours, read=read_reply) == {7: Reply(gemini.read_measures(row), "cloves", 2.0)}
    ask_lines(asked, default)
    assert ours.sent == default.sent


def test_another_reader_changes_no_call_give_up_or_unread_line(caplog: pytest.LogCaptureFixture) -> None:
    for replies in (([_row(0.5, 0, FLOUR)], []), ([_row(0.5, 0, FLOUR)], "not json"), ("not json", [])):
        ours, default = _Client(*replies), _Client(*replies)
        with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
            found = ask_lines(_lines(FLOUR, HONEY), ours, read=read_reply)
            said = _said(caplog)
            caplog.clear()
            theirs = ask_lines(_lines(FLOUR, HONEY), default)
        assert said == _said(caplog)
        caplog.clear()
        assert ours.sent == default.sent
        assert {i: x.answer if isinstance(x, Reply) else x for i, x in found.items()} == theirs
        assert all(found[i] == {} and not isinstance(found[i], Reply) for i in _given_up(theirs))  # no row, so not read


def test_only_the_row_that_is_a_lines_is_read() -> None:
    read: List[Any] = []
    rows = [_row(0.5, 0, FLOUR), _row(0.9, 0, FLOUR), _row(0.7, 1, "reworded")]
    ask_lines(_lines(FLOUR), _Client(rows), read=read.append)
    assert read == rows[:1]


def test_a_reply_is_frozen() -> None:
    reply = Reply({}, None, None)
    with pytest.raises(FrozenInstanceError):
        setattr(reply, "unit", "cup")


@pytest.mark.parametrize(
    ("unit", "kept"),
    [("cloves", "cloves"), ("", ""), (None, None), (5, None), (True, None), ([], None), ({}, None), ("\ud800", None),
     ("a\x00", None)],
)
def test_a_unit_that_is_no_text_is_null_in_a_row_and_in_a_reply(unit: Any, kept: Optional[str]) -> None:
    assert read_reply({"unit": unit}).unit == kept
    assert Reply({}, unit, None).unit == kept


@pytest.mark.parametrize(
    ("amount", "kept"),
    [(2, 2.0), (0.5, 0.5), (0, 0.0), (None, None), (True, None), ("2", None), (float("nan"), None),
     (float("inf"), None), (10**400, None), ([], None), ({}, None)],
)
def test_an_amount_that_is_no_number_is_null_in_a_row_and_in_a_reply(amount: Any, kept: Optional[float]) -> None:
    for got in (read_reply({"amount": amount}).amount, Reply({}, None, amount).amount):
        assert got == kept and (got is None or isinstance(got, float))


def test_a_row_with_neither_is_read() -> None:
    assert read_reply({}) == Reply(gemini.read_measures({}), None, None)


def test_a_reader_that_raises_loses_its_calls_answers() -> None:
    def read(row: Dict[str, Any]) -> float:
        return float(row["unit"])

    asked = _lines(*[f"{n} cups flour" for n in range(40)])
    good = [{**_row(0.5, n, line.line), "unit": 1} for n, line in enumerate(asked[0::2])]
    bad = [_row(0.5, n, line.line) for n, line in enumerate(asked[1::2])]
    with pytest.raises(KeyError):
        ask_lines(asked, _Client(good, bad), read=read)


def _said(caplog: pytest.LogCaptureFixture) -> List[str]:
    return [f"{r.levelname} {r.getMessage()}" for r in caplog.records if r.name == "recipeparser.core.stored_facts"]


FOUR = (FLOUR, HONEY, "1 cup salt", "1 cup oats")
OF_FOUR = {100: 0.5, 101: 1.4, 102: 1.2, 103: 0.4}


def _of_four(*line_index: Any) -> Rows:
    """A row for each of ``FOUR``, its text right, under the given indexes."""
    return [_row(OF_FOUR[100 + n], index, FOUR[n]) for n, index in enumerate(line_index)]


@pytest.mark.parametrize(
    "indexes", [(0, 1, 2, 3), (1, 0, 3, 2), (1, 2, 3, 0), (1, 2, 3, 4), (0, 0, 0, 0), (None, True, "2", -1)]
)
def test_a_row_is_its_text_s_line_whatever_its_index_and_place(
    indexes: Any, caplog: pytest.LogCaptureFixture
) -> None:
    for rows in (_of_four(*indexes), _of_four(*indexes)[::-1]):
        client = _Client(rows)
        with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
            assert _density(ask_lines(_lines(*FOUR), client)) == OF_FOUR
        assert len(client.sent) == 1
    assert _said(caplog) == []


def test_a_text_is_the_same_whatever_its_spaces_case_and_compatible_characters() -> None:
    lines = ["1 cup  Flour", "2 tbsp oil", "100 g Wei\u00dfmehl", "3 eggs"]
    rows = [
        _row(0.5, 3, " 1 CUP\u00a0flour\n"),
        _row(0.9, 2, "\uff12 tbsp oil"),  # a full-width 2
        _row(0.6, 1, "100 g WEISSMEHL"),
        _row(1.1, 0, "3\teggs"),
    ]
    assert _density(ask_lines(_lines(*lines), _Client(rows))) == {100: 0.5, 101: 0.9, 102: 0.6, 103: 1.1}


@pytest.mark.parametrize("text", [None, "", 5, "flour", "1 cup flours", "1 cup flour, sifted", [FLOUR], "1cup flour"])
def test_a_row_of_no_line_s_text_is_dropped_whatever_its_index(text: Any) -> None:
    client = _Client([_row(0.5, 0, text)], [_row(0.5, 0, text)])
    assert ask_lines(_lines(FLOUR), client) == {100: {}}  # given up: no row is its own
    assert len(client.sent) == 2


@pytest.mark.parametrize("fraction", ["1/2 cup flour", "1\u20442 cup flour"])
def test_a_fraction_character_is_not_a_fraction_written_with_a_slash(fraction: str) -> None:
    # NFKC writes the character with U+2044, the fraction slash, which is not "/"
    same = fraction != "1/2 cup flour"
    client = _Client([_row(0.5, 0, fraction)], [])
    assert _density(ask_lines(_lines("\u00bd cup flour"), client)) == ({100: 0.5} if same else {})


@pytest.mark.parametrize("offset", [1, -1])
def test_a_reworded_reply_that_counts_wrong_gives_no_line_another_s_fact(
    offset: int, caplog: pytest.LogCaptureFixture
) -> None:
    rows = [_row(OF_FOUR[100 + n], n + offset, f"{FOUR[n]}, reworded") for n in range(4)]
    client = _Client(rows, rows)
    with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
        assert _given_up(ask_lines(_lines(*FOUR), client)) == [100, 101, 102, 103]
    assert [c["contents"] for c in client.sent] == [_prompt(FOUR), _prompt(FOUR)]
    assert _said(caplog) == [
        "WARNING Measures: 4 of 4 lines left out of both replies, given up",
        "INFO Measures: 8 rows dropped from a batch of 4 lines",
    ]


@pytest.mark.parametrize("reworded", [0, 1, 2, 3])
def test_a_reworded_row_of_a_1_based_reply_puts_its_fact_on_no_other_line(reworded: int) -> None:
    rows = _of_four(1, 2, 3, 4)
    rows[reworded]["fallback_string"] = "reworded"
    client = _Client(rows, [])
    of_the_rest = {index: density for index, density in OF_FOUR.items() if index != 100 + reworded}
    assert _density(ask_lines(_lines(*FOUR), client)) == of_the_rest
    assert client.sent[1]["contents"] == _prompt([FOUR[reworded]])


def test_of_two_lines_with_one_text_an_index_decides_and_else_the_first_unclaimed() -> None:
    same = _lines(FLOUR, HONEY, "1 Cup  flour")
    both = [_row(0.7, 2, FLOUR), _row(1.4, 1, HONEY), _row(0.5, 0, FLOUR)]
    assert _density(ask_lines(same, _Client(both))) == {100: 0.5, 101: 1.4, 102: 0.7}
    neither = [_row(0.5, None, FLOUR), _row(0.7, 1, FLOUR), _row(1.4, None, HONEY)]
    assert _density(ask_lines(same, _Client(neither))) == {100: 0.5, 101: 1.4, 102: 0.7}
    one = [_row(0.7, 2, FLOUR), _row(0.5, True, FLOUR), _row(1.4, 1, HONEY)]
    assert _density(ask_lines(same, _Client(one))) == {100: 0.5, 101: 1.4, 102: 0.7}


@pytest.mark.parametrize("index", [0, None, 1])
def test_the_first_of_two_rows_for_a_line_counts(index: Any, caplog: pytest.LogCaptureFixture) -> None:
    client = _Client([_row(0.5, index, FLOUR), _row(0.9, 0, FLOUR), _row(0.8, None, FLOUR), _row(1.4, 1, HONEY)])
    with caplog.at_level("INFO", logger="recipeparser.core.stored_facts"):
        assert _density(ask_lines(_lines(FLOUR, HONEY), client)) == {100: 0.5, 101: 1.4}
    assert _said(caplog) == ["INFO Measures: 2 rows dropped from a batch of 2 lines"]


def test_a_second_row_that_names_a_line_does_not_take_another_of_its_text() -> None:
    client = _Client([_row(0.5, 0, FLOUR), _row(0.9, 0, FLOUR)], [])
    assert _density(ask_lines(_lines(FLOUR, FLOUR), client)) == {100: 0.5}


def test_a_row_that_is_not_one_is_passed_over() -> None:
    client = _Client([None, "row", 5, [], _row(0.5, 0, FLOUR)])
    assert _density(ask_lines(_lines(FLOUR), client)) == {100: 0.5}


def test_two_lines_of_one_index_are_refused_before_anything_is_asked() -> None:
    client = _Client()
    with pytest.raises(ValueError, match="index"):
        ask_lines([*_lines(FLOUR, HONEY), StoredLine(100, "3 eggs", None, 3.0)], client)
    assert client.sent == []


# ---------------------------------------------------------------------------
# A line with no row
# ---------------------------------------------------------------------------


def test_the_lines_with_no_row_are_asked_once_more_in_one_call_of_their_own() -> None:
    texts = ["1 cup flour", "1 cup honey", "1 cup salt"]
    client = _Client([_row(1.4, 1, HONEY)], [_row(1.2, 1, "1 cup salt"), _row(0.5, 0, FLOUR)])
    assert _density(ask_lines(_lines(*texts), client)) == {100: 0.5, 101: 1.4, 102: 1.2}
    assert [c["contents"] for c in client.sent] == [_prompt(texts), _prompt(["1 cup flour", "1 cup salt"])]


@pytest.mark.parametrize("second", [[], [5], [_row(0.5, 0, FLOUR)]], ids=["no rows", "no row", "another line's"])
def test_a_line_with_no_row_in_two_readable_replies_is_given_up(
    second: Rows, caplog: pytest.LogCaptureFixture
) -> None:
    client = _Client([_row(0.5, 0, FLOUR)], second)
    with caplog.at_level("WARNING", logger="recipeparser.core.stored_facts"):
        answers = ask_lines(_lines(FLOUR, HONEY), client)
    assert _density(answers) == {100: 0.5} and _given_up(answers) == [101]
    assert len(client.sent) == 2
    assert _said(caplog) == ["WARNING Measures: 1 of 2 lines left out of both replies, given up"]


@pytest.mark.parametrize("replies", [([_row(0.5, 0, FLOUR)], "not json"), ("", []), (None, [_row(0.5, 0, FLOUR)])])
def test_a_line_is_not_given_up_where_one_reply_could_not_be_read(
    replies: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("WARNING", logger="recipeparser.core.stored_facts"):
        answers = ask_lines(_lines(FLOUR, HONEY), _Client(*replies))
    assert 101 not in answers and _given_up(answers) == []
    assert _said(caplog)[-1].endswith("of 2 lines have no answer")


def test_a_batch_whose_two_replies_hold_no_rows_is_given_up_whole() -> None:
    # A reply that reads and is empty is the model's answer for every line (the owner, 2026-11-30).
    client = _Client([], [])
    assert ask_lines(_lines(FLOUR, HONEY), client) == {100: {}, 101: {}}
    assert len(client.sent) == 2


def test_one_batch_is_given_up_and_another_is_not() -> None:
    asked = _lines(*[f"{n} cups flour" for n in range(40)])
    answers = ask_lines(asked, _Client("not json", "not json", [], []))
    assert answers == {line.index: {} for line in asked[1::2]}


def test_the_second_call_is_of_its_batch_alone() -> None:
    asked = _lines(*[f"{n} cups flour" for n in range(40)])
    whole = [[_row(0.5, n, line.line) for n, line in enumerate(asked[k::2])] for k in range(2)]
    again = [_row(0.6, 0, asked[37].line), _row(0.7, 1, asked[39].line)]
    client = _Client(whole[0][:19], [], whole[1][:18], again)
    answers = ask_lines(asked, client)
    assert _given_up(answers) == [138]
    assert [answers[index]["g_per_ml"] for index in (137, 139)] == [0.6, 0.7]
    assert len(answers) == 40 and len(client.sent) == 4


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
        pytest.param("[" * 100_000, id="deep"),  # an id this long is refused by Windows
    ],
)
def test_an_unreadable_reply_costs_its_call(reply: Optional[str]) -> None:
    asked = _lines("1 cup flour")
    client = _Client(reply, [_row(0.5, 0, FLOUR)])
    assert _density(ask_lines(asked, client)) == {100: 0.5}
    again = _Client(reply, reply)
    assert ask_lines(asked, again) == {}
    assert len(again.sent) == 2


def test_an_unreadable_second_reply_keeps_the_first_s_answers() -> None:
    client = _Client([_row(0.5, 0, FLOUR)], "not json")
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
    from scripts import measure_benchmark

    assert measure_benchmark.batches is stored_facts.batches
    assert measure_benchmark.BATCH is stored_facts.BATCH
    assert measure_benchmark.PACKING is stored_facts.PACKING
    case = measure_benchmark.Case(0, "1 cup flour", "cup", 1, "cup", "flour", 0.5)
    rows = [_row(0.5, 0, FLOUR)]
    ours, theirs = _Client(rows), _Client(rows)
    ask_lines(_lines("1 cup flour"), ours)
    assert measure_benchmark._ask("refine", [case], theirs) == rows
    assert ours.sent == theirs.sent
