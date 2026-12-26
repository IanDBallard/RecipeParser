"""Plan lines, results lines and CSV files for the tests of role_plan.py and judge_roles.py."""
from __future__ import annotations

import csv
import json
from typing import List, Optional

from scripts.role_plan import PlanLine

D, C, BOTH = ("dish",), ("component",), ("dish", "component")
REPAIR_COLUMNS = ["recipe_id", "title", "decision", "old_yield_spec", "old_updated_at"]


def plan_line(now=D, proposed=C, rid="r1", detected="dish", kind="servings", user="u1") -> PlanLine:
    return PlanLine(user, rid, "Stock", now, proposed, "0.1", "0.9", detected, kind)


def to_csv(path, header: List[str], rows: List[List[str]]) -> str:
    with open(path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([header, *rows])
    return str(path)


def json_line(rid="r1", state="done", found="dish", wrote: Optional[str] = "component", user="u1") -> str:
    return json.dumps({"recipe_id": rid, "user_id": user, "state": state, "found": found, "wrote": wrote}) + "\n"
