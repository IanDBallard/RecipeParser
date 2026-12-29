"""
scripts/variation_plan.py -- the rules and the files of scripts/find_variations.py: what applying or
undoing one suggestion does, the plan, and what a line of the results file holds. No database and no model.
"""
from __future__ import annotations

from dataclasses import astuple, dataclass
from typing import Any, Dict, List, Literal, Mapping, NamedTuple, Optional

from scripts import results_file
from scripts.results_file import RefusedError, read_csv

PLAN_COLUMNS = ["user_id", "recipe_id", "title", "original_id", "original_title", "p_variation", "p_original"]
#: ``begun`` comes before a write, and the next run settles it; the others are settled.
STATES = ("begun", "done", "skipped", "gone")
#: Whose results file it is: its first line says so, for the records of the two are alike.
Command = Literal["apply", "undo"]


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanLine:
    user_id: str
    recipe_id: str
    title: str
    original_id: str
    original_title: str
    p_variation: str
    p_original: str

    def row(self) -> List[str]:
        return list(astuple(self))


class Record(NamedTuple):
    """One line of a results file: the suggestion, and what became of it."""
    recipe_id: str
    user_id: str
    state: str
    original_id: str


class Answer(NamedTuple):
    """A recipe's ``recipe_variations`` row: a suggestion, or what the cook answered."""
    original_id: str
    state: str


class Live(NamedTuple):
    """What the database says of one suggestion now."""
    both_there: bool  # the recipe and its original, both the account's own
    answer: Optional[Answer]


Action = Literal["write", "done", "skipped", "gone"]  # "write", or the state to record without writing


def decide(original_id: str, live: Live, *, begun: bool) -> Action:
    """What applying one plan line does. ``begun``: an earlier run was stopped at this recipe."""
    if not live.both_there:
        return "gone"
    if live.answer is None:
        return "write"
    if begun and live.answer == (original_id, "suggested"):
        return "done"  # that run's own row: written, not yet recorded
    return "skipped"


def decide_undo(original_id: str, live: Live, *, begun: bool) -> Action:
    """What undoing one applied line does. Only a suggestion that nobody has answered is taken back."""
    if not live.both_there:
        return "gone"
    if live.answer == (original_id, "suggested"):
        return "write"
    if begun and live.answer is None:
        return "done"  # an earlier run of this undo deleted it, and did not record it
    return "skipped"


# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------

def read_plan(path: str) -> List[PlanLine]:
    lines: Dict[str, PlanLine] = {}
    for n, row in enumerate(read_csv(path, PLAN_COLUMNS), start=1):
        line = PlanLine(**row)
        if not (line.user_id and line.recipe_id and line.original_id):
            raise RefusedError(f"Plan line {n} of {path} lacks an account, a recipe or an original.")
        if line.original_id == line.recipe_id:
            raise RefusedError(f"Plan line {n} of {path} names recipe {line.recipe_id} as its own original.")
        if line.recipe_id in lines:
            raise RefusedError(f"Plan line {n} of {path} is a second one for recipe {line.recipe_id}.")
        lines[line.recipe_id] = line
    return list(lines.values())


def _parse_record(entry: Mapping[str, Any]) -> Record:
    record = Record(entry["recipe_id"], entry["user_id"], entry["state"], entry["original_id"])
    if record.state not in STATES or not (record.recipe_id and record.user_id and record.original_id):
        raise ValueError("unknown state, or no recipe, account or original")
    return record


def _dump_record(record: Record) -> Dict[str, Any]:
    return record._asdict()


def read_results(path: str, command: Command) -> List[Record]:
    return results_file.read_results(path, _parse_record, command)


def undone_by(path: str) -> Optional[str]:
    """The undo file of the undo that has been run on this apply's results file, or None."""
    return results_file.undone_by(path, _parse_record, "apply")


class Results(results_file.Results[Record]):
    """This script's results file being added to."""

    def __init__(self, path: str, *, new: bool, command: Command) -> None:
        super().__init__(path, new=new, parse=_parse_record, dump=_dump_record, command=command)
