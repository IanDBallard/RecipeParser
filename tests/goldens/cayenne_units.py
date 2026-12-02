"""The unit words Cayenne's registry parses (imperial measures spec, Testing).

REFINE writes a recipe's unit as the writer's word; Cayenne renders it only if units.ts knows it.
tests/fixtures/unit_kinds.json holds them, and Cayenne's CI compares it with units.ts (measure facts design, P3).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Set

_UNIT_KINDS = Path(__file__).resolve().parents[1] / "fixtures" / "unit_kinds.json"


def known_unit_words() -> Set[str]:
    """Every unit word in the fixture."""
    data = json.loads(_UNIT_KINDS.read_text(encoding="utf-8"))
    return {*data["volume"], *data["weight"]}


def normalise(unit: str) -> str:
    """As units.ts normalise(): lower-cased, trimmed, inner spaces collapsed, one trailing full stop dropped."""
    return re.sub(r"\.$", "", re.sub(r"\s+", " ", unit.lower().strip()))
