"""The region step: a recipe's ingredient lines for a cook in another country.

Two entry points tie the parts together: the prefilter (``match``), the source country (``source``), the one
Decisions call (``classify``) and the conversion engine (``convert``). ``adjust_for_region`` runs from a country
the cook set; ``forecast_for_region`` works out, for any other recipe, what an adjustment would be, and the cook's
question is built from it. The model is never asked the country: ``classify`` is given no country options. Each
makes at most one Decisions call, and none where nothing in the recipe could change. Neither writes anything; the
call is recorded under the caller's usage context (``recipeparser.usage``). The client is passed in, so this module
imports no model SDK. A failed call raises ``RegionDecisionError`` to the caller.
"""
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from recipeparser.core.region.classify import classify
from recipeparser.core.region.convert import Adjustment, convert_line
from recipeparser.core.region.match import Candidate, candidates
from recipeparser.core.region.source import (
    Evidence,
    SourceCountry,
    evidence,
    language_countries,
    settle,
    text_country,
    text_votes,
)
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.core.region.text import changes_text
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

    @property
    def cook_set(self) -> bool:
        """Whether the cook set the source country: a region with no other origin."""
        return self.source_region is not None and self.source_region_from is None


@dataclass(frozen=True)
class RegionResult:
    """The source country, each line the step changed, added to or annotated in line order, and the table's version.

    ``decided``: whether the Decisions call was made; an empty result alone does not say.
    """

    source: SourceCountry
    adjustments: tuple[Adjustment, ...]
    table_version: str
    decided: bool


@dataclass(frozen=True)
class Forecast:
    """What an adjustment would be for a recipe whose country the cook did not set; nothing is written from it.

    ``proposal`` is what the evidence settles, and ``evidence`` its reasons. ``adjustments`` are the lines converted
    as if the cook had set the proposal, or ``None`` with no proposal, where each country of the reading language is
    tried and none is kept. ``changes_text``: whether some line's text would change under the proposal, or under any
    country tried. ``decided``: whether a line names a food in the table and the table holds the cook's country.
    It does not say a call was made: a proposal of the cook's own country is decided with no call, so neither
    usage nor a ``ran`` outcome may be recorded from ``decided`` alone.
    """

    proposal: SourceCountry
    evidence: Evidence
    adjustments: tuple[Adjustment, ...] | None
    changes_text: bool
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


def _reading_language(inp: RegionInput) -> str:
    """The language the recipe was written in: a translated master's original's, else its own."""
    return primary_language(inp.original_language or inp.language)


def _found(inp: RegionInput, foods: FoodTable) -> list[Candidate]:
    """The lines that name a food in the table, read in their own language or by their original."""
    original_language = primary_language(inp.original_language) if inp.original_language is not None else None
    return candidates(inp.lines, primary_language(inp.language), foods, inp.original_lines, original_language)


def _convert(
    inp: RegionInput,
    client: Any,
    foods: FoodTable,
    found: Sequence[Candidate],
    sources: Sequence[SourceCountry],
) -> tuple[tuple[Adjustment, ...], ...]:
    """One Decisions call over ``found``, then each picked line converted under each of ``sources``, in order.

    The run and the forecast both convert here, so a forecast converts exactly as a run from that country would.
    """
    classification = classify(client, f"{_hints(inp)}\n\n{inp.recipe_text}", found, (), foods)
    language = primary_language(inp.language)
    target_language = primary_language(inp.target_language)
    converted = []
    for source in sources:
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
        converted.append(tuple(adjustments))
    return tuple(converted)


def adjust_for_region(inp: RegionInput, client: Any, table: FoodTable | None = None) -> RegionResult:
    """What the recipe's lines become for a cook in ``inp.target_country``, from the country the cook set.

    The packaged table is used where none is given. A cook-set country the table holds settles ``stated``; one it
    does not hold settles unknown and changes nothing. No call is made where the table does not hold the cook's
    country or the source, no line names a food in the table, or the source is the cook's own country.
    ``client`` is a ``DecisionsClient`` or a test's script.
    """
    if not inp.cook_set:
        raise ValueError("adjust_for_region takes a cook-set country")
    foods = load_table() if table is None else table

    def result(source: SourceCountry, adjustments: Sequence[Adjustment] = (), *, decided: bool) -> RegionResult:
        return RegionResult(
            source=source, adjustments=tuple(adjustments), table_version=foods.version, decided=decided
        )

    if inp.target_country not in foods.countries:
        return result(_UNKNOWN, decided=False)
    # A cook-set region is settled by the region alone, so the text's evidence is not read.
    source = settle(inp.source_region, inp.source_region_from, _reading_language(inp), (), foods)
    if source.country is None:
        return result(source, decided=False)
    found = _found(inp, foods)
    if not found or source.country == inp.target_country:
        return result(source, decided=False)
    (adjustments,) = _convert(inp, client, foods, found, (source,))
    return result(source, adjustments, decided=True)


def forecast_for_region(inp: RegionInput, client: Any, table: FoodTable | None = None) -> Forecast:
    """What an adjustment would be for a recipe whose country the cook did not set; the packaged table by default.

    The evidence is read in the recipe's own language (``_reading_language``). With a proposal, the lines are
    converted as if the cook had set it; without one, under each country of that language the table holds other
    than the cook's, and none is kept. No call is made where no line names a food in the table, the table does not
    hold the cook's country, the proposal is the cook's own country, or no country is left to try.
    """
    if inp.cook_set:
        raise ValueError("forecast_for_region takes a country the cook did not set")
    foods = load_table() if table is None else table
    language = _reading_language(inp)
    votes = text_votes(inp.recipe_text, foods)
    proposal = settle(inp.source_region, inp.source_region_from, language, text_country(votes), foods)

    def forecast(adjustments: tuple[Adjustment, ...] | None, changes: bool, *, decided: bool) -> Forecast:
        return Forecast(
            proposal=proposal,
            evidence=evidence(inp.source_region, inp.source_region_from, votes),
            adjustments=adjustments,
            changes_text=changes,
            table_version=foods.version,
            decided=decided,
        )

    none_kept = () if proposal.country is not None else None
    found = _found(inp, foods)
    if not found or inp.target_country not in foods.countries:
        return forecast(none_kept, False, decided=False)
    if proposal.country == inp.target_country:
        return forecast((), False, decided=True)
    if proposal.country is not None:
        (adjustments,) = _convert(inp, client, foods, found, (SourceCountry(proposal.country, "stated"),))
        return forecast(adjustments, changes_text(adjustments), decided=True)
    tried = tuple(
        SourceCountry(c, "stated")
        for c in language_countries(language)
        if c in foods.countries and c != inp.target_country
    )
    if not tried:
        # The language's only country is the cook's own (Spanish for a cook in ES): nothing could change.
        return forecast(None, False, decided=False)
    converted = _convert(inp, client, foods, found, tried)
    return forecast(None, any(changes_text(a) for a in converted), decided=True)
