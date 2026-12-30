"""EPUB reading, image extraction, and text chunking — no AI dependency."""
from __future__ import annotations

import logging
import math
import os
import re
import tempfile
import unicodedata
from typing import List, Optional, Set, Tuple

import ebooklib  # type: ignore[import-untyped]
from bs4 import BeautifulSoup  # type: ignore[import-untyped]
from ebooklib import epub
from ebooklib.utils import parse_string
from lxml import etree  # type: ignore[import-untyped]

from recipeparser.config import MAX_CHUNK_CHARS, MIN_PHOTO_BYTES
from recipeparser.core.citation import Citation, book_citation
from recipeparser.core.language import UNDETERMINED, detect_language, parse_language_tag
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.recipe_words import KNOWN_LANGUAGES, reads_as_foreign_recipe
from recipeparser.exceptions import ArchiveTooLargeError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._archive import check_expanded, open_zip
from recipeparser.io.readers.photo_check import keep_as_photo

log = logging.getLogger(__name__)


class _TolerantEpubReader(epub.EpubReader):  # type: ignore[misc]
    """ebooklib's reader, except an NCX that is not a table of contents leaves the TOC empty.

    ebooklib parses the NCX named by the spine's ``toc`` attribute with a recovering
    parser and dereferences the result. A file holding no element at all (a bare XML
    declaration, plain text, nothing) therefore sinks the whole book with
    ``'NoneType' object has no attribute 'find'`` or an XMLSyntaxError. Its
    ``ignore_ncx`` option is no escape: the NCX is still read whenever the book has
    no EPUB3 nav document, which is every EPUB2. The chapters and metadata of such a
    book are intact, and no import reads the TOC (chunking works from the text), so
    the TOC is the only thing worth losing.

    ebooklib 0.21 reads an NCX without a navMap as an empty TOC itself, but still fails on
    one that holds no element or is not XML. ``parse_string`` is ebooklib's own parser,
    from ``ebooklib.utils``: 0.21 stopped re-exporting it from ``ebooklib.epub``.
    """

    def _parse_ncx(self, data: bytes) -> None:
        try:
            root = parse_string(data).getroot()
        except etree.XMLSyntaxError as exc:
            log.warning("EPUB NCX is not parseable XML (%s); table of contents left empty.", exc)
            return
        if root is None or root.find("{%s}navMap" % epub.NAMESPACES["DAISY"]) is None:
            log.warning("EPUB NCX holds no navMap; table of contents left empty.")
            return
        super()._parse_ncx(data)


def read_epub(epub_path: str, options: Optional[dict] = None) -> epub.EpubBook:
    """``ebooklib.epub.read_epub``, through the reader that tolerates an unreadable NCX.

    Every EPUB the package opens goes through here, so the tolerance cannot drift
    between the chapter reader and the TOC extractor.
    """
    reader = _TolerantEpubReader(epub_path, options)
    book = reader.load()
    reader.process()
    return book


