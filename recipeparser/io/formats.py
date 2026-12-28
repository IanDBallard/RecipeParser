"""
recipeparser/io/formats.py — the one registry of import formats.

It owns every format fact: each kind's name, label, extensions, content types, stored reader tag,
reader maker, library and AI-gate flags and surfaces, and each refusal sentence with the extensions
and content types it covers. Nothing else restates them; §5.8's checklist is how a format is added.
"""
from __future__ import annotations

import json
import re
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from recipeparser.exceptions import ArchiveTooLargeError, UnknownReaderError, UnsupportedUploadError
from recipeparser.io.readers import (
    RecipeReader,
    copy_me_that,
    crouton,
    json_ld,
    mela,
    paprika,
    plan_to_eat,
    recipe_keeper,
)
from recipeparser.io.readers._archive import open_zip
from recipeparser.io.readers._html_library import export_head
from recipeparser.io.readers.copy_me_that import CopyMeThatReader
from recipeparser.io.readers.crouton import CroutonReader
from recipeparser.io.readers.epub import EpubReader
from recipeparser.io.readers.image import ImageReader
from recipeparser.io.readers.json_ld import JsonLdReader
from recipeparser.io.readers.mela import MelaReader
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.readers.pdf import PdfReader
from recipeparser.io.readers.plan_to_eat import PlanToEatReader
from recipeparser.io.readers.recipe_keeper import RecipeKeeperReader

ZIP_EXTENSION = ".zip"


class _LookInside:
    """The type of ``LOOK_INSIDE``: a .zip is only known by what is inside it."""

    def __repr__(self) -> str:
        return "LOOK_INSIDE"


LOOK_INSIDE = _LookInside()


@dataclass(frozen=True)
class ImportKind:
    id: str
    label: str
    arrives: str  # "file" or "typed"
    extensions: tuple[str, ...] = ()
    content_types: tuple[str, ...] = ()
    upload_suffix: tuple[tuple[str, str], ...] = ()
    zip_marker: Optional[Callable[[zipfile.ZipFile], bool]] = None
    reader: Optional[str] = None
    make_reader: Optional[Callable[[Any], RecipeReader]] = None
    library: bool = False
    gate_after_read: bool = False
    surfaces: tuple[str, ...] = ("api",)
    desktop_type: Optional[str] = None


@dataclass(frozen=True)
class Refusal:
    id: str
    extensions: tuple[str, ...]
    content_types: tuple[str, ...]
    by_extension: str
    by_content_type: str


def _make_pdf(client: Any) -> RecipeReader:
    return PdfReader(client=client)


def _make_image(client: Any) -> RecipeReader:
    return ImageReader(client)


def _make_epub(client: Any) -> RecipeReader:
    return EpubReader()


def _make_paprika(client: Any) -> RecipeReader:
    return PaprikaReader()


def _make_mela(client: Any) -> RecipeReader:
    return MelaReader()


def _make_recipe_keeper(client: Any) -> RecipeReader:
    return RecipeKeeperReader()


def _make_plan_to_eat(client: Any) -> RecipeReader:
    return PlanToEatReader()


def _make_json_ld(client: Any) -> RecipeReader:
    return JsonLdReader()


def _make_copy_me_that(client: Any) -> RecipeReader:
    return CopyMeThatReader()


def _make_crouton(client: Any) -> RecipeReader:
    return CroutonReader()


# The ``recipe-details`` class every Recipe Keeper recipe carries, found as a class attribute's token.
_RECIPE_KEEPER_HEAD = re.compile(
    rb"""(?<![\w-])(?i:class)\s*=\s*["']?(?:[^"'>]*\s)?"""
    + re.escape(recipe_keeper.DETAILS_CLASS.encode())
    + rb"""(?=["'\s>])"""
)


def _is_recipe_keeper(zf: zipfile.ZipFile) -> bool:
    """A Recipe Keeper export has ``recipes.html`` at its root, or in one top-level folder, and that
    file's first 64 KB holds a ``class`` attribute naming the ``recipe-details`` class every recipe carries."""
    head = export_head(zf)
    return head is not None and bool(_RECIPE_KEEPER_HEAD.search(head))


# The ``id`` attribute every Copy Me That recipe's ingredient or instruction list carries.
_COPY_ME_THAT_HEAD = re.compile(rb"""(?<![\w-])id\s*=\s*["']?recipe(?:Ingredients|Instructions)\b""", re.I)


def _is_copy_me_that(zf: zipfile.ZipFile) -> bool:
    """A Copy Me That export has ``recipes.html`` at its root, or in one top-level folder, and that
    file's first 64 KB holds an ``id`` attribute naming ``recipeIngredients`` or ``recipeInstructions``."""
    head = export_head(zf)
    return head is not None and bool(_COPY_ME_THAT_HEAD.search(head))


def _is_crouton(zf: zipfile.ZipFile) -> bool:
    """A Crouton export holds at least one ``.crumb`` member by the reader's rules; member names only, no bytes."""
    return any(crouton.is_crumb_member(n) for n in zf.namelist())


