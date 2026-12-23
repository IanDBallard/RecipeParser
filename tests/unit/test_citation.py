"""The citation rules, against the strings measured in the library on 2026-09-11."""
import json
from pathlib import Path

import pytest

from recipeparser.core.citation import (
    Citation,
    book_citation,
    classify_source,
    clean_source_url,
    host_of,
    normalise_key,
    paprika_source,
    resolve_citation,
    source_citation,
    web_citation,
)

FIXTURES = Path(__file__).parents[1] / "fixtures"
# Both files are kept in two repositories (Cayenne cayenne-web/tests/fixtures/): the contract both sides satisfy.
KEYS = json.loads((FIXTURES / "citation_keys.json").read_text(encoding="utf-8"))
CLEANING = json.loads((FIXTURES / "source_url_cleaning.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", KEYS["keys"], ids=lambda c: c["input"])
def test_normalise_key_matches_the_shared_fixture(case):
    assert normalise_key(case["input"]) == case["key"]


@pytest.mark.parametrize("case", KEYS["hosts"], ids=lambda c: c["input"])
def test_host_of_matches_the_shared_fixture(case):
    assert host_of(case["input"]) == case["host"]


@pytest.mark.parametrize("case", CLEANING, ids=lambda c: c["input"])
def test_clean_source_url_matches_the_shared_fixture(case):
    assert clean_source_url(case["input"]) == case["clean"]


def test_clean_source_url_of_nothing_is_none():
    assert clean_source_url(None) is None
    assert clean_source_url("   ") is None


@pytest.mark.parametrize("name", [
    "utm_medium", "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid",
    "igsh", "igshid", "sfnsn", "jplx", "_ga", "si", "SI", "IgShId",
])
def test_clean_source_url_drops_every_listed_parameter_in_any_case(name):
    assert clean_source_url(f"https://a.com/r?{name}=1&keep=2") == "https://a.com/r?keep=2"


def test_clean_source_url_keeps_parameters_off_the_list():
    assert clean_source_url("https://a.com/?p=123&id=&sid=4&utmx=5") == "https://a.com/?p=123&id=&sid=4&utmx=5"


def test_normalise_key_strips_a_backtick_like_the_client_does():
    assert normalise_key("`Perfect`") == "perfect"


def test_host_of_strips_scheme_path_case_and_www():
    assert host_of("https://www.Cooking.NYTimes.com/recipes/1") == "cooking.nytimes.com"
    assert host_of("thewoksoflife.com") == "thewoksoflife.com"
    assert host_of("www.thewoksoflife.com") == "thewoksoflife.com"
    assert host_of("cooking.nytimes.com/recipes/1") == "cooking.nytimes.com"


def test_book_citation_with_metadata():
    c = book_citation("Italian Food", "Elizabeth David")
    assert c == Citation("book", "italian food", "Italian Food", "Elizabeth David")
    assert c.display() == "Italian Food — Elizabeth David"


def test_an_untitled_book_has_no_key():
    c = book_citation(None, None)
    assert c == Citation("unknown", None, None, None)
    assert c.display() is None
    assert book_citation("", "Someone") == Citation("unknown", None, None, None)


def test_web_citation_title_is_site_name_else_host():
    assert web_citation("https://cooking.nytimes.com/recipes/1") == Citation(
        "web", "cooking.nytimes.com", "cooking.nytimes.com", None
    )
    assert web_citation("https://cooking.nytimes.com/recipes/1", "NYT Cooking", "Melissa Clark") == Citation(
        "web", "cooking.nytimes.com", "NYT Cooking", "Melissa Clark"
    )


# The seven rules, in order, first match wins (design: The backfill, per measured value).
@pytest.mark.parametrize(
    "text, rule, expected",
    [
        (None, 1, Citation("unknown", None, None, None)),
        ("   ", 1, Citation("unknown", None, None, None)),
        (
            "The Food of Sichuan — Fuchsia Dunlop",
            2,
            Citation("book", "the food of sichuan", "The Food of Sichuan", "Fuchsia Dunlop"),
        ),
        ("Italian Food — Elizabeth David", 2, Citation("book", "italian food", "Italian Food", "Elizabeth David")),
        ("EPUB Auto-Import", 3, Citation("unknown", None, None, None)),
        ("PDF Auto-Import", 3, Citation("unknown", None, None, None)),
        ("cooking.nytimes.com", 4, Citation("web", "cooking.nytimes.com", "cooking.nytimes.com", None)),
        ("Cooking.nytimes.com", 4, Citation("web", "cooking.nytimes.com", "cooking.nytimes.com", None)),
        ("www.thewoksoflife.com", 4, Citation("web", "thewoksoflife.com", "thewoksoflife.com", None)),
        ("thewoksoflife.com", 4, Citation("web", "thewoksoflife.com", "thewoksoflife.com", None)),
        ("https://www.seriouseats.com/x", 4, Citation("web", "seriouseats.com", "seriouseats.com", None)),
        (
            "Womanandhome.com Justin Gellatly",
            5,
            Citation("web", "womanandhome.com", "womanandhome.com", "Justin Gellatly"),
        ),
        ("Gemini", 6, Citation("unknown", None, None, None)),
        ("Nik Sharma", 7, Citation("person", "nik sharma", "Nik Sharma", None)),
        ("Perfect", 7, Citation("person", "perfect", "Perfect", None)),
    ],
)
def test_classify_source_rules(text, rule, expected):
    got = classify_source(text)
    assert got.rule == rule
    assert got.citation == expected


def test_the_two_spellings_of_a_site_share_one_key():
    a = classify_source("cooking.nytimes.com").citation.key
    b = classify_source("Cooking.nytimes.com").citation.key
    c = classify_source("www.thewoksoflife.com").citation.key
    d = classify_source("thewoksoflife.com").citation.key
    assert a == b and c == d


def test_classify_source_carries_a_byline_where_the_rule_has_no_author():
    assert classify_source("cooking.nytimes.com", "Melissa Clark").citation.author == "Melissa Clark"
    assert classify_source(None, "Melissa Clark").citation.author == "Melissa Clark"
    # A book string's own author beats a byline.
    assert classify_source("Italian Food — Elizabeth David", "Someone Else").citation.author == "Elizabeth David"


def test_resolve_citation_reader_beats_model():
    book = book_citation("Italian Food", "Elizabeth David")
    assert resolve_citation(book, "Some Site", "Someone") == book
    unknown_book = book_citation(None, None)
    assert resolve_citation(unknown_book, "Some Site", "Someone") == unknown_book


def test_resolve_citation_web_takes_site_name_and_byline_from_the_model():
    host = web_citation("https://cooking.nytimes.com/recipes/1")
    got = resolve_citation(host, "NYT Cooking", "Melissa Clark")
    assert got == Citation("web", "cooking.nytimes.com", "NYT Cooking", "Melissa Clark")
    assert resolve_citation(host, None, None) == host


@pytest.mark.parametrize("stated", [
    "https://www.allrecipes.com/recipe/24002/famous-chili/",
    "http://allrecipes.com",
    "www.allrecipes.com/recipe/24002/famous-chili/",
    "allrecipes.com",
])
def test_resolve_citation_web_never_takes_an_address_as_the_site_name(stated):
    # Cayenne F-878: the model stated the page's URL as its source, and Cayenne shows source_title first.
    host = web_citation("https://www.allrecipes.com/recipe/24002/famous-chili/")
    got = resolve_citation(host, stated, "John Doe")
    assert got == Citation("web", "allrecipes.com", "allrecipes.com", "John Doe")


def test_resolve_citation_with_nothing_known_classifies_the_stated_source():
    assert resolve_citation(None, "Bon Appétit", "Molly Baz") == Citation(
        "person", "bon appétit", "Bon Appétit", "Molly Baz"
    )
    assert resolve_citation(None, "cooking.nytimes.com", None).kind == "web"
    assert resolve_citation(None, "Gemini", None) == Citation("unknown", None, None, None)
    assert resolve_citation(None, None, None) == Citation("unknown", None, None, None)


def test_paprika_source_is_the_citations_one_line():
    assert paprika_source("Italian Food", "Elizabeth David") == "Italian Food — Elizabeth David"
    assert paprika_source("Serious Eats", None) == "Serious Eats"
    assert paprika_source(None, "Elizabeth David") == ""
    assert paprika_source(None, None) == ""


def test_source_citation_takes_only_an_http_address_as_a_page():
    assert source_citation(None, "HTTPS://cooking.nytimes.com/r/1").key == "cooking.nytimes.com"
    assert source_citation(None, "httpbin-notes") == Citation("unknown", None, None, None)
