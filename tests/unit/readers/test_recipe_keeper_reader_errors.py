"""RecipeKeeperReader: the design's §5.4 error table, and the plan's Review Focus inputs."""
from __future__ import annotations

import zipfile

import pytest
from lxml import etree

from recipeparser.exceptions import RecipeKeeperExtractionError
from recipeparser.io.readers import _html_library, recipe_keeper
from recipeparser.io.readers._html_library import find_export_root
from recipeparser.io.readers.recipe_keeper import RecipeKeeperReader
from tests.unit.readers.recipe_keeper_builder import TINY_JPEG, make_export, recipe


def _read(path):
    return RecipeKeeperReader().read(path)


@pytest.mark.parametrize(
    "src", ["../evil.jpg", "/etc/passwd", "images/../../evil.jpg", "images/missing.jpg", "C:/x.jpg"],
)
def test_a_photo_outside_the_archive_or_missing_is_dropped(tmp_path, src):  # Review Focus 2
    path = make_export(tmp_path, [recipe(photo_src=src)], {"images/a_0.jpg": TINY_JPEG, "evil.jpg": TINY_JPEG})
    chunk = _read(path)[0]
    assert chunk.image_bytes is None
    assert chunk.skip_reason is None


def test_an_export_rezipped_in_one_folder_reads(tmp_path):  # Review Focus 1
    path = make_export(tmp_path, [recipe(photo_src="images/a_0.jpg")], {"images/a_0.jpg": TINY_JPEG},
                       folder="RecipeKeeper_20261211/")
    assert _read(path)[0].image_bytes == TINY_JPEG


def test_find_export_root():
    assert find_export_root(["recipes.html", "images/a.jpg"]) == ""
    assert find_export_root(["Export/Recipes.HTML", "Export/images/a.jpg"]) == "Export/"
    assert find_export_root(["a/b/recipes.html"]) is None
    assert find_export_root(["notes.html"]) is None
    assert find_export_root(["__MACOSX/recipes.html", "recipes.html"]) == ""


def test_upper_case_member_name(tmp_path):  # Review Focus 5
    assert _read(make_export(tmp_path, [recipe()], html_name="Recipes.HTML"))


def test_a_large_library_is_read_one_recipe_at_a_time(tmp_path, monkeypatch):  # Review Focus 3
    # lxml parses one read buffer ahead, so later recipes may already be in the tree; what must
    # never stay is a recipe already read. Count those at each recipe's end event.
    real = etree.iterparse
    kept = []

    def counting(*args, **kwargs):
        for event, el in real(*args, **kwargs):
            if "recipe-details" in (el.get("class") or "").split():
                kept.append(sum(1 for _ in el.itersiblings(preceding=True)))
            yield event, el

    monkeypatch.setattr(_html_library.etree, "iterparse", counting)
    chunks = _read(make_export(tmp_path, [recipe(name=f"R{i}") for i in range(3000)]))
    assert len(chunks) == 3000
    assert max(kept) == 0


def test_recipes_html_over_the_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(recipe_keeper, "MAX_HTML_BYTES", 64)
    too_large = r"^is too large to import: its recipes file is over 100 MB\.$"
    with pytest.raises(RecipeKeeperExtractionError, match=too_large):
        _read(make_export(tmp_path, [recipe()]))


def test_no_recipes_is_refused(tmp_path):
    with pytest.raises(RecipeKeeperExtractionError, match=r"^contains no recipes\.$"):
        _read(make_export(tmp_path, []))


def test_every_recipe_empty_is_refused(tmp_path):
    empty = recipe(ingredients=[], directions=[], notes=[])
    with pytest.raises(RecipeKeeperExtractionError, match=r"^contains no recipes\.$"):
        _read(make_export(tmp_path, [empty, empty]))


def test_one_empty_recipe_among_good_ones_is_named(tmp_path):
    chunks = _read(make_export(tmp_path, [recipe(name="Good"), recipe(name="Bare", ingredients=[], directions=[])]))
    assert chunks[0].skip_reason is None
    assert chunks[1].skip_reason == "Bare: has no recipe text"
    untitled = _read(make_export(tmp_path, [recipe(), recipe(name="", ingredients=[], directions=[])], name="b.zip"))
    assert untitled[1].skip_reason == "Untitled recipe: has no recipe text"


def test_invalid_utf8_still_reads(tmp_path):
    from tools.build_golden_corpus import recipes_html

    html = recipes_html([recipe(name="Pie")]).replace(b"Pie", b"Pi\xff\xfee")
    chunks = _read(make_export(tmp_path, [], html=html))
    assert len(chunks) == 1 and chunks[0].skip_reason is None


def test_a_photo_over_the_cap_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(recipe_keeper, "MAX_PICTURE_BYTES", len(TINY_JPEG) - 1)
    chunk = _read(make_export(tmp_path, [recipe(photo_src="images/a_0.jpg")], {"images/a_0.jpg": TINY_JPEG}))[0]
    assert chunk.image_bytes is None


def test_not_a_zip_is_refused(tmp_path):
    path = tmp_path / "RecipeKeeper.zip"
    path.write_bytes(b"not a zip")
    with pytest.raises(RecipeKeeperExtractionError, match=r"^is not a Recipe Keeper export\.$"):
        _read(str(path))


def test_a_zip_without_recipes_html_is_refused(tmp_path):
    path = tmp_path / "other.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("readme.txt", "hi")
    with pytest.raises(RecipeKeeperExtractionError, match=r"^is not a Recipe Keeper export\.$"):
        _read(str(path))


def test_an_lf_export_reads_the_same(tmp_path):
    from tools.build_golden_corpus import recipes_html

    r = recipe(name="Pie", collections=["A", "B"], notes=["Cool first."])
    crlf = _read(make_export(tmp_path, [r]))[0]
    lf = _read(make_export(tmp_path, [], html=recipes_html([r]).replace(b"\r\n", b"\n"), name="lf.zip"))[0]
    assert (lf.text, lf.meta, lf.restore) == (crlf.text, crlf.meta, crlf.restore)


def test_a_corrupt_photo_costs_the_photo_not_the_recipe(tmp_path):
    path = tmp_path / "corrupt.zip"
    make_export(tmp_path, [recipe(name="Pie", photo_src="images/a_0.jpg")], {"images/a_0.jpg": TINY_JPEG},
                name="corrupt.zip")
    data = bytearray(path.read_bytes())
    at = data.index(TINY_JPEG[:16])  # the builder stores photos uncompressed; a flipped byte fails the CRC
    data[at + 8] ^= 0xFF
    path.write_bytes(bytes(data))
    chunk = _read(str(path))[0]
    assert chunk.label == "Pie" and chunk.image_bytes is None
