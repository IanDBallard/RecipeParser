"""Goldens for the flour, raising agent and yeast conversions: the pairs the plan names, against the fixture.

Fixture figures (test data, not facts): baking powder 5 g for each 100 g of flour, a teaspoon of it 4 g, a
teaspoon of salt 6 g, a cup of flour 125 g; US self-rising flour 1.5 % salt; baking powder US 12 % CO2, CA 10 %;
yeast for 1 g of fresh: active dry 0.5 g, instant 0.4 g.
"""
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from recipeparser.core.region.conversions import raising_agent, wheat_flour, yeast
from recipeparser.core.region.convert import CONVERSION_FUNCTIONS, ConversionInput, Converted, Refusal, convert_line
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.exceptions import RegionConversionError
from recipeparser.models import StructuredIngredient

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


def _line(text: str, name: str, amount: float | None = None, unit: str | None = None,
          **more: object) -> StructuredIngredient:
    return StructuredIngredient(id="ing_04", kind="ingredient", name=name, fallback_string=text, amount=amount,
                                unit=unit, line_index=3, **more)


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


def _convert(table: FoodTable, line: StructuredIngredient, concept: str, source: str, target: str, language: str,
             system: str):
    return convert_line(line, concept, SourceCountry(source, "stated"), target, language, system, table, line_index=3)


# (id, concept, source, target, language, uom_system, (text, name, amount, unit), kind, amount, unit, note holds,
#  added line (amount, unit, fallback) or None)
GOLDENS = [
    # 200 g of flour wants 10 g of baking powder: 2.5 teaspoons at 4 g.
    ("flour_GB_US", "cay:self-raising-flour", "GB", "US", "en", "US",
     ("200 g self-raising flour", "self-raising flour", 200, "g"), "convert", 200, "g",
     "add 2.5 tsp baking powder", (2.5, "tsp", "2.5 tsp baking powder")),
    # 2 cups at 125 g are 250 g: 12.5 g of baking powder is 3.125 tsp, to the quarter 3.25; 3.75 g of salt is
    # 0.625 tsp, to the quarter 0.75.
    ("flour_US_GB", "cay:self-rising-flour", "US", "GB", "en", "UK",
     ("2 cups self-rising flour", "self-rising flour", 2, "cups"), "convert", 2, "cups",
     "add 3.25 tsp baking powder", (3.25, "tsp", "3.25 tsp baking powder")),
    ("flour_US_GB_salt", "cay:self-rising-flour", "US", "GB", "en", "UK",
     ("2 cups self-rising flour", "self-rising flour", 2, "cups"), "convert", 2, "cups",
     "add about 0.75 tsp salt", (3.25, "tsp", "3.25 tsp baking powder")),
    ("flour_US_GB_cup", "cay:self-rising-flour", "US", "GB", "en", "UK",
     ("2 cups self-rising flour", "self-rising flour", 2, "cups"), "convert", 2, "cups",
     "125 g a cup", (3.25, "tsp", "3.25 tsp baking powder")),
    # EU measures: grams, to the gram.
    ("flour_GB_DE", "cay:self-raising-flour", "GB", "DE", "de", "EU",
     ("200 g self-raising flour", "self-raising flour", 200, "g"), "convert", 200, "g",
     "add 10 g Backpulver", (10, "g", "10 g Backpulver")),
    ("flour_GB_US_dusting", "cay:self-raising-flour", "GB", "US", "en", "US",
     ("self-raising flour for dusting", "self-raising flour", None, None), "keep_note", None, None,
     "5 g baking powder for each 100 g", None),
    # The plain flour of the pair is a rename both ways.
    ("plain_GB_US", "cay:all-purpose-flour", "GB", "US", "en", "US",
     ("200 g plain flour", "plain flour", 200, "g"), "rename", 200, "g", None, None),
    ("plain_US_GB", "cay:all-purpose-flour", "US", "GB", "en", "UK",
     ("2 cups all-purpose flour", "all-purpose flour", 2, "cups"), "rename", 2, "cups", None, None),
    # Baking powder US 12 %, CA 10 %: within the fixture's tolerance of 2 the engine keeps it (a guard: a note).
    ("powder_US_CA", "cay:baking-powder", "US", "CA", "en", "US",
     ("1 tsp baking powder", "baking powder", 1, "tsp"), "rename_note", 1, "tsp", "differ in strength", None),
    # Yeast: 7 g of active dry does the work of 14 g of fresh; 42 g of fresh, of 16.8 g of instant.
    ("yeast_US_DE", "cay:yeast-active-dry", "US", "DE", "de", "EU",
     ("7 g active dry yeast", "active dry yeast", 7, "g"), "convert", 14, "g",
     "2 times as much Frischhefe as active dry yeast", None),
    ("yeast_US_DE_method", "cay:yeast-active-dry", "US", "DE", "de", "EU",
     ("7 g active dry yeast", "active dry yeast", 7, "g"), "convert", 14, "g", "Crumble", None),
    ("yeast_DE_US", "cay:yeast-fresh", "DE", "US", "en", "US",
     ("42 g Frischhefe", "Frischhefe", 42, "g"), "convert", 16.8, "g",
     "1 part instant yeast for every 2.5 parts Frischhefe", None),
    ("yeast_DE_US_method", "cay:yeast-fresh", "DE", "US", "en", "US",
     ("42 g Frischhefe", "Frischhefe", 42, "g"), "convert", 16.8, "g", "straight into the flour", None),
    ("yeast_DE_US_unread", "cay:yeast-fresh", "DE", "US", "en", "US",
     ("Frischhefe, as needed", "Frischhefe", None, None), "keep_note", None, None,
     "1 part instant yeast for every 2.5 parts Frischhefe", None),
    ("yeast_DE_US_spoon", "cay:yeast-fresh", "DE", "US", "en", "US",
     ("1 tsp Frischhefe", "Frischhefe", 1, "tsp"), "keep_note", 1, "tsp", "weigh it", None),
]


