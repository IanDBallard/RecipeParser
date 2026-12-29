"""The region step's one entry point: a recipe's ingredient lines for a cook in another country.

``adjust_for_region`` ties the parts together: the prefilter (``match``), the text's evidence and the source
country (``source``), the one Decisions call (``classify``) and the conversion engine (``convert``). It makes at
most one Decisions call, and none where nothing in the recipe could change. It writes nothing anywhere; the
call is recorded under the caller's usage context (``recipeparser.usage``). The client is passed in, so this module
imports no model SDK. A failed call raises ``RegionDecisionError`` to the caller.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from recipeparser.core.region.classify import classify
from recipeparser.core.region.convert import Adjustment, convert_line
from recipeparser.core.region.match import candidates
from recipeparser.core.region.source import SourceCountry, language_countries, settle, text_country, text_votes
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.models import StructuredIngredient

_UNKNOWN = SourceCountry(None, "unknown")

_REGION_FROM = {"stated": "stated in the recipe", "measures": "read from its measures", None: "set by the cook"}


@dataclass(frozen=True)
class RegionInput:
    """What the step is given.

    ``recipe_text`` is the original text the evidence reads: title, lines, directions, notes. ``language`` is the
    language ``lines`` are written in; ``source_region_from`` is ``None`` where the cook set ``source_region``.
    ``original_lines`` are a translated recipe's own lines, in ``original_language``. Language tags may carry a
    region ("en-GB"); the step reads their primary subtag.
    """

    lines: Sequence[StructuredIngredient]
    recipe_text: str
    language: str
    source_region: str | None
    source_region_from: Literal["stated", "measures"] | None
    target_country: str
    target_language: str
    uom_system: Literal["US", "UK", "EU", "AU", "Imperial"]
    original_lines: Sequence[str] | None = None
    original_language: str | None = None


@dataclass(frozen=True)
class RegionResult:
    """The source country, each line the step changed, added to or annotated in line order, and the table's version.

    ``decided``: whether the Decisions call was made; an empty result alone does not say.
    """

    source: SourceCountry
    adjustments: tuple[Adjustment, ...]
    table_version: str
    decided: bool


def primary_language(tag: str) -> str:
    """A language tag's primary subtag, lower case: "en-GB" and "en_GB" are "en"."""
    return tag.replace("_", "-").split("-", 1)[0].lower()


def _hints(inp: RegionInput) -> str:
    """The source hints, as one paragraph put before the recipe for the model."""
    if inp.source_region is None:
        region = "no source region"
    else:
        region = f"source region {inp.source_region}, {_REGION_FROM[inp.source_region_from]}"
    return f"Source hints: {region}; recipe language {inp.language}."


def adjust_for_region(inp: RegionInput, client: Any, table: FoodTable | None = None) -> RegionResult:
    """What the recipe's lines become for a cook in ``inp.target_country``; the packaged table where none is given.

    No call is made where the table does not hold the cook's country or the source region, no line names a food
    in the table, or the source region or the text alone names the cook's own country. A source country that stays
    unknown, or is the cook's, changes nothing. ``client`` is a ``DecisionsClient`` or a test's script.
    """
    foods = load_table() if table is None else table

    def result(source: SourceCountry, adjustments: Sequence[Adjustment] = (), *, decided: bool) -> RegionResult:
        return RegionResult(
            source=source, adjustments=tuple(adjustments), table_version=foods.version, decided=decided
        )

    # A source region the table does not hold leaves the source unknown, whatever the model says (``settle``).
    unheld_source = inp.source_region is not None and inp.source_region not in foods.countries
    if inp.target_country not in foods.countries or unheld_source:
        return result(_UNKNOWN, decided=False)
    language = primary_language(inp.language)
    target_language = primary_language(inp.target_language)
    original_language = primary_language(inp.original_language) if inp.original_language is not None else None
    found = candidates(inp.lines, language, foods, inp.original_lines, original_language)
    text_choice = text_country(text_votes(inp.recipe_text, foods))

    def settled(ai_choice: str | None) -> SourceCountry:
        return settle(inp.source_region, inp.source_region_from, language, text_choice, ai_choice, foods)

    if not found:
        return result(settled(None), decided=False)
    # The recipe is the cook's own country whatever the model answers: the region names it (stated, set by the
    # cook, or read from measures, which the model can only agree with or leave unknown), or the text alone does,
    # and a model that disagrees with the text leaves the source unknown (``settle``). Neither changes a line.
    if inp.source_region == inp.target_country or settled(None).country == inp.target_country:
        return result(settled(None), decided=False)
    # A stated or cook-set region the table holds needs no country question.
    held = inp.source_region in foods.countries and inp.source_region_from != "measures"
    options = () if held else tuple(c for c in language_countries(language) if c in foods.countries)
    classification = classify(client, f"{_hints(inp)}\n\n{inp.recipe_text}", found, options, foods)
    source = settled(classification.country)
    if source.country is None or source.country == inp.target_country:
        return result(source, decided=True)
    adjustments = []
    for candidate in found:
        concept_id = classification.lines[candidate.line_index]
        if concept_id is None:
            continue
        adjustment = convert_line(
            inp.lines[candidate.line_index],
            concept_id,
            source,
            inp.target_country,
            target_language,
            inp.uom_system,
            foods,
            line_index=candidate.line_index,
            matched_text=candidate.matched_text,
            line_language=language,
        )
        if adjustment is not None:
            adjustments.append(adjustment)
    return result(source, adjustments, decided=True)
