"""The one call that writes a full recipe: its request, its answer and its failures (no network)."""

from __future__ import annotations

import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx
import pytest

from recipeparser import usage
from recipeparser.adapters.ai_search.agent import AgentFailed, AgentTimeout
from recipeparser.adapters.ai_search.full_recipe import INSTRUCTIONS, RAW_DRAFT_SCHEMA, write_full_recipe
from recipeparser.core.convention import Convention
from recipeparser.core.full_recipe import (
    FullRecipeUnusable,
    RawDraft,
    RawLeftOut,
    RawLine,
    SourceRecipe,
    check_draft,
)
from tests.unit.test_search_endpoint import FakeAnthropic

MODEL = "claude-opus-5-5"
INSTRUCTIONS_SHA256 = "91d922f6bf1816edbe962a810d63e008ada12588960a71c25e8810e70265caa5"
ORIGINAL = SourceRecipe(
    title="Plain lentil bake",
    ingredients=["For the bake", "", "2 cups lentils"],
    steps=["Bake for 30 minutes."],
    notes="Keeps for a day.",
    servings="4",
    prep_time="10 minutes",
    cook_time="30 minutes",
    conv=Convention("en", "US"),
)
VARIATION = SourceRecipe(
    title="Lentil bake with cumin",
    ingredients=["1 teaspoon cumin"],
    steps=["Make Plain lentil bake.", "Stir in the cumin."],
    notes="",
    servings="",
    prep_time="",
    cook_time="",
    conv=Convention("en", "US"),
)
SHOWN = """\
ORIGINAL
Title: Plain lentil bake
Servings: 4  Prep: 10 minutes  Cook: 30 minutes
OI1: For the bake
OI3: 2 cups lentils
OS1: Bake for 30 minutes.
Notes: Keeps for a day.

VARIATION
Title: Lentil bake with cumin
Servings:   Prep:   Cook: \n\
VI1: 1 teaspoon cumin
VS1: Make Plain lentil bake.
VS2: Stir in the cumin.
Notes: """


def _line(text: str, *sources: str, mark: str = "same") -> dict[str, Any]:
    return {"text": text, "from": list(sources), "mark": mark, "factor": "1", "was": ""}


ANSWER: dict[str, Any] = {
    "ingredients": [_line("", "OI1"), _line("", "OI3"), _line("1 teaspoon cumin", "VI1", mark="added")],
    "steps": [_line("Stir in the cumin.", "VS2", mark="added"), _line("", "OS1", "VS1")],
    "left_out": [],
    "gaps": ["Neither recipe gives the oven temperature."],
    "servings": "4",
    "prep_time": "10 minutes",
    "cook_time": "30 minutes",
}


class RecordingAnthropic(FakeAnthropic):
    """The endpoint tests' client, which also keeps the options each call was made with."""

    def __init__(self, item: Any) -> None:
        super().__init__([item])
        self.options: list[dict[str, Any]] = []

    def with_options(self, **options: Any) -> Any:
        self.options.append(options)
        return super().with_options(**options)