class EpubReader(RecipeReader):
    """
    Reads an EPUB file and returns one Chunk per recipe-candidate chapter.

    Each chunk carries:
    - ``text``: chapter text with [IMAGE: filename] breadcrumb markers
    - ``input_type``: InputType.EPUB
    - ``source_url``: None (a book has no URL)
    - ``citation``: the book's title and author, from EPUB DC metadata
    - ``stated_language``, ``stated_region``: the book's ``dc:language``, when it states one
    - ``images``: the bytes of every photo the text marks, keyed by filename

    Images are extracted to a temporary directory that is gone once read()
    returns, so each chunk carries the bytes of the photos it marks.
    """

    def read(self, source: str) -> List[Chunk]:
        """
        Parse an EPUB file and return recipe-candidate chapters as Chunks.

        Args:
            source: File-system path to the .epub file.

        Returns:
            List of Chunk objects, one per recipe-candidate chapter.
            Chapters that fail the is_recipe_candidate() heuristic are
            excluded.  If all chapters are filtered out, all chapters are
            returned (fallback to avoid returning an empty list).
        """
        with tempfile.TemporaryDirectory(prefix="cayenne_epub_") as output_dir:
            return self._read_in_dir(source, output_dir)

    def _read_in_dir(self, source: str, output_dir: str) -> List[Chunk]:
        """Internal helper — called with a managed temp directory."""
        # Lazy: book_images imports has_recipe_words from this module.
        from recipeparser.io.readers.book_images import images_named_in, inject_hero_markers  # noqa: PLC0415
        from recipeparser.io.readers.parts import overlapping_parts  # noqa: PLC0415  # it imports split_large_chunk

        citation, (language, region), image_dir, _qualifying, raw_chunks = load_epub(source, output_dir)

        # A photo-only chapter's image moves onto the chapter after it before
        # the filter below drops the photo-only one.
        chapters = inject_hero_markers(raw_chunks)

        # Filter to recipe-candidate chapters
        candidate_chunks = [c for c in chapters if is_recipe_candidate(c, language)]
        indexes = sum(1 for c in chapters if is_index_page(c))
        if indexes:
            log.info("EPUB: %d index chapter(s) left out; an index lists titles, not recipes.", indexes)
        if not candidate_chunks:
            # Fallback: return all chapters rather than an empty list
            candidate_chunks = chapters
        log.info("EPUB: reading %d of %d chapter(s).", len(candidate_chunks), len(chapters))

        # An oversized chapter is read in overlapping parts. The photo bytes are
        # read now: image_dir is deleted when read() returns.
        return [
            Chunk(
                text=part.text,
                own=part.own,
                input_type=InputType.EPUB,
                source_url=None,
                citation=citation,
                label=None,
                images=images_named_in(part.text, image_dir),
                stated_language=language,
                stated_region=region,
            )
            for text in candidate_chunks
            for part in overlapping_parts(text)
        ]


# Font obfuscation is the one use of the EPUB encryption manifest that leaves the
# chapters readable; anything else in it (Adobe ADEPT's AES, LCP, …) is DRM.
_FONT_OBFUSCATION_ALGORITHMS = frozenset({
    "http://www.idpf.org/2008/embedding",
    "http://ns.adobe.com/pdf/enc#RC",
})
_ENCRYPTION_MANIFEST = "META-INF/encryption.xml"
# Above this share of replacement and control characters the "text" is
# ciphertext or binary decoded by force: measured 0.48–1.0 for such chapters,
# 0.0 for prose.
_MAX_UNREADABLE_RATIO = 0.05


# ebooklib holds every member of the book in memory. An upload is 100 MB at most and pictures barely
# compress, so a real book stays well under these; the chapters of a long one come to about 10 MB.
_MAX_BOOK_BYTES = 500_000_000
_MAX_MEMBER_BYTES = 50_000_000
_MAX_CHAPTER_BYTES = 50_000_000


def _check_size(epub_path: str) -> None:
    """Refuse a book that unpacks to more than the server can hold, before ebooklib unpacks it."""
    with open_zip(epub_path) as archive:
        check_expanded(archive, _MAX_BOOK_BYTES)
        if any(info.file_size > _MAX_MEMBER_BYTES for info in archive.filelist):
            raise ArchiveTooLargeError(f"holds a file larger than {_MAX_MEMBER_BYTES // 1_000_000} MB.")


def _drm_algorithms(epub_path: str) -> List[str]:
    """The encryption algorithms the manifest declares that are not font obfuscation."""
    with open_zip(epub_path) as archive:
        if _ENCRYPTION_MANIFEST not in archive.namelist():
            return []
        manifest = archive.read(_ENCRYPTION_MANIFEST).decode("utf-8", "replace")
    declared = set(re.findall(r'Algorithm="([^"]+)"', manifest))
    return sorted(a for a in declared if a not in _FONT_OBFUSCATION_ALGORITHMS)


def _unreadable_ratio(text: str) -> float:
    """The share of characters that are U+FFFD or control characters (tabs and newlines excepted)."""
    if not text:
        return 0.0
    bad = sum(
        1 for ch in text
        if ch == "\ufffd" or (unicodedata.category(ch) == "Cc" and ch not in "\t\n\r")
    )
    return bad / len(text)


