"""The import-format registry: one owner of every format's facts (recipeparser.io.formats)."""
from __future__ import annotations

import zipfile
from unittest.mock import patch, sentinel

import pytest

from recipeparser.exceptions import UnknownReaderError, UnsupportedUploadError
from recipeparser.io import formats


def test_no_extension_or_content_type_is_claimed_twice():
    seen = [e for k in formats.KINDS for e in k.extensions] + [e for r in formats.REFUSALS for e in r.extensions]
    assert len(seen) == len(set(seen))
    seen = [c for k in formats.KINDS for c in k.content_types] + [c for r in formats.REFUSALS for c in r.content_types]
    assert len(seen) == len(set(seen))


def test_ids_in_order():
    assert [k.id for k in formats.KINDS] == ["link", "text", "photo", "epub", "pdf", "paprika",
                                             "mela_library", "mela_recipe", "recipe_keeper", "plan_to_eat",
                                             "json_ld", "copy_me_that", "crouton_recipe", "crouton"]


@pytest.mark.parametrize("tag, cls", [("pdf", "PdfReader"), ("epub", "EpubReader"), ("image", "ImageReader"),
                                      ("paprika", "PaprikaReader"), ("mela", "MelaReader"),
                                      ("recipe_keeper", "RecipeKeeperReader"),
                                      ("plan_to_eat", "PlanToEatReader"), ("json_ld", "JsonLdReader"),
                                      ("copy_me_that", "CopyMeThatReader"), ("crouton", "CroutonReader")])
def test_every_stored_tag_resolves(tag, cls):
    with patch(f"recipeparser.io.formats.{cls}") as reader:
        assert formats.reader_for(tag, sentinel.client) is reader.return_value


def test_mela_kinds_share_one_tag():
    assert {k.reader for k in formats.KINDS if k.id.startswith("mela")} == {"mela"}


def test_crouton_kinds_share_one_tag():
    assert {k.reader for k in formats.KINDS if k.id.startswith("crouton")} == {"crouton"}


def test_unknown_tag_is_loud():
    with pytest.raises(UnknownReaderError):
        formats.reader_for("zip", None)


def test_clients_reach_the_readers_as_today():
    with patch("recipeparser.io.formats.ImageReader") as image, patch("recipeparser.io.formats.PdfReader") as pdf:
        formats.reader_for("image", sentinel.client)
        formats.reader_for("pdf", sentinel.client)
    assert image.call_args.args == (sentinel.client,)
    assert pdf.call_args.kwargs == {"client": sentinel.client}


def test_gate_after_read_is_paprika_alone():
    assert formats.gate_after_read("Library.PaprikaRecipes")
    assert formats.gate_after_read(".paprikarecipes")
    assert not any(formats.gate_after_read(f"x{e}") for e in (".melarecipes", ".zip", ".pdf"))
    assert not formats.gate_after_read(None)


def test_upload_suffixes_are_todays():
    assert dict(formats.recognise("", "image/jpeg").upload_suffix) == {
        "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png"}


def test_libraries_are_todays():
    assert {k.id for k in formats.KINDS if k.library} == {
        "paprika", "mela_library", "recipe_keeper", "copy_me_that", "crouton"}


def test_kinds_for_keeps_registry_order():
    assert [k.id for k in formats.kinds_for("desktop")] == ["epub", "pdf"]
    assert [k.id for k in formats.kinds_for("api")] == [k.id for k in formats.KINDS]


# Review Focus
def test_upper_case_extension():
    assert formats.recognise("MENU.PDF", "").id == "pdf"


def test_crumb_is_recognised_in_any_case():
    assert formats.recognise("Pancakes.crumb", "").id == "crouton_recipe"
    assert formats.recognise("PANCAKES.CRUMB", "").id == "crouton_recipe"


def test_name_that_is_only_an_extension():
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read this file yet\\.$"):
        formats.recognise(".paprikarecipes", "")


@pytest.mark.parametrize("ct", ["application/zip", "application/octet-stream"])
def test_nameless_zip_or_octets_is_the_catch_all(ct):
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read this file yet\\.$"):
        formats.recognise("", ct)


def test_double_extensions():
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read \\.gz files yet\\.$"):
        formats.recognise("book.tar.gz", "")
    assert formats.recognise("notes.melarecipe.zip", "") is formats.LOOK_INSIDE


def test_bad_zips_get_the_zip_sentence(tmp_path):
    truncated = tmp_path / "a.zip"
    truncated.write_bytes(b"PK\x03\x04garbage")
    unmarked = tmp_path / "b.zip"
    with zipfile.ZipFile(unmarked, "w") as zf:
        zf.writestr("recipes.html", "<html></html>")
    for path in (truncated, unmarked):
        with pytest.raises(UnsupportedUploadError, match="Copy Me That or Crouton export"):
            formats.identify_zip(str(path))


def test_plan_to_eat_is_recognised_by_its_csv_extension():
    kind = formats.recognise("MyRecipes.csv", "text/csv")
    assert kind.id == "plan_to_eat"
    assert kind.library is False
    assert kind.desktop_type is None
    assert kind.reader == "plan_to_eat"
    assert formats.gate_after_read("book.csv") is False


def test_a_csv_content_type_alone_is_not_enough():
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read this file yet\\.$"):
        formats.recognise("noext", "text/csv")


@pytest.mark.parametrize("name, ct", [("a.json", ""), ("A.JSONLD", ""), ("recipe.json", "application/octet-stream"),
                                      ("", "application/ld+json")])
def test_json_ld_is_recognised(name, ct):
    assert formats.recognise(name, ct).id == "json_ld"


def test_nameless_plain_json_is_the_catch_all():
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read this file yet\\.$"):
        formats.recognise("", "application/json")


def test_html_is_still_refused():
    with pytest.raises(UnsupportedUploadError, match="^Cayenne can't read \\.html files yet\\.$"):
        formats.recognise("Saved page.html", "text/html")


def test_json_ld_is_api_only_with_no_desktop_type():
    kind = formats.recognise("a.json", "")
    assert (kind.surfaces, kind.desktop_type, kind.library, kind.gate_after_read) == (("api",), None, False, False)
    assert formats.recognise("one.melarecipe", "").id == "mela_recipe"
