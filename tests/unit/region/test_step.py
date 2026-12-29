"""The region step (core.region.step): a cook-set run and the forecast, with a scripted Decisions client and the
fixture table."""
from pathlib import Path

import httpx
import pytest

from recipeparser.core.region.source import Evidence, SourceCountry
from recipeparser.core.region.step import Forecast, RegionInput, RegionResult, adjust_for_region, forecast_for_region
from recipeparser.core.region.table import load_table
from recipeparser.exceptions import RegionDecisionError
from recipeparser.models import StructuredIngredient

TABLE = load_table(Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml")
UNKNOWN = SourceCountry(None, "unknown")
TWO_LINES = (("cay:scallion", 0.9), ("cay:self-rising-flour", 0.9))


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
PLAIN_TEXT = "Biscuits\n3 scallions\n2 cups self-rising flour"


def _input(lines=(SCALLIONS, FLOUR), text=US_TEXT, **more) -> RegionInput:
    given = {"language": "en", "source_region": None, "source_region_from": None, "target_country": "GB",
             "target_language": "en", "uom_system": "UK"}
    given.update(more)
    return RegionInput(lines=lines, recipe_text=text, **given)


def _cook_set(country: str = "US", **more) -> RegionInput:
    return _input(source_region=country, source_region_from=None, **more)


def _empty(source: SourceCountry, *, decided: bool = False) -> RegionResult:
    return RegionResult(source=source, adjustments=(), table_version=TABLE.version, decided=decided)


def _country_questions(client: ScriptedDecisions) -> list[dict]:
    return [q for call in client.calls for q in call["questions"].values() if "unknown" in q["criteria"]]


# --- cook-set ------------------------------------------------------------------------------------------------

def test_cook_set_is_a_region_with_no_from():
    assert _cook_set().cook_set is True
    assert _input().cook_set is False
    assert _input(source_region="US", source_region_from="stated").cook_set is False
    assert _input(source_region="US", source_region_from="measures").cook_set is False


@pytest.mark.parametrize("region, region_from", [(None, None), ("US", "stated"), ("US", "measures")])
def test_adjust_refuses_a_country_the_cook_did_not_set(region, region_from):
    client = ScriptedDecisions(*TWO_LINES)

    with pytest.raises(ValueError, match="adjust_for_region takes a cook-set country"):
        adjust_for_region(_input(source_region=region, source_region_from=region_from), client, TABLE)

    assert client.calls == []


def test_a_cook_set_country_settles_stated():
    client = ScriptedDecisions(*TWO_LINES)

    got = adjust_for_region(_cook_set("US"), client, TABLE)

    assert got.source == SourceCountry("US", "stated")
    assert [a.kind for a in got.adjustments] == ["rename", "convert"]
    assert got.decided is True


def test_the_model_is_never_offered_the_country():
    runs = [
        lambda c: adjust_for_region(_cook_set("US"), c, TABLE),
        lambda c: adjust_for_region(_cook_set("US", text=PLAIN_TEXT), c, TABLE),
        lambda c: forecast_for_region(_input(), c, TABLE),
        lambda c: forecast_for_region(_input(text=PLAIN_TEXT), c, TABLE),
        lambda c: forecast_for_region(_input(text=PLAIN_TEXT, source_region="US", source_region_from="measures"),
                                      c, TABLE),
    ]
    for run in runs:
        client = ScriptedDecisions(*TWO_LINES)
        run(client)
        assert len(client.calls) == 1
        assert len(client.calls[0]["questions"]) == 2
        assert _country_questions(client) == []


def test_no_call_is_not_decided():
    client = ScriptedDecisions()

    got = adjust_for_region(_cook_set(lines=(_line("2 eggs", "eggs", 2),), text="Cake\n2 eggs"), client, TABLE)

    assert got == _empty(SourceCountry("US", "stated"))
    assert client.calls == []


def test_same_country_set_by_the_cook_no_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_cook_set("GB"), client, TABLE)

    assert got == _empty(SourceCountry("GB", "stated"))
    assert client.calls == []


