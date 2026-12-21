"""POST /assist/ask (Help answers, Task 4): validate, gate, filter, ask, record, reply.

Every collaborator is a fake: no live project, no Anthropic call, no network.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import anthropic
import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.testclient import TestClient

from recipeparser.adapters import api, help_api
from recipeparser.adapters.ai_gate import PAUSED_DETAIL, AiGate
from recipeparser.adapters.help_corpus import Corpus, parse_corpus

MODEL = "claude-haiku-5-5"
SUB = "11111111-1111-1111-1111-111111111111"
PAYLOAD = {"sub": SUB, "role": "authenticated", "aud": "authenticated", "email": "cook@example.com"}
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "help_corpus.json"
CORPUS = parse_corpus(json.loads(FIXTURE.read_text(encoding="utf-8")))
BODY = {"question": "How do I add an item?", "screen": "shopping"}
AUTH = {"Authorization": "Bearer t"}
UNAVAILABLE = "Help can't answer questions right now."
FAILED = "Help couldn't answer that just now. Try again."
SECRET_Q = "zebra-marmalade"
SECRET_HISTORY = "quokka-chutney"


@pytest.fixture(autouse=True)
def _no_live_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_READER_DATABASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


# -- fakes ----------------------------------------------------------------------------------------


def _usage() -> SimpleNamespace:
    return SimpleNamespace(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0, cache_read_input_tokens=0)


def _cite(index: int) -> SimpleNamespace:
    return SimpleNamespace(type="char_location", document_index=index)


def _answer(text: str = "Tap Add.", index: int = 0) -> SimpleNamespace:
    block = SimpleNamespace(type="text", text=text, citations=[_cite(index)])
    return SimpleNamespace(stop_reason="end_turn", content=[block], model=MODEL, usage=_usage())


def _not_covered() -> SimpleNamespace:
    block = SimpleNamespace(type="text", text="NOT_COVERED", citations=None)
    return SimpleNamespace(stop_reason="end_turn", content=[block], model=MODEL, usage=_usage())


class FakeAnthropic:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []

    @property
    def calls(self) -> int:
        return len(self.requests)

    def with_options(self, **_: Any) -> Any:
        return SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class FakeCorpus:
    def __init__(self, corpus: Any = CORPUS) -> None:
        self.corpus = corpus
        self.gets = 0

    def get(self) -> Any:
        self.gets += 1
        return self.corpus


def _supabase(*, paused: bool = False, exempt: bool = False) -> MagicMock:
    sb = MagicMock()

    def table(name: str) -> MagicMock:
        q = MagicMock()
        data = (
            [{"paused": paused}]
            if name == "ai_settings"
            else [{"recipe_cap": 10, "exempt": exempt, "allowance_left": None if exempt else 10}]
        )
        q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = data
        return q

    sb.table.side_effect = table
    return sb


_bearer = HTTPBearer(auto_error=False)


def _verify(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict[str, Any]:
    if credentials is None:
        raise HTTPException(401, detail="Missing bearer token")
    return dict(PAYLOAD)


def _app(
    *,
    client: Any = "default",
    corpus: Any = "default",
    gate: AiGate | None = None,
) -> tuple[TestClient, dict[str, Any]]:
    state: dict[str, Any] = {
        "client": FakeAnthropic([_answer()]) if client == "default" else client,
        "corpus": FakeCorpus() if corpus == "default" else corpus,
        "gate": gate or AiGate(lambda: _supabase()),
    }
    app = FastAPI()
    app.include_router(
        help_api.build_router(
            _verify,
            state["gate"],
            lambda: state["client"],
            lambda: state["corpus"],
            lambda: None,
            model=MODEL,
            effort="low",
        )
    )
    return TestClient(app, raise_server_exceptions=False), state


def _post(tc: TestClient, **change: Any) -> httpx.Response:
    return tc.post("/assist/ask", json={**BODY, **change}, headers=AUTH)


def _slots(gate: AiGate) -> int:
    return len(gate.limits._hour["help"][SUB])


def _spy_usage(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, list[dict[str, Any]]]]:
    captured: list[tuple[str, str, list[dict[str, Any]]]] = []
    real = help_api.usage.attributed

    @contextmanager
    def spy(user_id: str, action: Any, job_id: Any = None, *, get_client: Any) -> Any:
        with real(user_id, action, job_id, get_client=get_client) as ctx:
            try:
                yield ctx
            finally:
                captured.append((user_id, action, ctx.snapshot()))

    monkeypatch.setattr(help_api.usage, "attributed", spy)
    return captured


# -- refusals before the model --------------------------------------------------------------------


def test_requires_jwt() -> None:
    tc, _ = _app()
    assert tc.post("/assist/ask", json=BODY).status_code == 401


_TURN = {"question": "q", "answer": "a"}


@pytest.mark.parametrize(
    "change",
    [
        {"question": ""},
        {"question": "x" * 501},
        {"history": [_TURN] * 6},
        {"history": [{"question": "", "answer": "a"}]},
        {"history": [{"question": "q", "answer": "a" * 2001}]},
        {"history": [{"question": "q", "answer": "a", "extra": 1}]},
        {"problems": ["p"] * 6},
        {"problems": ["p" * 61]},
        {"screen": ""},
        {"screen": "s" * 41},
        {"os": ""},
        {"browser": "b" * 41},
        {"installed": "maybe"},
        {"surprise": True},
    ],
)
def test_validation_422(change: dict[str, Any]) -> None:
    client = FakeAnthropic([])
    tc, state = _app(client=client)
    assert _post(tc, **change).status_code == 422
    assert client.calls == 0 and _slots(state["gate"]) == 0


def test_bounds_at_the_limit_are_accepted() -> None:
    client = FakeAnthropic([_answer()])
    tc, _ = _app(client=client)
    resp = _post(
        tc,
        question="x" * 500,
        history=[{"question": "q" * 500, "answer": "a" * 2000}] * 5,
        problems=["p"] * 5,
        os="o" * 40,
        browser="b" * 40,
        installed=True,
    )
    assert resp.status_code == 200


@pytest.mark.parametrize("missing", ["client", "corpus_source", "corpus"])
def test_not_configured_503_spends_no_slot(missing: str) -> None:
    gate = AiGate(lambda: _supabase())
    kwargs: dict[str, Any] = {"gate": gate}
    if missing == "client":
        kwargs["client"] = None
    elif missing == "corpus_source":
        kwargs["corpus"] = None
    else:
        kwargs["corpus"] = FakeCorpus(None)
    tc, _ = _app(**kwargs)
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (503, UNAVAILABLE)
    assert _slots(gate) == 0


def test_a_guide_with_no_sections_is_no_usable_guide() -> None:
    gate = AiGate(lambda: _supabase())
    empty = Corpus("1", (), frozenset(), frozenset(), frozenset())
    client = FakeAnthropic([])
    tc, _ = _app(client=client, corpus=FakeCorpus(empty), gate=gate)
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (503, UNAVAILABLE)
    assert _slots(gate) == 0 and client.calls == 0


def test_paused_503() -> None:
    client = FakeAnthropic([])
    tc, _ = _app(client=client, gate=AiGate(lambda: _supabase(paused=True)))
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (503, PAUSED_DETAIL)
    assert client.calls == 0


def test_the_twenty_first_question_in_an_hour_is_429() -> None:
    client = FakeAnthropic([_answer() for _ in range(20)])
    tc, _ = _app(client=client)
    for _ in range(20):
        assert _post(tc).status_code == 200
    resp = _post(tc)
    assert resp.status_code == 429
    assert resp.json()["detail"].startswith("You can ask Help again in ")
    assert int(resp.headers["Retry-After"]) > 0
    assert client.calls == 20


def test_the_owner_is_not_limited() -> None:
    client = FakeAnthropic([_answer() for _ in range(21)])
    tc, _ = _app(client=client, gate=AiGate(lambda: _supabase(exempt=True)))
    assert [_post(tc).status_code for _ in range(21)] == [200] * 21


# -- replies --------------------------------------------------------------------------------------


def test_an_answer_reply() -> None:
    tc, _ = _app(client=FakeAnthropic([_answer("Tap Add.", index=0)]))
    resp = _post(tc)
    assert resp.status_code == 200
    assert resp.json() == {"kind": "answer", "text": "Tap Add.", "sections": ["shopping"]}


def test_a_not_covered_reply() -> None:
    tc, _ = _app(client=FakeAnthropic([_not_covered()]))
    resp = _post(tc)
    assert (resp.status_code, resp.json()) == (200, {"kind": "not_covered"})


def test_the_model_request_carries_the_model_effort_and_question() -> None:
    client = FakeAnthropic([_answer()])
    tc, _ = _app(client=client)
    _post(tc, history=[{"question": "earlier", "answer": "before"}])
    request = client.requests[0]
    assert request["model"] == MODEL
    assert request["output_config"] == {"effort": "low"}
    texts = [b["text"] for b in request["messages"][0]["content"] if b["type"] == "text"]
    assert texts[-1] == BODY["question"]
    assert any("earlier" in t and "before" in t for t in texts)


@pytest.mark.parametrize(
    "error",
    [
        anthropic.APITimeoutError(request=httpx.Request("POST", "https://x")),
        anthropic.APIConnectionError(request=httpx.Request("POST", "https://x")),
    ],
)
def test_a_failure_or_a_timeout_is_502_with_one_sentence(error: Exception) -> None:
    tc, _ = _app(client=FakeAnthropic([error]))
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (502, FAILED)


def test_an_unusable_reply_is_502() -> None:
    refused = SimpleNamespace(stop_reason="refusal", content=[], model=MODEL, usage=_usage())
    tc, _ = _app(client=FakeAnthropic([refused]))
    assert _post(tc).status_code == 502


# -- drop, don't trust ----------------------------------------------------------------------------


def _facts_text(client: FakeAnthropic) -> str:
    content = client.requests[0]["messages"][0]["content"]
    return next(b["text"] for b in content if b["type"] == "text" and b["text"].startswith("What Cayenne knows"))


def test_a_listed_screen_os_browser_and_problem_are_kept() -> None:
    client = FakeAnthropic([_answer()])
    tc, _ = _app(client=client)
    _post(tc, os="ios", browser="ios-safari", problems=["sync-off"], installed=True)
    text = _facts_text(client)
    assert "Screen: shopping" in text and "ios, browser ios-safari" in text and "yes" in text
    assert CORPUS.sections[2].title in text


def test_unlisted_values_are_dropped_and_logged_by_field_name_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    captured = _spy_usage(monkeypatch)
    client = FakeAnthropic([_answer()])
    tc, _ = _app(client=client)
    with caplog.at_level("INFO", logger="recipeparser"):
        resp = _post(
            tc,
            screen="mooncake-screen",
            os="beos-os",
            browser="lynx-browser",
            problems=["shopping", "nonsense-problem", "sync-off"],
        )
    assert resp.status_code == 200
    text = _facts_text(client)
    assert "Screen: unknown" in text
    assert "beos-os" not in text and "lynx-browser" not in text and "nonsense-problem" not in text
    assert "Device: unknown, browser unknown" in text
    assert CORPUS.sections[3 - 1].title in text  # sync-off kept
    assert CORPUS.sections[0].title not in text.split("Problems showing now:")[1].split("\n")[0]  # a guide id
    assert [r["step"] for r in captured[0][2]] == ["answer:unknown"]
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("recipeparser")]
    dropped = next(m for m in ours if m.startswith("help ask dropped="))
    assert dropped == "help ask dropped=screen,problems,os,browser"
    assert not any(v in m for m in ours for v in ("mooncake-screen", "beos-os", "lynx-browser", "nonsense-problem"))


def test_a_clean_request_logs_no_dropped_line(caplog: pytest.LogCaptureFixture) -> None:
    tc, _ = _app()
    with caplog.at_level("INFO", logger="recipeparser"):
        _post(tc)
    assert not any("dropped" in r.getMessage() for r in caplog.records)


# -- usage and the log line -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("script", "step"),
    [
        ([_answer()], "answer:shopping"),
        ([_not_covered()], "not_covered:shopping"),
        ([anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))], "failed:shopping"),
    ],
)
def test_usage_rows(monkeypatch: pytest.MonkeyPatch, script: list[Any], step: str) -> None:
    captured = _spy_usage(monkeypatch)
    tc, _ = _app(client=FakeAnthropic(script))
    _post(tc)
    assert len(captured) == 1
    user_id, action, rows = captured[0]
    assert (user_id, action) == (SUB, "help")
    assert [(r["step"], r["model"]) for r in rows] == [(step, MODEL)]


def test_the_summary_line(caplog: pytest.LogCaptureFixture) -> None:
    tc, _ = _app()
    with caplog.at_level("INFO", logger="recipeparser"):
        _post(tc)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("help ask user="))
    assert line.startswith(f"help ask user={SUB} result=answer screen=shopping tokens=120 duration_ms=")


def test_the_summary_line_counts_cache_tokens_like_the_usage_row(caplog: pytest.LogCaptureFixture) -> None:
    response = _answer()
    response.usage = SimpleNamespace(
        input_tokens=100, output_tokens=20, cache_creation_input_tokens=300, cache_read_input_tokens=4000
    )
    tc, _ = _app(client=FakeAnthropic([response]))
    with caplog.at_level("INFO", logger="recipeparser"):
        _post(tc)
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("help ask user="))
    assert " tokens=4420 " in line


def test_repeated_problems_are_not_a_drop(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeAnthropic([_answer()])
    tc, _ = _app(client=client)
    with caplog.at_level("INFO", logger="recipeparser"):
        _post(tc, problems=["sync-off", "sync-off"])
    assert not any("dropped" in r.getMessage() for r in caplog.records)
    assert "Problems showing now: Sync is off\n" in _facts_text(client)


def test_a_billed_unusable_reply_records_its_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[tuple[str, object]] = []
    monkeypatch.setattr(help_api.usage, "record_claude", lambda step, model, u: rows.append((step, u)))
    refused = SimpleNamespace(stop_reason="max_tokens", content=[], model=MODEL, usage=_usage())
    tc, _ = _app(client=FakeAnthropic([refused]))
    assert _post(tc).status_code == 502
    assert rows == [("failed:shopping", refused.usage)]


def test_an_unexpected_failure_still_records_a_row_and_logs_one_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    captured = _spy_usage(monkeypatch)
    broken = SimpleNamespace(content=[], model=MODEL, usage=_usage())  # no stop_reason
    tc, _ = _app(client=FakeAnthropic([broken]))
    with caplog.at_level("DEBUG", logger="recipeparser"):
        resp = _post(tc, question=SECRET_Q)
    assert resp.status_code == 500
    assert captured[0][1] == "help"
    assert [(r["step"], r["model"]) for r in captured[0][2]] == [("failed:shopping", MODEL)]
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("recipeparser")]
    lines = [m for m in ours if m.startswith("help ask user=")]
    assert len(lines) == 1 and "result=failed screen=shopping tokens=0 " in lines[0]
    assert not any(SECRET_Q in m for m in ours)
    assert SECRET_Q not in json.dumps(captured, default=str)


def test_a_failure_logs_zero_tokens_and_no_traceback(caplog: pytest.LogCaptureFixture) -> None:
    error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://x"))
    tc, _ = _app(client=FakeAnthropic([error]))
    with caplog.at_level("INFO", logger="recipeparser"):
        _post(tc)
    ours = [r for r in caplog.records if r.name.startswith("recipeparser.adapters.help_api")]
    line = next(r for r in ours if r.getMessage().startswith("help ask user="))
    assert "result=failed screen=shopping tokens=0 " in line.getMessage()
    assert all(r.exc_info is None for r in ours)


# -- privacy --------------------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["answer", "not_covered", "502", "timeout"])
def test_no_question_or_history_in_any_log_or_usage_row(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, outcome: str
) -> None:
    captured = _spy_usage(monkeypatch)
    request = httpx.Request("POST", "https://x")
    script = {
        "answer": _answer(),
        "not_covered": _not_covered(),
        "502": anthropic.APIConnectionError(request=request),
        "timeout": anthropic.APITimeoutError(request=request),
    }[outcome]
    tc, _ = _app(client=FakeAnthropic([script]))
    with caplog.at_level("DEBUG", logger="recipeparser"):
        _post(tc, question=SECRET_Q, history=[{"question": SECRET_HISTORY, "answer": SECRET_HISTORY}])
    ours = [r for r in caplog.records if r.name.startswith("recipeparser")]
    for record in ours:
        text = record.getMessage() + (str(record.exc_info[1]) if record.exc_info else "")
        assert SECRET_Q not in text and SECRET_HISTORY not in text
    assert SECRET_Q not in json.dumps(captured, default=str)
    assert SECRET_HISTORY not in json.dumps(captured, default=str)
    assert not any("Tap Add." in r.getMessage() for r in ours)


# -- wiring in api.py -----------------------------------------------------------------------------


def test_the_accessor_needs_only_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[str] = []
    monkeypatch.setattr(api, "_build_anthropic", lambda key: built.append(key) or "client")
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    monkeypatch.setattr(api, "_help_client", None)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.delenv("AI_READER_DATABASE_URL", raising=False)
    assert api._help_anthropic() == "client"
    assert api._help_anthropic() == "client"
    assert built == ["sk-test"]


def test_the_accessor_is_none_without_a_key_or_in_a_test_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "_help_client", None)
    assert api._help_anthropic() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: True)
    assert api._help_anthropic() is None


def test_the_corpus_is_built_once_and_only_when_a_url_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(api, "_help_corpus_holder", None)
    monkeypatch.setattr(api.config, "HELP_CORPUS_URL", "")
    assert api._help_corpus() is None
    monkeypatch.setattr(api.config, "HELP_CORPUS_URL", "https://cayenne.example/help.json")
    first = api._help_corpus()
    assert first is not None and api._help_corpus() is first


def test_the_route_is_mounted() -> None:
    assert "/assist/ask" in api.app.openapi()["paths"]
