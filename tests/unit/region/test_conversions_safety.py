"""Goldens for the curing salt, cream and gelatine conversions: the pairs the spec names, against the fixture.

Curing salt dosing errors are dangerous, so every case pins the kind, the amount, the unit and the note.
"""
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from recipeparser.core.region.conversions import cream, curing_salt, gelatine
from recipeparser.core.region.convert import (
    CONVERSION_FUNCTIONS,
    ConversionInput,
    Converted,
    Refusal,
    convert_line,
)
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.exceptions import FoodTableError
from recipeparser.models import StructuredIngredient

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


def _line(text: str, name: str, amount: float | None = None, unit: str | None = None,
          **more: object) -> StructuredIngredient:
    return StructuredIngredient(id="ing_01", kind="ingredient", name=name, fallback_string=text, amount=amount,
                                unit=unit, line_index=2, **more)


def _edited(tmp_path: Path, edit: Callable[[dict], None]) -> FoodTable:
    data = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    edit(data)
    path = tmp_path / "foods.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return load_table(path)


def _unconfirm(cell: dict) -> None:
    cell["status"] = "unconfirmed"
    cell.pop("confirmed_by", None)
    cell.pop("confirmed_on", None)


# (id, concept, source, target, language, (text, name, amount, unit), kind, amount, unit, note holds)
GOLDENS = [
    # Curing salt. US cure #1 is 6.25 % nitrite, DE and AT nitrite curing salt 0.4-0.6 % (midpoint 0.5).
    ("cure_US_DE_grams", "cay:cure-1", "US", "DE", "de", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "convert", 62.5, "g", "12.5 times as much Nitritpökelsalz as Prague Powder #1"),
    ("cure_US_DE_grams_range", "cay:cure-1", "US", "DE", "de", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "convert", 62.5, "g", "0.4–0.6 % nitrite"),
    ("cure_US_DE_grams_salt", "cay:cure-1", "US", "DE", "de", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "convert", 62.5, "g", "reduce the recipe's other salt by about 57.5 g"),
    ("cure_US_DE_teaspoon", "cay:cure-1", "US", "DE", "de",
     ("1 tsp pink curing salt", "pink curing salt", 1, "tsp"), "convert", 75, "g", "6 g a teaspoon"),
    ("cure_US_DE_to_taste", "cay:cure-1", "US", "DE", "de", ("pink salt, to taste", "pink salt", None, None),
     "keep_note", None, None, "12.5 times as much Nitritpökelsalz as pink salt"),
    ("cure_US_DE_cups", "cay:cure-1", "US", "DE", "de", ("1 cup Prague Powder #1", "Prague Powder #1", 1, "cup"),
     "keep_note", 1, "cup", "12.5 times as much"),
    ("cure_US_DE_tablespoon", "cay:cure-1", "US", "DE", "de",
     ("1 tbsp Prague Powder #1", "Prague Powder #1", 1, "tbsp"), "keep_note", 1, "tbsp", "weigh it"),
    ("cure_US_DE_pinch", "cay:cure-1", "US", "DE", "de", ("1 pinch Prague Powder #1", "Prague Powder #1", 1, "pinch"),
     "keep_note", 1, "pinch", "12.5 times as much"),
    ("cure_DE_US", "cay:nitrite-curing-salt", "DE", "US", "en", ("20 g Nitritpökelsalz", "Nitritpökelsalz", 20, "g"),
     "convert", 1.6, "g", "1 part Prague Powder #1 for every 12.5 parts Nitritpökelsalz"),
    ("cure_DE_US_salt", "cay:nitrite-curing-salt", "DE", "US", "en",
     ("20 g Nitritpökelsalz", "Nitritpökelsalz", 20, "g"), "convert", 1.6, "g", "add about 18.4 g of plain salt"),
    ("cure_US_AT", "cay:cure-1", "US", "AT", "de", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "convert", 62.5, "g", "12.5 times as much Nitritpökelsalz"),
    ("cure_US_AT_ounces", "cay:cure-1", "US", "AT", "de", ("1 oz Prague Powder #1", "Prague Powder #1", 1, "oz"),
     "convert", 12.5, "oz", "12.5 times as much"),
    ("cure_US_GB", "cay:cure-1", "US", "GB", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "keep_note", 5, "g", "No equivalent is sold here."),
    ("cure_GB_US", "cay:cure-1", "GB", "US", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "rename_note", 5, "g", "never swap one for another"),
    ("cure_GB_DE", "cay:cure-1", "GB", "DE", "de", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "keep_note", 5, "g", "nitrite content"),
    ("cure_DE_GB", "cay:nitrite-curing-salt", "DE", "GB", "en", ("20 g Nitritpökelsalz", "Nitritpökelsalz", 20, "g"),
     "keep_note", 20, "g", "not sold here"),
    # FR states 0.6 % alone: 6.25 / 0.6 = 10.4, three figures.
    ("cure_US_FR", "cay:cure-1", "US", "FR", "fr", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "convert", 52.1, "g", "10.4 times as much sel nitrité"),
    ("cure_FR_US", "cay:nitrite-curing-salt", "FR", "US", "en", ("20 g sel nitrité", "sel nitrité", 20, "g"),
     "convert", 1.92, "g", "0.6 % nitrite"),
    ("cure_GB_AU", "cay:cure-1", "GB", "AU", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "rename_note", 5, "g", "never swap one for another"),
    ("cure_AU_GB", "cay:cure-1", "AU", "GB", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "keep_note", 5, "g", "No equivalent is sold here."),
    ("cure_US_CA", "cay:cure-1", "US", "CA", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "rename_note", 5, "g", "never swap one for another"),
    ("cure_CA_US", "cay:cure-1", "CA", "US", "en", ("5 g Prague Powder #1", "Prague Powder #1", 5, "g"),
     "rename_note", 5, "g", "never swap one for another"),
    # Cream: never an amount change.
    ("cream_GB_US", "cay:double-cream", "GB", "US", "en", ("300 ml double cream", "double cream", 300, "ml"),
     "rename_note", 300, "ml", "Whips stiffly and boils without splitting."),
    ("cream_US_GB", "cay:heavy-cream", "US", "GB", "en", ("1 cup heavy cream", "heavy cream", 1, "cup"),
     "rename_note", 1, "cup", "about 48 % fat against 36 %"),
    # Gelatine: GB leaves 2 g, AU 1.6 g, FR 2 g; DE states none, so the family's 1.7 g. Leaf to leaf keeps the
    # count. A guarded concept is never shown without a note.
    ("gelatine_GB_US", "cay:gelatine-leaf", "GB", "US", "en", ("4 gelatine leaves", "gelatine leaves", 4, None),
     "convert", 8, "g", "2 g each"),
    ("gelatine_US_GB", "cay:gelatine-powder", "US", "GB", "en",
     ("1 tbsp unflavored gelatin", "unflavored gelatin", 1, "tbsp"), "rename_note", 1, "tbsp", "differ in weight"),
    ("gelatine_DE_US", "cay:gelatine-leaf", "DE", "US", "en", ("3 Blattgelatine", "Blattgelatine", 3, None),
     "convert", 5.1, "g", "1.7 g each"),
    ("gelatine_GB_DE", "cay:gelatine-leaf", "GB", "DE", "de", ("4 gelatine leaves", "gelatine leaves", 4, None),
     "rename_note", 4, None, "differ in weight"),
    ("gelatine_DE_GB", "cay:gelatine-leaf", "DE", "GB", "en", ("3 Blattgelatine", "Blattgelatine", 3, None),
     "rename_note", 3, None, "differ in weight"),
    ("gelatine_US_FR", "cay:gelatine-powder", "US", "FR", "en",
     ("10 g unflavored gelatin", "unflavored gelatin", 10, "g"), "convert", 5, None, "2 g each"),
    ("gelatine_US_FR_half", "cay:gelatine-powder", "US", "FR", "en",
     ("7.3 g unflavored gelatin", "unflavored gelatin", 7.3, "g"), "convert", 3.5, None, "3.65 leaves"),
    ("gelatine_US_FR_spoon", "cay:gelatine-powder", "US", "FR", "en",
     ("1 tbsp unflavored gelatin", "unflavored gelatin", 1, "tbsp"), "keep_note", 1, "tbsp", "2 g each"),
    ("gelatine_FR_US", "cay:gelatine-leaf", "FR", "US", "en", ("3 gelatine leaves", "gelatine leaves", 3, None),
     "convert", 6, "g", "2 g each"),
    ("gelatine_FR_US_unread", "cay:gelatine-leaf", "FR", "US", "en",
     ("gelatine leaves, as needed", "gelatine leaves", None, None), "keep_note", None, None, "2 g each"),
    ("gelatine_GB_AU_leaf", "cay:gelatine-leaf", "GB", "AU", "en", ("4 gelatine leaves", "gelatine leaves", 4, None),
     "rename_note", 4, None, "1.6 g here against 2 g"),
    ("gelatine_AU_GB_leaf", "cay:gelatine-leaf", "AU", "GB", "en", ("4 gelatine leaves", "gelatine leaves", 4, None),
     "rename_note", 4, None, "2 g here against 1.6 g"),
]