def _assert_readable(raw_chunks: List[str]) -> None:
    """Refuse a book whose chapters hold no prose, so ciphertext never reaches the model."""
    from recipeparser.exceptions import EpubExtractionError

    text = "\n".join(raw_chunks)
    if not text.strip() or _unreadable_ratio(text) > _MAX_UNREADABLE_RATIO:
        raise EpubExtractionError("contains no readable text.")


def _open_book(epub_path: str) -> epub.EpubBook:
    """The book, or an EpubExtractionError whose message is a predicate without the path."""
    from recipeparser.exceptions import EpubExtractionError

    try:
        _check_size(epub_path)
        algorithms = _drm_algorithms(epub_path)
    except ArchiveTooLargeError:
        raise
    except Exception as e:
        # The library's own text may carry the server path; it goes to the
        # log, and the user sees the predicate.
        log.warning("EPUB could not be opened: %s", e)
        raise EpubExtractionError("could not be opened as an EPUB.") from e
    if algorithms:
        log.warning("EPUB declares %s in its encryption manifest — refusing as DRM.", algorithms)
        raise EpubExtractionError("is DRM-protected: its chapters are encrypted and cannot be read.")
    try:
        return read_epub(epub_path)
    except Exception as e:
        log.warning("EPUB could not be opened: %s", e)
        raise EpubExtractionError("could not be opened as an EPUB.") from e


def load_epub(
    epub_path: str, output_dir: str
) -> Tuple[Citation, Tuple[Optional[str], Optional[str]], str, Set[str], List[str]]:
    """
    Load an EPUB and return the book-loader tuple, with the language the book states.

    Returns:
        (citation, (language, region), image_dir, qualifying_images, raw_chunks)
    """
    book = _open_book(epub_path)
    citation = get_book_citation(book)
    stated = get_book_language(book)
    image_dir, qualifying_images = extract_all_images(book, output_dir)
    raw_chunks = extract_chapters_with_image_markers(book, qualifying_images)
    _assert_readable(raw_chunks)
    return citation, stated, image_dir, qualifying_images, raw_chunks


def extract_all_images(book: epub.EpubBook, output_dir: str) -> Tuple[str, Set[str]]:
    """
    Write qualifying image items from the EPUB to <output_dir>/images/.
    Images smaller than MIN_PHOTO_BYTES are skipped as decorative separators, and
    so is one that does not look like a photograph (keep_as_photo, F-203).
    Returns (image_dir_path, qualifying_filenames_set).
    """
    image_dir = os.path.join(output_dir, "images")
    os.makedirs(image_dir, exist_ok=True)

    saved = skipped = 0
    qualifying: Set[str] = set()
    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_IMAGE:
            content = item.get_content()
            file_name = os.path.basename(item.file_name)
            if len(content) < MIN_PHOTO_BYTES:
                skipped += 1
                log.debug("Skipping small image '%s' (%d bytes).", file_name, len(content))
                continue
            if not keep_as_photo(file_name, content):
                skipped += 1
                continue
            file_path = os.path.join(image_dir, file_name)
            with open(file_path, "wb") as f:
                f.write(content)
            qualifying.add(file_name)
            saved += 1

    log.info("Images: %d saved, %d skipped (< %d bytes, or not a photograph).", saved, skipped, MIN_PHOTO_BYTES)
    return image_dir, qualifying


