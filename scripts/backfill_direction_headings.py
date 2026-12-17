"""
One-off: give every stored direction entry its `kind` (Cayenne's direction headings design,
docs/superpowers/specs/2026-12-17-direction-headings-design.md, D9 and D10; RecipeParser 9.11.0).

Rows imported before `kind` existed hold a section heading as a bold line, "**For the dough**", beside
the steps. This marks every entry of `tokenized_directions` by the rules in recipeparser.core.headings:
a line that is one bold span and an optional colon becomes a `heading`, its text the D2 words (emphasis
and trailing colon removed, Fat Tokens stripped); every other entry becomes a `step`, its text
unchanged. A plain short line ending in a colon ("For the sauce:", under 40 characters, no `*`) is
listed in the review file with its recipe and neighbours and stays a step unless the owner ticks it.
No Gemini call; no step number changes.

D10, what this must not trigger: only `tokenized_directions` is written. No other column, no
`body_rev` or `derived_rev` bump (so no row is marked stale and none is regenerated), no re-embed
(the embed worker reads the raw `direction_steps`). Stale rows are included, unlike the earlier
`tokenized_directions` backfills: a stale row that has used its three regeneration attempts is never
claimed again, so skipping it would leave it unmarked for good, the constraint migration would fail
and the client would show it as updating forever. Marking changes no revision, so a stale row stays
stale. Each write is guarded on the `body_rev` and `derived_rev` that were read, so a cook's edit mid-run
wins; a row that moved is read again and planned afresh, since a regeneration that landed in between
wrote marked entries. A row whose entries all carry `kind` is skipped, and a row whose plan changes
nothing is never written.

    # dry run: reads every library, writes the review file, changes nothing
    python scripts/backfill_direction_headings.py --review directions-review.md

    # after the owner has ticked the file; without --live this is a dry run
    python scripts/backfill_direction_headings.py --apply directions-review.md --live --record before.csv

    # undo, from that record
    python scripts/backfill_direction_headings.py --restore before.csv --live

    # check: every entry of every row carries a kind
    python scripts/backfill_direction_headings.py --verify

Every library is read (a shared recipe is a row of its own). Requires SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.core.fat_tokens import strip_fat_tokens  # noqa: E402
from recipeparser.core.headings import heading_name, is_bold_heading  # noqa: E402

PAGE = 500
COLUMNS = "id,title,tokenized_directions,body_rev,derived_rev"
KINDS = ("step", "heading")
MAX_ATTEMPTS = 3
_TICK = re.compile(r"^- \[(?P<tick>[ xX])\] `(?P<key>[^`]+)`")
_RECIPE = re.compile(r"^### .* <!-- id:(?P<id>[^ ]+) -->$")


@dataclass
class Proposal:
    key: str
    index: int
    text: str
    before: str = ""
    after: str = ""


@dataclass
class RowPlan:
    id: str
    title: str
    status: str  # ok | marked | malformed
    entries: List[Dict[str, Any]] = field(default_factory=list)
    proposals: List[Proposal] = field(default_factory=list)


def _words(text: str) -> str:
    return heading_name(strip_fat_tokens(text))


def _is_plain_colon_line(text: str) -> bool:
    line = text.strip()
    return len(line) < 40 and "*" not in line and line.endswith(":") and bool(_words(line).strip(": "))


def _one_line(text: Any) -> str:
    """Collapse every whitespace run so no text can start a line of its own in the review."""
    return " ".join(str(text).split())


def plan_row(row: Dict[str, Any]) -> RowPlan:
    """What one row would be marked as, writing nothing."""
    plan = RowPlan(id=row["id"], title=str(row.get("title") or ""), status="ok")
    raw = row.get("tokenized_directions")
    if (not isinstance(raw, list)
            or any(not isinstance(e, dict) or not isinstance(e.get("text"), str) or not isinstance(e.get("step"), int)
                   or ("kind" in e and e["kind"] not in KINDS) for e in raw)):
        plan.status = "malformed"
        return plan
    if all("kind" in e for e in raw):
        plan.status = "marked"  # includes []: nothing to write
        plan.entries = [dict(e) for e in raw]
        return plan
    for i, e in enumerate(raw):
        if "kind" in e:
            plan.entries.append(dict(e))
        elif is_bold_heading(e["text"]):
            plan.entries.append({**e, "text": _words(e["text"]), "kind": "heading"})
        else:
            plan.entries.append({**e, "kind": "step"})
            if _is_plain_colon_line(e["text"]):
                plan.proposals.append(Proposal(
                    key=f"step:{i}", index=i, text=e["text"],
                    before=raw[i - 1]["text"] if i > 0 else "",
                    after=raw[i + 1]["text"] if i + 1 < len(raw) else ""))
    return plan


def apply_decisions(plan: RowPlan, accepted: Set[str]) -> List[Dict[str, Any]]:
    """The row's entries with each ticked plain colon line made a heading with its D2 words."""
    ticked = {p.index for p in plan.proposals if p.key in accepted}
    return [({**e, "text": _words(e["text"]), "kind": "heading"} if i in ticked else dict(e))
            for i, e in enumerate(plan.entries)]


