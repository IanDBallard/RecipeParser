"""The accuracy test for the tuned categories: ``measure_per_axis_tagging.py --set tuned``.

The set is ``tests/goldens/tuned_categories.json``: thirty recipes with the owner's agreed
answers. Each request offers one group over TAG_BATCH_SIZE recipes and its answer goes through
``filter_batch_result``, as ``RecatWorker._ask`` does it. The planning, scoring and report here
are apart from the model call, which is handed in. It reports; it decides nothing.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from recipeparser.config import GEMINI_MODEL
from recipeparser.core.stages.categorize import chunked, filter_batch_result
from recipeparser.core.stages.tag import TAG_BATCH_SIZE
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError

SET_PATH = Path(__file__).resolve().parents[1] / "tests" / "goldens" / "tuned_categories.json"

#: The cuisines an account already has, offered beside the new ones by an import and not scored.
STARTER_CUISINES = (
    "American", "British", "French", "Italian", "Mediterranean", "Mexican", "Middle Eastern", "Indian", "Asian",
)
#: Requests sent at a time. Each stands alone, so the order they answer in changes nothing.
SIDE_BY_SIDE = 4

CUISINE_PARENTS = {"Vietnamese": "Asian", "Filipino": "Asian"}

NESTED = "Diet (Vegan under Vegetarian)"
FLAT = "Diet (Vegan beside Vegetarian)"

#: Spec section 8 names these in rules of their own, or they are not suggestions at all.
NOT_SUGGESTIONS = ("Vegetarian", "Vegan", "Pescatarian", "Gluten-free", "Dairy-free")

#: ``(rows, {axis: tags}, parents) -> {row id: tags}``.
Categorize = Callable[[List[Dict[str, Any]], Dict[str, List[str]], Dict[str, str]], Dict[str, List[str]]]


@dataclass(frozen=True)
class Recipe:
    title: str
    ingredient_lines: Tuple[str, ...]
    direction_steps: Tuple[str, ...]
    fits: frozenset
    either: frozenset
    near_miss: Mapping[str, str]


@dataclass(frozen=True)
class TunedSet:
    measured: Dict[str, List[str]]
    recipes: List[Recipe]


@dataclass(frozen=True)
class Group:
    """One group as one request offers it. ``scored`` is the part of ``tags`` that is measured."""
    shape: str
    label: str
    axis: str
    tags: Tuple[str, ...]
    parents: Dict[str, str]
    scored: Tuple[str, ...]


@dataclass(frozen=True)
class Request:
    group: Group
    run: int
    batch: int
    recipes: Tuple[Recipe, ...]


@dataclass(frozen=True)
class Outcome:
    """``answers`` holds each recipe's tags, in order; None when the request failed twice."""
    request: Request
    answers: Optional[List[List[str]]]
    reason: str = ""


@dataclass
class Tally:
    """One category in one shape and layout, over the requests that were answered."""
    chances: int = 0  # fitting recipe x run
    found: int = 0
    not_wanted: int = 0  # recipe x run that should not get it
    misses: List[Tuple[str, int]] = field(default_factory=list)
    wrongs: List[Tuple[str, int]] = field(default_factory=list)

    @property
    def missed(self) -> int:
        return len(self.misses)

    @property
    def wrong(self) -> int:
        return len(self.wrongs)


Scores = Dict[Tuple[str, str], Dict[str, Tally]]


def load_set(path: Path = SET_PATH) -> TunedSet:
    data = json.loads(path.read_text(encoding="utf-8"))
    recipes = [
        Recipe(
            r["title"], tuple(r["ingredient_lines"]), tuple(r["direction_steps"]),
            frozenset(r["fits"]), frozenset(r.get("either", [])), r.get("near_miss", {}),
        )
        for r in data["recipes"]
    ]
    return TunedSet(data["measured"], recipes)


