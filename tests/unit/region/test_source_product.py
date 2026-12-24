"""Goldens for the source product (slice 2 spec, *Recognising a line*, step 4), one per source-side ``use`` in the
fixture.

A concept that is not guarded is read as the product its source country sells (a UK recipe's "heavy cream" is the
double cream a UK cook buys). A guarded one is never: reading it as another product changes its strength with no
conversion, so the line is kept as written, with a note and its family's note, and no amount or name changes.
"""
from pathlib import Path

import pytest
import yaml

from recipeparser.core.region.convert import convert_line
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.models import StructuredIngredient

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"
CURING = "Curing salts differ in nitrite from country to country: never swap one for another by the same amount."
FLOUR = "Flours differ from country to country in protein and in what is added to them."
GELATINE = "Gelatine leaves differ in weight from country to country: check the packet."
YEAST = "Fresh, active dry and instant yeast are used in different amounts and ways."


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


def _line(text: str, name: str, amount: float | None, unit: str | None) -> StructuredIngredient:
    return StructuredIngredient(id="ing_01", kind="ingredient", name=name, fallback_string=text, amount=amount,
                                unit=unit, line_index=0)


# (line, its name, amount, unit, the concept the model chose, source, target, the cook's language, family note)
GUARDED = [
    ("5 g Prague Powder #1", "Prague Powder #1", 5, "g", "cay:cure-1", "DE", "US", "en", CURING),
    ("5 g Prague Powder #1", "Prague Powder #1", 5, "g", "cay:cure-1", "DE", "AT", "de", CURING),
    ("5 g Prague Powder #1", "Prague Powder #1", 5, "g", "cay:cure-1", "AT", "DE", "de", CURING),
    ("5 g Prague Powder #1", "Prague Powder #1", 5, "g", "cay:cure-1", "FR", "DE", "de", CURING),
    ("5 g nitrite curing salt", "nitrite curing salt", 5, "g", "cay:nitrite-curing-salt", "US", "DE", "de", CURING),
    ("200 g self-raising flour", "self-raising flour", 200, "g", "cay:self-raising-flour", "US", "GB", "en", FLOUR),
    ("200 g self-raising flour", "self-raising flour", 200, "g", "cay:self-raising-flour", "DE", "GB", "en", FLOUR),
    ("200 g self-rising flour", "self-rising flour", 200, "g", "cay:self-rising-flour", "GB", "US", "en", FLOUR),
    ("4 gelatine leaves", "gelatine leaves", 4, None, "cay:gelatine-leaf", "US", "GB", "en", GELATINE),
    ("7 g powdered gelatine", "powdered gelatine", 7, "g", "cay:gelatine-powder", "FR", "GB", "en", GELATINE),
    ("20 g fresh yeast", "fresh yeast", 20, "g", "cay:yeast-fresh", "US", "DE", "de", YEAST),
    ("7 g active dry yeast", "active dry yeast", 7, "g", "cay:yeast-active-dry", "DE", "US", "en", YEAST),
]


@pytest.mark.parametrize(("text", "name", "amount", "unit", "concept_id", "source", "target", "language", "family"),
                         GUARDED)
@pytest.mark.parametrize("basis", ["stated", "text"])
def test_a_guarded_product_the_source_does_not_sell_is_kept(
    table: FoodTable, text: str, name: str, amount: float, unit: str | None, concept_id: str, source: str,
    target: str, language: str, family: str, basis: str,
) -> None:
    line = _line(text, name, amount, unit)
    got = convert_line(line, concept_id, SourceCountry(source, basis), target, language, "metric", table,
                       line_index=2, line_language="en")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None and got.added_line is None
    assert got.concept_id == concept_id
    assert got.note == f"{name}: not sold in {source}; kept as written. {family}"
    assert got.was == line


def test_an_unchecked_source_cell_says_so(tmp_path: Path) -> None:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    cell = data["concepts"]["cay:cure-1"]["countries"]["DE"]
    cell["status"] = "unconfirmed"
    del cell["confirmed_by"], cell["confirmed_on"]
    path = tmp_path / "foods.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    got = convert_line(_line("5 g Prague Powder #1", "Prague Powder #1", 5, "g"), "cay:cure-1",
                       SourceCountry("DE", "stated"), "US", "en", "metric", load_table(path), line_index=0,
                       line_language="en")
    assert got is not None
    assert (got.kind, got.new_line, got.concept_id) == ("keep_note", None, "cay:cure-1")
    assert got.note == f"Not checked for DE yet. {CURING}"


@pytest.mark.parametrize(("source", "target"), [("GB", "IE"), ("IE", "GB")])
def test_a_plain_product_is_read_as_the_source_sells_it(table: FoodTable, source: str, target: str) -> None:
    # Not guarded: a UK or Irish recipe's "heavy cream" is the double cream sold there, by the same amount.
    got = convert_line(_line("300 ml heavy cream", "heavy cream", 300, "ml"), "cay:heavy-cream",
                       SourceCountry(source, "stated"), target, "en", "metric", table, line_index=0)
    assert got is not None
    assert (got.kind, got.concept_id, got.note) == ("rename", "cay:double-cream", None)
    assert got.new_line is not None
    assert (got.new_line.fallback_string, got.new_line.amount, got.new_line.unit) == ("300 ml double cream", 300, "ml")


def test_a_plain_product_read_as_the_source_sells_it_then_converts(table: FoodTable) -> None:
    # A US recipe's "double cream" is the heavy cream a US cook buys; for a GB cook that is double cream, which
    # the line already says, so it is kept with the cream note and never a changed amount.
    got = convert_line(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream",
                       SourceCountry("US", "stated"), "GB", "en", "metric", table, line_index=0)
    assert got is not None
    assert (got.kind, got.concept_id, got.new_line, got.added_line) == ("rename_note", "cay:heavy-cream", None, None)