def extract_chapters_with_image_markers(
    book: epub.EpubBook,
    qualifying_images: Optional[Set[str]] = None,
) -> List[str]:
    """
    Return one text string per EPUB document item, with <img> tags replaced
    by [IMAGE: filename] breadcrumb markers so the LLM can associate images
    with recipes without needing vision input.

    If ``qualifying_images`` is provided, only images whose basename is in that
    set get a marker inserted — this prevents the LLM from picking small
    decorative or process-diagram images that were filtered out of the archive.
    """
    chunks = []
    size = 0

    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            body = item.get_body_content()
            size += len(body)
            if size > _MAX_CHAPTER_BYTES:
                raise ArchiveTooLargeError("holds too much text.")
            soup = BeautifulSoup(body, "html.parser")

            for img in soup.find_all("img"):
                src = img.get("src", "")
                if src:
                    filename = os.path.basename(src)
                    if qualifying_images is None or filename in qualifying_images:
                        img.replace_with(f"\n[IMAGE: {filename}]\n")
                    else:
                        img.decompose()

            text = soup.get_text(separator="\n", strip=True)
            if text.strip():
                chunks.append(text)

    return chunks


# A heading line: short, one line, and not the end of a sentence. Small caps come
# out of the HTML as fragments ("B", "REAKFAST", "T", "ACO"), each one such line.
_HEADING_MAX_CHARS = 40
_HEADING_MAX_LINES = 12
_SENTENCE_END = (".", "!", "?", "…", ":", ";", ",", '"', "”", "’", ")")


def _is_heading_line(unit: str) -> bool:
    line = unit.strip()
    return 0 < len(line) <= _HEADING_MAX_CHARS and "\n" not in line and not line.endswith(_SENTENCE_END)


def _trailing_heading(units: List[str]) -> List[str]:
    """The heading lines that end ``units``, to go into the next part; never all of it."""
    n = 0
    while n < min(len(units) - 1, _HEADING_MAX_LINES) and _is_heading_line(units[-1 - n]):
        n += 1
    return units[len(units) - n:] if n else []


def split_large_chunk(text: str, max_chars: int = MAX_CHUNK_CHARS) -> List[str]:
    """
    Split a text chunk that exceeds max_chars at paragraph boundaries, falling
    back to single-line boundaries for any paragraph that is still too large
    on its own, so that we rarely send an oversized request to the LLM. A
    part with no paragraph or line break left to split on is returned intact.
    """
    if len(text) <= max_chars:
        return [text]

    def pack(units: List[str], sep: str) -> List[str]:
        # Parts are filled to an even share of the text, not to the limit, so
        # the last part is not a scrap; and a part never ends on a heading,
        # which goes forward with the recipe it heads (#241).
        sep_len = len(sep)
        total = sum(len(u) + sep_len for u in units)
        target = total / math.ceil(total / max_chars)

        grouped: List[str] = []
        current: List[str] = []
        current_len = 0

        for unit in units:
            unit_len = len(unit) + sep_len
            if current and (current_len + unit_len > max_chars or current_len >= target):
                carried = _trailing_heading(current)
                carried_len = sum(len(u) + sep_len for u in carried)
                if carried_len + unit_len > max_chars:
                    carried = []
                    carried_len = 0
                grouped.append(sep.join(current[: len(current) - len(carried)]))
                current = carried + [unit]
                current_len = carried_len + unit_len
            else:
                current.append(unit)
                current_len += unit_len

        if current:
            grouped.append(sep.join(current))

        return grouped

    parts = []
    for para_part in pack(text.split("\n\n"), "\n\n"):
        if len(para_part) > max_chars:
            parts.extend(pack(para_part.split("\n"), "\n"))
        else:
            parts.append(para_part)

    return parts


# A line that ends in a page reference: "Basic Quick Waffles, 157", "538–39,", "best size to buy, 628".
_PAGE_REFERENCE = re.compile(r"(?:^|[\s,])\d{1,4}(?:\s*[–—-]\s*\d{1,4})?,?$")
# An index page: most of its lines end in page references. The Food Lab's index runs at 81 to 90%;
# its recipes at no more than 10%, a conversions table at 32%, a glossary at 34%.
_INDEX_REFERENCE_SHARE = 0.5
# Fewer lines than this is a short recipe whose yield and step lines can end in numbers.
_INDEX_MIN_LINES = 20


