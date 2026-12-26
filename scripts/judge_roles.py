"""
scripts/judge_roles.py -- judge which recipes of the library are a Dish, a Component or both, and
write the answer as links to each account's Role categories (Cayenne design 2026-12-26, section 8).

    python scripts/judge_roles.py --undo-file REPAIR.csv --all-users plan --out PLAN.csv
    python scripts/judge_roles.py --undo-file REPAIR.csv --all-users apply --plan PLAN.csv --results RESULTS.jsonl
    python scripts/judge_roles.py --all-users undo --results RESULTS.jsonl --out UNDO.jsonl

``plan`` asks the Decisions API about every recipe that has ingredients, one request per ten, and
writes no data. ``apply`` writes exactly that file and asks nothing. ``sample`` judges a list of
recipes twice, to see whether the answers hold. All read SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY;
``plan`` and ``sample`` also GOOGLE_API_KEY. The exit code is 1 when anything failed; run the same
``apply`` or ``undo`` again to finish it, and ``plan --update PLAN.csv`` to fill a plan's gaps.

``--undo-file`` is the undo file of the yield repair of December 2026. That repair set ``used_as``
on 310 recipes; any other ``used_as`` is a cook's answer in the old editor and wins over the model.

A further pass takes the recipes no plan holds and those ``apply`` sent back (``rejudge``):

    ... plan --out PLAN2.csv --absent-from PLAN.csv --sent-by RESULTS.jsonl

``apply`` may be killed at any point and run again. Before it writes a recipe it puts the tags it
found and the tags it will write on disk, in the results file; it adds before it drops, so a recipe
is never left without a tag. A re-run passes over what is settled and finishes what was begun. That
file is what ``undo`` works from.

Only links whose ``user_id`` is the recipe owner's count as tags. Titles go only into the CSV files:
most recipes belong to other households, so what is logged is ids and counts.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import astuple, dataclass, field
from pathlib import Path
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import httpx

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.core.regen import raw_body_column  # noqa: E402
from recipeparser.core.roles import ROLE_KEYS, ROLES, Role, RoleAnswer, judge  # noqa: E402
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.core.taxonomy import ids_by_key  # noqa: E402
from recipeparser.decisions import DecisionsAPIError, DecisionsClient  # noqa: E402
from scripts.category_links import add_link, drop_link, paged, supabase_client  # noqa: E402

log = logging.getLogger("judge-roles")

BATCH_SIZE = 10
#: Requests in flight at once: about 900 of them one by one would take most of an hour.
WORKERS = 4
PLAN_COLUMNS = ["user_id", "recipe_id", "title", "roles_now", "roles_proposed", "p_dish", "p_component",
                "used_as_detected", "kind"]
SAMPLE_COLUMNS = [*PLAN_COLUMNS[:7], "roles_proposed_2", "p_dish_2", "p_component_2", *PLAN_COLUMNS[7:]]

Roles = Tuple[Role, ...]  # in ROLES order
#: How a set of roles is written in both kinds of file.
ROLES_BY_WORD: Dict[str, Roles] = {"": (), "dish": ("dish",), "component": ("component",), "dish+component": ROLES}


def word(roles: Roles) -> str:
    return "+".join(roles)


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanLine:
    user_id: str
    recipe_id: str
    title: str
    roles_now: Roles
    roles_proposed: Roles
    p_dish: str  # both empty for a cook's answer
    p_component: str
    used_as_detected: str  # this and kind as they were: what the old rule would move a tag by
    kind: str

    def row(self) -> List[str]:
        return [word(cell) if isinstance(cell, tuple) else cell for cell in astuple(self)]


@dataclass(frozen=True)
class Live:
    """What the database says of one recipe now; null is empty."""
    roles: Roles
    used_as: Optional[str]
    used_as_detected: str
    kind: str


class Record(NamedTuple):
    """One line of a results file. ``found`` and ``wrote`` are None where they do not apply."""
    recipe_id: str
    user_id: str
    state: str
    found: Optional[Roles]
    wrote: Optional[Roles]


class Decision(NamedTuple):
    action: str  # "write", or the state to record without writing
    roles: Optional[Roles] = None


STATES = ("begun", "done", "skipped", "gone", "rejudge")


def cooks_answer(used_as: Optional[str], recipe_id: str, repaired: Collection[str]) -> Optional[Role]:
    """The role a cook chose in the old editor, or None. The repair's own marks are not a cook's."""
    if used_as is None or (used_as == "component" and recipe_id in repaired):
        return None
    for role in ROLES:
        if used_as == role:
            return role
    raise ValueError(f"Recipe {recipe_id} has an unknown used_as {used_as!r}.")


def decide(line: PlanLine, live: Optional[Live], repaired: Collection[str]) -> Decision:
    """What applying one plan line does, for a recipe not yet begun."""
    if live is None:
        return Decision("gone")
    answer = cooks_answer(live.used_as, line.recipe_id, repaired)
    if answer is not None:
        return Decision("write", (answer,))
    if live.roles in (line.roles_now, line.roles_proposed):
        return Decision("write", line.roles_proposed)
    if (live.used_as_detected, live.kind) != (line.used_as_detected, line.kind):
        return Decision("rejudge")  # edited, so the old rule may have moved the tag
    return Decision("skipped")  # nothing else moves a tag: a cook used the new pills


def decide_undo(applied: Record, live: Optional[Live]) -> Decision:
    """What undoing one applied recipe does. Only tags that are still apply's own are put back."""
    if live is None:
        return Decision("gone")
    assert applied.found is not None and applied.wrote is not None  # read_results saw to it
    now, found, wrote = set(live.roles), set(applied.found), set(applied.wrote)
    if applied.state == "done":
        ours = now == wrote
    else:
        # Begun: apply was stopped somewhere on its way from found to wrote. It makes every add
        # before any drop, so on the way the recipe still holds all of found or already holds all
        # of wrote, and nothing from outside the two. Any other tags are a cook's.
        ours = now <= found | wrote and (found <= now or wrote <= now)
    return Decision("write", applied.found) if ours else Decision("skipped")


