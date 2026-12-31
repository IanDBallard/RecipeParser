"""
scripts/variation_plan.py -- the files of scripts/find_variations.py: the plan, and what a line of the results
file holds. No database and no model.
"""
from __future__ import annotations

from dataclasses import astuple, dataclass
from typing import Any, Dict, List, Mapping, NamedTuple

from scripts.results_file import RefusedError, read_csv
from scripts.suggestion_rules import STATES

PLAN_COLUMNS = ["user_id", "recipe_id", "title", "original_id", "original_title", "p_variation", "p_original"]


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

    def begun(self) -> Record:
        return Record(self.recipe_id, self.user_id, "begun", self.original_id)


class Record(NamedTuple):
    """One line of a results file: the suggestion, and what became of it."""
    recipe_id: str
    user_id: str
    state: str
    original_id: str

    @property
    def key(self) -> str:
        return self.recipe_id

    @property
    def other_id(self) -> str:
        return self.original_id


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


def parse_record(entry: Mapping[str, Any]) -> Record:
    record = Record(entry["recipe_id"], entry["user_id"], entry["state"], entry["original_id"])
    if record.state not in STATES or not (record.recipe_id and record.user_id and record.original_id):
        raise ValueError("unknown state, or no recipe, account or original")
    return record


def dump_record(record: Record) -> Dict[str, Any]:
    return record._asdict()
