"""
scripts/reference_plan.py -- the files of scripts/find_references.py: the plan, and what a line of the results
file holds. No database and no model.

Both are kept by the suggestion's ``id``, made from the account, the recipe and the ingredient line, so two lines
of one recipe are settled each by itself. Only the plan holds the line's text.
"""
from __future__ import annotations

from dataclasses import astuple, dataclass
from typing import Any, Dict, List, Mapping, NamedTuple

from recipeparser.core.place_references import MAX_LINE_CHARS, reference_id
from scripts.results_file import RefusedError, read_csv
from scripts.suggestion_rules import STATES

PLAN_COLUMNS = ["user_id", "recipe_id", "title", "line", "target_id", "target_title", "p_recipe", "p_line", "p_target"]


@dataclass(frozen=True)
class PlanLine:
    user_id: str
    recipe_id: str
    title: str
    line: str  # the ingredient line, exactly as stored
    target_id: str
    target_title: str
    p_recipe: str
    p_line: str
    p_target: str

    def row(self) -> List[str]:
        return list(astuple(self))

    def begun(self) -> Record:
        return Record(self.recipe_id, self.user_id, reference_id(self.user_id, self.recipe_id, self.line),
                      self.target_id, "begun")


class Record(NamedTuple):
    """One line of a results file: the suggestion, and what became of it."""
    recipe_id: str
    user_id: str
    id: str
    target_id: str
    state: str

    @property
    def key(self) -> str:
        return self.id

    @property
    def other_id(self) -> str:
        return self.target_id


def read_plan(path: str) -> List[PlanLine]:
    lines: Dict[str, PlanLine] = {}
    for n, row in enumerate(read_csv(path, PLAN_COLUMNS), start=1):
        line = PlanLine(**row)
        if not (line.user_id and line.recipe_id and line.target_id):
            raise RefusedError(f"Plan line {n} of {path} lacks an account, a recipe or a target.")
        if not line.line.strip() or len(line.line) > MAX_LINE_CHARS:
            raise RefusedError(f"Plan line {n} of {path} has an ingredient line that is blank or too long.")
        if line.target_id == line.recipe_id:
            raise RefusedError(f"Plan line {n} of {path} names recipe {line.recipe_id} as its own target.")
        key = line.begun().key
        if key in lines:
            raise RefusedError(f"Plan line {n} of {path} is a second one for the same line of recipe {line.recipe_id}.")
        lines[key] = line
    return list(lines.values())


def parse_record(entry: Mapping[str, Any]) -> Record:
    record = Record(entry["recipe_id"], entry["user_id"], entry["id"], entry["target_id"], entry["state"])
    if record.state not in STATES or not all(record):
        raise ValueError("unknown state, or no recipe, account, id or target")
    return record


def dump_record(record: Record) -> Dict[str, Any]:
    return record._asdict()
