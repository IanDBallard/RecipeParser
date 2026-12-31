"""What read_page gives a chunk besides its text: the page's own text to read again, and an imported video."""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, create_autospec

import pytest

from recipeparser.adapters import page_fetch
from recipeparser.adapters.page_fetch import read_page
from recipeparser.core.models import Chunk, InputType, StatedIngredients
from recipeparser.core.video import StatedVideo

PAGE = "https://example.com/soup"
VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"
COOKIES = "Title: Soup\n\nThis site uses cookies."
METHOD = "Simmer the lentils with the onion until soft. " * 20
JSON_LD = (
    '<script type="application/ld+json">{"@type": "Recipe", "name": "Lentil Soup", '
    '"recipeIngredient": ["200 g red lentils"], "recipeInstructions": ["Simmer until soft."]}</script>'
)


def _read(monkeypatch: pytest.MonkeyPatch, html: str, url: str = PAGE, text: str = COOKIES) -> Chunk:
    """The chunk of ``url`` when the reader gives ``text`` and the site itself answers ``html``."""
    reader = create_autospec(page_fetch.UrlReader)
    reader.return_value.read.return_value = [Chunk(text=text, input_type=InputType.URL, source_url=url)]
    monkeypatch.setattr(page_fetch, "UrlReader", reader)
    answer: Any = MagicMock(text=html, headers={"content-type": "text/html"})
    monkeypatch.setattr(page_fetch, "page_get", lambda *a, **k: answer)
    return asyncio.run(read_page(url, base_language="en")).chunk


def test_a_page_that_states_no_recipe_gives_its_own_visible_text(monkeypatch):
    chunk = _read(monkeypatch, f"<body><h1>Lentil Soup</h1><p>{METHOD}</p></body>")
    assert (chunk.text, chunk.second_text) == (COOKIES, f"Lentil Soup\n{METHOD.strip()}")


def test_the_recipe_a_page_states_is_preferred_to_its_visible_text(monkeypatch):
    chunk = _read(monkeypatch, f"<body>{JSON_LD}<p>{METHOD}</p></body>")
    assert chunk.second_text is not None and chunk.second_text.startswith("# Lentil Soup")


def test_the_ingredients_a_page_states_go_with_its_text(monkeypatch):
    chunk = _read(monkeypatch, f"<body>{JSON_LD}<p>{METHOD}</p></body>")
    assert chunk.stated_ingredients == (StatedIngredients("Lentil Soup", ("200 g red lentils",)),)


def test_a_page_already_read_from_its_visible_text_is_not_read_twice(monkeypatch):
    html = f"<body><h1>Lentil Soup</h1><p>{METHOD}</p></body>"
    assert _read(monkeypatch, html, text=f"Lentil Soup\n{METHOD.strip()}").second_text is None


def test_a_page_with_almost_no_text_of_its_own_gives_none(monkeypatch):
    assert _read(monkeypatch, "<body><p>Please enable JavaScript.</p></body>").second_text is None


def test_a_social_post_gives_none(monkeypatch):
    html = f"<body><p>{METHOD}</p></body>"
    assert _read(monkeypatch, html, url="https://www.instagram.com/p/EXAMPLE/").second_text is None


def test_a_page_the_parser_refuses_keeps_its_other_facts(monkeypatch):
    monkeypatch.setattr(page_fetch, "visible_text", MagicMock(side_effect=ValueError("refused")))
    chunk = _read(monkeypatch, f'<head><meta name="description" content="A soup."></head><p>{METHOD}</p>')
    assert chunk.second_text is None
    assert chunk.meta is not None and chunk.meta.description == "A soup."


# --- An imported video is its recipe's video ---


@pytest.mark.parametrize("url", [VIDEO, "https://youtu.be/abcdefghijk?si=x", "https://m.youtube.com/shorts/abcdefghijk"])
def test_an_imported_video_is_kept_under_its_title(monkeypatch, url):
    chunk = _read(monkeypatch, '<head><meta property="og:title" content="Lentil &amp; Lemon"></head>', url=url)
    assert chunk.meta is not None and chunk.meta.video == StatedVideo(VIDEO, "Lentil & Lemon")


def test_an_imported_video_is_kept_when_its_own_page_cannot_be_read(monkeypatch):
    refused = MagicMock(side_effect=ValueError("no answer"))
    _read(monkeypatch, "")
    monkeypatch.setattr(page_fetch, "page_get", refused)
    chunk = asyncio.run(read_page(VIDEO, base_language="en")).chunk
    assert refused.called
    assert chunk.meta is not None and chunk.meta.video == StatedVideo(VIDEO, None)


def test_a_page_that_is_no_video_states_none(monkeypatch):
    assert _read(monkeypatch, "<body><p>Soup</p></body>").meta is None


def test_a_page_too_long_to_read_again_is_not_cut_inside_its_recipe(monkeypatch):
    lines = "".join(f"<p>Comment {n} on the soup</p>" for n in range(10_000))
    assert _read(monkeypatch, f"<body><h1>Lentil Soup</h1><p>{METHOD}</p>{lines}</body>").second_text is None
