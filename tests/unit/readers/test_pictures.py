"""PictureBudget and picture_type: the picture bounds every library reader shares."""
from __future__ import annotations

from recipeparser.io.readers._pictures import PictureBudget, picture_type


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
