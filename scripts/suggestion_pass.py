"""
scripts/suggestion_pass.py -- what the operator passes that suggest something over existing libraries share
(find_variations.py): planning account by account, applying a plan, undoing it, and the command line. What
differs between them is one ``Kind``.

A pass asks the questions its finder asks after an import, and suggests nothing where there is a row already.
Each suggestion has a ``key``, the same in every run, by which its state is kept. Its state is on disk before
the write it announces, and each is read again just before it is written, since its cook may be using the app.

Titles and lines go only into the plan's CSV: most recipes belong to other households, so what is logged is
ids, counts and error names.
"""
from __future__ import annotations

import argparse
import logging
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from time import sleep
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    Generic,
    List,
    Literal,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    Self,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)

from recipeparser.adapters import error_log
from recipeparser.adapters.ai_gate import AiGate, NoAllowanceError
from recipeparser.adapters.suggestion_run import DATABASE_ERRORS, MODEL_ERRORS, is_usable
from recipeparser.config import VARIATIONS_WORKERS
from recipeparser.core.stages.categorize import chunked
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE
from recipeparser.decisions import DecisionsClient, error_name, is_refusal, may_pass
from scripts.category_links import paged, supabase_client
from scripts.results_file import (
    Parse,
    RefusedError,
    Results,
    fold,
    mark_undone,
    read_results,
    undone_by,
    unless_in_use,
    write_csv,
)

log = logging.getLogger("suggestion-pass")

#: Before the second try after an error that may pass by itself.
RETRY_PAUSE_SECS = 5.0
#: ``begun`` comes before a write, and the next run settles it; the others are settled.
STATES = ("begun", "done", "skipped", "gone")
#: What ``Kind.passed_over`` answers for a recipe that cannot be read: it is listed, and the run has failed.
FAILED = "failed"

#: The columns ``is_usable``, ``to_ask``, the questions and the choice of candidates need.
_RECIPE_COLUMNS = (
    "id,user_id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id"
)

Command = Literal["apply", "undo"]
Recipe = Mapping[str, Any]
T = TypeVar("T")


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------

class Answer(NamedTuple):
    """A suggestion's row as the database has it: a suggestion, or what the cook answered where the same table
    keeps the answers. Where another table does, ``state`` is always "suggested"."""
    other_id: str
    state: str


class Live(NamedTuple):
    """What the database says of one suggestion now."""
    both_there: bool  # the recipe and the one suggested for it, both the account's own
    answer: Optional[Answer]


Action = Literal["write", "done", "skipped", "gone"]  # "write", or the state to record without writing


def decide(other_id: str, live: Live, *, begun: bool) -> Action:
    """What applying one plan line does. ``begun``: an earlier run was stopped at this suggestion."""
    if not live.both_there:
        return "gone"
    if live.answer is None:
        return "write"
    if begun and live.answer == (other_id, "suggested"):
        return "done"  # that run's own row: written, not yet recorded
    return "skipped"


def decide_undo(other_id: str, live: Live, *, begun: bool) -> Action:
    """What undoing one applied line does. Only a suggestion that nobody has answered is taken back."""
    if not live.both_there:
        return "gone"
    if live.answer == (other_id, "suggested"):
        return "write"
    if begun and live.answer is None:
        return "done"  # an earlier run of this undo deleted it, and did not record it
    return "skipped"


# ---------------------------------------------------------------------------
# What differs between the passes
# ---------------------------------------------------------------------------

class Suggested(Protocol):
    """One line of a results file, a named tuple: the suggestion, and what became of it."""
    @property
    def key(self) -> str: ...
    @property
    def recipe_id(self) -> str: ...
    @property
    def user_id(self) -> str: ...
    @property
    def other_id(self) -> str: ...
    @property
    def state(self) -> str: ...
    def _replace(self, *, state: str) -> Self: ...


R = TypeVar("R", bound=Suggested)


class Planned(Protocol[R]):
    """One line of a plan."""
    def row(self) -> List[str]: ...

    def begun(self) -> R:
        """The record that announces its write."""


L = TypeVar("L", bound=Planned[Any])


