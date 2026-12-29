"""The source country: the text's own evidence, and ``settle``'s table, one test per row."""
from pathlib import Path
from typing import Literal

import pytest

from recipeparser import config
from recipeparser.core.region.source import (
    Evidence,
    SourceCountry,
    evidence,
    language_countries,
    settle,
    text_country,
    text_votes,
)
from recipeparser.core.region.table import FoodTable, load_table

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


def _country(text: str, table: FoodTable) -> tuple[str, ...]:
    return text_country(text_votes(text, table))


# --- the text's evidence -------------------------------------------------------------------------


def test_canada_mixes(table: FoodTable) -> None:
    assert _country("Watch the colour as the onions caramelize.", table) == ("CA",)


def test_us_spelling_and_words(table: FoodTable) -> None:
    assert _country("Good color. Slice the scallions and chop the cilantro.", table) == ("US",)


def test_commonwealth_tie(table: FoodTable) -> None:
    assert sorted(_country("Check the colour in the centre.", table)) == ["AU", "GB", "IE", "NZ"]


def test_every_match_counts_whatever_its_case_or_accents(table: FoodTable) -> None:
    assert text_votes("COLOR, then colór\nand color", table) == {"US": 3}


def test_unconfirmed_evidence_has_no_vote(table: FoodTable) -> None:
    unconfirmed = tuple(entry.model_copy(update={"status": "unconfirmed"}) for entry in table.evidence)
    assert text_votes("color colour", table.model_copy(update={"evidence": unconfirmed})) == {}


def test_one_vote_is_too_few(table: FoodTable) -> None:
    assert _country("A good color.", table) == ()


def test_no_votes_no_country() -> None:
    assert text_country({}) == ()


def test_the_floor_is_the_config_constant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "REGION_MIN_TEXT_VOTES", 3)
    assert text_country({"US": 2}) == ()
    assert text_country({"US": 3, "CA": 1}) == ("US",)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("fr", ("FR", "BE", "CH", "CA")),
        ("de", ("DE", "AT", "CH")),
        ("it", ("IT", "CH")),
        ("es", ("ES",)),
        ("nl", ("NL", "BE")),
        ("en", ("US", "GB", "CA", "AU", "IE", "NZ")),
        ("pl", ()),
    ],
)
def test_language_countries(language: str, expected: tuple[str, ...]) -> None:
    assert language_countries(language) == expected


# --- settle, in the order of its table -------------------------------------------------------------


def test_unheld_region_unknown(table: FoodTable) -> None:
    assert settle("JP", "stated", "en", ("US",), table) == SourceCountry(None, "unknown")


@pytest.mark.parametrize("region_from", ["stated", None])
def test_stated_region_wins(table: FoodTable, region_from: str | None) -> None:
    assert settle("GB", region_from, "en", ("US",), table) == SourceCountry("GB", "stated")


def test_measured_region_agreed(table: FoodTable) -> None:
    assert settle("GB", "measures", "en", ("GB",), table) == SourceCountry("GB", "agreed")


@pytest.mark.parametrize("text_choice", [("US",), ("GB", "IE")])
def test_measured_region_the_text_does_not_name_unknown(table: FoodTable, text_choice: tuple[str, ...]) -> None:
    assert settle("GB", "measures", "en", text_choice, table) == SourceCountry(None, "unknown")


def test_measures_alone_propose_nothing(table: FoodTable) -> None:
    assert settle("GB", "measures", "en", (), table) == SourceCountry(None, "unknown")


def test_one_text_country(table: FoodTable) -> None:
    assert settle(None, None, "en", ("US",), table) == SourceCountry("US", "text")


def test_a_tie_proposes_nothing(table: FoodTable) -> None:
    assert settle(None, None, "en", ("US", "GB"), table) == SourceCountry(None, "unknown")


def test_no_evidence_unknown(table: FoodTable) -> None:
    assert settle(None, None, "en", (), table) == SourceCountry(None, "unknown")


def test_english_evidence_does_not_count_in_another_language(table: FoodTable) -> None:
    assert settle(None, None, "fr", ("US",), table) == SourceCountry(None, "unknown")
    assert settle("US", "measures", "fr", ("US",), table) == SourceCountry(None, "unknown")


@pytest.mark.parametrize(
    ("basis", "allows"), [("stated", True), ("agreed", True), ("text", False), ("unknown", False)]
)
def test_text_basis_no_amounts(basis: str, allows: bool) -> None:
    assert SourceCountry("US", basis).allows_amounts is allows


# --- the evidence for the cook's question ------------------------------------------------------------


@pytest.mark.parametrize(
    ("region", "region_from", "stated", "measures"),
    [
        ("GB", "stated", "GB", None),
        ("GB", "measures", None, "GB"),
        ("GB", None, None, None),
        (None, None, None, None),
    ],
)
def test_evidence_names_where_each_came_from(
    region: str | None,
    region_from: Literal["stated", "measures"] | None,
    stated: str | None,
    measures: str | None,
) -> None:
    assert evidence(region, region_from, {"US": 2}).as_json() == {
        "stated": stated,
        "measures": measures,
        "votes": {"US": 2},
    }


def test_evidence_keeps_its_own_votes() -> None:
    votes = {"US": 2}
    held = evidence(None, None, votes)
    votes["US"] = 3
    assert held == Evidence(None, None, {"US": 2})
