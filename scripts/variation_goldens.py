"""
scripts/variation_goldens.py -- what full_recipe_goldens.py and find_goldens.py share: the entries of
variation_goldens.yaml, the command line, and the recipes read for a run. place_goldens.py has entries of its own
and shares the rest. It calls no model and writes no data.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence

import yaml

from recipeparser.adapters.error_log import error_name
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, is_usable
from recipeparser.core.stages.categorize import chunked
from scripts.category_links import paged

GOLDENS = Path(__file__).with_name("variation_goldens.yaml")

#: What a frozen recipe must hold. Any other column the script reads is taken from the file too if it is there.
FROZEN_TEXT = ("title", "ingredient_lines", "direction_steps", "notes")

#: Ids named in one read: they travel in the request's address, which has a limit.
_IDS_PER_READ = 100

_KEYS = {"id", "recipe_id", "original_id", "expect_gap", "expect_sum"}
#: A name that says nothing of the recipe: it is logged.
_SLUG = re.compile(r"(?:variation|uses|neither)-\d\d")

Row = Dict[str, Any]


# ---------------------------------------------------------------------------
# The entries
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Golden:
    id: str
    recipe_id: str
    original_id: Optional[str]  # None: the recipe is not a variation
    expect_gap: bool = False
    expect_sum: bool = False


def _uuid(entry: Mapping[str, Any], key: str) -> str:
    try:
        return str(uuid.UUID(entry[key]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError(f"{entry['id']}: {key} is missing or is not a recipe's id") from None


def _golden(entry: Any, place: int) -> Golden:
    """One entry, checked. An error quotes no value but a neutral id: a mistake is likely to be a recipe's text."""
    if not isinstance(entry, dict) or not _SLUG.fullmatch(str(entry.get("id"))):
        raise ValueError(f"entry {place}: it needs an id such as variation-01, uses-01 or neither-01")
    if set(entry) - _KEYS:
        raise ValueError(f"{entry['id']}: {len(set(entry) - _KEYS)} unknown key(s); only {sorted(_KEYS)} may stand")
    recipe_id = _uuid(entry, "recipe_id")
    # null is said, not left out, so that a forgotten original does not turn a variation into a recipe that is none.
    none = "original_id" in entry and entry["original_id"] is None
    original_id = None if none else _uuid(entry, "original_id")
    if original_id == recipe_id:
        raise ValueError(f"{entry['id']}: the recipe is named as a variation of itself")
    flags = {key: entry.get(key, False) for key in ("expect_gap", "expect_sum")}
    for key, value in flags.items():
        if not isinstance(value, bool):
            raise ValueError(f"{entry['id']}: {key} must be true or false")
    if original_id is None and any(flags.values()):
        raise ValueError(f"{entry['id']}: nothing is written for a recipe with no original, so nothing is expected")
    return Golden(entry["id"], recipe_id, original_id, **flags)


def load_goldens(path: Path = GOLDENS) -> List[Golden]:
    goldens: Dict[str, Golden] = {}
    for place, entry in enumerate(yaml.safe_load(path.read_text(encoding="utf-8")), start=1):
        golden = _golden(entry, place)
        if golden.id in goldens:
            raise ValueError(f"{golden.id}: a second entry of that name")
        goldens[golden.id] = golden
    return list(goldens.values())


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def _outside_git(path: Path, holds: str) -> None:
    """Refuse a path inside any git checkout, this one, another worktree or another repository."""
    if any((folder / ".git").exists() for folder in path.resolve().parents):
        raise SystemExit(f"{path} is in a git checkout, and {holds} a cookbook's text; name a file outside.")


