"""PdfReader on a long PDF: running headers are left out, and a recipe is not cut at a page break.

RecipeParser #311: a long PDF was read one page at a time with its running header left in, so in
BBQ USA "Birds on the Barbecue" headed every page, became the title of a dozen half recipes, and
a recipe's directions went to its neighbour.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable, List, Optional, Tuple

import pymupdf  # PyMuPDF
import pytest

from recipeparser.config import MAX_CHUNK_CHARS
from recipeparser.io.readers.pdf import PdfReader

HEADER = "Birds on the Barbecue"
#: (y, text) of a line drawn on a page.
Line = Tuple[float, str]


def _name(n: int) -> str:
    """A different word for each page, with no number in it that could pass for the page's own."""
    return "Recipe " + chr(65 + n // 26) + chr(65 + n % 26)


def _body(page: int, first: str) -> List[Line]:
    """A page of text under ``first``; every line names its page, so none repeats."""
    filler = [f"Page {page} line {n}: baste the bird with butter and turn it over the coals." for n in range(40)]
    return [(60 + 16 * i, text) for i, text in enumerate([first, *filler])]


def _pdf(
    tmp_path: Path,
    pages: int,
    extra: Callable[[int], List[Line]],
    first: Optional[Callable[[int], str]] = None,
) -> str:
    doc = pymupdf.open()
    for n in range(pages):
        page = doc.new_page()
        # The header is drawn last: a PDF's text order need not be the page's order.
        for y, text in [*_body(n, first(n) if first else _name(n)), *extra(n)]:
            page.insert_text((60, y), text, fontsize=8)
    path = tmp_path / "book.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


def _text(path: str) -> str:
    """The document as its chunks give it: of overlapping ones, each its own stretch."""
    return "\n".join(chunk.text[slice(*(chunk.own or (None,)))] for chunk in PdfReader().read(path))


def test_a_recipe_across_a_page_break_of_a_long_pdf_stays_in_one_chunk(tmp_path):
    chunks = PdfReader().read(_pdf(tmp_path, 30, lambda n: []))
    # About 95,000 characters: a few full chunks, not thirty pages. They overlap, so no page break is a cut.
    assert 1 < len(chunks) <= 6
    assert all(len(c.text) <= MAX_CHUNK_CHARS for c in chunks)
    together = [n for n in range(29)
                if any(f"Page {n} line 39" in c.text and f"Page {n + 1} line 0" in c.text for c in chunks)]
    assert len(together) == 29


def test_no_page_is_lost_or_repeated_when_a_long_pdf_is_joined(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: []))
    assert [text.count(_name(n) + "\n") for n in range(30)] == [1] * 30


def test_a_running_header_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER)]))
    assert HEADER not in text
    assert text.count("Recipe ") == 30


def test_a_running_header_in_spaced_small_caps_is_left_out(tmp_path):
    spaced = "B I R D S O N T H e B a R B e C U E"
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, spaced if n == 7 else HEADER)]))
    assert spaced not in text


def test_a_running_header_on_every_other_page_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER if n % 2 else "BBQ USA")]))
    assert HEADER not in text and "BBQ USA" not in text


def test_a_running_footer_with_its_page_number_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(800, f"{HEADER} {357 + n}")]))
    assert HEADER not in text


def test_a_page_number_beside_or_outside_the_header_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(15, str(357 + n)), (30, HEADER)]))
    assert HEADER not in text
    assert not any(line.strip() == "365" for line in text.splitlines())


def test_a_header_line_that_names_a_recipe_in_the_page_keeps_the_recipe(tmp_path):
    # The words also stand in the body, away from the edge: only the header goes.
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER)] + ([(740, HEADER), (760, "Serves 6")] if n == 4 else [])))
    assert text.count(HEADER) == 1


def test_an_ingredient_line_that_tops_a_few_scattered_pages_is_kept(tmp_path):
    tops = {2, 11, 20, 28}
    text = _text(_pdf(tmp_path, 30, lambda n: [], first=lambda n: "Salt and pepper" if n in tops else _name(n)))
    assert text.count("Salt and pepper") == 4


def test_a_servings_line_that_tops_every_page_is_kept(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [], first=lambda n: "Serves 4"))
    assert text.count("Serves 4") == 30


def test_a_line_under_a_varying_title_is_kept(tmp_path):
    # One recipe a page, no header: the second line repeats at the same height and is the recipe's own.
    text = _text(_pdf(tmp_path, 30, lambda n: [(45, _name(n))], first=lambda n: "Serves four"))
    assert text.count("Serves four") == 30


def test_a_long_line_that_repeats_is_kept(tmp_path):
    prose = "Rinse the bird inside and out, blot it dry and season it inside and out with the salt and pepper."
    text = _text(_pdf(tmp_path, 30, lambda n: [], first=lambda n: prose))
    assert text.count(prose) == 30


# BBQ USA's text was read from a scan by a machine, which misread the header on some pages and
# spaced its letters on others. Each variant here became a recipe's title in the reporter's log.


