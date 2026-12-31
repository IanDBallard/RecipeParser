"""
One-off: give a stored step back the words it lost to "all", "rest" or "none" (Cayenne F-1163).

An import could write a token's use where its words belong, ``{{ing_01|all}}`` for ``{{ing_01|flour|all}}``, so
that a step reads "Combine all, all and all". New imports are put right by
``core.lost_words.restore_lost_words``; this runs the same function over every stored recipe's
``tokenized_directions``, with the row's own ``direction_steps`` as the source. No Gemini call. A bare word that
the source has there too ("the rest of the water") stays, and so does a step that cannot be lined up with it.

Only ``tokenized_directions`` is written, and only where it changes. No revision moves, so nothing is
regenerated or embedded again; the database's own trigger moves ``updated_at``, and PowerSync sends the
changed row to the app. Each write is guarded on the ``body_rev`` and ``derived_rev`` that were read, so a
cook's edit mid-run wins; a row that moved is read again and planned afresh. A stale row
(``derived_rev < body_rev``) is left alone and counted: its steps are newer than its tokens, and its
regeneration applies the same rule.

    # dry run (the default): prints counts, never a recipe's words; writes nothing
    python scripts/backfill_lost_words.py

    # for real; --record keeps every row's old tokenized_directions
    python scripts/backfill_lost_words.py --live --record before.csv

    # undo, from that record (without --live, a dry run)
    python scripts/backfill_lost_words.py --restore before.csv --live

Every library is read. Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY. Exit status 1 when a row is
malformed, kept moving or was deleted meanwhile.
"""
from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.core.fat_tokens import TOKEN_RE  # noqa: E402
from recipeparser.core.lost_words import holds_its_use, restore_lost_words  # noqa: E402
from recipeparser.models import StructuredIngredient, TokenizedDirection  # noqa: E402
from scripts.backfill_direction_headings import (  # noqa: E402
    MAX_ATTEMPTS,
    RECORD_HEADER,
    _creds,
    _read_rows,
    _restore,
    open_record,
    record_line,
    write_row,
)

COLUMNS = "id,title,direction_steps,tokenized_directions,structured_ingredients,body_rev,derived_rev"


@dataclass
class RowPlan:
    status: str  # change | unchanged | stale | malformed
    entries: List[Dict[str, Any]] = field(default_factory=list)
    restored: List[Tuple[str, str]] = field(default_factory=list)  # what a step said, and the words now there
    changed: int = 0  # steps that change
    kept: int = 0  # steps that stay because the source has the bare word there
    left: int = 0  # steps that stay because they cannot be lined up with the source


def _holding(directions: List[TokenizedDirection]) -> int:
    return sum(any(holds_its_use(m) for m in TOKEN_RE.finditer(d.text)) for d in directions)


def plan_row(row: Dict[str, Any]) -> RowPlan:
    """What one row would become, writing nothing."""
    raw, steps, lines = (row.get(c) for c in ("tokenized_directions", "direction_steps", "structured_ingredients"))
    if not (isinstance(raw, list) and isinstance(lines, list) and isinstance(steps, list)
            and all(isinstance(s, str) for s in steps)):
        return RowPlan("malformed")
    try:
        directions = [TokenizedDirection.model_validate(e) for e in raw]
        ingredients = [StructuredIngredient.model_validate(e) for e in lines]
    except ValidationError:
        return RowPlan("malformed")
    out, restored, left = restore_lost_words(directions, steps, ingredients)
    plan = RowPlan(
        "unchanged",
        [{**e, "text": d.text} for e, d in zip(raw, out)],  # only the text, so any other key stays
        restored,
        changed=sum(a.text != b.text for a, b in zip(directions, out)),
        kept=_holding(out) - left,
        left=left,
    )
    if plan.changed:
        plan.status = "stale" if (row.get("derived_rev") or 0) < (row.get("body_rev") or 0) else "change"
    return plan


