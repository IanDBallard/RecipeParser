"""load_pdf on the job path: a scan is read through vision OCR, not refused (Input media 1)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pymupdf  # PyMuPDF
import pytest

from recipeparser.config import MAX_CHUNK_CHARS
from recipeparser.core.models import InputType
from recipeparser.exceptions import PdfExtractionError
from recipeparser.io.readers.pdf import PdfReader, extract_text_from_pdf, load_pdf


def _pdf(tmp_path: Path, text: str, name: str = "scan.pdf") -> str:
    doc = pymupdf.open()
    page = doc.new_page()
    if text:
        page.insert_text((72, 72), text)
    doc.set_metadata({"title": "Scanned Book", "author": "A. Cook"})
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return str(path)


def _two_page_pdf(tmp_path: Path, name: str = "scan.pdf") -> str:
    """A two-page (blank) PDF — pages carry no text layer, so pre-flight still sees a scan."""
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    doc.set_metadata({"title": "Scanned Book", "author": "A. Cook"})
    path = tmp_path / name
    doc.save(str(path))
    doc.close()
    return str(path)


def _client(text: str) -> MagicMock:
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text=text)
    return client


def _client_per_page(texts: list) -> MagicMock:
    """A client whose vision call returns the next text in ``texts`` each time
    it is called — one call per page, as ``extract_text_via_vision`` makes."""
    client = MagicMock()
    client.models.generate_content.side_effect = [MagicMock(text=t) for t in texts]
    return client


def test_a_scan_without_a_client_is_still_refused(tmp_path):
    with pytest.raises(PdfExtractionError, match="little or no extractable text"):
        load_pdf(_pdf(tmp_path, ""), str(tmp_path / "out"))


def test_a_scan_with_a_client_is_transcribed_into_one_chunk_when_short(tmp_path):
    client = _client("Soup\n\n2 onions\n\nSimmer.")
    citation, _image_dir, images, raw_chunks = load_pdf(_pdf(tmp_path, ""), str(tmp_path / "out"), client=client)
    assert raw_chunks == ["Soup\n\n2 onions\n\nSimmer."]     # ruling 3 amended: split to the chunk cap
    assert images == set()                                    # the page images are the scan itself
    assert (citation.kind, citation.title, citation.author) == ("book", "Scanned Book", "A. Cook")
    client.models.generate_content.assert_called_once()


def test_a_long_transcript_is_split_to_the_chunk_cap(tmp_path):
    """The OCR branch used to return one chunk for the whole document, up to
    four times MAX_CHUNK_CHARS — exactly the shape that made EXTRACT return
    truncated JSON. It must come back split to the repo's chunk cap instead
    (ruling 3 amended)."""
    # Each page's transcript is comfortably under the cap on its own, but the
    # two together (joined by extract_text_via_vision's blank-line separator)
    # clear it — the shape that lets pack() group them back apart cleanly.
    # One vision call per page, so the mock client returns one page's text per
    # call rather than the whole multi-page transcript in one go.
    unit = "Soup recipe filler. "
    target_len = int(MAX_CHUNK_CHARS * 0.6)
    page_text = (unit * (target_len // len(unit) + 1))[:target_len]
    page_one = f"PAGE-ONE {page_text}"
    page_two = f"PAGE-TWO {page_text}"
    assert len(page_one) + len(page_two) > MAX_CHUNK_CHARS

    client = _client_per_page([page_one, page_two])
    _citation, _image_dir, _images, raw_chunks = load_pdf(
        _two_page_pdf(tmp_path), str(tmp_path / "out"), client=client
    )

    assert len(raw_chunks) > 1
    assert all(chunk.strip() for chunk in raw_chunks)
    assert all(len(chunk) <= MAX_CHUNK_CHARS for chunk in raw_chunks)
    joined = "".join(raw_chunks)
    assert "PAGE-ONE" in joined
    assert "PAGE-TWO" in joined
    assert client.models.generate_content.call_count == 2   # one vision call per page


def test_a_text_pdf_never_calls_the_client(tmp_path):
    client = _client("must not be read")
    long_text = ("Roast chicken. " * 40).strip()              # well over 100 chars on the page
    _c, _d, _i, raw_chunks = load_pdf(_pdf(tmp_path, long_text), str(tmp_path / "out"), client=client)
    assert raw_chunks and "Roast chicken." in raw_chunks[0]
    client.models.generate_content.assert_not_called()


def test_the_reader_passes_its_client_through(tmp_path):
    client = _client("Soup\n\n2 onions\n\nSimmer.")
    chunks = PdfReader(client=client).read(_pdf(tmp_path, ""))
    assert len(chunks) == 1
    assert chunks[0].input_type is InputType.PDF
    assert chunks[0].text.startswith("Soup")
    assert chunks[0].citation.title == "Scanned Book"


def test_the_reader_without_a_client_keeps_the_refusal(tmp_path):
    with pytest.raises(PdfExtractionError):
        PdfReader().read(_pdf(tmp_path, ""))


def test_a_scan_over_the_ocr_cap_is_refused_before_any_vision_call(tmp_path, monkeypatch):
    from recipeparser.io.readers import pdf as pdf_mod

    monkeypatch.setattr(pdf_mod, "PDF_OCR_MAX_PAGES", 1)
    client = _client("must not be read")
    doc = pymupdf.open()
    doc.new_page()
    doc.new_page()
    path = tmp_path / "two-blank-pages.pdf"
    doc.save(str(path))
    doc.close()
    with pytest.raises(PdfExtractionError) as excinfo:
        load_pdf(str(path), str(tmp_path / "out"), client=client)
    # What a cook reads, after their file's name (Cayenne bug report c710658a): the limit,
    # why there is one, and what to do instead.
    assert str(excinfo.value) == (
        "is a scan of 2 pages, and the limit for a scan is 1. AI has to transcribe every scanned page, "
        "which takes far more computing, and costs far more, than reading a PDF that has real text. "
        "Import just the pages you want, or a copy whose text you can select."
    )
    client.models.generate_content.assert_not_called()


def test_a_password_protected_document_is_refused_before_any_ocr(tmp_path):
    # PyMuPDF will not save a zero-page document, so the "no pages" branch has
    # no fixture; the password branch of _check_document proves the order.
    client = _client("x")
    doc = pymupdf.open()
    doc.new_page()
    path = tmp_path / "locked.pdf"
    doc.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="secret")
    doc.close()
    with pytest.raises(PdfExtractionError, match="password-protected"):
        load_pdf(str(path), str(tmp_path / "out"), client=client)
    client.models.generate_content.assert_not_called()


# The refusal sentences are predicates about the file, and never name the
# server's temp path: the API prefixes the user's own filename.

def test_the_password_refusal_is_one_sentence_without_the_path(tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    path = tmp_path / "locked.pdf"
    doc.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="secret")
    doc.close()
    with pytest.raises(PdfExtractionError) as excinfo:
        load_pdf(str(path), str(tmp_path / "out"), client=_client("x"))
    assert str(excinfo.value) == "is password-protected."


def test_the_scan_refusal_names_no_path(tmp_path):
    with pytest.raises(PdfExtractionError) as excinfo:
        load_pdf(_pdf(tmp_path, ""), str(tmp_path / "out"))
    assert str(tmp_path) not in str(excinfo.value)
    assert str(excinfo.value).startswith("has little or no extractable text")


def test_the_scan_refusal_says_what_to_do(tmp_path):
    """#317: a reader told only that the file "may be a scan" did not know what to do next."""
    with pytest.raises(PdfExtractionError) as excinfo:
        load_pdf(_pdf(tmp_path, ""), str(tmp_path / "out"))
    assert str(excinfo.value) == (
        "has little or no extractable text: it looks like a scan, which holds only pictures of its pages. "
        "Run it through an OCR program first (OCRmyPDF is a free one), then use the copy that makes."
    )