def groups(measured: Mapping[str, Sequence[str]], shape: str) -> List[Group]:
    """
    The groups ``shape`` asks about. ``import`` offers each group whole, as an import of an
    account that took every suggestion does. ``job`` offers only the new categories, as Tune
    Diet's own job does, for the two groups where that differs. ``both`` is one then the other.
    """
    scored = {t for tags in measured.values() for t in tags}

    def group(of: str, label: str, axis: str, tags: Sequence[str], parents: Dict[str, str]) -> Group:
        return Group(of, label, axis, tuple(tags), parents, tuple(t for t in tags if t in scored))

    diet = measured["Diet"]
    imported = [
        group("import", NESTED, "Diet", diet, {"Vegan": "Vegetarian"}),
        group("import", FLAT, "Diet", diet, {}),
        group("import", "Gluten-free", "Gluten-free", measured["Gluten-free"], {}),
        group("import", "Dairy-free", "Dairy-free", measured["Dairy-free"], {}),
        group("import", "Cuisine", "Cuisine", [*STARTER_CUISINES, *measured["Cuisine"]], CUISINE_PARENTS),
        group("import", "Equipment", "Equipment", measured["Equipment"], {}),
        group("import", "Occasion", "Occasion", measured["Occasion"], {}),
    ]
    job = [
        group("job", "Diet", "Diet", ["Pescatarian"], {}),
        group("job", "Cuisine", "Cuisine", measured["Cuisine"], CUISINE_PARENTS),
    ]
    return {"import": imported, "job": job, "both": imported + job}[shape]


def plan(recipes: Sequence[Recipe], asked: Sequence[Group], runs: int) -> List[Request]:
    """Every request to be sent: one per group, per batch, per run."""
    return [
        Request(group, run, number, tuple(batch))
        for run in range(1, runs + 1)
        for group in asked
        for number, batch in enumerate(chunked(recipes, TAG_BATCH_SIZE), start=1)
    ]


def send(request: Request, categorize: Categorize) -> Outcome:
    """Send one request, retrying it once. A used-up quota or a cancel stops the run."""
    group = request.group
    rows = [
        {
            "id": f"recipe-{i}",
            "title": r.title,
            "ingredient_lines": list(r.ingredient_lines),
            "direction_steps": list(r.direction_steps),
        }
        for i, r in enumerate(request.recipes, start=1)
    ]
    offered = {group.axis: list(group.tags)}
    reason = ""
    for _attempt in (1, 2):
        try:
            raw = categorize(rows, offered, group.parents)
            kept = filter_batch_result(raw, set(group.tags), offered, group.parents)
            return Outcome(request, [kept.get(row["id"], []) for row in rows])
        except (DailyQuotaExhaustedError, JobCancelledError):
            raise
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: reported by name, and the exit is 1
            reason = f"{type(exc).__name__}: {exc}"[:300]
    return Outcome(request, None, reason)


def send_all(
    requests: Sequence[Request], categorize: Categorize
) -> Tuple[List[Outcome], Optional[Exception]]:
    """
    Every request's outcome, in order, and what stopped the run early, if anything did. A
    used-up quota or a cancel sends nothing more, and the answers already paid for are kept.
    """
    outcomes: List[Outcome] = []
    with ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
        for few in chunked(requests, SIDE_BY_SIDE):
            stopped: Optional[Exception] = None
            for future in [pool.submit(send, request, categorize) for request in few]:
                try:
                    outcomes.append(future.result())
                except (DailyQuotaExhaustedError, JobCancelledError) as exc:
                    stopped = exc
            if stopped is not None:
                return outcomes, stopped
    return outcomes, None


def score(outcomes: Sequence[Outcome]) -> Scores:
    """Found, missed and wrongly given per category. A failed request counts for nothing."""
    scores: Scores = {}
    for outcome in outcomes:
        request = outcome.request
        group = request.group
        tallies = scores.setdefault((group.shape, group.label), {c: Tally() for c in group.scored})
        if outcome.answers is None:
            continue
        for recipe, given in zip(request.recipes, outcome.answers):
            for category, tally in tallies.items():
                if category in recipe.fits:
                    tally.chances += 1
                    if category in given:
                        tally.found += 1
                    else:
                        tally.misses.append((recipe.title, request.run))
                elif category not in recipe.either:
                    tally.not_wanted += 1
                    if category in given:
                        tally.wrongs.append((recipe.title, request.run))
    return scores


