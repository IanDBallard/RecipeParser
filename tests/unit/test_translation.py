"""The translation call: what it sends, what it accepts back, and that no recipe text reaches an error or a log."""
import json
import logging
from types import SimpleNamespace
from unittest.mock import create_autospec

import httpx
import pytest
from google.genai import errors as genai_errors

from recipeparser import gemini, usage
from recipeparser.core import translation
from recipeparser.exceptions import (
    AiPaymentRequiredError,
    DailyQuotaExhaustedError,
    JobCancelledError,
    ModelCallError,
    ModelUnavailableError,
    TranslationShapeError,
)

MARKER = "zqxjvmarker"

TEXT = {
    "title": "Spaghetti aglio e olio",
    "ingredient_lines": ["2 cucchiai olio", "", "3 spicchi d'aglio"],
    "direction_steps": ["Cuocere 10 minuti.", "Servire."],
    "notes": None,
    "description": "",
    "prep_note": "Prep 5 minuti",
    "cook_note": None,
    "servings_note": None,
    "nutritional_info": None,
    "difficulty": "facile",
}
REPLY = {
    "title": "Spaghetti Aglio e Olio",
    "ingredient_lines": ["2 tablespoons oil", "3 cloves of garlic"],
    "direction_steps": ["Cook 10 minutes.", "Serve."],
    "prep_note": "Prep 5 minutes",
    "difficulty": "easy",
}


