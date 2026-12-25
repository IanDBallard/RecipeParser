"""The region step's one Decisions call (core.region.classify), with a scripted client."""
from pathlib import Path

import httpx
import pytest

from recipeparser import config, usage
from recipeparser.core.region.classify import Classification, classify
from recipeparser.core.region.match import Candidate
from recipeparser.core.region.table import load_table
from recipeparser.decisions import DecisionsAPIError
from recipeparser.exceptions import RegionDecisionError

TABLE = load_table(Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml")

CANDIDATES = (
    Candidate(
        line_index=0,
        concept_ids=("cay:double-cream", "cay:heavy-cream"),
        matched_text="cream",
        line_text="100 ml cream",
    ),
    Candidate(
        line_index=3,
        concept_ids=("cay:self-raising-flour",),
        matched_text="self-raising flour",
        line_text="200 g self-raising flour",
    ),
)
COUNTRIES = ("GB", "US")


class ScriptedDecisions:
    """client.create answering *reply* (or raising *error*), keeping every call's keyword arguments."""

    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.reply


def _reply(*answers: tuple[str, float]) -> dict:
    return {"answers": {f"q{i}": {"choice": c, "confidence": p} for i, (c, p) in enumerate(answers)}}


def _classify(client, candidates=CANDIDATES, countries=COUNTRIES) -> Classification:
    return classify(client, "Scones\n200 g self-raising flour", candidates, countries, TABLE)


def test_one_call_question_per_line_plus_country():
    client = ScriptedDecisions(_reply(("cay:double-cream", 0.9), ("cay:self-raising-flour", 0.8), ("GB", 0.7)))

    result = _classify(client)

    assert result == Classification(lines={0: "cay:double-cream", 3: "cay:self-raising-flour"}, country="GB")
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["model"] == config.GEMINI_DECISION_MODEL
    assert call["timeout"] == config.REGION_TIMEOUT_SECS
    assert "200 g self-raising flour" in call["input"]
    questions = call["questions"]
    assert list(questions) == ["q0", "q1", "q2"]
    assert {q["type"] for q in questions.values()} == {"choice"}
    assert list(questions["q0"]["criteria"]) == ["cay:double-cream", "cay:heavy-cream", "none"]
    assert list(questions["q1"]["criteria"]) == ["cay:self-raising-flour", "none"]
    assert list(questions["q2"]["criteria"]) == ["GB", "US", "unknown"]
    described = questions["q0"]["criteria"]["cay:heavy-cream"]
    assert "heavy cream" in described and '"cream"' in described


def test_under_floor_is_none():
    under = config.REGION_MIN_CONFIDENCE - 0.01
    client = ScriptedDecisions(
        _reply(("cay:double-cream", under), ("cay:self-raising-flour", config.REGION_MIN_CONFIDENCE), ("GB", under))
    )

    assert _classify(client) == Classification(lines={0: None, 3: "cay:self-raising-flour"}, country=None)


def test_none_and_unknown():
    client = ScriptedDecisions(_reply(("none", 0.99), ("none", 0.99), ("unknown", 0.99)))

    assert _classify(client) == Classification(lines={0: None, 3: None}, country=None)


@pytest.mark.parametrize(
    "answers",
    [
        # A concept of another line, a country not offered, and one under the floor: none was offered.
        (("cay:self-raising-flour", 0.9), ("none", 0.9), ("GB", 0.9)),
        (("none", 0.9), ("none", 0.9), ("FR", 0.9)),
        (("cay:baking-powder", 0.1), ("none", 0.9), ("GB", 0.9)),
    ],
)
def test_choice_not_offered_raises(answers):
    with pytest.raises(RegionDecisionError, match="not offered"):
        _classify(ScriptedDecisions(_reply(*answers)))


def test_missing_answer_raises():
    client = ScriptedDecisions(_reply(("none", 0.9), ("none", 0.9)))

    with pytest.raises(RegionDecisionError, match="without an answer for q2"):
        _classify(client)


def test_api_error_raises_region_error():
    error = DecisionsAPIError(429, "too many requests")

    with pytest.raises(RegionDecisionError, match="too many requests") as raised:
        _classify(ScriptedDecisions(error=error))

    assert raised.value.__cause__ is error


@pytest.mark.parametrize("error", [httpx.ReadTimeout("timed out"), ValueError("Expecting value: line 1")])
def test_transport_and_body_errors_raise_region_error(error):
    with pytest.raises(RegionDecisionError, match=str(error)) as raised:
        _classify(ScriptedDecisions(error=error))

    assert raised.value.__cause__ is error


def test_lines_with_the_same_words_are_asked_about_apart():
    same = tuple(
        Candidate(line_index=i, concept_ids=("cay:double-cream",), matched_text="cream", line_text=text)
        for i, text in enumerate(("100 ml cream, to pour", "300 ml cream, to whip"))
    )
    client = ScriptedDecisions(_reply(("none", 0.9), ("none", 0.9)))

    _classify(client, candidates=same, countries=())

    first, second = (q["instructions"] for q in client.calls[0]["questions"].values())
    assert first != second
    assert '"100 ml cream, to pour"' in first and '"300 ml cream, to whip"' in second


def test_no_country_question_when_no_options():
    client = ScriptedDecisions(_reply(("cay:heavy-cream", 0.9), ("none", 0.9)))

    result = _classify(client, countries=())

    assert result == Classification(lines={0: "cay:heavy-cream", 3: None}, country=None)
    assert list(client.calls[0]["questions"]) == ["q0", "q1"]


def test_no_candidates_makes_no_call():
    client = ScriptedDecisions(_reply())

    with pytest.raises(ValueError):
        _classify(client, candidates=())

    assert client.calls == []


def _recorded(reply: dict) -> list[dict]:
    with usage.attributed("u1", "region", None, get_client=lambda: None) as ctx:
        _classify(ScriptedDecisions(reply), countries=())
        return ctx.snapshot()


def test_records_region_usage():
    reply = _reply(("none", 0.9), ("none", 0.9))
    reply["usage"] = {"total_input_tokens": 120, "total_output_tokens": 0, "total_thought_tokens": 7}

    (record,) = _recorded(reply)

    assert (record["step"], record["action"], record["model"]) == ("region", "region", config.GEMINI_DECISION_MODEL)
    assert (record["prompt_tokens"], record["output_tokens"], record["thought_tokens"]) == (120, 0, 7)


def test_reply_without_usage_records_none_tokens():
    (record,) = _recorded(_reply(("none", 0.9), ("none", 0.9)))

    assert (record["prompt_tokens"], record["output_tokens"], record["thought_tokens"]) == (None, None, None)


def test_a_reply_that_cannot_be_read_is_still_recorded():
    reply = {"usage": {"total_input_tokens": 120}}

    with usage.attributed("u1", "region", None, get_client=lambda: None) as ctx:
        with pytest.raises(RegionDecisionError):
            _classify(ScriptedDecisions(reply))
        records = ctx.snapshot()

    assert [r["prompt_tokens"] for r in records] == [120]
