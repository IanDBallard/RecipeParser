"""
How often, and how well, the prompt answers a measure: scored against USDA FoodData Central's household
portions (Cayenne's measure facts design, 2026-11-29). The truth file, tests/fixtures/measure_truth.json, is
grams per millilitre and grams per item, worked out in Cayenne through its own unit sizes, so nothing here
converts a volume. Nothing is written to a database: this script has no write path.

    python scripts/measure_benchmark.py calls                      how many calls a run of each kind makes
    python scripts/measure_benchmark.py run KIND --out DIR         ask the model (paid), three runs
    python scripts/measure_benchmark.py report DIR                 score the runs in DIR

"refine" is REFINE as it ships, with the measure rules, and "today" is REFINE without them, as it was when
they were written. Stored lines are asked by that frame too (measure facts design, *The backfill*), so it is
the only ask scored. Lines go 20 to a recipe with every kind in it, as REFINE's recipes are; ``--packing
apart`` puts the weight lines in recipes of their own, which was scored first. A run's file
holds the rules, batch, packing and truth it was run with, and ``report`` refuses one of another. A run
that stopped is marked partial and is never scored, and a run's file is never written over. ``run`` needs
GOOGLE_API_KEY. ``report`` needs today's pairs, which Cayenne's scripts/measure-truth.mjs works out
(``pairs today-*.json``).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from recipeparser import gemini  # noqa: E402
from recipeparser.config import GEMINI_MODEL  # noqa: E402
from recipeparser.core.measure_facts import check_facts  # noqa: E402
from recipeparser.models import RecipeExtraction  # noqa: E402

if TYPE_CHECKING:
    from recipeparser.core.rate_limiter import GlobalRateLimiter

TRUTH = ROOT / "tests" / "fixtures" / "measure_truth.json"
Kind = Literal["cup", "spoon", "item", "weight"]
#: What a run asks: REFINE without the measure rules, or with them, as it ships.
RUN_KINDS = ("today", "refine")
#: Lines in one recipe, and which of them share one.
BATCH = 20
PACKING = "mixed"  # every kind in the same batches, as REFINE's recipes are: what the record is of
APART = "weight lines apart"
PACKINGS = {"mixed": PACKING, "apart": APART}

KINDS: Tuple[Kind, ...] = ("cup", "spoon", "item", "weight")
#: How far from the truth is still right.
TOLERANCE: Mapping[str, float] = {"cup": 0.15, "spoon": 0.15, "weight": 0.15, "item": 0.25}
RUNS = 3
MEASURES_ANSWERED = 0.95
ITEMS_ANSWERED = 0.85
#: The flours a prompt that copies its wheat flour figure gets alike.
FLOURS = ("chickpea flour", "rice flour", "cornmeal")
#: A figure this near the wheat flour's is the same one. Cornmeal's true figure is under 2% from it.
SAME_FIGURE = 0.01
_EPS = 1e-9
SIZES = ("small", "medium", "large", "extra large")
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
        size_first = (row["form"], unit) if row["form"] in SIZES else (unit, row["form"])
        words = " ".join(w for w in (*size_first, row["food"]) if w)
        found.append(Case(len(found), f"2 {words}", unit, 2, "item", row["food"], row["g_each"]))
    best: Dict[Tuple[str, Optional[str]], Dict[str, Any]] = {}
    for row in truth["densities"]:  # a cup's figure is the surest of a food's, and is the one kept
        key = (row["food"], row["form"])
        if key not in best or (row["from"] == "cup" and best[key]["from"] != "cup"):
            best[key] = row
    for (food, form), row in best.items():
        words = " ".join(w for w in (form, food) if w)
        found.append(Case(len(found), f"100 g {words}", "g", 100, "weight", food, row["g_per_ml"]))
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
    if _answered(new, ("cup", "spoon", "weight")) < MEASURES_ANSWERED - _EPS:
        reasons.append("under 95% of weight and volume lines have a fact")
    if _answered(new, ("item",)) < ITEMS_ANSWERED - _EPS:
        reasons.append("under 85% of counted lines have a fact")
    if any(name not in flour for name in ("flour", *FLOURS)):
        reasons.append("a flour has no figure")
    elif all(abs(flour[name] - flour["flour"]) <= SAME_FIGURE * flour["flour"] for name in FLOURS):
        reasons.append("the three flours are all on the prompt's flour figure")
    return reasons


# ---------------------------------------------------------------------------
# Asking
# ---------------------------------------------------------------------------


def batches(asked: Sequence[Case], size: int) -> List[List[Case]]:
    """``asked`` in groups of at most ``size``, neighbours (the same food in two forms) kept apart."""
    count = -(-len(asked) // size)
    return [list(asked[n::count]) for n in range(count)]


def truth_hash() -> str:
    return hashlib.sha256(TRUTH.read_text(encoding="utf-8").encode("utf-8")).hexdigest()


def stamp(kind: str, packing: str = PACKING) -> Dict[str, Any]:
    """What a run of ``kind`` was run with; a score holds only for a run that matches."""
    return {
        "kind": kind,
        "model": GEMINI_MODEL,
        "rules": gemini.measure_hash() if kind == "refine" else None,
        "batch": BATCH,
        "packing": packing,
        "truth": truth_hash(),
    }


def packed(asked: Sequence[Case], packing: str = PACKING) -> List[List[Case]]:
    """The batches of a run: all the kinds together, or the weight lines apart from the rest."""
    if packing == PACKING:
        return batches(asked, BATCH)
    weight = [c for c in asked if c.kind == "weight"]
    rest = [c for c in asked if c.kind != "weight"]
    return [*batches(rest, BATCH), *batches(weight, BATCH)]


def _ask(kind: str, batch: Sequence[Case], client: Any) -> Any:
    """One call's answers, REFINE's ingredient rows; None when unreadable."""
    lines = [c.line for c in batch]
    try:
        measures = kind != "today"
        recipe = RecipeExtraction(name="Pantry", ingredients=lines, directions=["Put everything away."])
        schema = gemini.refine_measures_schema() if measures else gemini.refine_json_schema()
        response: Any = gemini._call_with_retry(
            client,
            model=GEMINI_MODEL,
            contents=gemini.build_refine_prompt(recipe, None, measures=measures),
            config={"response_mime_type": "application/json", "response_json_schema": schema},
            what="Measure benchmark",
        )
        rows = json.loads(response.text or "")["structured_ingredients"]
        if not isinstance(rows, list):
            raise TypeError("structured_ingredients is not a list")
        return rows
    except (ValueError, KeyError, TypeError) as exc:  # not JSON, or not the shape asked for
        print(f"  unreadable reply: {exc}")
        return None


def run(
    kind: str,
    client: Any,
    out: Path,
    asked: Sequence[Case],
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    packing: str = PACKING,
) -> None:
    """Ask every case once and write the replies; a run that stops writes what it has, marked partial."""
    done: List[Dict[str, Any]] = []
    if out.exists():
        raise FileExistsError(f"{out} is a run's file; runs are not written over")
    record: Dict[str, Any] = {
        **stamp(kind, packing),
        "date": datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
        "partial": True,
        "batches": done,
    }
    try:
        for batch in packed(asked, packing):
            if limiter is not None:
                limiter.wait_then_record_start()
            reply = _ask(kind, batch, client)
            done.append({"cases": [c.index for c in batch], "reply": reply})
        record["partial"] = False
    finally:
        out.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")


def answers(record: Mapping[str, Any], asked: Sequence[Case]) -> Dict[int, float]:
    """A new ask's figure for each case, through the fact checks; a dropped fact is no answer."""
    if record["partial"]:
        raise ValueError("a partial run is not scored")
    by_index = {c.index: c for c in asked}
    found: Dict[int, float] = {}
    for batch in record["batches"]:
        reply = batch["reply"]
        rows: Dict[int, Mapping[str, object]] = {}
        for row in reply or []:
            n = row.get("line_index") if isinstance(row, dict) else None
            if isinstance(n, int) and not isinstance(n, bool):
                rows.setdefault(n, gemini.read_measures(row))
        for n, raw in rows.items():
            if not 0 <= n < len(batch["cases"]):
                continue
            case = by_index[batch["cases"][n]]
            facts = check_facts(case.line, case.unit, case.amount, raw)
            figure = facts.g_each if case.kind == "item" else facts.g_per_ml
            if figure is not None:
                found[case.index] = figure
    return found


