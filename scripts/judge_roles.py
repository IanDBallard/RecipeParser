"""
scripts/judge_roles.py -- judge which recipes of the library are a Dish, a Component or both, and
write the answer as links to each account's Role categories (Cayenne design 2026-12-26, section 8).

    python scripts/judge_roles.py --undo-file REPAIR.csv --all-users plan --out PLAN.csv
    python scripts/judge_roles.py --undo-file REPAIR.csv --all-users apply --plan PLAN.csv --results RESULTS.jsonl --new
    python scripts/judge_roles.py --all-users undo --results RESULTS.jsonl --out UNDO.jsonl --new

``plan`` asks the Decisions API about every recipe that has ingredients, one request per ten, and
writes no data. ``apply`` writes exactly that file and asks nothing. ``sample`` judges a list of
recipes twice, to see whether the answers hold. All read SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY;
``plan`` and ``sample`` also GOOGLE_API_KEY, and neither replaces a file that is already there. The
exit code is 1 when anything failed; run the same ``apply`` or ``undo`` again without ``--new`` to
finish it, and ``plan --update PLAN.csv`` to fill a plan's gaps. ``--new`` starts a results or undo
file, so that a mistyped name is refused and not taken for a first run.

``--undo-file`` is the undo file of the yield repair of December 2026. That repair set ``used_as``
on 310 recipes; any other ``used_as`` is a cook's answer in the old editor and wins over the model.
Both counts are logged: 310 and none are expected.

A further pass takes the recipes no plan holds and those ``apply`` sent back (``rejudge``):

    ... plan --out PLAN2.csv --absent-from PLAN.csv --sent-by RESULTS.jsonl

``apply`` may be killed at any point and run again. It reads each recipe again just before writing
it, since its cook may be using the app, and decides from that. Then it puts the tags it found and
the tags it will write on disk, in the results file; it adds before it drops, so a recipe
is never left without a tag. A re-run passes over what is settled and finishes what was begun, unless
its tags are ones that write never passes through: a cook has changed it since, so it is ``skipped``.
That file is what ``undo`` works from. ``undo`` first adds one line to it, naming its own file: an
apply that has been undone does not resume, and it is undone with that one file only.

A batch the API refuses twice is asked again one recipe at a time, so only the recipe at fault fails.

Only links whose ``user_id`` is the recipe owner's count as tags. Titles go only into the CSV files:
most recipes belong to other households, so what is logged is ids and counts.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep
from typing import Any, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

import httpx
from postgrest.exceptions import APIError

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.core.regen import raw_body_column  # noqa: E402
from recipeparser.core.roles import ROLE_KEYS, ROLES, ROLES_BATCH_SIZE, Role, RoleAnswer, judge  # noqa: E402
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.core.taxonomy import ids_by_key  # noqa: E402
from recipeparser.decisions import DecisionsAPIError, DecisionsClient, UnofferedAnswerError  # noqa: E402
from scripts.category_links import add_link, drop_link, paged, supabase_client  # noqa: E402
from scripts.role_plan import (  # noqa: E402
    PLAN_COLUMNS,
    STATES,
    Decision,
    Live,
    PlanLine,
    Record,
    Results,
    Roles,
    cooks_answer,
    decide,
    decide_undo,
    fold,
    mark_undone,
    on_the_way,
    read_plan,
    read_repaired,
    read_results,
    rests_on,
    steps,
    summarise,
    undone_by,
    write_csv,
)

log = logging.getLogger("judge-roles")

#: Requests in flight at once: about 900 of them one by one would take most of an hour.
WORKERS = 4
#: Before the second try after an error that may pass by itself.
RETRY_PAUSE_SECS = 5.0
SAMPLE_COLUMNS = [*PLAN_COLUMNS[:7], "roles_proposed_2", "p_dish_2", "p_component_2", *PLAN_COLUMNS[7:]]


# ---------------------------------------------------------------------------
# Reading the library
# ---------------------------------------------------------------------------

#: The database refusing or failing (a gateway's error page included), and no answer at all. One
#: recipe or account is listed for it and the run goes on; any other error is a fault here and stops
#: the run, which can be resumed.
DATABASE_ERRORS = (APIError, httpx.HTTPError)


class NotUsableError(Exception):
    """An account or a recipe is not what this run may work on."""


def _why(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc)[:300]}"  # a timeout's own message can be empty


@dataclass(frozen=True)
class Account:
    user_id: str
    role_ids: Dict[Role, str]
    recipes: List[Dict[str, Any]]
    live: Dict[str, Live]


def _kind(yield_spec: Any) -> str:
    if yield_spec is None:
        return ""
    # A spec that is not an object is malformed; the word still compares equal to itself.
    return str(yield_spec.get("kind") or "") if isinstance(yield_spec, Mapping) else "unreadable"


def _split_links(links: Iterable[Mapping[str, Any]], user_id: str,
                 role_ids: Mapping[Role, str]) -> Tuple[Set[Tuple[str, Role]], Set[Tuple[str, Role]]]:
    """The (recipe, role) pairs of the account's own links, and those another account's link holds."""
    role_of = {cid: role for role, cid in role_ids.items()}
    own: Set[Tuple[str, Role]] = set()
    other: Set[Tuple[str, Role]] = set()
    for link in links:
        (own if link["user_id"] == user_id else other).add((link["recipe_id"], role_of[link["category_id"]]))
    return own, other


def _live(recipe: Mapping[str, Any], own: Collection[Tuple[str, Role]]) -> Live:
    return Live(tuple(role for role in ROLES if (recipe["id"], role) in own),
                recipe["used_as"], recipe["used_as_detected"] or "", _kind(recipe["yield_spec"]))


def load_account(sb: Any, user_id: str, *, bodies: bool) -> Account:
    """One account's recipes and its own Role links, as they are now. Raises without both Role rows."""
    rows = paged(lambda: sb.table("categories").select("id,key").eq("user_id", user_id)
                 .in_("key", list(ROLE_KEYS.values())))
    by_key = ids_by_key(rows)
    role_ids = {role: by_key[key] for role, key in ROLE_KEYS.items() if key in by_key}
    if len(role_ids) < len(ROLES):
        raise NotUsableError("it does not have both Role rows")
    columns = "id,title,used_as,used_as_detected,yield_spec" + (",ingredient_lines,direction_steps" if bodies else "")
    recipes = paged(lambda: sb.table("recipes").select(columns).eq("user_id", user_id))
    links = paged(lambda: sb.table("recipe_categories").select("id,recipe_id,category_id,user_id")
                  .in_("category_id", list(role_ids.values())))
    own, _other = _split_links(links, user_id, role_ids)
    return Account(user_id, role_ids, recipes, {r["id"]: _live(r, own) for r in recipes})


