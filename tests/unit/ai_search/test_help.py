"""Help: the model request, the call, and the kind of the reply (no network)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from recipeparser.adapters.ai_search import help as help_mod
from recipeparser.adapters.ai_search.help import (
    INSTRUCTIONS,
    Facts,
    HelpFailed,
    HelpReply,
    Turn,
    ask,
    build_request,
    decide,
)
from recipeparser.adapters.help_corpus import parse_corpus

CORPUS = parse_corpus(json.loads((Path(__file__).parents[2] / "fixtures" / "help_corpus.json").read_text("utf-8")))
FACTS = Facts(screen="shopping", problems=("sync-off",), os="ios", browser="ios-safari", installed=True)
MODEL = "claude-haiku-5-5"


def _build(question: str = "How do I add a recipe?", history: tuple[Turn, ...] = ()) -> dict[str, Any]:
    return build_request(CORPUS, FACTS, history, question, model=MODEL, effort="low")


def _cite(index: int) -> SimpleNamespace:
    return SimpleNamespace(type="char_location", document_index=index)


def _text(text: str, *cites: int) -> SimpleNamespace:
    return SimpleNamespace(type="text", text=text, citations=[_cite(i) for i in cites] or None)


def _response(content: list[Any], stop: str = "end_turn") -> SimpleNamespace:
    usage = SimpleNamespace(input_tokens=10, output_tokens=5)
    return SimpleNamespace(stop_reason=stop, content=content, usage=usage, model=MODEL)


class FakeAnthropic:
    def __init__(self, item: Any) -> None:
        self.item = item
        self.requests: list[dict[str, Any]] = []
        self.options: dict[str, Any] = {}

    def with_options(self, **options: Any) -> Any:
        self.options = options
        return SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        if isinstance(self.item, BaseException):
            raise self.item
        return self.item


# --- build_request -----------------------------------------------------------------------------------------


def test_documents_one_per_section_in_order_with_citations_and_cache_on_last() -> None:
    content = _build()["messages"][0]["content"]
    docs = [b for b in content if b["type"] == "document"]
    assert [d["title"] for d in docs] == [s.title for s in CORPUS.sections]
    assert [d["source"]["data"] for d in docs] == [s.text for s in CORPUS.sections]
    assert all(d["citations"] == {"enabled": True} for d in docs)
    assert all(d["source"]["type"] == "text" and d["source"]["media_type"] == "text/plain" for d in docs)
    assert [("cache_control" in d) for d in docs] == [False, False, False, True]
    assert docs[-1]["cache_control"] == {"type": "ephemeral"}
    # documents come first
    assert [b["type"] for b in content[: len(docs)]] == ["document"] * len(docs)


def test_system_and_documents_are_the_same_for_two_questions() -> None:
    one = _build("first question?")
    two = _build("another one", (Turn("q", "a"),))
    n = len(CORPUS.sections)
    assert one["system"] == two["system"] == INSTRUCTIONS
    assert one["messages"][0]["content"][:n] == two["messages"][0]["content"][:n]


def test_facts_history_and_question_follow_the_documents() -> None:
    req = _build("Where is the thing?", (Turn("Earlier Q", "Earlier A"),))
    tail = req["messages"][0]["content"][len(CORPUS.sections) :]
    assert all(b["type"] == "text" for b in tail)
    assert tail[-1]["text"] == "Where is the thing?"
    facts_text, history_text = tail[0]["text"], tail[1]["text"]
    assert "shopping" in facts_text and "Sync is off" in facts_text and "ios-safari" in facts_text
    assert "sync-off" not in facts_text  # problems are shown by title
    assert "Earlier Q" in history_text and "Earlier A" in history_text


def test_no_history_block_without_history() -> None:
    tail = _build()["messages"][0]["content"][len(CORPUS.sections) :]
    assert len(tail) == 2
    assert "Earlier in this conversation" not in tail[0]["text"]


def test_model_settings() -> None:
    req = _build()
    assert req["model"] == MODEL
    assert req["max_tokens"] == 2000
    assert req["output_config"] == {"effort": "low"}
    for absent in ("fallbacks", "thinking", "temperature", "betas"):
        assert absent not in req


# --- decide ------------------------------------------------------------------------------------------------


def test_cited_text_is_an_answer_with_ids_in_first_cited_order_deduplicated() -> None:
    reply = decide(_response([_text("Tap it. ", 3, 0), _text("Then done.", 0, 3, 1)]), CORPUS)
    assert reply == HelpReply("answer", "Tap it. Then done.", ("import-failed", "shopping", "install"))


def test_thinking_blocks_are_ignored() -> None:
    thinking = SimpleNamespace(type="thinking", thinking="hmm", signature="x")
    reply = decide(_response([thinking, _text("Do this.", 0)]), CORPUS)
    assert reply.kind == "answer" and reply.text == "Do this."


def test_not_covered_alone_or_inside_text() -> None:
    assert decide(_response([_text("NOT_COVERED")]), CORPUS).kind == "not_covered"
    reply = decide(_response([_text("Sorry. NOT_COVERED", 0)]), CORPUS)
    assert reply == HelpReply("not_covered", "", ())


def test_uncited_text_is_not_covered() -> None:
    assert decide(_response([_text("A confident guess.")]), CORPUS).kind == "not_covered"


def test_out_of_range_citation_is_ignored() -> None:
    assert decide(_response([_text("Hi.", 0, 99)]), CORPUS).sections == ("shopping",)
    assert decide(_response([_text("Hi.", 99)]), CORPUS).kind == "not_covered"


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "pause_turn"])
def test_bad_stop_reasons_fail(stop: str) -> None:
    with pytest.raises(HelpFailed) as info:
        decide(_response([_text("Partial", 0)], stop), CORPUS)
    assert info.value.timeout is False


def test_empty_text_fails() -> None:
    with pytest.raises(HelpFailed):
        decide(_response([]), CORPUS)
    with pytest.raises(HelpFailed):
        decide(_response([_text("  ")]), CORPUS)


# --- ask ---------------------------------------------------------------------------------------------------


def test_ask_returns_the_reply_and_usage_and_calls_once_without_retries() -> None:
    resp = _response([_text("Do this.", 1)])
    client = FakeAnthropic(resp)
    reply, usage = ask(client, CORPUS, FACTS, (), "q?", model=MODEL, effort="low")
    assert reply == HelpReply("answer", "Do this.", ("install",))
    assert usage is resp.usage
    assert client.options == {"max_retries": 0}
    assert client.requests[0]["timeout"] == 20.0
    assert client.requests[0]["model"] == MODEL


def _request() -> httpx.Request:
    return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


def test_timeout_maps_to_helpfailed_timeout() -> None:
    client = FakeAnthropic(anthropic.APITimeoutError(request=_request()))
    with pytest.raises(HelpFailed) as info:
        ask(client, CORPUS, FACTS, (), "q?", model=MODEL, effort="low")
    assert info.value.timeout is True


def test_api_error_maps_to_helpfailed_and_logs_class_name_only(caplog: pytest.LogCaptureFixture) -> None:
    err = anthropic.InternalServerError(
        "boom SECRET-QUESTION", response=httpx.Response(500, request=_request()), body=None
    )
    client = FakeAnthropic(err)
    with caplog.at_level(logging.WARNING, logger=help_mod.logger.name):
        with pytest.raises(HelpFailed) as info:
            ask(client, CORPUS, FACTS, (), "SECRET-QUESTION", model=MODEL, effort="low")
    assert info.value.timeout is False
    assert "InternalServerError" in caplog.text
    assert "SECRET-QUESTION" not in caplog.text


def test_decide_failure_propagates_from_ask() -> None:
    client = FakeAnthropic(_response([_text("x", 0)], "refusal"))
    with pytest.raises(HelpFailed):
        ask(client, CORPUS, FACTS, (), "q?", model=MODEL, effort="low")


def test_a_billed_unusable_reply_carries_its_usage() -> None:
    response = _response([_text("x", 0)], "max_tokens")
    with pytest.raises(HelpFailed) as info:
        ask(FakeAnthropic(response), CORPUS, FACTS, (), "q?", model=MODEL, effort="low")
    assert info.value.usage is response.usage


def test_a_call_that_never_answered_carries_no_usage() -> None:
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    with pytest.raises(HelpFailed) as info:
        ask(FakeAnthropic(error), CORPUS, FACTS, (), "q?", model=MODEL, effort="low")
    assert info.value.usage is None
