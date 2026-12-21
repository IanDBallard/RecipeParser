"""The language and region a source states, read by the readers that can see one (foreign-language D1, D3).

A page's ``<html lang>`` and its Recipe's schema.org ``inLanguage``, an EPUB's ``dc:language``, a JSON-LD
file's ``inLanguage``. The URL reader asks a site in the job's base language. Mela, Recipe Keeper and
Paprika archives carry no language field, so their chunks state none and detection decides.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict, Optional
from unittest.mock import MagicMock, patch

import pytest
import requests
import urllib3
from ebooklib import epub

from recipeparser.io.readers.epub import EpubReader
from recipeparser.io.readers.guarded_fetch import page_headers
from recipeparser.io.readers.json_ld import JsonLdReader
from recipeparser.io.readers.url import UrlReader, page_meta_from_html, stated_language_of_html
from tests.page_gets import page_gets

SOURCE = "https://www.example.ch/rezept"

LANG_DE_CH = (
    '<html lang="de-CH"><head><title>Rösti</title></head><body>'
    "<article><h1>Rösti</h1><p>1.500 g Kartoffeln</p><p>Die Kartoffeln reiben und braten.</p></article>"
    "</body></html>"
)


def _jina_refusal() -> MagicMock:
    response = MagicMock(status_code=451, text="blocked")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    return response


def _page(html: str) -> MagicMock:
    raw = urllib3.HTTPResponse(io.BytesIO(html.encode()), preload_content=False)
    return MagicMock(status_code=200, text=html, headers={"content-type": "text/html"}, url=SOURCE, raw=raw)


@pytest.fixture
def public_dns() -> Any:
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True):
        yield


def _read_directly(html: str, base_language: str = "en"):
    with page_gets(side_effect=[_jina_refusal(), _page(html)]) as mock_get:
        [chunk] = UrlReader(base_language).read(SOURCE)
    return chunk, mock_get


def test_url_reader_reads_html_lang(public_dns: Any) -> None:
    chunk, _get = _read_directly(LANG_DE_CH)
    assert (chunk.stated_language, chunk.stated_region) == ("de", "CH")


def test_a_recipes_in_language_wins_over_the_pages_lang(public_dns: Any) -> None:
    recipe = {"@type": "Recipe", "name": "Rösti", "inLanguage": "de-AT",
              "recipeIngredient": ["1.500 g Kartoffeln"], "recipeInstructions": "Reiben und braten."}
    html = (f'<html lang="en"><head><script type="application/ld+json">{json.dumps(recipe)}</script></head>'
            "<body><p>x</p></body></html>")
    chunk, _get = _read_directly(html)
    assert (chunk.stated_language, chunk.stated_region) == ("de", "AT")


def test_a_page_that_states_no_language_states_none(public_dns: Any) -> None:
    chunk, _get = _read_directly("<html><body><article><h1>Soup</h1><p>2 cans beans</p></article></body></html>")
    assert (chunk.stated_language, chunk.stated_region) == (None, None)


def test_a_jina_read_states_no_language() -> None:
    """Jina's markdown carries no lang attribute: detection decides."""
    page = MagicMock(status_code=200, text="Title: Rösti\n\n" + "Die Kartoffeln reiben und braten. " * 40)
    with page_gets(return_value=page):
        [chunk] = UrlReader("en").read(SOURCE)
    assert (chunk.stated_language, chunk.stated_region) == (None, None)


def test_url_reader_asks_in_base_language(public_dns: Any) -> None:
    assert page_headers("en")["Accept-Language"].startswith("en")
    _chunk, mock_get = _read_directly(LANG_DE_CH, base_language="de")
    assert mock_get.call_args_list[1].kwargs["headers"]["Accept-Language"].startswith("de")


def test_page_meta_carries_the_stated_language() -> None:
    meta = page_meta_from_html(LANG_DE_CH)
    assert (meta.stated_language, meta.stated_region) == ("de", "CH")


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ('<html lang="fr"><body></body></html>', ("fr", None)),
        ("<html xml:lang='it-IT'><body></body></html>", ("it", "IT")),
        ('<html lang=""><body></body></html>', (None, None)),
        ("<html><body lang='de'></body></html>", (None, None)),  # only the document's own lang
    ],
)
def test_stated_language_of_html(html: str, expected) -> None:
    assert stated_language_of_html(html) == expected


def _epub(tmp_path: Path, language: Optional[str]) -> str:
    book = epub.EpubBook()
    book.set_identifier("stated-language-test")
    book.set_title("Kochbuch")
    if language is not None:
        book.set_language(language)
    item = epub.EpubHtml(title="c0", file_name="c0.xhtml")
    item.content = (
        "<h1>Rösti</h1><h2>Zutaten</h2><p>1.500 g Kartoffeln</p><p>2 EL Butter</p>"
        "<h2>Zubereitung</h2><p>Die Kartoffeln reiben, dann 20 Minuten braten.</p>"
    )
    book.add_item(item)
    book.toc = (item,)
    book.spine = ["nav", item]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    path = tmp_path / "book.epub"
    epub.write_epub(str(path), book)
    return str(path)


def test_epub_reads_dc_language(tmp_path: Path) -> None:
    chunks = EpubReader().read(_epub(tmp_path, "de-CH"))
    assert chunks and all((c.stated_language, c.stated_region) == ("de", "CH") for c in chunks)


def test_an_epub_without_dc_language_states_none(tmp_path: Path) -> None:
    chunks = EpubReader().read(_epub(tmp_path, None))
    assert chunks and all((c.stated_language, c.stated_region) == (None, None) for c in chunks)


def _json_ld(tmp_path: Path, **extra: Any) -> str:
    node: Dict[str, Any] = {"@type": "Recipe", "name": "Risotto", "recipeIngredient": ["300 g riso"],
                            "recipeInstructions": "Tostare il riso.", **extra}
    path = tmp_path / "r.json"
    path.write_text(json.dumps(node), encoding="utf-8")
    return str(path)


def test_json_ld_reads_in_language(tmp_path: Path) -> None:
    [chunk] = JsonLdReader().read(_json_ld(tmp_path, inLanguage="it-IT"))
    assert (chunk.stated_language, chunk.stated_region) == ("it", "IT")


def test_json_ld_in_language_as_a_language_object(tmp_path: Path) -> None:
    [chunk] = JsonLdReader().read(_json_ld(tmp_path, inLanguage={"@type": "Language", "name": "Italian",
                                                                     "alternateName": "it"}))
    assert (chunk.stated_language, chunk.stated_region) == ("it", None)


def test_json_ld_without_in_language_states_none(tmp_path: Path) -> None:
    [chunk] = JsonLdReader().read(_json_ld(tmp_path))
    assert (chunk.stated_language, chunk.stated_region) == (None, None)