def _response(text: str | None, stop: str = "end_turn") -> SimpleNamespace:
    content = [SimpleNamespace(type="thinking", thinking="hm", signature="sig")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    used = SimpleNamespace(
        input_tokens=100, output_tokens=20, cache_creation_input_tokens=30, cache_read_input_tokens=50
    )
    return SimpleNamespace(stop_reason=stop, content=content, model="claude-served", usage=used)


def _write(item: Any) -> tuple[RawDraft, RecordingAnthropic]:
    client = RecordingAnthropic(item)
    return write_full_recipe(client, ORIGINAL, VARIATION, model=MODEL, timeout=120.0), client


def _http_request() -> httpx.Request:
    return httpx.Request("POST", "https://api.anthropic.com/v1/messages")


# --- the request -------------------------------------------------------------------------------------------


def test_the_call_is_made_once_with_these_settings_and_no_tools() -> None:
    _, client = _write(_response(json.dumps(ANSWER)))
    assert client.options == [{"max_retries": 0}]
    assert client.requests == [
        {
            "model": MODEL,
            "max_tokens": 32_000,
            "system": INSTRUCTIONS,
            "messages": [{"role": "user", "content": SHOWN}],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": RAW_DRAFT_SCHEMA}},
            "betas": ["server-side-fallback-2026-07-01"],
            "fallbacks": "default",
            "timeout": 120.0,
        }
    ]


def test_the_schema_asks_for_every_field_the_answer_is_read_into() -> None:
    def closed(schema: dict[str, Any], model: type[Any]) -> None:
        names = [field.alias or name for name, field in model.model_fields.items()]
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"]) == names

    parts = RAW_DRAFT_SCHEMA["properties"]
    closed(RAW_DRAFT_SCHEMA, RawDraft)
    closed(parts["ingredients"]["items"], RawLine)
    closed(parts["steps"]["items"], RawLine)
    closed(parts["left_out"]["items"], RawLeftOut)
    assert parts["steps"]["items"]["properties"]["mark"]["enum"] == ["same", "added", "changed"]


def test_an_unchanged_line_is_asked_for_without_its_words() -> None:
    assert (
        'A line you do not change is marked "same" with an empty "text", and "from" names exactly one line of '
        "ORIGINAL; the program copies that line's words. It may also name the VARIATION lines it answers."
    ) in INSTRUCTIONS
    assert (
        'mark: "same" (the original\'s line unchanged: "text" is empty and "from" names exactly that one line of '
        "ORIGINAL, and may also name the VARIATION lines it answers)"
    ) in INSTRUCTIONS
    assert "Keep the wording of a line" not in INSTRUCTIONS


def test_every_other_line_is_asked_for_in_full_with_its_sum_done() -> None:
    """Two of the 11 known variations came back with "" for a multiplied line before this was said."""
    assert (
        '- text: for "added" and "changed", the whole line as the cook will read it, with its amount already '
        'multiplied when "factor" is not "1"; never "". The program fills in the words of "same" lines only.'
    ) in INSTRUCTIONS


def test_words_the_cook_reads_name_each_recipe_by_its_title() -> None:
    assert (
        'In "was", "reason" and gaps, call each recipe by its title. Never write "the original", "the variation" '
        "or a line id."
    ) in INSTRUCTIONS


def test_the_wording_does_not_change_unnoticed() -> None:
    assert hashlib.sha256(INSTRUCTIONS.encode()).hexdigest() == INSTRUCTIONS_SHA256, (
        "INSTRUCTIONS changed: run the paid check again (scripts/full_recipe_goldens.py), then set the new hash"
    )


# --- the answer --------------------------------------------------------------------------------------------


def test_the_answer_comes_back_as_it_was_given_and_passes_the_rules() -> None:
    raw, _ = _write(_response(json.dumps(ANSWER)))
    assert raw == RawDraft.model_validate(ANSWER)
    draft = check_draft(raw, ORIGINAL, VARIATION)
    assert [line["text"] for line in draft["ingredients"]] == ["For the bake", "2 cups lentils", "1 teaspoon cumin"]
    assert draft["checks"] == []


@pytest.mark.parametrize("stop", ["refusal", "max_tokens", "pause_turn", "tool_use", "stop_sequence"])
def test_an_answer_that_did_not_end_is_never_a_draft(stop: str) -> None:
    with pytest.raises(AgentFailed, match=stop):
        _write(_response(json.dumps(ANSWER), stop))


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        json.dumps(ANSWER)[:-20],
        json.dumps({k: v for k, v in ANSWER.items() if k != "gaps"}),
        json.dumps({**ANSWER, "steps": [_line("Stir.", "VS2", mark="new")]}),
    ],
    ids=["no text", "empty", "cut off", "a field missing", "an unknown mark"],
)
def test_an_answer_that_cannot_be_read_is_unusable(text: str | None) -> None:
    with pytest.raises(FullRecipeUnusable):
        _write(_response(text))


def test_a_timeout_and_an_api_error_are_told_apart() -> None:
    with pytest.raises(AgentTimeout):
        _write(anthropic.APITimeoutError(request=_http_request()))
    with pytest.raises(AgentFailed, match="APIConnectionError"):
        _write(anthropic.APIConnectionError(request=_http_request()))


# --- usage and logs ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "stop"),
    [(json.dumps(ANSWER), "end_turn"), ("not json", "end_turn"), ("", "refusal")],
    ids=["a draft", "unusable", "refused"],
)
def test_every_answer_is_recorded_as_step_write(text: str, stop: str) -> None:
    with usage.attributed("cook-a", "full_recipe", get_client=lambda: None) as ctx:
        try:
            _write(_response(text, stop))
        except (AgentFailed, FullRecipeUnusable):
            pass  # billed all the same
        records = ctx.snapshot()
    assert [(r["action"], r["step"], r["model"], r["prompt_tokens"], r["output_tokens"]) for r in records] == [
        ("full_recipe", "write", "claude-served", 180, 20)
    ]


@pytest.mark.parametrize(
    "item",
    [
        _response(json.dumps(ANSWER)),
        _response(json.dumps({**ANSWER, "gaps": "2 cups lentils"})),
        _response("2 cups lentils"),
        _response("2 cups lentils", "refusal"),
        anthropic.BadRequestError(
            "2 cups lentils", response=httpx.Response(400, request=_http_request()), body={"m": "2 cups lentils"}
        ),
    ],
    ids=["a draft", "does not fit", "not json", "refused", "api error"],
)
def test_no_recipe_text_reaches_the_log(item: Any, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    try:
        _write(item)
    except (AgentFailed, FullRecipeUnusable):
        # The endpoint's worker logs a failure with its traceback, causes included.
        logging.getLogger("worker").error("full recipe failed", exc_info=True)
    assert "lentil" not in caplog.text.lower()
