"""Truncated-reply retry (spec 4.1). No real API calls — the client is a stub."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from recipeparser.config import EXTRACTION_MAX_OUTPUT_TOKENS
from recipeparser.exceptions import ExtractionParseError
from recipeparser.gemini import extract_recipe_from_text, extract_recipes

VALID = '{"recipes": []}'
TRUNCATED = '{"recipes": [{"title": "Half a rec'


def _client(*replies: str) -> MagicMock:
    """A stub genai client whose generate_content returns each reply in turn."""
    client = MagicMock()
    responses = [
        SimpleNamespace(
            text=r,
            candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")],
        )
        for r in replies
    ]
    client.models.generate_content.side_effect = responses
    return client


def test_truncated_reply_is_retried_and_the_retry_wins(monkeypatch):
    monkeypatch.setattr("recipeparser.gemini.time.sleep", lambda _s: None)
    client = _client(TRUNCATED, VALID)

    result = extract_recipes("some chunk text", client)

    assert result.recipes == []
    assert client.models.generate_content.call_count == 2


def test_every_attempt_unparseable_raises_with_the_finish_reason(monkeypatch):
    monkeypatch.setattr("recipeparser.gemini.time.sleep", lambda _s: None)
    client = _client(TRUNCATED, TRUNCATED, TRUNCATED)

    with pytest.raises(ExtractionParseError) as excinfo:
        extract_recipes("some chunk text", client)

    assert "MAX_TOKENS" in str(excinfo.value)
    assert client.models.generate_content.call_count == 3


def test_an_empty_reply_is_retried_too(monkeypatch):
    monkeypatch.setattr("recipeparser.gemini.time.sleep", lambda _s: None)
    client = _client("", VALID)

    result = extract_recipes("some chunk text", client)

    assert result.recipes == []
    assert client.models.generate_content.call_count == 2


def _limits(client: MagicMock) -> list[int | None]:
    """The reply limit each call was sent with, in order; None is the model's own."""
    return [c.kwargs["config"].get("max_output_tokens") for c in client.models.generate_content.call_args_list]


@pytest.mark.parametrize("ask", [extract_recipes, extract_recipe_from_text])
def test_the_first_call_limits_the_length_of_the_reply(ask):
    client = _client(VALID)

    ask("some chunk text", client)

    assert _limits(client) == [EXTRACTION_MAX_OUTPUT_TOKENS]


@pytest.mark.parametrize("ask", [extract_recipes, extract_recipe_from_text])
def test_the_last_try_is_not_limited_so_a_chunk_that_needs_a_longer_reply_gets_one_try(ask, monkeypatch):
    monkeypatch.setattr("recipeparser.gemini.time.sleep", lambda _s: None)
    client = _client(TRUNCATED, TRUNCATED, VALID)

    result = ask("some chunk text", client)

    assert result.recipes == []
    assert _limits(client) == [EXTRACTION_MAX_OUTPUT_TOKENS, EXTRACTION_MAX_OUTPUT_TOKENS, None]


def test_the_limit_leaves_room_for_the_longest_reply_seen():
    """9,119 tokens, the longest good reply of 4,851 in ai_usage (2026-10-17 to 2026-12-29)."""
    assert EXTRACTION_MAX_OUTPUT_TOKENS >= 9_119 * 1.5
