"""
scripts/find_variations.py -- find which recipes already in the libraries are variations of another, and
suggest it to their cooks (Cayenne design 2026-12-28, section 7).

    python scripts/find_variations.py --all-users plan --out PLAN.csv
    python scripts/find_variations.py --all-users apply --plan PLAN.csv --results RESULTS.jsonl --new
    python scripts/find_variations.py --all-users undo --results RESULTS.jsonl --out UNDO.jsonl --new

``--user-id U`` in place of ``--all-users`` takes one account.

``plan`` asks the Decisions API the questions the finder asks after an import, about every recipe that
has no ``recipe_variations`` row, and writes no data. Like the finder it leaves out recipes with no
source, no ingredients, or received from another cook. Its file holds only variations whose original was
found. ``apply`` writes exactly that file and asks nothing. All read SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY; ``plan`` also GOOGLE_API_KEY, and it does not replace a file that is already
there. The exit code is 1 when anything failed. The plan is written after every account; while another program
has it open the run goes on, and at the end ``PLAN.csv.part`` holds the whole plan if it is still open.

Like the finder, ``plan`` asks nothing about an account for which AI is off: while AI is paused only exempt
accounts are asked about. The switch is read again before each account. The accounts left out are counted, and
are not failures; run ``plan`` again once AI is back on. An account whose switch or allowance cannot be read is
not asked about either, and is a failure. ``apply`` and ``undo`` ask no model and do not look at the switch.

It can be run again at any time, with a new plan. A recipe judged not a variation leaves no row and is
asked about again next time, and so is a variation whose original was not found.

A suggestion never replaces an answer. ``apply`` reads each recipe again just before writing, since its
cook may be using the app, and inserts only where there is still no row. ``apply`` and ``undo`` may be
killed at any point: run the same command again without ``--new`` to finish. Each recipe's state is on
disk, in the results file, before the write it announces. ``--new`` starts a results or undo file, so that
a mistyped name is refused and not taken for a first run. The first line of each says whose it is: ``apply``
refuses an undo's file, and ``undo`` an apply's as its own.

``undo`` deletes only what that apply added and nobody has answered: the delete itself names the original
and the state ``suggested``, so an answer that arrives at that moment stands. It first adds one line to
the results file, naming its own file: an apply that has been undone does not resume, and it is undone
with that one file only.

Titles go only into the plan's CSV, which must stand outside every git checkout: most recipes belong to other
households, so what is logged is ids, counts and error names.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters.suggestion_finder import to_ask  # noqa: E402
from recipeparser.adapters.suggestion_run import MODEL_ERRORS, is_usable  # noqa: E402
from recipeparser.adapters.variation_finder import insert_suggestion  # noqa: E402
from recipeparser.config import VARIATIONS_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.variations import candidates, judge, pick  # noqa: E402
from recipeparser.decisions import error_name  # noqa: E402
from scripts.category_links import paged  # noqa: E402
from scripts.suggestion_pass import (  # noqa: E402
    FAILED,
    Found,
    Kind,
    Library,
    Recipe,
    in_two_tries,
    judge_ten,
    list_failed,
    read_recipes,
    run,
)
from scripts.suggestion_rules import Answer, Live  # noqa: E402
from scripts.variation_plan import (  # noqa: E402
    PLAN_COLUMNS,
    PlanLine,
    Record,
    dump_record,
    parse_record,
    read_plan,
)

# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def _read_library(sb: Any, user_id: str) -> Library:
    """One account's recipes, and the ids of those that have an answer or a suggestion already."""
    recipes = read_recipes(sb, user_id)
    rows = paged(lambda: sb.table("recipe_variations").select("id,recipe_id").eq("user_id", user_id))
    return Library(recipes, {row["recipe_id"] for row in rows})


