"""
recipeparser/adapters/upload_rules.py — which uploads are read, and the refusal sentences an import
upload and a recipe picture share.

The sentences are shown verbatim by Cayenne, which holds the same ones; the two must agree.
"""
from __future__ import annotations

import zipfile
from pathlib import Path

from recipeparser.io.readers.recipe_keeper import find_export_root

HEIC_EXTENSIONS = (".heic", ".heif")
HEIC_CONTENT_TYPES = ("image/heic", "image/heif")
HEIC_SENTENCE = "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."


IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
IMAGE_CONTENT_TYPES = ("image/jpeg", "image/jpg", "image/png")
# The installed PyMuPDF (1.27.2) fails at fitz.open() on a real WebP file, so a
# WebP upload is refused plainly rather than silently becoming a failed job —
# same shape as the HEIC refusal above.
WEBP_EXTENSIONS = (".webp",)
WEBP_CONTENT_TYPES = ("image/webp",)
# A word-processor or plain-text document: nothing here reads one, but the cook has two ways
# in that work today, so the refusal names them rather than stopping (Cayenne F-253).
DOCUMENT_EXTENSIONS = (".docx", ".doc", ".odt", ".rtf", ".pages", ".txt")
DOCUMENT_CONTENT_TYPES = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/msword",
    "application/vnd.oasis.opendocument.text",
    "application/rtf",
    "text/rtf",
    "text/plain",
)
DOCUMENT_INSTEAD = "Save it as a PDF, or copy the recipe's text and paste it here."
WEBP_SENTENCE = "Cayenne can't read WebP photos yet. Share it as a JPEG instead."
ZIP_SENTENCE = "Cayenne can read a .zip only when it is a Recipe Keeper export."
# How far into recipes.html the Recipe Keeper marker must appear (Recipe Keeper import design 5.2).
_ZIP_SNIFF_BYTES = 65_536
_RECIPE_KEEPER_MARKER = b"recipe-details"


def select_reader(filename: str, content_type: str) -> str:
    """Return a reader tag from the filename extension, falling back to the content type.

    Returns one of: 'pdf', 'epub', 'paprika', 'mela', 'image', 'zip'. A 'zip' is decided by
    what is inside it, once it is saved (``identify_zip``).
    A recognised extension decides on its own, whatever the content type says —
    browsers mislabel content types, and a ``.jpg`` sent as ``image/heic`` is
    still a JPEG (and a ``.docx`` sent as ``image/jpeg`` is still a ``.docx``).
    The content type is consulted only when there is no extension at all.
    Raises ValueError for anything else; its message is the sentence the endpoint
    sends as the 422 ``detail`` and the client shows verbatim (INGESTION_API.md,
    *Input media* 2), so it names the type and nothing internal.
    """
    ext = Path(filename).suffix.lower()
    if ext:
        # 1 — an extension is present: it decides on its own, recognised or not.
        #     Falling through to the content type here would let a mislabeled
        #     content type override a plainly-named file (see menu.docx below).
        if ext == ".pdf":
            return "pdf"
        if ext == ".epub":
            return "epub"
        # .paprikarecipes files are ZIP archives; this catches every one of them
        # by name, whatever content type the browser or Node sent it as.
        if ext == ".paprikarecipes":
            return "paprika"
        # A Mela library (.melarecipes, a ZIP) or one shared Mela recipe (.melarecipe, JSON),
        # decided by name whatever content type it arrives with (Mela import 5.2).
        if ext in (".melarecipes", ".melarecipe"):
            return "mela"
        # A .zip is only known by looking inside it; the endpoint calls identify_zip once it is saved.
        if ext == ".zip":
            return "zip"
        if ext in HEIC_EXTENSIONS:
            # The iOS picker hands the browser a JPEG anyway; a HEIC only
            # arrives through a share or a desktop drop, and there is no
            # decoder here yet.
            raise ValueError(HEIC_SENTENCE)
        if ext in WEBP_EXTENSIONS:
            # PyMuPDF 1.27.2 fails to open a real WebP file at all; refuse it
            # plainly instead of letting it become a failed job.
            raise ValueError(WEBP_SENTENCE)
        if ext in IMAGE_EXTENSIONS:
            return "image"
        if ext in DOCUMENT_EXTENSIONS:
            raise ValueError(f"Cayenne can't read {ext} files yet. {DOCUMENT_INSTEAD}")
        raise ValueError(f"Cayenne can't read {ext} files yet.")
    # 2 — no extension at all: the content type is the only clue left.
    if content_type == "application/pdf":
        return "pdf"
    if content_type == "application/epub+zip":
        return "epub"
    if content_type in HEIC_CONTENT_TYPES:
        raise ValueError(HEIC_SENTENCE)
    if content_type in WEBP_CONTENT_TYPES:
        raise ValueError(WEBP_SENTENCE)
    if content_type in IMAGE_CONTENT_TYPES:
        return "image"
    if content_type in DOCUMENT_CONTENT_TYPES:
        raise ValueError(f"Cayenne can't read this file yet. {DOCUMENT_INSTEAD}")
    raise ValueError("Cayenne can't read this file yet.")


def identify_zip(path: str) -> str:
    """Which export a saved .zip upload is: ``'recipe_keeper'``, or ValueError(ZIP_SENTENCE).

    A Recipe Keeper export has ``recipes.html`` at its root, or in one top-level folder, and that
    file's first 64 KB names the ``recipe-details`` class every recipe carries.
    """
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            root = find_export_root(names)
            if root is not None:
                html = next(n for n in names if n.startswith(root) and n[len(root):].lower() == "recipes.html")
                with zf.open(html) as fh:
                    if _RECIPE_KEEPER_MARKER in fh.read(_ZIP_SNIFF_BYTES):
                        return "recipe_keeper"
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        raise ValueError(ZIP_SENTENCE) from exc
    raise ValueError(ZIP_SENTENCE)


def too_large_sentence(size: int, ceiling: int) -> str:
    """The 413 detail: the client shows it verbatim, like the 422 sentences.

    ``ceiling`` is the limit that refused it: ``MAX_UPLOAD_BYTES`` for an import,
    ``MAX_PICTURE_BYTES`` for a picture.
    """
    # Always MB with one decimal; Cayenne's formatBytes agrees at or above 1 MB —
    # the two must stay in step if the ceiling ever drops below that.
    return (
        f"This file is {size / 1_000_000:.1f} MB. "
        f"Cayenne takes files up to {ceiling // 1_000_000} MB."
    )
