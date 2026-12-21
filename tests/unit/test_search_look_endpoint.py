"""POST /search/look (Cayenne AI search Stage 5, §7.2): the gate, then checked candidates as NDJSON.

Every collaborator is a fake: no live project, no Anthropic or Postgres call. The look agent's
responses use the R0 spike's block shapes.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import anthropic
import httpx
import pydantic
import pytest
from anthropic.types.beta import BetaContentBlock
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.testclient import TestClient

from recipeparser.adapters import search_api
from recipeparser.adapters.ai_gate import PAUSED_DETAIL, AiGate
from recipeparser.adapters.ai_search import ai_db, links
from recipeparser.adapters.ai_search.ai_db import QueryResult
from recipeparser.adapters.ai_search.links import look_links_query
from recipeparser.adapters.ai_search.look import UNSEARCHABLE, WEB_BLOCK_REFUSED
from recipeparser.adapters.brave import BraveError, BraveResult
from recipeparser.exceptions import ProfileReadError, UrlFetchError

MODEL = "claude-opus-5-5"
SUB = "11111111-1111-1111-1111-111111111111"
PAYLOAD = {"sub": SUB, "role": "authenticated", "aud": "authenticated", "email": "cook@example.com"}
OWNED = "aaaaaaaa-0000-0000-0000-000000000001"
GRAVY = "https://food52.com/recipes/78215-ultimate-vegan-thanksgiving-gravy"
MINE = "https://food52.com/recipes/1-squash"
UNREAD = "https://food52.com/recipes/2-unread"

ANSWER = {
    "kind": "recipes",
    "alternatives": [
        {
            "note": "A vegan dinner.",
            "groups": [
                {"heading": "Main", "recipe_ids": [OWNED]},
                {"heading": "Sides", "recipe_ids": [OWNED]},
            ],
            "gaps": [{"group": 1, "missing": "a vegan side"}, {"group": -1, "missing": "a dessert"}],
        }
    ],
}
BODY = {"question": "A vegan dinner for four", "answer": ANSWER, "chosen": 0, "measuring": "metric, °C", "exclude": []}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("AI_READER_DATABASE_URL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # The fakes use real hostnames; the known-refused list is switched back on where a test needs it.
    # The links lane reads the list by its own name, so both names are patched together (_refuse).
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset())
    monkeypatch.setattr(links, "KNOWN_UNSEARCHABLE", frozenset())
    UNSEARCHABLE.clear()
    WEB_BLOCK_REFUSED.clear()

    def no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a unit test tried to fetch a page")

    monkeypatch.setattr("recipeparser.io.readers.url.requests.get", no_network)
    monkeypatch.setattr("requests.Session.get", no_network)  # page_get's GET
    yield
    UNSEARCHABLE.clear()
    WEB_BLOCK_REFUSED.clear()


# -- fakes ----------------------------------------------------------------------------------------


class FakeDb:
    """Answers the two fixed queries: the cook's sites, and their recipes' source addresses."""

    def __init__(
        self, sites: list[tuple[str, int, str | None]] | None = None, own: list[tuple[str, str]] | None = None
    ) -> None:
        self.sites = (
            sites if sites is not None else [("food52.com", 12, "Food52"), ("seriouseats.com", 9, "Serious Eats")]
        )
        self.own = own if own is not None else [(OWNED, MINE + "/")]
        self.claims_seen: list[dict[str, Any]] = []

    def run(
        self, claims: Any, sql: str, params: Any = None, *, max_rows: int = 200, timeout_ms: int | None = None
    ) -> QueryResult:
        self.claims_seen.append(dict(claims))
        if sql == ai_db._COOK_SITES:
            return QueryResult(["host", "recipes", "site"], list(self.sites), False, 1.0)
        if sql == ai_db._OWN_SOURCE_URLS:
            return QueryResult(["id", "source_url"], list(self.own), False, 1.0)
        raise AssertionError(f"unexpected statement: {sql}")

    def close(self) -> None:
        pass


RECIPE_PAGE = (
    '<html><head><script type="application/ld+json">'
    '{"@context": "https://schema.org", "@type": "Recipe", "name": "A recipe", '
    '"recipeIngredient": ["1 cup stock"], "recipeInstructions": "Simmer."}'
    "</script></head><body>A recipe</body></html>"
)
ROUNDUP_PAGE = (
    '<html><head><script type="application/ld+json">'
    '{"@context": "https://schema.org", "@type": "ItemList", "name": "13 Crowd-Pleasing Christmas Dinner Sides"}'
    "</script></head><body>13 Crowd-Pleasing Christmas Dinner Sides</body></html>"
)


class FakePages:
    """The look's page fetcher (F-866): every page declares a Recipe unless named in ``pages``, whose
    value is the page's HTML or an exception to raise. Records each address fetched."""

    def __init__(self, pages: dict[str, Any] | None = None) -> None:
        self.pages = pages or {}
        self.fetched: list[str] = []
        self.languages: set[str] = set()
        self._lock = threading.Lock()

    def __call__(self, url: str, timeout: float, *, base_language: str) -> str:
        with self._lock:
            self.languages.add(base_language)
            self.fetched.append(url)
        page = self.pages.get(url, RECIPE_PAGE)
        if isinstance(page, BaseException):
            raise page
        return str(page)


def _usage() -> SimpleNamespace:
    return SimpleNamespace(input_tokens=100, output_tokens=20, cache_creation_input_tokens=0, cache_read_input_tokens=0)


def _response(stop: str, content: list[Any]) -> SimpleNamespace:
    return SimpleNamespace(stop_reason=stop, content=content, model=MODEL, usage=_usage())