def _found(tally: Tally) -> str:
    percent = f"{100 * tally.found / tally.chances:.1f}%" if tally.chances else "no chances"
    return f"found {tally.found}/{tally.chances} ({percent})"


def _rule_lines(scores: Scores, wanted: Callable[[str], bool]) -> List[str]:
    lines = [
        f"   {shape}: {label}, {category}: {_found(t)}, wrongly given {t.wrong} of {t.not_wanted}"
        for (shape, label), tallies in scores.items()
        for category, t in tallies.items()
        if wanted(category)
    ]
    return lines or ["   not measured in this run"]


def _vegan_lines(scores: Scores) -> List[str]:
    lines = []
    nested, flat = scores.get(("import", NESTED)), scores.get(("import", FLAT))
    if nested and flat:
        under, beside = nested["Vegan"], flat["Vegan"]
        lines.append(
            f"   import: under Vegetarian wrongly given {under.wrong} of {under.not_wanted}, "
            f"beside it {beside.wrong} of {beside.not_wanted}"
        )
    if any(shape == "job" for shape, _label in scores):
        lines.append("   job: Vegan is not offered, so not measured")
    return lines


def report(outcomes: Sequence[Outcome]) -> str:
    scores = score(outcomes)
    lines: List[str] = []
    for (shape, label), tallies in scores.items():
        lines.append(f"\n== {shape}: {label}")
        for category, t in tallies.items():
            lines.append(
                f"  {category}: chances {t.chances}, found {t.found}, missed {t.missed}, "
                f"wrongly given {t.wrong} of {t.not_wanted}; {_found(t)}"
            )
            lines += [f"      missed: {title} (run {run})" for title, run in t.misses]
            lines += [f"      wrong: {title} (run {run})" for title, run in t.wrongs]

    lines.append("\n== Rules (spec section 8). The figures each needs; nothing is decided here.")
    lines.append("1. Gluten-free and Dairy-free are never given wrongly, and are found >= 90% of the time")
    lines += _rule_lines(scores, lambda c: c in ("Gluten-free", "Dairy-free"))
    lines.append("2. Pescatarian is never given wrongly, and is found >= 90% of the time")
    lines += _rule_lines(scores, lambda c: c == "Pescatarian")
    lines.append("3. Vegan under Vegetarian is wrongly given no more often than Vegan beside it")
    lines += _vegan_lines(scores)
    lines.append("4. Every other suggestion is found >= 90% of the time")
    lines += _rule_lines(scores, lambda c: c not in NOT_SUGGESTIONS)

    failed = [o for o in outcomes if o.answers is None]
    if failed:
        lines.append(f"\n== FAILED: {len(failed)} request(s). Their recipes are left out of the chances above.")
        for o in failed:
            r = o.request
            titles = "; ".join(recipe.title for recipe in r.recipes)
            lines.append(f"  {r.group.shape}: {r.group.label}, run {r.run}, batch {r.batch} ({titles}): {o.reason}")
    return "\n".join(lines)


def main(argv: Sequence[str], make_categorize: Callable[[], Categorize]) -> int:
    """Run the test. ``make_categorize`` is called once the arguments hold. 1 when a request failed."""
    parser = argparse.ArgumentParser(prog="measure_per_axis_tagging.py")
    parser.add_argument("--set", choices=["tuned"], required=True, dest="which")
    parser.add_argument("--runs", type=int, required=True)
    parser.add_argument("--shape", choices=["import", "job", "both"], default="import")
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # titles such as Bún Chả, on a redirected Windows console

    tuned = load_set()
    requests = plan(tuned.recipes, groups(tuned.measured, args.shape), args.runs)
    print(
        f"{len(requests)} requests will be sent to {GEMINI_MODEL} (shape {args.shape}, {args.runs} run(s)), "
        "plus one retry for each that fails.",
        flush=True,
    )
    categorize = make_categorize()
    outcomes, stopped = send_all(requests, categorize)
    print(report(outcomes))
    if stopped is not None:
        print(f"\n== STOPPED after {len(outcomes)} of {len(requests)} requests. The figures above are partial.")
        raise stopped
    return 1 if any(o.answers is None for o in outcomes) else 0
