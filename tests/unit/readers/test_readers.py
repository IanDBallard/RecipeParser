"""
Phase 3 gate tests — Reader contracts.

Tests verify that every RecipeReader implementation returns the correct
Chunk shape and InputType for each source kind.

Gate command: pytest tests/unit/readers/ -v
"""

from __future__ import annotations

import gzip
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.models import Chunk, InputType
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.readers.url import UrlReader
from tests.page_gets import page_gets

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_paprikarecipes(entries: List[Dict[str, Any]]) -> str:
    """
    Build a temporary .paprikarecipes ZIP archive from a list of recipe dicts.

    Each dict is gzip-compressed and stored as a .paprikarecipe entry inside
    the ZIP.  Returns the path to the temporary file (caller must delete it).
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for i, entry in enumerate(entries):
            compressed = gzip.compress(json.dumps(entry).encode())
            zf.writestr(f"recipe_{i}.paprikarecipe", compressed)
    buf.seek(0)

    tmp = tempfile.NamedTemporaryFile(
        suffix=".paprikarecipes", delete=False
    )
    tmp.write(buf.read())
    tmp.close()
    return tmp.name


def _write_paprika_archive(tmp_path: Path, entries: List[Dict[str, Any]]) -> Path:
    """
    Build a .paprikarecipes archive under ``tmp_path`` from a list of recipe dicts.

    Each dict is gzip-compressed and stored as a .paprikarecipe entry inside
    the ZIP, matching what PaprikaReader.read_entries expects.
    """
    archive = tmp_path / "export.paprikarecipes"
    with zipfile.ZipFile(archive, "w") as zf:
        for i, entry in enumerate(entries):
            compressed = gzip.compress(json.dumps(entry).encode())
            zf.writestr(f"recipe_{i}.paprikarecipe", compressed)
    return archive


# Minimal valid IngestResponse payload (matches recipeparser/models.py)
_INGEST_RESPONSE_PAYLOAD: Dict[str, Any] = {
    "title": "Test Cake",
    "prep_time": None,
    "cook_time": None,
    "base_servings": 4.0,
    "source_url": None,
    "image_url": None,
    "categories": [],
    "grid_categories": {},
    "structured_ingredients": [
        {
            "id": "ing_01",
            "kind": "ingredient",
            "amount": 1.5,
            "unit": "cups",
            "name": "flour",
            "fallback_string": "1.5 cups flour",
            "converted_amount": None,
            "converted_unit": None,
            "is_ai_converted": False,
        }
    ],
    "tokenized_directions": [
        {"step": 1, "kind": "step", "text": "Mix {{ing_01|1.5 cups flour}}."}
    ],
    "embedding": [0.1] * 1536,
}


# ---------------------------------------------------------------------------
# UrlReader tests
# ---------------------------------------------------------------------------


def test_url_reader_returns_single_chunk_with_url_input_type() -> None:
    """
    UrlReader.read() must return exactly one Chunk with:
    - input_type == InputType.URL
    - source_url == the original URL (not the Jina-prefixed one)
    - text == the body returned by requests.get
    """
    fake_body = "# Chocolate Cake\n\nIngredients: flour, sugar, cocoa" + "\nStir well." * 60
    mock_response = MagicMock()
    mock_response.text = fake_body
    mock_response.raise_for_status = MagicMock()

    with page_gets(return_value=mock_response) as mock_get:
        reader = UrlReader("en")
        source = "https://example.com/chocolate-cake"
        chunks = reader.read(source)

    # Verify Jina prefix was applied
    mock_get.assert_called_once_with(
        f"https://r.jina.ai/{source}", timeout=30
    )

    assert len(chunks) == 1
    chunk = chunks[0]
    assert isinstance(chunk, Chunk)
    assert chunk.input_type == InputType.URL
    assert chunk.source_url == source
    assert chunk.text == fake_body


# ---------------------------------------------------------------------------
# PaprikaReader — legacy entry tests
# ---------------------------------------------------------------------------


def test_paprika_reader_legacy_entry_returns_paprika_legacy_type() -> None:
    """
    A .paprikarecipes entry WITHOUT ``_cayenne_meta`` must produce a Chunk with:
    - input_type == InputType.PAPRIKA_LEGACY
    - text containing the recipe name, ingredients, and directions
    - pre_parsed is None
    - pre_parsed_embedding is None
    """
    entry = {
        "name": "Grandma's Cookies",
        "ingredients": "2 cups flour\n1 cup sugar",
        "directions": "Mix and bake at 350°F for 12 minutes.",
    }
    archive_path = _make_paprikarecipes([entry])

    try:
        reader = PaprikaReader()
        chunks = reader.read(archive_path)
    finally:
        os.unlink(archive_path)

    assert len(chunks) == 1
    chunk = chunks[0]
    assert isinstance(chunk, Chunk)
    assert chunk.input_type == InputType.PAPRIKA_LEGACY
    assert "Grandma's Cookies" in chunk.text
    assert "flour" in chunk.text
    assert "bake" in chunk.text
    assert chunk.pre_parsed is None
    assert chunk.pre_parsed_embedding is None


# ---------------------------------------------------------------------------
# PaprikaReader — Cayenne entry WITH embedding
# ---------------------------------------------------------------------------


def test_paprika_reader_cayenne_entry_with_embedding_returns_cayenne_type() -> None:
    """
    A .paprikarecipes entry WITH ``_cayenne_meta`` that includes an embedding must
    produce a Chunk with:
    - input_type == InputType.PAPRIKA_CAYENNE
    - pre_parsed is a CayenneRecipe instance (embedding is stored separately)
    - pre_parsed_embedding is a list of 1536 floats
    - text is empty (fast-path; no extraction needed)
    """
    from recipeparser.models import CayenneRecipe

    meta = dict(_INGEST_RESPONSE_PAYLOAD)  # includes "embedding"
    entry = {
        "name": "Test Cake",
        "_cayenne_meta": meta,
    }
    archive_path = _make_paprikarecipes([entry])

    try:
        reader = PaprikaReader()
        chunks = reader.read(archive_path)
    finally:
        os.unlink(archive_path)

    assert len(chunks) == 1
    chunk = chunks[0]
    assert isinstance(chunk, Chunk)
    assert chunk.input_type == InputType.PAPRIKA_CAYENNE
    assert chunk.text == ""
    assert isinstance(chunk.pre_parsed, CayenneRecipe)
    assert chunk.pre_parsed.title == "Test Cake"
    assert isinstance(chunk.pre_parsed_embedding, list)
    assert len(chunk.pre_parsed_embedding) == 1536
    assert chunk.pre_parsed_embedding[0] == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# PaprikaReader — Cayenne entry WITHOUT embedding
# ---------------------------------------------------------------------------


def test_paprika_reader_cayenne_entry_without_embedding_returns_cayenne_type_no_embedding() -> None:
    """
    A .paprikarecipes entry WITH ``_cayenne_meta`` but WITHOUT an embedding key
    must produce a Chunk with:
    - input_type == InputType.PAPRIKA_CAYENNE
    - pre_parsed is a CayenneRecipe instance (embedding is stored separately)
    - pre_parsed_embedding is None  (triggers EMBED stage in the pipeline)
    """
    from recipeparser.models import CayenneRecipe

    meta = {k: v for k, v in _INGEST_RESPONSE_PAYLOAD.items() if k != "embedding"}
    entry = {
        "name": "Test Cake",
        "_cayenne_meta": meta,
    }
    archive_path = _make_paprikarecipes([entry])

    try:
        reader = PaprikaReader()
        chunks = reader.read(archive_path)
    finally:
        os.unlink(archive_path)

    assert len(chunks) == 1
    chunk = chunks[0]
    assert isinstance(chunk, Chunk)
    assert chunk.input_type == InputType.PAPRIKA_CAYENNE
    assert isinstance(chunk.pre_parsed, CayenneRecipe)
    assert chunk.pre_parsed_embedding is None


def test_reader_defaults_list_paths() -> None:
    """An entry without ``list_paths`` (an older export) reads as no lists; one with it keeps them."""
    meta = {k: v for k, v in _INGEST_RESPONSE_PAYLOAD.items() if k != "embedding"}
    with_lists = dict(meta, title="With lists", list_paths=[["For Sue"], ["Parties", "Birthday"]])
    archive_path = _make_paprikarecipes([
        {"name": "Old", "_cayenne_meta": meta},
        {"name": "New", "_cayenne_meta": with_lists},
    ])
    try:
        chunks = PaprikaReader().read(archive_path)
    finally:
        os.unlink(archive_path)

    by_title = {c.pre_parsed.title: c.pre_parsed for c in chunks}
    assert by_title[meta["title"]].list_paths == []
    assert by_title["With lists"].list_paths == [["For Sue"], ["Parties", "Birthday"]]


# ---------------------------------------------------------------------------
# PaprikaReader — corrupt _cayenne_meta is a skipped line (D6)
# ---------------------------------------------------------------------------


def test_paprika_reader_corrupt_cayenne_meta_is_skipped() -> None:
    """
    If _cayenne_meta is present but CayenneRecipe validation fails, the entry is
    a skipped line: never a legacy chunk, so it never reaches the AI pipeline.
    """
    entry = {
        "name": "Broken Meta Cake",
        "ingredients": "1 cup sugar",
        "directions": "Bake.",
        # Invalid CayenneRecipe: title must be str, not int
        "_cayenne_meta": {"title": 999},
    }
    archive_path = _make_paprikarecipes([entry])

    try:
        chunks = PaprikaReader().read(archive_path)
    finally:
        os.unlink(archive_path)

    assert len(chunks) == 1
    chunk = chunks[0]
    assert chunk.input_type != InputType.PAPRIKA_LEGACY
    assert chunk.input_type == InputType.PAPRIKA_CAYENNE
    assert chunk.skip_reason is not None and "could not be read" in chunk.skip_reason
    assert chunk.skip_reason.startswith("Broken Meta Cake")
    assert chunk.label == "Broken Meta Cake"
    assert chunk.text == ""
    assert chunk.pre_parsed is None
    assert chunk.pre_parsed_embedding is None


@pytest.mark.parametrize("garbage", ["garbage", [1, 2], 5])
def test_paprika_reader_non_object_cayenne_meta_is_skipped_and_others_still_read(garbage) -> None:
    good = dict(_INGEST_RESPONSE_PAYLOAD)
    archive_path = _make_paprikarecipes(
        [
            {"name": "Good Cake", "_cayenne_meta": good},
            {"name": "", "_cayenne_meta": garbage},
        ]
    )
    try:
        chunks = PaprikaReader().read(archive_path)
    finally:
        os.unlink(archive_path)

    assert len(chunks) == 2
    assert chunks[0].skip_reason is None and chunks[0].pre_parsed is not None
    assert chunks[1].pre_parsed is None
    assert chunks[1].skip_reason == "Untitled recipe: the Cayenne data in this entry could not be read"


@pytest.mark.parametrize(
    "embedding",
    [[0.1] * 1535, [0.1] * 1537, [0.1] * 1535 + [float("nan")], [0.1] * 1535 + [float("inf")], "nope"],
)
def test_paprika_reader_bad_embedding_is_dropped(embedding) -> None:
    meta = dict(_INGEST_RESPONSE_PAYLOAD)
    meta["embedding"] = embedding
    archive_path = _make_paprikarecipes([{"name": "Test Cake", "_cayenne_meta": meta}])
    try:
        chunks = PaprikaReader().read(archive_path)
    finally:
        os.unlink(archive_path)

    assert chunks[0].input_type == InputType.PAPRIKA_CAYENNE
    assert chunks[0].pre_parsed is not None
    assert chunks[0].pre_parsed_embedding is None


def test_contract_archive_reads_as_restores() -> None:
    from recipeparser.core.pipeline import chunk_stages

    path = Path(__file__).resolve().parents[2] / "fixtures" / "cayenne-export-contract.paprikarecipes"
    chunks = PaprikaReader().read(str(path))

    assert chunks
    for chunk in chunks:
        assert chunk.input_type == InputType.PAPRIKA_CAYENNE
        assert chunk.skip_reason is None
        assert chunk.pre_parsed is not None
        assert chunk.pre_parsed_embedding is not None and len(chunk.pre_parsed_embedding) == 1536
        assert chunk_stages(chunk) == ["ASSEMBLE"]
        # Cayenne's export states every recipe's roles; an untagged one states an empty list.
        both = chunk.pre_parsed.title == "Christmas Cake"
        assert chunk.pre_parsed.roles == (["dish", "component"] if both else [])
        video = (
            ("https://www.youtube.com/watch?v=TZaWrYq2IAI", "Beef Stew")
            if chunk.pre_parsed.title == "Lemon Drizzle Cake"
            else (None, None)
        )
        assert (chunk.pre_parsed.video_url, chunk.pre_parsed.video_title) == video
        # The region step's record rides with its original; a drift in Cayenne's export shape fails here,
        # not only in the dropped-record warning.
        original = chunk.pre_parsed.original
        record = None if original is None else original.region_adjustment
        if chunk.pre_parsed.title == "Grandmother's Cake":
            assert record is not None
            dumped = record.model_dump(mode="json")
            assert set(dumped) == {"country", "source_country", "table_version", "lines"}
            assert (dumped["country"], dumped["source_country"]) == ("GB", "US")
            assert len(dumped["lines"]) == 1
        else:
            assert record is None


def test_a_cayenne_entry_that_lost_its_meta_restores_its_book(tmp_path):
    """Cayenne F-1109: Cayenne's Paprika `source` is "Title — Author", so a cited book still reads as the
    book when an archive loses `_cayenne_meta` and goes through the plain Paprika path."""
    from recipeparser.core.citation import book_citation

    path = Path(__file__).resolve().parents[2] / "fixtures" / "cayenne-export-contract.paprikarecipes"
    with zipfile.ZipFile(path) as zf:
        entries = [json.loads(gzip.decompress(zf.read(n))) for n in zf.namelist()]
    entry = next(e for e in entries if e["name"] == "Spices, Salt and Aromatics")
    del entry["_cayenne_meta"]
    assert entry["source"] == "Italian Food — Elizabeth David"

    chunks = PaprikaReader().read(str(_write_paprika_archive(tmp_path, [entry])))

    assert chunks[0].input_type == InputType.PAPRIKA_LEGACY
    assert chunks[0].citation == book_citation("Italian Food", "Elizabeth David")
    assert chunks[0].citation.kind == "book"


# ---------------------------------------------------------------------------
# PaprikaReader — chunk labeling
# ---------------------------------------------------------------------------


def test_paprika_reader_labels_each_chunk_with_the_entry_name(tmp_path):
    """Spec 4.2: a dropped chunk must be nameable, and Paprika supplies real names."""
    archive = _write_paprika_archive(
        tmp_path,
        [{"name": "Sticky Toffee Pudding", "ingredients": "1 cup dates", "directions": "Bake."}],
    )

    chunks = PaprikaReader().read(str(archive))

    assert [c.label for c in chunks] == ["Sticky Toffee Pudding"]


# ---------------------------------------------------------------------------
# PaprikaReader — photo_data decoding (Task 4)
# ---------------------------------------------------------------------------


def test_paprika_photo_data_is_decoded_to_bytes(tmp_path):
    """photo_data is base64 text; image_bytes is typed bytes. Uploading the string
    unchanged would store base64 as a JPEG."""
    import base64

    jpeg = b"\xff\xd8\xff\xe0 not really a jpeg but it is bytes"
    archive = _write_paprika_archive(
        tmp_path,
        [{
            "name": "Photographed Thing",
            "ingredients": "1 cup x",
            "directions": "Cook.",
            "photo": "pg_1.jpg",
            "photo_data": base64.b64encode(jpeg).decode("ascii"),
        }],
    )

    chunks = PaprikaReader().read(str(archive))

    assert chunks[0].image_bytes == jpeg
    assert chunks[0].image_content_type == "image/jpeg"


def test_paprika_png_photo_extension_maps_to_png_content_type(tmp_path):
    """image/jpeg is also _PHOTO_TYPES's fallback for an unrecognised extension,
    so a .jpg-only test cannot tell "derived from the filename" from "took the
    default". A .png entry must map to image/png, not silently fall back."""
    import base64

    png = b"\x89PNG\r\n\x1a\n not really a png but it is bytes"
    archive = _write_paprika_archive(
        tmp_path,
        [{
            "name": "Photographed Thing",
            "ingredients": "1 cup x",
            "directions": "Cook.",
            "photo": "pg_1.png",
            "photo_data": base64.b64encode(png).decode("ascii"),
        }],
    )

    chunks = PaprikaReader().read(str(archive))

    assert chunks[0].image_bytes == png
    assert chunks[0].image_content_type == "image/png"