@dataclass
class Library:
    """One account's recipes."""
    recipes: List[Dict[str, Any]]
    #: What tells that something has a row already: the ids the kind's ``passed_over`` looks for.
    taken: Set[str]
    #: The recipes still to be translated, for a kind that leaves them out.
    untranslated: Set[str] = field(default_factory=set)
    #: The recipes that can be offered, by source.
    by_source: Dict[str, List[Recipe]] = field(init=False)

    def __post_init__(self) -> None:
        self.by_source = {}
        for recipe in self.recipes:
            if recipe["source_key"] and is_usable(recipe, "ingredient_lines"):
                self.by_source.setdefault(recipe["source_key"], []).append(recipe)


class Found(NamedTuple, Generic[L]):
    """What came of up to ten recipes: the plan's lines, and what to add to the counts."""
    lines: List[L]
    tally: Mapping[str, int]


@dataclass(frozen=True)
class Kind(Generic[L, R]):
    """One pass: its questions, its files and its table."""

    description: str
    plan_help: str
    #: The first line of an apply's and an undo's results file, by which another script's is refused.
    file_of: Mapping[Command, str]
    plan_columns: Sequence[str]
    read_plan: Callable[[str], List[L]]
    parse: Parse[R]
    dump: Callable[[R], Mapping[str, Any]]
    #: One account's recipes, and what has a row already. Raises the database's own error.
    read_library: Callable[[Any, str], Library]
    #: Why a recipe is not asked about, as a word of the counts, or None to ask.
    passed_over: Callable[[Library, Recipe], Optional[str]]
    #: Asks the model about up to ten recipes. It handles the model's errors: what they cost is listed and counted.
    ask_ten: Callable[[Any, Sequence[Recipe], Library], Found[L]]
    #: The words of the counts, in the order they are logged. ``failed`` decides the exit code.
    counts: Sequence[str]
    #: What one suggestion is counted as when it is applied or undone.
    unit: str
    #: One suggestion as the database has it at this moment. Its row is read last.
    read_again: Callable[[Any, R], Live]
    #: Whether a row was added, or deleted. Neither touches a row that is not exactly the suggestion.
    insert: Callable[[Any, L], bool]
    delete: Callable[[Any, R], bool]


# ---------------------------------------------------------------------------
# plan
# ---------------------------------------------------------------------------

def _accounts(sb: Any, user_id: Optional[str]) -> List[str]:
    if user_id is not None:
        return [user_id]
    return sorted({r["user_id"] for r in paged(lambda: sb.table("recipes").select("id,user_id"))})


def read_recipes(sb: Any, user_id: str) -> List[Dict[str, Any]]:
    return paged(lambda: sb.table("recipes").select(_RECIPE_COLUMNS).eq("user_id", user_id))


def in_two_tries(request: Callable[[], T]) -> T:
    """The answer of one request, tried twice. Raises the second try's error."""
    try:
        return request()
    except MODEL_ERRORS as exc:
        if may_pass(exc):
            sleep(RETRY_PAUSE_SECS)
    return request()


def list_failed(recipes: Sequence[Recipe], what: str) -> None:
    log.error("failed: %s: %s", what, " ".join(r["id"] for r in recipes))


def judge_ten(
    ten: Sequence[Recipe], ask: Callable[[Sequence[Recipe]], Sequence[Tuple[bool, float]]], what: str,
) -> Dict[str, Tuple[bool, float]]:
    """``ask``'s answers, which it gives in order, by recipe id. A recipe with none is missing, and is listed."""
    def by_id(recipes: Sequence[Recipe]) -> Dict[str, Tuple[bool, float]]:
        return dict(zip((r["id"] for r in recipes), ask(recipes)))

    try:
        return in_two_tries(lambda: by_id(ten))
    except MODEL_ERRORS as exc:
        if len(ten) == 1 or not is_refusal(exc):
            list_failed(ten, f"{what} ({error_name(exc)})")
            return {}
    # Refused: one at a time, so the recipe at fault does not cost the others theirs, now and in every plan.
    answers: Dict[str, Tuple[bool, float]] = {}
    for n, recipe in enumerate(ten):
        try:
            answers.update(by_id([recipe]))
        except MODEL_ERRORS as exc:
            if not is_refusal(exc):
                # An outage now: asking for the rest would only add calls.
                list_failed(ten[n:], f"{what} ({error_name(exc)})")
                break
            list_failed([recipe], f"{what} ({error_name(exc)})")
    return answers


