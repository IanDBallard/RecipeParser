"""Archive entry names for ``.paprikarecipes`` writers.

A ZIP archive holds entries by name, and a reader that opens them by name sees
only one of two entries that share it. Recipes from one book can share a title
(#241: eight recipes the model titled "Breakfast Taco Recipe"), so every writer
names its entries here, where a repeated name is given a number and logged.

The recipe's own title (the ``name`` inside the entry) is never changed.
"""
from __future__ import annotations

import logging
from typing import Set

log = logging.getLogger(__name__)

_EXTENSION = ".paprikarecipe"


def safe_entry_stem(title: str) -> str:
    """The title kept to letters, digits, spaces, hyphens and underscores."""
    stem = "".join(c for c in title if c.isalnum() or c in " -_").strip()
    return stem or "Untitled_Recipe"


def unique_entry_name(title: str, used: Set[str]) -> str:
    """An entry name for ``title`` that no earlier entry in ``used`` has.

    Names are compared without case, since an archive unpacked on Windows or
    macOS would merge two names that differ only in case. ``used`` holds the
    casefolded names given so far and is updated in place.
    """
    stem = safe_entry_stem(title)
    name = f"{stem}{_EXTENSION}"
    n = 1
    while name.casefold() in used:
        n += 1
        name = f"{stem} ({n}){_EXTENSION}"
    if n > 1:
        log.warning(
            "Another recipe in this archive is already titled '%s'; "
            "this one is written as '%s'.",
            title,
            name[: -len(_EXTENSION)],
        )
    used.add(name.casefold())
    return name
