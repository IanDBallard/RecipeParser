"""
recipe_keeper.py — Reader for Recipe Keeper exports.

A Recipe Keeper export is a ZIP archive holding one ``recipes.html`` (every recipe, each a
``<div class="recipe-details">`` marked up with schema.org-like ``itemprop`` names) and the
photos under ``images/``. Recipe Keeper publishes no specification: the format is recorded in
the Recipe Keeper import design (Cayenne docs/superpowers/specs/2026-12-11-recipe-keeper-import-design.md
§4). Every recipe goes through the full pipeline as InputType.RECIPE_KEEPER, like a Mela entry.

Written from that spec alone. No code from Tandoor, Mealie or RecipeSage (AGPL).

The file is parsed one recipe at a time (lxml ``iterparse``), each recipe's element freed once its
chunk is built, so a large library is never held as one tree. An export re-zipped inside one
top-level folder is read from that folder.
"""
from __future__ import annotations

import codecs
import logging
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import IO, Iterable, List, Optional, Tuple

from lxml import etree

from recipeparser.core.models import Chunk, InputType, RestoreFields, SourceMeta
from recipeparser.exceptions import RecipeKeeperExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._pictures import (
    MAX_KEPT_PICTURE_BYTES,
    MAX_PICTURE_BYTES,
    PictureBudget,
    picture_type,
)
from recipeparser.io.readers._recipe_text import iso_duration_words, recipe_text, source_citation

log = logging.getLogger(__name__)

#: The whole library is one file, so it gets more room than Mela's 50 MB per entry: about
#: 5 KB a recipe makes this some 20,000 recipes (design §5.1).
MAX_HTML_BYTES = 100_000_000

LABEL = "Recipe Keeper export"
HTML_NAME = "recipes.html"
DETAILS_CLASS = "recipe-details"
_UNTITLED = "Untitled recipe"
_NOT_AN_EXPORT = f"is not a {LABEL}."
_TOO_LARGE = "is too large to import: its recipes file is over 100 MB."
_NO_RECIPES = "contains no recipes."


def find_export_root(names: Iterable[str]) -> Optional[str]:
    """Where the export sits in the archive: ``""`` at the root, ``"Folder/"`` one folder down, else None.

    ``recipes.html`` is matched without regard to case. A root copy wins over a folder one;
    macOS resource forks (``__MACOSX/``) never count.
    """
    folders = []
    for name in names:
        if name.startswith("__MACOSX/"):
            continue
        parts = name.split("/")
        if parts[-1].lower() != HTML_NAME:
            continue
        if len(parts) == 1:
            return ""
        if len(parts) == 2 and parts[0]:
            folders.append(parts[0] + "/")
    return folders[0] if len(folders) == 1 else None


class _Capped:
    """A file-like read of one zip member that refuses to go past ``MAX_HTML_BYTES``.

    Bytes that are not UTF-8 become replacement characters here, so the parser always sees
    clean UTF-8 (design §5.4); the count is of the member's own bytes.
    """

    def __init__(self, fh: IO[bytes]) -> None:
        self._fh = fh
        self._read = 0
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._done = False

    def read(self, size: int = -1) -> bytes:
        if self._done:
            return b""
        data = self._fh.read(size if size and size > 0 else 1 << 16)
        self._read += len(data)
        if self._read > MAX_HTML_BYTES:
            raise RecipeKeeperExtractionError(_TOO_LARGE)
        if not data:
            self._done = True
            return self._decoder.decode(b"", final=True).encode("utf-8")
        return self._decoder.decode(data).encode("utf-8")


def _classes(el) -> List[str]:
    return (el.get("class") or "").split()


def _text(el) -> str:
    """An element's visible text, whitespace collapsed."""
    return " ".join("".join(el.itertext()).split()) if el is not None else ""


def _first(el, xpath: str):
    found = el.xpath(xpath)
    return found[0] if found else None


def _meta(el, prop: str) -> str:
    value = _first(el, f'.//meta[@itemprop="{prop}"]/@content')
    return str(value).strip() if value is not None else ""


