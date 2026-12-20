"""
recipeparser/core/numbers_check.py — the numbers check of a translation, and the languages translated (D3).

Column by column, every value the translation writes must be one the original writes, and every value the
original writes must appear in the translation; figures and number words count on both sides, each side read
under its own convention. The check refuses and never repairs. It reads exactly, one value per number written,
apart from ``unmatched_numbers``' reader, which over-counts on purpose. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, List, Sequence, Tuple

from recipeparser.core.convention import Convention
from recipeparser.core.number_words import NUMBER_WORDS
from recipeparser.core.numbers import exact_figure_values, present_values, writes_decimal_comma

#: The languages a recipe is translated from and to: one configuration list (Claude's call; the owner can change it).
TRANSLATABLE: tuple[str, ...] = ("en", "fr", "de", "it", "es")

# Whole words, letters in any script; a hyphen parts words, so "vingt-cinq" and "vingt cinq" read alike.
_WORD = re.compile(r"[^\W\d_]+")


def translatable(language: str) -> bool:
    """Whether a recipe in ``language`` can be translated: the language is listed and its number words are read."""
    return language in TRANSLATABLE and language in NUMBER_WORDS


def _words(text: str) -> List[str]:
    return _WORD.findall(unicodedata.normalize("NFC", text).lower())


@lru_cache(maxsize=None)
def _phrases(language: str) -> Tuple[Dict[str, float], FrozenSet[str], int]:
    """
    ``language``'s cardinals, counts and fractions, each spelled as its words joined by one space; which of them are
    cardinals; and the most words a phrase holds.
    """
    lang = NUMBER_WORDS[language]
    # English spells its compounds ("twenty-five") only among its counts; every other entry's counts are cardinals.
    cardinals = {" ".join(_words(w)): float(n) for w, n in [*lang.counts.items(), *lang.cardinals.items()]}
    table = {**cardinals, **{" ".join(_words(w)): f for w, f in lang.fractions.items()}}
    return table, frozenset(cardinals), max(len(p.split()) for p in table)


def _word_values(text: str, language: str) -> List[float]:
    """
    Every number ``text`` spells in ``language``, one value each: the longest phrase wins ("quatre-vingt-dix"
    is 90 alone, never 4, 20 and 10), a cardinal before a plural fraction is their product ("tre quarti" 3/4), and a
    cardinal below a hundred before the word for a hundred or a thousand is their product ("deux cents" 200).
    """
    lang = NUMBER_WORDS[language]
    table, cardinals, longest = _phrases(language)
    words = _words(text)
    values: List[float] = []
    i = 0
    while i < len(words):
        for size in range(min(longest, len(words) - i), 0, -1):
            phrase = " ".join(words[i:i + size])
            if phrase in table:
                break
        else:
            i += 1
            continue
        value, i = table[phrase], i + size
        following = words[i] if i < len(words) else ""
        if phrase in cardinals:
            if following in lang.plural_fractions:
                value, i = value * lang.fractions[following], i + 1
            elif value < 100 and following in lang.cardinals and lang.cardinals[following] in (100, 1000):
                value, i = value * lang.cardinals[following], i + 1
        values.append(value)
    return values


def _column_texts(column: str, value: Any) -> Sequence[str]:
    """
    A column's texts: a string is one, a list of strings each of its items, and None none (a null column writes no
    values, as "" and [] do). Any other value raises TypeError.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise TypeError(f"column {column!r} is neither a string nor a list of strings: {value!r}")


def _side_reader(texts: Dict[str, Sequence[str]], conv: Convention) -> Callable[[str, Convention], List[float]]:
    """The exact reader of one side, under its convention, with its decimal-comma decision made over all its text."""
    if conv.language is None or conv.language not in NUMBER_WORDS:
        raise ValueError(f"the numbers check reads only a language with number words, not {conv.language!r}")
    language = conv.language
    seen = writes_decimal_comma("\n".join(t for column in texts.values() for t in column))

    def read(text: str, c: Convention) -> List[float]:
        return exact_figure_values(text, c, seen) + _word_values(text, language)

    return read


def numbers_refused(
    original: Dict[str, Any], translation: Dict[str, Any], src: Convention, dst: Convention,
) -> List[str]:
    """
    The source-text columns whose values differ either way between ``original`` (read under ``src``) and
    ``translation`` (read under ``dst``), in the original's order. Each item of a list column is read alone, so no
    two items join into one number. Columns that differ between the two raise ValueError, as does a convention with
    no language or no number words: the caller hands over the same source-text columns on both sides.
    """
    if set(original) != set(translation):
        raise ValueError(f"the columns differ: {sorted(original)} against {sorted(translation)}")
    ours = {k: _column_texts(k, v) for k, v in original.items()}
    theirs = {k: _column_texts(k, v) for k, v in translation.items()}
    read_ours, read_theirs = _side_reader(ours, src), _side_reader(theirs, dst)
    refused: List[str] = []
    for column in original:
        written = {v for text in ours[column] for v in present_values(text, src, read_ours)}
        translated = {v for text in theirs[column] for v in present_values(text, dst, read_theirs)}
        if written != translated:
            refused.append(column)
    return refused
