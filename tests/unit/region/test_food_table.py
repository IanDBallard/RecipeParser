"""The food table's loader and the rules it holds every table to."""
import tomllib
from pathlib import Path

import pytest

from recipeparser.core.region.table import FAMILIES, TABLE_COUNTRIES, load_table
from recipeparser.exceptions import FoodTableError

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = ROOT / "tests" / "fixtures" / "region" / "foods_fixture.yaml"


def test_fixture_loads() -> None:
    table = load_table(FIXTURE)
    assert table.concept("cay:double-cream").countries["GB"].figures["fat_pct"].value == 48
    assert table.concepts["cay:cilantro"].names["en"][1].regions == ("GB", "IE", "AU", "NZ")


def test_packaged_table_loads() -> None:
    table = load_table()
    assert table.countries == TABLE_COUNTRIES
    assert set(table.families) == FAMILIES


def test_package_data_ships_foods_yaml() -> None:
    with open(ROOT / "pyproject.toml", "rb") as f:
        project = tomllib.load(f)
    assert "data/*.yaml" in project["tool"]["setuptools"]["package-data"]["recipeparser"]


def test_unknown_concept_raises() -> None:
    with pytest.raises(FoodTableError, match="cay:nothing"):
        load_table(FIXTURE).concept("cay:nothing")


def test_missing_file_raises_and_names_it(tmp_path: Path) -> None:
    with pytest.raises(FoodTableError, match="absent.yaml"):
        load_table(tmp_path / "absent.yaml")


# (case id, text in the fixture, what replaces it, the broken rule's phrase)
BROKEN = [
    ("family_unknown", "family: cream  # double", "family: dairy", "is not in families"),
    ("country_unknown", "      IE:  # double cream", "      ZZ:", "is not in countries"),
    ("figure_without_source", "basis: typical, source: *fx}  # double GB", "basis: typical}", "needs a source"),
    ("not_sold_without_source", "use: cay:heavy-cream\n        source: *fx\n", "use: cay:heavy-cream\n",
     "needs a source"),
    ("not_sold_without_use", "        use: cay:heavy-cream\n", "", "needs a use key"),
    ("use_null_without_note", "        note: No equivalent is sold here.\n", "", "use: null needs a note"),
    ("use_unknown_concept", "use: cay:heavy-cream", "use: cay:no-such-cream", "names no concept"),
    ("use_other_family", "use: cay:heavy-cream", "use: cay:baking-powder", "another family"),
    ("confirmed_entry_without_by", "confirmed_by: fixture  # double GB", "", "confirmed_by and confirmed_on"),
    ("confirmed_family_without_on", "confirmed_on: 2026-12-23  # cream family", "", "confirmed_by and confirmed_on"),
    ("confirmed_evidence_without_by", "confirmed_by: fixture  # colour", "", "confirmed_by and confirmed_on"),
    ("same_name_twice", "{text: whipping cream, regions: [GB]}", "{text: Double  Cream, regions: [GB]}",
     "both claim the name"),
    ("same_name_no_regions", "de: [Koriander]", "de: [Koriander, Schlagsahne]", "both claim the name"),
    ("unknown_conversion", "conversion: cream", "conversion: magic", "unknown conversion"),
    ("no_family_properties", "label: cream cheese\n    family: null",
     "label: cream cheese\n    family: null\n    properties: [fat_pct]", "no family has no properties"),
    ("no_family_figures", "en: [cream cheese]\n    countries:\n      US:\n        sold: true\n",
     "en: [cream cheese]\n    countries:\n      US:\n        sold: true\n"
     "        figures: {fat_pct: {value: 33, unit: pct, basis: typical, source: *fx}}\n",
     "no family has no figures"),
    ("no_family_use", "en: [cream cheese]\n    countries:\n      US:\n        sold: true\n",
     "en: [cream cheese]\n    countries:\n      US:\n        sold: false\n        use: cay:cilantro\n",
     "needs a family to convert by"),
    ("guard_without_family", "label: cilantro\n    family: null", "label: cilantro\n    family: null\n    guard: true",
     "guarded concept needs a family"),
    ("figure_not_a_property", "fat_pct: {value: 48", "protein_pct: {value: 48", "not one of its properties"),
    ("impossible_date", "confirmed_on: 2026-12-23  # cream family", "confirmed_on: 2026-13-01", "could not be read"),
    ("repeated_key", "      IE:  # double cream", "      GB:", "repeated key 'GB'"),
    ("name_region_unknown", "regions: [GB, IE]", "regions: [UK]", "region UK is not in countries"),
    ("evidence_country_unknown", "countries: [US]\n    kind", "countries: [USA]\n    kind",
     "country USA is not in countries"),
    ("confirmed_family_figure_without_by", "confirmed_by: fixture  # flour figure", "",
     "confirmed_by and confirmed_on"),
    ("bad_pattern", r"'\bcolour\b'", "'(colour'", "not a regular expression"),
    # Evidence is matched against folded text, so a pattern with a capital, an accent or a curly apostrophe
    # could never match.
    ("pattern_capital", r"'\bcolour\b'", r"'\bColour\b'", "not in folded form"),
    ("pattern_accent", r"'\bcolour\b'", r"'\bcolour\b|\bcreme fraîche\b'", "not in folded form"),
    ("pattern_curly_apostrophe", r"'\bcolour\b'", "'\\bconfectioners\u2019 sugar\\b'", "not in folded form"),
    ("guard_family_without_note",
     '    note: "Curing salts differ in nitrite from country to country: never swap one for another by the same '
     'amount."\n', "", "family curing-salt needs a note"),
]


@pytest.mark.parametrize("old,new,phrase", [c[1:] for c in BROKEN], ids=[c[0] for c in BROKEN])
def test_rejects(tmp_path: Path, old: str, new: str, phrase: str) -> None:
    text = FIXTURE.read_text(encoding="utf-8")
    assert old in text
    broken = tmp_path / "broken.yaml"
    broken.write_text(text.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(FoodTableError, match=phrase) as raised:
        load_table(broken)
    assert "broken.yaml" in str(raised.value)


def test_recognise_only_name_may_be_shared(tmp_path: Path) -> None:
    text = FIXTURE.read_text(encoding="utf-8")
    shared = tmp_path / "shared.yaml"
    shared.write_text(
        text.replace("de: [Koriander]", "de: [Koriander, {text: Schlagsahne, recognise_only: true}]", 1),
        encoding="utf-8",
    )
    assert load_table(shared).concept("cay:cilantro").names["de"][1].recognise_only


def test_folded_pattern_keeps_its_escapes(tmp_path: Path) -> None:
    """A regular expression's own escapes (\\b, \\w, \\S) are not text, so their capitals are allowed."""
    text = FIXTURE.read_text(encoding="utf-8")
    escaped = tmp_path / "escaped.yaml"
    escaped.write_text(text.replace(r"'\bcolour\b'", r"'\bcolour\b(?=\S|\W|$)'", 1), encoding="utf-8")
    assert load_table(escaped).evidence[0].pattern == r"\bcolour\b(?=\S|\W|$)"
