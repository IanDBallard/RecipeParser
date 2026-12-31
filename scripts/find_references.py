"""
scripts/find_references.py -- find which ingredient lines already in the libraries name another recipe by its
place ("the preceding risotto"), and suggest the link to their cooks (Cayenne design 2026-12-31, section 5).

    python scripts/find_references.py --all-users plan --out PLAN.csv
    python scripts/find_references.py --all-users apply --plan PLAN.csv --results RESULTS.jsonl --new
    python scripts/find_references.py --all-users undo --results RESULTS.jsonl --out UNDO.jsonl --new

``--user-id U`` in place of ``--all-users`` takes one account.

``plan`` asks the Decisions API the questions the finder asks after an import, and writes no data. It works line
by line: it judges every recipe with a line that has no ``recipe_uses_suggested`` row, and then asks about those
lines alone. Like the finder it leaves out recipes with no source, no ingredients, received from another cook, or
still to be translated, and lines over 2,000 characters. Its file holds only lines whose recipe was found.
``apply`` writes exactly that file and asks nothing. All read SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY; ``plan``
also GOOGLE_API_KEY, and it does not replace a file that is already there. The exit code is 1 when anything
failed. The plan is written after every account; while another program has it open the run goes on, and at the end
``PLAN.csv.part`` holds the whole plan if it is still open.

Like the finder, ``plan`` asks nothing about an account for which AI is off. The accounts left out are counted, and
are not failures; run ``plan`` again once AI is back on. ``apply`` and ``undo`` ask no model and do not look at the
switch.

It can be run again at any time, with a new plan. A line judged not a reference leaves no row and is asked about
again at the next run, and so is one whose recipe was not found, one whose question failed, and one that has been
reworded.

``apply`` reads both recipes and the line's row again just before writing, and inserts only where both are still
the same cook's, the recipe still holds the line and there is still no row: the database does not check whose
recipes they are. A line that has been changed since the plan, if only in its amount, or altered in the plan's
CSV is ``gone``, and the next ``plan`` picks up what the recipe holds then. ``apply`` and ``undo`` may be killed
at any point: run the same command again without ``--new`` to finish. Each line's state is on disk, in the
results file, before the write it announces. ``--new`` starts a results or undo file, so that a mistyped name is
refused and not taken for a first run. The first line of each says whose it is, so this script and
find_variations.py refuse each other's.

``undo`` deletes only what that apply added: the delete names the row's id, its account and its target, so a row
that another run has put there since stands. The row of a line edited since is deleted like the others. The
cooks' answers are in ``recipe_uses``, which this script never touches. ``undo`` first adds one line to the
results file, naming its own file: an apply that has been undone does not resume, and it is undone with that one
file only.

Titles and lines go only into the plan's CSV, which must stand outside every git checkout: most recipes belong
to other households, so what is logged, and what the results file holds, is ids, counts and error names.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, List, Optional, Sequence

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters.place_finder import insert_reference  # noqa: E402
from recipeparser.adapters.suggestion_finder import to_ask, untranslated  # noqa: E402
from recipeparser.adapters.suggestion_run import MODEL_ERRORS, is_usable  # noqa: E402
from recipeparser.config import VARIATIONS_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.place_references import (  # noqa: E402
    askable_lines,
    judge_references,
    pick_reference,
    reference_id,
    result_lines,
)
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.decisions import error_name  # noqa: E402
from scripts.category_links import paged  # noqa: E402
from scripts.reference_plan import (  # noqa: E402
    PLAN_COLUMNS,
    PlanLine,
    Record,
    dump_record,
    parse_record,
    read_plan,
)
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

#: The most ids ``untranslated`` takes in one read.
_IDS_PER_READ = 100


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def _read_library(sb: Any, user_id: str) -> Library:
    """One account's recipes, the ids of the lines that have a row already, and the recipes to be translated."""
    recipes = read_recipes(sb, user_id)
    rows = paged(lambda: sb.table("recipe_uses_suggested").select("id").eq("user_id", user_id))
    waiting = [untranslated(sb, user_id, ids)
               for ids in chunked([r["id"] for r in recipes if to_ask(r)], _IDS_PER_READ)]
    return Library(recipes, {row["id"] for row in rows}, set().union(*waiting))


def _new_lines(library: Library, recipe: Recipe) -> List[str]:
    """The lines of the recipe that can be asked about and have no row."""
    return [line for line in askable_lines(recipe)
            if reference_id(recipe["user_id"], recipe["id"], line) not in library.taken]


def _passed_over(library: Library, recipe: Recipe) -> Optional[str]:
    if not is_usable(recipe, "ingredient_lines", "direction_steps"):
        return FAILED
    if not to_ask(recipe):
        return "left out"
    if recipe["id"] in library.untranslated:
        return "still to be translated"
    return None if _new_lines(library, recipe) else "with no line left to ask"