def _plan_account(client: Any, kind: Kind[L, R], library: Library, tally: Counter[str]) -> List[L]:
    """The plan's lines for one account, in the order of its recipes. Adds what it counts to ``tally``."""
    asked: List[Recipe] = []
    unreadable: List[Recipe] = []
    for recipe in library.recipes:
        why = kind.passed_over(library, recipe)
        if why is None:
            asked.append(recipe)
            continue
        tally[why] += 1
        if why == FAILED:
            unreadable.append(recipe)
    if unreadable:
        list_failed(unreadable, "the ingredients or directions are not a list, or there is no import time")
    with ThreadPoolExecutor(VARIATIONS_WORKERS) as pool:
        found = list(pool.map(lambda ten: kind.ask_ten(client, ten, library), chunked(asked, VARIATIONS_BATCH_SIZE)))
    tally["asked"] += len(asked)
    for ten in found:
        tally.update(ten.tally)
    return [line for ten in found for line in ten.lines]


def _plan(kind: Kind[L, R], args: argparse.Namespace) -> int:
    key = os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise SystemExit("GOOGLE_API_KEY must be set to plan: it asks the model.")
    client, sb = DecisionsClient(key), supabase_client()
    gate = AiGate(lambda: sb)
    lines: List[L] = []
    total: Counter[str] = Counter()
    for uid in _accounts(sb, args.user_id):
        try:
            if not gate.read_ai_allowed(uid):
                if args.user_id:
                    raise RefusedError(f"AI is off for account {uid}, so nothing is asked about it.")
                log.info("account %s: AI is off, nothing asked", uid)
                total["AI is off"] += 1
                continue
            library = kind.read_library(sb, uid)
        except (*DATABASE_ERRORS, NoAllowanceError) as exc:
            log.error("account %s skipped: %s", uid, error_log.error_name(exc))
            total["accounts"] += 1
            continue
        if args.user_id and not library.recipes:
            raise RefusedError(f"Account {uid} has no recipes.")
        tally: Counter[str] = Counter()
        lines += _plan_account(client, kind, library, tally)
        # After every account, so a run that dies loses at most one.
        unless_in_use(lambda: write_csv(args.out, kind.plan_columns, (line.row() for line in lines)))
        log.info("account %s: %s", uid, _counts(kind, tally))
        total += tally
    write_csv(args.out, kind.plan_columns, (line.row() for line in lines))
    log.info("PLAN %s: %d lines; %s; %d accounts left out, AI is off; %d accounts FAILED. "
             "Nothing was written to the database.",
             args.out, len(lines), _counts(kind, total), total["AI is off"], total["accounts"])
    return 1 if total[FAILED] or total["accounts"] else 0


def _counts(kind: Kind[L, R], tally: Mapping[str, int]) -> str:
    return ", ".join(f"{tally[name]} {name}" for name in kind.counts)


# ---------------------------------------------------------------------------
# apply and undo
# ---------------------------------------------------------------------------

def _named(record: Suggested) -> str:
    return f"recipe {record.recipe_id}" + ("" if record.key == record.recipe_id else f", id {record.key}")


def settle(sb: Any, kind: Kind[L, R], work: Sequence[R], results: Results[R], decision: Callable[..., Action],
           write: Callable[[R], bool]) -> int:
    """Take each suggestion of ``work``, given as the record that announces its write, to a settled state, from
    what the database has at that moment.

    ``write`` returns whether it changed a row: if not, the cook was faster, and the suggestion is ``skipped``.
    """
    before = sum(record.state != "begun" for record in results.last.values())
    settled: Counter[str] = Counter()
    failed = 0
    for wanted in work:
        last = results.last.get(wanted.key)
        if last is not None and last.state != "begun":
            continue
        try:
            state: str = decision(wanted.other_id, kind.read_again(sb, wanted), begun=last is not None)
            if state == "write":
                if last is None:
                    results.record(wanted)
                state = "done" if write(wanted) else "skipped"
        except DATABASE_ERRORS as exc:  # not recorded, or still begun: the next run takes it
            log.error("failed: %s is not settled: %s", _named(wanted), error_log.error_name(exc))
            failed += 1
            continue
        results.record(wanted._replace(state=state))
        settled[state] += 1
        if state != "done":
            log.info("%s: %s (account %s)", state, _named(wanted), wanted.user_id)
    log.info("%d settled before this run; now %s; %d %s FAILED.", before,
             ", ".join(f"{settled[state]} {state}" for state in STATES[1:]), failed, kind.unit)
    return 1 if failed else 0


