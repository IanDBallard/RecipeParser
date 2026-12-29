from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from recipeparser.core.region import convert
from recipeparser.core.region.convert import (
    CONVERSION_FUNCTIONS,
    ConversionInput,
    Converted,
    Refusal,
    confirmed_figure,
    convert_line,
    register,
)
from recipeparser.core.region.lines import cleared_facts, find_words, renamed, scaled
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.exceptions import RegionConversionError
from recipeparser.models import StructuredIngredient

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"
STATED_GB = SourceCountry("GB", "stated")
STATED_US = SourceCountry("US", "stated")

CALLS: list[ConversionInput] = []


@register("test_stub")
def _stub(given: ConversionInput) -> Converted | Refusal:
    CALLS.append(given)
    line = scaled(given.line, 0.5).model_copy(update={"name": given.target_name or given.line.name})
    return Converted(new_line=line, added_line=None, note="Stub note.", general_note="Stub general note.")


@register("test_rename_only")
def _rename_only(given: ConversionInput) -> Converted | Refusal:
    return Converted(new_line=given.line.model_copy(update={"name": given.target_name}), added_line=None,
                     note="Rename note.", general_note="Rename note.")


@register("test_refuse")
def _refuse(given: ConversionInput) -> Converted | Refusal:
    return Refusal(note="Use 1 part to 10.")


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


@pytest.fixture
def stub_cream(monkeypatch: pytest.MonkeyPatch) -> None:
    CALLS.clear()
    monkeypatch.setitem(CONVERSION_FUNCTIONS, "cream", CONVERSION_FUNCTIONS["test_stub"])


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


def _line(
    text: str, name: str, amount: float | None = None, unit: str | None = None, **more: object
) -> StructuredIngredient:
    return StructuredIngredient(
        id="ing_01", kind="ingredient", name=name, fallback_string=text, amount=amount, unit=unit, line_index=3, **more
    )


def _convert(line: StructuredIngredient, concept_id: str, source: SourceCountry, target: str, table: FoodTable):
    return convert_line(line, concept_id, source, target, "en", "metric", table, line_index=4)


def test_same_name_no_adjustment(table: FoodTable) -> None:
    line = _line("300 ml double cream", "double cream", 300, "ml")
    assert _convert(line, "cay:double-cream", STATED_GB, "IE", table) is None


def test_rename(table: FoodTable) -> None:
    line = _line("3 scallions, sliced", "scallions", 3)
    got = _convert(line, "cay:scallion", STATED_US, "GB", table)
    assert got is not None
    assert got.kind == "rename"
    assert got.new_line is not None
    assert got.new_line.name == "spring onions"
    assert got.new_line.fallback_string == "3 spring onions, sliced"
    assert got.new_line.amount == 3
    assert got.note is None
    assert got.added_line is None


def test_rename_keeps_capitals(table: FoodTable) -> None:
    line = _line("Scallions, to serve", "Scallions")
    got = _convert(line, "cay:scallion", STATED_US, "GB", table)
    assert got is not None and got.new_line is not None
    assert got.new_line.fallback_string == "Spring onions, to serve"
    assert got.new_line.name == "Spring onions"


def test_rename_note_for_guard(table: FoodTable) -> None:
    line = _line("1 tbsp unflavored gelatin", "unflavored gelatin", 1, "tbsp")
    got = _convert(line, "cay:gelatine-powder", STATED_US, "GB", table)
    assert got is not None
    assert got.kind == "rename_note"
    assert got.new_line is not None and got.new_line.fallback_string == "1 tbsp powdered gelatine"


def test_guard_with_the_same_name_is_still_shown(table: FoodTable) -> None:
    line = _line("2 tsp baking powder", "baking powder", 2, "tsp")
    got = _convert(line, "cay:baking-powder", STATED_US, "GB", table)
    assert got is not None
    assert got.kind == "rename_note"
    assert got.new_line is None


def test_an_unchanged_guard_with_no_figure_on_either_side_is_left_alone(tmp_path: Path) -> None:
    # Nothing changes and neither cell says how strong its product is: a note that they differ would rest on nothing.
    def edit(data: dict) -> None:
        del data["concepts"]["cay:baking-powder"]["countries"]["US"]["figures"]

    line = _line("2 tsp baking powder", "baking powder", 2, "tsp")
    assert _convert(line, "cay:baking-powder", STATED_US, "GB", _edited(tmp_path, edit)) is None


