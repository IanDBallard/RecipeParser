"""
An Instagram login page is not read as a post (social post links, rule 9).

Instagram sometimes answers Jina with its login page, which passed as a post with no recipe. It is read once
more past Jina's stored copy, and then the cook is asked to paste the caption.
"""
from __future__ import annotations

from typing import Any, Dict
from unittest.mock import MagicMock

import pytest
import requests

from recipeparser.exceptions import SiteRefusedError, UrlFetchError
from recipeparser.io.readers.url import SHORT_PAGE_CHARS, UrlReader
from tests.page_gets import page_gets

SOURCE = "https://www.instagram.com/p/x/"
LOGIN = "Title: Login • Instagram\n\nURL Source: https://www.instagram.com/p/x/\n\n" + "Log in. " * 200
POST = "Title: A Cook on Instagram\n\n" + "Fry the onion, add the orzo and simmer. " * 40
CHALLENGE = "Title: Just a moment...\n\nRay ID: 0123456789abcdef"


def _jina(text: str, status: int = 200) -> MagicMock:
    answer = MagicMock(status_code=status, text=text)
    if status >= 400:
        answer.raise_for_status.side_effect = requests.HTTPError(response=answer)
    return answer


SECOND: Dict[str, Any] = {
    "the login page again": _jina(LOGIN),
    "HTTP 500": _jina("Internal error", 500),
    "HTTP 451": _jina("Unavailable for legal reasons", 451),
    "a bot challenge": _jina(CHALLENGE),
}


def test_the_fixtures_are_not_short_pages() -> None:
    assert min(len(LOGIN), len(POST)) > SHORT_PAGE_CHARS  # else the short-page re-read would answer first


def test_a_login_page_is_read_once_more_past_the_stored_copy() -> None:
    with page_gets(side_effect=[_jina(LOGIN), _jina(POST)]) as get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text == POST
    assert chunk.source_url == SOURCE
    first, second = get.call_args_list
    assert "headers" not in first.kwargs
    assert second.kwargs["headers"] == {"x-no-cache": "true"}


@pytest.mark.parametrize("second", list(SECOND))
def test_a_second_login_page_or_a_failed_read_asks_for_the_caption(second: str) -> None:
    with page_gets(side_effect=[_jina(LOGIN), SECOND[second]]) as get:
        with pytest.raises(UrlFetchError, match="copy the caption and paste it") as failed:
            UrlReader("en").read(SOURCE)
    assert not isinstance(failed.value, SiteRefusedError)  # it would record all of Instagram as refusing
    assert get.call_count == 2


@pytest.mark.parametrize("source", ["https://example.com/p/x/", "https://notinstagram.com/p/x/"])
def test_the_same_title_on_another_site_is_left_alone(source: str) -> None:
    with page_gets(side_effect=[_jina(LOGIN)]) as get:
        [chunk] = UrlReader("en").read(source)
    assert chunk.text == LOGIN
    assert get.call_count == 1


def test_a_post_that_only_mentions_the_login_title_is_left_alone() -> None:
    text = POST + "\nTitle: Login • Instagram\n"
    with page_gets(side_effect=[_jina(text)]) as get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text == text
    assert get.call_count == 1