@pytest.mark.parametrize(
    "concept,source,target,language,system,given,kind,amount,unit,note,added",
    [case[1:] for case in GOLDENS],
    ids=[case[0] for case in GOLDENS],
)
def test_golden(table: FoodTable, concept: str, source: str, target: str, language: str, system: str,
                given: tuple, kind: str, amount: float | None, unit: str | None, note: str | None,
                added: tuple | None) -> None:
    got = _convert(table, _line(*given), concept, source, target, language, system)
    assert got is not None
    assert got.kind == kind
    shown = got.new_line or got.was
    assert (shown.amount, shown.unit) == (amount, unit)
    if note is None:
        assert got.note is None
    else:
        assert got.note is not None and note in got.note
    if kind == "keep_note":
        assert got.new_line is None
    if added is None:
        assert got.added_line is None
    else:
        assert got.added_line is not None
        assert (got.added_line.amount, got.added_line.unit, got.added_line.fallback_string) == added


def test_the_flour_line_keeps_its_amount_and_is_renamed(table: FoodTable) -> None:
    line = _line("200 g self-raising flour, sifted", "self-raising flour", 200, "g", measure_food="flour",
                 g_per_ml=0.53)
    got = _convert(table, line, "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None and got.new_line is not None
    assert got.new_line.fallback_string == "200 g all-purpose flour, sifted"
    assert got.new_line.name == "all-purpose flour"
    # Another product: its facts are worked out again.
    assert (got.new_line.measure_food, got.new_line.g_per_ml) == (None, None)


def test_the_added_line_is_a_new_ingredient_beside_the_flour(table: FoodTable) -> None:
    got = _convert(table, _line("200 g self-raising flour", "self-raising flour", 200, "g"),
                   "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None and got.added_line is not None
    added = got.added_line
    assert (added.id, added.kind, added.name, added.line_index) == ("ing_04_rgn", "ingredient", "baking powder", 3)
    assert (added.measure_food, added.g_per_ml, added.also_amount) == (None, None, None)


FLOUR_NOTE = "Flours differ from country to country in protein and in what is added to them."
YEAST_NOTE = "Fresh, active dry and instant yeast are used in different amounts and ways."


def _no_us_powder_unconfirmed(data: dict) -> None:
    _unconfirm(data["concepts"]["cay:baking-powder"]["countries"]["US"])


def _no_us_powder_not_sold(data: dict) -> None:
    data["concepts"]["cay:baking-powder"]["countries"]["US"] = {
        "sold": False, "use": None, "note": "Not sold here.", "source": {"kind": "label", "ref": "test fixture"},
        "status": "confirmed", "confirmed_by": "fixture", "confirmed_on": "2026-12-23"}


def _no_us_powder_missing(data: dict) -> None:
    del data["concepts"]["cay:baking-powder"]["countries"]["US"]


@pytest.mark.parametrize("edit", [_no_us_powder_unconfirmed, _no_us_powder_not_sold, _no_us_powder_missing],
                         ids=["unconfirmed", "not_sold", "missing"])
def test_no_baking_powder_line_without_a_checked_sold_cell(tmp_path: Path, edit: Callable[[dict], None]) -> None:
    got = _convert(_edited(tmp_path, edit), _line("200 g self-raising flour", "self-raising flour", 200, "g"),
                   "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None
    assert got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note is not None and "5 g baking powder for each 100 g" in got.note
    assert "Baking powder is not checked as sold here" in got.note


@pytest.mark.parametrize("concept,source,target,language,system,given,family_note", [
    ("cay:self-raising-flour", "GB", "US", "en", "US", ("200 g self-raising flour", "self-raising flour", 200, "g"),
     FLOUR_NOTE),
    ("cay:yeast-fresh", "DE", "US", "en", "US", ("42 g Frischhefe", "Frischhefe", 42, "g"), YEAST_NOTE),
], ids=["flour", "yeast"])
def test_a_guarded_convert_note_ends_with_the_family_note(table: FoodTable, concept: str, source: str,
                                                          target: str, language: str, system: str, given: tuple,
                                                          family_note: str) -> None:
    got = _convert(table, _line(*given), concept, source, target, language, system)
    assert got is not None and got.kind == "convert"
    assert got.note is not None and got.note.endswith(family_note)
    assert got.note.count(family_note) == 1


def test_eu_salt_is_in_grams(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:self-rising-flour"]["countries"]["DE"] = {
            "sold": False, "use": "cay:all-purpose-flour", "source": {"kind": "label", "ref": "test fixture"},
            "status": "confirmed", "confirmed_by": "fixture", "confirmed_on": "2026-12-23"}

    edited = _edited(tmp_path, edit)
    got = _convert(edited, _line("250 g self-rising flour", "self-rising flour", 250, "g"),
                   "cay:self-rising-flour", "US", "DE", "de", "EU")
    assert got is not None and got.added_line is not None
    # 12.5 g of baking powder, to the gram 13 (half up); 3.75 g of salt, to the gram 4.
    assert (got.added_line.amount, got.added_line.unit) == (13, "g")
    assert got.note is not None and "add about 4 g salt" in got.note


def test_a_tiny_amount_never_rounds_to_no_baking_powder(table: FoodTable) -> None:
    got = _convert(table, _line("10 g self-raising flour", "self-raising flour", 10, "g"),
                   "cay:self-raising-flour", "GB", "US", "en", "Imperial")
    assert got is not None and got.added_line is not None
    assert (got.added_line.amount, got.added_line.unit) == (0.25, "tsp")


def test_millilitres_of_flour_are_weighed_by_the_line_s_own_density(table: FoodTable) -> None:
    line = _line("400 ml self-raising flour", "self-raising flour", 400, "ml", g_per_ml=0.5)
    got = _convert(table, line, "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None and got.added_line is not None
    # 200 g of flour: 10 g of baking powder, 2.5 tsp.
    assert got.added_line.amount == 2.5
    assert got.note is not None and "0.5 g a millilitre" in got.note


def test_millilitres_without_a_density_are_refused(table: FoodTable) -> None:
    got = _convert(table, _line("400 ml self-raising flour", "self-raising flour", 400, "ml"),
                   "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "5 g baking powder for each 100 g" in got.note


@pytest.mark.parametrize("unit", ["tbsp", "oz", "kg", "handful"])
def test_flour_in_another_unit_is_refused(table: FoodTable, unit: str) -> None:
    got = _convert(table, _line(f"2 {unit} self-raising flour", "self-raising flour", 2, unit),
                   "cay:self-raising-flour", "GB", "US", "en", "US")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "5 g baking powder for each 100 g" in got.note


def test_a_cup_of_flour_needs_its_figure_confirmed(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["wheat-flour"]["figures"]["flour_cup_g"]))
    got = _convert(edited, _line("2 cups self-rising flour", "self-rising flour", 2, "cups"),
                   "cay:self-rising-flour", "US", "GB", "en", "UK")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "5 g baking powder for each 100 g" in got.note and "1.5 % salt" in got.note


@pytest.mark.parametrize("key", ["baking_powder_per_100g_g", "baking_powder_tsp_g", "salt_tsp_g"])
def test_flour_needs_its_figures_confirmed(tmp_path: Path, key: str) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["wheat-flour"]["figures"][key]))
    got = _convert(edited, _line("2 cups self-rising flour", "self-rising flour", 2, "cups"),
                   "cay:self-rising-flour", "US", "GB", "en", "UK")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.added_line is None


def test_eu_measures_need_no_teaspoon_figure(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        _unconfirm(data["families"]["wheat-flour"]["figures"]["baking_powder_tsp_g"])

    got = _convert(_edited(tmp_path, edit), _line("200 g self-raising flour", "self-raising flour", 200, "g"),
                   "cay:self-raising-flour", "GB", "DE", "de", "EU")
    assert got is not None and got.added_line is not None
    assert (got.added_line.amount, got.added_line.unit) == (10, "g")


def test_an_unknown_measuring_system_fails_loud(table: FoodTable) -> None:
    with pytest.raises(RegionConversionError, match="metric"):
        _convert(table, _line("200 g self-raising flour", "self-raising flour", 200, "g"),
                 "cay:self-raising-flour", "GB", "US", "en", "metric")


def test_flour_read_from_the_text_keeps_the_line(table: FoodTable) -> None:
    line = _line("2 cups self-rising flour", "self-rising flour", 2, "cups")
    got = convert_line(line, "cay:self-rising-flour", SourceCountry("US", "text"), "GB", "en", "UK", table,
                       line_index=3)
    assert got is not None
    assert got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note is not None
    # A text-read source never has an amount worked out from its line: the advice is per 100 g only.
    assert ("Self-rising flour is plain flour with baking powder and salt: about 5 g baking powder and 1.5 g salt "
            "for each 100 g of flour.") in got.note
    for computed in ("250 g", "3.25", "0.75", "2 cups"):
        assert computed not in got.note


def test_yeast_read_from_the_text_states_no_computed_amount(table: FoodTable) -> None:
    line = _line("42 g fresh yeast", "fresh yeast", 42, "g")
    got = convert_line(line, "cay:yeast-fresh", SourceCountry("GB", "text"), "US", "en", "US", table, line_index=0)
    assert got is not None
    assert got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note is not None and "Use about 1 part instant yeast for every 2.5 parts fresh yeast" in got.note
    assert "16.8" not in got.note and "42" not in got.note


def _input(table: FoodTable, source_id: str, source_country: str, target_id: str, target_country: str,
           line: StructuredIngredient, name: str | None, system: str = "US",
           name_of: Callable[[str], str | None] = lambda concept_id: None) -> ConversionInput:
    source = table.concept(source_id)
    target = table.concept(target_id)
    assert source.family is not None
    return ConversionInput(line, source, target, source.countries[source_country], target.countries[target_country],
                           table.families[source.family], system, name, name_of=name_of)


def test_same_salt_raising_flours_are_a_rename(table: FoodTable) -> None:
    line = _line("200 g self-raising flour", "self-raising flour", 200, "g")
    result = wheat_flour(_input(table, "cay:self-raising-flour", "GB", "cay:self-raising-flour", "AU", line,
                                "self-raising flour"))
    assert isinstance(result, Converted)
    assert result.added_line is None
    # The same name: the line stays as it is, with the family's note.
    assert result.new_line is None
    assert result.note == FLOUR_NOTE


def test_raising_flours_of_another_salt_are_refused(table: FoodTable) -> None:
    line = _line("200 g self-rising flour", "self-rising flour", 200, "g")
    result = wheat_flour(_input(table, "cay:self-rising-flour", "US", "cay:self-raising-flour", "GB", line,
                                "self-raising flour"))
    assert isinstance(result, Refusal)
    assert "1.5 % salt" in result.note


def test_flour_without_a_name_for_baking_powder_is_refused(table: FoodTable) -> None:
    line = _line("200 g self-raising flour", "self-raising flour", 200, "g")
    result = wheat_flour(_input(table, "cay:self-raising-flour", "GB", "cay:all-purpose-flour", "US", line,
                                "all-purpose flour"))
    assert isinstance(result, Refusal)
    assert "5 g baking powder for each 100 g" in result.note


def test_a_flour_heading_is_refused(table: FoodTable) -> None:
    heading = StructuredIngredient(id="h1", kind="heading", name="Flour", fallback_string="Flour", amount=200,
                                   unit="g")
    result = wheat_flour(_input(table, "cay:self-raising-flour", "GB", "cay:all-purpose-flour", "US", heading,
                                "all-purpose flour", name_of=lambda concept_id: "baking powder"))
    assert isinstance(result, Refusal)


# Raising agent -----------------------------------------------------------------------------------------------


def _tight(data: dict) -> None:
    data["families"]["raising-agent"]["tolerance"]["co2_pct"] = 1


def test_baking_powder_beyond_a_tight_tolerance_is_adjusted(tmp_path: Path) -> None:
    edited = _edited(tmp_path, _tight)
    got = _convert(edited, _line("1 tsp baking powder", "baking powder", 1, "tsp"),
                   "cay:baking-powder", "CA", "US", "en", "US")
    assert got is not None
    assert got.kind == "adjust"
    assert got.new_line is not None
    # CA's 10 % against US's 12 %: 10/12 of a teaspoon.
    assert (got.new_line.amount, got.new_line.unit) == (0.833, "tsp")
    assert got.new_line.fallback_string == "0.833 tsp baking powder"
    assert got.note is not None and "1 part baking powder for every 1.2 parts baking powder" in got.note
    assert got.added_line is None


def test_baking_powder_the_other_way_is_adjusted_up(tmp_path: Path) -> None:
    got = _convert(_edited(tmp_path, _tight), _line("10 g baking powder", "baking powder", 10, "g"),
                   "cay:baking-powder", "US", "CA", "en", "US")
    assert got is not None
    assert got.kind == "adjust"
    assert got.new_line is not None and (got.new_line.amount, got.new_line.unit) == (12, "g")
    assert got.note is not None and "12 % CO2" in got.note


def test_baking_powder_with_no_amount_is_refused_with_the_ratio(tmp_path: Path) -> None:
    got = _convert(_edited(tmp_path, _tight), _line("baking powder, a pinch", "baking powder"),
                   "cay:baking-powder", "CA", "US", "en", "US")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "1.2 parts" in got.note


def test_baking_powder_counted_is_refused(table: FoodTable) -> None:
    line = _line("1 sachet baking powder", "baking powder", 1, "sachet")
    result = raising_agent(_input(table, "cay:baking-powder", "CA", "cay:baking-powder", "US", line,
                                  "baking powder"))
    assert isinstance(result, Refusal)
    assert "1.2 parts" in result.note


def test_baking_powder_without_a_strength_is_refused(table: FoodTable) -> None:
    line = _line("1 tsp baking powder", "baking powder", 1, "tsp")
    result = raising_agent(_input(table, "cay:baking-powder", "GB", "cay:baking-powder", "US", line,
                                  "baking powder"))
    assert isinstance(result, Refusal)


# Yeast -------------------------------------------------------------------------------------------------------


def test_the_yeast_line_is_written_anew(table: FoodTable) -> None:
    got = _convert(table, _line("7 g active dry yeast", "active dry yeast", 7, "g", measure_food="yeast"),
                   "cay:yeast-active-dry", "US", "DE", "de", "EU")
    assert got is not None and got.new_line is not None
    assert got.new_line.fallback_string == "14 g Frischhefe"
    assert got.new_line.measure_food is None


def test_yeast_ounces_keep_their_unit(table: FoodTable) -> None:
    got = _convert(table, _line("1 oz Frischhefe", "Frischhefe", 1, "oz"), "cay:yeast-fresh", "DE", "US", "en", "US")
    assert got is not None and got.new_line is not None
    assert (got.new_line.amount, got.new_line.unit) == (0.4, "oz")


def test_yeast_needs_its_ratio_confirmed(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["yeast"]["figures"]["cay:yeast-instant"]))
    got = _convert(edited, _line("42 g Frischhefe", "Frischhefe", 42, "g"), "cay:yeast-fresh", "DE", "US", "en", "US")
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note is not None and "not checked" in got.note


def test_a_yeast_heading_is_refused_with_the_ratio(table: FoodTable) -> None:
    heading = StructuredIngredient(id="h1", kind="heading", name="Yeast", fallback_string="Yeast", amount=7, unit="g")
    result = yeast(_input(table, "cay:yeast-active-dry", "US", "cay:yeast-fresh", "DE", heading, "Frischhefe"))
    assert isinstance(result, Refusal)
    assert "2 times as much Frischhefe" in result.note


def test_the_baking_conversions_register_with_the_engine() -> None:
    assert {"wheat_flour", "raising_agent", "yeast"} <= set(CONVERSION_FUNCTIONS)


@pytest.mark.parametrize("amount,unit,says", [
    (1, "cup", "(1 cup of flour weighs about 125 g at 125 g a cup)"),
    (2, "cups", "(2 cups of flour weigh about 250 g at 125 g a cup)"),
    (0.5, "cup", "(0.5 cup of flour weighs about 62.5 g at 125 g a cup)"),
])
def test_cups_of_flour_agree_with_their_verb(table: FoodTable, amount: float, unit: str, says: str) -> None:
    got = _convert(table, _line(f"{amount:g} {unit} self-rising flour", "self-rising flour", amount, unit),
                   "cay:self-rising-flour", "US", "GB", "en", "UK")
    assert got is not None and got.note is not None
    assert says in got.note


@pytest.mark.parametrize("amount,says", [(1, "(1 ml of flour weighs about 0.5 g"),
                                         (200, "(200 ml of flour weigh about 100 g")])
def test_millilitres_of_flour_agree_with_their_verb(table: FoodTable, amount: float, says: str) -> None:
    line = _line(f"{amount:g} ml self-rising flour", "self-rising flour", amount, "ml", g_per_ml=0.5)
    got = _convert(table, line, "cay:self-rising-flour", "US", "GB", "en", "UK")
    assert got is not None and got.note is not None
    assert says in got.note
