"""A page's video reaches its PageMeta, and costs the page nothing when it cannot be read (spec R1, R2, R5)."""
import json
import logging
from typing import Any
from unittest.mock import patch

import pytest

from recipeparser.adapters.page_fetch import url_source_meta
from recipeparser.core.video import StatedVideo
from recipeparser.io.readers.url import PageMeta, page_meta_from_html

WATCH = "https://www.youtube.com/watch?v=TZaWrYq2IAI"
OTHER = "https://www.youtube.com/watch?v=aaaaaaaaaaa"
PLAYER = '<iframe src="https://www.youtube.com/embed/TZaWrYq2IAI?start=TZaWrYq2IAI"></iframe>'
STATED = {"contentUrl": "https://youtu.be/TZaWrYq2IAI", "name": "Beef Stew"}


def _script(document: Any) -> str:
    return f'<script type="application/ld+json">{json.dumps(document)}</script>'


def _recipe(**extra: Any) -> dict:
    return {"@type": "Recipe", "name": "Beef Stew", **extra}


def test_the_testers_page():
    meta = page_meta_from_html(_script(_recipe(video=STATED)) + PLAYER)
    assert meta.video == StatedVideo(WATCH, "Beef Stew")


def test_a_named_video_beats_a_different_player():
    player = '<iframe src="https://www.youtube.com/embed/aaaaaaaaaaa"></iframe>'
    assert page_meta_from_html(_script(_recipe(video=STATED)) + player).video == StatedVideo(WATCH, "Beef Stew")


def test_an_id_is_followed_within_the_script_that_holds_the_recipe():
    graph = {"@graph": [_recipe(video={"@id": "#v"}), {"@id": "#v", **STATED}]}
    html = _script({"@type": "WebSite"}) + _script(graph)
    assert page_meta_from_html(html).video == StatedVideo(WATCH, "Beef Stew")


@pytest.mark.parametrize("data", [
    "",
    _script(_recipe()),
    '<script type="application/ld+json">{"@type": "Recipe", </script>',
], ids=["no recipe data", "a recipe naming none", "broken recipe data"])
def test_with_no_video_named_the_one_player_is_it(data):
    assert page_meta_from_html(data + PLAYER).video == StatedVideo(WATCH)


def test_a_page_with_neither_has_no_video():
    meta = page_meta_from_html("<html><body>Stew</body></html>")
    assert (meta.video, meta.recipe_name) == (None, None)


def test_the_recipe_name_is_the_first_recipes_cleaned_one():
    html = _script([_recipe(name="Beef &amp; <b>Stew</b>"), _recipe(name="Cornbread")])
    assert page_meta_from_html(html).recipe_name == "Beef & Stew"


@pytest.mark.parametrize("fault", [RuntimeError("boom"), RecursionError("too deep")], ids=["any", "too deep"])
def test_a_video_that_cannot_be_read_costs_only_the_video(fault, caplog):
    html = (
        '<meta property="og:image" content="https://x.test/s.jpg"><meta name="description" content="Blurb">'
        + _script(_recipe(video=STATED, prepTime="PT5M", cookTime="PT1H", totalTime="PT1H5M")) + PLAYER
    )
    with patch("recipeparser.io.readers.url.named_video", side_effect=fault), caplog.at_level(logging.WARNING):
        meta = page_meta_from_html(html)
    assert meta.video is None
    assert (meta.image_url, meta.description) == ("https://x.test/s.jpg", "Blurb")
    assert (meta.prep_time, meta.cook_time, meta.total_time) == ("5 min", "1 hr", "1 hr 5 min")
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1


def test_a_recipe_name_that_cannot_be_read_costs_only_the_name():
    # A numbered entity of more digits than Python turns into a number makes html.unescape raise.
    name = "&#" + "9" * 5000 + ";"
    html = '<meta property="og:image" content="https://x.test/s.jpg">' + _script(_recipe(name=name)) + PLAYER
    meta = page_meta_from_html(html)
    assert (meta.image_url, meta.video, meta.recipe_name) == ("https://x.test/s.jpg", StatedVideo(WATCH), None)


def test_a_video_alone_is_something_the_page_states():
    meta = url_source_meta(PageMeta(None, None, video=StatedVideo(None), recipe_name="Stew"))
    assert meta is not None
    assert (meta.video, meta.recipe_name) == (StatedVideo(None), "Stew")


def test_a_recipe_name_alone_is_nothing_stated():
    assert url_source_meta(PageMeta(None, None, recipe_name="Stew")) is None