def _passed_over(library: Library, recipe: Recipe) -> Optional[str]:
    if recipe["id"] in library.taken:
        return "answered"  # not among the words that are logged
    if not is_usable(recipe, "ingredient_lines", "direction_steps"):
        return FAILED
    return None if to_ask(recipe) else "left out"


def _ask_ten(client: Any, ten: Sequence[Recipe], library: Library) -> Found[PlanLine]:
    """Judge ten recipes in one request, then ask of which recipe each variation is one."""
    answers = judge_ten(ten, lambda recipes: judge(client, recipes, timeout=VARIATIONS_TIMEOUT_SECS), "not judged")
    variations = [r for r in ten if r["id"] in answers and answers[r["id"]][0]]
    lines: List[PlanLine] = []
    without, failed = 0, len(ten) - len(answers)
    for recipe in variations:
        same_source = library.by_source[recipe["source_key"]]
        offered = {r["id"]: r for r in candidates(recipe, same_source)}
        try:
            original_id, chance = in_two_tries(
                lambda: pick(client, recipe, list(offered.values()), same_source, timeout=VARIATIONS_TIMEOUT_SECS))
        except MODEL_ERRORS as exc:
            list_failed([recipe], f"the original was not asked for ({error_name(exc)})")
            failed += 1
            continue
        if original_id is None:
            without += 1
        else:
            lines.append(PlanLine(recipe["user_id"], recipe["id"], recipe["title"] or "", original_id,
                                  offered[original_id]["title"] or "", f"{answers[recipe['id']][1]:g}", f"{chance:g}"))
    return Found(lines, {"variations": len(variations), "with an original": len(lines), "without": without,
                         FAILED: failed})


# ---------------------------------------------------------------------------
# apply and undo
# ---------------------------------------------------------------------------

def _read_again(sb: Any, wanted: Record) -> Live:
    recipes = (sb.table("recipes").select("id,user_id").in_("id", [wanted.recipe_id, wanted.original_id])
               .execute().data or [])
    rows = (sb.table("recipe_variations").select("original_id,state").eq("user_id", wanted.user_id)
            .eq("recipe_id", wanted.recipe_id).execute().data or [])
    own = {r["id"] for r in recipes if r["user_id"] == wanted.user_id}
    return Live(own == {wanted.recipe_id, wanted.original_id},
                Answer(rows[0]["original_id"], rows[0]["state"]) if rows else None)


def _insert(sb: Any, line: PlanLine) -> bool:
    return insert_suggestion(sb, line.user_id, line.recipe_id, line.original_id)


def _delete(sb: Any, wanted: Record) -> bool:
    """Take one suggestion back; whether there was one to take. The filters are the check: a row its cook
    has answered since it was read is not deleted."""
    gone = (sb.table("recipe_variations").delete().eq("user_id", wanted.user_id).eq("recipe_id", wanted.recipe_id)
            .eq("original_id", wanted.original_id).eq("state", "suggested").execute().data)
    return bool(gone)


VARIATIONS = Kind(
    description="Suggest which recipes of the libraries are variations of another.",
    plan_help=(
        "Find the variations and write them into a plan. Writes no data. A recipe judged not a variation leaves no "
        "row and is asked about again next time, and so is a variation whose original was not found. It "
        "asks nothing about an account for which AI is off, and counts it."
    ),
    apply_help="Write a plan's suggestions. Asks no model.",
    undo_help="Delete what an apply added, where no cook has answered it.",
    file_of={"apply": "apply", "undo": "undo"},  # older than the other passes: its files on disk say no more
    plan_columns=PLAN_COLUMNS,
    read_plan=read_plan,
    parse=parse_record,
    dump=dump_record,
    read_library=_read_library,
    passed_over=_passed_over,
    ask_ten=_ask_ten,
    counts=("asked", "variations", "with an original", "without", "left out", FAILED),
    unit="recipes",
    read_again=_read_again,
    insert=_insert,
    delete=_delete,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run(VARIATIONS, argv)


if __name__ == "__main__":
    raise SystemExit(main())
