"""What counts as a heading by its shape on the page (RecipeParser #311)."""
from __future__ import annotations

from typing import List, Sequence, Tuple

import pymupdf  # PyMuPDF

from recipeparser.io.readers.pdf_headings import headings
from recipeparser.io.readers.pdf_layout import Line, page_lines

BODY = 0.012
PROSE = "stir the flour and the sugar in a large bowl until all of it is smooth"


def _page(*rows: Tuple[str, float, float]) -> List[Line]:
    """Lines one under another, each ``(text, size against the body, width)``."""
    lines = []
    top = 0.1
    for index, (text, size, width) in enumerate(rows):
        lines.append(Line(index, text, 0.1, 0.1 + width, top, top + BODY * size, BODY * size))
        top += BODY * size * 1.3
    return lines


def _found(lines: List[Line], before: Sequence[Line] = ()) -> List[str]:
    opens = headings(lines, BODY, before)
    return [line.text for line in lines if line.index in opens]


def test_a_large_line_after_a_finished_paragraph_is_a_heading():
    page = _page((PROSE, 1, 0.6), ("and serve.", 1, 0.1), ("Baked Loaf", 2, 0.2), (PROSE, 1, 0.6))
    assert _found(page) == ["Baked Loaf"]


def test_a_large_line_that_breaks_into_a_sentence_is_not():
    # A photo's caption, printed between two lines of one step.
    page = _page((PROSE, 1, 0.6), (PROSE, 1, 0.6), ("A Fine Loaf", 2, 0.2), (PROSE, 1, 0.6))
    assert _found(page) == []


def test_nor_when_the_sentence_began_on_the_page_before():
    before = _page((PROSE, 1, 0.6), (PROSE, 1, 0.6))
    page = _page(("A Fine Loaf", 2, 0.2), (PROSE, 1, 0.6), (PROSE, 1, 0.6))
    assert _found(page) == ["A Fine Loaf"]
    assert _found(page, before) == []


def test_a_full_line_read_a_little_large_is_text():
    # A scan measures a line's size by its glyphs, so lines of one paragraph differ.
    wide = ("Toss on a floured board and roll it out", 1.3, 0.6)
    page = _page((PROSE, 1, 0.6), ("until smooth.", 1, 0.1), wide, (PROSE, 1, 0.6))
    assert _found(page) == []


def test_a_long_title_much_larger_than_the_text_is_a_heading():
    title = ("Baked Loaf with Seeds and Honey", 2, 0.6)
    page = _page((PROSE, 1, 0.6), ("until smooth.", 1, 0.1), title, (PROSE, 1, 0.6))
    assert _found(page) == ["Baked Loaf with Seeds and Honey"]


def test_a_line_is_as_large_as_most_of_its_letters():
    doc = pymupdf.open()
    page = doc.new_page()
    writer = pymupdf.TextWriter(page.rect)
    end = writer.append((60, 100), "|", fontsize=30)[1]
    writer.append((end.x + 1, 100), "Set up the grill for direct cooking", fontsize=9)
    writer.write_text(page)
    lines = page_lines(page)
    (line,) = [line for line in lines if "Set up" in line.text]
    assert "|" in line.text, "the fixture is one line of two sizes"
    assert round(line.size * page.rect.height) == 9


def test_no_line_of_a_caption_that_breaks_into_a_sentence_is_one():
    page = _page((PROSE, 1, 0.6), (PROSE, 1, 0.6), ("A Fine", 2, 0.2), ("Loaf", 2, 0.1), (PROSE, 1, 0.6))
    assert _found(page) == []


def test_a_paragraph_with_a_large_first_letter_is_text():
    first = Line(0, "S", 0.1, 0.13, 0.1, 0.1 + BODY * 3, BODY * 3)
    rest = Line(1, "tir the flour and the sugar", 0.14, 0.4, 0.1 + BODY, 0.1 + BODY * 2, BODY)
    under = [line._replace(index=line.index + 2, top=line.top + BODY * 2.3, bottom=line.bottom + BODY * 2.3)
             for line in _page((PROSE, 1, 0.6), (PROSE, 1, 0.6), (PROSE, 1, 0.6))]
    assert _found([first, rest, *under]) == []


def test_a_title_of_two_chinese_characters_is_a_heading():
    page = _page((PROSE, 1, 0.6), ("until smooth.", 1, 0.1), ("年糕", 2, 0.1), (PROSE, 1, 0.6))
    assert _found(page) == ["年糕"]


def test_a_sentence_ends_in_any_script():
    for end in ("。", "।", "۔", "؟"):
        page = _page((PROSE, 1, 0.6), (PROSE + end, 1, 0.6), ("Baked Loaf", 2, 0.2), (PROSE, 1, 0.6))
        assert _found(page) == ["Baked Loaf"], end
