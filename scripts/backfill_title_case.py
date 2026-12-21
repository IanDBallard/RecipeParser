"""
One-off: store every existing recipe title in house title case (the title-case titles
ruling, 2026-10-03). New imports are title-cased by REFINE; this brings the rows already
in the library into line, with the same ``title_case`` so the two cannot drift.

The title is corrected on the recipe's ORIGINAL, planned from the original's title, through
the database function ``correct_recipe_text``, which also corrects the cook's copy when that
copy is unchanged and in the original's language (spec D5). The script never writes a recipe's
title itself.

DO NOT RUN WITH --live BEFORE PR D OF THE FOREIGN-LANGUAGE WORK (Cayenne's next migration).
Until then a title written to an unchanged recipe raises its body revision, and so queues an
AI regeneration of that recipe. The dry run is safe.

    # print what would change; writes nothing
    python scripts/backfill_title_case.py

    # for real
    python scripts/backfill_title_case.py --live

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import httpx
from postgrest.exceptions import APIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.utils import title_case  # noqa: E402
from scripts import original_text  # noqa: E402


def plan_titles(rows: List[Dict[str, Any]]) -> List[Tuple[str, str, str]]:
    """``(id, old title, new title)`` for every row whose title case differs."""
    plan = []
    for row in rows:
        old = row["title"]
        new = title_case(old)
        if new != old:
            plan.append((row["id"], old, new))
    return plan


def run(sb: Any, *, live: bool) -> int:
    rows = list(original_text.read_originals(sb, "id,title"))
    plan = plan_titles(rows)
    originals = {row["id"]: row for row in rows}
    outcomes, failed = original_text.Outcomes(), 0
    outcomes.skipped = len(original_text.without_original(sb, rows))
    for rid, old, new in plan:
        print(f"  {old!r} -> {new!r}")
        if not live:
            continue
        try:
            original_text.correct(sb, rid, originals[rid], {"title": new}, outcomes)
        except (APIError, httpx.HTTPError) as exc:
            # One bad row must not abandon the rest of the library. Report and carry on.
            failed += 1
            print(f"  FAILED to correct {rid} {old!r}: {exc}")
    print(f"{len(plan)} of {len(rows)} title(s) {'planned' if live else 'would change'}")
    print("\n".join(outcomes.lines(live=live)))
    if live:
        if failed:
            print(f"{failed} failed")
    else:
        print("DRY RUN — nothing was written. Re-run with --live to apply.")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Store every recipe title in house title case.")
    ap.add_argument("--live", action="store_true", help="Actually write. Omit for a dry run.")
    args = ap.parse_args()
    from supabase import create_client  # noqa: PLC0415
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"])
    return run(sb, live=args.live)


if __name__ == "__main__":
    raise SystemExit(main())
