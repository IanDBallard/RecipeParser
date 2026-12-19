"""identify_zip: a .zip is read only when it is a Recipe Keeper export (Recipe Keeper import design §5.2)."""
from __future__ import annotations

import zipfile

import pytest

from recipeparser.exceptions import UnsupportedUploadError
from recipeparser.io import formats
from tests.goldens.paths import corpus_path

_SENTENCE = r"^Cayenne can read a \.zip only when it is a Recipe Keeper export\.$"


def _zip(tmp_path, members):
    path = tmp_path / "upload.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return str(path)


def _build(tmp_path, case):
    block = b'<html><body><div class="recipe-details"></div></body></html>'
    if case == "not a zip":
        path = tmp_path / "upload.zip"
        path.write_bytes(b"not a zip at all")
        return str(path)
    if case == "no recipes.html":
        return _zip(tmp_path, {"images/a.jpg": b"x"})
    if case == "recipes.html without recipe-details":
        return _zip(tmp_path, {"recipes.html": b"<html><body><p>hello</p></body></html>"})
    if case == "recipes.html two folders down":
        return _zip(tmp_path, {"a/b/recipes.html": block})
    if case == "recipe-details only past the first 64 KB":
        return _zip(tmp_path, {"recipes.html": b" " * 65_536 + block})
    raise AssertionError(case)


def test_the_sentence():
    assert formats.refusal("zip_unknown").by_extension == (
        "Cayenne can read a .zip only when it is a Recipe Keeper export."
    )


def test_the_corpus_export_is_recipe_keeper():
    assert formats.identify_zip(str(corpus_path("recipe-keeper.zip"))) .id == "recipe_keeper"


def test_an_export_in_one_folder_is_recipe_keeper(tmp_path):
    path = _zip(tmp_path, {"RecipeKeeper/Recipes.html": b'<div class="recipe-details">'})
    assert formats.identify_zip(path) .id == "recipe_keeper"


@pytest.mark.parametrize("case", [
    "not a zip",
    "no recipes.html",
    "recipes.html without recipe-details",
    "recipes.html two folders down",
    "recipe-details only past the first 64 KB",
])
def test_anything_else_is_refused_with_the_sentence(tmp_path, case):
    with pytest.raises(UnsupportedUploadError, match=_SENTENCE):
        formats.identify_zip(_build(tmp_path, case))