def _with_misread(tmp_path: Path, header: str, misread: str) -> str:
    return _text(_pdf(tmp_path, 30, lambda n: [(30, misread if n % 7 == 3 else header)]))


@pytest.mark.parametrize("header, misread", [
    ("Birds on the Barbecue", "Biros on the Barbecue"),
    ("Going Whole Hog", "Coing Whole Hog"),
    ("Going Whole Hog", "G O I N G W H O L e O Q"),
    ("Gloriously Grilled Beef", "GLORIOUSLY CHILLED BEEF"),
    ("Going Whole Hog", "2 3 6 C O I N G W H O L e H O G"),
])
def test_a_misread_running_header_is_left_out(tmp_path, header, misread):
    text = _with_misread(tmp_path, header, misread)
    assert header not in text and misread not in text


@pytest.mark.parametrize("title", ["Gloriously Grilled Beef Tacos", "Grilled Beef Ribs"])
def test_a_title_that_only_resembles_the_header_is_kept(tmp_path, title):
    text = _with_misread(tmp_path, "Gloriously Grilled Beef", title)
    assert text.count(title) == 4


def test_a_page_number_with_spaced_digits_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, " ".join(str(357 + n)) + " " + HEADER)]))
    assert HEADER not in text


def test_a_running_header_that_drifts_in_height_is_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(24 + 7 * (n % 3), HEADER)]))
    assert HEADER not in text


def test_a_speck_above_the_header_does_not_hide_it(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER)] + ([(12, ".")] if n % 2 else [])))
    assert HEADER not in text


def test_a_section_name_beside_the_page_number_is_left_out_though_it_stands_once(tmp_path):
    # The Boston Cooking-School Cook Book: the book's name on the left page, the section's on the right.
    sections = {5: "BAKED STUFFED FISH", 7: "FRIED FISH", 9: "FRIED FISH"}
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, f"{160 + n} {sections.get(n, 'BOSTON COOK BOOK')}")]))
    assert "BAKED STUFFED FISH" not in text and "FRIED FISH" not in text


def test_the_titles_of_a_booklet_that_numbers_its_recipes_are_kept(tmp_path):
    # One recipe a page: its number climbs like a page number, but no title repeats.
    text = _text(_pdf(tmp_path, 30, lambda n: [], first=lambda n: f"{n + 1} {_name(n)}"))
    assert text.count("Recipe ") == 30


def test_a_word_of_a_broken_line_that_repeats_under_the_header_is_kept(tmp_path):
    # A scan's line can come out in pieces: "reserve" stood in the first line of three left pages.
    doc = pymupdf.open(_pdf(tmp_path, 30, lambda n: [(30, HEADER)]))
    for n in (10, 12, 14):
        doc[n].insert_text((400, 60), "reserve", fontsize=8)
    path = tmp_path / "broken.pdf"
    doc.save(str(path))
    text = _text(str(path))
    assert text.count("reserve") == 3
    assert HEADER not in text


def test_a_header_beside_a_misread_page_number_is_left_out(tmp_path):
    doc = pymupdf.open(_pdf(tmp_path, 30, lambda n: [(30, HEADER)]))
    for n in range(30):
        doc[n].insert_text((400, 30), "S56" if n == 9 else "XXXVlll" if n == 20 else str(147 + n), fontsize=8)
    path = tmp_path / "numbered.pdf"
    doc.save(str(path))
    assert HEADER not in _text(str(path))


def test_a_label_that_repeats_under_the_header_is_kept(tmp_path):
    # BBQ USA: "METHOD:" opened the text of neighbouring pages, right under the header.
    first = {10: "METHOD:", 11: "METHOD:", 12: "METHOD:"}
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER)], first=lambda n: first.get(n, _name(n))))
    assert text.count("METHOD:") == 3
    assert HEADER not in text


def test_a_header_and_a_footer_are_both_left_out(tmp_path):
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, HEADER), (800, "BBQ USA")]))
    assert HEADER not in text and "BBQ USA" not in text


@pytest.mark.parametrize("scale", [0.4, 4.0])
def test_a_header_is_told_apart_whatever_the_page_measures(tmp_path, scale):
    # A scan's page can be any size in points. The header drifts by 2% of the page's height.
    doc = pymupdf.open()
    for n in range(30):
        page = doc.new_page(width=612 * scale, height=792 * scale)
        lines = [(24 + 8 * (n % 3), HEADER), (45, str(147 + n)), *_body(n, _name(n))]
        for y, text in lines:
            page.insert_text((60 * scale, (y + 6) * scale), text, fontsize=8 * scale)
    path = tmp_path / "scaled.pdf"
    doc.save(str(path))
    text = _text(str(path))
    assert HEADER not in text
    assert text.count("Recipe ") == 30


def test_a_long_header_with_spaced_letters_is_left_out(tmp_path):
    header = " ".join("Vegetables and Salads from the Kitchen Garden")
    text = _text(_pdf(tmp_path, 30, lambda n: [(30, header)]))
    assert header not in text