def _accounts(sb: Any, user_id: Optional[str]) -> List[str]:
    """The accounts to work on: found by their recipes, so one that lacks its Role rows is not missed."""
    if user_id is not None:
        return [user_id]
    return sorted({r["user_id"] for r in paged(lambda: sb.table("recipes").select("id,user_id"))})


def _loaded(sb: Any, user_ids: Iterable[str], failed: Counter[str], *, bodies: bool) -> Iterator[Account]:
    """Each account, read only when its turn comes. One that cannot be read is listed and skipped."""
    for uid in user_ids:
        try:
            account = load_account(sb, uid, bodies=bodies)
        except (*DATABASE_ERRORS, NotUsableError) as exc:
            log.error("account %s skipped: %s", uid, _why(exc))
            failed["accounts"] += 1
            continue
        yield account


# ---------------------------------------------------------------------------
# sample and plan
# ---------------------------------------------------------------------------

@dataclass
class Triage:
    """One account's chosen recipes, sorted by what they need."""
    cooks: Dict[str, PlanLine] = field(default_factory=dict)
    to_judge: List[Dict[str, Any]] = field(default_factory=list)
    no_ingredients: int = 0
    malformed: List[str] = field(default_factory=list)


def _new_line(account: Account, recipe: Mapping[str, Any], roles: Roles, answer: Optional[RoleAnswer]) -> PlanLine:
    live = account.live[recipe["id"]]
    chances = (f"{answer.dish:g}", f"{answer.component:g}") if answer else ("", "")
    return PlanLine(account.user_id, recipe["id"], recipe["title"] or "", live.roles, roles, *chances,
                    live.used_as_detected, live.kind)


def triage(account: Account, repaired: Collection[str], wanted: Callable[[str], bool]) -> Triage:
    out = Triage()
    for recipe in account.recipes:
        rid = recipe["id"]
        if not wanted(rid):
            continue
        try:
            ingredients = raw_body_column(recipe, "ingredient_lines")
            raw_body_column(recipe, "direction_steps")
        except TypeError:  # the error quotes the recipe, so it is not logged
            log.error("failed: recipe %s: its ingredients or directions are not a list", rid)
            out.malformed.append(rid)
            continue
        if not any(line.strip() for line in ingredients):
            out.no_ingredients += 1
            continue
        answer = cooks_answer(account.live[rid].used_as, rid, repaired)
        if answer is not None:
            out.cooks[rid] = _new_line(account, recipe, (answer,), None)
        else:
            out.to_judge.append(recipe)
    return out