def rests_on(old: PlanLine, user_id: str, live: Live) -> bool:
    """Whether a judged line's reasons still hold, so ``plan --update`` can keep it unasked."""
    judged = bool(old.p_dish and old.p_component)  # else it was a cook's answer, since withdrawn
    return judged and (old.user_id, old.roles_now, old.used_as_detected, old.kind) == (
        user_id, live.roles, live.used_as_detected, live.kind)


def summarise(lines: Collection[PlanLine]) -> List[str]:
    changes = Counter(f"{word(line.roles_now) or 'none'} -> {word(line.roles_proposed)}"
                      for line in lines if line.roles_now != line.roles_proposed)
    return [*(f"{change}: {count}" for change, count in sorted(changes.items())),
            f"unchanged: {len(lines) - sum(changes.values())}",
            f"of all these, cooks' answers: {sum(not line.p_dish for line in lines)}"]


# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------

def read_csv(path: str, columns: Sequence[str], *, exact: bool = True) -> List[Dict[str, str]]:
    """The rows of a CSV with these columns, and no others when ``exact``. A byte order mark is allowed."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.reader(f, strict=True)
        header = next(reader, [])
        if header != list(columns) if exact else not set(columns) <= set(header):
            raise ValueError(f"{path} does not have the columns {', '.join(columns)}.")
        rows = []
        for cells in reader:
            if len(cells) != len(header):
                raise ValueError(f"Line {reader.line_num} of {path} has {len(cells)} cells, not {len(header)}.")
            rows.append(dict(zip(header, cells)))
    return rows


def write_csv(path: str, columns: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    """Written beside and moved into place, so a killed run leaves the last whole file."""
    part = f"{path}.part"
    with open(part, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([columns, *rows])
    os.replace(part, path)


def read_repaired(path: str) -> Set[str]:
    """The recipes the December repair marked Component. Refuses a file that names none."""
    rows = read_csv(path, ["recipe_id", "title", "decision", "old_yield_spec", "old_updated_at"], exact=False)
    repaired = {row["recipe_id"] for row in rows if row["decision"] == "Component"}
    if not repaired:
        raise ValueError(f"{path} has no Component row, so it is not the December repair's undo file.")
    return repaired


def read_plan(path: str) -> List[PlanLine]:
    lines: Dict[str, PlanLine] = {}
    for n, row in enumerate(read_csv(path, PLAN_COLUMNS), start=1):
        rid = row["recipe_id"]
        if not rid or not row["user_id"]:
            raise ValueError(f"Plan line {n} of {path} lacks an account or a recipe.")
        if rid in lines:
            raise ValueError(f"Plan line {n} of {path} is a second one for recipe {rid}.")
        now, proposed = ROLES_BY_WORD.get(row["roles_now"]), ROLES_BY_WORD.get(row["roles_proposed"])
        if now is None or not proposed:
            raise ValueError(f"Plan line {n} of {path} (recipe {rid}) has an unknown role, or proposes none.")
        lines[rid] = PlanLine(row["user_id"], rid, row["title"], now, proposed, row["p_dish"], row["p_component"],
                              row["used_as_detected"], row["kind"])
    return list(lines.values())


def _parse_record(raw: bytes) -> Record:
    entry = json.loads(raw)
    found, wrote = (None if entry[k] is None else ROLES_BY_WORD[entry[k]] for k in ("found", "wrote"))
    record = Record(entry["recipe_id"], entry["user_id"], entry["state"], found, wrote)
    if record.state not in STATES or not record.recipe_id or not record.user_id:
        raise ValueError("unknown state, or no recipe or account")
    if record.state in ("begun", "done") and (found is None or wrote is None):
        raise ValueError("does not say what was found and written")
    return record


def read_results(path: str) -> List[Record]:
    """Every record of a results file, oldest first.

    A line counts once its newline is on disk. A last line without one was cut off by a kill, before
    the write it announces, and is passed over; any other line that cannot be read is an error.
    """
    records = []
    for n, raw in enumerate(Path(path).read_bytes().split(b"\n")[:-1], start=1):
        try:
            records.append(_parse_record(raw))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Line {n} of {path} cannot be read ({type(exc).__name__}).") from None
    return records


def fold(records: Iterable[Record]) -> Dict[str, Record]:
    """Each recipe's last record, which is its state."""
    return {record.recipe_id: record for record in records}


