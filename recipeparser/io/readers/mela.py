"""
mela.py — Reader for Mela exports.

A ``.melarecipes`` file is a ZIP archive whose members are ``.melarecipe``
files; a ``.melarecipe`` is one UTF-8 JSON object, uncompressed. Mela publishes
no specification: the format is recorded in the Mela import design (Cayenne
docs/superpowers/specs/2026-11-13-mela-import-design.md §4). Every entry goes
through the full pipeline as InputType.MELA, like a legacy Paprika entry.

Written from that spec alone. No code from Tandoor, Mealie or RecipeSage (AGPL).
"""
from __future__ import annotations

import codecs
import logging
import re
import zipfile
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.citation import source_citation
from recipeparser.core.models import Chunk, InputType, RestoreFields, SourceMeta
from recipeparser.exceptions import MelaExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._archive import KeptText, check_expanded, load_entry, open_zip
from recipeparser.io.readers._markdown_links import Link, replace_links
from recipeparser.io.readers._pictures import PictureBudget, decode_picture
from recipeparser.io.readers._recipe_text import UNTITLED, entry_directions, is_web_link, recipe_text

log = logging.getLogger(__name__)

# The most one entry may be: its JSON with its base64 pictures. A library has no
# ceiling (it is a whole collection), so each entry is bounded instead.
_MAX_ENTRY_BYTES = 50_000_000

# One shared recipe (.melarecipe) is a single item: the upload ceiling applies to it at
# POST /jobs/file, and the reader holds it to the same number for any other caller.
_MAX_SINGLE_BYTES = MAX_UPLOAD_BYTES

LABEL = "Mela export"
ENTRY_LABEL = "Mela recipe"
ENTRY_SUFFIX = ".melarecipe"

_HEADING = re.compile(r"^[ \t]*#+[ \t]+(\S.*)$", re.MULTILINE)
# A link's url, which may hold one level of balanced parentheses.
_LINK_URL = re.compile(r"((?:[^()]|\([^()]*\))*)\)")

_TOO_LARGE = "larger than 50 MB"
_UNREADABLE = "could not be read"


def clean_text(value: object) -> str:
    """Mela's two text conventions made plain (spec §5.1); anything not a string is empty.

    ``# Heading`` lines become the heading alone. ``[label](mela://…)`` becomes the
    label, and ``[label](url)`` becomes ``label (url)``. Nothing else changes.
    """
    return _HEADING.sub(lambda m: m.group(1).rstrip(" \t"), _clean_links(value))


def _clean_links(value: object) -> str:
    """Links only (spec §5.1): ``mela://`` gives the label, a web link ``label (url)``; all else is verbatim."""
    if not isinstance(value, str):
        return ""

    def _link(link: Link) -> str:
        label, url = link.label, link.target.strip()
        if url.lower().startswith("mela://"):
            return label
        if is_web_link(url):
            return f"{label} ({url})"
        return value[link.start:link.end]

    return replace_links(value, _link, target=_LINK_URL)