KINDS: tuple[ImportKind, ...] = (
    ImportKind(id="link", label="Link", arrives="typed"),
    ImportKind(id="text", label="Recipe text", arrives="typed"),
    ImportKind(
        id="photo", label="Photo", arrives="file",
        extensions=(".jpg", ".jpeg", ".png"),
        content_types=("image/jpeg", "image/jpg", "image/png"),
        upload_suffix=(("image/jpeg", ".jpg"), ("image/jpg", ".jpg"), ("image/png", ".png")),
        reader="image", make_reader=_make_image,
    ),
    ImportKind(
        id="epub", label="EPUB", arrives="file",
        extensions=(".epub",), content_types=("application/epub+zip",),
        reader="epub", make_reader=_make_epub,
        surfaces=("api", "desktop"), desktop_type="application/epub+zip",
    ),
    ImportKind(
        id="pdf", label="PDF", arrives="file",
        extensions=(".pdf",), content_types=("application/pdf",),
        reader="pdf", make_reader=_make_pdf,
        surfaces=("api", "desktop"), desktop_type="application/pdf",
    ),
    ImportKind(
        id="paprika", label=paprika.LABEL, arrives="file",
        extensions=(".paprikarecipes",),
        reader="paprika", make_reader=_make_paprika,
        library=True, gate_after_read=True, desktop_type="application/zip",
    ),
    ImportKind(
        id="mela_library", label=mela.LABEL, arrives="file",
        extensions=(".melarecipes",),
        reader="mela", make_reader=_make_mela,
        library=True, desktop_type="application/zip",
    ),
    ImportKind(
        id="mela_recipe", label=mela.ENTRY_LABEL, arrives="file",
        extensions=(mela.ENTRY_SUFFIX,),
        reader="mela", make_reader=_make_mela,
        desktop_type="application/json",
    ),
    ImportKind(
        id="recipe_keeper", label=recipe_keeper.LABEL, arrives="file",
        zip_marker=_is_recipe_keeper,
        reader="recipe_keeper", make_reader=_make_recipe_keeper,
        library=True,
    ),
    ImportKind(
        id="plan_to_eat", label=plan_to_eat.LABEL, arrives="file",
        extensions=(".csv",),
        reader="plan_to_eat", make_reader=_make_plan_to_eat,
    ),
    # Not a library: JSON-LD carries pictures as addresses, so a real file is small. No desktop
    # type: grouped under application/json it would offer Cayenne for every JSON file (JSON-LD
    # import design R1). A nameless application/json upload is not claimed: it may be anything.
    ImportKind(
        id="json_ld", label=json_ld.LABEL, arrives="file",
        extensions=(".json", ".jsonld"), content_types=("application/ld+json",),
        reader="json_ld", make_reader=_make_json_ld,
    ),
    ImportKind(
        id="copy_me_that", label=copy_me_that.LABEL, arrives="file",
        zip_marker=_is_copy_me_that,
        reader="copy_me_that", make_reader=_make_copy_me_that,
        library=True,
    ),
    ImportKind(
        id="crouton_recipe", label=crouton.ENTRY_LABEL, arrives="file",
        extensions=(crouton.ENTRY_SUFFIX,),
        reader="crouton", make_reader=_make_crouton,
        desktop_type="application/json",
    ),
    ImportKind(
        id="crouton", label=crouton.LABEL, arrives="file",
        zip_marker=_is_crouton,
        reader="crouton", make_reader=_make_crouton,
        library=True,
    ),
)


def _join_or(names: Sequence[str]) -> str:
    """``A``, ``A or B`` or ``A, B or C``."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} or {names[-1]}"


def zip_label() -> str:
    """The zip kinds' names for the refusal sentence: each label minus " export", joined, then " export"."""
    names = [k.label.removesuffix(" export") for k in KINDS if k.zip_marker is not None]
    return _join_or(names) + " export"


_HEIC_SENTENCE = "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."
# The installed PyMuPDF (1.27.2) fails at pymupdf.open() on a real WebP file, so a
# WebP upload is refused plainly rather than silently becoming a failed job.
_WEBP_SENTENCE = "Cayenne can't read WebP photos yet. Share it as a JPEG instead."
_ZIP_SENTENCE = f"Cayenne can read a .zip only when it is a {zip_label()}."
# A word-processor or plain-text document: nothing here reads one, but the cook has two ways
# in that work today, so the refusal names them rather than stopping (Cayenne F-253).
_DOCUMENT_INSTEAD = "Save it as a PDF, or copy the recipe's text and paste it here."

