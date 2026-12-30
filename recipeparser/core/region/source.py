"""The source country: whose words a recipe is written in.

The stated region and the text's own spelling and vocabulary are weighed in ``settle``. The text is
counted here in code and the model is not asked the country, so the answer is the same every run.
"""
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from recipeparser import config
from recipeparser.core.region.table import FoodTable, fold_name

Basis = Literal["stated", "agreed", "text", "unknown"]

_LANGUAGE_COUNTRIES: dict[str, tuple[str, ...]] = {
    "fr": ("FR", "BE", "CH", "CA"),
    "de": ("DE", "AT", "CH"),
    "it": ("IT", "CH"),
    "es": ("ES",),
    "nl": ("NL", "BE"),
    "en": ("US", "GB", "CA", "AU", "IE", "NZ"),
}


@dataclass(frozen=True)
class SourceCountry:
    """The country a recipe is from, or ``None``, and what says so."""

    country: str | None
    basis: Basis

    @property
    def allows_amounts(self) -> bool:
        """Whether an amount may change: a country read from the text alone permits renames only."""
        return self.basis in ("stated", "agreed")


_UNKNOWN = SourceCountry(None, "unknown")


@dataclass(frozen=True)
class Evidence:
    """Where a recipe's source country came from: the reasons given with the cook's question."""

    stated: str | None
    measures: str | None
    votes: dict[str, int]

    def as_json(self) -> dict[str, Any]:
        return {"stated": self.stated, "measures": self.measures, "votes": dict(self.votes)}


def evidence(
    source_region: str | None,
    source_region_from: Literal["stated", "measures"] | None,
    votes: Mapping[str, int],
) -> Evidence:
    """The reasons for one recipe. A region the cook set is neither stated nor read from measures."""
    return Evidence(
        stated=source_region if source_region_from == "stated" else None,
        measures=source_region if source_region_from == "measures" else None,
        votes=dict(votes),
    )


def text_votes(text: str, table: FoodTable) -> dict[str, int]:
    """Each country's matches of the confirmed English evidence in ``text``; one with none is left out."""
    folded = fold_name(text)
    votes: dict[str, int] = {}
    for entry in table.evidence:
        if entry.status != "confirmed":
            continue
        found = sum(1 for _ in re.finditer(entry.pattern, folded, re.IGNORECASE))
        if found:
            for country in entry.countries:
                votes[country] = votes.get(country, 0) + found
    return votes


def text_country(votes: Mapping[str, int]) -> tuple[str, ...]:
    """The countries sharing the top score, if it reaches ``REGION_MIN_TEXT_VOTES``; else none."""
    top = max(votes.values(), default=0)
    if top < config.REGION_MIN_TEXT_VOTES:
        return ()
    return tuple(sorted(country for country, score in votes.items() if score == top))


def language_countries(language: str) -> tuple[str, ...]:
    """The table's countries that write in ``language``; none for a language it does not know."""
    return _LANGUAGE_COUNTRIES.get(language, ())


def settle(
    source_region: str | None,
    source_region_from: Literal["stated", "measures"] | None,
    language: str,
    text_choice: tuple[str, ...],
    table: FoodTable,
) -> SourceCountry:
    """The source country: the first rule that applies.

    ``source_region_from`` is ``None`` where the cook set the region. ``text_choice`` counts for English only.
    """
    if language != "en":
        text_choice = ()
    if source_region is not None:
        if source_region not in table.countries:
            return _UNKNOWN
        if source_region_from != "measures":
            return SourceCountry(source_region, "stated")
        # Measuring words alone are not enough: the text has to say the same country.
        if text_choice == (source_region,):
            return SourceCountry(source_region, "agreed")
        return _UNKNOWN
    if len(text_choice) == 1:
        return SourceCountry(text_choice[0], "text")
    return _UNKNOWN
