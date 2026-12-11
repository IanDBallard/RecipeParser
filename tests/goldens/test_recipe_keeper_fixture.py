"""The hand-written Recipe Keeper export keeps the shapes a real export has.

tests/goldens/corpus/recipe-keeper.zip is built by build_recipe_keeper in
tools/build_golden_corpus.py; the comment above it says where each shape was
seen. These tests keep the committed zip in step with the builder and pin the
shapes a reader is most likely to get wrong.
"""
from __future__ import annotations

import zipfile

import pytest
from bs4 import BeautifulSoup

from tests.goldens.paths import corpus_path
from tools.build_golden_corpus import RK_FIXTURE, recipes_html

FIXTURE = corpus_path("recipe-keeper.zip")


@pytest.fixture(scope="module")
def zf():
    with zipfile.ZipFile(FIXTURE) as z:
        yield z


@pytest.fixture(scope="module")
def raw(zf) -> bytes:
    return zf.read("recipes.html")


@pytest.fixture(scope="module")
def recipes(raw):
    return BeautifulSoup(raw, "html.parser").find_all("div", class_="recipe-details")


def test_the_builder_writes_the_committed_file():
    assert RK_FIXTURE == FIXTURE


def test_the_committed_html_is_what_the_builder_makes(raw):
    assert raw == recipes_html(), "rebuild with: python tools/build_golden_corpus.py --recipe-keeper"


def test_the_zip_holds_recipes_html_and_one_jpeg_per_photo(zf, recipes):
    photos = {img["src"] for r in recipes for img in r.find_all("img", class_="recipe-photo")}
    assert set(zf.namelist()) == {"recipes.html"} | photos
    for name in photos:
        assert name.startswith("images/") and name.endswith("_0.jpg")
        assert zf.read(name)[:3] == b"\xff\xd8\xff"


def test_the_file_is_crlf_utf8_without_a_bom(raw):
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_latin1_is_entity_encoded_and_higher_characters_are_raw(raw):
    text = raw.decode("utf-8")
    assert "&#188;" in text and "&#189;" in text and "&#176;" in text and "&#39;" in text
    assert "’" in text and "—" in text
    assert "¼" not in text and "°" not in text


def test_four_recipes_two_sharing_a_title(recipes):
    names = [r.find("h2", itemprop="name").text for r in recipes]
    assert names == ["Lemon Drizzle Traybake", "Quick Tomato Soup ", "Cheese Scones", "Cheese Scones"]
    ids = [r.find("meta", itemprop="recipeId")["content"] for r in recipes]
    assert len(set(ids)) == 4


def test_a_recipe_without_photo_times_yield_or_nutrition(recipes):
    soup = recipes[1]
    assert soup.find("img") is None
    assert soup.find("meta", itemprop="prepTime")["content"] == "PT0S"
    assert soup.find("meta", itemprop="cookTime")["content"] == "PT0S"
    assert soup.find("span", itemprop="recipeYield").text == ""
    assert soup.find("meta", itemprop="recipeCollection") is None
    assert soup.find("span", itemprop="recipeSource").find("a") is None
    assert not soup.find_all("meta", itemprop=lambda p: p and p.startswith("recipeNut"))
    assert [h.text for h in soup.find_all("h3")] == ["Ingredients", "Directions", "Photos"]


def test_a_second_course_is_a_bare_span_plus_a_meta(recipes):
    soup = recipes[1]
    assert soup.find("span", itemprop="recipeCourse").text == "Lunch"
    assert soup.find("meta", itemprop="recipeCourse")["content"] == "Starter"


def test_a_full_recipe(recipes):
    soup = recipes[0]
    assert soup.find("meta", itemprop="recipeIsFavourite")["content"] == "True"
    assert soup.find("meta", itemprop="recipeRating")["content"] == "4"
    assert soup.find("span", itemprop="recipeSource").a["href"] == "https://example.com/lemon-drizzle-traybake/"
    assert soup.find("meta", itemprop="prepTime")["content"] == "PT15M"
    directions = [p.text for p in soup.find("div", itemprop="recipeDirections").find_all("p")]
    assert directions.count("") == 6
    assert len(soup.find_all("meta", itemprop=lambda p: p and p.startswith("recipeNut"))) == 10
    assert soup.find("img", class_="recipe-photos")["itemprop"] == "photo0"


def test_the_gallery_photo_attribute_is_unquoted(raw):
    assert b"itemprop=photo0 />" in raw
