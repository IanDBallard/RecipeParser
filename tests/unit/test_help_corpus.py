"""The guide fetch: Cayenne's help guide, fetched and held (Help answers, Task 2)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import httpx
import pytest

from recipeparser import config
from recipeparser.adapters.help_corpus import Corpus, HelpCorpus, parse_corpus
from recipeparser.exceptions import CorpusShapeError, RecipeParserError

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "help_corpus.json"
URL = "https://cayenne.example/help.json"
DAY = 24 * 3600


def good() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Server:
    """A MockTransport whose next response is set by the test; counts requests."""

    def __init__(self) -> None:
        self.calls = 0
        self.responder = lambda request: httpx.Response(200, json=good())
        self.timeouts: list[object] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        self.timeouts.append(request.extensions.get("timeout"))
        return self.responder(request)


def make(server: Server, clock: Clock) -> HelpCorpus:
    return HelpCorpus(URL, transport=httpx.MockTransport(server), clock=clock)


def boom(exc: Exception):
    def responder(request: httpx.Request):
        raise exc

    return responder


def test_fixture_shape() -> None:
    corpus = parse_corpus(good())
    assert isinstance(corpus, Corpus)
    assert corpus.version == "2026-12-16.1"
    assert [s.id for s in corpus.sections] == ["shopping", "install", "sync-off", "import-failed"]
    assert corpus.trouble_ids == frozenset({"sync-off", "import-failed"})
    assert corpus.screens == frozenset({"library", "shopping", "settings"})
    assert corpus.os == frozenset({"windows", "ios"})
    assert corpus.browsers == frozenset({"desktop-edge", "ios-safari"})


def test_config_defaults(monkeypatch) -> None:
    assert config.HELP_MODEL == "claude-haiku-5-5"
    assert config.HELP_EFFORT == "medium"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  k  ")
    assert config.anthropic_secret() == "k"
    monkeypatch.setenv("ANTHROPIC_API_KEY", " ")
    assert config.anthropic_secret() is None
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert config.anthropic_secret() is None


def test_error_is_a_recipeparser_error() -> None:
    assert issubclass(CorpusShapeError, RecipeParserError)


def test_first_get_fetches_second_within_300s_does_not() -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    first = help_corpus.get()
    assert first is not None and server.calls == 1
    clock.now += 299
    assert help_corpus.get() is first
    assert server.calls == 1


def test_refetches_after_300s() -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    help_corpus.get()
    clock.now += 300
    assert help_corpus.get() is not None
    assert server.calls == 2


def test_three_second_timeout() -> None:
    server, clock = Server(), Clock()
    make(server, clock).get()
    timeout = server.timeouts[0]
    assert timeout == {"connect": 3.0, "read": 3.0, "write": 3.0, "pool": 3.0}


@pytest.mark.parametrize(
    "responder, reason",
    [
        (lambda r: httpx.Response(500, text="oops"), "status 500"),
        (lambda r: httpx.Response(200, text="<html>hi</html>"), "not json"),
        (boom(httpx.ReadTimeout("slow")), "ReadTimeout"),
        (boom(httpx.ConnectError("down")), "ConnectError"),
    ],
)
def test_refresh_failure_keeps_old_copy_and_logs(responder, reason, caplog) -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    first = help_corpus.get()
    clock.now += 400
    server.responder = responder
    with caplog.at_level(logging.ERROR):
        assert help_corpus.get() is first
    records = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(records) == 1
    line = records[0].getMessage()
    assert reason in line
    assert "age=400" in line
    assert "oops" not in line and "<html>" not in line


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (lambda d: d["sections"].append(dict(d["sections"][0])), "duplicate"),
        (lambda d: d["sections"][0].update(kind="other"), "kind"),
        (lambda d: d.pop("screens"), "screens"),
        (lambda d: d["sections"][0].pop("text"), "text"),
        (lambda d: d["sections"][0].update(id=""), "id"),
        (lambda d: d.update(version=3), "version"),
        (lambda d: d.update(os=["ok", 4]), "os"),
        (lambda d: d.update(sections="nope"), "sections"),
        (lambda d: d.update(sections=[]), "sections is empty"),
        (lambda d: d["sections"][1].update(title="  "), "sections[1] title is empty"),
        (lambda d: d["sections"][2].update(text=""), "sections[2] text is empty"),
        (lambda d: d["sections"][3].update(text=" \n\t"), "sections[3] text is empty"),
    ],
)
def test_parse_corpus_refuses_bad_shapes(mutate, fragment) -> None:
    data = good()
    mutate(data)
    with pytest.raises(CorpusShapeError) as info:
        parse_corpus(data)
    assert fragment in str(info.value)


def test_parse_corpus_refuses_non_object() -> None:
    with pytest.raises(CorpusShapeError):
        parse_corpus([1, 2])


def test_bad_shape_on_refresh_keeps_copy_and_logs_message(caplog) -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    first = help_corpus.get()
    clock.now += 301
    bad = good()
    bad["sections"][1]["id"] = "shopping"
    server.responder = lambda r: httpx.Response(200, json=bad)
    with caplog.at_level(logging.ERROR):
        assert help_corpus.get() is first
    assert "duplicate" in caplog.text
    assert "age=301" in caplog.text


def test_an_empty_guide_on_refresh_keeps_the_good_copy(caplog) -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    first = help_corpus.get()
    clock.now += 301
    empty = good()
    empty["sections"] = []
    server.responder = lambda r: httpx.Response(200, json=empty)
    with caplog.at_level(logging.ERROR):
        assert help_corpus.get() is first
    assert "sections is empty" in caplog.text
    assert "age=301" in caplog.text


def test_no_attempt_within_30s_of_a_failure() -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    help_corpus.get()
    clock.now += 400
    server.responder = lambda r: httpx.Response(500)
    help_corpus.get()
    assert server.calls == 2
    clock.now += 29
    help_corpus.get()
    assert server.calls == 2
    clock.now += 1
    help_corpus.get()
    assert server.calls == 3


def test_no_copy_and_a_failure_gives_none_and_logs_none_age(caplog) -> None:
    server, clock = Server(), Clock()
    server.responder = lambda r: httpx.Response(500)
    help_corpus = make(server, clock)
    with caplog.at_level(logging.ERROR):
        assert help_corpus.get() is None
    assert "age=none" in caplog.text
    clock.now += 29
    assert help_corpus.get() is None
    assert server.calls == 1
    server.responder = lambda r: httpx.Response(200, json=good())
    clock.now += 1
    assert help_corpus.get() is not None


def test_a_copy_24_hours_old_gives_none() -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    help_corpus.get()
    server.responder = lambda r: httpx.Response(500)
    clock.now += DAY - 1
    assert help_corpus.get() is not None
    clock.now += 1
    assert help_corpus.get() is None


def test_a_successful_refresh_resets_the_24_hours() -> None:
    server, clock = Server(), Clock()
    help_corpus = make(server, clock)
    help_corpus.get()
    clock.now += DAY - 10
    assert help_corpus.get() is not None  # refreshed successfully here
    clock.now += DAY - 10
    server.responder = lambda r: httpx.Response(500)
    assert help_corpus.get() is not None  # 24h - 10 s since the last success


def test_failure_then_recovery_clears_the_backoff() -> None:
    server, clock = Server(), Clock()
    server.responder = lambda r: httpx.Response(500)
    help_corpus = make(server, clock)
    help_corpus.get()
    server.responder = lambda r: httpx.Response(200, json=good())
    clock.now += 30
    assert help_corpus.get() is not None
    clock.now += 300
    server.responder = lambda r: httpx.Response(500)
    help_corpus.get()
    assert server.calls == 3