def _reread_row(sb: Any, row_id: str) -> Optional[Dict[str, Any]]:
    data = sb.table("recipes").select(COLUMNS).eq("id", row_id).execute().data or []
    return data[0] if data else None


def write_planned(sb: Any, row: Dict[str, Any], record: Callable[[Dict[str, Any]], None],
                  reread: Callable[[Any, str], Optional[Dict[str, Any]]] = _reread_row) -> str:
    """Plan and write one row; when it moved, read it again and plan afresh. Returns the outcome.

    The old value is recorded before the write, so a run that is stopped in between has lost nothing: the record
    of a row that was not written restores what the row still holds, or is refused by the restore's own guard.
    """
    for _ in range(MAX_ATTEMPTS):
        plan = plan_row(row)
        if plan.status != "change":
            return plan.status
        record(row)
        if write_row(sb, row, plan.entries):
            return "written"
        fresh = reread(sb, row["id"])
        if fresh is None:
            return "gone"
        row = fresh
    return "moved"


def report(plans: List[RowPlan]) -> str:
    """Counts only: other households' recipes are private."""
    changing = [p for p in plans if p.status == "change"]
    restored = [there for p in changing for _, there in p.restored]
    return "\n".join([
        f"{len(plans)} recipes read; {sum(bool(p.changed or p.kept or p.left) for p in plans)} hold a bare all, rest "
        "or none",
        f"{len(changing)} to change, {sum(p.changed for p in changing)} steps: the source's words come back in "
        f"{sum(map(bool, restored))} places, and it has none in {restored.count('')}",
        f"{sum(p.kept for p in plans)} steps in {sum(p.kept > 0 for p in plans)} recipes stay: the source has the word",
        f"{sum(p.left for p in plans)} steps in {sum(p.left > 0 for p in plans)} recipes stay: "
        "they do not line up with the source",
        f"{sum(p.status == 'stale' for p in plans)} stale recipes left to their regeneration",
    ])


def main() -> int:
    ap = argparse.ArgumentParser(description='Give a stored step back the words it lost to "all", "rest" or "none".')
    ap.add_argument("--live", action="store_true", help="Actually write. Omit for a dry run.")
    ap.add_argument("--record", type=Path, help="New CSV of each row's id, title, revs and old tokenized_directions.")
    ap.add_argument("--restore", type=Path, help="Write this record's tokenized_directions back; nothing else.")
    args = ap.parse_args()
    if args.record and (args.restore or not args.live):
        raise SystemExit("--record only goes with --live, and not with --restore.")
    if args.live and not args.restore and not args.record:
        raise SystemExit("--live needs --record: the record is the only way back.")

    from supabase import create_client  # noqa: PLC0415
    sb = create_client(*_creds())
    if args.restore:
        return _restore(sb, args.restore, args.live)

    rows = _read_rows(sb, COLUMNS)
    plans = [plan_row(r) for r in rows]
    malformed = [r["id"] for r, p in zip(rows, plans) if p.status == "malformed"]
    for row_id in malformed:
        print(f"MALFORMED {row_id}")
    print(report(plans))
    if not args.live:
        print("DRY RUN - nothing was written. Re-run with --live --record <file> to apply.")
        return 1 if malformed else 0

    outcomes: Counter[str] = Counter()
    with open_record(args.record) as fh:
        writer = csv.writer(fh)
        writer.writerow(RECORD_HEADER)

        def record(row: Dict[str, Any]) -> None:
            writer.writerow(record_line(row))
            fh.flush()

        for row, plan in zip(rows, plans):
            if plan.status != "change":
                continue
            outcome = write_planned(sb, row, record)
            outcomes[outcome] += 1
            if outcome != "written":
                print(f"{outcome}, not written: {row['id']}")
    print("Done: " + (", ".join(f"{k} {n}" for k, n in sorted(outcomes.items())) or "nothing to write"))
    return 1 if malformed or outcomes["moved"] or outcomes["gone"] or outcomes["malformed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
