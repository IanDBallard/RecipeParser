"""Tests for recipeparser.io.readers.epub — EPUB parsing, chunking, image extraction."""
import zipfile
from typing import Optional
from unittest.mock import MagicMock

import ebooklib
import pytest
from ebooklib import epub

from recipeparser.config import MIN_PHOTO_BYTES
from recipeparser.io.readers.epub import (
    extract_all_images,
    extract_chapters_with_image_markers,
    is_recipe_candidate,
    load_epub,
    read_epub,
    split_large_chunk,
)

# ---------------------------------------------------------------------------
# is_recipe_candidate
# ---------------------------------------------------------------------------

class TestIsRecipeCandidate:
    """True positives — text that should be flagged as recipe content."""

    def test_clear_recipe_passes(self):
        text = (
            "Chocolate Chip Cookies\n"
            "Ingredients\n"
            "2 cups flour\n"
            "1 tsp baking soda\n"
            "1 tbsp vanilla extract\n"
            "Directions\n"
            "Preheat oven to 375F. Mix dry ingredients. Bake for 12 mins."
        )
        assert is_recipe_candidate(text) is True

    def test_metric_recipe_passes(self):
        text = (
            "Vegetable Soup\n"
            "200 gram carrots\n"
            "500 ml stock\n"
            "Method\n"
            "Simmer for 20 minutes. Stir occasionally."
        )
        assert is_recipe_candidate(text) is True

    def test_recipe_with_imperial_units_passes(self):
        text = (
            "Roast Chicken\n"
            "1 lb chicken\n"
            "2 oz butter\n"
            "Directions\n"
            "Roast at 400F for 1 hour."
        )
        assert is_recipe_candidate(text) is True

    def test_table_of_contents_rejected(self):
        text = (
            "Table of Contents\n"
            "Chapter 1: Introduction ........ 3\n"
            "Chapter 2: Breakfast ........... 10\n"
            "Chapter 3: Desserts ............ 45\n"
        )
        assert is_recipe_candidate(text) is False

    def test_author_bio_rejected(self):
        text = (
            "About the Author\n"
            "Jane Smith is an award-winning food writer who has spent twenty years "
            "travelling the world in search of great flavours. She lives in Vermont "
            "with her husband and two cats."
        )
        assert is_recipe_candidate(text) is False

    def test_copyright_page_rejected(self):
        text = (
            "Copyright © 2024 Jane Smith. All rights reserved.\n"
            "Published by Culinary Press. ISBN 978-0-000-00000-0.\n"
            "No part of this publication may be reproduced without permission."
        )
        assert is_recipe_candidate(text) is False

    def test_only_quantity_keywords_no_structure_rejected(self):
        """Grocery list: has units but no cooking verbs or section headings."""
        text = (
            "Shopping list:\n"
            "2 cups milk\n"
            "1 lb butter\n"
            "3 oz cheese\n"
        )
        assert is_recipe_candidate(text) is False

    def test_only_structure_keywords_no_quantities_rejected(self):
        """Essay about baking: has verbs but no measurement units."""
        text = (
            "The art of baking is all about technique. You preheat the oven, "
            "you bake the dough, you let it simmer in its own warmth. "
            "Great bakers stir with intention and fold with care."
        )
        assert is_recipe_candidate(text) is False

    def test_exactly_threshold_passes(self):
        """Exactly 2 quantity keywords and 1 structure keyword — should pass."""
        text = "Use 1 cup flour and 1 tbsp oil. Then bake until golden."
        assert is_recipe_candidate(text) is True

    def test_one_quantity_keyword_fails(self):
        """Only 1 quantity keyword — should fail even with structure keywords."""
        text = "Add 1 cup of love. Bake with care. Stir the soul."
        assert is_recipe_candidate(text) is False

    def test_case_insensitive(self):
        """Keywords must be detected regardless of case."""
        text = "Use 2 CUPS flour and 1 TBSP sugar. PREHEAT the oven."
        assert is_recipe_candidate(text) is True

    def test_back_of_book_index_rejected(self):
        """The Food Lab's index names a cup, a tablespoon and a bake on every page, and the
        model turned its titles into recipes ("Roast the prime rib to perfection.", #241)."""
        text = (
            "INDEX\n"
            "Page numbers listed correspond to the print edition of this book.\n"
            "Beef roasts.\nSee also\nPrime Rib\n"
            "best cooking methods, 630–33\n"
            "best size to buy, 628\n"
            "Tender Italian Meatballs with Rich Tomato Sauce,\n536,\n538–39,\n541\n"
            "Basic Quick Waffles, 157\n"
            "Caper(s)\nBasic Tartar Sauce, 383\n"
            "Extra-Tangy Tartar Sauce, 894,\n895\n"
            "1 cup flour, ratio for biscuits, 158–62\n"
            "tablespoon, volume and weight conversions, 9\n"
            "bake times, 166\nsimmer, temperature of, 190\nstir-fries, 448–50\n"
        )
        assert is_recipe_candidate(text) is False

    def test_recipe_with_lines_ending_in_numbers_passes(self):
        """A short recipe's yield and step numbers end in digits; it is not an index."""
        text = (
            "BASIC TARTAR SAUCE\nMAKES ABOUT 1 CUP\nSERVES 4\n"
            "1/2 cup mayonnaise\n2 tablespoons sweet pickle relish\n1 teaspoon sugar\n"
            "Step 1\nCombine everything and stir.\nStep 2\nRefrigerate for 1 hour.\n"
        )
        assert is_recipe_candidate(text) is True