_BLOCK = pydantic.TypeAdapter(BetaContentBlock)


def _block(**fields: Any) -> Any:
    """A real SDK content block, so the look reads the same objects Anthropic returns."""
    return _BLOCK.validate_python(fields)


def _text(text: str) -> Any:
    return _block(type="text", text=text, citations=None)


def _fetch(url: str, tid: str) -> list[Any]:
    caller = {"type": "code_execution_20260120", "tool_id": "srvtoolu_ce"}
    use = _block(type="server_tool_use", id=tid, caller=caller, name="web_fetch", input={"url": url})
    document = {
        "type": "document", "title": "Page", "citations": None,
        "source": {"type": "text", "media_type": "text/plain", "data": "page text"},
    }
    content = {"type": "web_fetch_result", "url": url, "retrieved_at": "2026-11-14T00:00:00+00:00", "content": document}
    return [use, _block(type="web_fetch_tool_result", tool_use_id=tid, caller=caller, content=content)]


def _search(query: str) -> Any:
    return _block(type="server_tool_use", id="srvtoolu_s", caller=None, name="web_search", input={"query": query})


def _found() -> SimpleNamespace:
    candidates = [
        {"gap": 0, "url": GRAVY, "title": "Ultimate Vegan Gravy", "note": "Vegan · 1 hr · shallots, mushrooms"},
        {"gap": 0, "url": UNREAD, "title": "Never read", "note": "x"},
        {"gap": 1, "url": "https://www.food52.com/recipes/1-squash", "title": "Squash", "note": "Vegan · 40 min"},
    ]
    return _response(
        "end_turn",
        [
            _search("vegan side"),
            *_fetch(GRAVY, "f1"),
            *_fetch(MINE, "f2"),
            _text(json.dumps({"candidates": candidates})),
        ],
    )


class FakeAnthropic:
    def __init__(self, script: list[Any], on_call: Any = None) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.on_call = on_call

    def with_options(self, **_: Any) -> Any:
        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=self._create)))

    def _create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.on_call:
            self.on_call(len(self.calls))
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _refused(*domains: str) -> anthropic.BadRequestError:
    message = (
        f"The following domains are not accessible to our user agent: {list(domains)}. Read more: https://x.invalid"
    )
    body = {"type": "error", "error": {"type": "invalid_request_error", "message": message}}
    request = httpx.Request("POST", "https://example.invalid/v1/messages")
    return anthropic.BadRequestError(
        f"Error code: 400 - {body}", response=httpx.Response(400, request=request), body=body
    )


def _supabase(*, paused: bool = False) -> MagicMock:
    sb = MagicMock()

    def table(name: str) -> MagicMock:
        q = MagicMock()
        data = (
            [{"paused": paused}]
            if name == "ai_settings"
            else [{"recipe_cap": 10, "exempt": False, "allowance_left": 10}]
        )
        q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = data
        return q

    sb.table.side_effect = table
    return sb


@pytest.fixture(autouse=True)
def base_language(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The cook's profile answers German; its read is tested in test_profiles.py."""
    read = MagicMock(return_value="de")
    monkeypatch.setattr(search_api, "read_base_language", read)
    return read


_bearer = HTTPBearer(auto_error=False)


def _verify(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> dict[str, Any]:
    if credentials is None:
        raise HTTPException(401, detail="Missing bearer token")
    return dict(PAYLOAD)


def _app(
    *,
    db: Any = "default",
    client: Any = None,
    gate: AiGate | None = None,
    service: Any = None,
    brave: Any = None,
    fetch_page: Any = None,
) -> tuple[TestClient, dict[str, Any]]:
    state: dict[str, Any] = {
        "db": FakeDb() if db == "default" else db,
        "client": client if client is not None else FakeAnthropic([_found()]),
        "gate": gate or AiGate(lambda: _supabase()),
    }
    app = FastAPI()
    app.include_router(
        search_api.build_router(
            _verify,
            state["gate"],
            lambda: state["db"],
            lambda: state["client"],
            MagicMock,
            lambda: service,
            MODEL,
            lambda: brave,
            fetch_page=fetch_page if fetch_page is not None else FakePages(),
        )
    )
    return TestClient(app, raise_server_exceptions=False), state


AUTH = {"Authorization": "Bearer t"}


def _lines(resp: httpx.Response) -> list[dict[str, Any]]:
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def _post(tc: TestClient, body: dict[str, Any] | None = None) -> httpx.Response:
    return tc.post("/search/look", json=body or BODY, headers=AUTH)


# -- refusals before the stream -------------------------------------------------------------------


def test_requires_jwt() -> None:
    tc, _ = _app()
    assert tc.post("/search/look", json=BODY).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"answer": {**ANSWER, "alternatives": [{**ANSWER["alternatives"][0], "gaps": []}]}},
        {"answer": {"kind": "text", "text": "Three.", "recipe_ids": []}},
        {"answer": {"kind": "out_of_scope"}},
        {"answer": {"kind": "none", "text": "None of your recipes fit that."}},
        {"chosen": 1},  # no second alternative, so no gaps
    ],
)
def test_look_422_without_gaps(change: dict[str, Any]) -> None:
    gate = AiGate(lambda: _supabase())
    client = FakeAnthropic([])
    tc, _ = _app(client=client, gate=gate)
    assert _post(tc, {**BODY, **change}).status_code == 422
    assert client.calls == [] and len(gate.limits._hour["search"][SUB]) == 0  # no slot spent


