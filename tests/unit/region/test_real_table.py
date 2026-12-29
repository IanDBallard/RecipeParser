"""The packaged food table: what it covers, that it names what the code names, and its confirmed pairs.

The table is drafted with every cell unconfirmed; only the owner confirms a cell. ``test_confirmed_pairs`` runs
the conversion goldens' pairs against the real table for every pair whose cells are confirmed, and skips, saying
which pairs wait, while none is. Each pair it runs is held to the answer written for it in ``EXPECTED``: a cell
confirmed one by one can still change what a pair does, so the owner sees the pair's answer, not only its cells.
"""
import re
from pathlib import Path

import pytest
import yaml

from recipeparser.core.region import conversions
from recipeparser.core.region.convert import convert_line, target_name
from recipeparser.core.region.match import candidates
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import Concept, CountryEntry, FoodTable, fold_name, load_table
from recipeparser.models import StructuredIngredient

CONVERSIONS_PY = Path(conversions.__file__)
FOODS_YAML = CONVERSIONS_PY.parents[2] / "data" / "foods.yaml"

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

# What each pair gives once its cells are confirmed, as the table is drafted: (kind, the new line's amount, whether
# a line is added), for a "10 g <name>" line. Worked out on a copy of foods.yaml with every cell confirmed
# (2026-12-23); a pair whose answer changes with a confirmed figure or name has its row changed with it.
EXPECTED: dict[tuple[str, str, str], tuple[str | None, float | None, bool]] = {
    ("Q95388739", "US", "GB"): ("rename", 10, False),
    ("Q95388739", "GB", "US"): ("rename", 10, False),
    # Drafted 2026-12-27: US bread flour is British strong flour, US whole wheat flour British wholemeal flour.
    ("Q3066934", "US", "GB"): ("rename", 10, False),
    ("Q3066934", "GB", "US"): ("rename", 10, False),
    ("Q13225835", "US", "GB"): ("rename", 10, False),
    ("Q13225835", "GB", "US"): ("rename", 10, False),
    # Same name, and no cell says how strong its baking powder is: nothing changes and no note is added (2026-12-28).
    ("cay:baking-powder", "US", "GB"): (None, None, False),
    ("cay:baking-powder", "GB", "US"): (None, None, False),
    ("cay:baking-powder", "CA", "US"): (None, None, False),
    ("cay:baking-powder", "US", "CA"): (None, None, False),
    # No nitrite figure for Nitritpökelsalz is drafted, so the dose is not worked out.
    ("cay:cure-1", "US", "DE"): ("keep_note", None, False),
    # DE sells no cure #1: a guarded product is never read as the one the source sells instead.
    ("cay:cure-1", "DE", "US"): ("keep_note", None, False),
    ("cay:cure-1", "US", "FR"): ("keep_note", None, False),
    ("cay:cure-1", "FR", "US"): ("keep_note", None, False),
    ("cay:cure-1", "CA", "US"): ("rename_note", None, False),
    ("cay:cure-1", "US", "CA"): ("rename_note", None, False),
    # Cure #2 (nitrite with nitrate) is sold only in the US: every other country keeps the line with its note.
    ("cay:cure-2", "US", "DE"): ("keep_note", None, False),
    ("cay:cure-2", "DE", "US"): ("keep_note", None, False),
    ("cay:cure-2", "US", "FR"): ("keep_note", None, False),
    ("cay:cure-2", "FR", "US"): ("keep_note", None, False),
    ("cay:cure-2", "CA", "US"): ("keep_note", None, False),
    ("cay:cure-2", "US", "CA"): ("keep_note", None, False),
    # The US sells no self-raising flour: kept, never read as all-purpose flour with its raising agent lost.
    ("cay:self-raising-flour", "US", "GB"): ("keep_note", None, False),
    ("cay:self-raising-flour", "GB", "US"): ("convert", 10, True),
    # Same name, no figure on either side: left alone (2026-12-28).
    ("cay:self-raising-flour", "GB", "AU"): (None, None, False),
    ("cay:self-raising-flour", "AU", "GB"): (None, None, False),
    # Drafted 2026-12-27: Canada's self-rising flour is the US's (Canadian Nutrient File 4444); kept with the note.
    ("cay:self-rising-flour", "CA", "US"): ("rename_note", None, False),
    ("cay:self-rising-flour", "US", "CA"): ("rename_note", None, False),
}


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


def _needs_family(here: CountryEntry, there: CountryEntry) -> bool:
    """Whether convert_line reads the family's status for this pair: a conversion, or figures that differ."""
    shared = [key for key in here.figures if key in there.figures]
    return not there.sold or any(here.figures[key] != there.figures[key] for key in shared)