# ---------------------------------------------------------------------------
# split_large_chunk
# ---------------------------------------------------------------------------

class TestSplitLargeChunk:

    def test_short_chunk_unchanged(self):
        text = "Short text that fits in one chunk."
        result = split_large_chunk(text, max_chars=1000)
        assert result == [text]

    def test_chunk_at_exact_limit_unchanged(self):
        text = "x" * 100
        result = split_large_chunk(text, max_chars=100)
        assert result == [text]

    def test_oversized_chunk_splits(self):
        para_a = "A" * 60
        para_b = "B" * 60
        para_c = "C" * 60
        text = f"{para_a}\n\n{para_b}\n\n{para_c}"
        result = split_large_chunk(text, max_chars=100)
        assert len(result) > 1

    def test_all_content_preserved_after_split(self):
        """Joining all split parts should reconstruct the original (minus joining separators)."""
        paras = ["Paragraph number " + str(i) + ". " + ("word " * 20) for i in range(20)]
        text = "\n\n".join(paras)
        parts = split_large_chunk(text, max_chars=200)
        reconstructed = "\n\n".join(parts)
        for para in paras:
            assert para in reconstructed

    def test_no_part_exceeds_max_chars(self):
        """As long as individual paragraphs are smaller than max_chars, no part should exceed it."""
        paras = ["word " * 30 for _ in range(50)]
        text = "\n\n".join(paras)
        max_chars = 500
        parts = split_large_chunk(text, max_chars=max_chars)
        for part in parts:
            assert len(part) <= max_chars + 200

    def test_single_oversized_paragraph_stays_intact(self):
        """A single paragraph larger than max_chars cannot be split further — it stays whole."""
        text = "word " * 1000
        parts = split_large_chunk(text, max_chars=100)
        assert len(parts) == 1
        assert parts[0] == text

    # -----------------------------------------------------------------------
    # #241: a part must not end on a recipe's heading, and the last part must
    # not be a scrap. Austin Breakfast Tacos lost "Barbacoa and Egg Taco" when
    # the split fell between its small-caps heading and its one-paragraph body.
    # -----------------------------------------------------------------------

    _PROSE = "This is one line of an interview, long enough to read."
    _HEADING = ["B", "REAKFAST", "T", "ACO", "R", "ECIPE"]
    _BODY = "You can always find barbacoa in different stores; finish the eggs with the barbacoa on top."

    def test_a_heading_is_kept_with_the_recipe_after_it(self):
        """The split that would land just after a heading moves the heading forward."""
        # Two even parts of ~619 chars: the cut falls inside the heading.
        lines = [self._PROSE] * 11 + self._HEADING + [self._BODY] + [self._PROSE] * 9
        parts = split_large_chunk("\n".join(lines), max_chars=1000)

        assert len(parts) == 2
        heading = "\n".join(self._HEADING)
        assert f"{heading}\n{self._BODY}" in parts[1]
        assert parts[0].endswith(self._PROSE)

    def test_the_last_part_is_not_a_scrap(self):
        """A chapter just over the limit splits into two even parts, not a full one and a tail."""
        lines = [self._PROSE] * 17 + self._HEADING + [self._BODY]
        text = "\n".join(lines)
        assert 1000 < len(text) < 1200  # greedy filling cut this into ~1000 and a scrap

        parts = split_large_chunk(text, max_chars=1000)

        assert len(parts) == 2
        assert min(len(p) for p in parts) > len(text) / 4
        heading = "\n".join(self._HEADING)
        assert f"{heading}\n{self._BODY}" in parts[-1]

    def test_parts_are_even_when_lines_are_equal(self):
        lines = [f"line {i:02d} " + "word " * 8 for i in range(30)]  # 48 chars each
        parts = split_large_chunk("\n".join(lines), max_chars=600)

        assert len(parts) == 3
        assert max(len(p) for p in parts) - min(len(p) for p in parts) <= 50
        assert all(len(p) <= 600 for p in parts)

    # -----------------------------------------------------------------------
    # Task 7b: EPUB chapter text has single "\n" breaks and no "\n\n" at all,
    # so the paragraph split above never triggers and MAX_CHUNK_CHARS is dead
    # for every EPUB. These tests cover the "\n" fallback fix.
    # -----------------------------------------------------------------------

    def test_single_newline_breaks_split_into_fitting_parts(self):
        """The real bug: text with only single '\n' breaks (no blank lines at
        all) must still be split so every part fits, not returned whole."""
        lines = [f"line {i} " + ("word " * 5) for i in range(30)]
        text = "\n".join(lines)
        max_chars = 200
        assert len(text) > max_chars  # sanity: this really is oversized

        parts = split_large_chunk(text, max_chars=max_chars)

        assert len(parts) > 1
        for part in parts:
            assert len(part) <= max_chars

    def test_oversized_paragraph_with_internal_newlines_falls_back_to_line_split(self):
        """A '\n\n'-delimited paragraph that alone exceeds max_chars, but has
        single '\n' breaks inside it, must be split further rather than kept
        whole (unlike test_single_oversized_paragraph_stays_intact, which has
        no internal breaks at all)."""
        small_para = "A" * 20
        oversized_para = "\n".join(f"line {i}" for i in range(20))
        assert len(oversized_para) > 100  # sanity: oversized without \n\n
        text = f"{small_para}\n\n{oversized_para}"
        max_chars = 100

        parts = split_large_chunk(text, max_chars=max_chars)

        for part in parts:
            assert len(part) <= max_chars

    def test_paragraphs_that_already_fit_are_not_touched_by_the_fallback(self):
        """Guards against over-eager splitting: a '\n\n'-derived part that
        already fits within max_chars must be returned untouched by the '\n'
        fallback, even when it happens to contain an internal newline."""
        para1 = "A" * 20
        para2 = "line one\nline two"  # fits; has an internal "\n"
        para3 = "B" * 20
        text = f"{para1}\n\n{para2}\n\n{para3}"
        max_chars = 25

        result = split_large_chunk(text, max_chars=max_chars)

        assert result == [para1, para2, para3]

    def test_split_invariant_fits_or_has_no_split_point_and_preserves_content(self):
        """Property test: for each case below, every returned part is
        <= max_chars UNLESS it has no '\n\n' or '\n' left to split on (in
        which case it is returned whole, matching
        test_single_oversized_paragraph_stays_intact). Concatenating the
        parts must recover the original text's non-whitespace content
        exactly — no character dropped, duplicated, or reordered."""
        cases = [
            ("Short text that fits.", 1000),
            ("\n\n".join(["A" * 20, "B" * 20, "C" * 20]), 30),
            ("\n".join(f"line {i} filler text here" for i in range(25)), 150),
            ("word " * 500, 50),  # no "\n\n" and no "\n" — cannot be split further
        ]

        for text, max_chars in cases:
            parts = split_large_chunk(text, max_chars=max_chars)

            for part in parts:
                if len(part) > max_chars:
                    assert "\n\n" not in part and "\n" not in part, (
                        f"oversized part still has a split point: {part!r}"
                    )

            original_content = "".join(text.split())
            reconstructed = "".join("".join(part.split()) for part in parts)
            assert reconstructed == original_content, f"content mismatch for case: {text!r}"


