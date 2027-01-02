"""
recipeparser/core/unreadable_amounts.py — the amounts a source gives only as a symbol that is no number.

Some PDF fonts draw a fraction in the place of another character: the page shows "1/2 c. flour" and its text says
"¥ c. flour" (#354, #355). Which fraction a symbol stands for cannot be told from the text, so nothing here guesses:
it says which figures of an ingredient line stand where the source has such a symbol. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, NamedTuple, Optional, Tuple

from recipeparser.core.convention import Convention
from recipeparser.core.numbers import figures_written, plain_figures

#: A measure a fraction is written before. A symbol right before one, where the amount belongs, is taken for an amount.
_MEASURE = (
    r"(?:c|cups?|tsps?|teaspoons?|tbsps?|tbs|tablespoons?|ozs?|ounces?|lbs?|pounds?|pts?|pints?|qts?|quarts?|"
    r"gallons?|inch(?:es)?|sticks?)\b"
)
#: Symbols that stand before a word in ordinary text and are never an amount.
_ORDINARY = frozenset("°©®™")
#: Box drawing, shapes, ticks and dingbats: a bullet, or a box to tick.
_SHAPES = range(0x2500, 0x27C0)
#: How many of the words after an amount tell its line from another, and the fewest that do.
_RUN_WORDS, _LEAST_WORDS = 3, 2
_WORD = re.compile(r"[^\W_]+")


class _Amount(NamedTuple):
    figure: str
    words: Tuple[str, ...]  # the words after it


def _may_be_an_amount(char: str) -> bool:
    """Whether ``char`` is one no recipe writes alone before a measure: "¥", "∏", "ø", a private-use character.

    An accented letter is not ("à", "ó" and "è" are words), nor is a letter of another script.
    """
    if char.isascii() or char in _ORDINARY or ord(char) in _SHAPES:
        return False
    category = unicodedata.category(char)
    if category.startswith("L"):
        return not unicodedata.decomposition(char) and unicodedata.name(char, "").startswith("LATIN")
    return category.startswith("S") or category == "Co"


def _alone(chars: str) -> "re.Pattern[str]":
    """Any of ``chars`` outside a word: "¥ c.", "1¥ c."."""
    return re.compile(rf"(?<![^\W\d_])[{re.escape(chars)}](?![^\W\d_])|(?<=\d)[{re.escape(chars)}]")


class UnreadableAmounts:
    """The unreadable amounts of one source text, read under ``conv``."""

    def __init__(self, source_text: str, conv: Convention) -> None:
        self._conv = conv
        self._lines = [plain_figures(line) for line in source_text.splitlines()]
        text = "\n".join(self._lines)
        candidates = "".join(sorted({char for char in text if _may_be_an_amount(char)}))
        self._symbol: Optional["re.Pattern[str]"] = None
        if candidates:
            before_measure = re.compile(rf"({_alone(candidates).pattern})\s*-?\s*{_MEASURE}", re.IGNORECASE)
            symbols = "".join(sorted({match.group(1) for match in before_measure.finditer(text)}))
            if symbols:
                self._symbol = _alone(symbols)
        self._unreadable: List[Tuple[str, ...]] = []
        self._readable: List[_Amount] = []
        if self._symbol is None:
            return
        for index, line in enumerate(self._lines):
            for match in self._symbol.finditer(line):
                words = self._words_after(index, match.end())
                if len(words) >= _LEAST_WORDS:
                    self._unreadable.append(words)
            for figure, end in figures_written(line, conv):
                if not self._symbol.match(line, end):
                    self._readable.append(_Amount(figure, self._words_after(index, end)))

    def in_line(self, line: str) -> List[str]:
        """The figures of ingredient ``line`` that stand where the source has a symbol, and any symbol it copied."""
        if self._symbol is None:
            return []
        line = plain_figures(line)
        found = [match.group(0) for match in self._symbol.finditer(line)]
        for figure, end in figures_written(line, self._conv):
            words = tuple(_words(line[end:]))
            for run in self._unreadable:
                if words[:len(run)] == run and not self._reads(figure, run):
                    found.append(figure)
                    break
        return found

    def _reads(self, figure: str, run: Tuple[str, ...]) -> bool:
        """Whether the source also writes ``figure`` itself before these words."""
        return any(a.figure == figure and a.words[:len(run)] == run for a in self._readable)

    def _words_after(self, index: int, start: int) -> Tuple[str, ...]:
        """The words after an amount, to the end of its line, or of the next where the line ends too soon to tell."""
        assert self._symbol is not None
        words: List[str] = []
        for rest in [self._lines[index][start:], *self._lines[index + 1:index + 3]]:
            readable = self._symbol.split(rest, maxsplit=1)
            words += _words(readable[0])
            if len(words) >= _LEAST_WORDS or len(readable) > 1:
                break
        return tuple(words[:_RUN_WORDS])


def _words(text: str) -> List[str]:
    return [word.casefold() for word in _WORD.findall(text)]
