"""Leave a PDF's running headers, footers and page numbers out of its text.

A cookbook prints its chapter's name at the top of every page. Read as text, that line is the
first on the page, and on a page that carries on a recipe it is the only one that looks like a
title: the model named a dozen half recipes of BBQ USA "Birds on the Barbecue" (#311).

A scanned book's text layer was read by a machine, so a header is not spelled the same on every
page ("Biros on the Barbecue") and does not stand at quite the same height.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from typing import Any, Dict, List, NamedTuple, Optional, Set, Tuple

import pymupdf  # type: ignore[import-untyped]  # PyMuPDF

# A running line stands on at least this many pages, none further than _MAX_PAGE_GAP from the
# one before (left and right pages differ, and a photo page has none). The gap is what tells it
# from "Salt and pepper", which can top four pages of a book but not four neighbours.
_MIN_PAGES = 3
_MAX_PAGE_GAP = 4
# Points two lines of one row may differ by in height, and a running line from one page to the
# next: a scanned page is not cropped or straightened exactly like its neighbour.
_SAME_ROW = 5.0
_SAME_HEIGHT = 36.0
# A header and a page number can stand on two rows, one outside the other.
_MAX_ROWS = 2
# A longer line is a line of prose, not a header.
_MAX_CHARS = 80
# How alike a misread header is to the one on a neighbouring page, and by how many letters their
# lengths may differ: "Gloriously Chilled Beef" is the header, "Gloriously Grilled Beef Tacos" a recipe.
_MISREAD_LIKENESS = 0.8
_MISREAD_LETTERS = 2
# Words beside the page number are the header, though a short section's name stands on one page
# only. That holds where at least this share of them repeat; in a booklet that numbers its
# recipes, one a page, the words beside the number are titles and none does.
_REPEATED_SHARE = 0.5
# A running line has its row to itself, save for a misread page number ("S56", "XXXVlll"). Any longer text
# left beside it is a line of the recipe that the scan broke in pieces.
_MISREAD_NUMBER_CHARS = 8

_FIRST_NUMBER = re.compile(r"^\s*[0-9]+(?:\s+[0-9]+)*(?=\s|$)")
_LAST_NUMBER = re.compile(r"(?<!\S)[0-9]+(?:\s+[0-9]+)*\s*$")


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
        worded: Set[int] = set()  # pages whose header or footer words have gone from this edge
        for _ in range(_MAX_ROWS):
            # The next row is looked at only where this one went, so a recipe's own second
            # line ("Serves four", under a title) is never taken for a running one. Under a
            # header's words only a page number is: "METHOD:" can open neighbouring pages too.
            rows = {
                n: _edge_row([line for line in pages[n] if line not in dropped[n]], top) for n in looked_at
            }
            found = _running(rows)
            for n, lines in found.items():
                if n in worded:
                    lines[:] = [line for line in lines if not _letters(line.text)]
                dropped[n].update(lines)
                if any(_letters(line.text) for line in lines):
                    worded.add(n)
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
    """The lines of the page's outermost row that has a letter or a digit, so a scan's speck is no row."""
    written = [line for line in lines if any(c.isalnum() for c in line.text)]
    if not written:
        return []
    edge = min(line.y for line in written) if top else max(line.y for line in written)
    return [line for line in written if abs(line.y - edge) <= _SAME_ROW]


def _running(rows: Dict[int, List[_Line]]) -> Dict[int, List[_Line]]:
    """Of each page's edge row, the lines that repeat on its neighbours: the same words, or the page's number."""
    offsets: Dict[str, List[Tuple[int, _Line]]] = defaultdict(list)
    for n, row in rows.items():
        for line in row:
            for number in _end_numbers(line.text):
                offsets[str(number - n)].append((n, line))
    # Page numbers climb with the pages, so the difference stays the same.
    numbered = {(n, line): int(offset) for offset, seen in offsets.items() for n, line in _repeats(seen)}

    numbered_pages = {n for n, _ in numbered}
    beside_number: List[Tuple[int, _Line]] = []
    beside_words: Counter[str] = Counter()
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
                if n in numbered_pages:
                    beside_number.append((n, line))
                    beside_words[words] += 1
    headers: List[Tuple[int, _Line]] = []
    for seen in same_words.values():
        headers += _repeats(seen)
    repeated = sum(count for count in beside_words.values() if count > 1)
    if beside_number and repeated / len(beside_number) >= _REPEATED_SHARE:
        headers += [seen for seen in beside_number if seen not in headers]
    for n, line in headers:
        found[n].append(line)
    for n, row in rows.items():
        near = [header for page, header in headers if 0 < abs(page - n) <= _MAX_PAGE_GAP]
        found[n] += [line for line in row if line not in found[n] and _is_misread(line, near)]
        if any(len(line.text.strip()) > _MISREAD_NUMBER_CHARS for line in row if line not in found[n]):
            found[n] = []
    return found


def _is_misread(line: _Line, headers: List[_Line]) -> bool:
    """Whether ``line`` is one of ``headers``, misread; its digits are not compared, a page number being misread too."""
    letters = _letters(line.text)
    return any(
        abs(line.y - header.y) <= _SAME_HEIGHT
        and abs(len(letters) - len(_letters(header.text))) <= _MISREAD_LETTERS
        and SequenceMatcher(None, letters, _letters(header.text), autojunk=False).ratio() >= _MISREAD_LIKENESS
        for header in headers
    )


def _letters(text: str) -> str:
    """The text's letters alone, without case, so spaced small caps ("B I R D S") match "Birds"."""
    return "".join(c for c in text.casefold() if c.isalpha())


def _end_numbers(text: str) -> List[int]:
    """The numbers a line starts and ends with, where a page number stands, its digits spaced or not ("2 3 6")."""
    return [int("".join(m.group().split())) for m in (_FIRST_NUMBER.match(text), _LAST_NUMBER.search(text)) if m]


def _words(text: str, page_number: Optional[int]) -> Optional[str]:
    """
    The line's letters, for comparing. Empty for a line that is only the page's number. None for a
    line with any other number ("Serves 4", "2 cups stock"), which is a recipe's own, and for prose.
    """
    if len(text.strip()) > _MAX_CHARS:
        return None
    if page_number is not None:
        for number in (_FIRST_NUMBER, _LAST_NUMBER):
            match = number.search(text)
            if match and int("".join(match.group().split())) == page_number:
                text = text[: match.start()] + text[match.end():]
    if any(c.isnumeric() for c in text):
        return None
    return _letters(text) if _letters(text) or page_number is not None else None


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
