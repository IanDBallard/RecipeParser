"""
On demand: ask about the 192 recipes of the trial of 2026-12-31 as the finder of place references does, and hold what
it suggests to the labels of that trial (Cayenne's references by place design, section 7).

It asks the finder's own three questions (recipeparser/core/place_references.py), ten recipes to the first, each
request in two tries. It is NOT a test: it calls Google's Decisions API, about 120 requests. Run it on the owner's
yes, before a release and whenever a question, an option or the choice of candidates changes.

    python scripts/place_goldens.py --user <uuid> --recipes FROZEN.json --out REPORT.md --yes

place_goldens.yaml says what is right: 96 lines with a word such as "preceding" or "master recipe", 100 other
recipes taken at random, and the suggestions on other lines that were judged right after the trial. The exit code is
0 when all three marks are met, and 1 when one is not or a recipe could not be asked about to the end:

- at least 24 of the 29 lines whose recipe stands close by get the right one;
- at least 9 in 10 of all suggestions are right. One on a line that no label allows is wrong;
- at most 2 of the 100 others get a wrong one.

A labelled recipe the finder passes over (one has no source) is not asked about here either, where nothing would be
right for it; the report names its lines. Any other stops the run, and so does a run with no recipe left to ask about.

--only takes a line's id and asks about its recipe alone, held to the same proportions.

--recipes is a JSON file of frozen texts, used over the live recipes by id, the ones offered among them: a list, or an
object whose values are the recipes. What it does not hold is read live. A label whose line is not at its place stops
the run before anything is asked. Without --yes the script checks the places of the frozen texts, says what it would
do and exits 2. The file and the report, which has titles and lines, must stand outside every git checkout. What is
logged is ids and counts.

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (it only reads) and GOOGLE_API_KEY. WARNING: importing
recipeparser loads the repository's .env file, so they may be satisfied without you having set them.
"""
from __future__ import annotations

import logging
import re
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Collection, Dict, FrozenSet, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

import yaml

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.adapters.suggestion_finder import to_ask  # noqa: E402
from recipeparser.adapters.suggestion_run import MODEL_ERRORS  # noqa: E402
from recipeparser.config import VARIATIONS_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.place_references import (  # noqa: E402
    askable_lines,
    judge_references,
    pick_reference,
    result_lines,
)
from recipeparser.core.stages.categorize import chunked  # noqa: E402
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE  # noqa: E402
from recipeparser.decisions import error_name  # noqa: E402
from scripts.category_links import supabase_client  # noqa: E402
from scripts.find_goldens import model_client  # noqa: E402
from scripts.suggestion_pass import in_two_tries  # noqa: E402
from scripts.variation_goldens import Row, arguments, read_frozen, read_recipes, read_source  # noqa: E402

log = logging.getLogger("place-goldens")

GOLDENS = Path(__file__).with_name("place_goldens.yaml")

_COLUMNS = (
    "id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id,short_version"
)

#: What ``to_ask`` reads beside the text. A file of frozen texts need not hold it.
_TO_ASK_COLUMNS = {"created_at", "source_key", "copied_from_recipe_id"}

_KEYS = {"lines": {"id", "recipe_id", "at", "kind", "near", "targets"},
         "also_right": {"id", "recipe_id", "at", "targets"}}