def is_index_page(text: str) -> bool:
    """Whether ``text`` is a back-of-book index: at least 20 lines, most ending in a page reference.

    An index names every recipe and is full of cooking words, so it passes the keyword test, and
    the model makes a recipe of each title it lists (#241).
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < _INDEX_MIN_LINES:
        return False
    references = sum(1 for line in lines if _PAGE_REFERENCE.search(line))
    return references / len(lines) >= _INDEX_REFERENCE_SHARE


def is_recipe_candidate(text: str, stated_language: Optional[str] = None) -> bool:
    """
    Whether a chapter is worth an extraction call: it has a recipe's words (``has_recipe_words``), or it is in a
    language those words do not cover, detected or else the book's own ``stated_language``. Such a chapter is read
    rather than dropped, since nothing here can tell that it holds no recipe. An index never is.
    """
    if has_recipe_words(text):
        return True
    if is_index_page(text):
        return False
    detected = detect_language(text)
    language = stated_language if detected == UNDETERMINED else detected
    return language is not None and language not in KNOWN_LANGUAGES


def has_recipe_words(text: str) -> bool:
    """
    Lightweight heuristic to skip obviously non-recipe content (TOC, copyright
    pages, author bios, etc.) before spending an API call.

    Requires, in English, both:
      - at least 2 distinct unit/cooking keywords (quantity signals)
      - at least 1 structural keyword (ingredients/directions heading or method verb)
    or their like in another language (``reads_as_foreign_recipe``).

    A back-of-book index is never one, however many keywords it holds (``is_index_page``).
    """
    if is_index_page(text):
        return False
    text_lower = text.lower()

    quantity_keywords = [
        "tbsp", "tablespoon", "tsp", "teaspoon", "cup", "ounce", "oz",
        "gram", "lb", "pound", "ml", "litre", "liter",
    ]
    structure_keywords = [
        "ingredients", "directions", "instructions", "method", "preheat",
        "bake", "simmer", "sauté", "saute", "stir", "whisk", "fold", "roast", "boil",
    ]

    quantity_hits = sum(1 for w in quantity_keywords if w in text_lower)
    structure_hits = sum(1 for w in structure_keywords if w in text_lower)

    return quantity_hits >= 2 and structure_hits >= 1 or reads_as_foreign_recipe(text)


def get_book_source(book: epub.EpubBook) -> str:
    """
    Extract 'Title — Author' from EPUB DC metadata.
    Falls back to 'EPUB Auto-Import' if metadata is absent.
    """
    def _first(key: str) -> str:
        vals = book.get_metadata("DC", key)
        return str(vals[0][0]).strip() if vals else ""

    title = _first("title")
    author = _first("creator")
    if title and author:
        return f"{title} \u2014 {author}"
    return title or "EPUB Auto-Import"


def get_book_citation(book: epub.EpubBook) -> Citation:
    """The book's DC title and creator as a citation; an unknown book when the title is absent."""
    def _first(key: str) -> str:
        vals = book.get_metadata("DC", key)
        return str(vals[0][0]).strip() if vals else ""

    return book_citation(_first("title"), _first("creator"))


def get_book_language(book: epub.EpubBook) -> Tuple[Optional[str], Optional[str]]:
    """The language and region the book's first ``dc:language`` states (foreign-language D1); (None, None) for none."""
    vals = book.get_metadata("DC", "language")
    return parse_language_tag(str(vals[0][0])) if vals else (None, None)


def extract_text_from_epub(epub_path: str) -> str:
    """
    Stateless text extraction from an EPUB.
    - Extracts all document chapters.
    - Filters to recipe-candidate chapters using is_recipe_candidate().
    - Returns a single concatenated string.
    """
    book = _open_book(epub_path)

    chapters = extract_chapters_with_image_markers(book, qualifying_images=None)
    _assert_readable(chapters)

    # Filter to recipe-candidate chapters to reduce token count
    language, _region = get_book_language(book)
    recipe_chapters = [c for c in chapters if is_recipe_candidate(c, language)]
    if not recipe_chapters:
        # Fall back to all chapters if heuristic filters everything out
        recipe_chapters = chapters

    return "\n\n".join(recipe_chapters)
