"""PdfReader gives every recipe of a long PDF whole in the chunk that owns it, however the book is printed.

RecipeParser #311: joined pages were still cut at a page's end, so a recipe that ran on lost its last
steps. Each layout here is one a cookbook is printed in; none is a copy of a particular book.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import List, NamedTuple

import pymupdf  # PyMuPDF
import pytest

from recipeparser.config import MAX_CHUNK_CHARS
from recipeparser.io.readers.pdf import PdfReader

RECIPES = 45


class Layout(NamedTuple):
    title_size: float  # times the body's
    gap: float  # white space above and below a title, in lines
    centred: bool = False
    capitals: bool = False
    scale: float = 1.0  # the page's size, times a US Letter page's
    font: str = "helv"


LAYOUTS = {
    "large titles": Layout(title_size=2.2, gap=1.0),
    "slightly larger titles": Layout(title_size=1.25, gap=0.5),
    "centred titles of the body's size": Layout(title_size=1.0, gap=0.7, centred=True),
    "capitals of the body's size": Layout(title_size=1.0, gap=0.7, capitals=True),
    "a large page": Layout(title_size=1.0, gap=0.7, centred=True, scale=4.0),
    "a small page": Layout(title_size=1.5, gap=0.7, scale=0.4),
    "Chinese": Layout(title_size=1.4, gap=0.7, font="china-s"),
    "titles like the text": Layout(title_size=1.0, gap=0.0),
}


def _word(n: int) -> str:
    return chr(65 + n // 26) + chr(97 + n % 26)


def _recipe(n: int, chinese: bool) -> List[str]:
    """The lines under a title: a list of foods with a label over it, then steps. All name their recipe."""
    if chinese:
        return ["用料"] + [f"{i + 1} 杯面粉和糖 {_word(n)}q" for i in range(6)] + [
            f"把面粉和糖放进大碗里慢慢搅拌均匀然后加水揉成光滑的面团放在一边 {_word(n)}q。" for _ in range(60)]
    foods = [f"{i + 1} cups of flour {_word(n)}q" for i in range(6)]
    step = f"Stir the flour and the sugar in a large bowl until it is smooth, then add {_word(n)}q."
    steps = [step] * 38
    return ["For the dough", *foods, "To finish", *steps]


def _title(n: int, layout: Layout) -> str:
    title = f"红烧面包 {_word(n)}" if layout.font != "helv" else f"Baked Loaf {_word(n)}"
    return title.upper() if layout.capitals else title


def _cookbook(tmp_path: Path, layout: Layout) -> str:
    """Recipes set one after another, running on from page to page, as most cookbooks are."""
    body = 9 * layout.scale
    width, height, margin, lead = 612 * layout.scale, 792 * layout.scale, 60 * layout.scale, body * 1.3
    doc = pymupdf.open()
    page, y = doc.new_page(width=width, height=height), margin
    for n in range(RECIPES):
        size = body * layout.title_size
        if y + size + lead * 6 > height - margin:
            page, y = doc.new_page(width=width, height=height), margin
        y += lead * layout.gap + size * 1.2
        title = _title(n, layout)
        x = (width - pymupdf.get_text_length(title, layout.font, size)) / 2 if layout.centred else margin
        page.insert_text((x, y), title, fontsize=size, fontname=layout.font)
        y += lead * (layout.gap + 1)
        for line in _recipe(n, layout.font != "helv"):
            if y > height - margin:
                page, y = doc.new_page(width=width, height=height), margin
            page.insert_text((margin, y), line, fontsize=body, fontname=layout.font)
            y += lead
    path = tmp_path / "cookbook.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


@pytest.mark.parametrize("name", LAYOUTS)
def test_every_recipe_is_whole_and_under_its_title_in_the_chunk_that_owns_it(tmp_path, monkeypatch, name):
    layout = LAYOUTS[name]
    monkeypatch.setattr("recipeparser.io.readers.pdf.MAX_CHUNK_CHARS", 15_000)
    chunks = PdfReader().read(_cookbook(tmp_path, layout))
    assert len(chunks) > 3
    assert all(len(c.text) <= 15_000 for c in chunks)
    for n in range(RECIPES):
        first_food = _recipe(n, layout.font != "helv")[1]
        (home,) = [c.text for c in chunks if c.own and first_food in c.text[slice(*c.own)]]
        lines = len(_recipe(n, layout.font != "helv")) - (1 if layout.font != "helv" else 2)
        assert _title(n, layout) in home
        assert home.count(f"{_word(n)}q") == lines, f"{_title(n, layout)} is cut"


def test_a_photo_stays_marked_for_the_recipe_that_starts_on_its_page(tmp_path, monkeypatch):
    # The page's photo is marked before its text; the chunk that owns a recipe must hold the mark
    # of the page the recipe starts on.
    monkeypatch.setattr("recipeparser.io.readers.pdf.MAX_CHUNK_CHARS", 15_000)
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, 160, 160, bytes(range(256)) * 300, False)
    path = _cookbook(tmp_path, LAYOUTS["large titles"])
    doc = pymupdf.open(path)
    for page in doc:
        page.insert_image(pymupdf.Rect(400, 100, 560, 260), stream=pixmap.tobytes("jpeg"))
    with_photos = tmp_path / "photos.pdf"
    doc.save(str(with_photos))
    chunks = PdfReader().read(str(with_photos))
    assert len(chunks) > 3
    for n in range(RECIPES):
        title = _title(n, LAYOUTS["large titles"])
        first_food = _recipe(n, False)[1]
        (home,) = [c for c in chunks if c.own and first_food in c.text[slice(*c.own)]]
        marks = re.findall(r"\[IMAGE: (.+?)\]", home.text[: home.text.index(title)])
        assert marks and marks[-1] in home.images


def test_a_long_pdf_with_no_heading_is_still_cut_within_the_limit(tmp_path):
    doc = pymupdf.open()
    for n in range(30):
        page = doc.new_page()
        for i in range(45):
            text = f"and stir the pot {n} times {i} while it is still on the fire, then"
            page.insert_text((60, 60 + 15 * i), text, fontsize=8)
    path = tmp_path / "prose.pdf"
    doc.save(str(path))
    chunks = PdfReader().read(str(path))
    assert 1 < len(chunks) <= 7
    assert all(len(c.text) <= MAX_CHUNK_CHARS and c.own for c in chunks)
