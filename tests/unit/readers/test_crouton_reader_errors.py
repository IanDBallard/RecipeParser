"""CroutonReader refusals and skipped entries (Crouton import spec §5.2)."""
from __future__ import annotations

import json
import zipfile

import pytest

import recipeparser.io.readers.crouton as crouton
from recipeparser.exceptions import CroutonExtractionError, UnreadableInputError
from recipeparser.io.readers.crouton import CroutonReader
from tests.unit.readers.crouton_builder import crumb, write_crumb, write_zip


def test_the_refusal_is_an_unreadable_input_error_so_the_api_names_the_file():
    assert issubclass(CroutonExtractionError, UnreadableInputError)


def test_a_crumb_that_is_not_json_is_refused(tmp_path):
    path = write_crumb(tmp_path / "Pie.crumb", b"{broken")
    with pytest.raises(CroutonExtractionError, match=r"^is not a Crouton recipe: not readable JSON\.$"):
        CroutonReader().read(path)


def test_a_crumb_that_is_not_an_object_is_refused(tmp_path):
    path = write_crumb(tmp_path / "Pie.crumb", b"[1, 2]")
    with pytest.raises(CroutonExtractionError, match=r"^is not a Crouton recipe: not readable JSON\.$"):
        CroutonReader().read(path)


def test_a_crumb_over_the_ceiling_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(crouton, "_MAX_SINGLE_BYTES", 2_000_000)
    path = tmp_path / "Pie.crumb"
    path.write_bytes(b" " * 2_000_001)
    with pytest.raises(CroutonExtractionError, match=r"^is not a Crouton recipe: larger than 2 MB\.$"):
        CroutonReader().read(str(path))


def test_the_real_ceiling_reads_100_mb():
    assert crouton.single_too_large() == "larger than 100 MB"


def test_a_zip_that_will_not_open_is_refused(tmp_path):
    path = tmp_path / "Export.zip"
    path.write_bytes(b"this is not a zip")
    with pytest.raises(CroutonExtractionError, match=r"^is not a Crouton export: not a ZIP archive\.$"):
        CroutonReader().read(str(path))


def test_a_zip_with_no_crumbs_is_refused(tmp_path):
    path = write_zip(tmp_path / "Export.zip", {"readme.txt": b"hi"})
    with pytest.raises(CroutonExtractionError, match=r"^contains no recipes\.$"):
        CroutonReader().read(path)


def test_a_zip_whose_every_entry_is_skipped_is_refused(tmp_path):
    blank = crumb(name="", ingredients=[], steps=[])
    path = write_zip(tmp_path / "Export.zip", {"A.crumb": b"{broken", "B.crumb": blank})
    with pytest.raises(CroutonExtractionError, match=r"^contains no recipes\.$"):
        CroutonReader().read(path)


def _skips(path):
    return [c.skip_reason for c in CroutonReader().read(path) if c.skip_reason]


def test_a_broken_entry_is_named_and_the_rest_imported(tmp_path):
    path = write_zip(tmp_path / "Export.zip", {"Good.crumb": crumb(name="Good"), "Old Soup.crumb": b"{not json"})
    chunks = CroutonReader().read(path)
    assert [c.label for c in chunks if c.skip_reason is None] == ["Good"]
    assert _skips(path) == ["Old Soup: could not be read"]


def test_an_entry_that_is_json_but_not_an_object_is_named(tmp_path):
    path = write_zip(tmp_path / "Export.zip", {"Good.crumb": crumb(), "List.crumb": b"[1, 2]"})
    assert _skips(path) == ["List: could not be read"]


def test_an_entry_over_the_cap_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(crouton, "_MAX_ENTRY_BYTES", 200)
    path = write_zip(tmp_path / "Export.zip", {"Good.crumb": crumb(), "Huge.crumb": crumb(notes="x" * 500)})
    assert _skips(path) == ["Huge: larger than 50 MB"]


def test_an_entry_with_no_recipe_text_is_named(tmp_path):
    path = write_zip(
        tmp_path / "Export.zip", {"Good.crumb": crumb(), "Blank.crumb": crumb(name="Blank", ingredients=[], steps=[])}
    )
    assert _skips(path) == ["Blank: has no recipe text"]


def test_a_picture_that_is_not_base64_is_dropped_and_the_recipe_kept(tmp_path):
    path = write_crumb(tmp_path / "Pie.crumb", crumb(images=["not base64 !!!"]))
    chunk = CroutonReader().read(path)[0]
    assert chunk.skip_reason is None
    assert chunk.image_bytes is None


def test_a_corrupt_zip_member_is_named_and_the_rest_imported(tmp_path):
    path = tmp_path / "Export.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Good.crumb", json.dumps(crumb(name="Good")))
        zf.writestr("Bad.crumb", json.dumps(crumb(notes="y" * 400)))
    raw = bytearray(path.read_bytes())
    start = raw.index(b"Bad.crumb") + len(b"Bad.crumb")  # the deflated bytes follow the local header's name
    for i in range(start, start + 12):
        raw[i] ^= 0xFF
    path.write_bytes(bytes(raw))
    chunks = CroutonReader().read(str(path))
    assert [c.label for c in chunks if c.skip_reason is None] == ["Good"]
    assert _skips(str(path)) == ["Bad: could not be read"]