def _refused(exc: Exception) -> bool:
    """Whether the request itself is at fault, so one recipe in it may be."""
    return isinstance(exc, UnofferedAnswerError) or (isinstance(exc, DecisionsAPIError) and exc.code == 400)


def _may_pass(exc: Exception) -> bool:
    if isinstance(exc, DecisionsAPIError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, httpx.TransportError)


def _try_judge(client: Any, batch: Sequence[Dict[str, Any]]) -> Tuple[Dict[str, RoleAnswer], Optional[Exception]]:
    """One request: the answers by recipe id, or none and the error."""
    try:
        return {r["id"]: answer for r, answer in zip(batch, judge(client, batch))}, None
    except (RuntimeError, ValueError, httpx.HTTPError) as exc:
        return {}, exc


def _list_failed(batch: Sequence[Dict[str, Any]], exc: Exception) -> None:
    # Not the message: the service may quote the recipe back in it.
    reason = type(exc).__name__ + (f" {exc.code}" if isinstance(exc, DecisionsAPIError) else "")
    log.error("failed: not judged (%s): %s", reason, " ".join(r["id"] for r in batch))


def _judge_batch(client: Any, batch: Sequence[Dict[str, Any]]) -> Dict[str, RoleAnswer]:
    """The batch's answers by recipe id, in two tries. A recipe that could not be judged is listed and missing."""
    answers, first = _try_judge(client, batch)
    if first is None:
        return answers
    if _may_pass(first):
        sleep(RETRY_PAUSE_SECS)
    answers, second = _try_judge(client, batch)
    if second is None:
        return answers
    if len(batch) == 1 or not (_refused(first) and _refused(second)):
        _list_failed(batch, second)
        return {}
    # Refused twice: one at a time, so the recipe at fault does not cost the others theirs.
    for n, recipe in enumerate(batch):
        answer, exc = _try_judge(client, [recipe])
        answers.update(answer)
        if exc is not None and not _refused(exc):
            _list_failed(batch[n:], exc)  # an outage now: asking for the rest would only add calls
            break
        if exc is not None:
            _list_failed([recipe], exc)
    return answers


def judge_all(client: Any, recipes: Sequence[Dict[str, Any]]) -> Dict[str, RoleAnswer]:
    """The answers by recipe id, a few batches at once. What could not be judged is missing."""
    with ThreadPoolExecutor(WORKERS) as pool:
        answered = pool.map(lambda batch: _judge_batch(client, batch), chunked(list(recipes), ROLES_BATCH_SIZE))
        return {rid: answer for answers in answered for rid, answer in answers.items()}


def _decisions_client() -> DecisionsClient:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set to judge: it asks the model.")
    return DecisionsClient(key)


def _selection(args: argparse.Namespace) -> Callable[[Account], Callable[[str], bool]]:
    """Which of an account's recipes this plan is about."""
    if args.untagged:
        return lambda account: lambda rid: not account.live[rid].roles
    if not args.absent_from:
        return lambda account: lambda rid: True
    held = {line.recipe_id for path in args.absent_from for line in read_plan(path)}
    last = fold(record for path in args.sent_by for record in read_results(path))
    return lambda account: lambda rid: rid not in held or (rid in last and last[rid].state == "rejudge")