@pytest.mark.parametrize(
    "concept,source,target,language,given,kind,amount,unit,note",
    [case[1:] for case in GOLDENS],
    ids=[case[0] for case in GOLDENS],
)
def test_golden(table: FoodTable, concept: str, source: str, target: str, language: str,
                given: tuple, kind: str, amount: float | None, unit: str | None, note: str) -> None:
    line = _line(*given)
    got = convert_line(line, concept, SourceCountry(source, "stated"), target, language, "metric", table,
                       line_index=2)
    assert got is not None
    assert got.kind == kind
    shown = got.new_line or got.was
    assert (shown.amount, shown.unit) == (amount, unit)
    assert got.note is not None and note in got.note
    if kind == "keep_note":
        assert got.new_line is None
    assert got.added_line is None


# Powdered gelatine keeps its name and no cell weighs it: nothing changes, and no note says it differs.
@pytest.mark.parametrize("source,target,language,given", [
    ("US", "DE", "de", ("10 g unflavored gelatin", "unflavored gelatin", 10, "g")),
    ("GB", "AU", "en", ("10 g powdered gelatine", "powdered gelatine", 10, "g")),
    ("US", "CA", "en", ("10 g unflavored gelatin", "unflavored gelatin", 10, "g")),
], ids=["gelatine_US_DE", "gelatine_GB_AU_powder", "gelatine_US_CA"])
def test_unchanged_powdered_gelatine_with_no_figure_is_left_alone(table: FoodTable, source: str, target: str,
                                                                 language: str, given: tuple) -> None:
    got = convert_line(_line(*given), "cay:gelatine-powder", SourceCountry(source, "stated"), target, language,
                       "metric", table, line_index=2)
    assert got is None


