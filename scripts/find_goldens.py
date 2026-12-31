"""
On demand: ask about the 20 known recipes as the variation finder does, and check that each of the 11 variations is
found with the right original (Cayenne's recipe variations design, sections 7 and 10).

It asks the finder's own questions (recipeparser/core/variations.py: ``judge``, ``candidates``, ``pick``) in tens,
each request once, as after an import. It is NOT a test: it calls Google's Decisions API, about 30 requests. Run it
on the owner's yes, before a release and whenever a question, an option or the choice of candidates changes.

    python scripts/find_goldens.py --user <uuid> --recipes FROZEN.json --out REPORT.md --yes

The exit code is 0 when every variation asked about is found with the right original, and 1 when one is not. The
other nine recipes only use another one, or neither. A yes on one of them is reported and fails nothing: the trial
gave three, and a cook answers No. Without --yes it says what it would do and exits 2.

--recipes is a JSON file of frozen texts, used over the live recipes by id, the ones offered as originals among
them. A variation is one no more once its full recipe is saved, and the run then stops and asks for its text. What
the file does not hold is read live. It and the report, which has titles, must stand outside every git checkout.
What is logged is ids and counts.

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (it only reads) and GOOGLE_API_KEY. WARNING: importing
recipeparser loads the repository's .env file, so they may be satisfied without you having set them.
"""
from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters.error_log import error_name as database_error_name  # noqa: E402
from recipeparser.adapters.suggestion_finder import to_ask  # noqa: E402
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, MODEL_ERRORS, is_usable  # noqa: E402
from recipeparser.config import VARIATIONS_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE, candidates, judge, pick  # noqa: E402
from recipeparser.decisions import DecisionsClient, error_name  # noqa: E402
from scripts.category_links import paged, supabase_client  # noqa: E402
from scripts.variation_goldens import (  # noqa: E402
    Golden,
    Row,
    arguments,
    chosen,
    frozen_over,
    load_goldens,
    read_frozen,
    read_recipes,
)

log = logging.getLogger("find-goldens")

_COLUMNS = (
    "id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id,short_version"
)


@dataclass
class Found:
    """What the finder made of one recipe."""

    golden: Golden
    title: str
    judged: Optional[bool] = None  # None: it could not be asked
    chance: float = 0.0
    original_id: Optional[str] = None
    original_title: str = ""
    original_chance: float = 0.0
    error: Optional[str] = None

    @property
    def right(self) -> bool:
        return self.golden.original_id is not None and self.original_id == self.golden.original_id

    def outcome(self) -> str:
        """In words that quote no recipe."""
        if self.error is not None:
            return f"not asked to the end ({self.error})"
        if not self.judged:
            return f"not judged a variation ({self.chance:.2f})"
        if self.original_id is None:
            return f"judged a variation ({self.chance:.2f}), no original found"
        which = ""
        if self.golden.original_id is not None:
            which = "the right original, " if self.right else "the wrong original, "
        return f"judged a variation ({self.chance:.2f}) of {which}{self.original_id} ({self.original_chance:.2f})"


def _same_source(sb: Any, user_id: str, source_key: str, frozen: Mapping[str, Row]) -> List[Row]:
    """Every recipe of the source that can be offered as an original."""
    try:
        rows = paged(lambda: sb.table("recipes").select(_COLUMNS).eq("user_id", user_id).eq("source_key", source_key))
    except DATABASE_ERRORS as exc:
        raise SystemExit(f"The recipes of a source could not be read: {database_error_name(exc)}") from None
    return [row for row in (frozen_over(r, frozen) for r in rows) if is_usable(row, "ingredient_lines")]


def _ask_ten(client: Any, ten: Sequence[Found], rows: Mapping[str, Row], by_source: Mapping[str, List[Row]]) -> None:
    recipes = [rows[found.golden.recipe_id] for found in ten]
    try:
        answers = judge(client, recipes, timeout=VARIATIONS_TIMEOUT_SECS)
    except MODEL_ERRORS as exc:
        for found in ten:
            found.error = error_name(exc)
        return
    for found, recipe, (found.judged, found.chance) in zip(ten, recipes, answers):
        if not found.judged:
            continue
        same_source = by_source[recipe["source_key"]]
        offered = {r["id"]: r for r in candidates(recipe, same_source)}
        try:
            found.original_id, found.original_chance = pick(
                client, recipe, list(offered.values()), same_source, timeout=VARIATIONS_TIMEOUT_SECS)
        except MODEL_ERRORS as exc:
            found.error = error_name(exc)
            continue
        if found.original_id is not None:
            found.original_title = offered[found.original_id]["title"]


def _summary(results: Sequence[Found]) -> str:
    known = [f for f in results if f.golden.original_id is not None]
    others = [f for f in results if f.golden.original_id is None]
    return (f"{sum(f.right for f in known)} of {len(known)} variations found with the right original; "
            f"{sum(bool(f.judged) for f in others)} of {len(others)} others judged a variation; "
            f"{sum(f.error is not None for f in results)} not asked to the end")


def render_report(results: Sequence[Found]) -> str:
    out = ["# Variation finder goldens", "", _summary(results), ""]
    for f in results:
        mark = "" if f.golden.original_id is None else "passed: " if f.right else "FAILED: "
        named = f", {f.original_title}" if f.original_title else ""
        out.append(f"- {f.golden.id}, {f.title}: {mark}{f.outcome()}{named}")
    return "\n".join(out) + "\n"


def model_client() -> Any:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set.")
    return DecisionsClient(key)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = arguments(__doc__, argv)
    goldens = chosen(load_goldens(), args.only)
    frozen = read_frozen(args.recipes)
    if not args.yes:
        print(f"Would ask about {len(goldens)} recipes of {args.user}, with {len(frozen)} frozen texts, and write "
              f"{args.out}. Nothing was read or asked. Pass --yes to go ahead: it costs a little.", file=sys.stderr)
        return 2

    sb, client = supabase_client(), model_client()
    rows = read_recipes(sb, args.user, goldens, {g.recipe_id for g in goldens}, _COLUMNS, frozen)
    unasked = [id_ for id_, row in rows.items() if not to_ask(row)]
    if unasked:
        raise SystemExit(f"The finder does not ask about these (no source or ingredients, or received from another "
                         f"cook): {' '.join(unasked)}")
    by_source: Dict[str, List[Row]] = {
        key: _same_source(sb, args.user, key, frozen) for key in sorted({row["source_key"] for row in rows.values()})}

    results = [Found(golden, rows[golden.recipe_id]["title"]) for golden in goldens]
    for ten in chunked(results, VARIATIONS_BATCH_SIZE):
        _ask_ten(client, ten, rows, by_source)
    for found in results:
        log.info("%s: %s", found.golden.id, found.outcome())
    args.out.write_text(render_report(results), encoding="utf-8")
    log.info("Wrote %s: %s", args.out, _summary(results))
    return 0 if all(f.right for f in results if f.golden.original_id is not None) else 1


if __name__ == "__main__":
    raise SystemExit(main())
