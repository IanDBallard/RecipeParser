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

Titles go only into the plan's CSV: most recipes belong to other households, so what is logged is ids,
counts and error names.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep
from typing import Any, Callable, Collection, Dict, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, TypeVar

import httpx
from postgrest.exceptions import APIError

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters import error_log  # noqa: E402
from recipeparser.adapters.ai_gate import AiGate, NoAllowanceError  # noqa: E402
from recipeparser.adapters.suggestion_finder import is_usable, to_ask  # noqa: E402
from recipeparser.adapters.variation_finder import insert_suggestion  # noqa: E402
from recipeparser.config import VARIATIONS_TIMEOUT_SECS, VARIATIONS_WORKERS  # noqa: E402
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE, candidates, judge, pick  # noqa: E402
from recipeparser.decisions import DecisionsClient, error_name, is_refusal, may_pass  # noqa: E402
from scripts.category_links import paged, supabase_client  # noqa: E402
from scripts.results_file import RefusedError, fold, mark_undone, unless_in_use, write_csv  # noqa: E402
from scripts.variation_plan import (  # noqa: E402
    PLAN_COLUMNS,
    STATES,
    Action,
    Answer,
    Command,
    Live,
    PlanLine,
    Record,
    Results,
    decide,
    decide_undo,
    read_plan,
    read_results,
    undone_by,
)

log = logging.getLogger("find-variations")

#: Before the second try after an error that may pass by itself.
RETRY_PAUSE_SECS = 5.0
#: The database refusing or failing, and no answer from it at all. One recipe or account is listed for it and
#: the run goes on; any other error is a fault here and stops the run, which can be resumed.
DATABASE_ERRORS = (APIError, httpx.HTTPError)
#: What ``judge`` and ``pick`` raise when the service refuses, answers what cannot be read, or does not answer.
MODEL_ERRORS = (RuntimeError, ValueError, httpx.HTTPError)

_RECIPE_COLUMNS = (
    "id,user_id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id"
)

Recipe = Mapping[str, Any]
T = TypeVar("T")


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def _accounts(sb: Any, user_id: Optional[str]) -> List[str]:
    if user_id is not None:
        return [user_id]
    return sorted({r["user_id"] for r in paged(lambda: sb.table("recipes").select("id,user_id"))})


def _library(sb: Any, user_id: str) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """One account's recipes, and the ids of those that have an answer or a suggestion already."""
    recipes = paged(lambda: sb.table("recipes").select(_RECIPE_COLUMNS).eq("user_id", user_id))
    rows = paged(lambda: sb.table("recipe_variations").select("id,recipe_id").eq("user_id", user_id))
    return recipes, {row["recipe_id"] for row in rows}


def _in_two_tries(request: Callable[[], T]) -> T:
    """The answer of one request, tried twice. Raises the second try's error."""
    try:
        return request()
    except MODEL_ERRORS as exc:
        if may_pass(exc):
            sleep(RETRY_PAUSE_SECS)
    return request()


def _list_failed(recipes: Sequence[Recipe], what: str) -> None:
    log.error("failed: %s: %s", what, " ".join(r["id"] for r in recipes))


def _judge_ten(client: Any, ten: Sequence[Recipe]) -> Dict[str, Tuple[bool, float]]:
    """``judge``'s answers by recipe id. A recipe that could not be judged is listed and missing."""
    def ask(recipes: Sequence[Recipe]) -> Dict[str, Tuple[bool, float]]:
        return dict(zip((r["id"] for r in recipes), judge(client, recipes, timeout=VARIATIONS_TIMEOUT_SECS)))

    try:
        return _in_two_tries(lambda: ask(ten))
    except MODEL_ERRORS as exc:
        if len(ten) == 1 or not is_refusal(exc):
            _list_failed(ten, f"not judged ({error_name(exc)})")
            return {}
    # Refused: one at a time, so the recipe at fault does not cost the others theirs, now and in every plan.
    answers: Dict[str, Tuple[bool, float]] = {}
    for n, recipe in enumerate(ten):
        try:
            answers.update(ask([recipe]))
        except MODEL_ERRORS as exc:
            if not is_refusal(exc):
                # An outage now: asking for the rest would only add calls.
                _list_failed(ten[n:], f"not judged ({error_name(exc)})")
                break
            _list_failed([recipe], f"not judged ({error_name(exc)})")
    return answers


