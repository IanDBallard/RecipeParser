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
    """What ``correct_recipe_text`` answered, run by run, and the recipes skipped for want of an original."""

    both: int = 0
    original: int = 0
    not_found: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        return self.both + self.original + self.not_found

    def lines(self, *, live: bool) -> List[str]:
        """The counts to print. The no-original line is printed on a dry run and a live run alike."""
        lines = []
        if live:
            lines += [
                f"{self.both} recipe(s) corrected in the original and the cook's copy",
                f"{self.original} recipe(s) corrected in the original only",
            ]
        lines.append(
            f"{self.skipped + self.not_found} recipe(s) have no original yet and were skipped: "
            "run scripts/backfill_originals.py first"
        )
        return lines


def _read(sb: Any, table: str, columns: str, user_id: Optional[str], page: int) -> Iterator[Dict[str, Any]]:
    offset = 0
    while True:
        query = sb.table(table).select(columns)
        if user_id is not None:
            query = query.eq("user_id", user_id)
        rows = query.order("id").range(offset, offset + page - 1).execute().data or []
        if not rows:
            return
        yield from rows
        offset += page


def read_originals(
    sb: Any, columns: str, *, user_id: Optional[str] = None, page: int = PAGE
) -> Iterator[Dict[str, Any]]:
    """Every row of ``recipe_originals`` (optionally one owner's), ``columns`` as PostgREST spells them."""
    return _read(sb, "recipe_originals", columns, user_id, page)


def read_recipes(
    sb: Any, columns: str, *, user_id: Optional[str] = None, page: int = PAGE
) -> Iterator[Dict[str, Any]]:
    """Every row of ``recipes`` (optionally one owner's), paged by id: PostgREST stops at 1,000 rows a request."""
    return _read(sb, "recipes", columns, user_id, page)


def without_original(
    sb: Any, originals: List[Dict[str, Any]], *, user_id: Optional[str] = None
) -> List[Dict[str, Any]]:
    """``id`` and ``title`` of each recipe in scope that has no original. A script skips these whole."""
    have = {o["id"] for o in originals}
    return [r for r in read_recipes(sb, "id,title", user_id=user_id) if r["id"] not in have]


def correct(sb: Any, recipe_id: str, original: Dict[str, Any], wanted: Dict[str, Any], outcomes: Outcomes) -> None:
    """Send the values in ``wanted`` that differ from ``original``'s; make no call when none do."""
    text = {name: value for name, value in wanted.items() if value != original.get(name)}
    if not text:
        return
    answer = sb.rpc("correct_recipe_text", {"p_id": recipe_id, "p_text": text}).execute().data
    if answer not in ("both", "original", "not_found"):
        raise ValueError(f"correct_recipe_text answered {answer!r} for {recipe_id}")
    setattr(outcomes, answer, getattr(outcomes, answer) + 1)