def render_review(plans: List[RowPlan]) -> str:
    out = ["# Direction headings backfill - review", "",
           "Each line below is a short plain line ending in a colon. It stays a step unless ticked;",
           "tick it to make it a heading (shown as the words after `becomes`). Bold lines are already headings.", ""]
    for plan in plans:
        if not plan.proposals:
            continue
        out.append(f"### {_one_line(plan.title)} <!-- id:{plan.id} -->")
        for p in plan.proposals:
            out.append(f"- [ ] `{p.key}` {_one_line(p.text)} becomes {_one_line(_words(p.text))}")
            out.append(f"  - before: {_one_line(p.before) or '(first line)'}")
            out.append(f"  - after: {_one_line(p.after) or '(last line)'}")
        out.append("")
    return "\n".join(out)


def parse_review(text: str) -> Dict[str, Set[str]]:
    accepted: Dict[str, Set[str]] = {}
    current: Optional[str] = None
    for line in text.splitlines():
        if m := _RECIPE.match(line):
            current = m.group("id")
            accepted.setdefault(current, set())
        elif (m := _TICK.match(line)) and current and m.group("tick") in "xX":
            accepted[current].add(m.group("key"))
    return {k: v for k, v in accepted.items() if v}


def write_row(sb: Any, row: Dict[str, Any], directions: List[Dict[str, Any]]) -> bool:
    """Write the directions only if the row is still the revision that was read. False when it moved."""
    response = (
        sb.table("recipes")
        .update({"tokenized_directions": directions})
        .eq("id", row["id"])
        .eq("body_rev", row.get("body_rev") or 0)
        .eq("derived_rev", row.get("derived_rev") or 0)
        .execute()
    )
    return bool(response.data)


def _reread_row(sb: Any, row_id: str) -> Optional[Dict[str, Any]]:
    data = sb.table("recipes").select(COLUMNS).eq("id", row_id).execute().data or []
    return data[0] if data else None


def write_planned(sb: Any, row: Dict[str, Any], accepted: Set[str],
                  reread: Callable[[Any, str], Optional[Dict[str, Any]]] = _reread_row,
                  on_before: Optional[Callable[[Dict[str, Any]], None]] = None) -> str:
    """Plan and write one row; when it moved, read it again and plan afresh. Returns the outcome."""
    for _ in range(MAX_ATTEMPTS):
        plan = plan_row(row)
        if plan.status != "ok":
            return plan.status
        directions = apply_decisions(plan, accepted)
        if directions == row["tokenized_directions"]:
            return "unchanged"
        if on_before:
            on_before(row)
        if write_row(sb, row, directions):
            return "written"
        fresh = reread(sb, row["id"])
        if fresh is None:
            return "gone"
        row = fresh
    return "moved"


def verify(rows: List[Dict[str, Any]]) -> List[str]:
    """Ids of rows holding an unmarked entry (or a column that is not a list)."""
    return [r["id"] for r in rows
            if not isinstance(r.get("tokenized_directions"), list)
            or any(not isinstance(e, dict) or e.get("kind") not in KINDS for e in r["tokenized_directions"])]