# ---------------------------------------------------------------------------
# extract_chapters_with_image_markers
# ---------------------------------------------------------------------------

class TestExtractChaptersWithImageMarkers:

    def _make_mock_book(self, items):
        mock_book = MagicMock()
        mock_items = []
        for (item_type, content) in items:
            item = MagicMock()
            item.get_type.return_value = item_type
            item.get_body_content.return_value = content.encode("utf-8")
            mock_items.append(item)
        mock_book.get_items.return_value = mock_items
        return mock_book

    def test_img_tag_replaced_with_marker(self):
        html = '<html><body><img src="images/photo.jpg"/><p>Some text</p></body></html>'
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book)
        assert len(chunks) == 1
        assert "[IMAGE: photo.jpg]" in chunks[0]
        assert "<img" not in chunks[0]

    def test_src_path_stripped_to_basename(self):
        html = '<html><body><img src="../../OEBPS/images/deep/nested/photo.png"/></body></html>'
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book)
        assert "[IMAGE: photo.png]" in chunks[0]

    def test_img_without_src_not_inserted(self):
        html = '<html><body><img alt="decorative"/><p>Some text</p></body></html>'
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book)
        assert "[IMAGE:" not in chunks[0]

    def test_non_document_items_skipped(self):
        items = [
            (ebooklib.ITEM_IMAGE, ""),
            (ebooklib.ITEM_DOCUMENT, "<html><body><p>Recipe text</p></body></html>"),
        ]
        book = self._make_mock_book(items)
        chunks = extract_chapters_with_image_markers(book)
        assert len(chunks) == 1

    def test_empty_document_excluded(self):
        html = "<html><body>   </body></html>"
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book)
        assert chunks == []

    def test_multiple_images_all_replaced(self):
        html = (
            '<html><body>'
            '<img src="img1.jpg"/>'
            '<p>Pasta recipe here</p>'
            '<img src="img2.jpg"/>'
            '<p>Salad recipe here</p>'
            '</body></html>'
        )
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book)
        assert "[IMAGE: img1.jpg]" in chunks[0]
        assert "[IMAGE: img2.jpg]" in chunks[0]

    def test_qualifying_filter_suppresses_small_image(self):
        """Images not in qualifying_images set must be silently removed."""
        html = (
            '<html><body>'
            '<img src="small_icon.jpg"/>'
            '<img src="hero.jpg"/>'
            '<p>Some recipe text here</p>'
            '</body></html>'
        )
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book, qualifying_images={"hero.jpg"})
        assert "[IMAGE: hero.jpg]" in chunks[0]
        assert "small_icon.jpg" not in chunks[0]

    def test_qualifying_filter_none_passes_all(self):
        """Without a qualifying set, all images get markers (backward-compat)."""
        html = '<html><body><img src="any.jpg"/><p>text</p></body></html>'
        book = self._make_mock_book([(ebooklib.ITEM_DOCUMENT, html)])
        chunks = extract_chapters_with_image_markers(book, qualifying_images=None)
        assert "[IMAGE: any.jpg]" in chunks[0]


