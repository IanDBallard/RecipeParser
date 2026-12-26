"""Find where a cookbook's recipes start by the shape of the page, so a long PDF is cut between them (#311).

No word is looked for, since a cookbook can be in any language and call its parts anything. What a
title has in every layout is that it stands out: a short line, larger than the text or with white
space above and below it, that does not end like a sentence.
"""
from __future__ import annotations

from statistics import median
from typing import Dict, List, NamedTuple, Sequence

from recipeparser.io.readers.pdf_layout import Line, letters

# Letters a title has. Fewer is a step's number or a paragraph's drop capital; more is a sentence.
# A script without capitals, such as Chinese, can name a dish in two.
_MIN_LETTERS = 3
_MIN_LETTERS_NO_CASE = 2
_MAX_LETTERS = 60
# How much larger than the body a line is to stand out by its size alone.
_LARGER = 1.15
# How much larger a line as wide as the text is to be: a scan reads some full lines a little large.
_MUCH_LARGER = 1.5
# How far from its neighbours, in the page's own line spacing, a line is to stand out by white space.
_SET_OFF = 1.25
# A line narrower than this share of the page's full lines does not fill the column.
_SHORT = 0.8
# Sizes within a quarter of the body's are one rank: a scan's lines vary by as much.
_RANKS_PER_SIZE = 4
_SENTENCE_END = tuple(".!?…:。！？：।۔؟")
# A line that ends like this is a sentence, or a label over a recipe's own part ("Ingredients:").
_NOT_A_TITLE_END = (*_SENTENCE_END, *";,；，、،؛")


class _Row(NamedTuple):
    """The pieces of one printed line: a scan can break it at every word."""

    text: str
    first: int  # index of its first Line
    left: float
    right: float
    middle: float
    size: float


def body_size(pages: Sequence[Sequence[Line]]) -> float:
    """The size most of the book is set in."""
    counts: Dict[float, int] = {}
    for lines in pages:
        for line in lines:
            size = round(line.size, 4)
            counts[size] = counts.get(size, 0) + len(letters(line.text))
    half, seen = sum(counts.values()) / 2, 0
    for size in sorted(counts):
        seen += counts[size]
        if seen >= half:
            return size
    return 0.0


def headings(lines: Sequence[Line], body: float, before: Sequence[Line] = ()) -> Dict[int, int]:
    """
    The lines that open a heading, by ``Line.index``, each with its rank: how large it is against the body.

    A heading's rows (a title on three lines, the place name over it) are one heading, which opens at the first
    and ranks as the largest. A line that breaks into a sentence, as a photo's caption does, is none; ``before``
    is the page before, whose last sentence may run on to this one.
    """
    rows = _rows(lines)
    if not rows or not body:
        return {}
    steps = [b.middle - a.middle for a, b in zip(rows, rows[1:]) if b.middle > a.middle]
    leading = median(steps) if steps else 0.0
    full = _full_width(rows)
    page_before = _rows(before)
    runs_on = bool(page_before) and _runs_on(page_before[-1], _full_width(page_before))

    found: Dict[int, int] = {}
    opened = -1  # the row index of the heading being read, or -1
    for i, row in enumerate(rows):
        if i and opened < 0:
            # Each line of a caption that breaks into a sentence is as large as its first.
            runs_on = _runs_on(rows[i - 1], full) or (runs_on and rows[i - 1].size >= body * _LARGER)
        if runs_on or not _could_be_title(row.text):
            opened = -1
            continue
        short = row.right - row.left <= full * _SHORT
        larger = row.size >= body * (_LARGER if short else _MUCH_LARGER)
        set_off = (
            short
            and _gap(rows, i - 1, leading) >= _SET_OFF
            and _gap(rows, i, leading) >= _SET_OFF
        )
        if not (larger or set_off):
            opened = -1
            continue
        rank = max(1, round(row.size / body * _RANKS_PER_SIZE) - _RANKS_PER_SIZE + 1)
        if opened < 0 or not larger:
            opened = row.first
            found[opened] = rank
        else:
            found[opened] = max(found[opened], rank)
    return found


def _full_width(rows: Sequence[_Row]) -> float:
    """How wide a line that fills its column is, from the widest third of them."""
    return median(sorted((row.right - row.left for row in rows), reverse=True)[: max(1, len(rows) // 3)])


def _runs_on(row: _Row, full: float) -> bool:
    """Whether the row is a line of prose whose sentence the next line carries on."""
    text = row.text.rstrip("\"'”’)»]")
    fills = row.right - row.left > full * _SHORT
    return fills and len(letters(text)) >= _MIN_LETTERS and not text.endswith(_SENTENCE_END)


def _rows(lines: Sequence[Line]) -> List[_Row]:
    """Lines side by side joined into the row they print."""
    groups: List[List[Line]] = []
    for line in lines:
        if not line.text.strip():
            continue
        before = groups[-1][-1] if groups else None
        middle = (line.top + line.bottom) / 2
        if before and before.top < middle < before.bottom and before.top < line.bottom and line.left >= before.left:
            groups[-1].append(line)
        else:
            groups.append([line])
    return [
        _Row(
            " ".join(line.text.strip() for line in group),
            group[0].index,
            min(line.left for line in group),
            max(line.right for line in group),
            median((line.top + line.bottom) / 2 for line in group),
            _size(group),
        )
        for group in groups
    ]


def _size(group: Sequence[Line]) -> float:
    """The size of the piece with the most letters, not of a paragraph's large first one."""
    return max(group, key=lambda line: len(letters(line.text))).size


def _gap(rows: Sequence[_Row], above: int, leading: float) -> float:
    """The distance from row ``above`` to the next, in line spacings; a column's or page's edge is white space."""
    if above < 0 or above + 1 >= len(rows) or not leading:
        return _SET_OFF
    distance = rows[above + 1].middle - rows[above].middle
    return distance / leading if distance > 0 else _SET_OFF


def _could_be_title(text: str) -> bool:
    text = text.strip()
    first = next((c for c in text if c.isalnum()), "")
    least = _MIN_LETTERS_NO_CASE if text.lower() == text.upper() else _MIN_LETTERS
    return (
        least <= len(letters(text)) <= _MAX_LETTERS
        and first.isalpha()
        and not first.islower()
        and not text.endswith(_NOT_A_TITLE_END)
    )
