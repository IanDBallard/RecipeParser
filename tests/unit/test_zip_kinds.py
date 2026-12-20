"""The zip kinds as a set: their order, the derived label, and how each export is told from the others.

A later zip kind extends these tests by one list entry: ``_ZIP_KIND_IDS`` and ``_FIXTURES``.
"""
from __future__ import annotations

import zipfile

import pytest

from recipeparser.io import formats
from recipeparser.io.readers._html_library import export_head
from tests.goldens.paths import corpus_path

_ZIP_KIND_IDS = ["recipe_keeper", "copy_me_that", "crouton"]
_FIXTURES = {
    "recipe_keeper": corpus_path("recipe-keeper.zip"),
    "copy_me_that": corpus_path("copy-me-that.zip"),
    "crouton": corpus_path("crouton.zip"),
}
_CMT_BODY = b'<ul id="recipeIngredients"><li>1 egg</li></ul><div id="recipeInstructions"></div>'
_RK_BODY = b'<div class="recipe-details"></div>'


def _zip(tmp_path, members):
    path = tmp_path / "upload.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return str(path)


def _zip_kinds():
    return [k for k in formats.KINDS if k.zip_marker]


def _head(name: str) -> bytes:
    with zipfile.ZipFile(corpus_path(name)) as zf:
        head = export_head(zf)
    assert head is not None
    return head


def test_zip_kinds_order():
    assert [k.id for k in formats.KINDS if k.zip_marker] == _ZIP_KIND_IDS


def test_zip_label():
    assert formats.zip_label() == "Recipe Keeper, Copy Me That or Crouton export"


def test_join_or():
    assert formats._join_or(["A"]) == "A"
    assert formats._join_or(["A", "B"]) == "A or B"
    assert formats._join_or(["A", "B", "C"]) == "A, B or C"


def test_every_zip_label_ends_in_export():
    for kind in _zip_kinds():
        assert kind.label.endswith(" export"), kind.id


def test_no_zip_kind_defers_the_ai_check():
    """``gate_after_read`` is looked up by extension, so on a zip kind (no extensions) it would be silently inert."""
    assert not any(k.gate_after_read for k in _zip_kinds())


def test_zip_kinds_agree_on_library():
    assert {k.library for k in _zip_kinds()} == {True}


@pytest.mark.parametrize("kind_id", sorted(_FIXTURES))
def test_fixture_matrix(kind_id):
    path = _FIXTURES[kind_id]
    with zipfile.ZipFile(path) as zf:
        for kind in _zip_kinds():
            assert bool(kind.zip_marker(zf)) is (kind.id == kind_id), (kind_id, kind.id)
    assert formats.identify_zip(str(path)).id == kind_id


def test_every_zip_kind_has_a_fixture():
    assert sorted(_FIXTURES) == sorted(_ZIP_KIND_IDS)


def test_a_zip_with_both_markers_is_recipe_keeper(tmp_path):
    path = _zip(tmp_path, {"recipes.html": _RK_BODY + _CMT_BODY})
    assert formats.identify_zip(path).id == "recipe_keeper"


def test_copy_me_that_in_one_folder(tmp_path):
    path = _zip(tmp_path, {"Export/recipes.html": _CMT_BODY})
    assert formats.identify_zip(path).id == "copy_me_that"


def test_root_recipes_html_wins_over_folder_copy(tmp_path):
    path = _zip(tmp_path, {"recipes.html": _CMT_BODY, "Other/recipes.html": _RK_BODY})
    assert formats.identify_zip(path).id == "copy_me_that"


def test_recipe_details_link_is_copy_me_that():
    """Recipe 8's source link holds ``/recipe-details/123``: a path, not Recipe Keeper's class attribute."""
    with zipfile.ZipFile(corpus_path("copy-me-that.zip")) as zf:
        assert b"/recipe-details/123" in zf.read("recipes.html")
        head = export_head(zf)
    assert head is not None
    assert not formats._RECIPE_KEEPER_HEAD.search(head)
    assert formats.identify_zip(str(corpus_path("copy-me-that.zip"))).id == "copy_me_that"


@pytest.mark.parametrize("head, expected", [
    (b'<ul id="recipeIngredients">', True),
    (b"<ul ID = recipeInstructions>", True),
    (b"<ul id='recipeinstructions'>", True),
    (b'<ul itemprop="recipeIngredients">', False),
    (b'<ul data-id="recipeIngredients">', False),
    (_head("recipe-keeper.zip"), False),
    (b'<ul id="recipeIngredientsX">', False),
], ids=["ingredients", "spaced instructions", "single quotes lower case", "itemprop", "data-id",
        "recipe keeper corpus head", "longer id"])
def test_copy_me_that_pattern_pins(head, expected):
    assert bool(formats._COPY_ME_THAT_HEAD.search(head)) is expected


def test_neither_marker_gets_the_new_sentence(tmp_path):
    from recipeparser.exceptions import UnsupportedUploadError

    path = _zip(tmp_path, {"recipes.html": b"<html><body><p>hello</p></body></html>"})
    with pytest.raises(UnsupportedUploadError) as err:
        formats.identify_zip(path)
    assert str(err.value) == f"Cayenne can read a .zip only when it is a {formats.zip_label()}."
    assert str(err.value) == "Cayenne can read a .zip only when it is a Recipe Keeper, Copy Me That or Crouton export."


def test_crouton_claims_a_zip_of_crumbs(tmp_path):
    path = _zip(tmp_path, {"Pancakes.crumb": b"{}", "Folder/Soup.CRUMB": b"{}"})
    assert formats.identify_zip(path).id == "crouton"


def test_crumb_markers_skip_junk_members(tmp_path):
    from recipeparser.exceptions import UnsupportedUploadError

    path = _zip(tmp_path, {"__MACOSX/Pancakes.crumb": b"", "._Soup.crumb": b"", "dir.crumb/": b"", "a.jpg": b""})
    with pytest.raises(UnsupportedUploadError) as err:
        formats.identify_zip(path)
    assert str(err.value) == "Cayenne can read a .zip only when it is a Recipe Keeper, Copy Me That or Crouton export."


def test_recipe_keeper_with_a_crumb_is_recipe_keeper(tmp_path):
    path = _zip(tmp_path, {"recipes.html": _RK_BODY, "Pancakes.crumb": b"{}"})
    assert formats.identify_zip(path).id == "recipe_keeper"


def test_copy_me_that_with_a_crumb_is_copy_me_that(tmp_path):
    path = _zip(tmp_path, {"recipes.html": _CMT_BODY, "Pancakes.crumb": b"{}"})
    assert formats.identify_zip(path).id == "copy_me_that"