def test_a_cook_set_country_the_table_lacks_is_unknown_without_a_call():
    client = ScriptedDecisions()

    got = adjust_for_region(_cook_set("JP"), client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_unheld_target_country():
    client = ScriptedDecisions()

    got = adjust_for_region(_cook_set(target_country="JP"), client, TABLE)

    assert got == _empty(UNKNOWN)
    assert client.calls == []


def test_a_cook_set_run_adjusts():
    client = ScriptedDecisions(*TWO_LINES)

    got = adjust_for_region(_cook_set("US"), client, TABLE)

    scallions, flour = got.adjustments
    assert scallions.new_line is not None and scallions.new_line.fallback_string == "3 spring onions"
    assert flour.new_line is not None and flour.new_line.name == "plain flour"
    assert flour.added_line is not None and flour.added_line.name == "baking powder"
    assert (flour.source_country, flour.target_country) == ("US", "GB")


def test_adjustments_in_line_order():
    lines = (
        _line("2 tbsp cilantro", "cilantro", 2, "tbsp", index=None),
        _line("2 eggs", "eggs", 2, index=None),
        _line("3 scallions", "scallions", 3, index=None),
    )
    client = ScriptedDecisions(("cay:cilantro", 0.9), ("cay:scallion", 0.9))

    got = adjust_for_region(_cook_set(lines=lines, text="Salsa"), client, TABLE)

    assert [(a.line_index, a.concept_id) for a in got.adjustments] == [(0, "cay:cilantro"), (2, "cay:scallion")]
    assert got.adjustments[0].new_line is not None
    assert got.adjustments[0].new_line.fallback_string == "2 tbsp coriander"


def test_a_line_the_model_declines_is_left_alone():
    client = ScriptedDecisions(("none", 0.9), ("cay:self-rising-flour", 0.9))

    got = adjust_for_region(_cook_set("US"), client, TABLE)

    assert [a.line_index for a in got.adjustments] == [1]


def test_decision_error_propagates():
    for run in (adjust_for_region, forecast_for_region):
        inp = _cook_set("US") if run is adjust_for_region else _input()
        with pytest.raises(RegionDecisionError, match="timed out"):
            run(inp, ScriptedDecisions(error=httpx.ReadTimeout("timed out")), TABLE)


def test_source_hints_say_the_cook_set_the_region():
    client = ScriptedDecisions(*TWO_LINES)

    adjust_for_region(_cook_set("US"), client, TABLE)

    assert "Source hints: source region US, set by the cook" in client.calls[0]["input"]


def test_a_german_line_for_an_english_cook_is_kept_with_a_note():
    lines = (_line("2 EL Koriander", "Koriander", 2, "EL"),)
    client = ScriptedDecisions(("cay:cilantro", 0.9))

    got = adjust_for_region(_cook_set("DE", lines=lines, text="Salsa\n2 EL Koriander", language="de-AT"),
                            client, TABLE)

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

    adjust_for_region(_cook_set("DE", lines=lines, text="Salsa", original_lines=["2 EL Koriander"],
                                original_language="de-DE"), client, TABLE)

    assert len(client.calls) == 1
    assert "koriander" in client.calls[0]["questions"]["q0"]["instructions"]


def test_the_packaged_table_is_loaded_when_none_is_given(monkeypatch: pytest.MonkeyPatch):
    from recipeparser.core.region import step

    monkeypatch.setattr(step, "load_table", lambda: TABLE)

    assert adjust_for_region(_cook_set(target_country="JP"), ScriptedDecisions()) == _empty(UNKNOWN)
    assert forecast_for_region(_input(target_country="JP"), ScriptedDecisions()).table_version == TABLE.version


# --- the forecast --------------------------------------------------------------------------------------------

def test_the_forecast_refuses_a_cook_set_country():
    with pytest.raises(ValueError, match="forecast_for_region takes a country the cook did not set"):
        forecast_for_region(_cook_set("US"), ScriptedDecisions(), TABLE)


def test_the_forecast_converts_under_the_proposal_as_if_set():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(), client, TABLE)

    assert got.proposal == SourceCountry("US", "text")
    assert got.adjustments
    # Converted as if the cook had set the proposal: an amount may change, not only a name.
    assert [a.kind for a in got.adjustments] == ["rename", "convert"]
    assert all(a.source_country == "US" for a in got.adjustments)
    assert got.changes_text is True
    assert got.decided is True
    assert got.table_version == TABLE.version
    assert got.evidence.stated is None and got.evidence.measures is None
    assert got.evidence.votes["US"] >= 2


def test_measures_the_text_agrees_with_are_proposed():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(source_region="US", source_region_from="measures"), client, TABLE)

    assert got.proposal == SourceCountry("US", "agreed")
    assert got.evidence.measures == "US"
    assert [a.kind for a in got.adjustments or ()] == ["rename", "convert"]


def test_a_stated_region_is_proposed():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(text=PLAIN_TEXT, source_region="US", source_region_from="stated"),
                              client, TABLE)

    assert got.proposal == SourceCountry("US", "stated")
    # One vote is under the floor: the stated region alone is the reason.
    assert got.evidence == Evidence(stated="US", measures=None, votes={"US": 1})


def test_without_a_proposal_each_language_country_is_tried_and_nothing_is_kept():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(text=PLAIN_TEXT), client, TABLE)

    assert got.proposal == UNKNOWN
    assert got.evidence.votes == {"US": 1}
    assert got.adjustments is None
    # Under US (one of English's countries other than GB) the scallions are renamed.
    assert got.changes_text is True
    assert got.decided is True
    assert len(client.calls) == 1


def test_without_a_proposal_or_a_food_no_call_is_made():
    lines = (_line("2 eggs", "eggs", 2),)

    got = forecast_for_region(_input(lines=lines, text="Cake\n2 eggs"), ScriptedDecisions(), TABLE)

    assert (got.adjustments, got.changes_text, got.decided) == (None, False, False)


