"""The source country: whose words a recipe is written in.

The stated region, the text's own spelling and vocabulary, and the model's answer are weighed in
``settle``. The text is counted here in code, not asked of the model, so it is the same every run.
"""
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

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
    ai_choice: str | None,
    table: FoodTable,
) -> SourceCountry:
    """The source country: the first rule that applies.

    ``source_region_from`` is ``None`` where the cook set the region. ``ai_choice`` is ``None`` where the
    model said "unknown" or was under the confidence floor. ``text_choice`` counts for English only.
    """
    if language != "en":
        text_choice = ()
    if source_region is not None:
        if source_region not in table.countries:
            return _UNKNOWN
        if source_region_from != "measures":
            return SourceCountry(source_region, "stated")
        # Measuring words alone are not enough: the text or the model has to say the same country.
        if text_choice == (source_region,) or ai_choice == source_region:
            return SourceCountry(source_region, "agreed")
        return _UNKNOWN
    if len(text_choice) == 1 and ai_choice in (None, text_choice[0]):
        return SourceCountry(text_choice[0], "text")
    if len(text_choice) > 1 and ai_choice in text_choice:
        return SourceCountry(ai_choice, "text")
    if not text_choice and ai_choice in language_countries(language):
        return SourceCountry(ai_choice, "text")
    return _UNKNOWN