REFUSALS: tuple[Refusal, ...] = (
    Refusal("heic", (".heic", ".heif"), ("image/heic", "image/heif"), _HEIC_SENTENCE, _HEIC_SENTENCE),
    Refusal("webp", (".webp",), ("image/webp",), _WEBP_SENTENCE, _WEBP_SENTENCE),
    Refusal(
        "document",
        (".docx", ".doc", ".odt", ".rtf", ".pages", ".txt"),
        (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/msword",
            "application/vnd.oasis.opendocument.text",
            "application/rtf",
            "text/rtf",
            "text/plain",
        ),
        "Cayenne can't read {ext} files yet. " + _DOCUMENT_INSTEAD,
        "Cayenne can't read this file yet. " + _DOCUMENT_INSTEAD,
    ),
    Refusal("zip_unknown", (), (), _ZIP_SENTENCE, _ZIP_SENTENCE),
    Refusal("other_extension", (), (), "Cayenne can't read {ext} files yet.", "Cayenne can't read {ext} files yet."),
    Refusal("other_type", (), (), "Cayenne can't read this file yet.", "Cayenne can't read this file yet."),
)


def refusal(id: str) -> Refusal:
    for r in REFUSALS:
        if r.id == id:
            return r
    raise KeyError(id)


def recognise(filename: str, content_type: str) -> ImportKind | _LookInside:
    """Return the kind of an upload from the filename extension, falling back to the content type.

    A recognised extension decides on its own, whatever the content type says: browsers mislabel
    content types, and a ``.jpg`` sent as ``image/heic`` is still a JPEG. The content type is
    consulted only when there is no extension at all. A ``.zip`` returns ``LOOK_INSIDE``: it is
    decided by what is inside it, once it is saved (``identify_zip``).
    Raises UnsupportedUploadError for anything else; its message is the sentence the endpoint sends
    as the 422 ``detail`` and the client shows verbatim, so it names the type and nothing internal.
    """
    ext = Path(filename).suffix.lower()
    if ext:
        if ext == ZIP_EXTENSION:
            return LOOK_INSIDE
        for kind in KINDS:
            if ext in kind.extensions:
                return kind
        for r in REFUSALS:
            if ext in r.extensions:
                raise UnsupportedUploadError(r.by_extension.format(ext=ext))
        raise UnsupportedUploadError(refusal("other_extension").by_extension.format(ext=ext))
    for kind in KINDS:
        if content_type in kind.content_types:
            return kind
    for r in REFUSALS:
        if content_type in r.content_types:
            raise UnsupportedUploadError(r.by_content_type)
    raise UnsupportedUploadError(refusal("other_type").by_content_type)


def identify_zip(path: str) -> ImportKind:
    """Which export a saved .zip upload is, or UnsupportedUploadError with the zip sentence."""
    sentence = refusal("zip_unknown").by_extension
    try:
        with open_zip(path) as zf:
            for kind in KINDS:
                if kind.zip_marker is not None and kind.zip_marker(zf):
                    return kind
    except ArchiveTooLargeError as exc:
        raise UnsupportedUploadError(f"Cayenne can't read this .zip: it {exc}") from exc
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        raise UnsupportedUploadError(sentence) from exc
    raise UnsupportedUploadError(sentence)


def gate_after_read(filename: Optional[str]) -> bool:
    """True when the file's kind defers the AI check until after it is read."""
    name = (filename or "").lower()
    return any(name.endswith(e) for k in KINDS if k.gate_after_read for e in k.extensions)


def reader_for(tag: str, client: Any) -> RecipeReader:
    """The reader a stored tag names; UnknownReaderError for any other tag."""
    for kind in KINDS:
        if kind.reader == tag and kind.make_reader is not None:
            return kind.make_reader(client)
    raise UnknownReaderError(f"No reader is registered for {tag!r}.")


def kinds_for(surface: str) -> tuple[ImportKind, ...]:
    """The kinds offered on one surface (``api`` or ``desktop``), in registry order."""
    return tuple(k for k in KINDS if surface in k.surfaces)


def formats_document() -> dict:
    """The registry as data: what Cayenne's copy of the file holds. No reader internals."""
    return {
        "zip_extension": ZIP_EXTENSION,
        "zip_label": zip_label(),
        "kinds": [
            {
                "id": k.id,
                "label": k.label,
                "arrives": k.arrives,
                "extensions": list(k.extensions),
                "content_types": list(k.content_types),
                "zip": k.zip_marker is not None,
                "library": k.library,
                "surfaces": list(k.surfaces),
                "desktop_type": k.desktop_type,
            }
            for k in KINDS
        ],
        "refusals": [
            {
                "id": r.id,
                "extensions": list(r.extensions),
                "content_types": list(r.content_types),
                "by_extension": r.by_extension,
                "by_content_type": r.by_content_type,
            }
            for r in REFUSALS
        ],
    }


def render() -> str:
    return json.dumps(formats_document(), indent=2, sort_keys=True) + "\n"


def main(argv: Optional[list[str]] = None) -> None:
    """Write the file: to argv[0] when given, else tests/fixtures/import-formats.json."""
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0]) if args else Path(__file__).resolve().parents[2] / "tests/fixtures/import-formats.json"
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(render())


if __name__ == "__main__":
    main()
