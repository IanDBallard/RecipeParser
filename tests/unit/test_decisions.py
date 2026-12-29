"""The shared Decisions helper: question building, reading answers, and where the client lives."""
from __future__ import annotations

import pathlib

import httpx
import pytest

from recipeparser import usage
from recipeparser.config import GEMINI_DECISION_MODEL
from recipeparser.decisions import (
    DecisionsAPIError,
    DecisionsClient,
    UnofferedAnswerError,
    ask,
    choice_questions,
    is_refusal,
    may_pass,
    read_choices,
)

CRITERIA = {"a": "Option a", "b": "Option b"}


def test_choice_questions_are_one_per_prompt_in_order():
    assert choice_questions(["first?", "second?"], CRITERIA) == [
        {"type": "choice", "instructions": "first?", "criteria": CRITERIA},
        {"type": "choice", "instructions": "second?", "criteria": CRITERIA},
    ]


YES_NO = {"type": "choice", "instructions": "is it?", "criteria": {"yes": "Yes", "no": "No"}}


class FakeDecisions:
    def __init__(self, reply):
        self.reply = reply
        self.sent = {}

    def create(self, **kwargs):
        self.sent = kwargs
        return self.reply


class RefusingDecisions:
    def __init__(self, code):
        self.code = code

    def create(self, **kwargs):
        raise DecisionsAPIError(self.code, "refused")


def _reply(*answers):
    return {"answers": {f"q{i}": {"choice": c, "confidence": p} for i, (c, p) in enumerate(answers)}}


@pytest.fixture
def recorded(monkeypatch):
    calls = []
    monkeypatch.setattr(usage, "record_interaction", lambda step, model, reply_usage: calls.append((step, model)))
    return calls


def test_ask_returns_one_answer_per_question_in_order():
    client = FakeDecisions(_reply(("yes", 0.9), ("no", 0.7)))
    assert ask(client, input="x", questions=[YES_NO, YES_NO], timeout=5, step="roles") == [("yes", 0.9), ("no", 0.7)]
    assert client.sent == {
        "model": GEMINI_DECISION_MODEL, "input": "x", "questions": {"q0": YES_NO, "q1": YES_NO}, "timeout": 5,
    }


def test_ask_records_the_cost_of_a_reply_it_cannot_read(recorded):
    with pytest.raises(DecisionsAPIError):
        ask(FakeDecisions({"usage": {"total_input_tokens": 3}}), input="x", questions=[YES_NO], timeout=5,
            step="roles")
    assert recorded == [("roles", GEMINI_DECISION_MODEL)]


def test_ask_refuses_an_answer_that_was_not_offered(recorded):
    with pytest.raises(UnofferedAnswerError, match="q1"):
        ask(FakeDecisions(_reply(("yes", 0.9), ("maybe", 0.9))), input="x", questions=[YES_NO, YES_NO], timeout=5,
            step="roles")
    assert recorded == [("roles", GEMINI_DECISION_MODEL)]


def test_ask_passes_a_refusal_through():
    with pytest.raises(DecisionsAPIError) as info:
        ask(RefusingDecisions(400), input="x", questions=[YES_NO], timeout=5, step="roles")
    assert info.value.code == 400


def test_read_choices_returns_choice_and_confidence_in_order():
    reply = {"answers": {"q0": {"choice": "Dinner", "confidence": 0.91}, "q1": {"choice": "none", "confidence": 1}}}
    assert read_choices(reply, 2) == [("Dinner", 0.91), ("none", 1.0)]
    assert read_choices({"answers": {"q0": {"choice": "Dinner", "confidence": 0.91}}}, 1) == [("Dinner", 0.91)]


@pytest.mark.parametrize("reply", [
    {},
    {"answers": []},
    {"answers": {}},
    {"answers": {"q0": {"choice": "Dinner"}}},
    {"answers": {"q0": {"confidence": 0.9}}},
    {"answers": {"q0": {"choice": "Dinner", "confidence": 0.9}}},  # q1 missing
])
def test_read_choices_raises_on_a_missing_answer(reply):
    with pytest.raises(DecisionsAPIError) as info:
        read_choices(reply, 2)
    assert info.value.code == 0


def test_the_client_class_is_defined_once_and_still_importable_from_shopping_aisles():
    from recipeparser import shopping_aisles

    assert shopping_aisles.DecisionsClient is DecisionsClient
    assert shopping_aisles.DecisionsAPIError is DecisionsAPIError
    root = pathlib.Path(__file__).resolve().parents[2] / "recipeparser"
    definers = [p.name for p in root.rglob("*.py") if "class DecisionsClient" in p.read_text(encoding="utf-8")]
    assert definers == ["decisions.py"]


@pytest.mark.parametrize(("error", "refusal", "passes"), [
    (DecisionsAPIError(400, ""), True, False),
    (UnofferedAnswerError(""), True, False),
    (DecisionsAPIError(429, ""), False, True),
    (DecisionsAPIError(500, ""), False, True),
    (DecisionsAPIError(503, ""), False, True),
    (httpx.ReadTimeout(""), False, True),
    (DecisionsAPIError(0, ""), False, False),
    (DecisionsAPIError(403, ""), False, False),
    (ValueError("not JSON"), False, False),
])
def test_which_errors_are_the_requests_own_and_which_may_pass(error, refusal, passes):
    assert (is_refusal(error), may_pass(error)) == (refusal, passes)
