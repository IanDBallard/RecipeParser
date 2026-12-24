"""The accuracy test for the tuned categories: ``measure_per_axis_tagging.py --set tuned``.

The set is ``tests/goldens/tuned_categories.json``: thirty recipes with the owner's agreed
answers. Each request offers one group over TAG_BATCH_SIZE recipes and its answer goes through
``filter_batch_result``, as ``RecatWorker._ask`` does it. The planning, scoring and report here
are apart from the model call, which is handed in. It reports; it decides nothing.

Every answer is saved as it lands, one JSON line per request, with the tags as the model returned
them, so ``--rescore`` can print the report again without a paid call.
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from recipeparser import gemini
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.stages.categorize import chunked, filter_batch_result
from recipeparser.core.stages.tag import TAG_BATCH_SIZE
from recipeparser.core.taxonomy import axes_from_rows, parents_from_rows
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError

SET_PATH = Path(__file__).resolve().parents[1] / "tests" / "goldens" / "tuned_categories.json"

#: The starter tree's cuisines (Cayenne migration 20261210120200_planning_tree_migrate.sql), offered
#: beside the new ones by an import and not scored.
STARTER_CUISINES = (
    "American", "British", "French", "Italian", "Mediterranean", "Mexican", "Middle Eastern", "Indian", "Asian",
    "Chinese", "Japanese", "Thai", "Korean",
)
STARTER_PARENTS = {"Chinese": "Asian", "Japanese": "Asian", "Thai": "Asian", "Korean": "Asian"}
CUISINE_PARENTS = {"Vietnamese": "Asian", "Filipino": "Asian"}

#: Requests sent at a time. Each stands alone, so the order they answer in changes nothing.
SIDE_BY_SIDE = 4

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
    """
    ``answers`` holds each recipe's kept tags, in order; None when the request failed twice.
    ``raw`` holds the tags as returned (None for a recipe the reply left out), and ``unmatched``
    the reply's ids that name no row sent.
    """
    request: Request
    answers: Optional[List[List[str]]]
    reason: str = ""
    raw: Optional[List[Optional[List[str]]]] = None
    unmatched: Dict[str, List[str]] = field(default_factory=dict)


@dataclass
class Tally:
    """One category in one shape and layout, over the requests that were answered."""
    chances: int = 0  # fitting recipe x run
    found: int = 0
    not_wanted: int = 0  # recipe x run that should not get it
    optional: int = 0  # recipe x run where it is "either"
    misses: List[Tuple[str, int]] = field(default_factory=list)
    wrongs: List[Tuple[str, int]] = field(default_factory=list)
    optionals: List[Tuple[str, int]] = field(default_factory=list)  # "either", and given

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


def _as_an_import(axis: str, tags: Sequence[str], parents: Mapping[str, str]) -> Tuple[List[str], Dict[str, str]]:
    """``tags`` and their parents as the import reads them from category rows, so the order cannot drift."""
    rows = [{"id": "axis", "name": axis, "parent_id": None}]
    rows += [{"id": t, "name": t, "parent_id": parents.get(t, "axis")} for t in tags if t != axis]
    return axes_from_rows(rows)[axis], parents_from_rows(rows)


def _scored(measured: Mapping[str, Sequence[str]], tags: Sequence[str]) -> Tuple[str, ...]:
    """The measured categories among ``tags``, in the set's order."""
    return tuple(t for group in measured.values() for t in group if t in tags)


def groups(measured: Mapping[str, Sequence[str]], shape: str) -> List[Group]:
    """
    The groups ``shape`` asks about. ``import`` offers each group whole, as an import of an
    account that took every suggestion does. ``job`` offers only the new categories, as Tune
    Diet's own job does, for the two groups where that differs. ``both`` is one then the other.
    """

    def imported(label: str, axis: str, tags: Sequence[str], parents: Mapping[str, str]) -> Group:
        ordered, nested = _as_an_import(axis, tags, parents)
        return Group("import", label, axis, tuple(ordered), nested, _scored(measured, ordered))

    def job(axis: str, tags: Sequence[str], parents: Dict[str, str]) -> Group:
        return Group("job", axis, axis, tuple(tags), parents, _scored(measured, tags))

    diet = measured["Diet"]
    cuisines = [*STARTER_CUISINES, *measured["Cuisine"]]
    whole = [
        imported(NESTED, "Diet", diet, {"Vegan": "Vegetarian"}),
        imported(FLAT, "Diet", diet, {}),
        imported("Gluten-free", "Gluten-free", measured["Gluten-free"], {}),
        imported("Dairy-free", "Dairy-free", measured["Dairy-free"], {}),
        imported("Cuisine", "Cuisine", cuisines, {**STARTER_PARENTS, **CUISINE_PARENTS}),
        imported("Equipment", "Equipment", measured["Equipment"], {}),
        imported("Occasion", "Occasion", measured["Occasion"], {}),
    ]
    new = [
        job("Diet", ["Pescatarian"], {}),
        job("Cuisine", measured["Cuisine"], CUISINE_PARENTS),
    ]
    return {"import": whole, "job": new, "both": whole + new}[shape]


