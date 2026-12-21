"""
One-off: give every recipe already in the library its original (Cayenne spec D10, foreign-language recipes).

A recipe's original is its read-only source text. New imports get theirs from ``write_recipe``; this fills
the recipes that came before. For each recipe with no original it detects the language of the recipe's own
words (the local detector, no AI call), works out the kind, and calls the database function
``backfill_original``, which labels the recipe, writes the original from its current text, and queues no
regeneration.

    kind  body_rev = 0 and copied_from_recipe_id set   received
          body_rev = 0 otherwise                       found
          any other body_rev                           as_of_migration

A recipe whose body column is double-encoded (a string, not a list) is reported as a failure and not decoded:
repair such a row first (production had none on 2026-12-21).

``body_rev`` misses the title-case run, so a recipe whose title alone was cased can read ``found``: a mislabel the
spec accepts. A language the detector cannot decide is ``und``, and is passed on.

A dry run (the default) makes one pass and writes nothing; it prints the counts a live run would write. A live
run makes one request a recipe, so a library of thousands takes many minutes; it prints a counts-only line every
500 recipes filled. It repeats until a pass finds no recipe without an original. A request that fails for one
recipe is reported by id and does not stop the rest;
a pass that fills nothing stops the loop. It exits 0 only when the last pass found no recipe without an
original; otherwise it says how many are left and exits 1 (a live run), as a dry run does for a recipe it cannot read.
It prints no recipe title or text: it runs over every household's recipes.

    python scripts/backfill_originals.py            # dry run
    python scripts/backfill_originals.py --live

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY. Cayenne migration 20261221120000 must be live.
"""
from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

import httpx
from postgrest.exceptions import APIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.core.language import detect_language  # noqa: E402
from recipeparser.core.regen import raw_body_column  # noqa: E402
from scripts import original_text  # noqa: E402

PROGRESS_EVERY = 500
# Recipe bodies are read this many at a time. A live pass makes one request a recipe after reading its page, and
# kind and language come from the page, so a recipe edited in between is stored under a stale kind: the smaller
# the page, the shorter that window. (original_text.PAGE, 500, stays for the scripts that do not write per row.)
BODY_PAGE = 50
COLUMNS = "id,title,ingredient_lines,direction_steps,notes,description,body_rev,copied_from_recipe_id"


def kind_of(recipe: Dict[str, Any]) -> str:
    """``found`` or ``received`` for a recipe never edited (``body_rev`` 0), else ``as_of_migration``."""
    if recipe["body_rev"] != 0:
        return "as_of_migration"
    return "received" if recipe["copied_from_recipe_id"] else "found"


def language_of(recipe: Dict[str, Any]) -> str:
    """The detector's answer on the recipe's own words: title, lines, steps, and notes and description if any."""
    parts = [
        recipe["title"],
        *raw_body_column(recipe, "ingredient_lines"),
        *raw_body_column(recipe, "direction_steps"),
        recipe.get("notes"),
        recipe.get("description"),
    ]
    return detect_language("\n".join(p for p in parts if p))


class _Pass:
    """What one pass found and did. ``kinds`` and ``languages`` count the recipes filled (live) or to fill (dry)."""

    def __init__(self) -> None:
        self.found = 0
        self.failed = 0
        self.kinds: Counter = Counter()
        self.languages: Counter = Counter()

    @property
    def filled(self) -> int:
        return sum(self.kinds.values())


def _cause(exc: Exception) -> str:
    """The exception's class and its code or HTTP status: never its message, details or hint."""
    if isinstance(exc, APIError):
        return f"{type(exc).__name__} code {exc.code}"
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{type(exc).__name__}" + (f" status {status}" if status else "")


def _pass(sb: Any, *, live: bool, page: int) -> _Pass:
    have = {o["id"] for o in original_text.read_originals(sb, "id", page=page)}
    result = _Pass()
    for recipe in original_text.read_recipes(sb, COLUMNS, page=page):
        if recipe["id"] in have:
            continue
        result.found += 1
        kind = kind_of(recipe)
        try:
            language = language_of(recipe)
        except TypeError:
            # raw_body_column refuses a body column that is not a list (double-encoded jsonb), and its message
            # quotes the text, which this script never prints. Such a row must be repaired first.
            result.failed += 1
            print(f"  FAILED recipe {recipe['id']}: a body column is not a list")
            continue
        if live:
            try:
                filled = sb.rpc(
                    "backfill_original", {"p_id": recipe["id"], "p_language": language, "p_kind": kind}
                ).execute().data
            except (APIError, httpx.HTTPError) as exc:
                # One bad recipe must not abandon the library. An error can quote the row, so report only
                # its id, the class and the code or status.
                result.failed += 1
                print(f"  FAILED recipe {recipe['id']}: {_cause(exc)}")
                continue
            if filled is not True:
                continue                # gone, or already has one: nothing to fill
        result.kinds[kind] += 1
        result.languages[language] += 1
        if live and result.filled % PROGRESS_EVERY == 0:
            print(f"  ... {result.filled} filled so far: {_counts(result.kinds)}")
    return result


def _counts(counter: Counter) -> str:
    return ", ".join(f"{name}: {n}" for name, n in sorted(counter.items())) or "none"


def run(sb: Any, *, live: bool, page: int = BODY_PAGE) -> int:
    total_kinds: Counter = Counter()
    total_languages: Counter = Counter()
    failed_last = 0
    left = 0
    number = 0
    while True:
        number += 1
        result = _pass(sb, live=live, page=page)
        verb = "filled" if live else "would fill"
        print(f"pass {number}: {result.found} recipe(s) without an original; {verb} {_counts(result.kinds)}"
              + (f"; {result.failed} failed" if result.failed else ""))
        total_kinds.update(result.kinds)
        total_languages.update(result.languages)
        failed_last = result.failed
        left = result.found - result.filled
        if not live or result.found == 0 or result.filled == 0:
            break
    print(f"Total {'filled' if live else 'to fill'} by kind: {_counts(total_kinds)}")
    print(f"Total {'filled' if live else 'to fill'} by language: {_counts(total_languages)}")
    if not live:
        print("DRY RUN — nothing was written. Re-run with --live to apply.")
    if live and left:
        print(f"{left} recipe(s) still have no original: run again once the cause is fixed")
        return 1
    if failed_last:
        advice = "run again once the cause is fixed" if live else "a live run would fail too"
        print(f"{failed_last} recipe(s) failed: {advice}")
        return 1
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Give every existing recipe its original (D10).")
    ap.add_argument("--live", action="store_true", help="Actually write. Omit for a dry run.")
    args = ap.parse_args(argv)
    from supabase import create_client  # noqa: PLC0415
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    return run(sb, live=args.live)


if __name__ == "__main__":
    raise SystemExit(main())