def _creds() -> Tuple[str, str]:
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set.")
    return url, key


def _read_rows(sb: Any, columns: str = COLUMNS) -> List[Dict[str, Any]]:
    """Every row of every library, stale or not (D10)."""
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = sb.table("recipes").select(columns).order("id").range(offset, offset + PAGE - 1).execute().data or []
        if not page:
            return rows
        rows.extend(page)
        offset += PAGE


def _restore(sb: Any, path: Path, live: bool) -> int:
    restored = 0
    with path.open(newline="", encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            if live:
                sb.table("recipes").update({"tokenized_directions": json.loads(rec["tokenized_directions"])}) \
                    .eq("id", rec["id"]).execute()
            restored += 1
    print(f"{'restored' if live else 'would restore'} {restored} recipe(s) from {path}")
    if not live:
        print("DRY RUN - nothing was written. Re-run with --live to apply.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Give every direction entry its kind (direction headings).")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--review", type=Path, help="Dry run: write the review file here; change nothing.")
    mode.add_argument("--apply", type=Path, help="Apply the ticks in this reviewed file.")
    mode.add_argument("--verify", action="store_true", help="List rows with an entry lacking kind.")
    mode.add_argument("--restore", type=Path, help="Write this record's tokenized_directions back; nothing else.")
    ap.add_argument("--live", action="store_true", help="With --apply or --restore: actually write. Omit for a dry run.")
    ap.add_argument("--record", type=Path, help="CSV of each rewritten row's id, title and old tokenized_directions.")
    args = ap.parse_args()
    if args.live and args.apply and not args.record:
        raise SystemExit("--live needs --record: the record is the only way back.")

    from supabase import create_client  # noqa: PLC0415
    sb = create_client(*_creds())

    if args.restore:
        return _restore(sb, args.restore, args.live)
    if args.verify:
        bad = verify(_read_rows(sb, "id,tokenized_directions"))
        print(f"{len(bad)} row(s) with an entry lacking kind" + (f": {', '.join(bad[:20])}" if bad else ""))
        return 1 if bad else 0

    rows = _read_rows(sb)
    plans = [plan_row(r) for r in rows]
    malformed = [p.id for p in plans if p.status == "malformed"]
    if args.review:
        args.review.write_text(render_review(plans), encoding="utf-8")
        print(f"{len(rows)} rows; {sum(len(p.proposals) for p in plans)} lines to review; "
              f"{len(malformed)} malformed; review at {args.review}")
        return 0

    accepted = parse_review(args.apply.read_text(encoding="utf-8"))
    counts: Dict[str, int] = {}
    fh = writer = None
    if args.live:
        fh = args.record.open("w", newline="", encoding="utf-8")
        writer = csv.writer(fh)
        writer.writerow(["id", "title", "tokenized_directions"])
        fh.flush()

    def record(r: Dict[str, Any]) -> None:
        # The record line is written, and flushed, before the row: the record is the way back.
        assert writer is not None and fh is not None
        writer.writerow([r["id"], r.get("title") or "", json.dumps(r["tokenized_directions"])])
        fh.flush()

    for row, plan in zip(rows, plans):
        if plan.status != "ok":
            outcome = plan.status
        elif apply_decisions(plan, accepted.get(plan.id, set())) == row["tokenized_directions"]:
            outcome = "unchanged"
        elif not args.live:
            outcome = "would-write"
        else:
            outcome = write_planned(sb, row, accepted.get(plan.id, set()), on_before=record)
            if outcome == "moved":
                print(f"moved repeatedly, not written: {plan.id} {plan.title}")
        counts[outcome] = counts.get(outcome, 0) + 1
    if fh:
        fh.close()
    print(f"{len(rows)} rows read: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    if not args.live:
        print("DRY RUN - nothing was written. Re-run with --live --record <file> to apply.")
    return 1 if counts.get("moved") or counts.get("gone") else 0


if __name__ == "__main__":
    raise SystemExit(main())