def plan(recipes: Sequence[Recipe], asked: Sequence[Group], runs: int) -> List[Request]:
    """Every request to be sent: one per group, per batch, per run."""
    return [
        Request(group, run, number, tuple(batch))
        for run in range(1, runs + 1)
        for group in asked
        for number, batch in enumerate(chunked(recipes, TAG_BATCH_SIZE), start=1)
    ]


def _row_id(shape: str, number: int, recipe: Recipe) -> str:
    """The import numbers a batch's rows (``tag._rows``); a job sends database ids, so fixed UUIDs."""
    if shape == "job":
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"tuned-categories/{recipe.title}"))
    return f"recipe-{number}"


def send(request: Request, categorize: Categorize) -> Outcome:
    """Send one request, retrying it once. A used-up quota or a cancel stops the run."""
    group = request.group
    rows = [
        {
            "id": _row_id(group.shape, i, r),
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
            sent = {row["id"] for row in rows}
            return Outcome(
                request,
                [kept.get(row["id"], []) for row in rows],
                raw=[raw.get(row["id"]) for row in rows],
                unmatched={key: tags for key, tags in raw.items() if key not in sent},
            )
        except (DailyQuotaExhaustedError, JobCancelledError):
            raise
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: reported by name, and the exit is 1
            reason = f"{type(exc).__name__}: {exc}"[:300]
    return Outcome(request, None, reason)


def send_all(
    requests: Sequence[Request], categorize: Categorize, save: Callable[[Outcome], None] = lambda _o: None
) -> Tuple[List[Outcome], Optional[Exception]]:
    """
    Every request's outcome, in order, and what stopped the run early, if anything did. A
    used-up quota or a cancel sends nothing more, and the answers already paid for are kept.
    ``save`` is called by the sending thread as each answer lands, so it must be thread-safe.
    """

    def one(request: Request) -> Outcome:
        outcome = send(request, categorize)
        save(outcome)
        return outcome

    outcomes: List[Outcome] = []
    with ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
        for few in chunked(requests, SIDE_BY_SIDE):
            stopped: Optional[Exception] = None
            for future in [pool.submit(one, request) for request in few]:
                try:
                    outcomes.append(future.result())
                except (DailyQuotaExhaustedError, JobCancelledError) as exc:
                    stopped = exc
            if stopped is not None:
                return outcomes, stopped
    return outcomes, None


def _line(outcome: Outcome) -> Dict[str, Any]:
    request = outcome.request
    group = request.group
    line: Dict[str, Any] = {
        "type": "request", "shape": group.shape, "label": group.label, "axis": group.axis,
        "run": request.run, "batch": request.batch, "offered": list(group.tags), "parents": group.parents,
    }
    if outcome.answers is None:
        line["recipes"] = [{"title": r.title} for r in request.recipes]
        line["failed"] = outcome.reason
    else:
        line["recipes"] = [
            {"title": r.title, "raw": raw, "kept": kept}
            for r, raw, kept in zip(request.recipes, outcome.raw, outcome.answers)
        ]
        line["unmatched"] = outcome.unmatched
    return line


class AnswerFile:
    """The saved answers: a header line, then a line per request, flushed as each is written."""

    def __init__(self, path: Path, header: Mapping[str, Any]) -> None:
        self._file = path.open("x", encoding="utf-8", newline="\n")  # "x": never over an earlier run
        self._lock = threading.Lock()
        self._write({"type": "header", **header})

    def _write(self, value: Mapping[str, Any]) -> None:
        text = json.dumps(value, ensure_ascii=False) + "\n"
        with self._lock:
            self._file.write(text)
            self._file.flush()

    def save(self, outcome: Outcome) -> None:
        self._write(_line(outcome))

    def __enter__(self) -> "AnswerFile":
        return self

    def __exit__(self, *_exc: object) -> None:
        self._file.close()


def _read_lines(path: Path) -> List[Dict[str, Any]]:
    """The file's lines. A last line cut off mid-write has no newline and is left out."""
    text = path.read_text(encoding="utf-8")
    complete = text[: text.rfind("\n") + 1]
    return [json.loads(line) for line in complete.splitlines()]


def rescore(path: Path, tuned: TunedSet) -> Tuple[Dict[str, Any], List[Request], List[Outcome]]:
    """
    A saved file's header, the requests its run planned, and its outcomes in that order, with the
    filter applied again to the raw tags and the answers taken from ``tuned`` as it is now.
    """
    lines = _read_lines(path)
    if not lines or lines[0].get("type") != "header":
        raise ValueError(f"{path} has no header line: it is not a saved run.")
    header = lines[0]
    planned = plan(tuned.recipes, groups(tuned.measured, header["shape"]), header["runs"])
    position = {(r.group.shape, r.group.label, r.run, r.batch): i for i, r in enumerate(planned)}
    by_title = {r.title: r for r in tuned.recipes}
    found: Dict[int, Outcome] = {}
    for line in lines[1:]:
        key = (line["shape"], line["label"], line["run"], line["batch"])
        if key not in position:
            raise ValueError(f"{path}: the run no longer plans the request {key}.")
        unknown = [r["title"] for r in line["recipes"] if r["title"] not in by_title]
        if unknown:
            raise ValueError(f"{path}: not in the golden set: {', '.join(unknown)}")
        tags = tuple(line["offered"])
        group = replace(
            planned[position[key]].group, tags=tags, parents=line["parents"], scored=_scored(tuned.measured, tags)
        )
        request = Request(group, line["run"], line["batch"], tuple(by_title[r["title"]] for r in line["recipes"]))
        if "failed" in line:
            found[position[key]] = Outcome(request, None, line["failed"])
            continue
        raw = [r["raw"] for r in line["recipes"]]
        returned = {str(i): tags_ for i, tags_ in enumerate(raw) if tags_ is not None}
        kept = filter_batch_result(returned, set(tags), {group.axis: list(tags)}, group.parents)
        answers = [kept.get(str(i), []) for i in range(len(raw))]
        found[position[key]] = Outcome(request, answers, raw=raw, unmatched=line["unmatched"])
    return header, planned, [found[i] for i in sorted(found)]


def _key(request: Request) -> Tuple[str, str]:
    return request.group.shape, request.group.label


def score(outcomes: Sequence[Outcome], planned: Sequence[Request] = ()) -> Scores:
    """
    Found, missed and wrongly given per category. A failed request counts for nothing. Every
    group in ``planned`` has its tallies, answered or not.
    """
    scores: Scores = {}
    for request in [*planned, *(o.request for o in outcomes)]:
        scores.setdefault(_key(request), {c: Tally() for c in request.group.scored})
    for outcome in outcomes:
        request = outcome.request
        if outcome.answers is None:
            continue
        for recipe, given in zip(request.recipes, outcome.answers):
            for category, tally in scores[_key(request)].items():
                if category in recipe.fits:
                    tally.chances += 1
                    if category in given:
                        tally.found += 1
                    else:
                        tally.misses.append((recipe.title, request.run))
                elif category in recipe.either:
                    tally.optional += 1
                    if category in given:
                        tally.optionals.append((recipe.title, request.run))
                else:
                    tally.not_wanted += 1
                    if category in given:
                        tally.wrongs.append((recipe.title, request.run))
    return scores


def _found(tally: Tally) -> str:
    percent = f"{100 * tally.found / tally.chances:.1f}%" if tally.chances else "no chances"
    return f"found {tally.found}/{tally.chances} ({percent})"


def _wrong(tally: Tally) -> str:
    if not tally.not_wanted:
        return "wrongly given: no recipe to judge it on"
    return f"wrongly given {tally.wrong} of {tally.not_wanted}"


#: (shape, label) -> (requests answered, requests planned).
Coverage = Dict[Tuple[str, str], Tuple[int, int]]


def _partial(coverage: Coverage, key: Tuple[str, str]) -> str:
    answered, planned = coverage[key]
    return "" if answered == planned else f" (partial: {answered} of {planned} requests answered)"


def _rule_lines(scores: Scores, coverage: Coverage, wanted: Callable[[str], bool]) -> List[str]:
    lines = []
    for (shape, label), tallies in scores.items():
        for category, t in tallies.items():
            if not wanted(category):
                continue
            figures = "not measured"
            if coverage[(shape, label)][0]:
                figures = f"{_found(t)}, {_wrong(t)}{_partial(coverage, (shape, label))}"
            lines.append(f"   {shape}: {label}, {category}: {figures}")
    return lines or ["   not measured in this run"]


def _vegan_answers(outcomes: Sequence[Outcome], label: str) -> Dict[Tuple[int, str], Tuple[Recipe, bool]]:
    """(run, title) -> the recipe and whether it was called Vegan, in one Diet layout."""
    return {
        (o.request.run, recipe.title): (recipe, "Vegan" in given)
        for o in outcomes
        if _key(o.request) == ("import", label) and o.answers is not None
        for recipe, given in zip(o.request.recipes, o.answers)
    }


def _vegan_figures(answers: Mapping[Tuple[int, str], Tuple[Recipe, bool]], pairs: Sequence[Tuple[int, str]]) -> str:
    fitting = [answers[p][1] for p in pairs if "Vegan" in answers[p][0].fits]
    others = [answers[p][1] for p in pairs if "Vegan" not in answers[p][0].fits | answers[p][0].either]
    return f"wrongly given {sum(others)} of {len(others)}, found {sum(fitting)}/{len(fitting)}"


def _vegan_lines(outcomes: Sequence[Outcome], planned: Sequence[Request]) -> List[str]:
    """Rule 3, over only the (run, recipe) pairs that both Diet layouts answered."""
    lines = []
    asked = sum(len(r.recipes) for r in planned if _key(r) == ("import", NESTED))
    if asked:
        under, beside = _vegan_answers(outcomes, NESTED), _vegan_answers(outcomes, FLAT)
        pairs = sorted(under.keys() & beside.keys())
        if not pairs:
            lines.append("   import: not measured, no recipe was answered in both layouts")
        else:
            note = "" if len(pairs) == asked else f" (partial: {len(pairs)} of {asked} recipe answers compared)"
            lines.append(
                f"   import: under Vegetarian {_vegan_figures(under, pairs)}; "
                f"beside it {_vegan_figures(beside, pairs)}{note}"
            )
    if any(r.group.shape == "job" for r in planned):
        lines.append("   job: Vegan is not offered, so not measured")
    return lines


def report(outcomes: Sequence[Outcome], planned: Sequence[Request]) -> str:
    """The figures for ``outcomes``, marked as partial wherever a ``planned`` request has no answer."""
    scores = score(outcomes, planned)
    expected = Counter(_key(r) for r in planned)
    answered = Counter(_key(o.request) for o in outcomes if o.answers is not None)
    coverage = {key: (answered[key], expected[key]) for key in scores}
    lines: List[str] = []
    for (shape, label), tallies in scores.items():
        lines.append(f"\n== {shape}: {label}")
        for category, t in tallies.items():
            if not coverage[(shape, label)][0]:
                lines.append(f"  {category}: not measured")
                continue
            lines.append(
                f"  {category}: chances {t.chances}, found {t.found}, missed {t.missed}, "
                f"{_wrong(t)}; {_found(t)}{_partial(coverage, (shape, label))}"
            )
            lines += [f"      missed: {title} (run {run})" for title, run in t.misses]
            lines += [f"      wrong: {title} (run {run})" for title, run in t.wrongs]
            given = f"also given to {len(t.optionals)} of {t.optional} optional"
            lines.append(f"      {given if t.optional else 'no optional recipe'}")
            lines += [f"      optional, given: {title} (run {run})" for title, run in t.optionals]

    lines.append("\n== Rules (spec section 8). The figures each needs; nothing is decided here.")
    lines.append("1. Gluten-free and Dairy-free are never given wrongly, and are found >= 90% of the time")
    lines += _rule_lines(scores, coverage, lambda c: c in ("Gluten-free", "Dairy-free"))
    lines.append("2. Pescatarian is never given wrongly, and is found >= 90% of the time")
    lines += _rule_lines(scores, coverage, lambda c: c == "Pescatarian")
    lines.append("3. Vegan under Vegetarian is wrongly given no more often than Vegan beside it")
    lines += _vegan_lines(outcomes, planned)
    lines.append("4. Every other suggestion is found >= 90% of the time")
    lines += _rule_lines(scores, coverage, lambda c: c not in NOT_SUGGESTIONS)

    failed = [o for o in outcomes if o.answers is None]
    if failed:
        lines.append(f"\n== FAILED: {len(failed)} request(s). Their recipes are left out of the chances above.")
        for o in failed:
            r = o.request
            titles = "; ".join(recipe.title for recipe in r.recipes)
            lines.append(f"  {r.group.shape}: {r.group.label}, run {r.run}, batch {r.batch} ({titles}): {o.reason}")
    got = sum(answered.values())
    if got < len(planned):
        lines.append(
            f"\n== PARTIAL: {got} of {len(planned)} requests answered "
            f"({len(failed)} failed, {len(planned) - len(outcomes)} with no answer at all)."
        )
    return "\n".join(lines)


def _arguments(argv: Sequence[str]) -> Tuple[argparse.ArgumentParser, argparse.Namespace]:
    parser = argparse.ArgumentParser(prog="measure_per_axis_tagging.py")
    parser.add_argument("--set", choices=["tuned"], dest="which")
    parser.add_argument("--runs", type=int)
    parser.add_argument("--shape", choices=["import", "job", "both"])
    parser.add_argument("--out", type=Path, help="where to save the answers; must not exist")
    parser.add_argument("--rescore", type=Path, help="print the report from a saved file; sends nothing")
    args = parser.parse_args(argv)
    if args.rescore is not None:
        if args.runs is not None or args.shape is not None or args.out is not None:
            parser.error("--rescore takes no --runs, --shape or --out")
    elif args.which is None or args.runs is None:
        parser.error("--set and --runs are required")
    elif args.runs < 1:
        parser.error("--runs must be at least 1")
    return parser, args


def main(argv: Sequence[str], make_categorize: Callable[[], Categorize]) -> int:
    """
    Run the test, or re-score a saved run. ``make_categorize`` is called only for a run, once the
    arguments hold. 1 when a request has no answer.
    """
    parser, args = _arguments(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # titles such as Bún Chả, on a redirected Windows console

    tuned = load_set()
    if args.rescore is not None:
        header, planned, outcomes = rescore(args.rescore, tuned)
        print(
            f"Re-scored {args.rescore}: {header['model']} at thinking level {header['thinking_level']}, "
            f"{header['date']}, shape {header['shape']}, {header['runs']} run(s). Nothing was sent."
        )
        print(report(outcomes, planned))
        return 0 if sum(o.answers is not None for o in outcomes) == len(planned) else 1

    shape = args.shape or "import"
    requests = plan(tuned.recipes, groups(tuned.measured, shape), args.runs)
    date = utc_timestamp()
    path = args.out or Path(f"tuned-{shape}-{date.replace(':', '').replace('+0000', 'Z')}.jsonl")
    if path.exists():
        parser.error(f"{path} already exists")
    print(
        f"{len(requests)} requests will be sent to {gemini.GEMINI_MODEL} at thinking level "
        f"{gemini.THINKING_LEVEL} (shape {shape}, {args.runs} run(s)), plus one retry for each that fails.",
        flush=True,
    )
    categorize = make_categorize()
    header = {
        "model": gemini.GEMINI_MODEL, "thinking_level": gemini.THINKING_LEVEL, "date": date,
        "runs": args.runs, "shape": shape,
    }
    with AnswerFile(path, header) as answers:  # opened before the first request: a bad path costs nothing
        print(f"Saving every answer to {path.resolve()}", flush=True)
        outcomes, stopped = send_all(requests, categorize, answers.save)
    print(report(outcomes, requests))
    if stopped is not None:
        print(f"\n== STOPPED after {len(outcomes)} of {len(requests)} requests. The figures above are partial.")
        raise stopped
    return 1 if any(o.answers is None for o in outcomes) else 0
