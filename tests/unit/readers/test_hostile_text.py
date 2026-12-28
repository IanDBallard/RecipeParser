"""Text from a page or an archive is read in time that grows with its length, not with its square."""
from __future__ import annotations

import random
import re
import time
from typing import Any, Callable

import pytest

from recipeparser.adapters.page_fetch import extract_image_url_from_markdown, html_to_text
from recipeparser.io.readers._markdown_links import links, replace_links
from recipeparser.io.readers.mela import _LINK_URL, clean_text
from recipeparser.io.readers.url import page_meta_from_html, stated_language_of_html

_N = 1_000_000


@pytest.mark.parametrize(("read", "text"), [
    (page_meta_from_html, "<meta " * (_N // 6)),
    (page_meta_from_html, "<meta " + "a" * _N + ">"),
    (stated_language_of_html, "<html " * (_N // 6)),
    (html_to_text, "[" * _N),
    (html_to_text, "![[" * (_N // 3)),
    (html_to_text, "[a](" * (_N // 4)),
    (html_to_text, "](" * (_N // 2) + ")"),
    (extract_image_url_from_markdown, "![" * (_N // 2)),
    (extract_image_url_from_markdown, "![a](https://a" * (_N // 14)),
    (clean_text, "[" * _N),
    (clean_text, "[a](" * (_N // 4) + ")"),
    (clean_text, "# a" + " " * _N + "b"),
], ids=lambda v: repr(v[:9]) if isinstance(v, str) else v.__name__)
def test_a_megabyte_is_read_quickly(read: Callable[[str], Any], text: str) -> None:
    began = time.perf_counter()
    read(text)
    assert time.perf_counter() - began < 10  # under half a second; hours before


# The patterns these replaced, which are right but slow.
_OLD_IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_OLD_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_OLD_MELA = re.compile(r"\[([^\]]*)\]\(((?:[^()]|\([^()]*\))*)\)")


def test_links_are_found_as_the_patterns_found_them() -> None:
    rng = random.Random(4)
    for _ in range(40_000):
        text = "".join(rng.choices("![]()a ", k=rng.randint(1, 18)))
        assert [(m.start(), m.end(), m[1], m[2]) for m in _OLD_IMAGE.finditer(text)] == list(links(text, "![")), text
        assert _OLD_LINK.sub(r"\1", text) == replace_links(text, lambda link: link.label, min_label=1), text
        assert [(m.start(), m.end(), m[1], m[2]) for m in _OLD_MELA.finditer(text)] == list(
            links(text, target=_LINK_URL)), text


def test_the_head_is_read_as_a_browser_reads_it() -> None:
    html = """<!--[if IE]><html lang="fr"><![endif]--><!DOCTYPE html><html class="x" lang='en-GB'><head>
      <META content="Rich &amp; dark" name=Description><meta property='og:image' content="https://a.test/1.jpg"/>
      <meta property="og:image" content="https://a.test/2.jpg"><!-- <meta name="twitter:image" content="no"> -->"""
    meta = page_meta_from_html(html)
    assert (meta.description, meta.image_url) == ("Rich & dark", "https://a.test/1.jpg")
    assert stated_language_of_html(html) == ("en", "GB")