def held_out(asked: Sequence[Case]) -> List[Case]:
    """
    The half of the foods the pass mark is judged on: rules written after a run's misses were read
    are fitted to those foods. A food's lines are all in one half, for good.
    """
    return [c for c in asked if hashlib.sha256(f"measure-facts:{c.food}".encode()).digest()[0] % 2 == 0]


def flours(asked: Sequence[Case], runs: Sequence[Mapping[int, float]]) -> Dict[str, float]:
    """The mean figure the runs gave wheat flour and each of ``FLOURS``; one no run answered is left out."""
    found: Dict[str, float] = {}
    for case in asked:
        if case.food in ("flour", *FLOURS) and case.kind == "cup":
            given = [r[case.index] for r in runs if case.index in r]
            if given:
                found[case.food] = sum(given) / len(given)
    return found


def _read_run(folder: Path, name: str, asked: Sequence[Case], packing: str) -> Tuple[List[Case], Dict[int, float]]:
    """The cases one recorded run asked, and its figures by case."""
    path = folder / f"{name}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    if record["partial"]:
        raise ValueError(f"{path.name} is partial: not scored")
    now = stamp(record["kind"], packing)
    for key in ("rules", "batch", "packing", "truth"):
        if record.get(key) != now[key]:
            raise ValueError(f"{path.name} is of another {key}: not scored")
    by_index = {c.index: c for c in asked}
    mine = [by_index[n] for b in record["batches"] for n in b["cases"]]
    if record["kind"] != "today":
        return mine, answers(record, asked)
    pairs = json.loads(path.with_suffix(".pairs.json").read_text(encoding="utf-8"))
    return mine, {int(n): figure for n, figure in pairs.items()}


