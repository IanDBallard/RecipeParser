"""The packaged food table: what it covers, that it names what the code names, and its confirmed pairs.

The table is drafted with every cell unconfirmed; only the owner confirms a cell. ``test_confirmed_pairs`` runs
the conversion goldens' pairs against the real table for every pair whose cells are confirmed, and skips, saying
which pairs wait, while none is.
"""
import re
from pathlib import Path

import pytest

from recipeparser.core.region import conversions
from recipeparser.core.region.convert import convert_line, target_name
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import Concept, FoodTable, fold_name, load_table
from recipeparser.models import StructuredIngredient

CONVERSIONS_PY = Path(conversions.__file__)

# The spec's guarded families, every concept of which is guarded (slice 2 spec, *The food table*, `guard`).
GUARDED_FAMILIES = ("curing-salt", "raising-agent", "gelatine", "yeast")
# The spec's *Conversion goldens*: the pairs each guarded family is pinned between, and US-GB for the rest.
GUARD_PAIRS = (("US", "GB"), ("US", "DE"), ("GB", "DE"), ("US", "FR"), ("GB", "AU"), ("CA", "US"))
PLAIN_PAIRS = (("US", "GB"),)
# The figure keys conversions.py reads from a family through confirmed_figure or _family_value.
FAMILY_FIGURES = {
    "wheat-flour": ("flour_cup_g", "baking_powder_per_100g_g", "baking_powder_tsp_g", "salt_tsp_g"),
    "curing-salt": ("cure_g_per_tsp", "whole_salt_max_nitrite_pct"),
}
LANGUAGE = {"FR": "fr", "DE": "de", "AT": "de", "CH": "de", "IT": "it", "ES": "es", "NL": "nl", "BE": "fr"}
UOM = {"US": "US", "CA": "US", "GB": "UK", "IE": "UK", "NZ": "UK", "AU": "AU"}


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table()


def _cells(table: FoodTable) -> list[tuple[str, str | None, str | None]]:
    """Every confirmable cell as (where, status, confirmed_by)."""
    cells = []
    for family in table.families.values():
        cells.append((f"family {family.name}", family.status, family.confirmed_by))
        cells += [(f"figure {family.name}.{key}", figure.status, figure.confirmed_by)
                  for key, figure in family.figures.items()]
    for concept in table.concepts.values():
        cells += [(f"{concept.id} {country}", entry.status, entry.confirmed_by)
                  for country, entry in concept.countries.items()]
    cells += [(f"evidence {entry.pattern}", entry.status, entry.confirmed_by) for entry in table.evidence]
    return cells


def test_loads_and_covers(table: FoodTable) -> None:
    assert len(table.concepts) >= 40
    for concept in table.concepts.values():
        if concept.family in GUARDED_FAMILIES:
            assert concept.guard, f"{concept.id} is in the guarded family {concept.family} but is not guarded"
        if concept.family == "wheat-flour" and "co2_pct" in concept.properties:
            assert concept.guard, f"{concept.id} is a raising flour but is not guarded"
    for where, status, confirmed_by in _cells(table):
        assert status != "confirmed" or confirmed_by, f"{where} is confirmed without confirmed_by"


def test_names_what_the_code_names(table: FoodTable) -> None:
    named = set(re.findall(r'"(cay:[a-z0-9-]+)"', CONVERSIONS_PY.read_text(encoding="utf-8")))
    assert named >= {"cay:baking-powder", *conversions._YEAST_METHODS}
    assert named <= set(table.concepts), f"missing: {sorted(named - set(table.concepts))}"
    for family, keys in FAMILY_FIGURES.items():
        assert set(keys) <= set(table.families[family].figures), family
    # The yeast ratios are filed under the concept ids the conversion reads; none is drafted until one is sourced.
    assert set(table.families["yeast"].figures) <= set(conversions._YEAST_METHODS)
    assert "sheet_g" in table.concept("cay:gelatine-leaf").properties
    assert table.concept("cay:gelatine-leaf").family == table.concept("cay:gelatine-powder").family == "gelatine"

def test_every_figure_and_unsold_entry_is_sourced(table: FoodTable) -> None:
    """The loader holds figures and ``sold: false`` to a source; a sold entry is drafted with one too."""
    for concept in table.concepts.values():
        for country, entry in concept.countries.items():
            assert entry.source is not None, f"{concept.id} {country} has no source"
            assert entry.source.ref.strip(), f"{concept.id} {country} has an empty source"


def test_evidence_is_folded_and_sourced(table: FoodTable) -> None:
    assert table.evidence
    for entry in table.evidence:
        assert entry.source.ref.strip()
        assert fold_name(re.sub(r"\\.", "", entry.pattern)) == " ".join(re.sub(r"\\.", "", entry.pattern).split())


def _pairs(concept: Concept) -> tuple[tuple[str, str], ...]:
    base = GUARD_PAIRS if concept.guard else PLAIN_PAIRS if concept.family in ("cream", "wheat-flour") else ()
    return tuple(pair for a, b in base for pair in ((a, b), (b, a)))


def test_confirmed_pairs(table: FoodTable) -> None:
    ran, waiting = [], []
    for concept in table.concepts.values():
        for source, target in _pairs(concept):
            here, there = concept.countries.get(source), concept.countries.get(target)
            if here is None or there is None:
                continue
            if here.status != "confirmed" or there.status != "confirmed":
                waiting.append(f"{concept.id} {source}->{target}")
                continue
            language = LANGUAGE.get(source, "en")
            name = target_name(concept, language, source) or concept.label
            line = StructuredIngredient(id="ing_01", kind="ingredient", name=name, fallback_string=f"10 g {name}",
                                        amount=10, unit="g", line_index=0)
            got = convert_line(line, concept.id, SourceCountry(source, "stated"), target, LANGUAGE.get(target, "en"),
                               UOM.get(target, "EU"), table, line_index=0, line_language=language)
            assert got is not None, f"{concept.id} {source}->{target} gave no adjustment"
            ran.append(f"{concept.id} {source}->{target}")
    if not ran:
        pytest.skip(f"no confirmed pair yet; {len(waiting)} wait for the owner: {', '.join(waiting)}")
