"""
A page read too short is read again, then directly (Cayenne F-914).

Regression for umamigirl.com, 2026-11-29: Jina answered 376 characters for a page that gave
7,729 a moment later, the job ended "done" with no recipe, and the cook was told the page had none.
"""

from __future__ import annotations

import io
import logging
from typing import Any, List
from unittest.mock import MagicMock

import pytest
import urllib3

from recipeparser.io.readers import guarded_fetch
from recipeparser.io.readers import url as url_module
from recipeparser.io.readers.url import SHORT_PAGE_CHARS, UrlReader
from tests.page_gets import page_gets

SOURCE = "https://umamigirl.com/miso-roasted-brussels-sprouts/"
STUB = "Title: Umami Girl\n\nOne moment, please."
FULL = "# Miso Brussels Sprouts\n\n" + "Toss the sprouts with the glaze. " * 40


def _jina(text: str) -> MagicMock:
    return MagicMock(status_code=200, text=text)


def _page(html: str, status: int = 200) -> MagicMock:
    raw = urllib3.HTTPResponse(io.BytesIO(html.encode()), preload_content=False)
    return MagicMock(status_code=status, text=html, headers={"content-type": "text/html"}, url=SOURCE, raw=raw)


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> List[float]:
    waited: List[float] = []
    monkeypatch.setattr(url_module.time, "sleep", waited.append)
    monkeypatch.setattr(guarded_fetch, "_resolves_to_public", lambda host: True)
    monkeypatch.delenv(guarded_fetch.PAGE_FETCH_PROXY_ENV, raising=False)
    return waited


def _read(responses: List[Any]) -> Any:
    with page_gets(side_effect=responses) as get:
        [chunk] = UrlReader("en").read(SOURCE)
    return chunk, get


def test_the_fixtures_sit_either_side_of_the_limit() -> None:
    assert len(STUB) < SHORT_PAGE_CHARS < len(FULL)


def test_a_full_page_is_read_once(pauses: List[float]) -> None:
    chunk, get = _read([_jina(FULL)])
    assert chunk.text == FULL
    assert get.call_count == 1 and pauses == []


def test_a_short_page_is_read_again_after_a_pause(pauses: List[float]) -> None:
    chunk, get = _read([_jina(STUB), _jina(FULL)])
    assert chunk.text == FULL
    assert get.call_count == 2
    assert pauses == [url_module.SHORT_PAGE_PAUSE]


def test_the_second_read_is_not_jinas_stored_copy(pauses: List[float]) -> None:
    """
    Jina stores what it read and answers the same address from that copy for a while, so a plain second
    read got the short page again. Only ``x-no-cache`` makes it read the page anew (checked against the
    live service 2026-12-13, after a kitchenfunwithmy3sons.com import failed on 2026-12-12).
    """

    def jina_with_a_stored_stub(url: str, **kwargs: Any) -> MagicMock:
        if not url.startswith("https://r.jina.ai/"):
            return _page("Just a moment", status=403)
        skips_the_store = (kwargs.get("headers") or {}).get("x-no-cache") == "true"
        return _jina(FULL if skips_the_store else STUB)

    with page_gets(side_effect=jina_with_a_stored_stub) as get:
        [chunk] = UrlReader("en").read(SOURCE)

    assert chunk.text == FULL
    assert "headers" not in get.call_args_list[0].kwargs  # the first read may use the stored copy


def test_a_page_short_twice_is_read_directly(pauses: List[float]) -> None:
    chunk, _get = _read([_jina(STUB), _jina(STUB), _page(f"<html><body><p>{FULL}</p></body></html>")])
    assert "Toss the sprouts" in chunk.text


def test_the_short_text_stands_when_the_direct_fetch_is_refused(pauses: List[float]) -> None:
    chunk, _get = _read([_jina(STUB), _jina(STUB), _page("Forbidden", status=403)])
    assert chunk.text == STUB


def test_the_short_text_stands_when_the_direct_page_says_less(pauses: List[float]) -> None:
    chunk, _get = _read([_jina(STUB), _jina(STUB), _page("<html><body>Hi</body></html>")])
    assert chunk.text == STUB


def test_the_start_of_a_short_page_is_logged(pauses: List[float], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="recipeparser.io.readers.url"):
        _read([_jina(STUB), _jina(FULL)])
    assert any("One moment, please." in r.getMessage() for r in caplog.records)