@pytest.mark.parametrize(
    "change",
    [
        {"question": ""},
        {"question": "x" * 1001},
        {"measuring": ""},
        {"measuring": "x" * 61},
        {"chosen": 4},
        {"chosen": -1},
        {"exclude": [GRAVY] * 101},
        {"exclude": ["https://x.example/" + "a" * 2000]},
    ],
)
def test_validation_422(change: dict[str, Any]) -> None:
    tc, _ = _app(client=FakeAnthropic([]))
    assert _post(tc, {**BODY, **change}).status_code == 422


def test_a_none_answers_gap_is_looked_for() -> None:
    body = {**BODY, "answer": {"kind": "none", "text": "You have no vegan desserts.", "gap": "a vegan dessert"}}
    req = search_api.LookRequest.model_validate(body)
    assert req.gaps() == [(None, "a vegan dessert")]


def test_gaps_carry_their_group_headings() -> None:
    assert search_api.LookRequest.model_validate(BODY).gaps() == [("Sides", "a vegan side"), (None, "a dessert")]


def test_not_configured_503() -> None:
    gate = AiGate(lambda: _supabase())
    tc, _ = _app(db=None, gate=gate)
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (503, "Searching more deeply isn't available right now.")
    assert len(gate.limits._hour["search"][SUB]) == 0


def test_paused_503() -> None:
    client = FakeAnthropic([])
    tc, _ = _app(client=client, gate=AiGate(lambda: _supabase(paused=True)))
    resp = _post(tc)
    assert (resp.status_code, resp.json()["detail"]) == (503, PAUSED_DETAIL)
    assert client.calls == []


def test_look_spends_one_search_slot() -> None:
    gate = AiGate(lambda: _supabase())
    tc, _ = _app(gate=gate)
    assert _post(tc).status_code == 200
    assert len(gate.limits._hour["search"][SUB]) == 1


def test_looks_share_the_search_rate_limit() -> None:
    client = FakeAnthropic([_found() for _ in range(10)])
    tc, _ = _app(client=client)
    for _ in range(10):
        assert _post(tc).status_code == 200
    resp = _post(tc)
    assert resp.status_code == 429 and int(resp.headers["Retry-After"]) > 0
    assert len(client.calls) == 10


# -- the stream -----------------------------------------------------------------------------------


def test_look_streams_progress_then_candidates() -> None:
    tc, state = _app()
    resp = _post(tc, {**BODY, "exclude": ["https://example.org/elsewhere"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/x-ndjson")
    lines = _lines(resp)
    assert lines[0] == {"type": "progress", "text": "Looking for vegan side"}
    assert [line["type"] for line in lines] == ["progress", "progress", "progress", "candidates"]
    assert lines[-1] == {
        "type": "candidates",
        "candidates": [
            {
                "gap": 0,
                "url": GRAVY,
                "title": "Ultimate Vegan Gravy",
                "site": "Food52",
                "note": "Vegan · 1 hr · shallots, mushrooms",
                "status": "importable",
            },
            {
                "gap": 1,
                "url": MINE,  # the address the fetch read, not the model's www. spelling
                "title": "Squash",
                "site": "Food52",
                "note": "Vegan · 40 min",
                "status": "yours",
                "recipe_id": OWNED,
            },
        ],
    }
    call = state["client"].calls[0]
    tools = {t["name"]: t for t in call["tools"]}
    assert tools["web_search"]["allowed_domains"] == ["food52.com", "seriouseats.com"]
    user_text = call["messages"][0]["content"]
    assert "0. a vegan side (for Sides)" in user_text and "1. a dessert" in user_text
    assert "https://example.org/elsewhere" in user_text
    assert state["db"].claims_seen and all(c == PAYLOAD for c in state["db"].claims_seen)


def test_scope_defaults_to_sites() -> None:
    tc, state = _app()
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    tools = {t["name"]: t for t in state["client"].calls[0]["tools"]}
    assert tools["web_search"]["allowed_domains"] == ["food52.com", "seriouseats.com"]
    assert "blocked_domains" not in tools["web_search"]


def test_scope_rejects_unknown_value() -> None:
    tc, _ = _app()
    assert _post(tc, {**BODY, "scope": "everywhere"}).status_code == 422


WEB = {**BODY, "scope": "web"}


def test_web_scope_sends_blocked_domains_cook_sites_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset({"nytimes.com"}))
    monkeypatch.setattr(search_api.refusing_hosts, "blocked_now", lambda sb, now: {"x.com"})
    db = FakeDb(sites=[("food52.com", 12, "Food52"), ("smittenkitchen.com", 9, None)])
    tc, state = _app(db=db, service=object())
    assert _lines(_post(tc, WEB))[-1]["type"] == "candidates"
    for tool in state["client"].calls[0]["tools"]:
        assert "allowed_domains" not in tool
        # The cook's sites, then the crawler-refused sites, then the hosts that refused an import lately.
        assert tool["blocked_domains"] == ["food52.com", "smittenkitchen.com", "nytimes.com", "x.com"]


def test_web_blocked_trims_at_the_cap_and_keeps_the_cook_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "MAX_BLOCKED_DOMAINS", 3)
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset({"nytimes.com"}))
    monkeypatch.setattr(search_api.refusing_hosts, "blocked_now", lambda sb, now: {"a.com", "b.com", "food52.com"})
    db = FakeDb(sites=[("food52.com", 12, "Food52"), ("smittenkitchen.com", 9, None)])
    blocked, cook = search_api._web_blocked(db, PAYLOAD, lambda: object())
    # The cut falls on the recently refusing hosts first, and the crawler-refused sites outlast them.
    assert blocked == ["food52.com", "smittenkitchen.com", "nytimes.com"]
    assert cook == {"food52.com": "Food52", "smittenkitchen.com": "smittenkitchen.com"}


