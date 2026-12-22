"""
recipeparser/core/fixed_measures.py — old measures of one agreed size, written in grams before a translation.

A Dutch "pond" is 500 g, and its translation, "pound", is read as 454 g; an "ons" is 100 g, and "ounce" 28 g. The
numbers check compares numbers and never units, so it would let either pass. So an amount in one of these measures is
restated in grams in the text that is translated, and in the text its translation is checked against. The original
the cook can open is stored untouched.

Only a word that means one size to everyone who writes it is here. "Kopje", "Tasse", "tasse" and "taza" are not:
sources give a kopje 150 or 240 ml and a Tasse 125 to 250 ml. A French "livre" is 500 g in France and 454 g in Canada,
so it is restated only where the source states its country. An amount this module does not understand is left alone.

Sizes: pond 500 g and ons 100 g, Wikipedia, "Cooking weights and measures"; Pfund 500 g, GNU Units 3.15 and UN/ECE
Recommendation 20 (M86); etto 100 g, GNU Units 3.15. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, FrozenSet, Mapping, Optional

from recipeparser.core.number_words import NUMBER_WORDS

#: Where a "livre" is half a kilo.
_METRIC_LIVRE = frozenset({"FR", "BE", "CH", "LU", "MC"})
#: The columns restated. A title is a name ("Pfundstopf", "Een pond liefde").
_NOT_RESTATED = frozenset({"title"})


@dataclass(frozen=True)
class _Measures:
    """What one language writes: its measures, each a pattern and its grams, and the words around an amount."""

    sizes: Mapping[str, int]
    halves: Mapping[str, Fraction]  #: phrases of a half or a quarter, written before the measure
    articles: str
    joins: str  #: what stands between the ends of a range
    adjectives: Mapping[str, str]  #: "een ruim pond": kept, before the grams
    after: Mapping[str, Fraction]  #: "un etto e mezzo": the part written after the measure
    regions: Optional[FrozenSet[str]] = None  #: the countries whose measure this is, where countries differ


_HALF, _QUARTER, _THREE_QUARTERS = Fraction(1, 2), Fraction(1, 4), Fraction(3, 4)

_LANGUAGES: Dict[str, _Measures] = {
    "nl": _Measures(
        sizes={r"pond(?:en|je|jes)?": 500, r"ons(?:en|je|jes)?": 100},
        halves={"een half": _HALF, "half": _HALF, "een kwart": _QUARTER, "kwart": _QUARTER,
                "driekwart": _THREE_QUARTERS, "drie kwart": _THREE_QUARTERS, "anderhalf": Fraction(3, 2),
                "tweeënhalf": Fraction(5, 2), "twee en een half": Fraction(5, 2), "drieënhalf": Fraction(7, 2)},
        articles="een|één", joins="tot|à|a|of",
        adjectives={w: w for w in ("ruim", "goed", "krap", "klein", "flink", "dik")},
        after={"en een half": _HALF},
    ),
    "de": _Measures(
        sizes={r"(?:pfund|pfd\.?)": 500},
        halves={"ein halbes": _HALF, "halbes": _HALF, "ein viertel": _QUARTER, "viertel": _QUARTER,
                "dreiviertel": _THREE_QUARTERS, "drei viertel": _THREE_QUARTERS, "anderthalb": Fraction(3, 2),
                "eineinhalb": Fraction(3, 2), "zweieinhalb": Fraction(5, 2)},
        articles="ein", joins="bis|oder",
        adjectives={"gutes": "gut", "knappes": "knapp", "gut": "gut", "knapp": "knapp"},
        after={},
    ),
    "it": _Measures(
        sizes={r"ett[oi]": 100},
        halves={"mezzo": _HALF, "mezz'": _HALF, "un": Fraction(1)},
        articles="un", joins="o|a", adjectives={}, after={"e mezzo": _HALF},
    ),
    "fr": _Measures(
        sizes={r"livres?": 500},
        halves={"une demi-": _HALF, "demi-": _HALF, "une demi": _HALF, "un quart de": _QUARTER},
        articles="une", joins="à|ou", adjectives={"bonne": "bonne", "petite": "petite"}, after={"et demie": _HALF},
        regions=_METRIC_LIVRE,
    ),
}

_GLYPHS = {g: Fraction(unicodedata.numeric(g)).limit_denominator(8) for g in "½¼¾⅓⅔⅛⅜⅝⅞"}
_GLYPH = f"[{''.join(_GLYPHS)}]"
# "1", "1,5", "1 1/2", "1½", "½", "3/4": at most three digits, for a longer number before a measure is a year or a sum.
_FIGURE = rf"(?<![\d.,/])(?:\d{{1,3}}(?:[.,]\d{{1,2}})?(?:\s*{_GLYPH}|\s+[1-7]/[2-8])?|[1-7]/[2-8]|{_GLYPH})"


def _figure_value(text: str) -> Fraction:
    """A figure as ``_FIGURE`` writes it."""
    total = Fraction(0)
    for glyph, value in _GLYPHS.items():
        if glyph in text:
            total, text = value, text.replace(glyph, "")
    for part in text.replace(",", ".").split():
        total += Fraction(part)
    return total


class _Restater:
    """One language's restatement, its patterns compiled once."""

    def __init__(self, language: str, measures: _Measures) -> None:
        self._m = measures
        words = {w: n for w, n in NUMBER_WORDS[language].counts.items() if 2 <= n <= 12}
        self._words: Dict[str, Fraction] = {
            **{w: Fraction(n) for w, n in words.items()}, **measures.halves,
            **{a: Fraction(1) for a in measures.articles.split("|")},
        }
        word = "|".join(re.escape(w) for w in sorted(self._words, key=len, reverse=True))
        amount = rf"(?:{_FIGURE}|\b(?:{word}))"
        adjective = "|".join(sorted(measures.adjectives, key=len, reverse=True)) or r"(?!)"
        size = "|".join(f"(?P<u{i}>{pattern})" for i, pattern in enumerate(measures.sizes))
        after = "|".join(re.escape(a) for a in measures.after) or r"(?!)"
        joins = measures.joins
        self._pattern = re.compile(
            rf"(?:(?P<low>{amount})(?P<join>\s*[-–]\s*|\s+(?:{joins})\s+))?(?P<high>{amount})\s*"
            rf"(?:(?P<adjective>{adjective})\s+)?(?:{size})(?![^\W\d_])(?:\s+(?P<after>{after})\b)?"
            # "een pond of twee" is about two, and "vijf pond sterling" is money.
            rf"(?!\s+(?:{joins})\s+(?:\d|(?:{word})\b)(?!\s*(?:{'|'.join(measures.sizes)})))(?!\s+sterling)",
            re.IGNORECASE,
        )
        self._sizes = list(measures.sizes.values())

    def _value(self, text: str) -> Fraction:
        found = self._words.get(text.lower())
        return _figure_value(text) if found is None else found

    def _grams(self, match: "re.Match[str]") -> str:
        size = next(s for i, s in enumerate(self._sizes) if match[f"u{i}"])
        high = self._value(match["high"]) + (self._m.after[match["after"].lower()] if match["after"] else 0)
        ends = [high] if match["low"] is None else [self._value(match["low"]), high]
        if len(ends) == 2 and not ends[0] < ends[1]:
            return match.group(0)
        written = [str(round(end * size)) for end in ends]
        adjective = f"{self._m.adjectives[match['adjective'].lower()]} " if match["adjective"] else ""
        return f"{adjective}{(match['join'] or '').join(written)} g"

    def restate(self, text: str) -> str:
        restated = self._pattern.sub(self._grams, unicodedata.normalize("NFC", text))
        return _SAID_TWICE.sub(r"\1", restated)