def _plan(args: argparse.Namespace, repaired: Set[str]) -> int:
    wanted = _selection(args)
    old = {line.recipe_id: line for line in read_plan(args.update)} if args.update else {}
    if args.user_id and any(line.user_id != args.user_id for line in old.values()):
        raise ValueError(f"{args.update} holds other accounts' lines, which this run would lose; use --all-users.")
    client, sb = _decisions_client(), supabase_client()
    lines: List[PlanLine] = []
    failed: Counter[str] = Counter()
    kept = no_ingredients = 0
    for account in _loaded(sb, _accounts(sb, args.user_id), failed, bodies=True):
        sorted_out = triage(account, repaired, wanted(account))
        found = dict(sorted_out.cooks)
        for recipe in sorted_out.to_judge:
            line = old.get(recipe["id"])
            if line is not None and rests_on(line, account.user_id, account.live[recipe["id"]]):
                found[recipe["id"]] = line
                kept += 1
        to_ask = [r for r in sorted_out.to_judge if r["id"] not in found]
        answers = judge_all(client, to_ask)
        found.update((r["id"], _new_line(account, r, answers[r["id"]].roles, answers[r["id"]]))
                     for r in to_ask if r["id"] in answers)
        failed["recipes"] += len(sorted_out.malformed) + len(to_ask) - len(answers)
        no_ingredients += sorted_out.no_ingredients
        lines.extend(found[r["id"]] for r in account.recipes if r["id"] in found)
        # After every account, so a run that dies loses at most one; --update judges the rest.
        write_csv(args.out, PLAN_COLUMNS, (line.row() for line in lines))
        log.info("account %s: %d lines", account.user_id, len(found))
    write_csv(args.out, PLAN_COLUMNS, (line.row() for line in lines))
    for part in summarise(lines):
        log.info("%s", part)
    log.info("PLAN %s: %d lines, %d of them kept from the old plan; %d left out for having no ingredients; "
             "%d recipes and %d accounts FAILED. Nothing was written to the database.",
             args.out, len(lines), kept, no_ingredients, failed["recipes"], failed["accounts"])
    return 1 if failed.total() else 0


def _sample(args: argparse.Namespace, repaired: Set[str]) -> int:
    ids = {rid for rid in Path(args.recipes).read_text(encoding="utf-8-sig").split()}
    client, sb = _decisions_client(), supabase_client()
    rows: List[List[str]] = []
    failed: Counter[str] = Counter()
    seen: Set[str] = set()
    judged = differed = no_ingredients = 0
    for account in _loaded(sb, _accounts(sb, args.user_id), failed, bodies=True):
        seen |= ids & set(account.live)
        sorted_out = triage(account, repaired, ids.__contains__)
        no_ingredients += sorted_out.no_ingredients
        first, second = (judge_all(client, sorted_out.to_judge) for _run in (1, 2))
        pairs = [(line, line) for line in sorted_out.cooks.values()]
        for recipe in sorted_out.to_judge:
            answers = first.get(recipe["id"]), second.get(recipe["id"])
            if answers[0] is None or answers[1] is None:
                failed["recipes"] += 1
                continue
            one, two = (_new_line(account, recipe, a.roles, a) for a in answers if a)
            pairs.append((one, two))
            judged += 1
            differed += one.roles_proposed != two.roles_proposed
        failed["recipes"] += len(sorted_out.malformed)
        rows += [[*one.row()[:7], *two.row()[4:7], *one.row()[7:]] for one, two in pairs]
        write_csv(args.out, SAMPLE_COLUMNS, rows)
    for rid in sorted(ids - seen):
        log.error("failed: recipe %s is not in the accounts read", rid)
        failed["recipes"] += 1
    log.info("SAMPLE %s: %d of %d answers differed between the two runs; %d cooks' answers; %d left out for having "
             "no ingredients; %d recipes and %d accounts FAILED. Nothing was written to the database.",
             args.out, differed, judged, len(rows) - judged, no_ingredients, failed["recipes"], failed["accounts"])
    return 1 if failed.total() else 0


# ---------------------------------------------------------------------------
# apply and undo
# ---------------------------------------------------------------------------

def _read_again(sb: Any, account: Account, rid: str) -> Tuple[Optional[Live], Set[Role]]:
    """One recipe as it is at this moment, None when it is gone, and the roles another account's link blocks.

    An account takes minutes to write, and its cook may be using the app meanwhile, so nothing is
    decided or written from what ``load_account`` saw at the start. The links are read last.
    """
    rows = sb.table("recipes").select("id,user_id,used_as,used_as_detected,yield_spec").eq("id", rid).execute().data
    if not rows:
        return None, set()
    if rows[0]["user_id"] != account.user_id:
        raise NotUsableError(f"it is not account {account.user_id}'s")
    links = (sb.table("recipe_categories").select("id,recipe_id,category_id,user_id").eq("recipe_id", rid)
             .in_("category_id", list(account.role_ids.values())).execute().data or [])
    own, blocked = _split_links(links, account.user_id, account.role_ids)
    return _live(rows[0], own), {role for _rid, role in blocked}


