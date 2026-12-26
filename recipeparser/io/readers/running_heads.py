"""Leave a PDF's running headers, footers and page numbers out of its text.

A cookbook prints its chapter's name at the top of every page. Read as text, that line is the
first on the page, and on a page that carries on a recipe it is the only one that looks like a
title: the model named a dozen half recipes of BBQ USA "Birds on the Barbecue" (#311).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

import pymupdf  # type: ignore[import-untyped]  # PyMuPDF

# A running line stands on at least this many pages, none further than _MAX_PAGE_GAP from the
# one before (left and right pages differ, and a photo page has none). The gap is what tells it
# from "Salt and pepper", which can top four pages of a book but not four neighbours.
_MIN_PAGES = 3
_MAX_PAGE_GAP = 4
# Points its height may differ by from one page to the next.
_SAME_HEIGHT = 5.0
# A header and a page number can stand on two rows, one outside the other.
_MAX_ROWS = 2
# A longer line is a line of prose, not a header.
_MAX_CHARS = 80


class _Line(NamedTuple):
    block: int
    line: int
    y: float
    text: str


def page_texts(doc: "pymupdf.Document") -> List[str]:
    """Each page's text without its running lines; a page that has none is ``page.get_text()`` as it is."""
    pages = [_lines(page) for page in doc]
    dropped: List[Set[_Line]] = [set() for _ in pages]
    for top in (True, False):
        looked_at = set(range(len(pages)))
        for _ in range(_MAX_ROWS):
            # The next row is looked at only where this one went, so a recipe's own second
            # line ("Serves four", under a title) is never taken for a running one.
            rows = {
                n: _edge_row([line for line in pages[n] if line not in dropped[n]], top) for n in looked_at
            }
            found = _running(rows)
            for n, lines in found.items():
                dropped[n].update(lines)
            looked_at = {n for n, lines in found.items() if len(lines) == len(rows[n])}
    return [
        "".join(line.text + "\n" for line in pages[n] if line not in dropped[n]) if dropped[n] else doc[n].get_text()
        for n in range(len(pages))
    ]


def _lines(page: Any) -> List[_Line]:
    """The page's lines in the order ``get_text()`` gives them, each with its height on the page."""
    return [
        _Line(b, i, line["bbox"][1], "".join(span["text"] for span in line["spans"]))
        for b, block in enumerate(page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"])
        for i, line in enumerate(block.get("lines", []))
    ]


def _edge_row(lines: List[_Line], top: bool) -> List[_Line]:
    """The lines of the page's outermost row that has any text."""
    written = [line for line in lines if line.text.strip()]
    if not written:
        return []
    edge = min(line.y for line in written) if top else max(line.y for line in written)
    return [line for line in written if abs(line.y - edge) <= _SAME_HEIGHT]


def _running(rows: Dict[int, List[_Line]]) -> Dict[int, List[_Line]]:
    """Of each page's edge row, the lines that repeat on its neighbours: the same words, or the page's number."""
    offsets: Dict[str, List[Tuple[int, _Line]]] = defaultdict(list)
    for n, row in rows.items():
        for line in row:
            for number in _end_numbers(line.text):
                offsets[str(number - n)].append((n, line))
    # Page numbers climb with the pages, so the difference stays the same.
    numbered = {(n, line): int(offset) for offset, seen in offsets.items() for n, line in _repeats(seen)}

    same_words: Dict[str, List[Tuple[int, _Line]]] = defaultdict(list)
    found: Dict[int, List[_Line]] = defaultdict(list)
    for n, row in rows.items():
        for line in row:
            offset = numbered.get((n, line))
            words = _words(line.text, None if offset is None else n + offset)
            if words == "":
                found[n].append(line)
            elif words is not None:
                same_words[words].append((n, line))
    for seen in same_words.values():
        for n, line in _repeats(seen):
            found[n].append(line)
    return found


def _end_numbers(text: str) -> List[int]:
    """The numbers a line starts and ends with, where a page number stands."""
    tokens = text.split()
    return [int(t) for t in {tokens[0], tokens[-1]} if t.isdecimal()] if tokens else []


def _words(text: str, page_number: Optional[int]) -> Optional[str]:
    """
    The line's letters, for comparing: without case or spaces, so small caps that come out as
    "B I R D S" match "Birds". Empty for a line that is only the page's number. None for a line
    with any other number ("Serves 4", "2 cups stock"), which is a recipe's own, and for prose.
    """
    tokens = text.split()
    if len(" ".join(tokens)) > _MAX_CHARS:
        return None
    if page_number is not None:
        for end in (0, -1):
            if tokens and tokens[end] == str(page_number):
                del tokens[end]
    joined = "".join(tokens)
    if any(c.isnumeric() for c in joined):
        return None
    letters = "".join(c for c in joined.casefold() if c.isalpha())
    return letters if letters or page_number is not None else None


def _repeats(seen: List[Tuple[int, _Line]]) -> List[Tuple[int, _Line]]:
    """Those of ``seen`` (in page order) that stand in a run of neighbouring pages, at one height."""
    kept: List[Tuple[int, _Line]] = []
    run: List[Tuple[int, _Line]] = []
    for n, line in sorted(seen):
        if run and (n - run[-1][0] > _MAX_PAGE_GAP or abs(line.y - run[-1][1].y) > _SAME_HEIGHT):
            kept += run if len({page for page, _ in run}) >= _MIN_PAGES else []
            run = []
        run.append((n, line))
    return kept + (run if len({page for page, _ in run}) >= _MIN_PAGES else [])