class Results:
    """A results file being added to. ``record`` returns once the line is on disk."""

    def __init__(self, path: str) -> None:
        self.last = fold(read_results(path)) if os.path.exists(path) else {}
        self._path = path

    def __enter__(self) -> "Results":
        self._file = open(self._path, "ab")
        # Cut off a torn last line, or the next one would be joined to it and neither could be read.
        whole = Path(self._path).read_bytes().rfind(b"\n") + 1
        self._file.truncate(whole)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._file.close()

    def record(self, record: Record) -> None:
        entry = record._asdict()
        for name, roles in (("found", record.found), ("wrote", record.wrote)):
            entry[name] = None if roles is None else word(roles)
        self._file.write(json.dumps(entry).encode("utf-8") + b"\n")
        self._file.flush()
        os.fsync(self._file.fileno())
        self.last[record.recipe_id] = record


# ---------------------------------------------------------------------------
# Reading the library
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Account:
    user_id: str
    role_ids: Dict[Role, str]
    recipes: List[Dict[str, Any]]
    live: Dict[str, Live]
    blocked: Set[Tuple[str, Role]]  # (recipe, role) pairs that another account's link holds


def _kind(yield_spec: Any) -> str:
    if yield_spec is None:
        return ""
    # A spec that is not an object is malformed; the word still compares equal to itself.
    return str(yield_spec.get("kind") or "") if isinstance(yield_spec, Mapping) else "unreadable"


