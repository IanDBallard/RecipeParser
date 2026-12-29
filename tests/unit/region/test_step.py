"""The region step's one entry point (core.region.step), with a scripted Decisions client and the fixture table."""
from pathlib import Path

import httpx
import pytest

from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.step import RegionInput, RegionResult, adjust_for_region
from recipeparser.core.region.table import load_table
from recipeparser.exceptions import RegionDecisionError
from recipeparser.models import StructuredIngredient

TABLE = load_table(Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml")
UNKNOWN = SourceCountry(None, "unknown")


class ScriptedDecisions:
    """client.create answering the given choices in order (or raising *error*), keeping every call."""

    def __init__(self, *answers: tuple[str, float], error: Exception | None = None):
        self.answers = answers
        self.error = error
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return {"answers": {f"q{i}": {"choice": c, "confidence": p} for i, (c, p) in enumerate(self.answers)}}


def _line(text: str, name: str, amount: float | None = None, unit: str | None = None, index: int | None = 0,
          kind: str = "ingredient") -> StructuredIngredient:
    return StructuredIngredient(id=f"ing_{index}_{name}", kind=kind, name=name, fallback_string=text, amount=amount,
                                unit=unit, line_index=index)


SCALLIONS = _line("3 scallions", "scallions", 3, None, index=0)
FLOUR = _line("2 cups self-rising flour", "self-rising flour", 2, "cups", index=1)
US_TEXT = ("Scallion biscuits\n3 scallions\n2 cups self-rising flour\n"
           "Caramelize the scallions until golden in color, then bake.")


def _input(lines=(SCALLIONS, FLOUR), text=US_TEXT, **more) -> RegionInput:
    given = {"language": "en", "source_region": None, "source_region_from": None, "target_country": "GB",
             "target_language": "en", "uom_system": "UK"}
    given.update(more)
    return RegionInput(lines=lines, recipe_text=text, **given)


def _empty(source: SourceCountry, *, decided: bool = False) -> RegionResult:
    return RegionResult(source=source, adjustments=(), table_version=TABLE.version, decided=decided)


def test_no_call_is_not_decided():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(lines=(_line("2 eggs", "eggs", 2),), text="Cake\n2 eggs"), client, TABLE)

    assert got.decided is False
    assert client.calls == []


def test_call_is_decided():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9))

    got = adjust_for_region(_input(source_region="US", source_region_from="stated"), client, TABLE)

    assert got.decided is True


def test_same_country_no_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(source_region="GB", source_region_from="stated"), client, TABLE)

    assert got == _empty(SourceCountry("GB", "stated"))
    assert client.calls == []


def test_same_country_set_by_the_cook_no_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(source_region="GB", source_region_from=None), client, TABLE)

    assert got == _empty(SourceCountry("GB", "stated"))
    assert client.calls == []


def test_a_text_that_reads_as_the_cooks_own_country_makes_no_call():
    # The text says US and nothing else: the model's answer can only agree (US) or disagree (unknown), and
    # neither changes a US cook's lines.
    client = ScriptedDecisions()

    got = adjust_for_region(_input(target_country="US", uom_system="US"), client, TABLE)

    assert got == _empty(SourceCountry("US", "text"))
    assert client.calls == []


def test_measures_naming_the_cooks_own_country_make_no_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(text="Biscuits\n3 scallions\n2 cups self-rising flour", source_region="US",
                                   source_region_from="measures", target_country="US", uom_system="US"),
                            client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_a_text_that_reads_as_another_country_still_asks():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("unknown", 0.9))

    got = adjust_for_region(_input(target_country="CA"), client, TABLE)

    assert got.decided is True
    assert len(client.calls) == 1


