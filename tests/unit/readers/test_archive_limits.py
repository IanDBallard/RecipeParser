"""An archive is refused, not unpacked, when it holds more than the server can (io/readers/_archive.py)."""
from __future__ import annotations

import base64
import gzip
import json
import zipfile
from pathlib import Path
from typing import Any, Dict

import pytest

from recipeparser.exceptions import ArchiveTooLargeError, UnsupportedUploadError
from recipeparser.io import formats
from recipeparser.io.readers import _archive, _pictures, epub
from recipeparser.io.readers import paprika as paprika_mod
from recipeparser.io.readers.copy_me_that import CopyMeThatReader
from recipeparser.io.readers.crouton import CroutonReader
from recipeparser.io.readers.epub import EpubReader
from recipeparser.io.readers.mela import MelaReader
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.readers.recipe_keeper import RecipeKeeperReader


def _zip(path: Path, members: Dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return str(path)


def _paprika(name: str, **extra: Any) -> bytes:
    return gzip.compress(json.dumps({"name": name, "ingredients": "1 egg", "directions": "Boil.", **extra}).encode())


READERS = [
    (PaprikaReader(), "a.paprikarecipes"), (MelaReader(), "a.melarecipes"), (CroutonReader(), "a.zip"),
    (RecipeKeeperReader(), "a.zip"), (CopyMeThatReader(), "a.zip"), (EpubReader(), "a.epub"),
]


@pytest.mark.parametrize(("reader", "name"), READERS, ids=lambda v: v if isinstance(v, str) else type(v).__name__)
def test_every_reader_refuses_too_many_files(reader: Any, name: str, tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(_archive, "MAX_ENTRIES", 3)
    path = _zip(tmp_path / name, {f"{i}.txt": b"x" for i in range(4)})
    with pytest.raises(ArchiveTooLargeError, match="too many files"):
        reader.read(path)


def test_an_oversized_directory_is_refused_before_it_is_parsed(tmp_path: Path, monkeypatch: Any) -> None:
    path = _zip(tmp_path / "a.zip", {"recipes.html": b"x"})
    monkeypatch.setattr(_archive, "MAX_DIRECTORY_BYTES", 10)
    monkeypatch.setattr(zipfile, "ZipFile", lambda *a, **k: pytest.fail("parsed"))
    with pytest.raises(ArchiveTooLargeError):
        _archive.open_zip(path)
    with pytest.raises(UnsupportedUploadError, match="too many files"):
        formats.identify_zip(path)


def test_the_unpacked_total_is_bounded(tmp_path: Path) -> None:
    with zipfile.ZipFile(_zip(tmp_path / "a.zip", {"a": b"0" * 600, "b": b"0" * 600})) as zf:
        _archive.check_expanded(zf, 1200)
        with pytest.raises(ArchiveTooLargeError, match="unpacks to more"):
            _archive.check_expanded(zf, 1199)


def test_paprikas_gzip_layer_counts_towards_the_total(tmp_path: Path, monkeypatch: Any) -> None:
    path = _zip(tmp_path / "a.paprikarecipes", {
        f"{i}.paprikarecipe": _paprika(str(i), notes="0" * 5000) for i in range(3)
    })
    monkeypatch.setattr(paprika_mod, "MAX_EXPANDED_BYTES", 10_000)
    with pytest.raises(ArchiveTooLargeError, match="unpacks to more"):
        PaprikaReader().read(path)


def test_paprika_photos_have_the_budget_the_other_libraries_have(tmp_path: Path, monkeypatch: Any) -> None:
    photo = base64.b64encode(b"\xff\xd8" + b"p" * 100).decode()
    path = _zip(tmp_path / "a.paprikarecipes", {
        f"{i}.paprikarecipe": _paprika(str(i), photo_data=photo) for i in range(3)
    })
    monkeypatch.setattr(_pictures, "MAX_KEPT_PICTURE_BYTES", 250)
    chunks = PaprikaReader().read(path)
    assert [c.image_bytes is not None for c in chunks] == [True, True, False]
    assert all(c.skip_reason is None for c in chunks)


def test_the_text_kept_is_bounded(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(_archive, "MAX_KEPT_CHARS", 3000)
    entry = json.dumps({"title": "T", "name": "T", "instructions": "x" * 2000}).encode()
    path = _zip(tmp_path / "a.melarecipes", {f"{i}.melarecipe": entry for i in range(2)})
    with pytest.raises(ArchiveTooLargeError, match="too much text"):
        MelaReader().read(path)


@pytest.mark.parametrize("bad", [b"[" * 100_000, b"[" + b"[]," * 1_000_001 + b"0]"], ids=["deep", "many"])
def test_one_hostile_entry_is_skipped_and_the_rest_read(bad: bytes, tmp_path: Path) -> None:
    path = _zip(tmp_path / "a.paprikarecipes", {
        "bad.paprikarecipe": gzip.compress(bad), "good.paprikarecipe": _paprika("Good"),
    })
    skipped, good = PaprikaReader().read(path)
    assert skipped.skip_reason == "bad: could not be read"
    assert good.label == "Good" and good.skip_reason is None


def test_a_book_is_refused_before_it_is_unpacked(tmp_path: Path, monkeypatch: Any) -> None:
    path = _zip(tmp_path / "a.epub", {"x.jpg": b"0" * 2000})
    monkeypatch.setattr(epub, "read_epub", lambda *_: pytest.fail("unpacked"))
    monkeypatch.setattr(epub, "_MAX_MEMBER_BYTES", 1000)
    with pytest.raises(ArchiveTooLargeError, match="a file larger"):
        EpubReader().read(path)
    monkeypatch.setattr(epub, "_MAX_BOOK_BYTES", 1000)
    with pytest.raises(ArchiveTooLargeError, match="unpacks to more"):
        EpubReader().read(path)