def test_curing_salt_line_is_written_anew(table: FoodTable) -> None:
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g", measure_food="curing salt", g_per_ml=1.2)
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "stated"), "DE", "de", "metric", table, line_index=2)
    assert got is not None and got.new_line is not None
    # The text shows the new amount: an old amount under a new product's name would be 12 times the nitrite.
    assert got.new_line.fallback_string == "62.5 g Nitritpökelsalz"
    assert got.new_line.name == "Nitritpökelsalz"
    assert (got.new_line.measure_food, got.new_line.g_per_ml, got.new_line.g_each) == (None, None, None)
    assert got.was == line


def test_curing_salt_teaspoon_line_drops_its_second_measure(table: FoodTable) -> None:
    line = _line("1 tsp (5 ml) Prague Powder #1", "Prague Powder #1", 1, "tsp", also_amount=5, also_unit="ml")
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "stated"), "DE", "de", "metric", table, line_index=2)
    assert got is not None and got.new_line is not None
    shown = got.new_line
    assert (shown.amount, shown.unit, shown.also_amount, shown.also_unit) == (75, "g", None, None)
    assert shown.fallback_string == "75 g Nitritpökelsalz"


def test_curing_salt_dual_mass_line_scales_both(table: FoodTable) -> None:
    line = _line("5 g (0.18 oz) Prague Powder #1", "Prague Powder #1", 5, "g", also_amount=0.18, also_unit="oz")
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "stated"), "DE", "de", "metric", table, line_index=2)
    assert got is not None and got.new_line is not None
    assert (got.new_line.amount, got.new_line.also_amount, got.new_line.also_unit) == (62.5, 2.25, "oz")