def test_line_wrapped_photo_data_is_still_decoded(tmp_path):
    """Some exporters wrap base64 at 76 columns (MIME-style, RFC 2045); a photo
    encoded that way must not be dropped as undecodable."""
    import base64

    jpeg = bytes(range(256)) * 4  # long enough that encodebytes actually wraps
    wrapped = base64.encodebytes(jpeg).decode("ascii")
    assert "\n" in wrapped  # sanity: the fixture really does wrap

    archive = _write_paprika_archive(
        tmp_path,
        [{
            "name": "Wrapped Photo",
            "ingredients": "1 cup x",
            "directions": "Cook.",
            "photo": "pg_1.jpg",
            "photo_data": wrapped,
        }],
    )

    chunks = PaprikaReader().read(str(archive))

    assert chunks[0].image_bytes == jpeg
    assert chunks[0].image_content_type == "image/jpeg"


@pytest.mark.parametrize("photo_data", ["!!!not base64!!!", "café", 12345, ["a"]])
def test_unreadable_photo_data_is_dropped_not_raised(tmp_path, photo_data):
    archive = _write_paprika_archive(
        tmp_path,
        [{"name": "Bad Photo", "ingredients": "x", "directions": "y", "photo_data": photo_data}],
    )

    chunks = PaprikaReader().read(str(archive))

    assert chunks[0].image_bytes is None