def test_web_blocked_survives_a_refusing_hosts_read_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset({"nytimes.com"}))
    UNSEARCHABLE.add({"epicurious.com"})

    def boom(sb: Any, now: Any) -> set[str]:
        raise RuntimeError("db down")

    monkeypatch.setattr(search_api.refusing_hosts, "blocked_now", boom)
    blocked, _ = search_api._web_blocked(FakeDb(), PAYLOAD, lambda: object())
    assert blocked == ["food52.com", "seriouseats.com", "epicurious.com", "nytimes.com"]


def test_web_scope_unsearchable_sites_are_dropped_and_the_look_retried_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset({"bbc.co.uk", "nytimes.com"}))
    client = FakeAnthropic([_refused("bbc.co.uk"), _found()])
    tc, _ = _app(client=client)
    lines = _lines(_post(tc, WEB))
    assert lines[-1]["type"] == "candidates"
    assert len(client.calls) == 2  # one retry, without the refused domain
    first, second = (c["tools"][0]["blocked_domains"] for c in client.calls)
    assert "bbc.co.uk" in first and "nytimes.com" in first
    assert "bbc.co.uk" not in second and "nytimes.com" in second
    assert "bbc.co.uk" in UNSEARCHABLE.current()  # the sites look still needs it
    assert "bbc.co.uk" in WEB_BLOCK_REFUSED.current()
    # The next web request no longer lists it.
    client.script.append(_found())
    _post(tc, WEB)
    assert "bbc.co.uk" not in client.calls[-1]["tools"][0]["blocked_domains"]


def test_web_scope_a_second_refusal_is_a_failed_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset({"bbc.co.uk", "nytimes.com"}))
    client = FakeAnthropic([_refused("bbc.co.uk"), _refused("nytimes.com")])
    tc, _ = _app(client=client)
    lines = _lines(_post(tc, WEB))
    assert lines[-1]["type"] == "error" and lines[-1]["code"] == "failed"
    assert len(client.calls) == 2
    assert {"bbc.co.uk", "nytimes.com"} <= WEB_BLOCK_REFUSED.current()


def test_web_scope_a_refusal_naming_none_of_the_blocked_domains_fails_without_a_retry() -> None:
    client = FakeAnthropic([_refused("bbc.co.uk")])
    tc, _ = _app(client=client)
    lines = _lines(_post(tc, WEB))
    assert lines[-1]["type"] == "error" and lines[-1]["code"] == "failed"
    assert len(client.calls) == 1


def test_web_scope_never_returns_no_sites() -> None:
    tc, _ = _app(db=FakeDb(sites=[]))
    lines = _lines(_post(tc, WEB))
    assert lines[-1]["type"] == "candidates"
    assert all(line.get("code") != "no_sites" for line in lines)


def test_web_scope_emits_a_find_off_the_cook_sites() -> None:
    url = "https://anysite.example/r/1"
    candidates = [{"gap": 0, "url": url, "title": "Any", "note": "x"}]
    response = _response(
        "end_turn",
        [*_fetch(url, "f1"), _text(json.dumps({"candidates": candidates}))],
    )
    tc, _ = _app(client=FakeAnthropic([response]))
    found = _lines(_post(tc, WEB))[-1]["candidates"]
    assert len(found) == 1
    assert found[0]["site"] == "anysite.example" and found[0]["status"] == "importable"


def test_web_scope_uses_the_web_prompt() -> None:
    from recipeparser.adapters.ai_search.look_prompt import web_look_system_blocks

    tc, state = _app()
    _post(tc, WEB)
    assert state["client"].calls[0]["system"] == web_look_system_blocks()


def test_web_scope_spends_one_search_slot() -> None:
    gate = AiGate(lambda: _supabase())
    tc, _ = _app(gate=gate)
    assert _post(tc, WEB).status_code == 200
    assert len(gate.limits._hour["search"][SUB]) == 1


def test_blocked_hosts_mark_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[set[str]] = []

    def fake_blocked(sb: Any, hosts: Any, now: Any) -> set[str]:
        seen.append(set(hosts))
        return {"food52.com"}

    monkeypatch.setattr(search_api.refusing_hosts, "blocked_hosts", fake_blocked)
    tc, _ = _app(service=object())
    candidates = _lines(_post(tc))[-1]["candidates"]
    assert [c["status"] for c in candidates] == ["blocked", "yours"]
    assert seen == [{"food52.com"}]


def test_nothing_found_is_an_empty_candidates_line() -> None:
    final = _response("end_turn", [_text('{"candidates": []}')])
    tc, _ = _app(client=FakeAnthropic([final]))
    assert _lines(_post(tc)) == [{"type": "candidates", "candidates": []}]


def test_look_no_sites_error_line() -> None:
    client = FakeAnthropic([])
    tc, _ = _app(db=FakeDb(sites=[]), client=client)
    resp = _post(tc)
    assert resp.status_code == 200
    assert _lines(resp) == [
        {"type": "error", "code": "no_sites", "detail": "None of your recipes come from a website."}
    ]
    assert client.calls == []


