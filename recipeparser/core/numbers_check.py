"""
recipeparser/core/numbers_check.py — the numbers check of a translation, and the languages translated (D3).

Column by column, every value the translation writes must be one the original writes, and every value the
original writes must appear in the translation, as often; figures and number words count on both sides, each side read
under its own convention. The check refuses and never repairs. It reads exactly, one value per number written,
apart from ``unmatched_numbers``' reader, which over-counts on purpose. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Sequence, Tuple

from recipeparser.core.convention import Convention
from recipeparser.core.number_words import NUMBER_WORDS
from recipeparser.core.numbers import counted_values, exact_figure_values, writes_decimal_comma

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


def _phrase_at(words: List[str], i: int, language: str) -> Optional[Tuple[str, int]]:
    """The longest phrase of ``language``'s table that starts at ``words[i]``, and where it ends; else None."""
    table, _, longest = _phrases(language)
    for size in range(min(longest, len(words) - i), 0, -1):
        phrase = " ".join(words[i:i + size])
        if phrase in table:
            return phrase, i + size
    return None


def _cardinal_at(words: List[str], i: int, language: str) -> Optional[Tuple[float, int]]:
    """
    The whole number the words from ``words[i]`` spell, and where it ends; None where they start with no cardinal.
    A cardinal before a plural fraction is their product ("tre quarti" 3/4); a number before the word for a hundred
    or a thousand, smaller than it, is their product ("deux cents" 200, "dos mil" 2000); and a round hundred or
    thousand takes the smaller number that follows as its sum ("trois cent cinquante" 350, "mil quinientos" 1500).
    """
    lang = NUMBER_WORDS[language]
    table, cardinals, _ = _phrases(language)
    found = _phrase_at(words, i, language)
    if found is None or found[0] not in cardinals:
        return None
    phrase, i = found
    value = table[phrase]
    if i < len(words) and words[i] in lang.plural_fractions:
        return value * lang.fractions[words[i]], i + 1
    while i < len(words) and lang.cardinals.get(words[i]) in (100, 1000) and value < lang.cardinals[words[i]]:
        value, i = value * lang.cardinals[words[i]], i + 1
    if value >= 100 and value % 100 == 0:
        rest = _cardinal_at(words, i, language)
        if rest is not None and rest[0] == int(rest[0]) and rest[0] < (1000 if value % 1000 == 0 else 100):
            value, i = value + rest[0], rest[1]
    return value, i


def _word_values(text: str, language: str) -> List[float]:
    """
    Every number ``text`` spells in ``language``, one value each: the longest phrase wins ("quatre-vingt-dix" is 90
    alone, never 4, 20 and 10), and a cardinal reads with the words that make one number with it (``_cardinal_at``).
    """
    table, _, _ = _phrases(language)
    words = _words(text)
    values: List[float] = []
    i = 0
    while i < len(words):
        cardinal = _cardinal_at(words, i, language)
        if cardinal is not None:
            values.append(cardinal[0])
            i = cardinal[1]
            continue
        found = _phrase_at(words, i, language)
        if found is None:
            i += 1
            continue
        values.append(table[found[0]])
        i = found[1]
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
    ``translation`` (read under ``dst``), in the original's order. A column's values are counted: "2 eggs, 2 yolks"
    is not the original's "2 uova, 3 tuorli" though every value is present on both sides. Each item of a list
    column is read alone, so no two items join into one number. Columns that differ between the two raise
    ValueError, as does a convention with no language or no number words: the caller hands over the same
    source-text columns on both sides.
    """
    if set(original) != set(translation):
        raise ValueError(f"the columns differ: {sorted(original)} against {sorted(translation)}")
    ours = {k: _column_texts(k, v) for k, v in original.items()}
    theirs = {k: _column_texts(k, v) for k, v in translation.items()}
    read_ours, read_theirs = _side_reader(ours, src), _side_reader(theirs, dst)
    refused: List[str] = []
    for column in original:
        written = sum((counted_values(text, src, read_ours) for text in ours[column]), Counter())
        translated = sum((counted_values(text, dst, read_theirs) for text in theirs[column]), Counter())
        if written != translated:
            refused.append(column)
    return refused