def test_read_entries_skips_a_member_whose_bytes_are_not_gzip_or_utf8_json(tmp_path):
    """A member that is neither valid gzip nor UTF-8 JSON must be skipped, not
    abort the whole archive (mirrors scripts/extract_unmatched_paprika.py)."""
    archive = tmp_path / "e.paprikarecipes"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.paprikarecipe", gzip.compress(json.dumps({"name": "Kept"}).encode("utf-8")))
        zf.writestr("b.paprikarecipe", b"\xff\xfe\x00not json")

    entries = PaprikaReader().read_entries(str(archive))

    assert [e["name"] for e in entries] == ["Kept"]


@pytest.mark.parametrize(
    "member_bytes",
    [
        pytest.param(b"\xff\xfe\x00not json", id="not-json"),
        pytest.param(b"\x1f\x8bnot really gzip", id="broken-gzip"),
        pytest.param(b"[1, 2, 3]", id="json-not-an-object"),
    ],
)
def test_read_reports_an_unreadable_entry_as_missed_and_keeps_its_neighbours(tmp_path, member_bytes):
    """An entry read() cannot decode reaches the import as a skipped line naming it, so it is
    listed under "What was missed" rather than vanishing from the count."""
    archive = tmp_path / "e.paprikarecipes"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("a.paprikarecipe", gzip.compress(json.dumps(
            {"name": "Kept", "ingredients": "x", "directions": "y"}).encode("utf-8")))
        zf.writestr("Lost Cake.paprikarecipe", member_bytes)

    chunks = PaprikaReader().read(str(archive))

    assert [c.label for c in chunks] == ["Kept", "Lost Cake"]
    assert chunks[0].skip_reason is None
    assert chunks[1].skip_reason == "Lost Cake: could not be read"