# ---------------------------------------------------------------------------
# extract_all_images
# ---------------------------------------------------------------------------

def _make_epub_with_images(image_sizes: dict) -> MagicMock:
    items = []
    for filename, size in image_sizes.items():
        item = MagicMock()
        item.get_type.return_value = ebooklib.ITEM_IMAGE
        item.file_name = filename
        item.get_content.return_value = b"x" * size
        items.append(item)
    book = MagicMock()
    book.get_items.return_value = items
    return book


class TestExtractAllImages:

    def test_large_images_are_saved(self, tmp_path):
        book = _make_epub_with_images({"recipe.jpg": MIN_PHOTO_BYTES})
        extract_all_images(book, str(tmp_path))
        assert (tmp_path / "images" / "recipe.jpg").exists()

    def test_small_images_are_skipped(self, tmp_path):
        book = _make_epub_with_images({"separator.jpg": MIN_PHOTO_BYTES - 1})
        extract_all_images(book, str(tmp_path))
        assert not (tmp_path / "images" / "separator.jpg").exists()

    def test_exactly_at_threshold_is_saved(self, tmp_path):
        book = _make_epub_with_images({"border.jpg": MIN_PHOTO_BYTES})
        extract_all_images(book, str(tmp_path))
        assert (tmp_path / "images" / "border.jpg").exists()

    def test_mixed_sizes_only_saves_large(self, tmp_path):
        book = _make_epub_with_images({
            "small.jpg": 5_000,
            "medium.jpg": MIN_PHOTO_BYTES - 1,
            "large.jpg": MIN_PHOTO_BYTES,
            "bigger.jpg": 100_000,
        })
        extract_all_images(book, str(tmp_path))
        img_dir = tmp_path / "images"
        assert not (img_dir / "small.jpg").exists()
        assert not (img_dir / "medium.jpg").exists()
        assert (img_dir / "large.jpg").exists()
        assert (img_dir / "bigger.jpg").exists()

    def test_image_dir_created(self, tmp_path):
        book = _make_epub_with_images({})
        extract_all_images(book, str(tmp_path))
        assert (tmp_path / "images").is_dir()

    def test_returns_image_dir_path(self, tmp_path):
        book = _make_epub_with_images({})
        image_dir, qualifying = extract_all_images(book, str(tmp_path))
        assert image_dir == str(tmp_path / "images")

    def test_returns_qualifying_set(self, tmp_path):
        book = _make_epub_with_images({
            "small.jpg": MIN_PHOTO_BYTES - 1,
            "hero.jpg": MIN_PHOTO_BYTES,
        })
        _, qualifying = extract_all_images(book, str(tmp_path))
        assert "hero.jpg" in qualifying
        assert "small.jpg" not in qualifying

    def test_qualifying_set_empty_when_no_images(self, tmp_path):
        book = _make_epub_with_images({})
        _, qualifying = extract_all_images(book, str(tmp_path))
        assert qualifying == set()