def _text(value: object) -> str:
    """A string field trimmed; a number (not a bool) as its text, e.g. ``"yield": 8``; else empty."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value).strip()
    return value.strip() if isinstance(value, str) else ""


def _skipped(name: str, reason: str) -> Chunk:
    """A line under "What was missed": no stage runs for it (D6)."""
    return Chunk(text="", input_type=InputType.MELA, skip_reason=f"{name}: {reason}", label=name or None)


def _entry_chunk(name: str, entry: dict, budget: PictureBudget) -> Chunk:
    """One Mela recipe as a full-pipeline chunk (spec §5.1 mapping table)."""
    title = _text(entry.get("title"))
    ingredients = clean_text(entry.get("ingredients")).strip()
    instructions = clean_text(entry.get("instructions")).strip()
    notes = clean_text(entry.get("notes")).strip()
    directions = entry_directions(ingredients, instructions, notes)
    if directions is None:
        return _skipped(name, "has no recipe text")  # a title alone is not a recipe

    label = title or UNTITLED
    link = _text(entry.get("link"))
    is_web = is_web_link(link)
    source_url = link if is_web else None
    source = None if is_web or link.lower().startswith("mela://") else (link or None)
    picture, picture_type = decode_picture(entry.get("images"), label, budget, "MelaReader")

    return Chunk(
        text=recipe_text(
            title,
            ingredients,
            directions,
            facts=(("Servings", _text(entry.get("yield"))), ("Total time", _text(entry.get("totalTime")))),
        ),
        input_type=InputType.MELA,
        source_url=source_url,
        citation=source_citation(source, source_url),
        image_bytes=picture,
        image_content_type=picture_type,
        label=label,
        meta=SourceMeta(
            prep_time=_text(entry.get("prepTime")),
            cook_time=_text(entry.get("cookTime")),
            notes=clean_text(entry.get("notes")),
            nutritional_info=_text(entry.get("nutrition")),
            description=_clean_links(entry.get("text")),
        ),
        restore=RestoreFields(is_favourite=True) if entry.get("favorite") is True else None,
    )


class MelaReader(RecipeReader):
    """Reads a ``.melarecipes`` archive or a single ``.melarecipe`` into one chunk per recipe."""

    def read(self, source: str) -> List[Chunk]:
        path = Path(source)
        single = path.suffix.lower() == ENTRY_SUFFIX
        chunks: List[Chunk] = []

        # Entries are parsed one at a time, each entry's JSON released once its chunk is
        # built. The chunks themselves are all kept, so pictures are bounded per picture
        # and per read (MAX_PICTURE_BYTES, MAX_KEPT_PICTURE_BYTES in _pictures).
        budget = PictureBudget("MelaReader")
        kept = KeptText()
        for name, data in self._entries(path, single):
            entry = None
            if data is not None:
                try:
                    parsed = load_entry(data.removeprefix(codecs.BOM_UTF8))
                    entry = parsed if isinstance(parsed, dict) else None
                except ValueError:  # not JSON, not UTF-8, or too many values
                    entry = None
            if entry is None:
                reason = _TOO_LARGE if data is None else _UNREADABLE
                if single:
                    too_large = f"larger than {_MAX_SINGLE_BYTES // 1_000_000} MB"
                    detail = too_large if data is None else "not readable JSON"
                    raise MelaExtractionError(f"is not a {ENTRY_LABEL}: {detail}.")
                log.warning("MelaReader: skipping %r — %s.", name, reason)
                chunks.append(_skipped(name, reason))
                continue
            chunks.append(_entry_chunk(name, entry, budget))
            kept.add(chunks[-1])

        if not any(chunk.skip_reason is None for chunk in chunks):
            raise MelaExtractionError("contains no recipes.")
        log.info("MelaReader.read: produced %d chunks from %s", len(chunks), path.name)
        return chunks

    def _entries(self, path: Path, single: bool) -> Iterator[Tuple[str, Optional[bytes]]]:
        """(name, bytes) per entry, the name without its extension; bytes is None past the cap."""
        if single:
            with path.open("rb") as fh:
                data = fh.read(_MAX_SINGLE_BYTES + 1)
            yield path.stem, (None if len(data) > _MAX_SINGLE_BYTES else data)
            return

        if not zipfile.is_zipfile(path):
            raise MelaExtractionError(f"is not a {LABEL}: not a ZIP archive.")
        try:
            zf = open_zip(path)
        except zipfile.BadZipFile as exc:
            raise MelaExtractionError(f"is not a {LABEL}: not a ZIP archive.") from exc
        with zf:
            check_expanded(zf)
            for info in zf.infolist():
                member = info.filename
                leaf = member.rsplit("/", 1)[-1]
                if info.is_dir() or not leaf.lower().endswith(ENTRY_SUFFIX):
                    continue
                if member.startswith("__MACOSX/") or leaf.startswith("._"):
                    continue  # macOS resource forks, not recipes (Review Focus 1)
                name = leaf[: -len(ENTRY_SUFFIX)]
                try:
                    with zf.open(info) as fh:
                        data = fh.read(_MAX_ENTRY_BYTES + 1)
                except Exception as exc:  # corrupt (zlib.error), encrypted (RuntimeError), unsupported, truncated
                    log.warning("MelaReader: could not open member %r: %s", member, exc)
                    yield name, b""  # empty bytes fail to parse and become "could not be read"
                    continue
                yield name, (None if len(data) > _MAX_ENTRY_BYTES else data)
