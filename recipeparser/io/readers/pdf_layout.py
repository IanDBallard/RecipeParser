"""Where a PDF page's lines stand and how large they are, whatever the page measures."""
from __future__ import annotations

from typing import Any, Dict, List, NamedTuple

import pymupdf  # type: ignore[import-untyped]  # PyMuPDF


class Line(NamedTuple):
    """A line as the PDF holds it. Every measure is a share of the page's height: a scan's page can be any size."""

    index: int
    text: str
    left: float
    right: float
    top: float
    bottom: float
    size: float


def page_lines(page: Any) -> List[Line]:
    """The page's lines in the order ``get_text()`` gives them; their texts, a newline after each, are its text."""
    height = page.rect.height or 1.0
    found = [line for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
             for line in block.get("lines", [])]
    return [
        Line(
            index,
            "".join(span["text"] for span in line["spans"]),
            *(line["bbox"][side] / height for side in (0, 2, 1, 3)),
            _size(line["spans"]) / height,
        )
        for index, line in enumerate(found)
    ]


def _size(spans: Any) -> float:
    """The size most of the line's letters are in: a scan's stray mark can be read as one huge glyph."""
    counts: Dict[float, int] = {}
    for span in spans:
        counts[span["size"]] = counts.get(span["size"], 0) + len(letters(span["text"]))
    return max(counts, key=lambda size: (counts[size], size), default=0.0)


def letters(text: str) -> str:
    """The text's letters alone, without case, so spaced small caps ("B I R D S") match "Birds"."""
    return "".join(c for c in text.casefold() if c.isalpha())
