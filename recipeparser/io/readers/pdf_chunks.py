"""Join a PDF's pages into chunks the model can take, cut where a recipe starts when the page shows it."""
from __future__ import annotations

import re
from typing import List, NamedTuple, Sequence, Tuple

from recipeparser.io.readers.epub import split_large_chunk

_PAGE_BREAK = "\n\n"
_IMAGE_MARK = re.compile(r"^\[IMAGE: [^\]]+\]$", re.MULTILINE)


class PdfPage(NamedTuple):
    """A page's text, and its headings as ``(characters from the text's end, rank)``: marks are added at its start."""

    text: str
    headings: Tuple[Tuple[int, int], ...] = ()


class _Piece(NamedTuple):
    """Text that is never cut unless it is over the limit by itself: from a page's start or a heading to the next."""

    text: str  # with the break that parts it from the piece before
    rank: int  # its heading's, or 0 where a page only starts
    marks: str  # the page's image marks, for a chunk that starts here inside the page


def chunk_pages(pages: Sequence[PdfPage], max_chars: int) -> List[str]:
    """
    The pages' text in chunks of at most ``max_chars``.

    A chunk ends at the most prominent heading in the second half of what it could hold, the last of those that are
    equal: a book's recipe titles outrank the headings inside a recipe. With no heading there it ends with a page.
    """
    pieces = [piece for page in pages for piece in _pieces(page)]
    chunks: List[str] = []
    start = 0
    while start < len(pieces):
        lengths = [len(pieces[start].marks)]  # lengths[k] is the chunk's with k pieces
        for piece in pieces[start:]:
            if lengths[-1] + len(piece.text) > max_chars:
                break
            lengths.append(lengths[-1] + len(piece.text))
        held = len(lengths) - 1
        if held == 0:
            chunks += split_large_chunk(pieces[start].text.strip(), max_chars)
            start += 1
            continue
        end = start + held
        if end < len(pieces):
            late = [start + k for k in range(1, held + 1) if lengths[k] >= max_chars / 2] or [end]
            end = max(late, key=lambda k: (pieces[k].rank, k))
        chunks.append((pieces[start].marks + "".join(piece.text for piece in pieces[start:end])).strip())
        start = end
    return [chunk for chunk in chunks if chunk]


def _pieces(page: PdfPage) -> List[_Piece]:
    text = page.text
    marks = "".join(mark + "\n" for mark in _IMAGE_MARK.findall(text))
    starts = {0: 0}
    for from_end, rank in page.headings:
        at = len(text) - from_end
        if not _IMAGE_MARK.sub("", text[:at]).strip():
            at = 0  # the page opens with it
        starts[at] = max(rank, starts.get(at, 0))
    order = sorted(starts)
    return [
        _Piece(
            ("" if at else _PAGE_BREAK) + text[at:until],
            starts[at],
            marks if at else "",
        )
        for at, until in zip(order, [*order[1:], len(text)])
    ]