def load_account(sb: Any, user_id: str, *, bodies: bool) -> Account:
    """One account's recipes and its own Role links, as they are now. Raises without both Role rows."""
    rows = paged(lambda: sb.table("categories").select("id,key").eq("user_id", user_id)
                 .in_("key", list(ROLE_KEYS.values())))
    by_key = ids_by_key(rows)
    role_ids = {role: by_key[key] for role, key in ROLE_KEYS.items() if key in by_key}
    if len(role_ids) < len(ROLES):
        raise LookupError("it does not have both Role rows")
    columns = "id,title,used_as,used_as_detected,yield_spec" + (",ingredient_lines,direction_steps" if bodies else "")
    recipes = paged(lambda: sb.table("recipes").select(columns).eq("user_id", user_id))
    links = paged(lambda: sb.table("recipe_categories").select("id,recipe_id,category_id,user_id")
                  .in_("category_id", list(role_ids.values())))
    own = {(k["recipe_id"], k["category_id"]) for k in links if k["user_id"] == user_id}
    other = {(k["recipe_id"], k["category_id"]) for k in links if k["user_id"] != user_id}
    live = {
        r["id"]: Live(tuple(role for role in ROLES if (r["id"], role_ids[role]) in own),
                      r["used_as"], r["used_as_detected"] or "", _kind(r["yield_spec"]))
        for r in recipes
    }
    blocked = {(rid, role) for rid, cid in other for role in ROLES if role_ids[role] == cid}
    return Account(user_id, role_ids, recipes, live, blocked)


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
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: report it, do the other accounts
            log.error("account %s skipped: %s", uid, str(exc)[:300])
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


def judge_all(client: Any, recipes: Sequence[Dict[str, Any]]) -> Dict[str, RoleAnswer]:
    """The answers by recipe id. A batch that fails twice is listed and missing from them."""
    def ask_batch(batch: List[Dict[str, Any]]) -> List[RoleAnswer]:
        reason = ""
        for _attempt in (1, 2):
            try:
                return judge(client, batch)
            except (RuntimeError, ValueError, httpx.HTTPError) as exc:
                # Not the message: the service may quote the recipe back in it.
                reason = type(exc).__name__ + (f" {exc.code}" if isinstance(exc, DecisionsAPIError) else "")
        log.error("failed: not judged (%s): %s", reason, " ".join(r["id"] for r in batch))
        return []

    batches = chunked(list(recipes), BATCH_SIZE)
    with ThreadPoolExecutor(WORKERS) as pool:
        answered = list(pool.map(ask_batch, batches))
    return {r["id"]: a for batch, answers in zip(batches, answered) for r, a in zip(batch, answers)}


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

def _elsewhere(sb: Any, recipe_ids: Sequence[str]) -> Set[str]:
    """Which of these recipes exist at all."""
    found: Set[str] = set()
    for batch in chunked(list(recipe_ids), 100):  # the ids go in the URL
        found |= {r["id"] for r in sb.table("recipes").select("id").in_("id", batch).execute().data or []}
    return found


def _write_recipe(sb: Any, results: Results, account: Account, rid: str, found: Roles, target: Roles) -> bool:
    """Bring one recipe's tags to ``target``, recording it before and after. False when a write failed.

    ``found`` is what the undo puts back: on a recipe already begun, not the tags it has now.
    """
    uid, now = account.user_id, account.live[rid].roles
    add = [role for role in ROLES if role in target and role not in now]
    drop = [role for role in ROLES if role in now and role not in target]
    if any((rid, role) in account.blocked for role in add):
        # One link per recipe and category: the add would do nothing, and the drop would then
        # leave the recipe bare.
        log.error("failed: recipe %s: another account's link holds the tag to add", rid)
        return False
    begun = results.last.get(rid)
    if (add or drop) and begun is None:
        results.record(Record(rid, uid, "begun", found, target))
    try:
        for role in add:
            add_link(sb, uid, rid, account.role_ids[role])
        for role in drop:
            drop_link(sb, uid, rid, account.role_ids[role])
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: it stays begun, and the next run finishes it
        log.error("failed: recipe %s stays begun: %s", rid, str(exc)[:300])
        return False
    results.record(Record(rid, uid, "done", found, target))
    return True