# ---------------------------------------------------------------------------
# load_epub / read_epub — an NCX that is not XML must not sink the whole book
# ---------------------------------------------------------------------------

def _write_epub(path, ncx_bytes: Optional[bytes] = None) -> str:
    """A one-chapter EPUB2 (NCX only, no nav document) built with ebooklib.

    When ``ncx_bytes`` is given the NCX entry is rewritten with those bytes
    after ebooklib has produced a valid archive, so the spine's ``toc``
    attribute still points at it — the shape of a book whose TOC file was
    replaced by something that is not a table of contents.
    """
    book = epub.EpubBook()
    book.set_identifier("ncx-test")
    book.set_title("Broken Contents")
    book.add_author("A. Cook")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Soup", file_name="soup.xhtml", lang="en")
    chapter.content = (
        "<html><body><h1>Soup</h1>"
        "<p>2 cups stock</p><p>1 tbsp butter</p>"
        "<p>Directions</p><p>Simmer for 20 minutes.</p></body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.toc = (chapter,)
    book.spine = [chapter]
    epub.write_epub(str(path), book)

    if ncx_bytes is None:
        return str(path)

    rewritten = path.with_name("rewritten.epub")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(rewritten, "w") as dst:
        for info in src.infolist():
            data = ncx_bytes if info.filename.endswith(".ncx") else src.read(info.filename)
            compress = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            dst.writestr(info, data, compress_type=compress)
    return str(rewritten)


NOT_A_TOC = {
    "declaration-only": b'<?xml version="1.0" encoding="utf-8"?>',
    "plain-text": b"Not Found",
    "empty": b"",
}


class TestEpubWithUnreadableNcx:

    def test_intact_ncx_still_yields_its_toc(self, tmp_path):
        book = read_epub(_write_epub(tmp_path / "book.epub"))
        assert [entry.title for entry in book.toc] == ["Soup"]

    @pytest.mark.parametrize("ncx_bytes", NOT_A_TOC.values(), ids=NOT_A_TOC.keys())
    def test_unreadable_ncx_leaves_toc_empty(self, tmp_path, ncx_bytes):
        book = read_epub(_write_epub(tmp_path / "book.epub", ncx_bytes))
        assert list(book.toc) == []

    @pytest.mark.parametrize("ncx_bytes", NOT_A_TOC.values(), ids=NOT_A_TOC.keys())
    def test_chapters_and_citation_survive_unreadable_ncx(self, tmp_path, ncx_bytes):
        citation, _stated, _image_dir, _qualifying, chunks = load_epub(
            _write_epub(tmp_path / "book.epub", ncx_bytes), str(tmp_path / "out")
        )
        assert citation.title == "Broken Contents"
        assert len(chunks) == 1 and "2 cups stock" in chunks[0]


# ---------------------------------------------------------------------------
# A reader refuses what it cannot turn into text, in one sentence that never
# names the server's path — the convention every file reader follows
# ---------------------------------------------------------------------------

def _rewrite_epub(src: str, dst, replace: Optional[dict] = None, add: Optional[dict] = None) -> str:
    """``src`` with members whose name ends with a ``replace`` key rewritten, and ``add`` members added."""
    replace = replace or {}
    add = add or {}
    with zipfile.ZipFile(src) as zi, zipfile.ZipFile(dst, "w") as zo:
        for info in zi.infolist():
            data = zi.read(info.filename)
            for suffix, new_bytes in replace.items():
                if info.filename.endswith(suffix):
                    data = new_bytes
            compress = zipfile.ZIP_STORED if info.filename == "mimetype" else zipfile.ZIP_DEFLATED
            zo.writestr(info, data, compress_type=compress)
        for name, data in add.items():
            zo.writestr(name, data)
    return str(dst)


_ENCRYPTION_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
    ' xmlns:enc="http://www.w3.org/2001/04/xmlenc#">'
    '<enc:EncryptedData><enc:EncryptionMethod Algorithm="{algorithm}"/>'
    '<enc:CipherData><enc:CipherReference URI="{uri}"/></enc:CipherData></enc:EncryptedData>'
    '</encryption>'
)
_ADEPT = "http://www.w3.org/2001/04/xmlenc#aes128-cbc"
_FONT_OBFUSCATION = "http://www.idpf.org/2008/embedding"


