"""
One-off: parse prep_time / cook_time text into the structured duration columns
(spec 7.2).  Servings text was never stored, so servings_min/max are seeded
from base_servings.  `base_servings` itself is never changed — it is numeric and
user-owned, and it is written back exactly as it was read.  Rows whose text
landed entirely in a note are printed for a manual look.

Known, left as it was: for a recipe the cook has changed, the notes are corrected on the original
only, but the minute columns on ``recipes`` are still overwritten from the original's times.

The notes (prep_note, cook_note) are recipe text, so they are planned from the recipe's
ORIGINAL (its prep_time and cook_time as found) and written to the original through the
database function ``correct_recipe_text``, which also corrects the cook's copy when it is
unchanged and in the original's language (spec D5). The numeric columns (minutes, servings,
base_servings) stay on ``recipes``. ``servings_note`` is never sent: it is derived from the
numeric base_servings, which carries no note, so it could only erase one.

Mirrors the CLI shape of `scripts/backfill_paprika_metadata.py` (on master): a dry
run is the default and writing is an explicit opt-in, so a mistyped invocation
costs nothing.

    # dry run -- prints what it would do and writes nothing
    python scripts/backfill_durations.py

    # for real
    python scripts/backfill_durations.py --live

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from postgrest.exceptions import APIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.core.durations import duration_columns  # noqa: E402
from scripts import original_text  # noqa: E402

PAGE = 500
#: The text this script corrects on the original; every other column of its plan goes to `recipes`.
TEXT = ("prep_note", "cook_note")
#: Derived from base_servings alone, which holds no text: never written (see the docstring).
NEVER_WRITTEN = ("servings_note",)


def _servings_text(base: Any) -> Optional[str]:
    """Servings text for the parser from a numeric base_servings, without truncating."""
    if base is None:
        return None
    value = float(base)
    return str(int(value)) if value.is_integer() else str(value)


def plan_backfill(rows: List[Dict[str, Any]]) -> List[Tuple[str, Dict[str, Any], bool]]:
    plan = []
    for row in rows:
        base = row.get("base_servings")
        # recipes.base_servings is numeric, so int(base) turns 4.5 into 4 — and
        # duration_columns puts its result into cols["base_servings"], which the
        # UPDATE writes. A --live run would silently rewrite every fractional
        # base_servings in the library. Derive the servings text from the true
        # value and hand back the original untouched: this backfill seeds the
        # structured servings columns and never changes base_servings.
        servings_text = _servings_text(base)
        cols = duration_columns(row.get("prep_time"), row.get("cook_time"), servings_text, None)
        cols["base_servings"] = base
        note_only = any(
            cols[f"{k}_note"] and cols[f"{k}_min_minutes"] is None and row.get(f"{k}_time")
            for k in ("prep", "cook")
        )
        plan.append((row["id"], cols, note_only))
    return plan


def _rows(sb: Any) -> List[Dict[str, Any]]:
    """Each original's times as found, with its recipe's numeric base_servings."""
    originals = list(original_text.read_originals(sb, "id,title,prep_time,cook_time,prep_note,cook_note"))
    base: Dict[str, Any] = {}
    for start in range(0, len(originals), 100):
        ids = [o["id"] for o in originals[start:start + 100]]
        for r in sb.table("recipes").select("id,base_servings").in_("id", ids).execute().data or []:
            base[r["id"]] = r["base_servings"]
    missing = [o["id"] for o in originals if o["id"] not in base]
    if missing:
        raise RuntimeError(f"originals with no recipe row: {missing[:3]}")
    return [{**o, "base_servings": base[o["id"]]} for o in originals]


def run(sb: Any, *, live: bool, verbose: bool) -> int:
    rows = _rows(sb)
    originals = {r["id"]: r for r in rows}
    updated, failed, flagged = 0, 0, []
    outcomes = original_text.Outcomes()
    outcomes.skipped = len(original_text.without_original(sb, rows))
    for rid, cols, note_only in plan_backfill(rows):
        title = originals[rid].get("title")
        if note_only:
            flagged.append((rid, title, cols.get("prep_note"), cols.get("cook_note")))
        if verbose:
            print(f"  {rid}  {title!r}  {cols}")
        if live:
            try:
                original_text.correct(sb, rid, originals[rid], {k: cols[k] for k in TEXT}, outcomes)
                numeric = {k: v for k, v in cols.items() if k not in TEXT and k not in NEVER_WRITTEN}
                sb.table("recipes").update(numeric).eq("id", rid).execute()
            except (APIError, httpx.HTTPError) as exc:
                # One bad row must not abandon the rest of the library. Report and carry on.
                # (An unexpected answer from the function is a ValueError and stops the run.)
                failed += 1
                print(f"  FAILED to update {rid} {title!r}: {exc}")
                continue
        updated += 1

    # Printed on a dry run and a live run alike, so the two are comparable.
    print(
        f"{'updated' if live else 'would update'} {updated} recipe(s)"
        + (f", {failed} failed" if failed else "")
    )
    print("\n".join(outcomes.lines(live=live)))
    if not live:
        print("DRY RUN — nothing was written. Re-run with --live to apply.")
    if flagged:
        print(f"{len(flagged)} row(s) with note-only durations — eyeball these:")
        for rid, title, p, c in flagged:
            print(f"  {rid}  {title!r}  prep_note={p!r}  cook_note={c!r}")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Backfill the structured duration and servings columns.")
    ap.add_argument("--live", action="store_true", help="Actually write. Omit for a dry run.")
    ap.add_argument("--verbose", action="store_true", help="List every row that would change.")
    args = ap.parse_args()
    from supabase import create_client  # noqa: PLC0415
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    return run(sb, live=args.live, verbose=args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