def _settle(sb: Any, work: Mapping[str, Sequence[str]], results: Results,
            decision: Callable[[str, Optional[Live]], Decision]) -> int:
    """Take each account's recipes to a settled state, one account at a time."""
    failed: Counter[str] = Counter()
    before = len([r for r in results.last.values() if r.state != "begun"])
    left = {uid: [rid for rid in rids if rid not in results.last or results.last[rid].state == "begun"]
            for uid, rids in work.items()}
    settled: Counter[str] = Counter()
    for account in _loaded(sb, [uid for uid, rids in left.items() if rids], failed, bodies=False):
        uid, rids = account.user_id, left[account.user_id]
        elsewhere = _elsewhere(sb, [rid for rid in rids if rid not in account.live])
        for rid in rids:
            live, begun = account.live.get(rid), results.last.get(rid)
            if live is None and rid in elsewhere:
                log.error("failed: recipe %s is not account %s's; it is left alone", rid, uid)
                failed["recipes"] += 1
                continue
            if begun is not None and live is not None:
                # This run's own half-written recipe: finished as recorded, and not weighed again.
                target, found = begun.wrote, begun.found
            else:
                action, target = decision(rid, live)
                found = live.roles if live else None
                if action != "write":
                    results.record(Record(rid, uid, action, found, None))
                    settled[action] += 1
                    log.info("%s: recipe %s (account %s)", action, rid, uid)
                    continue
            assert found is not None and target is not None
            ok = _write_recipe(sb, results, account, rid, found, target)
            (settled if ok else failed)["done" if ok else "recipes"] += 1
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


def _open_results(path: str, known: Collection[Tuple[str, str]], source: str) -> Results:
    results = Results(path)
    strangers = [r.recipe_id for r in results.last.values() if (r.user_id, r.recipe_id) not in known]
    if strangers:
        raise ValueError(f"{path} belongs to another run: {source} does not hold {len(strangers)} of its recipes, "
                         f"{strangers[0]} among them.")
    return results


def _apply(args: argparse.Namespace, repaired: Set[str]) -> int:
    lines = {line.recipe_id: line for line in read_plan(args.plan)}
    pairs = [(line.user_id, line.recipe_id) for line in lines.values()]
    work = _by_account(pairs, args.user_id, args.plan)
    with _open_results(args.results, set(pairs), args.plan) as results:
        return _settle(supabase_client(), work, results, lambda rid, live: decide(lines[rid], live, repaired))


def _undo(args: argparse.Namespace) -> int:
    applied = {rid: r for rid, r in fold(read_results(args.results)).items() if r.state in ("done", "begun")}
    pairs = [(r.user_id, r.recipe_id) for r in applied.values()]
    work = _by_account(pairs, args.user_id, args.results)
    with _open_results(args.out, set(pairs), args.results) as results:
        return _settle(supabase_client(), work, results, lambda rid, live: decide_undo(applied[rid], live))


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
    undo = commands.add_parser("undo", help="Put back what an apply replaced, where no cook has changed it since.")
    undo.add_argument("--results", required=True, help="The apply's results file. It is only read.")
    undo.add_argument("--out", required=True, help="Where the undo keeps its own states.")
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
        return {"sample": _sample, "plan": _plan, "apply": _apply}[args.command](args, repaired)
    except (ValueError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == "__main__":
    raise SystemExit(main())