def test_no_candidates_no_call():
    client = ScriptedDecisions()
    lines = (_line("2 eggs", "eggs", 2), _line("100 g sugar", "sugar", 100, "g", index=1))

    got = adjust_for_region(_input(lines=lines, text="Cake\n2 eggs\n100 g sugar"), client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_no_candidates_still_settles_a_stated_source():
    lines = (_line("2 eggs", "eggs", 2),)

    got = adjust_for_region(_input(lines=lines, text="Cake\n2 eggs", source_region="US",
                                   source_region_from="stated"), ScriptedDecisions(), TABLE)

    assert got == _empty(SourceCountry("US", "stated"))


def test_unknown_source_changes_nothing():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("unknown", 0.9))
    text = "Onions\n3 scallions"

    got = adjust_for_region(_input(lines=(SCALLIONS,), text=text), client, TABLE)

    assert got == _empty(UNKNOWN, decided=True)
    assert len(client.calls) == 1


def test_model_country_under_the_floor_is_unknown():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("US", 0.3))

    got = adjust_for_region(_input(lines=(SCALLIONS,), text="Onions\n3 scallions"), client, TABLE)

    assert got == _empty(UNKNOWN, decided=True)


def test_stated_source_skips_country_question():
    client = ScriptedDecisions(("cay:scallion", 0.9))

    got = adjust_for_region(_input(lines=(SCALLIONS,), text="Onions\n3 scallions", source_region="US",
                                   source_region_from="stated"), client, TABLE)

    assert got.source == SourceCountry("US", "stated")
    assert [a.kind for a in got.adjustments] == ["rename"]
    assert list(client.calls[0]["questions"]) == ["q0"]


def test_measures_source_asks_the_country_and_agrees():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("US", 0.8))

    got = adjust_for_region(_input(text="Biscuits\n3 scallions\n2 cups self-rising flour", source_region="US",
                                   source_region_from="measures"), client, TABLE)

    assert got.source == SourceCountry("US", "agreed")
    assert [a.kind for a in got.adjustments] == ["rename", "convert"]
    questions = client.calls[0]["questions"]
    assert list(questions["q2"]["criteria"]) == ["US", "GB", "CA", "AU", "IE", "NZ", "unknown"]


def test_text_only_source_renames_only():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("US", 0.9))

    got = adjust_for_region(_input(), client, TABLE)

    assert got.source == SourceCountry("US", "text")
    scallions, flour = got.adjustments
    assert scallions.kind == "rename"
    assert scallions.new_line is not None and scallions.new_line.fallback_string == "3 spring onions"
    # A text-read source never changes an amount, and a guarded concept from it keeps its line.
    assert flour.kind == "keep_note"
    assert (flour.new_line, flour.added_line) == (None, None)
    assert flour.was == FLOUR and flour.was.amount == 2
    assert flour.note is not None and "baking powder" in flour.note


def test_stated_source_adjusts():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9))

    got = adjust_for_region(_input(source_region="US", source_region_from="stated"), client, TABLE)

    assert got.source == SourceCountry("US", "stated")
    scallions, flour = got.adjustments
    assert scallions.kind == "rename"
    assert flour.kind == "convert"
    assert flour.new_line is not None and flour.new_line.name == "plain flour"
    assert flour.added_line is not None and flour.added_line.name == "baking powder"
    assert (flour.source_country, flour.target_country) == ("US", "GB")


def test_unheld_target_country():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(target_country="JP"), client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_a_source_region_the_table_lacks_is_unknown_without_a_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_input(source_region="JP", source_region_from="stated"), client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_adjustments_in_line_order():
    lines = (
        _line("2 tbsp cilantro", "cilantro", 2, "tbsp", index=None),
        _line("2 eggs", "eggs", 2, index=None),
        _line("3 scallions", "scallions", 3, index=None),
    )
    client = ScriptedDecisions(("cay:cilantro", 0.9), ("cay:scallion", 0.9))

    got = adjust_for_region(_input(lines=lines, text="Salsa", source_region="US", source_region_from="stated"),
                            client, TABLE)

    assert [(a.line_index, a.concept_id) for a in got.adjustments] == [(0, "cay:cilantro"), (2, "cay:scallion")]
    assert got.adjustments[0].new_line is not None
    assert got.adjustments[0].new_line.fallback_string == "2 tbsp coriander"