def _settle_recipe(sb: Any, results: Results, account: Account, rid: str,
                   decision: Callable[[str, Optional[Live]], Decision]) -> Optional[str]:
    """Take one recipe to a settled state, from what it is now. The state, or None when it failed."""
    uid, begun = account.user_id, results.last.get(rid)
    try:
        live, blocked = _read_again(sb, account, rid)
    except (*DATABASE_ERRORS, NotUsableError) as exc:  # nothing is recorded, so the next run takes it
        log.error("failed: recipe %s is left alone: %s", rid, _why(exc))
        return None
    found = live.roles if live else None
    if begun is None or live is None:
        action, target = decision(rid, live)
    else:
        assert begun.found is not None and begun.wrote is not None  # read_results saw to it
        if on_the_way(live.roles, begun.found, begun.wrote):
            # An earlier run's half-written recipe: finished as recorded, and not weighed again.
            # What the undo puts back is what that run found, not the tags it has now.
            action, target, found = "write", begun.wrote, begun.found
        else:
            action, target = "skipped", None  # a cook has changed it since
    if action != "write":
        results.record(Record(rid, uid, action, found, None))
        log.info("%s: recipe %s (account %s)", action, rid, uid)
        return action
    assert live is not None and found is not None and target is not None
    writes = steps(live.roles, target)
    if any(op == "add" and role in blocked for op, role in writes):
        # One link per recipe and category: the add would do nothing, and the drop would then
        # leave the recipe bare.
        log.error("failed: recipe %s: another account's link holds the tag to add", rid)
        return None
    if writes and begun is None:
        results.record(Record(rid, uid, "begun", found, target))
    try:
        for op, role in writes:
            (add_link if op == "add" else drop_link)(sb, uid, rid, account.role_ids[role])
    except DATABASE_ERRORS as exc:  # it stays begun, and the next run finishes it
        log.error("failed: recipe %s stays begun: %s", rid, _why(exc))
        return None
    results.record(Record(rid, uid, "done", found, target))
    return "done"


def _settle(sb: Any, work: Mapping[str, Sequence[str]], results: Results,
            decision: Callable[[str, Optional[Live]], Decision]) -> int:
    """Take each account's recipes to a settled state, one account at a time."""
    failed: Counter[str] = Counter()
    before = len([r for r in results.last.values() if r.state != "begun"])
    left = {uid: [rid for rid in rids if rid not in results.last or results.last[rid].state == "begun"]
            for uid, rids in work.items()}
    settled: Counter[str] = Counter()
    for account in _loaded(sb, [uid for uid, rids in left.items() if rids], failed, bodies=False):
        for rid in left[account.user_id]:
            live = account.live.get(rid)
            if rid not in results.last and live is not None and decision(rid, live) == ("write", live.roles):
                # Already right, so there is nothing to write and no need to read it again.
                results.record(Record(rid, account.user_id, "done", live.roles, live.roles))
                settled["done"] += 1
                continue
            state = _settle_recipe(sb, results, account, rid, decision)
            (failed if state is None else settled)[state or "recipes"] += 1
    log.info("%d settled before this run; now %s; %d recipes and %d accounts FAILED.", before,
             ", ".join(f"{settled[state]} {state}" for state in STATES[1:]), failed["recipes"], failed["accounts"])
    return 1 if failed.total() else 0


def _by_account(pairs: Iterable[Tuple[str, str]], user_id: Optional[str], path: str) -> Dict[str, List[str]]:
    work: Dict[str, List[str]] = {}
    for uid, rid in pairs:
        if user_id in (None, uid):
            work.setdefault(uid, []).append(rid)
    if user_id is not None and not work:
        raise ValueError(f"{path} holds nothing for account {user_id}.")
    return work


def _open_results(path: str, new: bool, known: Collection[Tuple[str, str]], source: str) -> Results:
    results = Results(path, new=new)
    strangers = [r.recipe_id for r in results.last.values() if (r.user_id, r.recipe_id) not in known]
    if strangers:
        raise ValueError(f"{path} belongs to another run: {source} does not hold {len(strangers)} of its recipes, "
                         f"{strangers[0]} among them.")
    return results


def _apply(args: argparse.Namespace, repaired: Set[str]) -> int:
    lines = {line.recipe_id: line for line in read_plan(args.plan)}
    pairs = [(line.user_id, line.recipe_id) for line in lines.values()]
    work = _by_account(pairs, args.user_id, args.plan)
    cooks: Set[str] = set()

    def decision(rid: str, live: Optional[Live]) -> Decision:
        if live is not None and cooks_answer(live.used_as, rid, repaired) is not None:
            cooks.add(rid)
        return decide(lines[rid], live, repaired)

    results = _open_results(args.results, args.new, set(pairs), args.plan)
    sb = supabase_client()
    with results:
        code = _settle(sb, work, results, decision)
    log.info("of those weighed in this run, cooks' answers: %d", len(cooks))
    return code