def test_refused_site_is_dropped_and_the_look_retried() -> None:
    client = FakeAnthropic([_refused("seriouseats.com"), _found()])
    tc, _ = _app(client=client)
    lines = _lines(_post(tc))
    assert lines[-1]["type"] == "candidates" and len(lines[-1]["candidates"]) == 2
    assert [c["tools"][0]["allowed_domains"] for c in client.calls] == [
        ["food52.com", "seriouseats.com"],
        ["food52.com"],
    ]
    assert UNSEARCHABLE.current() == {"seriouseats.com"}
    # The next look skips it from the start.
    client.script.append(_found())
    _post(tc)
    assert client.calls[-1]["tools"][0]["allowed_domains"] == ["food52.com"]


def test_retry_rereads_the_sites_so_the_next_ones_move_up() -> None:
    """Ruling 14: the refused sites are replaced by the cook's next sites, still the top 8."""
    hosts = ["food52.com", "seriouseats.com"] + [f"site{i}.com" for i in range(3, 11)]  # 10 hosts
    db = FakeDb(sites=[(h, 20 - i, None) for i, h in enumerate(hosts)])
    client = FakeAnthropic([_refused("seriouseats.com"), _found()])
    tc, _ = _app(db=db, client=client)
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    first, second = (c["tools"][0]["allowed_domains"] for c in client.calls)
    assert first == hosts[:8]
    assert second == ["food52.com"] + [f"site{i}.com" for i in range(3, 10)]
    assert len(second) == 8 and "site9.com" in second and "seriouseats.com" not in second


def test_no_searchable_site_is_a_no_sites_line() -> None:
    client = FakeAnthropic([_refused("seriouseats.com", "food52.com")])
    tc, _ = _app(client=client)
    assert _lines(_post(tc)) == [
        {"type": "error", "code": "no_sites", "detail": "None of the sites you use can be searched."}
    ]
    assert len(client.calls) == 1
    # Known unsearchable from the start: no call at all.
    _post(tc)
    assert len(client.calls) == 1


def test_a_second_refusal_is_dropped_too() -> None:
    """Bug 5c6f4904 (2026-11-14): the retry's refill brought in epicurious.com, and the look failed."""
    db = FakeDb(sites=[("food52.com", 3, None), ("seriouseats.com", 2, None), ("nytimes.com", 1, None)])
    client = FakeAnthropic([_refused("seriouseats.com"), _refused("nytimes.com"), _found()])
    tc, _ = _app(db=db, client=client)
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    assert [c["tools"][0]["allowed_domains"] for c in client.calls] == [
        ["food52.com", "seriouseats.com", "nytimes.com"],
        ["food52.com", "nytimes.com"],
        ["food52.com"],
    ]


def test_a_refusal_on_every_attempt_fails() -> None:
    db = FakeDb(sites=[("food52.com", 9, None)] + [(f"refuser{i}.com", 8 - i, None) for i in range(5)])
    client = FakeAnthropic([_refused(f"refuser{i}.com") for i in range(4)])
    tc, _ = _app(db=db, client=client)
    assert _lines(_post(tc))[-1] == {
        "type": "error",
        "code": "failed",
        "detail": "Couldn't answer that just now. Try again.",
    }
    assert len(client.calls) == search_api.MAX_SITE_ATTEMPTS == 4


def test_known_refused_sites_are_skipped_from_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from recipeparser.adapters.ai_search.look import KNOWN_UNSEARCHABLE

    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", KNOWN_UNSEARCHABLE)
    assert {"epicurious.com", "bbcgoodfood.com", "seriouseats.com", "nytimes.com"} <= KNOWN_UNSEARCHABLE
    assert {"thespruceeats.com", "bbc.co.uk"} <= KNOWN_UNSEARCHABLE  # seen refused 2026-11-14
    assert "cooking.nytimes.com" not in KNOWN_UNSEARCHABLE  # Anthropic accepts it
    db = FakeDb(sites=[("food52.com", 3, None), ("epicurious.com", 2, None), ("bbcgoodfood.com", 1, None)])
    client = FakeAnthropic([_found()])
    tc, _ = _app(db=db, client=client)
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    assert [c["tools"][0]["allowed_domains"] for c in client.calls] == [["food52.com"]]


def test_only_known_refused_sites_is_a_no_sites_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from recipeparser.adapters.ai_search.look import KNOWN_UNSEARCHABLE

    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", KNOWN_UNSEARCHABLE)
    client = FakeAnthropic([])
    tc, _ = _app(db=FakeDb(sites=[("epicurious.com", 2, None)]), client=client)
    assert _lines(_post(tc)) == [
        {"type": "error", "code": "no_sites", "detail": "None of the sites you use can be searched."}
    ]
    assert client.calls == []


def test_timeout_becomes_error_line() -> None:
    tc, _ = _app(client=FakeAnthropic([anthropic.APITimeoutError(httpx.Request("POST", "https://x.invalid"))]))
    assert _lines(_post(tc))[-1] == {
        "type": "error",
        "code": "timeout",
        "detail": "That took too long to answer. Try again.",
    }


def test_failure_becomes_error_line(caplog: pytest.LogCaptureFixture) -> None:
    request = httpx.Request("POST", "https://example.invalid/v1/messages")
    error = anthropic.APIStatusError("boom", response=httpx.Response(500, request=request), body=None)
    tc, _ = _app(client=FakeAnthropic([error]))
    with caplog.at_level("ERROR"):
        lines = _lines(_post(tc))
    assert lines == [{"type": "error", "code": "failed", "detail": "Couldn't answer that just now. Try again."}]


