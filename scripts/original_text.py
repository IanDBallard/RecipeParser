"""
The one call every text-correction script makes (Cayenne spec D5, foreign-language recipes).

A recipe's source text is corrected on its read-only original, through the database function
``correct_recipe_text``, which also corrects the cook's copy when that copy is unchanged and in
the original's language. No script writes a recipe's source-text columns directly.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional

PAGE = 500


@dataclass
class Outcomes:
    """What ``correct_recipe_text`` answered, run by run."""

    both: int = 0
    original: int = 0
    not_found: int = 0

    @property
    def total(self) -> int:
        return self.both + self.original + self.not_found

    def lines(self) -> List[str]:
        return [
            f"{self.both} recipe(s) corrected in the original and the cook's copy",
            f"{self.original} recipe(s) corrected in the original only",
            f"{self.not_found} recipe(s) have no original yet",
        ]


def read_originals(
    sb: Any, columns: str, *, user_id: Optional[str] = None, page: int = PAGE
) -> Iterator[Dict[str, Any]]:
    """Every row of ``recipe_originals`` (optionally one owner's), ``columns`` as PostgREST spells them."""
    offset = 0
    while True:
        query = sb.table("recipe_originals").select(columns)
        if user_id is not None:
            query = query.eq("user_id", user_id)
        rows = query.order("id").range(offset, offset + page - 1).execute().data or []
        if not rows:
            return
        yield from rows
        offset += page


def correct(sb: Any, recipe_id: str, original: Dict[str, Any], wanted: Dict[str, Any], outcomes: Outcomes) -> None:
    """Send the values in ``wanted`` that differ from ``original``'s; make no call when none do."""
    text = {name: value for name, value in wanted.items() if value != original.get(name)}
    if not text:
        return
    answer = sb.rpc("correct_recipe_text", {"p_id": recipe_id, "p_text": text}).execute().data
    if answer not in ("both", "original", "not_found"):
        raise ValueError(f"correct_recipe_text answered {answer!r} for {recipe_id}")
    setattr(outcomes, answer, getattr(outcomes, answer) + 1)