# "1 pond (500 g)", "500 gram (1 pond)": the same weight, now written twice.
_GRAM_WORDS = r"(?:g|gr|gram|gramm|grammi|grammes)\b\.?"
_SAID_TWICE = re.compile(
    rf"((\d+)\s*{_GRAM_WORDS})\s*\((?:ca\.?|circa|ongeveer|etwa|environ)?\s*\2\s*{_GRAM_WORDS}\)", re.IGNORECASE)
_RESTATERS = {language: _Restater(language, measures) for language, measures in _LANGUAGES.items()}


def restate_fixed_measures(original: Dict[str, Any], language: str, region: Optional[str]) -> Dict[str, Any]:
    """
    ``original``, a recipe's source-text columns, with every amount in a measure of one agreed size written in grams
    ("1 pond gehakt" is "500 g gehakt"). ``region`` is the country its source states, or None. A language without such
    measures, or a country that sizes them otherwise, gives the columns back as they came.
    """
    measures = _LANGUAGES.get(language)
    if measures is None or (measures.regions is not None and region not in measures.regions):
        return original
    restate = _RESTATERS[language].restate

    def column(name: str, value: Any) -> Any:
        if name in _NOT_RESTATED:
            return value
        if isinstance(value, str):
            return restate(value)
        if isinstance(value, list):
            return [restate(item) if isinstance(item, str) else item for item in value]
        return value

    return {name: column(name, value) for name, value in original.items()}