def _run_confirmed_pairs(table: FoodTable) -> tuple[list[str], list[str]]:
    """Every pair whose cells, and family where it goes through one, are confirmed, held to its ``EXPECTED`` answer.

    Returns (ran, waiting).
    """
    ran, waiting = [], []
    for concept in table.concepts.values():
        for source, target in _pairs(concept):
            here, there = concept.countries.get(source), concept.countries.get(target)
            if here is None or there is None:
                continue
            family = table.families[concept.family] if concept.family else None
            family_waits = family is not None and family.status != "confirmed" and _needs_family(here, there)
            if here.status != "confirmed" or there.status != "confirmed" or family_waits:
                waiting.append(f"{concept.id} {source}->{target}")
                continue
            language = LANGUAGE.get(source, "en")
            name = target_name(concept, language, source) or concept.label
            line = StructuredIngredient(id="ing_01", kind="ingredient", name=name, fallback_string=f"10 g {name}",
                                        amount=10, unit="g", line_index=0)
            got = convert_line(line, concept.id, SourceCountry(source, "stated"), target, LANGUAGE.get(target, "en"),
                               UOM.get(target, "EU"), table, line_index=0, line_language=language)
            pair = (concept.id, source, target)
            assert pair in EXPECTED, f"{concept.id} {source}->{target} is confirmed: write its answer in EXPECTED"
            answer = (None if got is None else got.kind,
                      None if got is None or got.new_line is None else got.new_line.amount,
                      got is not None and got.added_line is not None)
            assert answer == EXPECTED[pair], f"{concept.id} {source}->{target}: {answer}"
            if concept.guard and got is not None:
                assert got.note, f"{concept.id} {source}->{target}: a guarded line has no note"
            ran.append(f"{concept.id} {source}->{target}")
    return ran, waiting


def test_confirmed_pairs(table: FoodTable) -> None:
    ran, waiting = _run_confirmed_pairs(table)
    if not ran:
        pytest.skip(f"no confirmed pair yet; {len(waiting)} wait for the owner: {', '.join(waiting)}")


def _all_confirmed(node: object) -> None:
    if isinstance(node, dict):
        if node.get("status") == "unconfirmed":
            node.update(status="confirmed", confirmed_by="test", confirmed_on="2026-12-23")
        for value in node.values():
            _all_confirmed(value)
    elif isinstance(node, list):
        for value in node:
            _all_confirmed(value)


def test_expected_answers_hold_once_confirmed(tmp_path: Path) -> None:
    """``EXPECTED`` is checked today, on a copy of the table with every cell confirmed, and covers every pair."""
    data = yaml.safe_load(FOODS_YAML.read_text(encoding="utf-8"))
    data = {key: value for key, value in data.items() if not str(key).startswith("x-")}
    _all_confirmed(data)
    path = tmp_path / "foods.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    ran, waiting = _run_confirmed_pairs(load_table(path))
    assert waiting == []
    assert sorted(ran) == sorted(f"{concept} {a}->{b}" for concept, a, b in EXPECTED)


CURE_2_DE = ("No equivalent is sold here: nitrite is sold only mixed with salt, and that nitrite curing salt has no "
             "nitrate. Follow a recipe written for nitrite curing salt.")
CURING_NOTE = "Curing salts differ in nitrite from country to country: never swap one for another by the same amount."


@pytest.mark.parametrize("name", ["Cure #2", "Prague Powder #2", "Insta Cure #2"])
def test_cure_2_for_a_german_cook_is_kept_with_its_notes(table: FoodTable, name: str) -> None:
    concept = table.concept("cay:cure-2")
    assert concept.guard and concept.family == "curing-salt"
    assert all(not entry.sold and entry.use is None and entry.note
               for country, entry in concept.countries.items() if country != "US")
    line = StructuredIngredient(id="ing_01", kind="ingredient", name=name, fallback_string=f"1 tsp {name}",
                                amount=1, unit="tsp", line_index=0)
    got = convert_line(line, "cay:cure-2", SourceCountry("US", "stated"), "DE", "de", "EU", table, line_index=0,
                       line_language="en")
    assert got is not None
    assert (got.kind, got.new_line, got.added_line) == ("keep_note", None, None)
    assert got.note == f"Not checked for US and DE yet. {CURE_2_DE} {CURING_NOTE}"


@pytest.mark.parametrize("text", ["1 cup cake and pastry flour, sifted", "250g Cake & Pastry Flour"])
def test_cake_and_pastry_flour_is_its_own_food(table: FoodTable, text: str) -> None:
    """Canada's cake and pastry flour is one food (owner, 2026-12-27), never read as the US's pastry flour."""
    line = StructuredIngredient(id="ing_01", kind="ingredient", name=text, fallback_string=text, line_index=0)
    found = candidates([line], "en", table)
    assert [candidate.concept_ids for candidate in found] == [("cay:cake-and-pastry-flour",)]