def _paragraphs(el, prop: str) -> List[str]:
    """The non-empty ``<p>`` texts of the ``div`` with this itemprop, in order."""
    div = _first(el, f'.//div[@itemprop="{prop}"]')
    if div is None:
        return []
    return [t for t in (_text(p) for p in div.iter("p")) if t]


def _time(el, prop: str) -> str:
    """A time's display text; else its ISO value as words; ``PT0S`` is empty (design §5.1)."""
    meta = _first(el, f'.//meta[@itemprop="{prop}"]')
    if meta is None:
        return ""
    display = meta.getprevious()
    shown = _text(display) if display is not None and display.tag == "span" else ""
    return shown or iso_duration_words(meta.get("content"))


def _nutrition(el) -> str:
    """Each nutrition value's visible line ("Calories: 312"), one per line, in file order."""
    lines = []
    for meta in el.xpath('.//meta[starts-with(@itemprop, "recipeNut")]'):
        line = _text(meta.getparent())
        if line:
            lines.append(line)
    return "\n".join(lines)


def _rating(el) -> Optional[int]:
    try:
        return int(_meta(el, "recipeRating"))
    except ValueError:
        return None


def _member(root: str, src: Optional[str], names: set) -> Optional[str]:
    """The archive member a photo ``src`` names, only when it is an exact member inside the export."""
    if not src or "\\" in src or ":" in src or src.startswith("/"):
        return None
    if ".." in PurePosixPath(src).parts:
        return None
    member = root + src
    return member if member in names else None


@dataclass
class _Entry:
    """One recipe's fields, gathered before its chunk is built (design §5.1)."""

    title: str
    ingredients: List[str]
    directions: List[str]
    notes: List[str]
    servings: str
    prep_time: str
    cook_time: str
    nutrition: str
    rating: Optional[int]
    favourite: bool
    source: Optional[str]
    source_url: Optional[str]
    list_paths: Tuple[Tuple[str, ...], ...]
    photo: Optional[bytes] = None
    photo_type: str = "image/jpeg"


def _source(el) -> Tuple[Optional[str], Optional[str]]:
    """(source, source_url): a web link is the URL; any other text is the source."""
    span = _first(el, './/span[@itemprop="recipeSource"]')
    if span is None:
        return None, None
    link = _first(span, ".//a[@href]")
    href = (link.get("href") or "").strip() if link is not None else ""
    if href.lower().startswith(("http://", "https://")):
        return None, href
    text = _text(span)
    return (text or None), None


def _collections(el) -> Tuple[Tuple[str, ...], ...]:
    seen: List[str] = []
    for value in el.xpath('.//meta[@itemprop="recipeCollection"]/@content'):
        name = str(value).strip()
        if name and name not in seen:
            seen.append(name)
    return tuple((name,) for name in seen)


def _entry(el) -> _Entry:
    source, source_url = _source(el)
    return _Entry(
        title=_text(_first(el, './/h2[@itemprop="name"]')),
        ingredients=_paragraphs(el, "recipeIngredients"),
        directions=_paragraphs(el, "recipeDirections"),
        notes=_paragraphs(el, "recipeNotes"),
        servings=_text(_first(el, './/span[@itemprop="recipeYield"]')),
        prep_time=_time(el, "prepTime"),
        cook_time=_time(el, "cookTime"),
        nutrition=_nutrition(el),
        rating=_rating(el),
        favourite=_meta(el, "recipeIsFavourite").lower() == "true",
        source=source,
        source_url=source_url,
        list_paths=_collections(el),
    )