def report(folder: Path, asked: Sequence[Case], packing: str = PACKING) -> str:
    """The scores of the runs in ``folder`` (all of one ``packing``), like for like with today, and the verdict."""
    lines: List[str] = []
    given: Dict[str, List[Tuple[List[Case], Dict[int, float]]]] = {}
    for kind in RUN_KINDS:
        for path in sorted(folder.glob(f"{kind}-[0-9].json")):
            try:
                found = _read_run(folder, path.stem, asked, packing)
            except ValueError as exc:
                lines.append(str(exc))
            else:
                given.setdefault(kind, []).append(found)
    held = {c.index for c in held_out(asked)}
    held_scores: Dict[str, List[Dict[str, Score]]] = {}
    for title, half in (("all", {c.index for c in asked}), ("held out", held)):
        scores = {
            kind: [score([c for c in mine if c.index in half], figures) for mine, figures in runs]
            for kind, runs in given.items()
        }
        if title == "held out":
            held_scores = scores
        if scores:
            lines.append(f"-- {title}")
        for kind, runs in scores.items():
            for name in KINDS:
                if any(name not in r for r in runs):
                    continue
                right, spread_half = spread(runs, name)
                counts = " ".join(f"{r[name].answered}/{r[name].asked}" for r in runs)
                lines.append(f"{kind:<8} {name:<6} right {right:4.0%} +/- {spread_half:.0%}  answered {counts}")
        for name in ("cup", "spoon", "weight"):
            shares = _shares_where_today_answers(given, name, half)
            if shares:
                said = ", ".join(f"{kind} {share:.0%}" for kind, share in shares.items())
                lines.append(f"on the {name}s today answers: {said}")
    for kind, runs in held_scores.items():
        if kind != "today":
            reasons = passes(held_scores.get("today", []), runs, flours(asked, [f for _, f in given[kind]]))
            verdict = f"fails: {'; '.join(reasons)}" if reasons else "passes"
            lines.append(f"{kind} on the half held out: {verdict}")
    return "\n".join(lines)


def _shares_where_today_answers(
    given: Mapping[str, Sequence[Tuple[List[Case], Dict[int, float]]]], name: str, half: Any
) -> Dict[str, float]:
    """Of the lines today gave a figure, the share right by each kind, over every pairing of runs."""
    found: Dict[str, float] = {}
    for kind, runs in given.items():
        right: List[bool] = []
        for mine, theirs in given.get("today", []):
            # today's own share is each run's on what that run answered
            for figures in [theirs] if kind == "today" else [f for _, f in runs]:
                right += [
                    abs(figures[c.index] - c.truth) <= TOLERANCE[name] * c.truth + _EPS if c.index in figures else False
                    for c in mine
                    if c.kind == name and c.index in half and c.index in theirs
                ]
        if right:
            found[kind] = sum(right) / len(right)
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask and record the measure benchmark.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("calls")
    ask = commands.add_parser("run")
    ask.add_argument("kind", choices=RUN_KINDS)
    ask.add_argument("--out", type=Path, required=True)
    ask.add_argument("--runs", type=int, default=RUNS)
    ask.add_argument("--packing", choices=sorted(PACKINGS), default="mixed")
    scored = commands.add_parser("report")
    scored.add_argument("folder", type=Path)
    scored.add_argument("--packing", choices=sorted(PACKINGS), default="mixed")
    args = parser.parse_args()
    asked = cases(json.loads(TRUTH.read_text(encoding="utf-8")))
    if args.command == "calls":
        mixed, apart = len(packed(asked)), len(packed(asked, APART))
        print(f"a run of either kind: {mixed} calls mixed, {apart} calls apart, {len(asked)} lines")
        return 0

    if args.command == "report":
        print(report(args.folder, asked, PACKINGS[args.packing]))
        return 0

    from recipeparser import client as gemini_client  # noqa: PLC0415
    from recipeparser.core.rate_limiter import GlobalRateLimiter  # noqa: PLC0415

    if gemini_client is None:
        raise SystemExit("GOOGLE_API_KEY must be set.")
    args.out.mkdir(parents=True, exist_ok=True)
    for n in range(1, args.runs + 1):
        out = args.out / f"{args.kind}-{n}.json"
        run(args.kind, gemini_client, out, asked, limiter=GlobalRateLimiter(), packing=PACKINGS[args.packing])
        print(f"{out}: {len(asked)} lines asked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
