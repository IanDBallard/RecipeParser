"""PictureBudget and picture_type: the picture bounds every library reader shares."""
from __future__ import annotations

import base64

from recipeparser.io.readers._pictures import PictureBudget, decode_picture, picture_type


def test_picture_budget_stops_after_the_cap(monkeypatch):
    monkeypatch.setattr("recipeparser.io.readers._pictures.MAX_KEPT_PICTURE_BYTES", 10)
    budget = PictureBudget("RecipeKeeperReader")
    assert budget.admit(6, "a")
    assert not budget.admit(6, "b")
    assert not budget.admit(1, "c")


def test_picture_type_by_magic_bytes():
    assert picture_type(b"\x89PNG\r\n\x1a\n...") == "image/png"
    assert picture_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert picture_type(b"\xff\xd8\xff") == "image/jpeg"


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
PNG_B64 = base64.b64encode(PNG).decode()


def test_decode_picture_reads_a_png():
    budget = PictureBudget("TestReader")
    assert decode_picture([PNG_B64], "r", budget, "TestReader") == (PNG, "image/png")


def test_decode_picture_tolerates_whitespace_in_the_base64():
    spaced = PNG_B64[:8] + "\n  " + PNG_B64[8:]
    assert decode_picture([spaced], "r", PictureBudget("T"), "T") == (PNG, "image/png")


def test_decode_picture_drops_what_is_not_base64():
    assert decode_picture(["not base64!"], "r", PictureBudget("T"), "T") == (None, "image/jpeg")


def test_decode_picture_drops_a_non_list_and_an_empty_list():
    assert decode_picture("x", "r", PictureBudget("T"), "T") == (None, "image/jpeg")
    assert decode_picture([], "r", PictureBudget("T"), "T") == (None, "image/jpeg")


def test_decode_picture_drops_one_over_the_cap_before_decoding(monkeypatch):
    monkeypatch.setattr("recipeparser.io.readers._pictures.MAX_PICTURE_BYTES", 4)
    assert decode_picture([PNG_B64], "r", PictureBudget("T"), "T") == (None, "image/jpeg")


def test_decode_picture_drops_one_the_spent_budget_refuses():
    budget = PictureBudget("T", limit=1)
    assert decode_picture([PNG_B64], "r", budget, "T") == (None, "image/jpeg")