class FakeClient:
    """A client whose ``models.generate_content`` answers ``reply`` (or raises it) and keeps what it was asked."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, *, model, contents, config):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if isinstance(self.reply, BaseException):
            raise self.reply
        text = self.reply if isinstance(self.reply, str) else json.dumps(self.reply)
        return SimpleNamespace(text=text, usage_metadata=None)


def run(reply, text=TEXT):
    client = FakeClient(reply)
    return translation.translate_recipe(text, "it", "en", client), client


def test_translates_and_returns_every_key_in_shape():
    out, client = run(REPLY)
    assert list(out) == list(TEXT)
    assert out["title"] == "Spaghetti Aglio e Olio"
    assert out["ingredient_lines"] == ["2 tablespoons oil", "", "3 cloves of garlic"]
    assert out["direction_steps"] == ["Cook 10 minutes.", "Serve."]
    assert out["notes"] is None and out["description"] == "" and out["cook_note"] is None
    assert len(client.calls) == 1


def test_only_what_needs_translating_is_sent():
    _, client = run(REPLY)
    sent = client.calls[0]
    schema = sent["config"]["response_json_schema"]
    assert set(schema["properties"]) == set(REPLY) and set(schema["required"]) == set(REPLY)
    assert schema["properties"]["ingredient_lines"]["type"] == "array"
    assert "3 spicchi d'aglio" in sent["contents"] and "notes" not in sent["contents"]


def test_nothing_to_translate_makes_no_call():
    blank = {"title": None, "ingredient_lines": ["", "  "], "direction_steps": [], "notes": " "}
    out, client = run(REPLY, blank)
    assert out == blank and client.calls == []


def test_one_usage_record_is_made_inside_an_attribution():
    client = FakeClient(REPLY)
    with usage.attributed("u1", "translate", "j1", get_client=lambda: None) as ctx:
        translation.translate_recipe(TEXT, "it", "en", client)
        rows = ctx.snapshot()
    assert [(r["action"], r["step"]) for r in rows] == [("translate", "translate")]


@pytest.mark.parametrize("mutate", [
    lambda r: {**r, "extra": "x"},
    lambda r: {k: v for k, v in r.items() if k != "title"},
    lambda r: {**r, "direction_steps": ["Cook."]},
    lambda r: {**r, "direction_steps": ["a", "b", "c"]},
    lambda r: {**r, "title": "  "},
    lambda r: {**r, "title": ""},
    lambda r: {**r, "direction_steps": ["Cook.", 3]},
    lambda r: {**r, "direction_steps": ["Cook.", " "]},
    lambda r: {**r, "title": 5},
    lambda r: {**r, "direction_steps": "Cook. Serve."},
    lambda r: [r],
])
def test_a_reply_of_the_wrong_shape_is_refused(mutate):
    with pytest.raises(TranslationShapeError):
        run(mutate(REPLY))


@pytest.mark.parametrize("reply", ["", "not json", "null", "[]"])
def test_an_empty_or_unreadable_reply_is_refused(reply):
    with pytest.raises(TranslationShapeError):
        run(reply)


@pytest.mark.parametrize("bad", [5, True, {"a": 1}, ["ok", 3], ("a",), [["a"]]])
def test_an_original_of_an_unknown_shape_is_refused_before_a_call(bad):
    client = FakeClient(REPLY)
    with pytest.raises(TranslationShapeError):
        translation.translate_recipe({**TEXT, "notes": bad}, "it", "en", client)
    assert client.calls == []


@pytest.mark.parametrize("exc", [
    DailyQuotaExhaustedError(3600), AiPaymentRequiredError(), JobCancelledError("stop"),
])
def test_quota_payment_and_cancel_pass_through(exc):
    with pytest.raises(type(exc)):
        run(exc)


@pytest.mark.parametrize("exc", [
    genai_errors.ClientError(400, {"error": {"code": 400, "message": MARKER, "status": "INVALID_ARGUMENT"}}),
    httpx.ConnectError(MARKER),
])
def test_an_api_or_transport_error_is_a_model_call_error_naming_its_type_only(exc):
    with pytest.raises(ModelCallError) as caught:
        run(exc)
    assert str(caught.value) == type(exc).__name__


@pytest.mark.parametrize("exc", [
    genai_errors.ClientError(400, {"error": {"code": 400, "message": MARKER, "status": "INVALID_ARGUMENT"}}),
    httpx.ReadTimeout(MARKER),
    httpx.ConnectError(MARKER),
])
def test_a_refused_or_timed_out_call_is_not_unavailable(exc):
    with pytest.raises(ModelCallError) as caught:
        run(exc)
    assert not isinstance(caught.value, ModelUnavailableError)


@pytest.mark.parametrize("exc", [
    genai_errors.ServerError(503, {"error": {"code": 503, "message": MARKER, "status": "UNAVAILABLE"}}),
    genai_errors.ServerError(500, {"error": {"code": 500, "message": MARKER, "status": "INTERNAL"}}),
    genai_errors.ClientError(429, {"error": {"code": 429, "message": MARKER, "status": "RESOURCE_EXHAUSTED"}}),
])
def test_a_service_that_still_will_not_answer_once_the_backoff_gives_up_is_unavailable(exc, monkeypatch):
    monkeypatch.setattr(gemini.time, "sleep", lambda _secs: None)
    client = FakeClient(exc)
    with pytest.raises(ModelUnavailableError) as caught:
        translation.translate_recipe(TEXT, "it", "en", client)
    assert str(caught.value) == type(exc).__name__
    assert caught.value.__cause__ is None and caught.value.__suppress_context__  # no traceback shows the cause
    assert len(client.calls) > 1  # the ladder was climbed first


def _everything_in(exc):
    seen = []
    while exc is not None:
        seen.append(f"{exc} {exc.args!r}")
        exc = exc.__cause__ or exc.__context__
    return " ".join(seen)


@pytest.mark.parametrize("reply", [
    f'{{"title": "{MARKER}"',
    json.dumps({**REPLY, "extra": MARKER}),
    json.dumps({**REPLY, "title": 5, "notes": MARKER}),
    json.dumps({**REPLY, "direction_steps": [MARKER]}),
    json.dumps({**REPLY, "title": MARKER, "direction_steps": [MARKER, 3]}),
    MARKER,
])
def test_no_error_or_log_holds_the_recipe_or_the_reply(reply, caplog):
    text = {**TEXT, "title": f"{MARKER} soup"}
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(TranslationShapeError) as caught:
            run(reply, text)
    assert MARKER not in _everything_in(caught.value)
    assert MARKER not in " ".join(r.getMessage() + repr(r.args) for r in caplog.records)


def test_a_bad_original_does_not_quote_itself():
    with pytest.raises(TranslationShapeError) as caught:
        translation.translate_recipe({**TEXT, "notes": {MARKER: 1}}, "it", "en", FakeClient(REPLY))
    assert MARKER not in _everything_in(caught.value)


def test_the_limiter_takes_a_slot_once_per_call():
    from recipeparser.core.rate_limiter import GlobalRateLimiter

    limiter = create_autospec(GlobalRateLimiter, instance=True)
    translation.translate_recipe(TEXT, "it", "en", FakeClient(REPLY), limiter=limiter)
    limiter.wait_then_record_start.assert_called_once_with()


def test_the_prompt_names_both_languages_and_states_the_rules():
    prompt = translation.build_translation_prompt({"title": "Uova"}, "it", "en").lower()
    assert "italian" in prompt and "english" in prompt
    for rule in ("reorder", "dish", "number", "unit", "article", "half", "instruction"):
        assert rule in prompt
    assert "uova" in prompt


def test_the_schema_holds_no_additional_properties_at_any_depth():
    # The Gemini API rejects a schema that names it (gemini._strip_additional_properties).
    _, client = run(REPLY)

    def keys(node):
        if isinstance(node, dict):
            for key, value in node.items():
                yield key
                yield from keys(value)
        elif isinstance(node, list):
            for value in node:
                yield from keys(value)

    assert "additionalProperties" not in set(keys(client.calls[0]["config"]))
