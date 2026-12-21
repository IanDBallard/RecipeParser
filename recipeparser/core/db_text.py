"""recipeparser/core/db_text.py — text taken down to what the database can hold.

Postgres refuses U+0000 in ``text`` and ``jsonb`` (error 22P05), and half a surrogate pair cannot be
encoded as UTF-8, so the request is never sent. Either one, in any one string, fails the whole row:
a recipe was lost (Cayenne F-1101), or an import's ending (Cayenne F-1098).
"""
from __future__ import annotations

import re
from typing import Any

UNSTORABLE = r"\x00\ud800-\udfff"
_UNSTORABLE = re.compile(f"[{UNSTORABLE}]")


def strip_text(value: Any, pattern: "re.Pattern[str]") -> Any:
    """``value`` with every match of ``pattern`` taken out of its strings.

    Recurses into dicts and lists, returning new ones, so the caller's own are left as they were.
    """
    if isinstance(value, str):
        return pattern.sub("", value)
    if isinstance(value, dict):
        return {k: strip_text(v, pattern) for k, v in value.items()}
    if isinstance(value, list):
        return [strip_text(v, pattern) for v in value]
    return value


def storable_text(value: Any) -> Any:
    """``value`` without the characters the database cannot hold, and otherwise as it was written.

    For a recipe's own row, which is verbatim: a form feed or any other odd character is stored.
    """
    return strip_text(value, _UNSTORABLE)