class _Found(NamedTuple):
    """What came of up to ten recipes."""
    lines: List[PlanLine]
    variations: int
    without: int  # variations of which none offered is the original
    failed: int


def _ask_ten(client: Any, ten: Sequence[Recipe], by_source: Mapping[str, Sequence[Recipe]]) -> _Found:
    """Judge ten recipes in one request, then ask of which recipe each variation is one."""
    answers = _judge_ten(client, ten)
    variations = [r for r in ten if r["id"] in answers and answers[r["id"]][0]]
    lines: List[PlanLine] = []
    without, failed = 0, len(ten) - len(answers)
    for recipe in variations:
        same_source = by_source[recipe["source_key"]]
        offered = {r["id"]: r for r in candidates(recipe, same_source)}
        try:
            original_id, chance = _in_two_tries(
                lambda: pick(client, recipe, list(offered.values()), same_source, timeout=VARIATIONS_TIMEOUT_SECS))
        except MODEL_ERRORS as exc:
            _list_failed([recipe], f"the original was not asked for ({error_name(exc)})")
            failed += 1
            continue
        if original_id is None:
            without += 1
        else:
            lines.append(PlanLine(recipe["user_id"], recipe["id"], recipe["title"] or "", original_id,
                                  offered[original_id]["title"] or "", f"{answers[recipe['id']][1]:g}", f"{chance:g}"))
    return _Found(lines, len(variations), without, failed)


def _plan_account(client: Any, recipes: Sequence[Recipe], answered: Collection[str],
                  tally: Counter[str]) -> List[PlanLine]:
    """The plan's lines for one account, in the order of its recipes. Adds what it counts to ``tally``."""
    unanswered = [r for r in recipes if r["id"] not in answered]
    asked = [r for r in unanswered if to_ask(r)]
    unreadable = [r for r in unanswered if not is_usable(r, "ingredient_lines", "direction_steps")]
    if unreadable:
        _list_failed(unreadable, "the ingredients or directions are not a list, or there is no import time")
    by_source: Dict[str, List[Recipe]] = {}
    for recipe in recipes:
        if recipe["source_key"] and is_usable(recipe, "ingredient_lines"):
            by_source.setdefault(recipe["source_key"], []).append(recipe)
    with ThreadPoolExecutor(VARIATIONS_WORKERS) as pool:
        found = list(pool.map(lambda ten: _ask_ten(client, ten, by_source), chunked(asked, VARIATIONS_BATCH_SIZE)))
    lines = [line for ten in found for line in ten.lines]
    tally.update({
        "asked": len(asked),
        "variations": sum(ten.variations for ten in found),
        "with an original": len(lines),
        "without": sum(ten.without for ten in found),
        "left out": len(unanswered) - len(asked) - len(unreadable),
        "failed": len(unreadable) + sum(ten.failed for ten in found),
    })
    return lines


def _plan(args: argparse.Namespace) -> int:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set to plan: it asks the model.")
    client, sb = DecisionsClient(key), supabase_client()
    gate = AiGate(lambda: sb)
    lines: List[PlanLine] = []
    total: Counter[str] = Counter()
    for uid in _accounts(sb, args.user_id):
        try:
            if not gate.read_ai_allowed(uid):
                if args.user_id:
                    raise RefusedError(f"AI is off for account {uid}, so nothing is asked about it.")
                log.info("account %s: AI is off, nothing asked", uid)
                total["AI is off"] += 1
                continue
            recipes, answered = _library(sb, uid)
        except (*DATABASE_ERRORS, NoAllowanceError) as exc:
            log.error("account %s skipped: %s", uid, error_log.error_name(exc))
            total["accounts"] += 1
            continue
        if args.user_id and not recipes:
            raise RefusedError(f"Account {uid} has no recipes.")
        tally: Counter[str] = Counter()
        lines += _plan_account(client, recipes, answered, tally)
        # After every account, so a run that dies loses at most one.
        unless_in_use(lambda: write_csv(args.out, PLAN_COLUMNS, (line.row() for line in lines)))
        log.info("account %s: %s", uid, _counts(tally))
        total += tally
    write_csv(args.out, PLAN_COLUMNS, (line.row() for line in lines))
    log.info("PLAN %s: %d lines; %s; %d accounts left out, AI is off; %d accounts FAILED. "
             "Nothing was written to the database.",
             args.out, len(lines), _counts(total), total["AI is off"], total["accounts"])
    return 1 if total["failed"] or total["accounts"] else 0