class TestEpubRefusals:

    def test_a_drm_protected_book_is_refused_by_name(self, tmp_path):
        from recipeparser.exceptions import EpubExtractionError

        manifest = _ENCRYPTION_XML.format(algorithm=_ADEPT, uri="EPUB/soup.xhtml").encode()
        path = _rewrite_epub(_write_epub(tmp_path / "book.epub"), tmp_path / "drm.epub",
                             add={"META-INF/encryption.xml": manifest})
        with pytest.raises(EpubExtractionError) as excinfo:
            load_epub(path, str(tmp_path / "out"))
        assert str(excinfo.value) == "is DRM-protected: its chapters are encrypted and cannot be read."

    def test_font_obfuscation_alone_is_not_drm(self, tmp_path):
        manifest = _ENCRYPTION_XML.format(algorithm=_FONT_OBFUSCATION, uri="EPUB/fonts/x.otf").encode()
        path = _rewrite_epub(_write_epub(tmp_path / "book.epub"), tmp_path / "fonts.epub",
                             add={"META-INF/encryption.xml": manifest})
        _citation, _stated, _image_dir, _qualifying, chunks = load_epub(path, str(tmp_path / "out"))
        assert len(chunks) == 1

    def test_chapters_that_decode_to_garbage_are_no_readable_text(self, tmp_path):
        import random

        from recipeparser.exceptions import EpubExtractionError

        garbage = random.Random(0).randbytes(4000)  # an encrypted chapter, as the reader sees it
        path = _rewrite_epub(_write_epub(tmp_path / "book.epub"), tmp_path / "garbage.epub",
                             replace={"soup.xhtml": garbage})
        with pytest.raises(EpubExtractionError) as excinfo:
            load_epub(path, str(tmp_path / "out"))
        assert str(excinfo.value) == "contains no readable text."

    def test_a_book_whose_chapters_hold_no_text_is_no_readable_text(self, tmp_path):
        from recipeparser.exceptions import EpubExtractionError

        path = _rewrite_epub(_write_epub(tmp_path / "book.epub"), tmp_path / "blank.epub",
                             replace={"soup.xhtml": b"<html><body></body></html>"})
        with pytest.raises(EpubExtractionError) as excinfo:
            load_epub(path, str(tmp_path / "out"))
        assert str(excinfo.value) == "contains no readable text."

    def test_a_file_that_is_not_an_epub_is_refused_without_the_server_path(self, tmp_path):
        from recipeparser.exceptions import EpubExtractionError

        path = tmp_path / "not-a-book.epub"
        path.write_bytes(b"hello")
        with pytest.raises(EpubExtractionError) as excinfo:
            load_epub(str(path), str(tmp_path / "out"))
        assert str(excinfo.value) == "could not be opened as an EPUB."
