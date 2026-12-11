"""
Regression tests for select_reader() in recipeparser.adapters.upload_rules.

Bug fixed: the original condition was:
    if ext == ".paprikarecipes" or (
        not ext and content_type in (...) and filename.lower().endswith(".paprikarecipes")
    ):
The second branch was unreachable — if filename ends with ".paprikarecipes" then
os.path.splitext() will always produce ext == ".paprikarecipes", so `not ext` is
always False.  This broke fallback detection for paprika files sent with a generic
MIME type (application/zip or application/octet-stream).

Gate command: pytest tests/unit/test_select_reader.py -v
"""
from __future__ import annotations

import pytest

from recipeparser.adapters.upload_rules import select_reader


# ---------------------------------------------------------------------------
# Normal extension-based routing
# ---------------------------------------------------------------------------

class TestSelectReaderByExtension:

    def test_pdf_extension_returns_pdf(self):
        assert select_reader("recipe.pdf", "application/pdf") == "pdf"

    def test_epub_extension_returns_epub(self):
        assert select_reader("cookbook.epub", "application/epub+zip") == "epub"

    def test_paprikarecipes_extension_returns_paprika(self):
        """Primary path: .paprikarecipes extension is present."""
        assert select_reader("export.paprikarecipes", "application/zip") == "paprika"

    def test_melarecipes_extension_returns_mela(self):
        assert select_reader("Recipes.melarecipes", "application/zip") == "mela"

    def test_a_single_melarecipe_returns_mela(self):
        assert select_reader("Banana Bread.melarecipe", "application/json") == "mela"

    @pytest.mark.parametrize("content_type", ["application/octet-stream", "application/zip", "", "text/plain"])
    def test_mela_routes_by_extension_whatever_the_content_type(self, content_type):
        """Review Focus 5: a zip is never taken for Paprika, nor refused, because of its label."""
        assert select_reader("Recipes.MELARECIPES", content_type) == "mela"

    def test_paprikarecipes_extension_case_insensitive(self):
        assert select_reader("EXPORT.PAPRIKARECIPES", "application/zip") == "paprika"

    def test_pdf_extension_overrides_content_type(self):
        """Extension takes priority over content-type."""
        assert select_reader("recipe.pdf", "application/octet-stream") == "pdf"

    def test_epub_extension_overrides_content_type(self):
        assert select_reader("book.epub", "application/octet-stream") == "epub"


# ---------------------------------------------------------------------------
# Fallback routing via content-type (Bug 1 regression)
# ---------------------------------------------------------------------------

class TestSelectReaderFallbackContentType:
    """
    These are the cases that were BROKEN before the fix.

    When a browser or HTTP client sends a .paprikarecipes file with a generic
    MIME type (application/zip or application/octet-stream), the old code's
    second branch was unreachable because `not ext` was always False when the
    filename ended with ".paprikarecipes".  The fix splits this into two
    independent `if` statements.
    """

    def test_paprika_via_application_zip_content_type(self):
        """
        Regression: file named 'export.paprikarecipes' sent as application/zip
        must still route to the paprika reader.
        """
        result = select_reader("export.paprikarecipes", "application/zip")
        assert result == "paprika", (
            "Bug 1 regression: paprika file with application/zip content-type "
            "was not routed to the paprika reader"
        )

    def test_paprika_via_octet_stream_content_type(self):
        """
        Regression: file named 'my_recipes.paprikarecipes' sent as
        application/octet-stream must still route to the paprika reader.
        """
        result = select_reader("my_recipes.paprikarecipes", "application/octet-stream")
        assert result == "paprika", (
            "Bug 1 regression: paprika file with application/octet-stream content-type "
            "was not routed to the paprika reader"
        )

    def test_paprika_filename_uppercase_via_octet_stream(self):
        """Case-insensitive filename match must work for the fallback path too."""
        result = select_reader("BACKUP.PAPRIKARECIPES", "application/octet-stream")
        assert result == "paprika"

    def test_zip_is_routed_for_a_look_inside(self):
        """A .zip is decided by what is inside it (identify_zip), after it is saved."""
        assert select_reader("archive.zip", "application/zip") == "zip"
        assert select_reader("EXPORT.ZIP", "application/octet-stream") == "zip"

    def test_pdf_via_octet_stream_still_routes_to_pdf(self):
        """PDF with octet-stream content-type should still route to pdf."""
        result = select_reader("recipe.pdf", "application/octet-stream")
        assert result == "pdf"

    def test_epub_via_octet_stream_still_routes_to_epub(self):
        """EPUB with octet-stream content-type should still route to epub."""
        result = select_reader("cookbook.epub", "application/octet-stream")
        assert result == "epub"


