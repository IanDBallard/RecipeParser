"""_html_library: the zip-of-HTML helpers Recipe Keeper and Copy Me That share."""
from __future__ import annotations

import io
import zipfile

import pytest

from recipeparser.io.readers._html_library import (
    CappedUtf8,
    archive_member,
    export_head,
    find_export_root,
    iter_blocks,
    read_photo,
)
from recipeparser.io.readers._pictures import PictureBudget


def _zip(tmp_path, files):
    path = tmp_path / "x.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return zipfile.ZipFile(path)


def test_find_export_root_rules():
    assert find_export_root(["recipes.html", "Folder/recipes.html"]) == ""
    assert find_export_root(["Export/Recipes.HTML", "Export/images/a.jpg"]) == "Export/"
    assert find_export_root(["A/recipes.html", "B/recipes.html"]) is None
    assert find_export_root(["__MACOSX/recipes.html", "recipes.html"]) == ""
    assert find_export_root(["__MACOSX/recipes.html"]) is None


def test_export_head_is_the_first_64_kb(tmp_path):
    with _zip(tmp_path, {"recipes.html": b"a" * 70_000}) as zf:
        assert export_head(zf) == b"a" * 65_536


def test_export_head_is_none_without_recipes_html(tmp_path):
    with _zip(tmp_path, {"other.html": b"a"}) as zf:
        assert export_head(zf) is None


def test_capped_raises_the_callers_exception_past_the_limit():
    capped = CappedUtf8(io.BytesIO(b"x" * 11), 10, lambda: ValueError("big"))
    with pytest.raises(ValueError, match="big"):
        capped.read()


def test_capped_turns_invalid_utf8_into_a_replacement_character():
    capped = CappedUtf8(io.BytesIO(b"\xff"), 10, lambda: ValueError("big"))
    out = b""
    while True:
        part = capped.read(4)
        if not part:
            break
        out += part
    assert out == "\ufffd".encode("utf-8")


def test_iter_blocks_matches_a_class_token_not_a_substring():
    html = b'<div class="a recipe"><div class="recipe-x">n</div></div><div class="recipe">2</div>'
    blocks = list(iter_blocks(io.BytesIO(html), "recipe"))
    assert len(blocks) == 2


def test_archive_member_refuses_a_path_escape():
    assert archive_member("", "../x.jpg", {"x.jpg"}) is None
    assert archive_member("R/", "a.jpg", {"R/a.jpg"}) == "R/a.jpg"


def test_archive_member_is_tolerant_of_encoding_and_dot_slash():
    names = {"images/My Pie.jpg", "images/a.jpg"}
    assert archive_member("", "images/My%20Pie.jpg", names) == "images/My Pie.jpg"
    assert archive_member("", "./images/a.jpg", names) == "images/a.jpg"
    assert archive_member("", "images/a.jpg", names) == "images/a.jpg"


def test_archive_member_refuses_an_encoded_escape():
    names = {"x.jpg", "images/x.jpg"}
    assert archive_member("", "images/..%2F..%2Fx.jpg", names) is None
    assert archive_member("", "%2E%2E/x.jpg", names) is None
    assert archive_member("", "%2Fx.jpg", names) is None
    assert archive_member("", "images%5Cx.jpg", names) is None


def test_read_photo_over_the_cap_is_none_not_an_error(tmp_path):
    with _zip(tmp_path, {"a.jpg": b"x" * 50}) as zf:
        budget = PictureBudget("T", limit=1_000)
        assert read_photo(zf, "a.jpg", "A", budget, 10, "T") is None
