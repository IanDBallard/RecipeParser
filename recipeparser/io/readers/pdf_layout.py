"""Where a PDF page's lines stand, whatever the page measures."""
from __future__ import annotations

from typing import Any, List, NamedTuple

import pymupdf  # type: ignore[import-untyped]  # PyMuPDF


class Line(NamedTuple):
    """A line as the PDF holds it. ``top`` is a share of the page's height: a scan's page can be any size."""

    index: int
    text: str
    top: float


def page_lines(page: Any) -> List[Line]:
    """The page's lines in the order ``get_text()`` gives them; their texts, a newline after each, are its text."""
    height = page.rect.height or 1.0
    found = [line for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]
             for line in block.get("lines", [])]
    return [
        Line(index, "".join(span["text"] for span in line["spans"]), line["bbox"][1] / height)
        for index, line in enumerate(found)
    ]


def letters(text: str) -> str:
    """The text's letters alone, without case, so spaced small caps ("B I R D S") match "Birds"."""
    return "".join(c for c in text.casefold() if c.isalpha())