def _counts(tally: Mapping[str, int]) -> str:
    return ", ".join(f"{tally[name]} {name}" for name in
                     ("asked", "variations", "with an original", "without", "left out", "failed"))


# ---------------------------------------------------------------------------
# apply and undo
# ---------------------------------------------------------------------------

class Suggestion(NamedTuple):
    """What a run works on, and what tells its results file from another run's."""
    user_id: str
    recipe_id: str
    original_id: str


def _read_again(sb: Any, wanted: Suggestion) -> Live:
    """One suggestion as the database has it at this moment. The answer is read last."""
    recipes = (sb.table("recipes").select("id,user_id").in_("id", [wanted.recipe_id, wanted.original_id])
               .execute().data or [])
    rows = (sb.table("recipe_variations").select("original_id,state").eq("user_id", wanted.user_id)
            .eq("recipe_id", wanted.recipe_id).execute().data or [])
    own = {r["id"] for r in recipes if r["user_id"] == wanted.user_id}
    return Live(own == {wanted.recipe_id, wanted.original_id}, Answer(**rows[0]) if rows else None)


def _insert(sb: Any, wanted: Suggestion) -> bool:
    return insert_suggestion(sb, wanted.user_id, wanted.recipe_id, wanted.original_id)


def _delete(sb: Any, wanted: Suggestion) -> bool:
    """Take one suggestion back; whether there was one to take. The filters are the check: a row its cook
    has answered since it was read is not deleted."""
    gone = (sb.table("recipe_variations").delete().eq("user_id", wanted.user_id).eq("recipe_id", wanted.recipe_id)
            .eq("original_id", wanted.original_id).eq("state", "suggested").execute().data)
    return bool(gone)


def _settle(sb: Any, work: Sequence[Suggestion], results: Results, decision: Callable[..., Action],
            write: Callable[[Any, Suggestion], bool]) -> int:
    """Take each suggestion to a settled state, from what the database has at that moment.

    ``write`` returns whether it changed a row: if not, the cook was faster, and the recipe is ``skipped``.
    """
    before = sum(record.state != "begun" for record in results.last.values())
    settled: Counter[str] = Counter()
    failed = 0
    for wanted in work:
        last = results.last.get(wanted.recipe_id)
        if last is not None and last.state != "begun":
            continue

        def record(state: str) -> None:
            results.record(Record(wanted.recipe_id, wanted.user_id, state, wanted.original_id))

        try:
            state: str = decision(wanted.original_id, _read_again(sb, wanted), begun=last is not None)
            if state == "write":
                if last is None:
                    record("begun")
                state = "done" if write(sb, wanted) else "skipped"
        except DATABASE_ERRORS as exc:  # not recorded, or still begun: the next run takes it
            log.error("failed: recipe %s is not settled: %s", wanted.recipe_id, error_log.error_name(exc))
            failed += 1
            continue
        record(state)
        settled[state] += 1
        if state != "done":
            log.info("%s: recipe %s (account %s)", state, wanted.recipe_id, wanted.user_id)
    log.info("%d settled before this run; now %s; %d recipes FAILED.", before,
             ", ".join(f"{settled[state]} {state}" for state in STATES[1:]), failed)
    return 1 if failed else 0


