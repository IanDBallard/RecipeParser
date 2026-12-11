"""Builds small Recipe Keeper exports for tests. Written from the Recipe Keeper import design §4.

The markup comes from the corpus builder's own ``RkRecipe`` (tools/build_golden_corpus.py), so a
test export and the corpus fixture cannot drift apart. No fixture or code from another importer.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple, Union

from PIL import Image

from tools.build_golden_corpus import RK_ZIP_DATE, RkRecipe, recipes_html, rk_block


def _tiny_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buf, "JPEG")
    return buf.getvalue()


TINY_JPEG = _tiny_jpeg()

_counter = iter(range(1, 10**9))


def recipe(
    *,
    name: str = "Pie",
    ingredients: Sequence[str] = ("1 egg",),
    directions: Sequence[str] = ("Bake.",),
    notes: Sequence[str] = (),
    courses: Sequence[str] = ("Main Dish",),
    category: str = "",
    collections: Sequence[str] = (),
    source_text: str = "",
    source_url: str = "",
    yield_text: str = "",
    prep: Tuple[str, str] = ("", "PT0S"),
    cook: Tuple[str, str] = ("", "PT0S"),
    nutrition: Sequence[Tuple[str, str, str, str]] = (),
    favourite: Union[bool, str] = False,
    rating: Union[int, str] = 0,
    photo_src: Optional[str] = None,
    recipe_id: Optional[str] = None,
) -> RkRecipe:
    """One recipe with the given fields; defaults are a minimal recipe with no photo."""
    first, *more = list(collections) or [""]
    return RkRecipe(
        recipe_id=recipe_id or f"00000000-0000-4000-8000-{next(_counter):012d}",
        name=name,
        courses=list(courses),
        category=category,
        collection=first,
        more_collections=more,
        source_text=source_text,
        source_url=source_url,
        yield_text=yield_text,
        prep=prep,
        cook=cook,
        ingredients=list(ingredients),
        directions=list(directions),
        notes=list(notes),
        nutrition=list(nutrition),
        favourite=favourite,  # type: ignore[arg-type]  # a str here tests "true" in lower case
        rating=rating,  # type: ignore[arg-type]
        photo_src=photo_src,
    )


def recipe_block(**fields) -> str:
    """One ``recipe-details`` block in the export's markup."""
    return rk_block(recipe(**fields))


def make_export(
    tmp_path: Path,
    recipes: List[RkRecipe],
    photos: Optional[Dict[str, bytes]] = None,
    *,
    name: str = "RecipeKeeper.zip",
    html_name: str = "recipes.html",
    folder: str = "",
    html: Optional[bytes] = None,
) -> str:
    """A Recipe Keeper export zip; ``folder`` ("Name/") nests it one level down, as a re-zip does."""
    path = tmp_path / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        body = recipes_html(recipes) if html is None else html
        zf.writestr(zipfile.ZipInfo(folder + html_name, RK_ZIP_DATE), body)
        for member, data in (photos or {}).items():
            zf.writestr(zipfile.ZipInfo(folder + member, RK_ZIP_DATE), data)
    return str(path)