class TestPaprikaLegacyMetadata:
    """Design §5.2 — what a legacy entry carries through to the chunk."""

    def test_a_full_entry_yields_meta_source_url_and_a_servings_line(self, tmp_path: Path):
        entry = {
            "name": "Chicken Pie",
            "ingredients": "1 chicken",
            "directions": "Bake it.",
            "prep_time": "20 min",
            "cook_time": "1 hr",
            "servings": "Serves 4 to 6",
            "source_url": "https://example.com/pie",
            "image_url": "https://example.com/pie.jpg",
        }
        archive = _write_paprika_archive(tmp_path, [entry])

        chunk = PaprikaReader().read(str(archive))[0]

        assert chunk.input_type == InputType.PAPRIKA_LEGACY
        assert chunk.source_url == "https://example.com/pie"
        assert chunk.image_url == "https://example.com/pie.jpg"
        assert chunk.meta is not None
        assert chunk.meta.prep_time == "20 min"
        assert chunk.meta.cook_time == "1 hr"
        # The refine stage reads servings out of the text; no parser lives here (P4).
        assert "Servings: Serves 4 to 6" in chunk.text
        assert chunk.text.index("Servings:") < chunk.text.index("Ingredients:")
        assert chunk.text.index("Chicken Pie") < chunk.text.index("Servings:")

    def test_empty_strings_and_a_zero_rating_come_through_as_none(self, tmp_path: Path):
        entry = {
            "name": "Plain",
            "ingredients": "x",
            "directions": "y",
            "prep_time": "",
            "cook_time": "   ",
            "servings": "",
            "source_url": "",
            "image_url": "",
            "rating": 0,
        }
        archive = _write_paprika_archive(tmp_path, [entry])

        chunk = PaprikaReader().read(str(archive))[0]

        assert chunk.source_url is None
        assert chunk.image_url is None
        assert chunk.meta is not None
        assert chunk.meta.prep_time is None
        assert chunk.meta.cook_time is None
        assert chunk.meta.rating is None
        assert "Servings:" not in chunk.text

    def test_an_embedded_photo_wins_over_the_image_url(self, tmp_path: Path):
        # The pipeline uploads bytes in preference; a web address left beside them
        # would outlive the upload and point at the wrong picture.
        import base64

        entry = {
            "name": "Photographed",
            "ingredients": "x",
            "directions": "y",
            "photo": "hero.png",
            "photo_data": base64.b64encode(b"not-really-a-png").decode(),
            "image_url": "https://example.com/stale.jpg",
        }
        archive = _write_paprika_archive(tmp_path, [entry])

        chunk = PaprikaReader().read(str(archive))[0]

        assert chunk.image_bytes == b"not-really-a-png"
        assert chunk.image_content_type == "image/png"
        assert chunk.image_url is None

    def test_a_cayenne_entry_is_untouched_by_any_of_this(self, tmp_path: Path):
        entry = dict(_INGEST_RESPONSE_PAYLOAD)
        archive = _write_paprika_archive(
            tmp_path, [{"name": "Test Cake", "_cayenne_meta": entry}]
        )

        chunk = PaprikaReader().read(str(archive))[0]

        assert chunk.input_type == InputType.PAPRIKA_CAYENNE
        assert chunk.meta is None

    def test_the_metadata_fields_reach_the_chunks_meta_and_the_source_its_citation(self, tmp_path: Path):
        entry = {
            "name": "Chicken Pie",
            "ingredients": "1 chicken",
            "directions": "Bake it.",
            "source": "Bon Appetit",
            "notes": "Chill the dough.",
            "rating": 4,
            "nutritional_info": "520 kcal",
            "description": "A cold-weather pie.",
            "difficulty": "Moderate",
        }
        archive = _write_paprika_archive(tmp_path, [entry])

        chunk = PaprikaReader().read(str(archive))[0]
        meta = chunk.meta

        assert meta is not None
        assert chunk.citation is not None and chunk.citation.title == "Bon Appetit"
        assert meta.notes == "Chill the dough."
        assert meta.rating == 4
        assert meta.nutritional_info == "520 kcal"
        assert meta.description == "A cold-weather pie."
        assert meta.difficulty == "Moderate"