def _ask_ten(client: Any, ten: Sequence[Recipe], library: Library) -> Found[PlanLine]:
    """Judge ten recipes in one request, then ask which new lines of each mean a result, and of which recipe.

    A recipe is counted as failed once, whichever and however many of its questions failed.
    """
    answers = judge_ten(
        ten, lambda recipes: judge_references(client, recipes, timeout=VARIATIONS_TIMEOUT_SECS), "not judged")
    named = [r for r in ten if r["id"] in answers and answers[r["id"]][0]]
    planned: List[PlanLine] = []
    found_lines, without, failed = 0, 0, len(ten) - len(answers)
    for recipe in named:
        try:
            lines = in_two_tries(lambda: result_lines(
                client, recipe, _new_lines(library, recipe), timeout=VARIATIONS_TIMEOUT_SECS))
        except MODEL_ERRORS as exc:
            list_failed([recipe], f"the lines were not asked about ({error_name(exc)})")
            failed += 1
            continue
        found_lines += len(lines)
        same_source = library.by_source[recipe["source_key"]]
        titles = {r["id"]: r["title"] or "" for r in same_source}
        unanswered = False
        for line, p_line in lines:
            try:
                target_id, p_target = in_two_tries(lambda: pick_reference(
                    client, recipe, line, same_source, timeout=VARIATIONS_TIMEOUT_SECS))
            except MODEL_ERRORS as exc:
                key = reference_id(recipe["user_id"], recipe["id"], line)
                list_failed([recipe], f"the recipe that line {key} means was not asked for ({error_name(exc)})")
                unanswered = True
                continue
            if target_id is None:
                without += 1
            else:
                planned.append(PlanLine(
                    recipe["user_id"], recipe["id"], recipe["title"] or "", line, target_id, titles[target_id],
                    f"{answers[recipe['id']][1]:g}", f"{p_line:g}", f"{p_target:g}"))
        failed += unanswered
    return Found(planned, {"with such a line": len(named), "lines found": found_lines, "with a target": len(planned),
                           "without": without, FAILED: failed})


# ---------------------------------------------------------------------------
# apply and undo
# ---------------------------------------------------------------------------

def _read_again(sb: Any, wanted: Record) -> Live:
    recipes = (sb.table("recipes").select("id,user_id,ingredient_lines").in_("id", [wanted.recipe_id, wanted.target_id])
               .execute().data or [])
    rows = (sb.table("recipe_uses_suggested").select("target_id").eq("user_id", wanted.user_id).eq("id", wanted.id)
            .execute().data or [])
    own = {r["id"]: r["ingredient_lines"] for r in recipes if r["user_id"] == wanted.user_id}
    lines = own.get(wanted.recipe_id)
    return Live(
        set(own) == {wanted.recipe_id, wanted.target_id},
        Answer(rows[0]["target_id"], "suggested") if rows else None,
        # By the id, so lines are compared as the table tells them apart. A column that is no list holds no line.
        line_there=isinstance(lines, list) and any(
            reference_id(wanted.user_id, wanted.recipe_id, line) == wanted.id for line in lines),
    )


def _insert(sb: Any, line: PlanLine) -> bool:
    return insert_reference(sb, line.user_id, line.recipe_id, line.line, line.target_id)


def _delete(sb: Any, wanted: Record) -> bool:
    """Take one suggestion back; whether there was one to take. The filters are the check: a row that means
    another recipe is another run's, and is not deleted."""
    gone = (sb.table("recipe_uses_suggested").delete().eq("id", wanted.id).eq("user_id", wanted.user_id)
            .eq("target_id", wanted.target_id).execute().data)
    return bool(gone)


REFERENCES = Kind(
    description="Suggest which ingredient lines of the libraries mean another recipe, named by its place.",
    plan_help=(
        "Find the lines and the recipes they mean, and write them into a plan. Writes no data. A line judged not a "
        "reference leaves no row and is asked about again at the next run, and so is a line whose recipe was not "
        "found. It asks nothing about an account for which AI is off, and counts it."
    ),
    apply_help=(
        "Write a plan's suggestions. Asks no model. Passes over a line that the recipe no longer holds, even if only "
        "its amount has changed: the next plan picks it up."
    ),
    undo_help="Delete what an apply added. The cooks' answers are elsewhere and stay.",
    file_of={"apply": "apply references", "undo": "undo references"},
    plan_columns=PLAN_COLUMNS,
    read_plan=read_plan,
    parse=parse_record,
    dump=dump_record,
    read_library=_read_library,
    passed_over=_passed_over,
    ask_ten=_ask_ten,
    counts=("asked", "with such a line", "lines found", "with a target", "without", "with no line left to ask",
            "still to be translated", "left out", FAILED),
    unit="lines",
    read_again=_read_again,
    insert=_insert,
    delete=_delete,
)


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run(REFERENCES, argv)


if __name__ == "__main__":
    raise SystemExit(main())
