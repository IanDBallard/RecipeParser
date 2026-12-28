"""
crouton.py — Reader for Crouton exports.

A Crouton bulk export is a ZIP archive holding one ``.crumb`` file per recipe, at any
depth; a single shared recipe is a bare ``.crumb``. A ``.crumb`` is one UTF-8 JSON
object in which every field is optional. Crouton publishes no specification: the format
is recorded in the Crouton import design (Cayenne
docs/superpowers/specs/2026-12-19-crouton-import-design.md §4). Every entry goes
through the full pipeline as InputType.CROUTON.

Written from that spec alone. No code from Tandoor, Mealie or RecipeSage (AGPL).
"""
from __future__ import annotations

import codecs
import logging
import math
import zipfile
import zlib
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.citation import source_citation
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.exceptions import CroutonExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._archive import KeptText, check_expanded, load_entry, open_zip
from recipeparser.io.readers._pictures import PictureBudget, decode_picture
from recipeparser.io.readers._recipe_text import (
    UNTITLED,
    entry_directions,
    is_web_link,
    recipe_text,
)

log = logging.getLogger(__name__)

# The most one entry may be: its JSON with its base64 pictures.
_MAX_ENTRY_BYTES = 50_000_000

# One shared recipe (.crumb) is a single item: the upload ceiling applies to it.
_MAX_SINGLE_BYTES = MAX_UPLOAD_BYTES

LABEL = "Crouton export"
ENTRY_LABEL = "Crouton recipe"
ENTRY_SUFFIX = ".crumb"

_TOO_LARGE = "larger than 50 MB"
_UNREADABLE = "could not be read"

# Crouton's quantityType words (spec §5.1). ITEM has no word; an unknown type is its own word
# in lower case, so a new unit is kept as written.
_UNIT_WORDS = {
    "ITEM": "",
    "TEASPOON": "tsp",
    "TABLESPOON": "tbsp",
    "CUP": "cup",
    "MILLS": "ml",
    "LITRES": "l",
    "DECILITER": "dl",
    "GRAMS": "g",
    "KGS": "kg",
    "OUNCE": "oz",
    "POUND": "lb",
}


def is_crumb_member(name: str) -> bool:
    """True when a zip member name is a recipe file (spec §5.1): ``.crumb`` at any depth, in any case.

    Directories, anything under ``__MACOSX/`` and macOS ``._`` resource forks are not recipes.
    """
    if name.endswith("/") or name.startswith("__MACOSX/"):
        return False
    leaf = name.rsplit("/", 1)[-1]
    return leaf.lower().endswith(ENTRY_SUFFIX) and not leaf.startswith("._")


def _text(value: object) -> str:
    """A string field trimmed; anything else is empty."""
    return value.strip() if isinstance(value, str) else ""


def _number(value: object) -> Optional[float]:
    """A finite number greater than zero; a bool, a string, zero and a negative are not."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _amount_text(value: object) -> str:
    """An amount with no trailing zeros, to three decimal places: ``0.5``, ``1.333``, ``2``."""
    number = _number(value)
    if number is None:
        return ""
    return f"{number:.3f}".rstrip("0").rstrip(".")


def _duration_words(value: object) -> str:
    """Minutes as words: ``45`` is "45 min", ``90`` is "1 hr 30 min", ``120`` is "2 hr"."""
    number = _number(value)
    minutes = round(number) if number is not None else 0
    if minutes <= 0:
        return ""
    hours, rest = divmod(minutes, 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} hr" if not rest else f"{hours} hr {rest} min"


def ingredient_line(entry: object) -> str:
    """One ingredient as a line: the amount, the unit word, then the name (spec §5.1)."""
    if not isinstance(entry, dict):
        return ""
    ingredient = entry.get("ingredient")
    name = _text(ingredient.get("name")) if isinstance(ingredient, dict) else ""
    quantity = entry.get("quantity")
    quantity = quantity if isinstance(quantity, dict) else {}
    unit_type = _text(quantity.get("quantityType")).upper()
    if unit_type == "SECTION":
        return name
    amount = _amount_text(quantity.get("amount"))
    unit = _UNIT_WORDS.get(unit_type, unit_type.lower())
    return " ".join(part for part in (amount, unit, name) if part)


def _ordered(items: object) -> List[dict]:
    """The dict items of a list, sorted by ``order``; those without a numeric order last, in file order."""
    if not isinstance(items, list):
        return []

    def key(item: dict) -> Tuple[int, float]:
        order = item.get("order")
        if isinstance(order, bool) or not isinstance(order, (int, float)) or not math.isfinite(order):
            return (1, 0.0)
        return (0, float(order))

    return sorted((item for item in items if isinstance(item, dict)), key=key)  # sorted() is stable


def single_too_large() -> str:
    """The refusal's reason for a single ``.crumb`` over the ceiling, built from the ceiling itself."""
    return f"larger than {_MAX_SINGLE_BYTES // 1_000_000} MB"