class TestReaderCitations:
    def test_chunk_citation_defaults_to_none(self):
        chunk = Chunk(text="x", input_type=InputType.URL)
        assert chunk.citation is None

    def test_epub_with_metadata_is_a_book_and_writes_no_source_url(self):
        from ebooklib import epub as ebook

        from recipeparser.io.readers.epub import get_book_citation

        book = ebook.EpubBook()
        book.set_title("Italian Food")
        book.add_author("Elizabeth David")
        c = get_book_citation(book)
        assert (c.kind, c.key, c.title, c.author) == ("book", "italian food", "Italian Food", "Elizabeth David")

    def test_epub_without_metadata_is_an_unknown_book(self):
        from ebooklib import epub as ebook

        from recipeparser.io.readers.epub import get_book_citation

        c = get_book_citation(ebook.EpubBook())
        assert (c.kind, c.key, c.title, c.author) == ("unknown", None, None, None)

    def test_pdf_citation_from_metadata(self):
        from recipeparser.io.readers.pdf import _get_book_citation

        doc = MagicMock()
        doc.metadata = {"title": "Classic German Baking", "author": "Luisa Weiss"}
        c = _get_book_citation(doc)
        assert (c.kind, c.title, c.author) == ("book", "Classic German Baking", "Luisa Weiss")
        doc.metadata = {}
        assert _get_book_citation(doc).key is None

    def test_pdf_image_that_cannot_be_extracted_is_logged_with_page_and_xref(self, tmp_path, caplog):
        import logging

        from recipeparser.io.readers.pdf import _extract_page_images

        good = b"x" * 50_000
        doc = MagicMock()
        doc.extract_image.side_effect = lambda xref: (
            (_ for _ in ()).throw(ValueError("bad xref")) if xref == 7 else {"image": good, "ext": "jpeg"}
        )
        page = MagicMock()
        page.get_images.return_value = [(7,), (8,)]

        with caplog.at_level(logging.WARNING, logger="recipeparser.io.readers.pdf"), \
                patch("recipeparser.io.readers.pdf.keep_as_photo", return_value=True):
            names = _extract_page_images(doc, page, 2, str(tmp_path))

        assert names == ["page3_img2.jpeg"]
        warned = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warned) == 1
        assert "page 3" in warned[0].getMessage() and "xref 7" in warned[0].getMessage()

    def test_url_reader_chunk_carries_the_host(self):
        response = MagicMock()
        response.text = "Tomato soup\n1 tin tomatoes\nHeat." + "\nStir well." * 60
        response.raise_for_status = MagicMock()
        with page_gets(return_value=response):
            chunk = UrlReader("en").read("https://www.seriouseats.com/tomato-soup")[0]
        assert chunk.source_url == "https://www.seriouseats.com/tomato-soup"
        assert chunk.citation is not None
        assert (chunk.citation.kind, chunk.citation.key) == ("web", "seriouseats.com")

    def test_paprika_entry_citation_from_its_source(self, tmp_path):
        archive = _write_paprika_archive(tmp_path, [
            {"name": "A", "ingredients": "x", "directions": "y", "source": "Italian Food — Elizabeth David"},
            {"name": "B", "ingredients": "x", "directions": "y", "source": "", "source_url": "https://cooking.nytimes.com/r/1"},
            {"name": "C", "ingredients": "x", "directions": "y", "source": ""},
        ])
        chunks = PaprikaReader().read(str(archive))
        by_label = {c.label: c for c in chunks}
        assert by_label["A"].citation.kind == "book" and by_label["A"].citation.author == "Elizabeth David"
        # A blank source with a URL is the site, not "no source".
        assert by_label["B"].citation.kind == "web" and by_label["B"].citation.key == "cooking.nytimes.com"
        assert by_label["C"].citation.kind == "unknown" and by_label["C"].citation.key is None


