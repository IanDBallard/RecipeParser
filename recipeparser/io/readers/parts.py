"""
recipeparser/io/readers/parts.py — a long text read in parts that overlap, so that no recipe is lost to a cut.

Where one recipe ends and the next begins depends on how a book is laid out, and a cut in the wrong place parted a
recipe from its name (#337). So nothing here looks for that place. Each part also holds the text around it, and a
recipe is taken from the part it stands in (``core/placing.py``): one that a cut falls in is whole there.
"""
from __future__ import annotations

from typing import List, NamedTuple, Optional, Tuple

from recipeparser.config import CHUNK_MARGIN_CHARS, MAX_CHUNK_CHARS
from recipeparser.io.readers.epub import split_large_chunk


class Part(NamedTuple):
    text: str
    own: Optional[Tuple[int, int]] = None  # the stretch of ``text`` whose recipes are this part's; None: all of it


def overlapping_parts(text: str, max_chars: int = MAX_CHUNK_CHARS, margin: int = CHUNK_MARGIN_CHARS) -> List[Part]:
    """``text`` whole when it fits, else in parts of at most ``max_chars``, each with ``margin`` of text around it."""
    if len(text) <= max_chars:
        return [Part(text)]
    margin = min(margin, max_chars // 4)  # a part's own text is never less than half of it
    spans: List[Tuple[int, int]] = []
    at = 0
    for core in split_large_chunk(text, max_chars - 2 * margin):
        start = text.index(core, at)
        at = start + len(core)
        spans.append((start, at))
    owned = [0, *(_quiet_place(text, before, after, margin) for before, after in zip(spans, spans[1:])), len(text)]
    parts = []
    for (start, end), first, last in zip(spans, owned, owned[1:]):
        opens = _line_start(text, max(0, start - margin), start)
        closes = _line_end(text, end, min(len(text), end + margin))
        parts.append(Part(text[opens:closes], (first - opens, last - opens)))
    return parts


def _quiet_place(text: str, before: Tuple[int, int], after: Tuple[int, int], margin: int) -> int:
    """
    Where, near the cut between two spans, one part's recipes end and the next one's begin: after the longest line.
    That line is prose, so the first lines of an ingredient list, by which a recipe is placed, are not parted.
    """
    reach = margin // 5
    low = max(before[1] - reach, sum(before) // 2)
    high = min(after[0] + reach, sum(after) // 2)
    best, longest, start = after[0], 0, low
    while start < high:
        end = text.find("\n", start)
        if end == -1 or end >= high:
            break
        if end - start > longest:
            best, longest = end + 1, end - start
        start = end + 1
    return best


def _line_start(text: str, low: int, high: int) -> int:
    """The first line start in ``text[low:high]``, or ``high`` when no line starts there."""
    if low == 0:
        return 0
    at = text.find("\n", low - 1, high)
    return high if at == -1 else at + 1


def _line_end(text: str, low: int, high: int) -> int:
    """The last line end in ``text[low:high]``, or ``low`` when no line ends there."""
    if high == len(text):
        return high
    at = text.rfind("\n", low, high + 1)
    return low if at == -1 else at