def _skipped(name: str, reason: str) -> Chunk:
    """A line under "What was missed": no stage runs for it."""
    return Chunk(text="", input_type=InputType.CROUTON, skip_reason=f"{name}: {reason}", label=name or None)


def _entry_chunk(name: str, entry: dict, budget: PictureBudget) -> Chunk:
    """One Crouton recipe as a full-pipeline chunk (spec §5.1 mapping table)."""
    title = _text(entry.get("name"))
    ingredients = "\n".join(line for line in (ingredient_line(i) for i in _ordered(entry.get("ingredients"))) if line)
    steps = "\n\n".join(text for text in (_text(s.get("step")) for s in _ordered(entry.get("steps"))) if text)
    notes = _text(entry.get("notes"))
    directions = entry_directions(ingredients, steps, notes)
    if directions is None:
        return _skipped(name, "has no recipe text")  # a title alone is not a recipe

    label = title or UNTITLED
    link = _text(entry.get("webLink"))
    is_web = is_web_link(link)
    source_url = link if is_web else None
    source = None if is_web else (link or None)
    picture, picture_type = decode_picture(entry.get("images"), label, budget, "CroutonReader")
    serves = _amount_text(entry.get("serves"))

    return Chunk(
        text=recipe_text(title, ingredients, directions, facts=(("Servings", serves),)),
        input_type=InputType.CROUTON,
        source_url=source_url,
        citation=source_citation(source, source_url),
        image_bytes=picture,
        image_content_type=picture_type,
        label=label,
        meta=SourceMeta(
            prep_time=_duration_words(entry.get("duration")),
            cook_time=_duration_words(entry.get("cookingDuration")),
            notes=notes,
            nutritional_info=_text(entry.get("neutritionalInfo")) or _text(entry.get("nutritionalInfo")),
        ),
    )


class CroutonReader(RecipeReader):
    """Reads a Crouton ``.zip`` export or a single ``.crumb`` into one chunk per recipe."""

    def read(self, source: str) -> List[Chunk]:
        path = Path(source)
        single = path.suffix.lower() == ENTRY_SUFFIX
        chunks: List[Chunk] = []

        # Entries are parsed one at a time, each entry's JSON released once its chunk is built.
        budget = PictureBudget("CroutonReader")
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
                    detail = single_too_large() if data is None else "not readable JSON"
                    raise CroutonExtractionError(f"is not a {ENTRY_LABEL}: {detail}.")
                log.warning("CroutonReader: skipping %r — %s.", name, reason)
                chunks.append(_skipped(name, reason))
                continue
            chunks.append(_entry_chunk(name, entry, budget))
            kept.add(chunks[-1])

        if not any(chunk.skip_reason is None for chunk in chunks):
            raise CroutonExtractionError("contains no recipes.")
        log.info("CroutonReader.read: produced %d chunks from %s", len(chunks), path.name)
        return chunks

    def _entries(self, path: Path, single: bool) -> Iterator[Tuple[str, Optional[bytes]]]:
        """(name, bytes) per entry, the name without its extension; bytes is None past the cap."""
        if single:
            with path.open("rb") as fh:
                data = fh.read(_MAX_SINGLE_BYTES + 1)
            yield path.stem, (None if len(data) > _MAX_SINGLE_BYTES else data)
            return

        if not zipfile.is_zipfile(path):
            raise CroutonExtractionError(f"is not a {LABEL}: not a ZIP archive.")
        try:
            zf = open_zip(path)
        except zipfile.BadZipFile as exc:
            raise CroutonExtractionError(f"is not a {LABEL}: not a ZIP archive.") from exc
        with zf:
            check_expanded(zf)
            for info in zf.infolist():
                member = info.filename
                if info.is_dir() or not is_crumb_member(member):
                    continue
                name = member.rsplit("/", 1)[-1][: -len(ENTRY_SUFFIX)]
                try:
                    with zf.open(info) as fh:
                        data = fh.read(_MAX_ENTRY_BYTES + 1)
                # corrupt, encrypted, unsupported or truncated members
                except (
                    zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError, OSError,
                ) as exc:
                    log.warning("CroutonReader: could not open member %r: %s", member, exc)
                    yield name, b""  # empty bytes fail to parse and become "could not be read"
                    continue
                yield name, (None if len(data) > _MAX_ENTRY_BYTES else data)