def arguments(description: Optional[str], argv: Optional[Sequence[str]]) -> argparse.Namespace:
    """The command line the scripts take, its paths checked before anything is read or spent."""
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--user", required=True, help="the id of the cook whose recipes these are")
    parser.add_argument("--only", help="run only the entry of this id")
    parser.add_argument("--out", required=True, type=Path, help="the markdown report to write, outside git")
    parser.add_argument("--recipes", type=Path, help="frozen recipe texts to use over the live ones, outside git")
    parser.add_argument("--yes", action="store_true", help="go ahead: this costs money")
    args = parser.parse_args(argv)
    _outside_git(args.out, "the report holds")
    if not args.out.resolve().parent.is_dir():
        raise SystemExit(f"The folder of {args.out} is not there.")
    if args.out.exists():
        raise SystemExit(f"{args.out} is there already; name another file to write.")
    if args.recipes is not None:
        _outside_git(args.recipes, "it holds")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per request would bury the results
    return args


def chosen(goldens: Sequence[Golden], only: Optional[str]) -> List[Golden]:
    selected = [golden for golden in goldens if only in (None, golden.id)]
    if not selected:
        raise SystemExit(f"This script has no entry {only}.")
    return selected


# ---------------------------------------------------------------------------
# The recipes
# ---------------------------------------------------------------------------

def _is_frozen_recipe(row: Any) -> bool:
    return isinstance(row, dict) and isinstance(row.get("id"), str) and all(key in row for key in FROZEN_TEXT)


def read_frozen(path: Optional[Path]) -> Dict[str, Row]:
    """The frozen recipes by id: the values of one JSON object, as in the variations' trial, or one JSON list, as a
    saved copy of a library is."""
    if path is None:
        return {}
    try:
        held = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # not quoted: a decoding error holds the file's text
        raise SystemExit(f"{path} cannot be read as JSON: {type(exc).__name__}") from None
    recipes = list(held.values()) if isinstance(held, dict) else held
    if not isinstance(recipes, list) or not recipes or not all(_is_frozen_recipe(row) for row in recipes):
        raise SystemExit(f"{path} must hold recipes, as one JSON list or as the values of one JSON object, each with "
                         f"id, {', '.join(FROZEN_TEXT)}.")
    return {row["id"]: row for row in recipes}


def frozen_over(row: Row, frozen: Mapping[str, Row]) -> Row:
    """The live row with the frozen text in its place, and what the file does not hold as it is now."""
    return row | {column: value for column, value in frozen.get(row["id"], {}).items() if column in row}


def read_recipes(sb: Any, user_id: str, short_ids: Sequence[str], ids: Collection[str], columns: str,
                 frozen: Mapping[str, Row]) -> Dict[str, Row]:
    """The cook's recipes by id, ``columns`` of them, with the frozen text over the live. ``columns`` holds
    ``id`` and ``short_version``; ``short_ids`` are those of ``ids`` that must still be the short recipe. Stops the
    run where one of them is not, or a recipe is missing."""
    try:
        rows = [row for some in chunked(sorted(ids), _IDS_PER_READ) for row in
                sb.table("recipes").select(columns).eq("user_id", user_id).in_("id", some).execute().data or []]
    except DATABASE_ERRORS as exc:
        raise SystemExit(f"The recipes could not be read: {error_name(exc)}") from None
    live = {row["id"]: row for row in rows}
    missing = sorted(set(ids) - set(live))
    if missing:
        raise SystemExit(f"Not recipes of {user_id}: {' '.join(missing)}")
    replaced = [id_ for id_ in short_ids if live[id_]["short_version"] and id_ not in frozen]
    if replaced:
        raise SystemExit(f"A full recipe stands in the place of these; give their text with --recipes: "
                         f"{' '.join(replaced)}")
    return {id_: frozen_over(row, frozen) for id_, row in live.items()}


def read_source(sb: Any, user_id: str, source_key: str, columns: str, frozen: Mapping[str, Row]) -> List[Row]:
    """Every recipe of one of the cook's sources that can be offered, with the frozen text over the live."""
    try:
        rows = paged(lambda: sb.table("recipes").select(columns).eq("user_id", user_id).eq("source_key", source_key))
    except DATABASE_ERRORS as exc:
        raise SystemExit(f"The recipes of a source could not be read: {error_name(exc)}") from None
    return [row for row in (frozen_over(r, frozen) for r in rows) if is_usable(row, "ingredient_lines")]