# ---------------------------------------------------------------------------
# Refusals — every reader turns "cannot read this" into one predicate sentence
# (the API prefixes the user's filename or URL), and never finishes empty.
# ---------------------------------------------------------------------------


def test_paprika_reader_refuses_a_file_that_is_not_a_zip(tmp_path: Path) -> None:
    from recipeparser.exceptions import PaprikaExtractionError, UnreadableInputError

    path = tmp_path / "recipes.paprikarecipes"
    path.write_bytes(b"hello")
    with pytest.raises(PaprikaExtractionError) as excinfo:
        PaprikaReader().read(str(path))
    assert isinstance(excinfo.value, UnreadableInputError)
    assert str(excinfo.value) == "is not a Paprika export: not a ZIP archive."


def test_paprika_reader_refuses_an_archive_with_no_recipes(tmp_path: Path) -> None:
    from recipeparser.exceptions import PaprikaExtractionError

    path = tmp_path / "recipes.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("readme.txt", "nothing here")
    with pytest.raises(PaprikaExtractionError) as excinfo:
        PaprikaReader().read(str(path))
    assert str(excinfo.value) == "contains no recipes."


# A Paprika library has no size ceiling, so each entry is bounded instead: an entry that
# decompresses past the cap is skipped and its neighbours are kept.
def test_an_entry_over_the_cap_is_skipped_and_its_neighbours_kept() -> None:
    small = {"name": "Toast", "ingredients": "bread", "directions": "toast it"}
    huge = {"name": "Huge", "ingredients": "x", "directions": "y", "notes": "z" * 5000}
    path = _make_paprikarecipes([small, huge, dict(small, name="Jam")])
    try:
        with patch("recipeparser.io.readers.paprika._MAX_ENTRY_BYTES", 1000):
            chunks = PaprikaReader().read(path)
    finally:
        os.unlink(path)
    assert [c.label for c in chunks] == ["Toast", "recipe_1", "Jam"]
    assert chunks[0].skip_reason is None and chunks[2].skip_reason is None
    assert chunks[1].skip_reason is not None
    assert chunks[1].skip_reason.startswith("recipe_1: larger than")