# The scan test reads the whole document, not its first pages: a scanned cookbook's
# opening pages are often blank or nearly so, and a scan can open with a typed page.

def _pages_pdf(tmp_path: Path, texts: list) -> str:
    doc = pymupdf.open()
    for text in texts:
        page = doc.new_page()
        if text:
            page.insert_textbox(pymupdf.Rect(72, 72, 520, 770), text)
    path = tmp_path / "book.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


PAGE_OF_TEXT = "Roast the chicken until it is done. " * 20


def test_a_book_whose_first_pages_are_blank_is_read(tmp_path):
    path = _pages_pdf(tmp_path, [""] * 8 + [PAGE_OF_TEXT] * 12)
    _c, _d, _i, raw_chunks = load_pdf(path, str(tmp_path / "out"))
    assert "Roast the chicken" in "".join(raw_chunks)


def test_a_book_with_a_photo_facing_every_page_of_text_is_read(tmp_path):
    path = _pages_pdf(tmp_path, ["", PAGE_OF_TEXT] * 20)
    _c, _d, _i, raw_chunks = load_pdf(path, str(tmp_path / "out"))
    assert "Roast the chicken" in "".join(raw_chunks)


def test_a_scan_that_opens_with_typed_pages_is_still_a_scan(tmp_path):
    path = _pages_pdf(tmp_path, [PAGE_OF_TEXT] + [""] * 39)
    with pytest.raises(PdfExtractionError, match="looks like a scan"):
        load_pdf(path, str(tmp_path / "out"))


def test_a_file_that_is_not_a_pdf_is_refused_without_the_path(tmp_path):
    path = tmp_path / "not-a-document.pdf"
    path.write_bytes(b"hello")
    with pytest.raises(PdfExtractionError) as excinfo:
        load_pdf(str(path), str(tmp_path / "out"))
    # PyMuPDF's own text names the file on Linux, so it must not be echoed.
    assert str(excinfo.value) == "could not be opened as a PDF."


# F-069: the CLI's extract_text_from_pdf kept its own copy of the scan test, with
# its own sentence. It now asks the same question load_pdf asks.

def test_the_cli_refuses_a_scan_without_a_client_in_the_reader_s_words(tmp_path):
    path = _pdf(tmp_path, "")
    with pytest.raises(PdfExtractionError) as cli:
        extract_text_from_pdf(path)
    with pytest.raises(PdfExtractionError) as reader:
        load_pdf(path, str(tmp_path / "out"))
    assert str(cli.value) == str(reader.value)
    assert str(cli.value).startswith("has little or no extractable text")


def test_the_cli_keeps_the_ocr_page_cap_too(tmp_path, monkeypatch):
    from recipeparser.io.readers import pdf as pdf_mod

    monkeypatch.setattr(pdf_mod, "PDF_OCR_MAX_PAGES", 1)
    client = _client("must not be read")
    with pytest.raises(PdfExtractionError, match="the limit for a scan is 1"):
        extract_text_from_pdf(_two_page_pdf(tmp_path), client=client)
    client.models.generate_content.assert_not_called()


def test_the_cli_transcribes_a_scan_with_a_client(tmp_path):
    client = _client("Pancakes, flour, milk, eggs.")
    assert "Pancakes" in extract_text_from_pdf(_pdf(tmp_path, ""), client=client)