def _undo(args: argparse.Namespace) -> int:
    applied = {rid: r for rid, r in fold(read_results(args.results)).items() if r.state in ("done", "begun")}
    pairs = [(r.user_id, r.recipe_id) for r in applied.values()]
    work = _by_account(pairs, args.user_id, args.results)
    own, earlier = Path(args.out).resolve(), undone_by(args.results)
    if earlier is not None and Path(earlier) != own:
        raise ValueError(f"{args.results} is already being undone with {earlier}; go on with that file.")
    results = _open_results(args.out, args.new, set(pairs), args.results)
    sb = supabase_client()
    with results:
        if earlier is None:
            # Before the first write. A resumed apply would write again after the undo, on recipes
            # the undo has settled and would pass over when it is run again.
            mark_undone(args.results, str(own))
        return _settle(sb, work, results, lambda rid, live: decide_undo(applied[rid], live))


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Judge which recipes are a Dish, a Component or both.")
    parser.add_argument("--undo-file", help="The December repair's undo CSV. Needed by every command but undo.")
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--all-users", action="store_true", help="Every account.")
    who.add_argument("--user-id", help="One account.")
    commands = parser.add_subparsers(dest="command", required=True)
    sample = commands.add_parser("sample", help="Judge a list of recipes twice. Writes no data.")
    sample.add_argument("--recipes", required=True, help="A text file of recipe ids, one per line.")
    sample.add_argument("--out", required=True, help="The CSV to write.")
    plan = commands.add_parser("plan", help="Judge the library into a plan. Writes no data.")
    plan.add_argument("--out", required=True, help="The plan CSV to write.")
    plan.add_argument("--update", metavar="OLD_PLAN", help="Keep this plan's lines that still hold; judge the rest.")
    plan.add_argument("--absent-from", nargs="+", action="extend", metavar="PLAN",
                      help="With --sent-by: only recipes none of these plans holds, or that were sent back.")
    plan.add_argument("--sent-by", nargs="+", action="extend", metavar="RESULTS",
                      help="With --absent-from: those plans' results files, oldest first.")
    plan.add_argument("--untagged", action="store_true", help="Only recipes with neither tag.")
    apply = commands.add_parser("apply", help="Write a plan. Asks no model.")
    apply.add_argument("--plan", required=True, help="The plan CSV.")
    apply.add_argument("--results", required=True, help="Where each recipe's state is kept; give the same file again.")
    apply.add_argument("--new", action="store_true", help="Start the results file. Without it, go on with it.")
    undo = commands.add_parser("undo", help="Put back what an apply replaced, where no cook has changed it since.")
    undo.add_argument("--results", required=True, help="The apply's results file. That apply will not resume.")
    undo.add_argument("--out", required=True, help="Where the undo keeps its own states.")
    undo.add_argument("--new", action="store_true", help="Start the --out file. Without it, go on with it.")
    return parser


def _check(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.command != "undo" and not args.undo_file:
        parser.error(f"{args.command} needs --undo-file: without it the repair's marks pass for cooks' answers.")
    if args.command == "plan":
        if bool(args.absent_from) != bool(args.sent_by):
            parser.error("--absent-from and --sent-by go together.")
        if args.untagged and (args.update or args.absent_from):
            parser.error("--untagged does not go with --update or --absent-from.")
    out = args.results if args.command == "apply" else args.out
    if not Path(out).resolve().parent.is_dir():
        raise SystemExit(f"The folder of {out} is not there.")
    sources = {
        "sample": lambda: [args.recipes],
        "plan": lambda: [args.update, *(args.absent_from or []), *(args.sent_by or [])],
        "apply": lambda: [args.plan],
        "undo": lambda: [args.results],
    }[args.command]()
    if Path(out).resolve() in [Path(source).resolve() for source in (*sources, args.undo_file) if source]:
        raise SystemExit(f"{out} is a file this run reads; name another file to write.")
    if args.command in ("plan", "sample") and Path(out).exists():
        raise SystemExit(f"{out} is there already, and may be a plan in use; name another file to write.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    _check(parser, args)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per request would bury what is listed
    try:
        if args.command == "undo":
            return _undo(args)
        repaired = read_repaired(args.undo_file)
        log.info("%d repaired marks read from %s", len(repaired), args.undo_file)
        return {"sample": _sample, "plan": _plan, "apply": _apply}[args.command](args, repaired)
    except (ValueError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    raise SystemExit(main())