def test_an_uncompressed_entry_over_the_cap_is_skipped(tmp_path: Path) -> None:
    path = tmp_path / "recipes.paprikarecipes"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.paprikarecipe", json.dumps({"name": "Big", "notes": "z" * 5000}))
        zf.writestr("ok.paprikarecipe", json.dumps({"name": "Ok", "ingredients": "a", "directions": "b"}))
    with patch("recipeparser.io.readers.paprika._MAX_ENTRY_BYTES", 1000):
        chunks = PaprikaReader().read(str(path))
    assert [(c.label, c.skip_reason is None) for c in chunks] == [("big", False), ("Ok", True)]


def test_read_takes_one_entry_at_a_time_rather_than_listing_them_all() -> None:
    """read() walks the archive entry by entry, so a library's decoded JSON is never all in
    memory at once; read_entries() (the scripts' list form) is not on its path."""
    path = _make_paprikarecipes([{"name": "Toast", "ingredients": "bread", "directions": "toast it"}])
    try:
        with patch.object(PaprikaReader, "read_entries", side_effect=AssertionError("read() listed every entry")):
            chunks = PaprikaReader().read(path)
    finally:
        os.unlink(path)
    assert [c.label for c in chunks] == ["Toast"]


def _empty_stream() -> Any:
    """A real, empty urllib3 body: the reader's direct fallback reads it after Jina's answer."""
    import io

    import urllib3

    return urllib3.HTTPResponse(io.BytesIO(b""), preload_content=False)


