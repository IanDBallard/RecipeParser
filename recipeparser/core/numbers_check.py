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
# The horizontal spaces (Unicode Zs): the only whitespace that joins words into one number.
_SPACES = "\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
# A hyphen between two letters, with no space on either side ("quatre-vingt-dix"): it joins, as a space.
_JOINING_HYPHEN = re.compile(r"(?<=[^\W\d_])[-\u2010\u2011](?=[^\W\d_])")
# What ends a run of words that may make one number: anything but letters and horizontal spaces, once a joining
# hyphen is a space. "deux cents. Vingt", "deux cents\nVingt" and "deux cents - vingt" write 200 and 20, never 220.
_RUN_BREAK = re.compile(rf"[^\w{_SPACES}]|[\d_]")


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
    Only words parted by horizontal spaces, or by a hyphen between two letters, make one number: a line break, a
    tab, a spaced hyphen, any other mark, or a figure, ends it.
    """
    runs = _RUN_BREAK.split(_JOINING_HYPHEN.sub(" ", text))
    return [v for run in runs for v in _run_values(_words(run), language)]


def _run_values(words: List[str], language: str) -> List[float]:
    """``_word_values`` of one run of words."""
    table, _, _ = _phrases(language)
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


@lru_cache(maxsize=None)
def _glued_pieces(language: str) -> FrozenSet[str]:
    """The pieces a glued number of ``language`` is made of: its one-word cardinals, large stems and joiners."""
    lang = NUMBER_WORDS[language]
    return frozenset({w for w in lang.cardinals if " " not in w and "-" not in w} | lang.large_stems | lang.joiners)


@lru_cache(maxsize=4096)
def _unread_glued_number(word: str, language: str) -> bool:
    """
    Whether ``word`` is a number glued from ``language``'s pieces, holding a hundred or a thousand stem, that its
    table does not hold ("hundertundfünfzig", "zehntausendzwei"). A word that only holds a stem ("centimètres",
    "milanese", "suficiente") is no number: it must be made of pieces whole.
    """
    lang = NUMBER_WORDS[language]
    if word in lang.cardinals or not any(stem in word for stem in lang.large_stems):
        return False
    pieces = _glued_pieces(language)
    made = [True] + [False] * len(word)  # made[k]: word[:k] is made of pieces
    for end in range(1, len(word) + 1):
        made[end] = any(made[start] and word[start:end] in pieces for start in range(end))
    return made[-1]


def _guarded(texts: Sequence[str], language: str) -> bool:
    """
    Whether any of ``texts`` writes a glued number ``language``'s table misses: the guard for whatever the table
    still lacks, so a value read on neither side cannot change unseen.
    """
    return any(_unread_glued_number(w, language) for text in texts for w in _words(text))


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
        if written != translated or _guarded(ours[column], src.language) or _guarded(theirs[column], dst.language):
            refused.append(column)
    return refused
