"""
recipeparser/core/fixed_measures.py — old measures of one agreed size, written in grams before a translation.

A Dutch "pond" is 500 g, and its translation, "pound", is read as 454 g; an "ons" is 100 g, and "ounce" 28 g. The
numbers check compares numbers and never units, so it would let either pass. So an amount in one of these measures is
restated in grams in the text that is translated, and in the text its translation is checked against. The original
the cook can open is stored untouched.

Only a word that means one size to everyone who writes it is here. "Kopje", "Tasse", "tasse" and "taza" are not:
sources give a kopje 150 or 240 ml and a Tasse 125 to 250 ml. A French "livre" is 500 g in France and 454 g in Canada,
so it is restated only where the source states its country.

An amount is understood whole or left alone: with a figure, a fraction or another weight beside it that it does not
account for ("2 demi-livres", "1 livre 1/2", "1 pond (450 g)"), restating a part of it would write a wrong weight.

Sizes: pond 500 g and ons 100 g, Wikipedia, "Cooking weights and measures"; Pfund 500 g, GNU Units 3.15 and UN/ECE
Recommendation 20 (M86); etto 100 g, GNU Units 3.15. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional

from recipeparser.core.number_words import NUMBER_WORDS

#: Where a "livre" is half a kilo.
_METRIC_LIVRE = frozenset({"FR", "BE", "CH", "LU", "MC"})
#: The columns restated. A title is a name ("Pfundstopf", "Een pond liefde").
_NOT_RESTATED = frozenset({"title"})
#: The only columns a "livre" is restated in: it is also a book, which a headnote speaks of ("les deux livres de …").
_LIVRE_COLUMNS = frozenset({"ingredient_lines", "direction_steps"})


@dataclass(frozen=True)
class _Measures:
    """What one language writes: its measures, each a pattern and its grams, and the words around an amount."""

    sizes: Mapping[str, int]
    halves: Mapping[str, Fraction]  #: phrases of a half or a quarter, written before the measure
    also: str  #: "and", as "2 en een half pond" writes it
    articles: str
    joins: str  #: what stands between the ends of a range
    adjectives: Mapping[str, str]  #: "een ruim pond": kept, before the grams
    after: Mapping[str, Fraction]  #: "un etto e mezzo": the part written after the measure
    regions: Optional[FrozenSet[str]] = None  #: the countries whose measure this is, where countries differ


_HALF, _QUARTER, _THREE_QUARTERS = Fraction(1, 2), Fraction(1, 4), Fraction(3, 4)

_LANGUAGES: Dict[str, _Measures] = {
    "nl": _Measures(
        sizes={r"pond(?:en|je|jes)?": 500, r"ons(?:en|je|jes)?": 100},
        halves={"1 half": _HALF, "1 kwart": _QUARTER,
                "een half": _HALF, "één half": _HALF, "half": _HALF, "een kwart": _QUARTER, "kwart": _QUARTER,
                "driekwart": _THREE_QUARTERS, "drie kwart": _THREE_QUARTERS, "anderhalf": Fraction(3, 2),
                "tweeënhalf": Fraction(5, 2), "twee en een half": Fraction(5, 2), "drieënhalf": Fraction(7, 2)},
        also="en", articles="een|één", joins="tot|à|a|of",
        adjectives={w: w for w in ("ruim", "goed", "krap", "klein", "flink", "dik")},
        after={},
    ),
    "de": _Measures(
        sizes={r"(?:pfund|pfd\.?)": 500},
        halves={"1 halbes": _HALF, "ein halbes": _HALF, "halbes": _HALF, "ein viertel": _QUARTER, "viertel": _QUARTER,
                "dreiviertel": _THREE_QUARTERS, "drei viertel": _THREE_QUARTERS, "anderthalb": Fraction(3, 2),
                "eineinhalb": Fraction(3, 2), "zweieinhalb": Fraction(5, 2)},
        also="und", articles="ein", joins="bis|oder",
        adjectives={"gutes": "gut", "knappes": "knapp", "gut": "gut", "knapp": "knapp"},
        after={},
    ),
    "it": _Measures(
        sizes={r"ett[oi]": 100},
        halves={"un mezzo": _HALF, "mezzo": _HALF, "mezz'": _HALF, "un": Fraction(1)},
        also="e", articles="un|uno", joins="o|a", adjectives={}, after={"e mezzo": _HALF},
    ),
    "fr": _Measures(
        sizes={r"livres?": 500},
        halves={"1 demi-": _HALF,
                "une demi-": _HALF, "demi-": _HALF, "une demi": _HALF, "un quart de": _QUARTER},
        also="et", articles="une", joins="à|ou",
        adjectives={"bonne": "bonne", "petite": "petite"}, after={"et demie": _HALF},
        regions=_METRIC_LIVRE,
    ),
}

_GLYPHS = {g: Fraction(unicodedata.numeric(g)).limit_denominator(8) for g in "½¼¾⅓⅔⅛⅜⅝⅞"}
_GLYPH = f"[{''.join(_GLYPHS)}]"
# "1", "1,5", "1 1/2", "1½", "½", "3/4": at most three digits, for a longer number before a measure is a year or a sum.
_FIGURE = rf"(?<![\d.,/])(?:\d{{1,3}}(?:[.,]\d{{1,2}})?(?:\s*{_GLYPH}|\s+[1-7]/[2-8])?|[1-7]/[2-8]|{_GLYPH})"


_FRACTION = rf"(?:[1-7]/[2-8]|{_GLYPH})"


def _any(words: Iterable[str]) -> str:
    """``words`` as a regex alternation, the longest first; one that matches nothing where there are none."""
    return "(?:" + ("|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) or r"(?!)") + ")"


def _figure_value(text: str) -> Fraction:
    """A figure as ``_FIGURE`` writes it."""
    total = Fraction(0)
    for glyph, value in _GLYPHS.items():
        if glyph in text:
            total, text = value, text.replace(glyph, "")
    for part in text.replace(",", ".").split():
        total += Fraction(part)
    return total


_GRAM_WORDS = r"(?:g|gr|gram|gramm|grammi|grammes)\b\.?"
_WEIGHT = r"(\d+(?:[.,]\d+)?)\s*(gram(?:m|mi|mes)?|gr|g|kilo|kg)\b"
_ABOUT = r"(?:[=±~≈]\s*)?(?:(?:ca|circa|ong|ongeveer|etwa|rund|ungefähr|environ|env)\b\.?)?\s*"
_ENDS_AT = rf"{_ABOUT}(?:\d+(?:[.,]\d+)?\s*[-–]\s*)?{_WEIGHT}"  # a weight, or the last of a range
# "1 pond (450 g)", "1-2 pond (450-900 g)"; and after the food only alone in its bracket: "1 pond gehakt (450 g)" is
# the pound's weight, and "1 pond prei (250 g schoongemaakt)" the cleaned leek's.
_WEIGHT_AFTER = re.compile(rf"\s*[(/=]\s*{_ENDS_AT}", re.IGNORECASE)
_WEIGHT_AFTER_FOOD = re.compile(
    rf"\s*(?:[^\W\d_]+(?:-[^\W\d_]+)*\s+){{1,4}}\(\s*{_ENDS_AT}\.?\s*\)", re.IGNORECASE)
_WEIGHT_BEFORE = re.compile(rf"(?<![\d.,]){_WEIGHT}\.?\s*[(/=]\s*{_ABOUT}$", re.IGNORECASE)


class _Restater:
    """One language's restatement, its patterns compiled once."""

    def __init__(self, language: str, measures: _Measures) -> None:
        self._m = measures
        whole = {w: Fraction(n) for w, n in NUMBER_WORDS[language].counts.items() if 2 <= n <= 12}
        whole.update({a: Fraction(1) for a in measures.articles.split("|")})
        self._words: Dict[str, Fraction] = {**whole, **measures.halves}
        # "2 en een half", "zwei und ein halbes", "1 en 1/2"
        self._mixed = re.compile(
            rf"(?P<whole>\d{{1,2}}|{_any(whole)})\s+{measures.also}\s+(?P<part>{_any(measures.halves)}|{_FRACTION})",
            re.IGNORECASE)
        mixed = self._mixed.pattern.replace("?P<whole>", "?:").replace("?P<part>", "?:")
        amount = rf"(?:(?<![\w.,/]){mixed}|{_FIGURE}|\b{_any(self._words)})"
        unit = rf"(?:{'|'.join(measures.sizes)})(?![^\W\d_])"
        size = "|".join(f"(?P<u{i}>{pattern})" for i, pattern in enumerate(measures.sizes))
        self._pattern = re.compile(
            rf"(?:(?P<low>{amount})(?P<join>\s*[-–]\s*|\s+(?:{measures.joins})\s+))?(?P<high>{amount})\s*"
            rf"(?:(?P<adjective>{_any(measures.adjectives)})\s+)?(?:{size})(?![^\W\d_])"
            # "un etto e mezzo di speck", but "2 etti e mezzo limone" is half a lemon
            rf"(?:\s+(?P<after>{_any(measures.after)})(?=\s+d[ie']|\s*(?:[,.;)]|$)))?",
            re.IGNORECASE,
        )
        # What makes the amount another than the one matched: a number before it ("2 demi-livres"), a fraction after it
        # ("1 livre 1/2"), another end of a loose range ("een pond of twee"), or a word that is no measure's.
        numbers = _any({*NUMBER_WORDS[language].counts, *self._words})
        self._before = re.compile(
            rf"(?:\d|{_GLYPH}|\b{numbers})(?:\s+{measures.also}\s+|\s*[-–/]\s*|\s+)?$", re.IGNORECASE)
        self._after = re.compile(
            rf"\s*(?:{measures.also}\s+)?(?:{_FRACTION}|{_any(measures.after)}\b"
            r"|(?:[^\W\d_]+ )?(?:quart[oi]?s?|viertel|kwart)\b"
            # "1 pond en een half", but not "2 ons en een half ei" nor "1 pond half-om-half gehakt"
            r"|(?:een |ein |une? )?(?:half|halbes|demie?|mezz[oa])(?=\s+d[ie']|\s*(?:[^\w\s-]|$)))"
            r"|\s+sterling\b|\s+de (?:cuisine|recettes)\b", re.IGNORECASE)
        self._loose = re.compile(rf"\s+(?:{measures.joins})\s+{amount}(?P<unit>\s*{unit})?", re.IGNORECASE)
        self._sizes = list(measures.sizes.values())

    def _value(self, text: str) -> Fraction:
        found = self._words.get(text.lower())
        if found is not None:
            return found
        mixed = self._mixed.fullmatch(text)
        return self._value(mixed["whole"]) + self._value(mixed["part"]) if mixed else _figure_value(text)

    def _stands_alone(self, match: "re.Match[str]", weights: FrozenSet[int]) -> bool:
        """Whether the text around ``match`` leaves its amount as matched."""
        before, after = match.string[:match.start()], match.string[match.end():]
        loose = self._loose.match(after)
        if self._before.search(before) or self._after.match(after) or (loose and not loose["unit"]):
            return False
        beside = _WEIGHT_AFTER.match(after) or _WEIGHT_AFTER_FOOD.match(after) or _WEIGHT_BEFORE.search(before)
        # "1 pond (450 g)" is a pound, not a pond.
        return beside is None or round(_figure_value(beside[1]) * (1000 if beside[2][0] in "kK" else 1)) in weights

    def _grams(self, match: "re.Match[str]") -> str:
        size = next(s for i, s in enumerate(self._sizes) if match[f"u{i}"])
        high = self._value(match["high"]) + (self._m.after[match["after"].lower()] if match["after"] else 0)
        ends = [high] if match["low"] is None else [self._value(match["low"]), high]
        grams = [round(end * size) for end in ends]
        if (len(ends) == 2 and not ends[0] < ends[1]) or not self._stands_alone(match, frozenset(grams)):
            return match.group(0)
        adjective = f"{self._m.adjectives[match['adjective'].lower()]} " if match["adjective"] else ""
        return f"{adjective}{(match['join'] or '').join(map(str, grams))} g"

    def restate(self, text: str) -> str:
        plain = unicodedata.normalize("NFC", text).replace("\u2044", "/")
        restated = self._pattern.sub(self._grams, plain)
        return text if restated == plain else _SAID_TWICE.sub(r"\1", restated)


# "1 pond (500 g)", "500 gram (1 pond)": the same weight, now written twice.
_SAID_TWICE = re.compile(
    rf"(?<![\d.,])((\d+)\s*{_GRAM_WORDS})\s*\((?:ca\.?|circa|ongeveer|etwa|environ)?\s*"
    rf"\2\s*{_GRAM_WORDS}\)", re.IGNORECASE)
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
        if name in _NOT_RESTATED or (language == "fr" and name not in _LIVRE_COLUMNS):
            return value
        if isinstance(value, str):
            return restate(value)
        if isinstance(value, list):
            return [restate(item) if isinstance(item, str) else item for item in value]
        return value

    return {name: column(name, value) for name, value in original.items()}
