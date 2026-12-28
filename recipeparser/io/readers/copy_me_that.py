"""
copy_me_that.py — Reader for Copy Me That exports.

A Copy Me That export is a ZIP archive holding one ``recipes.html`` (every recipe, each a
``<div class="recipe">`` whose fields are marked by ``id``) and the photos under ``images/``.
Copy Me That publishes no specification: the format is recorded in the Copy Me That import design
(Cayenne docs/superpowers/specs/2026-12-19-copy-me-that-import-design.md §4). Every recipe goes
through the full pipeline as InputType.COPY_ME_THAT, like a Recipe Keeper entry.

Written from that spec alone. No code from Tandoor, Mealie or RecipeSage (AGPL).

The ids repeat in every recipe, so each field is found by an XPath relative to its block. The file
is parsed one recipe at a time and each recipe's element freed once its chunk is built. An export
re-zipped inside one top-level folder is read from that folder.
"""
from __future__ import annotations

import logging
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import List, Optional, Tuple

from recipeparser.core.citation import source_citation
from recipeparser.core.models import Chunk, InputType, RestoreFields, SourceMeta
from recipeparser.exceptions import CopyMeThatExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._archive import check_expanded, open_zip
from recipeparser.io.readers._html_library import (
    CappedUtf8,
    classes,
    element_text,
    find_export_root,
    first,
    html_member,
    iter_blocks,
    photo_member,
    read_photo,
)
from recipeparser.io.readers._pictures import (
    MAX_KEPT_PICTURE_BYTES,
    MAX_PICTURE_BYTES,
    PictureBudget,
    picture_type,
)
from recipeparser.io.readers._recipe_text import (
    UNTITLED,
    entry_directions,
    is_web_link,
    iso_duration_words,
    recipe_text,
)

log = logging.getLogger(__name__)

#: The whole library is one file, so it gets Recipe Keeper's room (design §5.4).
MAX_HTML_BYTES = 100_000_000

LABEL = "Copy Me That export"
BLOCK_CLASS = "recipe"
_NOT_AN_EXPORT = f"is not a {LABEL}."
_TOO_LARGE = "is too large to import: its recipes file is over 100 MB."
_NO_RECIPES = "contains no recipes."

_SPACER = "recipeIngredient_spacer"


def _by_id(el, ident: str) -> str:
    return element_text(first(el, f'.//*[@id="{ident}"]'))


def _has_class(name: str) -> str:
    return f'contains(concat(" ", normalize-space(@class), " "), " {name} ")'


def _lines(parent, skip_class: str = "") -> List[str]:
    """The non-empty text of each direct ``li`` of ``parent``, in order; a spacer is skipped."""
    if parent is None:
        return []
    out = []
    for li in parent.xpath("./li"):
        if skip_class and skip_class in classes(li):
            continue
        text = element_text(li)
        if text:
            out.append(text)
    return out


def _rating(el) -> Optional[int]:
    try:
        value = int(_by_id(el, "ratingValue"))
    except ValueError:
        return None
    return value if 1 <= value <= 5 else None


def _categories(el) -> Tuple[Tuple[str, ...], ...]:
    seen: List[str] = []
    for span in el.xpath(f".//span[{_has_class('recipeCategory')}]"):
        name = element_text(span)
        if name and not name.endswith(":") and name not in seen:
            seen.append(name)
    return tuple((name,) for name in seen)


@dataclass
class _Entry:
    """One recipe's fields, gathered before its chunk is built (design §5.4)."""

    title: str
    ingredients: List[str]
    steps: List[str]
    notes: List[str]
    servings: str
    prep_time: str
    cook_time: str
    description: str
    rating: Optional[int]
    starred: bool
    source_url: Optional[str]
    list_paths: Tuple[Tuple[str, ...], ...]
    photo: Optional[bytes] = None
    photo_type: str = "image/jpeg"