#: A name that says nothing of the recipe: it is logged.
_SLUG = {"lines": re.compile(r"line-\d\d"), "also_right": re.compile(r"also-\d\d")}
_KINDS = ("result", "either", "absent", "text", "other")
#: The words the labelled lines were chosen by. Each has one, so a line without is another line.
_NAMES_A_PLACE = re.compile(r"\b(preceding|foregoing|previous|master recipe)\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# The labels
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Label:
    id: str
    recipe_id: str
    at: int  # the line's place in the ingredient list, from 0
    kind: str  # one of _KINDS, or "also" for an entry of also_right
    near: bool  # the right recipe is among the five before this one
    targets: FrozenSet[str]  # the recipes that are right; none where any suggestion is wrong


class Goldens(NamedTuple):
    lines: List[Label]
    others: FrozenSet[str]
    also_right: List[Label]


def _is_id(value: Any) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def _label(entry: Any, place: int, part: str) -> Label:
    """One entry, checked. An error quotes no value but a neutral id: a mistake is likely to be a recipe's text."""
    if not isinstance(entry, dict) or not _SLUG[part].fullmatch(str(entry.get("id"))):
        raise ValueError(f"{part}, entry {place}: it needs an id such as line-01, or also-01 in also_right")

    def held(right: bool, what: str) -> None:
        if not right:
            raise ValueError(f"{entry['id']}: {what}")

    held(set(entry) <= _KEYS[part], f"unknown key(s); only {sorted(_KEYS[part])} may stand")
    recipe_id, at, targets = entry.get("recipe_id"), entry.get("at"), entry.get("targets", [])
    kind, near = entry.get("kind") if part == "lines" else "also", entry.get("near", False)
    held(_is_id(recipe_id), "recipe_id is missing or is not a recipe's id")
    held(type(at) is int and at >= 0, "at must be the line's place in the list, from 0")
    held(isinstance(targets, list) and all(map(_is_id, targets)), "targets must be a list of recipes' ids")
    held(recipe_id not in targets, "the recipe is named as the target of itself")
    held(kind == "also" or kind in _KINDS, f"kind must be one of {', '.join(_KINDS)}")
    held(isinstance(near, bool), "near must be true or false")
    held(bool(targets) or kind not in ("result", "also"), "a result needs its targets")
    held(not targets or kind in ("result", "either", "also"), f"no recipe is right for a line of kind {kind}")
    held(bool(targets) or not near, "near needs targets")
    return Label(entry["id"], recipe_id, at, kind, near, frozenset(targets))


def load_goldens(path: Path = GOLDENS) -> Goldens:
    held = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(held, dict) or set(held) != {"lines", "others", "also_right"} or not all(
            isinstance(part, list) for part in held.values()):
        raise ValueError(f"{path.name} must hold three lists: lines, others and also_right")
    lines, also_right = ([_label(entry, place, part) for place, entry in enumerate(held[part], start=1)]
                         for part in ("lines", "also_right"))
    others = held["others"]
    if not all(map(_is_id, others)) or len(set(others)) != len(others):
        raise ValueError("others must hold recipes' ids, each once")
    names: Set[str] = set()
    places: Set[Tuple[str, int]] = set()
    for label in [*lines, *also_right]:
        if label.id in names:
            raise ValueError(f"{label.id}: a second entry of that name")
        if (label.recipe_id, label.at) in places:
            raise ValueError(f"{label.id}: a second label for one line")
        if label.kind != "also" and label.recipe_id in others:
            raise ValueError(f"{label.id}: its recipe is one of the others")
        names.add(label.id)
        places.add((label.recipe_id, label.at))
    return Goldens(lines, frozenset(others), also_right)


def _narrowed(goldens: Goldens, only: Optional[str]) -> Goldens:
    """The labels of one line's recipe alone, or all of them."""
    if only is None:
        return goldens
    recipes = {line.recipe_id for line in goldens.lines if line.id == only}
    if not recipes:
        raise SystemExit(f"This script has no entry {only}.")
    return Goldens([line for line in goldens.lines if line.recipe_id in recipes], frozenset(),
                   [label for label in goldens.also_right if label.recipe_id in recipes])


def _at_its_place(label: Label, recipe: Row) -> bool:
    """Whether the recipe has a line there that can be asked about, and one that may be the labelled one."""
    lines = recipe["ingredient_lines"]
    if not isinstance(lines, list):  # askable_lines would raise, and its message quotes the column
        return False
    if label.at >= len(lines) or lines[label.at] not in askable_lines(recipe):
        return False
    if lines.index(lines[label.at]) != label.at:  # the first of equal lines is the one asked about
        return False
    return label.kind == "also" or _NAMES_A_PLACE.search(lines[label.at]) is not None


def _check_places(goldens: Goldens, rows: Mapping[str, Row]) -> None:
    """Stop the run where a label's line is not at its place, in the recipes that ``rows`` holds."""
    moved = [label.id for label in [*goldens.lines, *goldens.also_right]
             if label.recipe_id in rows and not _at_its_place(label, rows[label.recipe_id])]
    if moved:
        raise SystemExit(f"The line is not at its place in the recipe's list: {' '.join(moved)}")


def _left_out(goldens: Goldens, ids: Sequence[str], rows: Mapping[str, Row]) -> List[str]:
    """Those of ``ids`` the finder does not ask about, as far as ``rows`` says. Stops the run where one is needed for
    the marks, or where none would be left to ask about."""
    left_out = [id_ for id_ in ids if id_ in rows and _TO_ASK_COLUMNS <= rows[id_].keys() and not to_ask(rows[id_])]
    needed = goldens.others | {label.recipe_id for label in [*goldens.lines, *goldens.also_right] if label.targets}
    if needed.intersection(left_out):
        raise SystemExit(f"The finder does not ask about these (no source or ingredients, or received from another "
                         f"cook): {' '.join(id_ for id_ in left_out if id_ in needed)}")
    if len(left_out) == len(ids):
        raise SystemExit(f"Nothing to ask. {_not_asked(goldens, left_out)}")
    return left_out


def _not_asked(goldens: Goldens, left_out: Collection[str]) -> str:
    """The labelled lines of the recipes left out, in words; empty where there are none."""
    slugs = [line.id for line in goldens.lines if line.recipe_id in left_out]
    return f"Not asked about, as the finder would not: {' '.join(slugs)}." if slugs else ""


# ---------------------------------------------------------------------------
# The marks
# ---------------------------------------------------------------------------

class Suggestion(NamedTuple):
    recipe_id: str
    at: int
    target_id: str


@dataclass(frozen=True)
class Score:
    near_found: int  # result lines with their recipe close by that got the right one
    near: int
    right: int
    made: int
    wrong_others: int  # recipes, however many wrong suggestions each has
    others: int
    unasked: int  # recipes

    def marks(self) -> List[Tuple[str, bool]]:
        """Each mark in words, and whether it is met. The first is a proportion, for a run with ``--only``."""
        needed = -(-24 * self.near // 29)
        return [
            (f"{self.near_found} of {self.near} lines whose recipe stands close by got the right one "
             f"(at least {needed})", self.near_found >= needed),
            (f"{self.right} of {self.made} suggestions are right (at least 9 in 10)",
             10 * self.right >= 9 * self.made),
            (f"{self.wrong_others} of {self.others} other recipes got a wrong one (at most 2)",
             self.wrong_others <= 2),
        ]

    @property
    def passed(self) -> bool:
        """A recipe that was not asked to the end has no wrong suggestion, so it could only help the marks."""
        return not self.unasked and all(met for _, met in self.marks())


def _allowed(goldens: Goldens) -> Dict[Tuple[str, int], FrozenSet[str]]:
    return {(label.recipe_id, label.at): label.targets for label in [*goldens.lines, *goldens.also_right]}


def _is_right(allowed: Mapping[Tuple[str, int], FrozenSet[str]], suggestion: Suggestion) -> bool:
    return suggestion.target_id in allowed.get((suggestion.recipe_id, suggestion.at), frozenset())


def score(goldens: Goldens, suggestions: Sequence[Suggestion], unasked: Collection[str]) -> Score:
    allowed = _allowed(goldens)
    right = {s[:2] for s in suggestions if _is_right(allowed, s)}
    wrong = {s.recipe_id for s in suggestions if not _is_right(allowed, s)}
    near = [line for line in goldens.lines if line.kind == "result" and line.near]
    return Score(
        near_found=sum((line.recipe_id, line.at) in right for line in near), near=len(near),
        right=len(right), made=len(suggestions),
        wrong_others=len(wrong & goldens.others), others=len(goldens.others), unasked=len(unasked))


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

@dataclass
class Asked:
    """What the finder's questions gave: the lines taken for a result, and the recipes they were found to mean."""

    named: Set[str] = field(default_factory=set)  # recipes judged to have such a line
    lines: Set[Tuple[str, int]] = field(default_factory=set)
    suggestions: List[Suggestion] = field(default_factory=list)
    failed: Dict[str, str] = field(default_factory=dict)  # the error's name, by recipe


def _ask_ten(client: Any, ten: Sequence[Row], by_source: Mapping[str, List[Row]], asked: Asked) -> None:
    try:
        judged = in_two_tries(lambda: judge_references(client, ten, timeout=VARIATIONS_TIMEOUT_SECS))
    except MODEL_ERRORS as exc:
        asked.failed.update({recipe["id"]: error_name(exc) for recipe in ten})
        return
    for recipe in [recipe for recipe, (named, _) in zip(ten, judged) if named]:
        asked.named.add(recipe["id"])
        try:
            _ask_lines(client, recipe, by_source[recipe["source_key"]], asked)
        except MODEL_ERRORS as exc:
            asked.failed[recipe["id"]] = error_name(exc)


def _ask_lines(client: Any, recipe: Row, same_source: Sequence[Row], asked: Asked) -> None:
    lines = in_two_tries(lambda: result_lines(client, recipe, askable_lines(recipe), timeout=VARIATIONS_TIMEOUT_SECS))
    places = [(line, recipe["ingredient_lines"].index(line)) for line, _ in lines]
    asked.lines.update((recipe["id"], at) for _, at in places)
    for line, at in places:
        target_id, _ = in_two_tries(
            lambda: pick_reference(client, recipe, line, same_source, timeout=VARIATIONS_TIMEOUT_SECS))
        if target_id is not None:
            asked.suggestions.append(Suggestion(recipe["id"], at, target_id))


def _why_missed(line: Label, asked: Asked) -> str:
    if line.recipe_id in asked.failed:
        return "not asked to the end"
    if line.recipe_id not in asked.named:
        return "recipe judged to have no such line"
    return "no recipe found" if (line.recipe_id, line.at) in asked.lines else "line judged no result"


def render_report(goldens: Goldens, asked: Asked, result: Score, rows: Mapping[str, Row],
                  by_source: Mapping[str, List[Row]], left_out: Collection[str]) -> str:
    def where(recipe_id: str, at: int) -> str:
        return f"{rows[recipe_id]['title']}: {rows[recipe_id]['ingredient_lines'][at]}"

    labels = {(label.recipe_id, label.at): f"{label.id} ({label.kind})"
              for label in [*goldens.lines, *goldens.also_right]}
    titles = {row["id"]: row["title"] for source in by_source.values() for row in source}
    allowed = _allowed(goldens)
    out = ["# Place reference goldens", ""]
    out += [f"- {'met' if met else 'MISSED'}: {words}" for words, met in result.marks()]
    out += ["", f"{len(rows) - len(left_out)} recipes were asked about. {_not_asked(goldens, left_out)}".rstrip()]
    if asked.failed:
        out += ["", f"{len(asked.failed)} recipe(s) NOT ASKED TO THE END, so the marks do not count:", ""]
        out += [f"- {id_}, {rows[id_]['title']}: {error}" for id_, error in asked.failed.items()]
    out += ["", "## Suggestions", ""]
    for s in asked.suggestions:
        said = "right" if _is_right(allowed, s) else "WRONG"
        out.append(f"- {said}, {labels.get(s[:2], 'no label')}, {where(*s[:2])} -> {titles[s.target_id]}")
    out += ["", "## Result lines with no suggestion", ""]
    suggested = {s[:2] for s in asked.suggestions}
    for line in goldens.lines:
        if line.kind == "result" and (line.recipe_id, line.at) not in suggested:
            near = "close by" if line.near else "not close by"
            out.append(f"- {line.id}, {near}, {where(line.recipe_id, line.at)}: {_why_missed(line, asked)}")
    return "\n".join(out) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = arguments(__doc__, argv)
    goldens = _narrowed(load_goldens(), args.only)
    frozen = read_frozen(args.recipes)
    _check_places(goldens, frozen)
    ids = sorted({line.recipe_id for line in goldens.lines} | goldens.others)
    if not args.yes:
        left_out = _left_out(goldens, ids, frozen)
        print(f"Would ask about {len(ids) - len(left_out)} recipes of {args.user}, {len(goldens.others)} of them the "
              f"others, for {len(goldens.lines)} labelled lines, with {len(frozen)} frozen texts, and write "
              f"{args.out}. {_not_asked(goldens, left_out)} Nothing was read from the library or asked. Pass --yes to "
              f"go ahead: it costs a little.", file=sys.stderr)
        return 2

    sb, client = supabase_client(), model_client()
    rows = read_recipes(sb, args.user, ids, ids, _COLUMNS, frozen)
    left_out = _left_out(goldens, ids, rows)
    _check_places(goldens, rows)
    to_judge = [rows[id_] for id_ in ids if id_ not in left_out]
    by_source = {key: read_source(sb, args.user, key, _COLUMNS, frozen)
                 for key in sorted({row["source_key"] for row in to_judge})}
    offered = {key: {row["id"] for row in source} for key, source in by_source.items()}
    alone = [label.id for label in [*goldens.lines, *goldens.also_right]
             if label.targets and not label.targets <= offered[rows[label.recipe_id]["source_key"]]]
    if alone:
        raise SystemExit(f"The right recipe is not in the library beside these: {' '.join(alone)}")

    asked = Asked()
    for ten in chunked(to_judge, VARIATIONS_BATCH_SIZE):
        _ask_ten(client, ten, by_source, asked)
    result = score(goldens, asked.suggestions, asked.failed)
    args.out.write_text(render_report(goldens, asked, result, rows, by_source, left_out), encoding="utf-8")
    for id_ in left_out:
        log.info("%s: not asked about, as the finder would not", id_)
    for id_, error in asked.failed.items():
        log.error("%s: not asked to the end (%s)", id_, error)
    for words, met in result.marks():
        log.info("%s: %s", "met" if met else "MISSED", words)
    log.info("Wrote %s: %s", args.out, "passed" if result.passed else "FAILED")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
