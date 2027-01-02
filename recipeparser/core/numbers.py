"""
recipeparser/core/numbers.py — the numbers a text writes, by value (verbatim-ingestion D2, D3).

Pure: no I/O, no imports from recipeparser.io or recipeparser.adapters. durations.py keeps its own
fraction table because Cayenne's TypeScript twin mirrors it; this one is separate so that neither
contract moves when the other does.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from functools import lru_cache
from typing import Callable, Iterable, List, Set, Tuple

from recipeparser.core.convention import Convention, figure_pattern, figures
from recipeparser.core.number_words import NUMBER_WORDS, LanguageWords

# Every vulgar-fraction glyph, with a leading space so "1½" reads "1 1/2" — the one rewrite the
# extract prompt permits (D1). The fraction slash (U+2044) becomes a plain "/".
_FRACTIONS = {
    "½": " 1/2", "⅓": " 1/3", "⅔": " 2/3", "¼": " 1/4", "¾": " 3/4",
    "⅕": " 1/5", "⅖": " 2/5", "⅗": " 3/5", "⅘": " 4/5", "⅙": " 1/6", "⅚": " 5/6",
    "⅐": " 1/7", "⅛": " 1/8", "⅜": " 3/8", "⅝": " 5/8", "⅞": " 7/8", "⅑": " 1/9", "⅒": " 1/10",
}
# Superscript and subscript digits ("¹⁄₂", an EPUB's or a font's typeset fraction) are digits.
_SCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "0123456789" * 2)
#: A written figure, point decimals only: "1 1/2", "3/4", "250", "1.5". The words reader (``measure_words``) reads
#: its sizes in brackets with it.
NUMBER = re.compile(r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?")
# A comma between digits that ends a figure after one or two of them ("1,5 dl" is how a Swedish writer puts 1.5):
# the text writes a decimal comma, so where its region is unknown its three-digit groups are decimals too (D3).
_A_DECIMAL_COMMA = re.compile(r"\d,\d{1,2}(?!\d|[.,]\d)")
# A figure with a comma or a point in it, and one as a writer whose decimal mark is a point groups it.
_MARKED_FIGURE = re.compile(r"\d+(?:[.,]\d+)+")
_POINT_GROUPS = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")

# Old books spell their numbers ("HALF AN OUNCE", "A THIRD PART"), and D2 is a presence check by
# value, so a number word in the SOURCE states that value (``number_words``). The lines side still reads
# numerals only.
# Whole words only, letters in any script: "often" never yields "ten", nor "tenía".
_WORD = re.compile(r"[^\W\d_]+")


def _normalise(text: str) -> str:
    text = text.translate(_SCRIPT_DIGITS)
    for glyph, ascii_ in _FRACTIONS.items():
        text = text.replace(glyph, ascii_)
    return re.sub(r"\s+", " ", text.replace("⁄", "/"))


@lru_cache(maxsize=None)
def _number(conv: Convention) -> "re.Pattern[str]":
    """A written number under ``conv``: a mixed number, a fraction, or one figure (``convention.figure_pattern``)."""
    return re.compile(rf"\d+\s+\d+/\d+|\d+/\d+|{figure_pattern(conv)}")


def _comma_seen(text: str) -> bool:
    return _A_DECIMAL_COMMA.search(text) is not None


def _value(token: str) -> float:
    parts = token.split()
    if len(parts) == 2:
        return _value(parts[0]) + _value(parts[1])
    if "/" in token:
        num, den = token.split("/", 1)
        return float(num) / float(den) if float(den) else math.nan
    return float(token)


def _tokens(text: str, conv: Convention) -> List[str]:
    return _number(conv).findall(_normalise(text))


def _readings(token: str, conv: Convention, comma_seen: bool) -> List[float]:
    """
    Every value a written number gives. A mixed number counts whole and then as its two parts; a figure each
    reading of each figure it holds (``convention.figures``: two only where the language is unknown).
    """
    if "/" not in token:
        return [v for readings in figures(token, conv, comma_seen) for v in readings]
    values = [_value(token)]
    parts = token.split()
    if len(parts) == 2:
        values.extend(_value(p) for p in parts)
    return values


def plain_figures(text: str) -> str:
    """``text`` with each fraction glyph and script digit in plain figures, and each run of white space one space."""
    return _normalise(text)


def figures_written(plain: str, conv: Convention) -> List[Tuple[str, int]]:
    """Each number of a ``plain_figures`` text as it is written ("1 1/2"), and where it ends."""
    return [(match.group(0), match.end()) for match in _number(conv).finditer(plain)]


def written_values(text: str, conv: Convention) -> List[float]:
    """
    Every number ``text`` writes, by value, in order, read under ``conv``. A mixed number counts whole and then
    as its two parts, because collapsing whitespace can join a whole ("Serves 4") to the fraction that began
    the next line ("½ cup"). Whether the text writes a decimal comma is read from ``text`` itself.
    """
    normalised = _normalise(text)
    return _values(normalised, conv, _comma_seen(normalised))


def _values(normalised: str, conv: Convention, seen: bool) -> List[float]:
    """``written_values`` of a normalised text, with whether a decimal comma is seen given (``seen``)."""
    return [v for token in _number(conv).findall(normalised) for v in _readings(token, conv, seen)]


def writes_decimal_comma(text: str) -> bool:
    """Whether ``text`` writes a decimal comma ("1,5 dl"): then, region unknown, its three-digit groups are too."""
    return _comma_seen(_normalise(text))


def writes_non_group_comma(text: str) -> bool:
    """
    Whether ``text`` writes a comma between digits that a writer whose decimal mark is a point never writes: any but
    groups of three after one to three digits ("1,500", "12,000.5"). "1,5 kg", "1,50", "1,5000" and "1234,567" are.
    """
    return any("," in f and not _POINT_GROUPS.fullmatch(f) for f in _MARKED_FIGURE.findall(_normalise(text)))


def exact_figures(text: str, conv: Convention, comma_seen: bool) -> Tuple[str, List[Tuple[int, int, List[float]]]]:
    """
    ``text`` normalised, and every number it writes in figures: where the number starts and ends in the normalised
    text, and its values, one each, read under ``conv``. A mixed number is its whole alone ("1 1/2" is 1.5, never 1
    and 1/2), a figure its one reading. The numbers check's reader (D3), apart from ``unmatched_numbers``'
    over-counting one. ``comma_seen`` is ``writes_decimal_comma`` of the whole text the figures belong to. A
    convention with no language raises ValueError: a figure would have two readings.
    """
    if conv.language is None:
        raise ValueError("the exact reader needs a language: under an unknown one a figure has two readings")
    normalised = _normalise(text)
    found: List[Tuple[int, int, List[float]]] = []
    for match in _number(conv).finditer(normalised):
        token, values = match.group(0), []
        for readings in ((_value(token),),) if "/" in token else figures(token, conv, comma_seen):
            if len(readings) != 1:
                raise ValueError(f"{token!r} has {len(readings)} readings under {conv}")
            values.append(readings[0])
        found.append((match.start(), match.end(), values))
    return normalised, found


def written_measures(text: str, conv: Convention) -> List[Tuple[float, str]]:
    """
    Every number ``text`` writes, by value, with the text that follows it up to the next number: where
    the writer put its unit. "1 ounce (about 1/3 packed cup)" gives (1.0, " ounce (about ") and
    (0.333..., " packed cup)"). A mixed number's parts share its text, as in written_values. REFINE
    reads it to hold the writer's second measure to its unit as well as its number (Fix Roadmap F-011).
    Read under ``conv``, as ``written_values``.
    """
    normalised = _normalise(text)
    seen = _comma_seen(normalised)
    found = list(_number(conv).finditer(normalised))
    measures: List[Tuple[float, str]] = []
    for i, match in enumerate(found):
        after = normalised[match.end():found[i + 1].start() if i + 1 < len(found) else len(normalised)]
        measures.extend((v, after) for v in _readings(match.group(0), conv, seen))
    return measures


# Source side only (final review I1). An EPUB reader's get_text(separator="\n") splits a typeset
# fraction ("1<sup>1</sup>&frasl;<sub>2</sub>", "<span>1</span>/<span>2</span>") into "1 1 / 2";
# the source is also read with a spaced slash between digits closed up.
_SPACED_SLASH = re.compile(r"(\d)\s*/\s*(\d)")
# PDF text drops the superscript of "1¹⁄₂", leaving "11/2": a numerator of two or more digits whose
# last digit over the denominator is a proper fraction is also read as whole + fraction.
_RUN_TOGETHER = re.compile(r"^(\d+)(\d)/(\d+)$")


def close_fractions(text: str) -> str:
    """``text`` normalised, with the spaces round a slash between digits closed up: "1 1 / 2" is "1 1/2"."""
    return _SPACED_SLASH.sub(r"\1/\2", _normalise(text))


def _source_values(text: str, conv: Convention, seen: bool) -> List[float]:
    """
    Every number the source writes, by value: the plain reading of written_values, unioned with a
    reading whose spaced slashes are closed up, and each run-together "AB/C" also as A + B/C. A
    union, so "Serves 4 / 6" still states 4 and 6.
    """
    normalised = _normalise(text)
    collapsed = close_fractions(text)
    values = _values(normalised, conv, seen)
    if collapsed != normalised:
        values += _values(collapsed, conv, seen)
    for token in _tokens(normalised, conv) + _tokens(collapsed, conv):
        run = _RUN_TOGETHER.match(token)
        if run and 0 < int(run.group(2)) < int(run.group(3)):
            values.append(float(run.group(1)) + int(run.group(2)) / int(run.group(3)))
    return values


def _word_values(text: str, lang: LanguageWords) -> List[float]:
    """
    Every number ``text`` spells as a word of ``lang``, by value. Each word counts alone, and a compound
    also yields its whole: "two thirds" 2/3, "two hundred" 200, "twenty-five" 25, "half a dozen" 6.
    "a"/"an" alone is never 1.
    """
    cardinals, fractions = lang.cardinals, lang.fractions
    words = _WORD.findall(text.lower())
    values: List[float] = []
    for i, word in enumerate(words):
        following = words[i + 1] if i + 1 < len(words) else ""
        if word in cardinals:
            n = cardinals[word]
            values.append(float(n))
            if following in lang.plural_fractions:
                values.append(n * fractions[following])
            if following == "hundred":
                values.append(n * 100.0)
            if word in lang.tens and 1 <= cardinals.get(following, 0) <= 9:
                values.append(float(n + cardinals[following]))
        elif word in fractions:
            values.append(fractions[word])
            after_article = words[i + 2] if following in ("a", "an") and i + 2 < len(words) else ""
            if "dozen" in (following, after_article):
                values.append(fractions[word] * 12)
    return values


def _word_tables(conv: Convention) -> Tuple[LanguageWords, ...]:
    """The number words a text under ``conv`` is read with: its language's, or every language's where it is unknown."""
    if conv.language is None:
        return tuple(NUMBER_WORDS.values())
    own = NUMBER_WORDS.get(conv.language)
    return (own,) if own is not None else ()


def _over_counted(text: str, conv: Convention, seen: bool) -> List[float]:
    """
    ``unmatched_numbers``' source reader, which over-counts on purpose: ``_source_values`` (a mixed number gives
    its whole and its parts), and the number words of ``_word_tables`` ("twenty-five" gives 20, 5 and 25).
    ``seen`` is whether the source or the lines write a decimal comma.
    """
    return _source_values(text, conv, seen) + [v for lang in _word_tables(conv) for v in _word_values(text, lang)]


Reader = Callable[[str, Convention], Iterable[float]]


def present_values(text: str, conv: Convention, reader: Reader) -> Set[float]:
    """Every value ``reader`` reads in ``text`` under ``conv``, to four places: what a presence check compares."""
    return {round(v, 4) for v in reader(text, conv) if not math.isnan(v)}


def counted_values(text: str, conv: Convention, reader: Reader) -> "Counter[float]":
    """
    Every value ``reader`` reads in ``text`` under ``conv``, to four places, with how often it is read: what the
    numbers check compares, where ``present_values`` gives a presence check only whether each value is there.
    """
    return Counter(round(v, 4) for v in reader(text, conv) if not math.isnan(v))


def unmatched_numbers(source_text: str, lines: Iterable[str], conv: Convention) -> List[str]:
    """
    The numbers ``lines`` write that ``source_text`` never does, as each line writes them (D2).

    A presence check by value, not an alignment: a number the source writes anywhere passes, so a
    converted number that happens to occur elsewhere is missed. It catches rewriting in general;
    the extract prompt's verbatim rule stays the first defence. The source's number words count by
    value ("HALF AN OUNCE" states 0.5); a line's words are not checked. A fraction the source
    typesets ("1 1 / 2" from an EPUB, "11/2" from a PDF) is also read as the writer meant it.

    Both sides are read under ``conv``; where the language is unknown a three-digit group is read both ways
    (D3), and a line's figure passes when either reading is the source's.
    """
    lines = list(lines)
    # One decision for both sides: a verbatim line must read as its source does.
    seen = _comma_seen(_normalise("\n".join([source_text, *lines])))
    source = present_values(source_text, conv, lambda text, c: _over_counted(text, c, seen))
    missing: List[str] = []
    for line in lines:
        for token in _tokens(line, conv):
            if "/" not in token:
                if not all(any(round(v, 4) in source for v in r) for r in figures(token, conv, seen)):
                    missing.append(token)
                continue
            if round(_value(token), 4) in source:
                continue
            parts = token.split()
            if len(parts) == 2 and all(round(_value(p), 4) in source for p in parts):
                continue
            missing.append(token)
    return missing