def test_an_unchanged_guard_with_no_figure_still_shows_its_cells_own_note(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        del data["concepts"]["cay:baking-powder"]["countries"]["US"]["figures"]
        data["concepts"]["cay:baking-powder"]["countries"]["GB"]["note"] = "Sold as single-acting."

    got = _convert(_line("2 tsp baking powder", "baking powder", 2, "tsp"), "cay:baking-powder", STATED_US, "GB",
                   _edited(tmp_path, edit))
    assert got is not None and got.kind == "rename_note" and got.new_line is None
    assert got.note is not None and got.note.startswith("Sold as single-acting.")


def test_rename_note_for_a_target_note(table: FoodTable, tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:scallion"]["countries"]["GB"]["note"] = "Use the green parts."

    got = _convert(_line("3 scallions", "scallions", 3), "cay:scallion", STATED_US, "GB", _edited(tmp_path, edit))
    assert got is not None
    assert got.kind == "rename_note"
    assert got.note == "Use the green parts."


def test_unconfirmed_keeps_line(table: FoodTable, tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["concepts"]["cay:scallion"]["countries"]["GB"]))
    got = _convert(_line("3 scallions", "scallions", 3), "cay:scallion", STATED_US, "GB", edited)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note == "Not checked for GB yet."


def test_unconfirmed_source_keeps_line_saying_so_then_the_target_note(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        _unconfirm(data["concepts"]["cay:scallion"]["countries"]["US"])
        data["concepts"]["cay:scallion"]["countries"]["GB"]["note"] = "Use the green parts."

    got = _convert(_line("3 scallions", "scallions", 3), "cay:scallion", STATED_US, "GB", _edited(tmp_path, edit))
    assert got is not None
    assert got.kind == "keep_note"
    # The note names the country whose cell is unchecked: the source's here, not the cook's.
    assert got.note == "Not checked for US yet. Use the green parts."


def test_both_unconfirmed_names_both_countries(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        _unconfirm(data["concepts"]["cay:scallion"]["countries"]["US"])
        _unconfirm(data["concepts"]["cay:scallion"]["countries"]["GB"])

    got = _convert(_line("3 scallions", "scallions", 3), "cay:scallion", STATED_US, "GB", _edited(tmp_path, edit))
    assert got is not None
    assert got.note == "Not checked for US and GB yet."


def test_an_unconfirmed_named_cell_names_the_source(tmp_path: Path) -> None:
    # A GB recipe's "heavy cream" is read as double cream; the GB cell of heavy cream is the one unchecked.
    edited = _edited(tmp_path, lambda data: _unconfirm(data["concepts"]["cay:heavy-cream"]["countries"]["GB"]))
    line = _line("300 ml heavy cream", "heavy cream", 300, "ml")
    got = _convert(line, "cay:heavy-cream", STATED_GB, "US", edited)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.note == "Not checked for GB yet."


def test_line_language_finds_the_words_in_the_line(table: FoodTable) -> None:
    line = _line("2 EL Koriander", "Koriander", 2, "EL")
    got = convert_line(line, "cay:cilantro", SourceCountry("DE", "text"), "GB", "en", "metric", table,
                       line_index=0, line_language="de")
    # Found in German, but a German line is never renamed into English: kept, saying where it is sold.
    assert got is not None and got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note == "Sold in GB as coriander."


def test_a_stated_rename_note_across_languages_is_kept(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:cilantro"]["countries"]["GB"]["note"] = "Sold in bunches."

    line = _line("2 EL Koriander", "Koriander", 2, "EL")
    got = convert_line(line, "cay:cilantro", SourceCountry("DE", "stated"), "GB", "en", "metric",
                       _edited(tmp_path, edit), line_index=0, line_language="de")
    assert got is not None and got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note == "Sold in GB as coriander. Sold in bunches."


def test_a_convert_across_languages_is_kept_with_its_advice(table: FoodTable) -> None:
    line = _line("42 g Frischhefe", "Frischhefe", 42, "g")
    got = convert_line(line, "cay:yeast-fresh", SourceCountry("DE", "stated"), "US", "en", "US", table,
                       line_index=0, line_language="de")
    assert got is not None and got.kind == "keep_note"
    assert (got.new_line, got.added_line) == (None, None)
    assert got.note is not None and got.note.startswith("Sold in US as instant yeast: use 16.8 g. ")
    assert "16.8 g" in got.note
    family_note = table.families["yeast"].note
    assert family_note is not None and got.note.endswith(family_note) and got.note.count(family_note) == 1


def test_says_compares_the_source_name_in_the_line_language(tmp_path: Path) -> None:
    # A German line naming the food as its source country does, whose words the table does not find in it.
    def edit(data: dict) -> None:
        data["concepts"]["cay:cilantro"]["names"]["de"] = [{"text": "Koriander", "regions": ["DE"]}]
        data["concepts"]["cay:cilantro"]["names"]["en"].insert(0, {"text": "Koriander", "regions": ["GB"]})

    line = _line("2 EL frisches Grün", "frisches Grün", 2, "EL")
    got = convert_line(line, "cay:cilantro", SourceCountry("DE", "stated"), "GB", "en", "metric",
                       _edited(tmp_path, edit), line_index=0, line_language="de")
    # The source's German name is the cook's name: nothing to change.
    assert got is None


def test_use_converts(table: FoodTable, stub_cream: None) -> None:
    line = _line("300 ml double cream", "double cream", 300, "ml", measure_food="cream", g_per_ml=1.0)
    got = _convert(line, "cay:double-cream", STATED_GB, "US", table)
    assert got is not None
    assert got.kind == "convert"
    assert got.new_line is not None and got.new_line.name == "heavy cream"
    assert got.new_line.amount == 150
    assert got.note == "Stub note."
    given = CALLS[-1]
    assert given.source_concept.id == "cay:double-cream"
    assert given.target_concept.id == "cay:heavy-cream"
    assert given.target_entry.sold is True
    assert given.family is not None and given.family.name == "cream"
    assert given.uom_system == "metric"
    assert given.target_name == "heavy cream"


def test_source_country_own_product_is_used(table: FoodTable) -> None:
    # A GB cook writing "heavy cream" means the double cream GB sells.
    got = _convert(_line("300 ml heavy cream", "heavy cream", 300, "ml"), "cay:heavy-cream", STATED_GB, "IE", table)
    assert got is not None
    assert got.kind == "rename"
    assert got.concept_id == "cay:double-cream"
    assert got.new_line is not None and got.new_line.fallback_string == "300 ml double cream"


def test_use_null_keeps_note(table: FoodTable) -> None:
    line = _line("1 tsp pink curing salt", "pink curing salt", 1, "tsp")
    got = _convert(line, "cay:cure-1", STATED_US, "GB", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    # A guarded concept: the target's note, then its family's.
    assert got.note == ("No equivalent is sold here. Curing salts differ in nitrite from country to country: "
                        "never swap one for another by the same amount.")


def test_text_basis_keeps_a_line_whose_amount_would_change(table: FoodTable, stub_cream: None) -> None:
    line = _line("300 ml double cream", "double cream", 300, "ml")
    got = _convert(line, "cay:double-cream", SourceCountry("GB", "text"), "US", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note == "Stub general note."  # a text-read source is told only the general advice


def test_text_basis_downgrades_a_pure_rename(table: FoodTable, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(CONVERSION_FUNCTIONS, "cream", CONVERSION_FUNCTIONS["test_rename_only"])
    line = _line("300 ml double cream", "double cream", 300, "ml", measure_food="double cream", g_per_ml=1.0)
    got = _convert(line, "cay:double-cream", SourceCountry("GB", "text"), "US", table)
    assert got is not None
    assert got.kind == "rename_note"
    assert got.new_line is not None
    assert got.new_line.amount == 300
    assert got.new_line.fallback_string == "300 ml heavy cream"
    assert got.note == "Rename note."
    # Another product: its facts are worked out again.
    assert (got.new_line.measure_food, got.new_line.g_per_ml, got.new_line.g_each) == (None, None, None)


def test_text_basis_never_renames_curing_salt(table: FoodTable, monkeypatch: pytest.MonkeyPatch) -> None:
    # DE curing salt is about 0.5 % nitrite, US Prague Powder #1 is 6.25 %: a rename would be 12 times the dose.
    monkeypatch.setitem(CONVERSION_FUNCTIONS, "curing_salt", CONVERSION_FUNCTIONS["test_stub"])
    line = _line("20 g nitrite curing salt", "nitrite curing salt", 20, "g")
    got = _convert(line, "cay:nitrite-curing-salt", SourceCountry("DE", "text"), "US", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.added_line is None
    assert got.was == line


def test_text_basis_never_renames_a_guard_even_unscaled(table: FoodTable, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(CONVERSION_FUNCTIONS, "curing_salt", CONVERSION_FUNCTIONS["test_rename_only"])
    line = _line("20 g nitrite curing salt", "nitrite curing salt", 20, "g")
    got = _convert(line, "cay:nitrite-curing-salt", SourceCountry("DE", "text"), "US", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None


def test_text_basis_without_a_target_name_keeps_note(table: FoodTable, stub_cream: None) -> None:
    line = _line("300 ml double cream", "double cream", 300, "ml")
    got = convert_line(line, "cay:double-cream", SourceCountry("GB", "text"), "US", "fr", "metric", table, line_index=0)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note == "Stub general note."


def test_refusal_keeps_note(table: FoodTable, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(CONVERSION_FUNCTIONS, "cream", CONVERSION_FUNCTIONS["test_refuse"])
    got = _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "US", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note == "Use 1 part to 10."


def test_beyond_tolerance_adjusts(tmp_path: Path, stub_cream: None) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:double-cream"]["countries"]["IE"]["figures"]["fat_pct"]["value"] = 40

    got = _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "IE",
                   _edited(tmp_path, edit))
    assert got is not None
    assert got.kind == "adjust"
    assert got.new_line is not None and got.new_line.amount == 150
    assert CALLS[-1].target_concept.id == "cay:double-cream"


def test_within_tolerance_renames(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        data["concepts"]["cay:double-cream"]["countries"]["IE"]["figures"]["fat_pct"]["value"] = 44
        data["concepts"]["cay:double-cream"]["names"]["en"].append({"text": "thick cream", "regions": ["IE"]})
        data["concepts"]["cay:double-cream"]["names"]["en"][0]["regions"] = ["GB"]

    got = _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "IE",
                   _edited(tmp_path, edit))
    assert got is not None
    assert got.kind == "rename"
    assert got.new_line is not None and got.new_line.name == "thick cream"


def test_a_property_without_a_tolerance_is_beyond(tmp_path: Path, stub_cream: None) -> None:
    def edit(data: dict) -> None:
        data["families"]["cream"]["tolerance"] = {}
        data["concepts"]["cay:double-cream"]["countries"]["IE"]["figures"]["fat_pct"]["value"] = 47

    got = _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "IE",
                   _edited(tmp_path, edit))
    assert got is not None
    assert got.kind == "adjust"


def test_legal_range_uses_its_midpoint(table: FoodTable, tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        # DE 0.4-0.6 has its midpoint at 0.5; AT at 0.65-0.75 is 0.2 away, within the 0.2 tolerance.
        data["concepts"]["cay:nitrite-curing-salt"]["countries"]["AT"]["figures"]["nitrite_pct"]["value"] = [0.65, 0.75]

    line = _line("20 g Nitritpökelsalz", "Nitritpökelsalz", 20, "g")
    got = convert_line(line, "cay:nitrite-curing-salt", SourceCountry("DE", "stated"), "AT", "de", "metric",
                       _edited(tmp_path, edit), line_index=0)
    assert got is not None
    assert got.kind == "rename_note"  # guarded, same name
    assert got.new_line is None


def test_unconfirmed_family_keeps_line(tmp_path: Path, stub_cream: None) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["cream"]))
    got = _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "US", edited)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert CALLS == []


def test_confirmed_figure(table: FoodTable, tmp_path: Path) -> None:
    flour = table.families["wheat-flour"]
    assert confirmed_figure(flour, "flour_cup_g") is flour.figures["flour_cup_g"]
    assert confirmed_figure(flour, "no_such_figure") is None
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["wheat-flour"]["figures"]["flour_cup_g"]))
    assert confirmed_figure(edited.families["wheat-flour"], "flour_cup_g") is None


def test_missing_entries_give_nothing(table: FoodTable) -> None:
    line = _line("200 g cream cheese", "cream cheese", 200, "g")
    assert _convert(line, "cay:cream-cheese", STATED_GB, "US", table) is None  # no source entry
    assert _convert(line, "cay:cream-cheese", STATED_US, "GB", table) is None  # no target entry
    assert _convert(line, "cay:cream-cheese", SourceCountry(None, "unknown"), "GB", table) is None


def test_dual_unit_scaled() -> None:
    line = _line("2 cups (250 g) flour", "flour", 2, "cup", also_amount=250, also_unit="g", measure_food="flour",
                 g_per_ml=0.53, g_each=None)
    got = scaled(line, 0.5)
    assert (got.amount, got.unit, got.also_amount, got.also_unit) == (1, "cup", 125, "g")
    assert got.measure_food is None
    assert got.g_per_ml is None


def test_scaled_rounds_to_three_figures() -> None:
    got = scaled(_line("1 tsp salt", "salt", 1, "tsp"), 1 / 3)
    assert got.amount == 0.333
    assert scaled(_line("salt", "salt"), 2).amount is None


def test_cleared_facts() -> None:
    got = cleared_facts(_line("2 cups flour, sifted", "flour", 2, "cup", measure_food="flour", measure_form="sifted",
                              g_per_ml=0.5))
    assert (got.measure_food, got.measure_form, got.g_per_ml, got.g_each, got.amount) == (None, None, None, None, 2)
    got = cleared_facts(_line("2 eggs", "eggs", 2, measure_food="egg", g_each=50))
    assert (got.measure_food, got.measure_form, got.g_per_ml, got.g_each, got.amount) == (None, None, None, None, 2)


def test_renamed_rewrites_every_match() -> None:
    got = renamed(_line("Cilantro, plus more cilantro to serve", "cilantro"), "cilantro", "coriander")
    assert got.fallback_string == "Coriander, plus more coriander to serve"
    assert got.name == "coriander"


def test_was_is_whole_line(table: FoodTable) -> None:
    line = _line("3 scallions", "scallions", 3, also_amount=30, also_unit="g", measure_food="spring onion")
    got = _convert(line, "cay:scallion", STATED_US, "GB", table)
    assert got is not None
    assert got.was == line
    assert got.line_index == 4
    assert (got.source_country, got.target_country) == ("US", "GB")


def test_was_is_a_copy(table: FoodTable) -> None:
    # The caller's line may be changed in place later (``drop_bad_facts``); the restore copy must not follow it.
    line = _line("3 scallions", "scallions", 3, measure_food="spring onion")
    got = _convert(line, "cay:scallion", STATED_US, "GB", table)
    assert got is not None
    assert got.was is not line
    line.measure_food = None
    line.fallback_string = "changed"
    assert (got.was.measure_food, got.was.fallback_string) == ("spring onion", "3 scallions")


def test_table_version_recorded(table: FoodTable) -> None:
    got = _convert(_line("3 scallions", "scallions", 3), "cay:scallion", STATED_US, "GB", table)
    assert got is not None
    assert got.table_version == "2026-12-23.fixture"


def test_a_conversion_is_registered_once() -> None:
    with pytest.raises(RegionConversionError):
        register("test_stub")(_stub)


def test_a_missing_conversion_fails_loud(table: FoodTable, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(CONVERSION_FUNCTIONS, "cream", raising=False)
    with pytest.raises(RegionConversionError):
        _convert(_line("300 ml double cream", "double cream", 300, "ml"), "cay:double-cream", STATED_GB, "US", table)


def test_module_exports_the_kinds() -> None:
    assert set(convert.KINDS) == {"rename", "rename_note", "adjust", "convert", "keep_note"}


def test_equal_figures_need_no_family_status(tmp_path: Path) -> None:
    edited = _edited(tmp_path, lambda data: _unconfirm(data["families"]["cream"]))
    line = _line("300 ml double cream", "double cream", 300, "ml")
    assert _convert(line, "cay:double-cream", STATED_GB, "IE", edited) is None


def test_accentless_words_are_found_and_replaced(tmp_path: Path) -> None:
    def edit(data: dict) -> None:
        names = data["concepts"]["cay:nitrite-curing-salt"]["names"]
        names["de"] = [{"text": "Nitritpökelsalz", "regions": ["DE"]}, {"text": "Pökelsalz", "regions": ["AT"]}]

    line = _line("20 g Nitritpokelsalz", "Nitritpokelsalz", 20, "g")
    got = convert_line(line, "cay:nitrite-curing-salt", SourceCountry("DE", "stated"), "AT", "de", "metric",
                       _edited(tmp_path, edit), line_index=0, matched_text="nitritpokelsalz")
    assert got is not None
    assert got.kind == "rename_note"
    assert got.new_line is not None
    assert got.new_line.fallback_string == "20 g Pökelsalz"
    assert got.new_line.name == "Pökelsalz"


def test_words_inside_a_longer_word_are_not_matched() -> None:
    assert find_words("a creamy sauce", ["cream"], "en") is None
    got = renamed(_line("1 cup cream for a creamy sauce", "cream"), "cream", "crème")
    assert got.fallback_string == "1 cup crème for a creamy sauce"


def test_plural_is_kept() -> None:
    got = renamed(_line("4 green onions", "green onions"), "green onion", "spring onion")
    assert (got.fallback_string, got.name) == ("4 spring onions", "spring onions")


def test_a_fallback_without_the_words_keeps_the_line(table: FoodTable) -> None:
    line = _line("3 green tops, sliced", "scallions", 3)
    got = _convert(line, "cay:scallion", STATED_US, "GB", table)
    assert got is not None
    assert got.kind == "keep_note"
    assert got.new_line is None
    assert got.note == "Sold in GB as spring onion."