def test_usage_attributed_to_search_as_step_look(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[tuple[str, str, list[str]]] = []
    real = search_api.usage.attributed

    @contextmanager
    def spy(user_id: str, action: Any, job_id: Any = None, *, get_client: Any) -> Any:
        with real(user_id, action, job_id, get_client=get_client) as ctx:
            yield ctx
            captured.append((user_id, action, [r["step"] for r in ctx.records]))

    monkeypatch.setattr(search_api.usage, "attributed", spy)
    tc, _ = _app()
    _post(tc)
    assert captured == [(SUB, "search", ["look"])]


def test_look_cancel_stops_before_next_call() -> None:
    """The cook leaves after the first call: the look stops before its next one and says nothing more."""
    cancel = threading.Event()
    paused = _response("pause_turn", [_search("vegan side")])
    client = FakeAnthropic([paused, _found()], on_call=lambda n: cancel.set())

    async def drive() -> list[bytes]:
        return [
            line
            async for line in search_api.look_stream(
                body=search_api.LookRequest.model_validate(BODY),
                claims=dict(PAYLOAD),
                db=FakeDb(),  # type: ignore[arg-type]
                client=client,  # type: ignore[arg-type]
                get_service_client=lambda: None,
                model=MODEL,
                cancel=cancel,
                fetch_page=FakePages(),
            )
        ]

    lines = [json.loads(b) for b in asyncio.run(drive())]
    assert lines == [{"type": "progress", "text": "Looking for vegan side"}]
    assert len(client.calls) == 1


# -- the links lane (Cayenne §11): plain links from Brave on the sites Anthropic refuses ----------

SE_GRAVY = "https://www.seriouseats.com/vegan-gravy"
SE_PIE = "https://www.seriouseats.com/pumpkin-pie"
NYT_PIE = "https://cooking.nytimes.com/recipes/1-apple-pie"
OWNED_SE = "aaaaaaaa-0000-0000-0000-000000000002"


class FakeBrave:
    """Records each query; returns preset results, raises ``error``, or waits on ``hold`` first."""

    def __init__(
        self,
        results: list[BraveResult] | None = None,
        *,
        error: Exception | None = None,
        hold: threading.Event | None = None,
        on_search: Any = None,
    ) -> None:
        self.results = list(results or [])
        self.error = error
        self.hold = hold
        self.on_search = on_search
        self.queries: list[str] = []

    def search(self, query: str, *, count: int = 10) -> list[BraveResult]:
        self.queries.append(query)
        if self.on_search is not None:
            self.on_search()
        if self.hold is not None:
            self.hold.wait(7)  # a slow Brave; the test releases it so no thread outlives the run
        if self.error is not None:
            raise self.error
        return list(self.results)


def _refuse(monkeypatch: pytest.MonkeyPatch, *hosts: str) -> None:
    """Switch the known-refused list on for both the agent and the links lane."""
    monkeypatch.setattr(search_api, "KNOWN_UNSEARCHABLE", frozenset(hosts))
    monkeypatch.setattr(links, "KNOWN_UNSEARCHABLE", frozenset(hosts))


def _one_find(url: str = "https://anysite.example/r/1") -> SimpleNamespace:
    candidates = [{"gap": 0, "url": url, "title": "Any", "note": "x"}]
    return _response(
        "end_turn",
        [*_fetch(url, "f1"), _text(json.dumps({"candidates": candidates}))],
    )


def test_web_look_appends_links_after_finds(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com", "nytimes.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan <b>Gravy</b>"), BraveResult(NYT_PIE, "Apple Pie")])
    tc, _ = _app(client=FakeAnthropic([_one_find()]), brave=brave)
    found = _lines(_post(tc, WEB))[-1]["candidates"]
    assert len(found) == 3
    assert found[0]["url"] == "https://anysite.example/r/1"
    assert [(c["url"], c["title"], c["note"], c["status"], c["gap"]) for c in found[1:]] == [
        (SE_GRAVY, "Vegan Gravy", "", "importable", 0),
        (NYT_PIE, "Apple Pie", "", "importable", 0),
    ]
    assert brave.queries == [look_links_query(BODY["question"], ["nytimes.com", "seriouseats.com"])]
    assert brave.queries[0].endswith("(site:nytimes.com OR site:seriouseats.com)")


def test_web_look_link_uses_the_cooks_site_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    tc, _ = _app(
        db=FakeDb(sites=[("seriouseats.com", 3, "Serious Eats")]), client=FakeAnthropic([_one_find()]), brave=brave
    )
    found = _lines(_post(tc, WEB))[-1]["candidates"]
    assert found[-1]["url"] == SE_GRAVY and found[-1]["site"] == "Serious Eats"


def test_web_look_caps_a_long_refused_set_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hosts = [f"refused-site-{i:02d}.example.com" for i in range(20)]
    _refuse(monkeypatch, *hosts)
    brave = FakeBrave([])
    tc, _ = _app(client=FakeAnthropic([_one_find()]), brave=brave)
    with caplog.at_level("WARNING"):
        _post(tc, WEB)
    assert len(brave.queries) == 1
    q = brave.queries[0]
    assert len(q) <= 400 and len(q.split()) <= 50 and "site:refused-site-00.example.com" in q
    assert "of 20 sites" in caplog.text


def test_sites_look_with_only_refused_sites_gives_links_not_no_sites(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    client = FakeAnthropic([])
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy"), BraveResult(SE_PIE, "Pumpkin Pie")])
    tc, _ = _app(db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=client, brave=brave)
    lines = _lines(_post(tc))
    assert client.calls == []
    link = {"gap": 0, "site": "seriouseats.com", "note": "", "status": "importable"}
    assert lines == [
        {
            "type": "candidates",
            "candidates": [
                {**link, "url": SE_GRAVY, "title": "Vegan Gravy"},
                {**link, "url": SE_PIE, "title": "Pumpkin Pie"},
            ],
        }
    ]
    assert brave.queries == [look_links_query(BODY["question"], ["seriouseats.com"])]


def test_sites_look_with_no_refused_sites_sends_no_brave_request() -> None:
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    tc, _ = _app(brave=brave)
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    assert brave.queries == []


def test_no_sites_when_neither_lane_has_a_site(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    tc, _ = _app(db=FakeDb(sites=[]), client=FakeAnthropic([]), brave=brave)
    assert _lines(_post(tc)) == [
        {"type": "error", "code": "no_sites", "detail": "None of your recipes come from a website."}
    ]
    assert brave.queries == []


def test_brave_failing_is_silent(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave(error=BraveError("Brave returned HTTP 500"))
    tc, _ = _app(brave=brave)
    with caplog.at_level("WARNING"):
        lines = _lines(_post(tc))
    assert all(line["type"] != "error" for line in lines)
    assert [c["url"] for c in lines[-1]["candidates"]] == [GRAVY, MINE]  # the agent's finds alone
    assert len(brave.queries) == 1
    assert "links lane" in caplog.text


def test_a_bug_in_the_links_lane_is_silent_but_logged_with_its_traceback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave(error=KeyError("web"))
    tc, _ = _app(brave=brave)
    with caplog.at_level("WARNING"):
        lines = _lines(_post(tc))
    assert all(line["type"] != "error" for line in lines)
    assert [c["url"] for c in lines[-1]["candidates"]] == [GRAVY, MINE]  # the agent's finds alone
    [record] = [r for r in caplog.records if "links lane failed" in r.getMessage()]
    assert record.getMessage() == "search look: the links lane failed: KeyError"
    assert record.exc_info is not None and record.exc_info[0] is KeyError


def test_agent_error_drops_links(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    client = FakeAnthropic([anthropic.APITimeoutError(httpx.Request("POST", "https://x.invalid"))])
    tc, _ = _app(client=client, brave=brave)
    lines = _lines(_post(tc))
    assert lines[-1] == {"type": "error", "code": "timeout", "detail": "That took too long to answer. Try again."}
    assert all(line["type"] != "candidates" for line in lines)


def test_link_to_own_recipe_is_yours_and_duplicate_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com", "food52.com")
    db = FakeDb(own=[(OWNED, MINE + "/"), (OWNED_SE, SE_GRAVY)])
    brave = FakeBrave([BraveResult(GRAVY, "Ultimate Vegan Gravy again"), BraveResult(SE_GRAVY, "Vegan Gravy")])
    tc, _ = _app(db=db, brave=brave)
    found = _lines(_post(tc, WEB))[-1]["candidates"]
    assert [c["url"] for c in found] == [GRAVY, MINE, SE_GRAVY]  # the agent's GRAVY once, its own note kept
    assert found[0]["note"] == "Vegan · 1 hr · shallots, mushrooms"
    assert found[-1]["status"] == "yours" and found[-1]["recipe_id"] == OWNED_SE and found[-1]["note"] == ""


def test_slow_brave_is_cut_at_five_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    assert search_api.LINKS_TIMEOUT_S == 5.0
    monkeypatch.setattr(search_api, "LINKS_TIMEOUT_S", 0.2)
    _refuse(monkeypatch, "seriouseats.com")
    hold = threading.Event()
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")], hold=hold)
    tc, _ = _app(db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=FakeAnthropic([]), brave=brave)
    try:
        started = time.monotonic()
        lines = _lines(_post(tc))
        elapsed = time.monotonic() - started
    finally:
        hold.set()
    assert lines == [{"type": "candidates", "candidates": []}]
    assert elapsed < 0.2 + 1.5  # cut at the patched timeout, far inside the 6 s the brief allows


def test_cancelled_look_emits_no_links(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    cancel = threading.Event()
    paused = _response("pause_turn", [_search("vegan side")])
    client = FakeAnthropic([paused, _found()], on_call=lambda n: cancel.set())
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])

    async def drive() -> list[bytes]:
        return [
            line
            async for line in search_api.look_stream(
                body=search_api.LookRequest.model_validate(BODY),
                claims=dict(PAYLOAD),
                db=FakeDb(),  # type: ignore[arg-type]
                client=client,  # type: ignore[arg-type]
                get_service_client=lambda: None,
                model=MODEL,
                cancel=cancel,
                brave=brave,  # type: ignore[arg-type]
                fetch_page=FakePages(),
            )
        ]

    lines = [json.loads(b) for b in asyncio.run(drive())]
    assert lines == [{"type": "progress", "text": "Looking for vegan side"}]
    assert len(brave.queries) == 1  # the lane started alongside the agent; its links were never sent


def test_brave_request_is_recorded_in_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[list[dict[str, Any]]] = []
    real = search_api.usage.attributed

    @contextmanager
    def spy(user_id: str, action: Any, job_id: Any = None, *, get_client: Any) -> Any:
        with real(user_id, action, job_id, get_client=get_client) as ctx:
            yield ctx
            captured.append(ctx.snapshot())

    monkeypatch.setattr(search_api.usage, "attributed", spy)
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    tc, _ = _app(db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=FakeAnthropic([]), brave=brave)
    _post(tc)
    assert len(captured) == 1
    rows = captured[0]
    assert [(r["step"], r["model"], r["calls"], r["prompt_tokens"], r["output_tokens"]) for r in rows] == [
        ("look_links", "brave-web-search", 1, None, None)
    ]
    assert rows[0]["user_id"] == SUB and rows[0]["action"] == "search"


def test_without_brave_the_look_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    tc, _ = _app(brave=None)
    lines = _lines(_post(tc))
    assert [line["type"] for line in lines] == ["progress", "progress", "progress", "candidates"]
    assert [c["url"] for c in lines[-1]["candidates"]] == [GRAVY, MINE]
    # A cook whose sites are all refused still gets today's no_sites line.
    tc, _ = _app(db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=FakeAnthropic([]), brave=None)
    assert _lines(_post(tc)) == [
        {"type": "error", "code": "no_sites", "detail": "None of the sites you use can be searched."}
    ]


def test_link_on_a_cook_site_carries_the_cooks_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")])
    db = FakeDb(sites=[("food52.com", 12, "Food52"), ("seriouseats.com", 9, "Serious Eats")])
    tc, _ = _app(db=db, brave=brave)
    found = _lines(_post(tc))[-1]["candidates"]
    assert [(c["url"], c["site"]) for c in found] == [(GRAVY, "Food52"), (MINE, "Food52"), (SE_GRAVY, "Serious Eats")]


def test_cook_leaving_while_the_lane_is_awaited_emits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_api, "LINKS_TIMEOUT_S", 0.2)
    _refuse(monkeypatch, "seriouseats.com")
    cancel = threading.Event()
    hold = threading.Event()
    client = FakeAnthropic([])
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy")], hold=hold, on_search=cancel.set)

    async def drive() -> list[bytes]:
        return [
            line
            async for line in search_api.look_stream(
                body=search_api.LookRequest.model_validate(BODY),
                claims=dict(PAYLOAD),
                db=FakeDb(sites=[("seriouseats.com", 3, None)]),  # type: ignore[arg-type]
                client=client,  # type: ignore[arg-type]
                get_service_client=lambda: None,
                model=MODEL,
                cancel=cancel,
                brave=brave,  # type: ignore[arg-type]
                fetch_page=FakePages(),
            )
        ]

    try:
        lines = asyncio.run(drive())
    finally:
        hold.set()
    assert lines == []  # no candidates line after the cook left
    assert client.calls == [] and len(brave.queries) == 1


# -- the recipe check (F-866): a page that declares no schema.org Recipe is not offered -----------


def test_an_agent_find_that_declares_no_recipe_is_dropped() -> None:
    pages = FakePages({GRAVY: ROUNDUP_PAGE})
    tc, _ = _app(fetch_page=pages)
    found = _lines(_post(tc))[-1]["candidates"]
    assert [c["url"] for c in found] == [MINE]


def test_a_link_that_declares_no_recipe_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Roasting Guides"), BraveResult(SE_PIE, "Pumpkin Pie")])
    pages = FakePages({SE_GRAVY: "<html><body>Roasting Guides</body></html>"})
    tc, _ = _app(
        db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=FakeAnthropic([]), brave=brave, fetch_page=pages
    )
    found = _lines(_post(tc))[-1]["candidates"]
    assert [c["url"] for c in found] == [SE_PIE]


def test_a_page_that_cannot_be_fetched_is_kept() -> None:
    pages = FakePages({GRAVY: UrlFetchError("did not respond in time."), MINE: ROUNDUP_PAGE})
    tc, _ = _app(fetch_page=pages)
    found = _lines(_post(tc))[-1]["candidates"]
    assert [c["url"] for c in found] == [GRAVY]


def test_both_lanes_are_checked_and_nothing_excluded_or_unread_is_fetched(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([BraveResult(SE_GRAVY, "Vegan Gravy"), BraveResult(SE_PIE, "Pumpkin Pie")])
    pages = FakePages()
    tc, _ = _app(brave=brave, fetch_page=pages)
    found = _lines(_post(tc, {**BODY, "exclude": [GRAVY, SE_PIE]}))[-1]["candidates"]
    assert [c["url"] for c in found] == [MINE, SE_GRAVY]
    assert sorted(pages.fetched) == sorted([MINE, SE_GRAVY])  # not UNREAD, GRAVY or SE_PIE


def test_the_links_lane_asks_brave_for_recipes(monkeypatch: pytest.MonkeyPatch) -> None:
    _refuse(monkeypatch, "seriouseats.com")
    brave = FakeBrave([])
    tc, _ = _app(db=FakeDb(sites=[("seriouseats.com", 3, None)]), client=FakeAnthropic([]), brave=brave)
    _post(tc)
    assert brave.queries == ["A vegan dinner for four recipe (site:seriouseats.com)"]


def test_the_look_is_wired_to_the_url_readers_fetch_by_default() -> None:
    import inspect

    from recipeparser.io.readers.url import fetch_page_html

    assert inspect.signature(search_api.look_stream).parameters["fetch_page"].default is fetch_page_html
    assert inspect.signature(search_api.build_router).parameters["fetch_page"].default is fetch_page_html


def test_the_pages_are_asked_for_in_the_cooks_base_language_read_once(base_language: MagicMock) -> None:
    pages = FakePages()
    tc, _ = _app(fetch_page=pages)
    assert _lines(_post(tc))[-1]["type"] == "candidates"
    assert len(pages.fetched) > 1 and pages.languages == {"de"}
    base_language.assert_called_once_with(None, PAYLOAD["sub"])


def test_a_look_whose_cooks_language_cannot_be_read_fails_before_the_agent_runs(base_language: MagicMock) -> None:
    base_language.side_effect = ProfileReadError()
    client = FakeAnthropic([_found()])
    tc, _ = _app(client=client)
    (line,) = _lines(_post(tc))
    assert (line["type"], line["detail"]) == ("error", search_api.FAILED_DETAIL)
    assert client.calls == []
