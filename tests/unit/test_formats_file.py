import json
from pathlib import Path

from recipeparser.io import formats

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "import-formats.json"


def test_formats_file_is_fresh():
    assert FIXTURE.read_bytes().decode("utf-8") == formats.render(), (
        "Regenerate it: python -m recipeparser.io.formats")


def test_formats_file_holds_no_reader_internals():
    doc = json.loads(formats.render())
    assert doc["zip_extension"] == ".zip"
    assert set(doc["kinds"][0]) == {"id", "label", "arrives", "extensions", "content_types", "zip",
                                    "library", "surfaces", "desktop_type"}
    assert set(doc["refusals"][0]) == {"id", "extensions", "content_types", "by_extension", "by_content_type"}
