"""
How often, and how well, the prompt answers a measure: scored against USDA FoodData Central's household
portions (Cayenne's measure facts design, 2026-11-29). The truth file, tests/fixtures/measure_truth.json, is
grams per millilitre and grams per item, worked out in Cayenne through its own unit sizes, so nothing here
converts a volume. Nothing is written to a database: this script has no write path.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

Kind = Literal["cup", "spoon", "item"]

KINDS: Tuple[Kind, ...] = ("cup", "spoon", "item")
#: How far from the truth is still right.
TOLERANCE: Mapping[str, float] = {"cup": 0.15, "spoon": 0.15, "item": 0.25}
RUNS = 3
ITEMS_RIGHT = 0.80
MEASURES_ANSWERED = 0.95
ITEMS_ANSWERED = 0.85
#: The flours a prompt that copies its wheat flour figure gets alike.
FLOURS = ("chickpea flour", "rice flour", "cornmeal")
#: A figure this near the wheat flour's is the same one. Cornmeal's true figure is under 2% from it.
SAME_FIGURE = 0.01
_EPS = 1e-9
_PLURALS = {"leaf": "leaves", "half": "halves", "loaf": "loaves", "bunch": "bunches"}


@dataclass(frozen=True)
class Case:
    """One line to ask about, and its true grams per millilitre or grams of one."""

    index: int
    line: str
    unit: Optional[str]
    amount: float
    kind: Kind
    food: str
    truth: float


@dataclass(frozen=True)
class Score:
    """Of one kind of line: how many were asked, got a figure, and got a right one."""

    kind: str
    asked: int
    answered: int
    right: int


def cases(truth: Mapping[str, Any]) -> List[Case]:
    """The truth file's rows as ingredient lines, in its order."""
    found: List[Case] = []
    for row in truth["densities"]:
        words = " ".join(w for w in (row["form"], row["food"]) if w)
        kind: Kind = "cup" if row["from"] == "cup" else "spoon"
        found.append(Case(len(found), f"1 {row['from']} {words}", row["from"], 1, kind, row["food"], row["g_per_ml"]))
    for row in truth["items"]:
        word = row["count_word"]
        unit = _PLURALS.get(word, f"{word}s") if word else None
        words = " ".join(w for w in (unit, row["form"], row["food"]) if w)
        found.append(Case(len(found), f"2 {words}", unit, 2, "item", row["food"], row["g_each"]))
    return found


def score(asked: Sequence[Case], answers: Mapping[int, float]) -> Dict[str, Score]:
    """One run's scores by kind; a case with no answer is wrong."""
    found: Dict[str, Score] = {}
    for kind in KINDS:
        mine = [c for c in asked if c.kind == kind]
        got = [(c, answers[c.index]) for c in mine if c.index in answers]
        if mine:
            right = sum(abs(a - c.truth) <= TOLERANCE[kind] * c.truth + _EPS for c, a in got)
            found[kind] = Score(kind, len(mine), len(got), right)
    return found


def spread(runs: Sequence[Mapping[str, Score]], kind: str) -> Tuple[float, float]:
    """The share right, as the runs' mean and half the range between them."""
    shares = [r[kind].right / r[kind].asked for r in runs]
    return sum(shares) / len(shares), (max(shares) - min(shares)) / 2


def _answered(runs: Sequence[Mapping[str, Score]], kinds: Sequence[str]) -> float:
    scores = [r[k] for r in runs for k in kinds]
    return sum(s.answered for s in scores) / sum(s.asked for s in scores)


def passes(
    today: Sequence[Mapping[str, Score]], new: Sequence[Mapping[str, Score]], flour: Mapping[str, float]
) -> List[str]:
    """
    Why the new prompt fails the pass mark; empty is a pass. ``flour`` holds the new prompt's figure
    for wheat "flour" and for each of ``FLOURS``.
    """
    runs = [*today, *new]
    asked = {k: max((r[k].asked for r in runs if k in r), default=0) for k in KINDS}
    if any(k not in r or r[k].asked != asked[k] for r in runs for k in KINDS):
        return ["a run is partial"]
    if len(today) < RUNS or len(new) < RUNS:
        return ["three runs of each are needed"]
    reasons: List[str] = []
    for kind in ("cup", "spoon"):
        was, was_half = spread(today, kind)
        now, now_half = spread(new, kind)
        if now - was <= max(was_half, now_half) + _EPS:
            reasons.append(f"{kind}s are no better than today's beyond the spread")
    if spread(new, "item")[0] < ITEMS_RIGHT - _EPS:
        reasons.append("under 80% of items are right")
    if _answered(new, ("cup", "spoon")) < MEASURES_ANSWERED - _EPS:
        reasons.append("under 95% of weight and volume lines have a fact")
    if _answered(new, ("item",)) < ITEMS_ANSWERED - _EPS:
        reasons.append("under 85% of counted lines have a fact")
    if any(name not in flour for name in ("flour", *FLOURS)):
        reasons.append("a flour has no figure")
    elif all(abs(flour[name] - flour["flour"]) <= SAME_FIGURE * flour["flour"] for name in FLOURS):
        reasons.append("the three flours are all on the prompt's flour figure")
    return reasons
