"""
plan_to_eat.py — Reader for Plan to Eat exports.

A Plan to Eat export is one bare CSV file: a header row, then one row per recipe. Plan to Eat
publishes the column list and nothing about the dialect, so the shapes the reader accepts are
recorded in the Plan to Eat import design (Cayenne docs/superpowers/specs/2026-12-19-plan-to-eat-import-design.md
§4, §5.1). Every recipe goes through the full pipeline as InputType.PLAN_TO_EAT, like a Recipe Keeper entry.

Written from that spec alone. No code from Tandoor, Mealie or RecipeSage (AGPL).

The whole file is read into memory, which is fine because the export holds photo links, not photos.
"""
from __future__ import annotations

import csv
import logging
import threading
from pathlib import PurePath
from typing import Dict, List, Optional

from recipeparser.core.citation import source_citation
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.exceptions import PlanToEatExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._recipe_text import iso_duration_words, recipe_text

log = logging.getLogger(__name__)

LABEL = "Plan to Eat export"
_UNTITLED = "Untitled recipe"
_NOT_AN_EXPORT = f"is not a {LABEL}."
_NOT_A_CSV = "could not be read as a CSV file."
_NO_RECIPES = "contains no recipes."

#: Long enough for a Directions cell of a book's worth of steps; csv's own default is 131,072.
_FIELD_LIMIT = 1_000_000
_LIMIT_LOCK = threading.Lock()

#: The nutrition columns (matched key, the name its line is written with), in the order their lines are
#: written (design §5.1).
_NUTRITION = (
    ("calories", "Calories"), ("fat", "Fat"), ("saturated fat", "Saturated Fat"), ("cholesterol", "Cholesterol"),
    ("sodium", "Sodium"), ("sugar", "Sugar"), ("carbohydrate", "Carbohydrate"), ("fiber", "Fiber"),
    ("protein", "Protein"),
)


def _normal(header: str) -> str:
    return " ".join(header.split()).lower()


def _rows(source: str) -> List[List[str]]:
    """Every row of the file, with csv's field limit raised for the read only."""
    # csv.field_size_limit is process-global and the API reads in worker threads: the lock keeps one
    # read from restoring a stale limit under another.
    with _LIMIT_LOCK:
        old_limit = csv.field_size_limit(_FIELD_LIMIT)
        try:
            with open(source, encoding="utf-8-sig", errors="replace", newline="") as fh:
                # strict: a quote left open fails the read rather than swallowing the rows after it.
                return list(csv.reader(fh, strict=True))
        except csv.Error as exc:
            raise PlanToEatExtractionError(_NOT_A_CSV) from exc
        finally:
            csv.field_size_limit(old_limit)


def _line(line: str) -> str:
    """
    One line of an Ingredients or Directions cell. Plan to Eat writes a section heading as a line that
    starts with a comma (", For the sauce"); it becomes the heading's name alone, the way the Crouton
    reader writes a section, so REFINE sees the same shape from every reader. A line that is only a
    comma comes back empty and is dropped. Any other line is kept as written.
    """
    text = line.strip()
    return text[1:].strip() if text.startswith(",") else line


def _lines(cell: str) -> str:
    """A multi-line cell's non-blank lines, with section headings written as their names."""
    return "\n".join(text for text in map(_line, cell.splitlines()) if text.strip())


def _minutes_as_words(cell: str) -> str:
    """A bare whole number is minutes, written as words ("75" -> "1 hr 15 min", "0" -> ""); other text stays."""
    return iso_duration_words(f"PT{cell}M") if cell.isascii() and cell.isdigit() else cell


def _web_link(cell: str) -> Optional[str]:
    return cell if cell.lower().startswith(("http://", "https://")) else None


def _picture_link(cell: str) -> Optional[str]:
    """Only an https photo link: Cayenne's pages load no http picture (design §5.1)."""
    return cell if cell.lower().startswith("https://") else None


def _chunk(cells: Dict[str, str]) -> Chunk:
    """One recipe row as a full-pipeline chunk (design §5.1 mapping table)."""
    title = cells["title"]
    label = title or _UNTITLED
    ingredients = _lines(cells["ingredients"])
    directions = _lines(cells["directions"])
    if not (ingredients or directions):
        return Chunk(text="", input_type=InputType.PLAN_TO_EAT, skip_reason=f"{label}: has no recipe text", label=label)
    source = cells["source"]
    source_url = _web_link(cells["url"])
    nutrition = "\n".join(f"{name}: {cells[key]}" for key, name in _NUTRITION if cells[key])
    return Chunk(
        text=recipe_text(
            label,
            ingredients,
            directions,
            facts=(("Servings", cells["servings"]), ("Yield", cells["yield"])),
        ),
        input_type=InputType.PLAN_TO_EAT,
        source_url=source_url,
        image_url=_picture_link(cells["photo url"]),
        citation=source_citation(source, source_url),
        label=label,
        meta=SourceMeta(
            prep_time=_minutes_as_words(cells["prep time"]),
            cook_time=_minutes_as_words(cells["cook time"]),
            total_time=_minutes_as_words(cells["total time"]),
            rating=cells["rating"],
            nutritional_info=nutrition,
            description=cells["description"],
        ),
    )


_MAPPED = (
    "title", "description", "source", "url", "prep time", "cook time", "total time", "servings", "yield",
    "ingredients", "directions", "rating", "photo url",
) + tuple(key for key, _name in _NUTRITION)


class PlanToEatReader(RecipeReader):
    """Reads a Plan to Eat export (.csv) into one chunk per recipe."""

    def read(self, source: str) -> List[Chunk]:
        rows = _rows(source)
        if not rows:
            raise PlanToEatExtractionError(_NOT_AN_EXPORT)
        # The first column with a name wins.
        index: Dict[str, int] = {}
        for position, header in enumerate(rows[0]):
            index.setdefault(_normal(header), position)
        if "title" not in index or not ("ingredients" in index or "directions" in index):
            raise PlanToEatExtractionError(_NOT_AN_EXPORT)

        chunks: List[Chunk] = []
        for row in rows[1:]:
            if not any(cell.strip() for cell in row):
                continue
            cells = {
                key: (row[index[key]].strip() if key in index and index[key] < len(row) else "")
                for key in _MAPPED
            }
            chunks.append(_chunk(cells))

        if not any(chunk.skip_reason is None for chunk in chunks):
            raise PlanToEatExtractionError(_NO_RECIPES)
        log.info("PlanToEatReader.read: produced %d chunks from %s", len(chunks), PurePath(source).name)
        return chunks