def _chunk(entry: _Entry) -> Chunk:
    """One recipe as a full-pipeline chunk (design §5.1 mapping table)."""
    label = entry.title or _UNTITLED
    if not (entry.ingredients or entry.directions or entry.notes):
        return Chunk(
            text="", input_type=InputType.RECIPE_KEEPER, skip_reason=f"{label}: has no recipe text", label=label,
        )
    ingredients = "\n".join(entry.ingredients)
    # A notes-only recipe (the whole recipe typed into Notes) goes to the AI as the directions.
    directions = "\n".join(entry.directions) if (entry.ingredients or entry.directions) else "\n".join(entry.notes)
    restore = None
    if entry.favourite or entry.list_paths:
        restore = RestoreFields(is_favourite=entry.favourite, list_paths=entry.list_paths)
    return Chunk(
        text=recipe_text(entry.title, ingredients, directions, facts=(("Servings", entry.servings),)),
        input_type=InputType.RECIPE_KEEPER,
        source_url=entry.source_url,
        citation=source_citation(entry.source, entry.source_url),
        image_bytes=entry.photo,
        image_content_type=entry.photo_type,
        label=label,
        meta=SourceMeta(
            prep_time=entry.prep_time,
            cook_time=entry.cook_time,
            source=entry.source,
            notes="\n".join(entry.notes),
            rating=entry.rating,
            nutritional_info=entry.nutrition,
        ),
        restore=restore,
    )


def _photo(zf: zipfile.ZipFile, member: Optional[str], label: str, budget: PictureBudget) -> Optional[bytes]:
    """The main photo's bytes; one too big, over budget or unreadable is dropped, never the recipe."""
    if member is None:
        return None
    info = zf.getinfo(member)
    if info.file_size > MAX_PICTURE_BYTES:
        log.warning("RecipeKeeperReader: photo of %r is over %d bytes — continuing without it.", label,
                    MAX_PICTURE_BYTES)
        return None
    try:
        with zf.open(info) as fh:
            data = fh.read(MAX_PICTURE_BYTES + 1)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, EOFError, OSError, NotImplementedError) as exc:
        # corrupt, encrypted, truncated or an unsupported compression: the photo is lost, not the recipe
        log.warning("RecipeKeeperReader: could not read the photo of %r: %s", label, exc)
        return None
    if not data or len(data) > MAX_PICTURE_BYTES or not budget.admit(len(data), label):
        return None
    return data


class RecipeKeeperReader(RecipeReader):
    """Reads a Recipe Keeper export (.zip) into one chunk per recipe."""

    def read(self, source: str) -> List[Chunk]:
        try:
            zf = zipfile.ZipFile(source, "r")
        except (zipfile.BadZipFile, OSError) as exc:
            raise RecipeKeeperExtractionError(_NOT_AN_EXPORT) from exc
        with zf:
            names = zf.namelist()
            root = find_export_root(names)
            if root is None:
                raise RecipeKeeperExtractionError(_NOT_AN_EXPORT)
            html_name = next(n for n in names if n[len(root):].lower() == HTML_NAME and n.startswith(root))
            members = set(names)
            budget = PictureBudget("RecipeKeeperReader", limit=MAX_KEPT_PICTURE_BYTES)
            chunks: List[Chunk] = []
            with zf.open(html_name) as fh:
                events = etree.iterparse(_Capped(fh), events=("end",), tag="div", html=True, encoding="utf-8")
                for _event, el in events:
                    if DETAILS_CLASS not in _classes(el):
                        continue
                    entry = _entry(el)
                    photo_src = _first(el, './/img[contains(concat(" ", @class, " "), " recipe-photo ")]/@src')
                    member = _member(root, str(photo_src) if photo_src is not None else None, members)
                    entry.photo = _photo(zf, member, entry.title or _UNTITLED, budget)
                    if entry.photo:
                        entry.photo_type = picture_type(entry.photo)
                    chunks.append(_chunk(entry))
                    # Free the recipe just read and any siblings before it.
                    el.clear()
                    parent = el.getparent()
                    if parent is not None:
                        while el.getprevious() is not None:
                            del parent[0]
                        parent.remove(el)

        if not any(chunk.skip_reason is None for chunk in chunks):
            raise RecipeKeeperExtractionError(_NO_RECIPES)
        log.info("RecipeKeeperReader.read: produced %d chunks from %s", len(chunks), PurePosixPath(source).name)
        return chunks
