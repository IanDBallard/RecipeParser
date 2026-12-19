"""
Regression tests for recognise() in recipeparser.io.formats.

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

from recipeparser.exceptions import UnsupportedUploadError
from recipeparser.io import formats
from recipeparser.io.formats import recognise

# ---------------------------------------------------------------------------
# Normal extension-based routing
# ---------------------------------------------------------------------------

class TestRecogniseByExtension:

    def test_pdf_extension_returns_pdf(self):
        assert recognise("recipe.pdf", "application/pdf").reader == "pdf"

    def test_epub_extension_returns_epub(self):
        assert recognise("cookbook.epub", "application/epub+zip").reader == "epub"

    def test_paprikarecipes_extension_returns_paprika(self):
        """Primary path: .paprikarecipes extension is present."""
        assert recognise("export.paprikarecipes", "application/zip").reader == "paprika"

    def test_melarecipes_extension_returns_mela(self):
        assert recognise("Recipes.melarecipes", "application/zip").reader == "mela"

    def test_a_single_melarecipe_returns_mela(self):
        assert recognise("Banana Bread.melarecipe", "application/json").reader == "mela"

    @pytest.mark.parametrize("content_type", ["application/octet-stream", "application/zip", "", "text/plain"])
    def test_mela_routes_by_extension_whatever_the_content_type(self, content_type):
        """Review Focus 5: a zip is never taken for Paprika, nor refused, because of its label."""
        assert recognise("Recipes.MELARECIPES", content_type).reader == "mela"

    def test_paprikarecipes_extension_case_insensitive(self):
        assert recognise("EXPORT.PAPRIKARECIPES", "application/zip").reader == "paprika"

    def test_pdf_extension_overrides_content_type(self):
        """Extension takes priority over content-type."""
        assert recognise("recipe.pdf", "application/octet-stream").reader == "pdf"

    def test_epub_extension_overrides_content_type(self):
        assert recognise("book.epub", "application/octet-stream").reader == "epub"


# ---------------------------------------------------------------------------
# Fallback routing via content-type (Bug 1 regression)
# ---------------------------------------------------------------------------

class TestRecogniseFallbackContentType:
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
        result = recognise("export.paprikarecipes", "application/zip")
        assert result.reader == "paprika", (
            "Bug 1 regression: paprika file with application/zip content-type "
            "was not routed to the paprika reader"
        )

    def test_paprika_via_octet_stream_content_type(self):
        """
        Regression: file named 'my_recipes.paprikarecipes' sent as
        application/octet-stream must still route to the paprika reader.
        """
        result = recognise("my_recipes.paprikarecipes", "application/octet-stream")
        assert result.reader == "paprika", (
            "Bug 1 regression: paprika file with application/octet-stream content-type "
            "was not routed to the paprika reader"
        )

    def test_paprika_filename_uppercase_via_octet_stream(self):
        """Case-insensitive filename match must work for the fallback path too."""
        result = recognise("BACKUP.PAPRIKARECIPES", "application/octet-stream")
        assert result.reader == "paprika"

    def test_zip_is_routed_for_a_look_inside(self):
        """A .zip is decided by what is inside it (identify_zip), after it is saved."""
        assert recognise("archive.zip", "application/zip") is formats.LOOK_INSIDE
        assert recognise("EXPORT.ZIP", "application/octet-stream") is formats.LOOK_INSIDE

    def test_pdf_via_octet_stream_still_routes_to_pdf(self):
        """PDF with octet-stream content-type should still route to pdf."""
        result = recognise("recipe.pdf", "application/octet-stream")
        assert result.reader == "pdf"

    def test_epub_via_octet_stream_still_routes_to_epub(self):
        """EPUB with octet-stream content-type should still route to epub."""
        result = recognise("cookbook.epub", "application/octet-stream")
        assert result.reader == "epub"


class TestRecogniseImages:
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
        assert recognise(filename, content_type).reader == "image"

    @pytest.mark.parametrize(
        "filename,content_type",
        [("IMG_1.heic", "image/heic"), ("IMG_1.HEIF", "application/octet-stream"), ("blob", "image/heif")],
    )
    def test_heic_is_refused_plainly(self, filename, content_type):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise(filename, content_type)
        assert str(excinfo.value) == "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."

    @pytest.mark.parametrize(
        "filename,content_type",
        [("page.webp", "image/webp"), ("PAGE.WEBP", "application/octet-stream"), ("blob", "image/webp")],
    )
    def test_webp_is_refused_plainly(self, filename, content_type):
        """PyMuPDF 1.27.2 fails to open a real WebP file; refuse it plainly, like HEIC."""
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise(filename, content_type)
        assert str(excinfo.value) == "Cayenne can't read WebP photos yet. Share it as a JPEG instead."


class TestRecogniseSentence:
    """Input media 2: the refusal names the type in a sentence the client shows verbatim."""

    def test_names_the_extension(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("menu.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
        assert str(excinfo.value) == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_lower_cases_the_extension(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("MENU.DOCX", "application/octet-stream")
        assert str(excinfo.value).startswith("Cayenne can't read .docx files yet.")

    @pytest.mark.parametrize("name", ["menu.doc", "menu.odt", "menu.rtf", "menu.pages", "menu.txt"])
    def test_a_document_says_what_to_do_instead(self, name):
        """Cayenne F-253: a refused document names the two ways in that work today."""
        ext = name[name.index("."):]
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise(name, "application/octet-stream")
        assert str(excinfo.value) == (
            f"Cayenne can't read {ext} files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_a_document_with_no_extension_is_known_by_its_type(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("upload", "application/msword")
        assert str(excinfo.value) == (
            "Cayenne can't read this file yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_any_other_type_keeps_the_plain_sentence(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("archive.7z", "application/x-7z-compressed")
        assert str(excinfo.value) == "Cayenne can't read .7z files yet."

    def test_no_extension(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("blob", "application/octet-stream")
        assert str(excinfo.value) == "Cayenne can't read this file yet."


class TestRecogniseExtensionWins:
    """A recognised extension decides first; the content type only fills in when

    the extension is absent or unrecognised (browsers mislabel content types).
    """

    def test_extension_wins_over_mislabeled_heic_content_type(self):
        assert recognise("photo.jpg", "image/heic").reader == "image"

    def test_extension_wins_over_mislabeled_image_content_type(self):
        with pytest.raises(UnsupportedUploadError) as excinfo:
            recognise("menu.docx", "image/jpeg")
        assert str(excinfo.value) == (
            "Cayenne can't read .docx files yet. Save it as a PDF, or copy the recipe's text and paste it here."
        )

    def test_content_type_decides_with_no_extension(self):
        assert recognise("blob", "application/pdf").reader == "pdf"

    def test_pdf_extension_wins_over_image_content_type(self):
        assert recognise("scan.pdf", "image/jpeg").reader == "pdf"
