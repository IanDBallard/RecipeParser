"""
A TikTok link is read from its own post's caption, never from the videos TikTok suggests around it.

Regression, 2026-12-29: Jina's rendering of a TikTok post leaves its caption out and lists the captions of other
people's videos. Six of eight links gave 42 recipes, none of them the post's.
"""
from __future__ import annotations

import io
import json
from typing import Any, Dict
from unittest.mock import MagicMock

import pytest
import urllib3

from recipeparser.exceptions import SiteRefusedError, UrlFetchError
from recipeparser.io.readers.tiktok import is_tiktok
from recipeparser.io.readers.url import UrlReader
from tests.page_gets import page_gets

SOURCE = "https://www.tiktok.com/@a.cook/video/7318489042109222187"
CAPTION = "One pan orzo\n200g orzo\n1 onion\nFry the onion, add the orzo and simmer."
SUGGESTED = "Somebody else's brownies: 200g sugar, 3 eggs. Bake for 25 minutes."


def _page(item: Dict[str, Any]) -> str:
    data = {"__DEFAULT_SCOPE__": {"webapp.video-detail": {"itemInfo": {"itemStruct": item}}}}
    return (
        f"<html lang='en'><body><a title='{SUGGESTED.replace(chr(39), '')}'></a>"
        f'<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">{json.dumps(data)}</script>'
        "</body></html>"
    )


def _answer(html: str) -> MagicMock:
    raw = urllib3.HTTPResponse(io.BytesIO(html.encode()), preload_content=False)
    return MagicMock(status_code=200, text=html, headers={"content-type": "text/html"}, url=SOURCE, raw=raw)


@pytest.fixture(autouse=True)
def _public_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("recipeparser.io.readers.guarded_fetch._resolves_to_public", lambda *a, **k: True)


def test_the_post_s_own_caption_is_read_and_jina_is_not_asked() -> None:
    item = {"desc": CAPTION, "author": {"nickname": "A Cook", "uniqueId": "a.cook"}}
    with page_gets(return_value=_answer(_page(item))) as get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert CAPTION in chunk.text
    assert "A Cook" in chunk.text
    assert "brownies" not in chunk.text
    assert chunk.source_url == SOURCE
    assert not any("r.jina.ai" in str(call) for call in get.call_args_list)


@pytest.mark.parametrize("html", [
    "<html><body>Please wait...</body></html>",
    '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">not json</script>',
    '<script id="__UNIVERSAL_DATA_FOR_REHYDRATION__">[1]</script>',
    _page({"desc": "  "}),
    _page({}),
])
def test_a_page_without_the_caption_asks_the_cook_to_paste_it(html: str) -> None:
    with page_gets(return_value=_answer(html)) as get:
        with pytest.raises(UrlFetchError, match="paste it") as refused:
            UrlReader("en").read(SOURCE)
    assert not isinstance(refused.value, SiteRefusedError)  # which would record all of TikTok as refusing
    assert not any("r.jina.ai" in str(call) for call in get.call_args_list)


@pytest.mark.parametrize("url,expected", [
    (SOURCE, True),
    ("https://vm.tiktok.com/ZMabc/", True),
    ("https://TikTok.com/t/ZTabc/", True),
    ("https://nottiktok.com/recipe", False),
    ("https://example.com/tiktok.com/pasta", False),
    ("https://tiktok.com.example.com/x", False),
])
def test_is_tiktok(url: str, expected: bool) -> None:
    assert is_tiktok(url) is expected
