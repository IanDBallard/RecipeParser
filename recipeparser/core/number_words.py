"""
recipeparser/core/number_words.py — the number words of recipe text, one table keyed by language (D3).

A language's entry holds every word its readers read as a number: the cardinals and fractions the numbers check
counts in a source, the tens and plural fractions that build a compound from them, and the counts from one to
ninety-nine that ``count_tokens`` wraps (Cayenne's domain/countWords.ts spells the same). Pure: no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

_ONES = [
    "", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _word(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])


@dataclass(frozen=True)
class LanguageWords:
    """The number words of one language."""

    cardinals: Mapping[str, int]  #: a word for a whole number, alone: "two", "twenty", "hundred", "dozen"
    fractions: Mapping[str, float]  #: a word for a fraction: "half", "thirds"
    tens: frozenset[str]  #: the cardinals a unit word may follow to make a compound ("twenty-five")
    plural_fractions: frozenset[str]  #: the fractions a cardinal may lead ("two thirds")
    counts: Mapping[str, int]  #: every number word from one to ninety-nine, as a count is written


_EN = LanguageWords(
    cardinals=MappingProxyType({
        "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
        "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
        "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
        "hundred": 100, "dozen": 12,
    }),
    fractions=MappingProxyType({
        "half": 1 / 2, "halves": 1 / 2, "third": 1 / 3, "thirds": 1 / 3,
        "quarter": 1 / 4, "quarters": 1 / 4, "fourth": 1 / 4, "fourths": 1 / 4,
        "eighth": 1 / 8, "eighths": 1 / 8,
    }),
    tens=frozenset({"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"}),
    plural_fractions=frozenset({"halves", "thirds", "quarters", "fourths", "eighths"}),
    counts={_word(n): n for n in range(1, 100)},
)

#: Every language whose number words are read, by its language code.
NUMBER_WORDS: Mapping[str, LanguageWords] = MappingProxyType({"en": _EN})