def test_url_reader_turns_an_http_error_into_one_sentence() -> None:
    import requests

    from recipeparser.exceptions import UnreadableInputError, UrlFetchError

    response = MagicMock(status_code=404, raw=_empty_stream())
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    with page_gets(return_value=response):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read("https://example.com/gone")
    assert isinstance(excinfo.value, UnreadableInputError)
    assert str(excinfo.value) == "could not be fetched (HTTP 404)."


def test_url_reader_turns_a_timeout_into_one_sentence() -> None:
    import requests

    from recipeparser.exceptions import UrlFetchError

    with page_gets(side_effect=requests.Timeout()):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read("https://example.com/slow")
    assert str(excinfo.value) == "did not respond in time."


def test_url_reader_refuses_an_empty_page() -> None:
    from recipeparser.exceptions import UrlFetchError

    response = MagicMock(text="   \n", status_code=200, raw=_empty_stream())
    response.raise_for_status = MagicMock()
    with page_gets(return_value=response):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read("https://example.com/blank")
    assert str(excinfo.value) == "contains no readable text."


def test_url_reader_refuses_a_bot_protection_challenge_page() -> None:
    """
    Jina fetches a page on our behalf, so a site's Cloudflare-style JS
    challenge (a "Just a moment..." interstitial with a Ray ID) comes back
    as a 200 with real-looking but non-recipe text. That must be refused,
    not silently treated as a zero-recipe page — see thewoksoflife.com,
    2026-09-24.
    """
    from recipeparser.exceptions import SiteRefusedError, UrlFetchError

    challenge_body = (
        "Title: Just a moment...\n\n"
        "URL Source: https://example.com/some-recipe\n\n"
        "Markdown Content:\n"
        "**Requested Host:**example.com  \n"
        "**Ray ID:**a4030a307d38d990  \n"
        "**Client IP:**2600:1900:0:2d12::1d00\n\n"
        "[Open Support Ticket](https://portal.example.com/tickets/new)\n\n"
        "Please include these details when opening a support ticket so we "
        "can quickly locate the challenged request."
    )
    response = MagicMock(text=challenge_body, status_code=200, raw=_empty_stream())
    response.raise_for_status = MagicMock()
    with page_gets(return_value=response):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read("https://example.com/some-recipe")
    # A refusal of automated readers since Cayenne F-480: typed, with the host, and saying what works.
    assert isinstance(excinfo.value, SiteRefusedError)
    assert excinfo.value.host == "example.com"
    assert str(excinfo.value) == (
        "is blocked by the site's bot-protection challenge page. "
        "Open it in your browser, copy the recipe and paste its text in place of the link."
    )


class TestPaprikaTimesWrittenAsSteps:
    """Cayenne Fix Roadmap F-688: a time listing every step is stored as its total."""

    def test_a_cook_time_written_as_steps_carries_its_total_and_keeps_the_steps(self, tmp_path: Path):
        steps = "2 minutes (fry baris) + 4 minutes (fry onions) + 30 minutes (simmer bari)"
        entry = {"name": "Bari Curry", "ingredients": "1 cup baris", "directions": "Fry.",
                 "prep_time": "10 mins", "cook_time": steps}
        chunk = PaprikaReader().read(str(_write_paprika_archive(tmp_path, [entry])))[0]

        assert chunk.meta.cook_time == f"36 minutes ({steps})"
        assert chunk.meta.prep_time == "10 mins"

    def test_a_time_that_is_not_a_sum_is_kept_as_written(self, tmp_path: Path):
        written = "10 MINS, PLUS MAKING THE BASE CURRY SAUCE"
        entry = {"name": "Curry", "ingredients": "1 onion", "directions": "Cook.", "prep_time": written}
        chunk = PaprikaReader().read(str(_write_paprika_archive(tmp_path, [entry])))[0]

        assert chunk.meta.prep_time == written