def test_a_curing_salt_heading_is_refused(table: FoodTable) -> None:
    heading = StructuredIngredient(id="h1", kind="heading", name="Cure", fallback_string="Cure", amount=1, unit="g")
    given = _input(table, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", heading, "Nitritpökelsalz")
    result = curing_salt(given)
    assert isinstance(result, Refusal)
    assert "12.5 times as much" in result.note


def test_curing_salt_needs_its_teaspoon_figure_confirmed(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["curing-salt"]["figures"]["cure_g_per_tsp"]))
    line = _line("1 tsp pink curing salt", "pink curing salt", 1, "tsp")
    result = curing_salt(_input(edited, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", line, "Nitritpökelsalz"))
    assert isinstance(result, Refusal)
    assert "12.5 times as much" in result.note
    # A weighed line needs no teaspoon figure.
    weighed = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    weighed_result = curing_salt(
        _input(edited, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", weighed, "Nitritpökelsalz"))
    assert isinstance(weighed_result, Converted)


def test_curing_salt_needs_its_dose_figure_confirmed(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        _unconfirm(data["families"]["curing-salt"]["figures"]["whole_salt_max_nitrite_pct"])

    edited = _edited(tmp_path, edit)
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    result = curing_salt(_input(edited, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", line, "Nitritpökelsalz"))
    assert isinstance(result, Refusal)
    assert "12.5 times as much" in result.note


def test_curing_salt_without_a_target_name_still_gives_the_factor(table: FoodTable) -> None:
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "stated"), "DE", "it", "metric", table, line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "12.5 times as much nitrite curing salt" in got.note


def test_curing_salt_read_from_the_text_keeps_the_amount(table: FoodTable) -> None:
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "text"), "DE", "de", "metric", table, line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note is not None and "12.5 times as much" in got.note


def test_curing_salt_read_from_the_text_states_no_computed_amount(table: FoodTable) -> None:
    # 2 tsp at 6 g are 12 g; 12.5 times that is 150 g, adding about 138 g of salt: none of it may be said.
    line = _line("2 tsp pink curing salt", "pink curing salt", 2, "tsp")
    got = convert_line(line, "cay:cure-1", SourceCountry("US", "text"), "DE", "en", "metric", table, line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note is not None
    assert "Use about 12.5 times as much nitrite curing salt as pink curing salt" in got.note
    assert "0.4–0.6 % nitrite" in got.note and "6.25 % nitrite" in got.note
    assert "whole salt dose" in got.note
    for computed in ("150", "138", "12 g", "6 g a teaspoon"):
        assert computed not in got.note


def test_a_nitrite_figure_in_another_unit_fails_loud(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:cure-1"]["countries"]["US"]["figures"]["nitrite_pct"]["unit"] = "ppm"

    edited = _edited(tmp_path, edit)
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    with pytest.raises(FoodTableError, match="nitrite_pct"):
        curing_salt(_input(edited, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", line, "Nitritpökelsalz"))


def test_a_nitrite_content_of_nothing_fails_loud(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:nitrite-curing-salt"]["countries"]["DE"]["figures"]["nitrite_pct"]["value"] = [0, 0]

    edited = _edited(tmp_path, edit)
    line = _line("5 g Prague Powder #1", "Prague Powder #1", 5, "g")
    with pytest.raises(FoodTableError, match="above 0"):
        curing_salt(_input(edited, "cay:cure-1", "US", "cay:nitrite-curing-salt", "DE", line, "Nitritpökelsalz"))


def test_cream_keeps_the_amount_and_renames_the_text(table: FoodTable) -> None:
    line = _line("300 ml double cream, chilled", "double cream", 300, "ml", also_amount=10, also_unit="fl oz",
                 measure_food="double cream", g_per_ml=1.0)
    result = cream(_input(table, "cay:double-cream", "GB", "cay:heavy-cream", "US", line, "heavy cream"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert result.new_line.fallback_string == "300 ml heavy cream, chilled"
    assert result.new_line.name == "heavy cream"
    assert (result.new_line.amount, result.new_line.also_amount, result.new_line.also_unit) == (300, 10, "fl oz")
    # Another product: its facts are worked out again.
    assert (result.new_line.measure_food, result.new_line.g_per_ml) == (None, None)
    assert result.added_line is None


def test_cream_with_no_figures_or_note_still_speaks_of_whipping(table: FoodTable) -> None:
    line = _line("300 ml whipping cream", "whipping cream", 300, "ml")
    source = table.concept("cay:whipping-cream")
    target = table.concept("cay:heavy-cream")
    entry = target.countries["US"].model_copy(update={"note": None, "figures": {}})
    given = ConversionInput(line, source, target, source.countries["GB"], entry, table.families["cream"], "metric",
                            "heavy cream")
    result = cream(given)
    assert isinstance(result, Converted)
    assert result.note is not None and "whips" in result.note and "boils" in result.note


def test_gelatine_leaves_with_a_unit_word_are_counted(table: FoodTable) -> None:
    line = _line("4 sheets gelatine leaves", "gelatine leaves", 4, "sheets")
    result = gelatine(_input(table, "cay:gelatine-leaf", "GB", "cay:gelatine-powder", "US", line, "unflavored gelatin"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert (result.new_line.amount, result.new_line.unit) == (8, "g")
    assert result.new_line.fallback_string == "8 g unflavored gelatin"


def test_gelatine_leaves_by_weight_keep_their_weight(table: FoodTable) -> None:
    line = _line("10 g leaf gelatine", "leaf gelatine", 10, "g")
    result = gelatine(_input(table, "cay:gelatine-leaf", "GB", "cay:gelatine-powder", "US", line, "unflavored gelatin"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert (result.new_line.amount, result.new_line.unit) == (10, "g")
    assert result.new_line.fallback_string == "10 g unflavored gelatin"


def test_leaf_to_leaf_keeps_the_count_and_is_a_rename(table: FoodTable) -> None:
    line = _line("1 gelatine leaf, soaked", "gelatine leaf", 1, None, measure_food="gelatine", g_each=2.0)
    result = gelatine(_input(table, "cay:gelatine-leaf", "GB", "cay:gelatine-leaf", "AU", line, "gelatine leaves"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert (result.new_line.amount, result.new_line.unit) == (1, None)
    assert result.note == "Use the same 1 leaf: a leaf weighs about 1.6 g here against 2 g in the recipe."
    # The local leaf weighs differently: its facts are worked out again.
    assert (result.new_line.measure_food, result.new_line.g_each) == (None, None)
    # One leaf is written with the singular name.
    assert (result.new_line.name, result.new_line.fallback_string) == ("gelatine leaf", "1 gelatine leaf, soaked")
    # The engine: beyond the leaf weight's tolerance the rule is an adjust, but the amounts are kept.
    got = convert_line(line, "cay:gelatine-leaf", SourceCountry("GB", "stated"), "AU", "en", "metric", table,
                       line_index=2)
    assert got is not None
    assert got.kind == "rename_note"
    assert got.new_line is not None and got.new_line.amount == 1


def test_gelatine_never_rounds_to_no_leaf(table: FoodTable) -> None:
    line = _line("0.4 g unflavored gelatin", "unflavored gelatin", 0.4, "g")
    result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line, "gelatine leaves"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert result.new_line.amount == 0.5


def test_gelatine_powder_in_kilograms_is_refused(table: FoodTable) -> None:
    line = _line("0.01 kg unflavored gelatin", "unflavored gelatin", 0.01, "kg")
    result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line, "gelatine leaves"))
    assert isinstance(result, Refusal)
    assert "2 g each" in result.note


def test_gelatine_needs_its_leaf_figure_confirmed(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["gelatine"]["figures"]["sheet_g"]))
    line = _line("3 Blattgelatine", "Blattgelatine", 3, None)
    given = _input(edited, "cay:gelatine-leaf", "DE", "cay:gelatine-powder", "US", line, "unflavored gelatin")
    result = gelatine(given)
    assert isinstance(result, Refusal)
    assert "weight of a leaf" in result.note


def test_the_real_conversions_register_with_the_engine() -> None:
    assert {"curing_salt", "cream", "gelatine"} <= set(CONVERSION_FUNCTIONS)
    # In a fresh interpreter, importing the engine alone is enough.
    code = ("from recipeparser.core.region.convert import CONVERSION_FUNCTIONS as F; "
            "assert {'curing_salt', 'cream', 'gelatine'} <= set(F), sorted(F)")
    subprocess.run([sys.executable, "-c", code], check=True, cwd=Path(__file__).parents[3])


def _input(table: FoodTable, source_id: str, source_country: str, target_id: str, target_country: str,
           line: StructuredIngredient, name: str | None) -> ConversionInput:
    source = table.concept(source_id)
    target = table.concept(target_id)
    assert source.family is not None
    return ConversionInput(line, source, target, source.countries[source_country], target.countries[target_country],
                           table.families[source.family], "metric", name)


GELATINE_NOTE = "Gelatine leaves differ in weight from country to country: check the packet."


def test_a_guard_kept_unchecked_carries_its_family_note(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["concepts"]["cay:gelatine-leaf"]["countries"]["AU"]))
    line = _line("4 gelatine leaves", "gelatine leaves", 4, None)
    got = convert_line(line, "cay:gelatine-leaf", SourceCountry("GB", "stated"), "AU", "en", "metric", edited,
                       line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note == f"Not checked for AU yet. {GELATINE_NOTE}"


def test_a_guard_kept_unchecked_says_so_first_then_the_target_note(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        entry = data["concepts"]["cay:gelatine-leaf"]["countries"]["AU"]
        _unconfirm(entry)
        entry["note"] = "Sold in packs of 12."

    line = _line("4 gelatine leaves", "gelatine leaves", 4, None)
    got = convert_line(line, "cay:gelatine-leaf", SourceCountry("GB", "stated"), "AU", "en", "metric",
                       _edited(tmp_path, edit), line_index=2)
    assert got is not None
    assert got.note == f"Not checked for AU yet. Sold in packs of 12. {GELATINE_NOTE}"


def test_an_unchecked_cell_without_a_guard_still_says_so_first(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        entry = data["concepts"]["cay:scallion"]["countries"]["GB"]
        _unconfirm(entry)
        entry["note"] = "Sold in bunches."

    line = _line("3 scallions", "scallions", 3, None)
    got = convert_line(line, "cay:scallion", SourceCountry("US", "stated"), "GB", "en", "metric",
                       _edited(tmp_path, edit), line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note == "Not checked for GB yet. Sold in bunches."


def test_a_leaf_rename_that_changes_no_text_gives_no_new_line(table: FoodTable) -> None:
    for text, name, count in (("4 gelatine leaves", "gelatine leaves", 4), ("1 gelatine leaf", "gelatine leaf", 1)):
        line = _line(text, name, count, None)
        result = gelatine(_input(table, "cay:gelatine-leaf", "GB", "cay:gelatine-leaf", "AU", line, "gelatine leaves"))
        assert isinstance(result, Converted)
        assert result.new_line is None
        got = convert_line(line, "cay:gelatine-leaf", SourceCountry("GB", "stated"), "AU", "en", "metric", table,
                           line_index=2)
        assert got is not None
        assert (got.kind, got.new_line, got.added_line) == ("rename_note", None, None)
        assert got.note is not None and "1.6 g here against 2 g" in got.note


def test_powder_to_one_leaf_is_written_singular(table: FoodTable) -> None:
    line = _line("2 g unflavored gelatin", "unflavored gelatin", 2, "g")
    result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line, "gelatine leaves"))
    assert isinstance(result, Converted) and result.new_line is not None
    assert (result.new_line.amount, result.new_line.fallback_string) == (1, "1 gelatine leaf")


def test_a_guard_kept_for_words_not_found_carries_its_family_note(table: FoodTable) -> None:
    # The text does not hold the source's words: the line is kept, not half-renamed.
    line = _line("10 g setting powder", "powdered gelatine", 10, "g")
    got = convert_line(line, "cay:gelatine-powder", SourceCountry("GB", "stated"), "US", "en", "metric", table,
                       line_index=2)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note == f"Sold in US as unflavored gelatin. {GELATINE_NOTE}"


# Wording: one leaf agrees with its verb, and a name that already says "leaves" is not doubled.


def test_one_leaf_weighs(table: FoodTable) -> None:
    line = _line("1 gelatine leaf", "gelatine leaf", 1, None)
    result = gelatine(_input(table, "cay:gelatine-leaf", "GB", "cay:gelatine-powder", "US", line, "unflavored gelatin"))
    assert isinstance(result, Converted)
    assert result.note == "1 leaf at 2 g each weighs 2 g: use that weight of unflavored gelatin."


def test_powder_to_leaves_names_the_leaves_once(table: FoodTable) -> None:
    for grams, about, leaves in ((2, "1 leaf", "1 gelatine leaf"), (4, "2 leaves", "2 gelatine leaves")):
        line = _line(f"{grams} g unflavored gelatin", "unflavored gelatin", grams, "g")
        result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line,
                                 "gelatine leaves"))
        assert isinstance(result, Converted)
        assert result.note == f"{grams} g of unflavored gelatin is about {about} at 2 g each, so {leaves}."
        assert result.general_note == "A gelatine leaf weighs about 2 g: use 1 leaf for each 2 g."


def test_powder_to_leaves_of_a_name_without_the_word_leaf(table: FoodTable) -> None:
    line = _line("4 g unflavored gelatin", "unflavored gelatin", 4, "g")
    result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line, "Blattgelatine"))
    assert isinstance(result, Converted)
    assert result.note == "4 g of unflavored gelatin is about 2 leaves at 2 g each, so 2 leaves of Blattgelatine."
    assert result.general_note == "A leaf of Blattgelatine weighs about 2 g: use 1 leaf for each 2 g."


def test_an_unchecked_leaf_weight_names_one_leaf_once(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["gelatine"]["figures"]["sheet_g"]))
    line = _line("3 gelatine leaves", "gelatine leaves", 3, None)
    result = gelatine(_input(edited, "cay:gelatine-leaf", "DE", "cay:gelatine-powder", "US", line,
                             "unflavored gelatin"))
    assert isinstance(result, Refusal)
    assert result.note.startswith("The weight of a gelatine leaf is not checked")


def test_one_leaf_of_a_leaves_name_with_no_singular_is_one_of_them(table: FoodTable) -> None:
    line = _line("2 g unflavored gelatin", "unflavored gelatin", 2, "g")
    result = gelatine(_input(table, "cay:gelatine-powder", "US", "cay:gelatine-leaf", "FR", line,
                             "platinum gelatine leaves"))
    assert isinstance(result, Converted)
    assert result.note == ("2 g of unflavored gelatin is about 1 leaf at 2 g each, "
                           "so one of the platinum gelatine leaves.")