def of_account(work: Sequence[R], user_id: Optional[str], path: str) -> List[R]:
    chosen = [wanted for wanted in work if user_id in (None, wanted.user_id)]
    if user_id is not None and not chosen:
        raise RefusedError(f"{path} holds nothing for account {user_id}.")
    return chosen


def open_results(kind: Kind[L, R], path: str, new: bool, command: Command, known: Collection[R],
                 source: str) -> Results[R]:
    """The results file, refused where it holds a suggestion that is not one of ``known``, all of them ``begun``."""
    results = Results(path, new=new, parse=kind.parse, dump=kind.dump, command=kind.file_of[command])
    strangers = [r.recipe_id for r in results.last.values() if r._replace(state="begun") not in known]
    if strangers:
        raise RefusedError(f"{path} belongs to another run: {source} does not hold {len(strangers)} of its "
                           f"suggestions, recipe {strangers[0]}'s among them.")
    return results


def _apply(kind: Kind[L, R], args: argparse.Namespace) -> int:
    lines = [(line.begun(), line) for line in kind.read_plan(args.plan)]
    planned, by_key = [begun for begun, _ in lines], {begun.key: line for begun, line in lines}
    work = of_account(planned, args.user_id, args.plan)
    results = open_results(kind, args.results, args.new, "apply", set(planned), args.plan)
    sb = supabase_client()
    with results:
        return settle(sb, kind, work, results, decide, lambda wanted: kind.insert(sb, by_key[wanted.key]))


def _undo(kind: Kind[L, R], args: argparse.Namespace) -> int:
    applied = [r._replace(state="begun")
               for r in fold(read_results(args.results, kind.parse, kind.file_of["apply"])).values()
               if r.state in ("done", "begun")]
    work = of_account(applied, args.user_id, args.results)
    own, earlier = Path(args.out).resolve(), undone_by(args.results, kind.parse, kind.file_of["apply"])
    if earlier is not None and Path(earlier) != own:
        raise RefusedError(f"{args.results} is already being undone with {earlier}; go on with that file.")
    results = open_results(kind, args.out, args.new, "undo", set(applied), args.results)
    sb = supabase_client()
    with results:
        if earlier is None:
            # Before the first delete. A resumed apply would write again after the undo, on suggestions
            # the undo has settled and would pass over when it is run again.
            mark_undone(args.results, str(own))
        return settle(sb, kind, work, results, decide_undo, lambda wanted: kind.delete(sb, wanted))


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------

def _parser(kind: Kind[L, R]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=kind.description)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--all-users", action="store_true", help="Every account.")
    who.add_argument("--user-id", help="One account.")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", help=kind.plan_help, description=kind.plan_help)
    plan.add_argument("--out", required=True, help="The plan CSV to write.")
    apply = commands.add_parser("apply", help="Write a plan's suggestions. Asks no model.")
    apply.add_argument("--plan", required=True, help="The plan CSV.")
    apply.add_argument("--results", required=True,
                       help="Where each suggestion's state is kept; give the same file again.")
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


def run(kind: Kind[L, R], argv: Optional[Sequence[str]]) -> int:
    """One command of the script whose ``kind`` it is; the exit code."""
    args = _parser(kind).parse_args(argv)
    _check(args)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # a line per request would bury what is listed
    try:
        return {"plan": _plan, "apply": _apply, "undo": _undo}[args.command](kind, args)
    except (RefusedError, FileNotFoundError) as exc:
        raise SystemExit(str(exc)) from None
