"""CopyMeThatReader: the design's §5.4 mapping and error tables, and the plan's Review Focus inputs.

The markup comes from the corpus fixture builder's own ``Recipe`` (tools/build_copy_me_that_fixture.py),
so a test export and the corpus fixture cannot drift apart. Nothing is taken from another importer.
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Dict, Optional, Sequence

import pytest

from recipeparser.core.models import InputType
from recipeparser.exceptions import CopyMeThatExtractionError, UnreadableInputError
from recipeparser.io.readers import copy_me_that
from recipeparser.io.readers.copy_me_that import CopyMeThatReader
from tests.unit.readers.recipe_keeper_builder import TINY_JPEG
from tools.build_copy_me_that_fixture import ZIP_DATE, Recipe, recipes_html

_MAIN = dict(name="Pie", ingredients=["1 egg"], steps=["Bake."])


def _zip(tmp_path: Path, html: bytes, members: Optional[Dict[str, bytes]] = None, folder: str = "") -> str:
    path = tmp_path / "export.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo(f"{folder}recipes.html", ZIP_DATE), html)
        for name, data in (members or {}).items():
            zf.writestr(zipfile.ZipInfo(f"{folder}{name}", ZIP_DATE), data)
    return str(path)


def _export(
    tmp_path: Path, recipes: Sequence[Recipe], members: Optional[Dict[str, bytes]] = None, folder: str = "",
) -> str:
    return _zip(tmp_path, recipes_html(list(recipes)), members, folder)


def _one(tmp_path: Path, **fields):
    return CopyMeThatReader().read(_export(tmp_path, [Recipe(**{**_MAIN, **fields})]))[0]


def _raw(body: str) -> bytes:
    return f'<html><body><div class="recipe">{body}</div></body></html>'.encode("utf-8")


def test_label():
    assert copy_me_that.LABEL == "Copy Me That export"


def test_chunk_type_text_and_label(tmp_path):
    chunk = _one(tmp_path, name="Soup  of   the day", servings="4 servings")
    assert chunk.input_type is InputType.COPY_ME_THAT
    assert chunk.label == "Soup of the day"
    assert "Soup of the day" in chunk.text and "Servings: 4 servings" in chunk.text
    assert chunk.skip_reason is None


def test_no_title_is_untitled(tmp_path):
    assert _one(tmp_path, name="").label == "Untitled recipe"


def test_source_link_becomes_source_url_and_citation(tmp_path):
    chunk = _one(tmp_path, link="https://example.com/soup")
    assert chunk.source_url == "https://example.com/soup"
    assert (chunk.citation.kind, chunk.citation.key) == ("web", "example.com")


@pytest.mark.parametrize("href", ["javascript:alert(1)", "mailto:a@b.c", "/relative", "ftp://example.com/x"])
def test_a_source_link_that_is_not_web_is_dropped(tmp_path, href):
    assert _one(tmp_path, link=href).source_url is None


def test_photo_is_read_and_typed(tmp_path):
    chunk = _one(tmp_path, photo="images/a.jpg")
    assert chunk.image_bytes is None  # not in the archive yet
    path = _export(tmp_path, [Recipe(**_MAIN, photo="images/a.jpg")], {"images/a.jpg": TINY_JPEG})
    chunk = CopyMeThatReader().read(path)[0]
    assert chunk.image_bytes == TINY_JPEG and chunk.image_content_type == "image/jpeg"


def test_a_photo_missing_from_the_archive_logs_and_imports(tmp_path, caplog):
    with caplog.at_level("WARNING"):
        chunk = _one(tmp_path, photo="images/missing.jpg")
    assert chunk.image_bytes is None and chunk.skip_reason is None
    assert any(
        "CopyMeThatReader" in r.getMessage() and "images/missing.jpg" in r.getMessage() and "Pie" in r.getMessage()
        for r in caplog.records
    )


def test_a_photo_src_with_leading_whitespace_still_resolves(tmp_path):
    path = _export(tmp_path, [Recipe(**_MAIN, photo=" images/a.jpg")], {"images/a.jpg": TINY_JPEG})
    assert CopyMeThatReader().read(path)[0].image_bytes == TINY_JPEG


def test_a_steps_list_written_as_ul_imports_its_steps(tmp_path):
    html = _raw(
        '<h2 id="name">T</h2><ul id="recipeIngredients"><li>1 egg</li></ul>'
        '<ul id="recipeInstructions"><li>Mix.</li><li>Bake.</li></ul>'
    )
    chunk = CopyMeThatReader().read(_zip(tmp_path, html))[0]
    assert "Mix." in chunk.text and "Bake." in chunk.text


@pytest.mark.parametrize("src", ["../x.jpg", "/x.jpg", "C:\\x.jpg", "https://e.com/x.jpg"])
def test_photo_src_outside_the_export_is_dropped(tmp_path, src):
    path = _export(tmp_path, [Recipe(**_MAIN, photo=src)], {"x.jpg": TINY_JPEG})
    chunk = CopyMeThatReader().read(path)[0]
    assert chunk.image_bytes is None and chunk.skip_reason is None


def test_an_export_rezipped_in_one_folder_reads(tmp_path):
    path = _export(tmp_path, [Recipe(**_MAIN, photo="images/a.jpg")], {"images/a.jpg": TINY_JPEG}, folder="Export/")
    assert CopyMeThatReader().read(path)[0].image_bytes == TINY_JPEG


def test_duplicate_titles_both_import(tmp_path):
    recipes = [Recipe(**_MAIN, photo="images/a.jpg"), Recipe(**_MAIN, photo="images/a.jpg")]
    chunks = CopyMeThatReader().read(_export(tmp_path, recipes, {"images/a.jpg": TINY_JPEG}))
    assert len(chunks) == 2 and all(c.image_bytes for c in chunks)


def test_servings_times_description(tmp_path):
    chunk = _one(tmp_path, servings="6", prep="PT15M", cook="about an hour", description="A soup.")
    assert "Servings: 6" in chunk.text
    assert chunk.meta.prep_time == "15 min"
    assert chunk.meta.cook_time == "about an hour"
    assert chunk.meta.description == "A soup."


def test_ingredients_headings_spacers_and_steps(tmp_path):
    chunk = _one(
        tmp_path, ingredients=["#For the soup", "1 onion", "", "#To finish", "  ", "cream"],
        steps=["#Roast", "Roast it.", "", "Blend it."],
    )
    for line in ("For the soup", "1 onion", "To finish", "cream", "Roast", "Roast it.", "Blend it."):
        assert line in chunk.text
    ing = chunk.text.index("For the soup")
    assert chunk.text.index("1 onion") > ing and chunk.text.index("cream") > chunk.text.index("To finish")
    assert "&nbsp;" not in chunk.text and "\xa0" not in chunk.text


def test_notes_one_per_line(tmp_path):
    chunk = _one(tmp_path, notes=["First note.", "Second note."])
    assert chunk.meta.notes == "First note.\nSecond note."


def test_a_notes_only_recipe_imports_with_notes_as_directions(tmp_path):
    chunk = CopyMeThatReader().read(_export(tmp_path, [Recipe(name="Scribble", notes=["Mix and rest."])]))[0]
    assert chunk.skip_reason is None and "Mix and rest." in chunk.text


@pytest.mark.parametrize(
    "text,expected",
    [("4", 4), ("1", 1), ("5", 5), ("0", None), ("6", None), ("x", None), ("", None), ("4.5", None)],
)
def test_rating_in_one_to_five(tmp_path, text, expected):
    assert _one(tmp_path, rating=text).meta.rating == expected


def test_starred_and_categories_restore(tmp_path):
    chunk = _one(tmp_path, starred=True, categories=["Dinner", "Soup", "Tags:", "Dinner", " ", "  Soup  "])
    assert chunk.restore.is_favourite is True
    assert chunk.restore.list_paths == (("Dinner",), ("Soup",))


def test_not_starred_and_no_categories_has_no_restore(tmp_path):
    assert _one(tmp_path).restore is None


def test_categories_alone_restore_without_favourite(tmp_path):
    chunk = _one(tmp_path, categories=["Dinner"])
    assert chunk.restore.is_favourite is False and chunk.restore.list_paths == (("Dinner",),)


def test_entities_are_decoded(tmp_path):
    chunk = _one(tmp_path, name="Cr&egrave;me &amp; Co", notes=["Don&#8217;t."])
    assert chunk.label == "Cr\u00e8me & Co"
    assert chunk.meta.notes == "Don\u2019t."


def test_nested_list_and_inline_markup(tmp_path):
    html = _raw(
        '<h2 id="name">T</h2><ul id="recipeIngredients">'
        "<li><b>2</b> eggs</li><li>flour<ul><li>sifted</li></ul></li></ul>"
        '<ol id="recipeInstructions"><li>Mix.</li></ol>'
    )
    chunk = CopyMeThatReader().read(_zip(tmp_path, html))[0]
    assert "2 eggs" in chunk.text
    ingredients = chunk.text.split("Ingredients:\n")[1].split("\n\nDirections:")[0].split("\n")
    assert len(ingredients) == 2 and ingredients[1].startswith("flour") and "sifted" in ingredients[1]


def test_bom_and_bad_bytes_still_read(tmp_path):
    body = _raw(
        '<h2 id="name">T</h2><ul id="recipeIngredients"><li>1 egg</li></ul>'
        '<ul><li class="recipeNote">bad \xff byte</li></ul>'
    ).replace("\xff".encode("utf-8"), b"\xff")
    chunk = CopyMeThatReader().read(_zip(tmp_path, b"\xef\xbb\xbf" + body))[0]
    assert "\ufffd" in chunk.meta.notes and chunk.skip_reason is None


def test_empty_recipe_is_a_skipped_chunk_beside_others(tmp_path):
    chunks = CopyMeThatReader().read(_export(tmp_path, [Recipe(name="Nothing"), Recipe(**_MAIN)]))
    assert chunks[0].skip_reason == "Nothing: has no recipe text"
    assert chunks[1].skip_reason is None


def test_untitled_skip_label(tmp_path):
    chunks = CopyMeThatReader().read(_export(tmp_path, [Recipe(), Recipe(**_MAIN)]))
    assert chunks[0].skip_reason == "Untitled recipe: has no recipe text"


def test_not_a_zip(tmp_path):
    path = tmp_path / "x.zip"
    path.write_bytes(b"not a zip")
    with pytest.raises(CopyMeThatExtractionError, match="is not a Copy Me That export."):
        CopyMeThatReader().read(str(path))


def test_no_recipes_html(tmp_path):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("notes.html", "<html></html>")
    with pytest.raises(CopyMeThatExtractionError, match="is not a Copy Me That export."):
        CopyMeThatReader().read(str(path))


def test_no_recipe_block(tmp_path):
    with pytest.raises(CopyMeThatExtractionError, match="contains no recipes."):
        CopyMeThatReader().read(_zip(tmp_path, b"<html><body><p>hi</p></body></html>"))


def test_every_recipe_skipped(tmp_path):
    with pytest.raises(CopyMeThatExtractionError, match="contains no recipes."):
        CopyMeThatReader().read(_export(tmp_path, [Recipe(name="A"), Recipe(name="B")]))


def test_too_large(tmp_path, monkeypatch):
    monkeypatch.setattr(copy_me_that, "MAX_HTML_BYTES", 10)
    with pytest.raises(CopyMeThatExtractionError, match="is too large to import: its recipes file is over 100 MB."):
        CopyMeThatReader().read(_export(tmp_path, [Recipe(**_MAIN)]))


def test_the_error_is_an_unreadable_input_error():
    assert issubclass(CopyMeThatExtractionError, UnreadableInputError)


def test_an_empty_photo_is_dropped_not_the_recipe(tmp_path):
    path = _export(tmp_path, [Recipe(**_MAIN, photo="images/a.jpg")], {"images/a.jpg": b""})
    chunk = CopyMeThatReader().read(path)[0]
    assert chunk.image_bytes is None and chunk.skip_reason is None