def test_no_country_to_try_makes_no_call(monkeypatch: pytest.MonkeyPatch):
    # As Spanish for a cook in ES: the language's only country is the cook's own, so nothing could change.
    from recipeparser.core.region import step

    monkeypatch.setattr(step, "language_countries", lambda language: ("GB",))
    client = ScriptedDecisions(error=AssertionError("no call may be made"))

    got = forecast_for_region(_input(text=PLAIN_TEXT), client, TABLE)

    assert got.proposal == UNKNOWN
    assert (got.adjustments, got.changes_text, got.decided) == (None, False, False)
    assert client.calls == []


def test_measures_alone_propose_nothing():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(text=PLAIN_TEXT, source_region="US", source_region_from="measures",
                                     target_country="US", uom_system="US"), client, TABLE)

    assert got.proposal == UNKNOWN
    assert got.evidence.measures == "US"
    assert got.adjustments is None
    assert len(client.calls) == 1


def test_a_translated_master_reads_its_original_language():
    got = forecast_for_region(_input(language="fr", original_language="en"), ScriptedDecisions(*TWO_LINES), TABLE)

    assert got.proposal == SourceCountry("US", "text")


def test_a_master_not_in_english_proposes_nothing_from_its_text():
    got = forecast_for_region(_input(language="en", original_language="fr"), ScriptedDecisions(*TWO_LINES), TABLE)

    assert got.proposal == UNKNOWN
    assert got.evidence.votes["US"] >= 2


def test_a_forecast_of_notes_only_changes_no_text():
    # A German recipe for an English cook: under each German-writing country the line is kept with a note.
    lines = (_line("2 EL Koriander", "Koriander", 2, "EL"),)
    client = ScriptedDecisions(("cay:cilantro", 0.9))

    got = forecast_for_region(_input(lines=lines, text="Salsa\n2 EL Koriander", language="de-AT"), client, TABLE)

    assert got.proposal == UNKNOWN
    assert got.adjustments is None
    assert got.changes_text is False
    assert got.decided is True
    assert len(client.calls) == 1


def test_a_proposal_of_the_cooks_own_country_makes_no_call():
    client = ScriptedDecisions()

    got = forecast_for_region(_input(target_country="US", uom_system="US"), client, TABLE)

    assert got == Forecast(proposal=SourceCountry("US", "text"), evidence=got.evidence, adjustments=(),
                           changes_text=False, table_version=TABLE.version, decided=True)
    assert client.calls == []


def test_a_stated_region_of_the_cooks_own_country_makes_no_call():
    client = ScriptedDecisions()

    got = forecast_for_region(_input(source_region="GB", source_region_from="stated"), client, TABLE)

    assert (got.proposal, got.adjustments, got.changes_text) == (SourceCountry("GB", "stated"), (), False)
    assert client.calls == []


def test_a_forecast_with_nothing_found_makes_no_call():
    client = ScriptedDecisions()
    lines = (_line("2 eggs", "eggs", 2), _line("100 g sugar", "sugar", 100, "g", index=1))

    got = forecast_for_region(_input(lines=lines, text="Cake\n2 eggs\n100 g sugar", source_region="US",
                                     source_region_from="stated"), client, TABLE)

    assert got.proposal == SourceCountry("US", "stated")
    assert (got.changes_text, got.decided) == (False, False)
    assert client.calls == []


def test_a_forecast_for_an_unheld_target_makes_no_call():
    client = ScriptedDecisions()

    got = forecast_for_region(_input(target_country="JP"), client, TABLE)

    assert (got.changes_text, got.decided) == (False, False)
    assert client.calls == []


def test_language_tags_are_read_by_their_primary_subtag():
    client = ScriptedDecisions(*TWO_LINES)

    got = forecast_for_region(_input(language="en-US", target_language="en-GB"), client, TABLE)

    assert got.proposal == SourceCountry("US", "text")
    assert [a.kind for a in got.adjustments or ()] == ["rename", "convert"]


def test_source_hints_reach_the_model_before_the_recipe():
    client = ScriptedDecisions(*TWO_LINES)

    forecast_for_region(_input(language="en-US", source_region="US", source_region_from="measures"), client, TABLE)

    text = client.calls[0]["input"]
    hints, recipe = text.split("Source hints:", 1)[1].split("\n\n", 1)
    assert "US" in hints and "measur" in hints and "en-US" in hints
    assert recipe.startswith(US_TEXT)


def test_source_hints_say_when_there_is_no_region():
    client = ScriptedDecisions(*TWO_LINES)

    forecast_for_region(_input(), client, TABLE)

    assert "Source hints: no source region" in client.calls[0]["input"]


def test_a_language_the_table_has_no_names_for_matches_nothing():
    lines = (_line("2 EL Koriander", "Koriander", 2, "EL"),)
    client = ScriptedDecisions()

    got = forecast_for_region(_input(lines=lines, text="Salsa\n2 EL Koriander", language="pt"), client, TABLE)

    assert (got.changes_text, got.decided) == (False, False)
    assert client.calls == []