class TestSelectReaderImages:
    """Stage D (INGESTION_API.md, *Input media* 1): photos route to the image reader."""

    @pytest.mark.parametrize(
        "filename,content_type",
        [
            ("IMG_4021.jpg", "image/jpeg"),
            ("page.jpeg", "image/jpeg"),
            ("page.png", "image/png"),
            ("PAGE.JPG", "application/octet-stream"),   # extension wins
            ("blob", "image/jpeg"),                      # no extension: content type decides
            ("blob", "image/jpg"),                       # the non-standard spelling some browsers send
        ],
    )
    def test_photo_routes_to_image(self, filename, content_type):
        assert select_reader(filename, content_type) == "image"

    @pytest.mark.parametrize(
        "filename,content_type",
        [("IMG_1.heic", "image/heic"), ("IMG_1.HEIF", "application/octet-stream"), ("blob", "image/heif")],
    )
    def test_heic_is_refused_plainly(self, filename, content_type):
        with pytest.raises(ValueError) as excinfo:
            select_reader(filename, content_type)
        assert str(excinfo.value) == "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."

    @pytest.mark.parametrize(
        "filename,content_type",
        [("page.webp", "image/webp"), ("PAGE.WEBP", "application/octet-stream"), ("blob", "image/webp")],
    )
    def test_webp_is_refused_plainly(self, filename, content_type):
        """PyMuPDF 1.27.2 fails to open a real WebP file; refuse it plainly, like HEIC."""
        with pytest.raises(ValueError) as excinfo:
            select_reader(filename, content_type)
        assert str(excinfo.value) == "Cayenne can't read WebP photos yet. Share it as a JPEG instead."


class TestSelectReaderSentence:
    """Input media 2: the refusal names the type in a sentence the client shows verbatim."""

    def test_names_the_extension(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("menu.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        assert str(excinfo.value) == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_lower_cases_the_extension(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("MENU.DOCX", "application/octet-stream")
        assert str(excinfo.value).startswith("Cayenne can't read .docx files yet.")

    @pytest.mark.parametrize("name", ["menu.doc", "menu.odt", "menu.rtf", "menu.pages", "menu.txt"])
    def test_a_document_says_what_to_do_instead(self, name):
        """Cayenne F-253: a refused document names the two ways in that work today."""
        ext = name[name.index("."):]
        with pytest.raises(ValueError) as excinfo:
            select_reader(name, "application/octet-stream")
        assert str(excinfo.value) == (
            f"Cayenne can't read {ext} files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_a_document_with_no_extension_is_known_by_its_type(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("upload", "application/msword")
        assert str(excinfo.value) == (
            "Cayenne can't read this file yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_any_other_type_keeps_the_plain_sentence(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("archive.7z", "application/x-7z-compressed")
        assert str(excinfo.value) == "Cayenne can't read .7z files yet."

    def test_no_extension(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("blob", "application/octet-stream")
        assert str(excinfo.value) == "Cayenne can't read this file yet."


class TestSelectReaderExtensionWins:
    """A recognised extension decides first; the content type only fills in when

    the extension is absent or unrecognised (browsers mislabel content types).
    """

    def test_extension_wins_over_mislabeled_heic_content_type(self):
        assert select_reader("photo.jpg", "image/heic") == "image"

    def test_extension_wins_over_mislabeled_image_content_type(self):
        with pytest.raises(ValueError) as excinfo:
            select_reader("menu.docx", "image/jpeg")
        assert str(excinfo.value) == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_content_type_decides_with_no_extension(self):
        assert select_reader("blob", "application/pdf") == "pdf"

    def test_pdf_extension_wins_over_image_content_type(self):
        assert select_reader("scan.pdf", "image/jpeg") == "pdf"