def test_a_line_the_model_declines_is_left_alone():
    client = ScriptedDecisions(("none", 0.9), ("cay:self-rising-flour", 0.9))

    got = adjust_for_region(_input(source_region="US", source_region_from="stated"), client, TABLE)

    assert [a.line_index for a in got.adjustments] == [1]


def test_decision_error_propagates():
    error = httpx.ReadTimeout("timed out")

    with pytest.raises(RegionDecisionError, match="timed out"):
        adjust_for_region(_input(), ScriptedDecisions(error=error), TABLE)


def test_language_tags_are_read_by_their_primary_subtag():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("US", 0.9))

    got = adjust_for_region(_input(language="en-US", target_language="en-GB"), client, TABLE)

    assert got.source == SourceCountry("US", "text")
    assert [a.kind for a in got.adjustments] == ["rename", "keep_note"]
    assert list(client.calls[0]["questions"]["q2"]["criteria"]) == ["US", "GB", "CA", "AU", "IE", "NZ", "unknown"]


def test_source_hints_reach_the_model_before_the_recipe():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("US", 0.9))

    adjust_for_region(_input(language="en-US", source_region="US", source_region_from="measures"), client, TABLE)

    text = client.calls[0]["input"]
    hints, recipe = text.split("Source hints:", 1)[1].split("\n\n", 1)
    assert "US" in hints and "measur" in hints and "en-US" in hints
    assert recipe.startswith(US_TEXT)


def test_source_hints_say_when_there_is_no_region():
    client = ScriptedDecisions(("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9), ("US", 0.9))

    adjust_for_region(_input(), client, TABLE)

    assert "Source hints: no source region" in client.calls[0]["input"]


def test_a_language_the_table_has_no_names_for_matches_nothing():
    lines = (_line("2 EL Koriander", "Koriander", 2, "EL"),)
    client = ScriptedDecisions()

    got = adjust_for_region(_input(lines=lines, text="Salsa\n2 EL Koriander", language="pt"), client, TABLE)

    assert got.adjustments == ()
    assert client.calls == []


def test_a_german_recipe_is_asked_its_countries_and_its_words_found_in_german():
    lines = (_line("2 EL Koriander", "Koriander", 2, "EL"),)
    client = ScriptedDecisions(("cay:cilantro", 0.9), ("DE", 0.9))

    got = adjust_for_region(_input(lines=lines, text="Salsa\n2 EL Koriander", language="de-AT"), client, TABLE)

    assert list(client.calls[0]["questions"]["q1"]["criteria"]) == ["DE", "AT", "CH", "unknown"]
    assert got.source == SourceCountry("DE", "text")
    (kept,) = got.adjustments
    # The line is German and the cook writes English: its words are found by the German names, and the line is
    # kept with where the food is sold, never half-translated.
    assert kept.kind == "keep_note"
    assert (kept.new_line, kept.added_line) == (None, None)
    assert kept.note == "Sold in GB as coriander."


def test_a_translated_line_is_matched_by_its_original():
    # The English line names nothing in the table; its German original does.
    lines = (_line("2 tbsp green herb", "green herb", 2, "tbsp", index=0),)
    client = ScriptedDecisions(("cay:cilantro", 0.9))

    adjust_for_region(_input(lines=lines, text="Salsa", source_region="DE", source_region_from="stated",
                             original_lines=["2 EL Koriander"], original_language="de-DE"), client, TABLE)

    assert len(client.calls) == 1
    assert "koriander" in client.calls[0]["questions"]["q0"]["instructions"]


def test_the_packaged_table_is_loaded_when_none_is_given(monkeypatch: pytest.MonkeyPatch):
    from recipeparser.core.region import step

    monkeypatch.setattr(step, "load_table", lambda: TABLE)

    got = adjust_for_region(_input(target_country="JP"), ScriptedDecisions())

    assert got == _empty(UNKNOWN)