def _entry(el) -> _Entry:
    href = first(el, './/a[@id="original_link"]/@href')
    href = str(href).strip() if href is not None else ""
    return _Entry(
        title=_by_id(el, "name"),
        ingredients=_lines(first(el, './/*[@id="recipeIngredients"]'), _SPACER),
        steps=_lines(first(el, './/*[@id="recipeInstructions"]')),
        notes=[t for t in (element_text(li) for li in el.xpath(f".//li[{_has_class('recipeNote')}]")) if t],
        servings=_by_id(el, "recipeYield"),
        prep_time=iso_duration_words(element_text(first(el, './/span[@meta="prepTime"]'))),
        cook_time=iso_duration_words(element_text(first(el, './/span[@meta="cookTime"]'))),
        description=_by_id(el, "description"),
        rating=_rating(el),
        starred=bool(_by_id(el, "starred")),
        source_url=href if is_web_link(href) else None,
        list_paths=_categories(el),
    )


def _chunk(entry: _Entry) -> Chunk:
    """One recipe as a full-pipeline chunk (design §5.4 mapping table)."""
    label = entry.title or UNTITLED
    ingredients = "\n".join(entry.ingredients)
    directions = entry_directions(ingredients, "\n".join(entry.steps), "\n".join(entry.notes))
    if directions is None:
        return Chunk(
            text="", input_type=InputType.COPY_ME_THAT, skip_reason=f"{label}: has no recipe text", label=label,
        )
    restore = None
    if entry.starred or entry.list_paths:
        restore = RestoreFields(is_favourite=entry.starred, list_paths=entry.list_paths)
    return Chunk(
        text=recipe_text(entry.title, ingredients, directions, facts=(("Servings", entry.servings),)),
        input_type=InputType.COPY_ME_THAT,
        source_url=entry.source_url,
        citation=source_citation(None, entry.source_url),
        image_bytes=entry.photo,
        image_content_type=entry.photo_type,
        label=label,
        meta=SourceMeta(
            prep_time=entry.prep_time,
            cook_time=entry.cook_time,
            description=entry.description,
            notes="\n".join(entry.notes),
            rating=entry.rating,
        ),
        restore=restore,
    )


class CopyMeThatReader(RecipeReader):
    """Reads a Copy Me That export (.zip) into one chunk per recipe."""

    def read(self, source: str) -> List[Chunk]:
        try:
            zf = open_zip(source)
        except (zipfile.BadZipFile, OSError) as exc:
            raise CopyMeThatExtractionError(_NOT_AN_EXPORT) from exc
        with zf:
            check_expanded(zf)
            names = zf.namelist()
            root = find_export_root(names)
            if root is None:
                raise CopyMeThatExtractionError(_NOT_AN_EXPORT)
            html_name = html_member(names, root)
            members = set(names)
            budget = PictureBudget("CopyMeThatReader", limit=MAX_KEPT_PICTURE_BYTES)
            chunks: List[Chunk] = []
            with zf.open(html_name) as fh:
                capped = CappedUtf8(fh, MAX_HTML_BYTES, lambda: CopyMeThatExtractionError(_TOO_LARGE))
                for el in iter_blocks(capped, BLOCK_CLASS):
                    entry = _entry(el)
                    photo_src = first(el, f".//img[{_has_class('recipeImage')}]/@src")
                    label = entry.title or UNTITLED
                    member = photo_member(
                        root, str(photo_src) if photo_src is not None else None, members, label, "CopyMeThatReader",
                    )
                    entry.photo = read_photo(
                        zf, member, label, budget, MAX_PICTURE_BYTES, "CopyMeThatReader",
                    )
                    if entry.photo:
                        entry.photo_type = picture_type(entry.photo)
                    chunks.append(_chunk(entry))

        if not any(chunk.skip_reason is None for chunk in chunks):
            raise CopyMeThatExtractionError(_NO_RECIPES)
        log.info("CopyMeThatReader.read: produced %d chunks from %s", len(chunks), PurePosixPath(source).name)
        return chunks