def _of_account(work: Sequence[Suggestion], user_id: Optional[str], path: str) -> List[Suggestion]:
    chosen = [wanted for wanted in work if user_id in (None, wanted.user_id)]
    if user_id is not None and not chosen:
        raise RefusedError(f"{path} holds nothing for account {user_id}.")
    return chosen


def _open_results(path: str, new: bool, command: Command, known: Collection[Suggestion], source: str) -> Results:
    results = Results(path, new=new, command=command)
    strangers = [r.recipe_id for r in results.last.values()
                 if Suggestion(r.user_id, r.recipe_id, r.original_id) not in known]
    if strangers:
        raise RefusedError(f"{path} belongs to another run: {source} does not hold {len(strangers)} of its "
                           f"suggestions, recipe {strangers[0]}'s among them.")
    return results


def _apply(args: argparse.Namespace) -> int:
    planned = [Suggestion(line.user_id, line.recipe_id, line.original_id) for line in read_plan(args.plan)]
    work = _of_account(planned, args.user_id, args.plan)
    results = _open_results(args.results, args.new, "apply", set(planned), args.plan)
    sb = supabase_client()
    with results:
        return _settle(sb, work, results, decide, _insert)


def _undo(args: argparse.Namespace) -> int:
    applied = [Suggestion(r.user_id, r.recipe_id, r.original_id)
               for r in fold(read_results(args.results, "apply")).values() if r.state in ("done", "begun")]
    work = _of_account(applied, args.user_id, args.results)
    own, earlier = Path(args.out).resolve(), undone_by(args.results)
    if earlier is not None and Path(earlier) != own:
        raise RefusedError(f"{args.results} is already being undone with {earlier}; go on with that file.")
    results = _open_results(args.out, args.new, "undo", set(applied), args.results)
    sb = supabase_client()
    with results:
        if earlier is None:
            # Before the first delete. A resumed apply would write again after the undo, on recipes
            # the undo has settled and would pass over when it is run again.
            mark_undone(args.results, str(own))
        return _settle(sb, work, results, decide_undo, _delete)


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

_PLAN_HELP = (
    "Find the variations and write them into a plan. Writes no data. A recipe judged not a variation leaves no "
    "row and is asked about again next time, and so is a variation whose original was not found. It "
    "asks nothing about an account for which AI is off, and counts it."
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Suggest which recipes of the libraries are variations of another.")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--all-users", action="store_true", help="Every account.")
    who.add_argument("--user-id", help="One account.")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help=_PLAN_HELP, description=_PLAN_HELP)
    plan.add_argument("--out", required=True, help="The plan CSV to write.")
    apply = commands.add_parser("apply", help="Write a plan's suggestions. Asks no model.")
    apply.add_argument("--plan", required=True, help="The plan CSV.")
    apply.add_argument("--results", required=True, help="Where each recipe's state is kept; give the same file again.")
    apply.add_argument("--new", action="store_true", help="Start the results file. Without it, go on with it.")
    undo = commands.add_parser("undo", help="Delete what an apply added, where no cook has answered it.")
    undo.add_argument("--results", required=True, help="The apply's results file. That apply will not resume.")
    undo.add_argument("--out", required=True, help="Where the undo keeps its own states.")
    undo.add_argument("--new", action="store_true", help="Start the --out file. Without it, go on with it.")
    return parser


def _check(args: argparse.Namespace) -> None:
    out = args.results if args.command == "apply" else args.out
    source = {"plan": None, "apply": "plan", "undo": "results"}[args.command]
    if not Path(out).resolve().parent.is_dir():
        raise SystemExit(f"The folder of {out} is not there.")
    if source is not None and Path(out).resolve() == Path(getattr(args, source)).resolve():
        raise SystemExit(f"{out} is a file this run reads; name another file to write.")
    if args.command == "plan" and Path(out).exists():
        raise SystemExit(f"{out} is there already, and may be a plan in use; name another file to write.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    _check(args)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per request would bury what is listed
    try:
        return {"plan": _plan, "apply": _apply, "undo": _undo}[args.command](args)
    except (RefusedError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    raise SystemExit(main())
