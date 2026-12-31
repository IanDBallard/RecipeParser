"""
On demand: write the full recipe of the 11 known variations, twice each, and check the drafts (Cayenne's recipe
variations design, sections 6 and 10).

It reads each pair as POST /recipes/{id}/full-recipe does (recipeparser/adapters/full_recipe_api.py) and calls
the same ``write_full_recipe`` and ``check_draft``. It is NOT a test: it calls Anthropic, about 8 cents a draft
and 2 dollars in all, and takes about ten minutes. Run it on the owner's yes, before a release and whenever the
wording sent to the model changes.

    python scripts/full_recipe_goldens.py --user <uuid> --recipes FROZEN.json --out REPORT.md --yes
    python scripts/full_recipe_goldens.py --user <uuid> --recipes FROZEN.json --out ONE.md --only variation-01 --yes

The exit code is 0 when every draft passes: it was written, every source line is used or listed as left out, and
where variation_goldens.yaml says so it reports a gap, any gap, and has a line that says it was multiplied and writes
a figure the line it multiplies does not, with no such line failing the amount check and no factor that cannot be
read. 1 when one does not. Without --yes it says what it would do and exits 2.

The report is written after every draft, so a run that is killed loses at most the one under way. If another program
has it open at the end, REPORT.md.part holds the whole of it.

Some things only you can confirm, and a draft that passed has not been checked for them. Each line marked READ asks
one: whether the gap is the one meant, and whether the sum is the right one and done on every line it needs. A line
marked NO FIGURE CHANGED says it was multiplied and writes only the figures it had: right for "two 1-lb. cans", wrong
for a cup that should be two. Each "was", reason or gap that says "the original" or "the variation", where the wording
asks for a title, is listed too. The last two fail nothing. A line marked FACTOR NOT READ gives a factor in a form the
code does not take, such as "2x"; the app then counts it as 1.

--recipes is a JSON file of frozen texts, used over the live recipes by id. A variation is one no more once its
full recipe is saved, and the run then stops and asks for its text. What the file does not hold is read live.
It and the report hold a cookbook's text, so both must stand outside every git checkout. What is logged is ids
and counts.

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY (it only reads) and ANTHROPIC_API_KEY. WARNING: importing
recipeparser loads the repository's .env file, so they may be satisfied without you having set them.
"""
from __future__ import annotations

import logging
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from fastapi import HTTPException

# Running this file directly puts scripts/ on sys.path rather than the repository
# root, so `recipeparser` would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser import usage as usage_module  # noqa: E402
from recipeparser.adapters.ai_search.agent import AgentFailed, AgentTimeout  # noqa: E402
from recipeparser.adapters.ai_search.full_recipe import write_full_recipe  # noqa: E402
from recipeparser.adapters.error_log import error_name, error_name_and_frames  # noqa: E402
from recipeparser.adapters.full_recipe_api import RECIPE_COLUMNS, source_recipe  # noqa: E402
from recipeparser.config import FULL_RECIPE_MODEL, FULL_RECIPE_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.full_recipe import (  # noqa: E402
    FullRecipeUnusable,
    RawDraft,
    RawLine,
    SourceRecipe,
    check_draft,
    numbered,
    read_factor,
)
from recipeparser.core.numbers import unmatched_numbers  # noqa: E402
from scripts.ask_goldens import Usage, estimate_cost  # noqa: E402
from scripts.category_links import supabase_client  # noqa: E402
from scripts.results_file import RefusedError, unless_in_use, write_text  # noqa: E402
from scripts.variation_goldens import Golden, arguments, chosen, load_goldens, read_frozen, read_recipes  # noqa: E402

log = logging.getLogger("full-recipe-goldens")

#: Twice running: one run does not show how much the answers vary.
RUNS = 2
_NAMES_NO_RECIPE = re.compile(r"\bthe (?:original|variation)\b", re.IGNORECASE)


@dataclass(frozen=True)
class Sum:
    """A line of the answer that says its amounts were multiplied."""

    line: RawLine
    moved: bool  # whether it writes a figure that the line it multiplies does not


def sums_of(raw: RawDraft, original: SourceRecipe, variation: SourceRecipe) -> List[Sum]:
    """
    The lines multiplied by something other than 1, the factor read as ``check_draft`` reads it. One marked ``same``
    is none, whatever factor it names: the code gives it the original's own words. For an answer ``check_draft`` took.
    """
    sources = numbered(original, "O") | numbered(variation, "V")

    def moved(line: RawLine) -> bool:
        # The original's lines, where it names any: a variation's "half the stuffing" writes the very half of "1/2 cup".
        multiplied = [id_ for id_ in line.from_ if id_.startswith("O")] or line.from_
        source = "\n".join(sources[id_] for id_ in multiplied)
        return all(unmatched_numbers(source, [line.text], recipe.conv) for recipe in (original, variation))

    return [Sum(line, moved(line)) for line in raw.ingredients + raw.steps
            if line.mark != "same" and read_factor(line.factor) not in (None, 1)]


def unread_factors(raw: RawDraft, checked: Dict[str, Any]) -> List[Tuple[str, str]]:
    """The factors ``check_draft`` could not read and so took for 1, each with its line as the cook would see it."""
    return [(line.factor, shown["text"])
            for line, shown in zip(raw.ingredients + raw.steps, checked["ingredients"] + checked["steps"])
            if read_factor(line.factor) is None]


@dataclass
class Draft:
    """One full recipe that was asked for, and what came of it."""

    golden: Golden
    run: int
    checked: Optional[Dict[str, Any]] = None  # what check_draft gave: the draft the app would read
    sums: List[Sum] = field(default_factory=list)
    unread: List[Tuple[str, str]] = field(default_factory=list)  # a factor that could not be read, and its line
    models: List[str] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    seconds: float = 0.0
    error: Optional[str] = None

    def checks(self, kind: str) -> List[str]:
        return [c["text"] for c in self.checked["checks"] if c["kind"] == kind] if self.checked else []

    def failures(self) -> List[str]:
        """Why the draft does not pass, in words that quote no recipe."""
        if self.checked is None:
            return [f"no draft: {self.error}"]
        found = []
        if lost := self.checks("not_used"):
            found.append(f"{len(lost)} source line(s) not accounted for")
        if self.golden.expect_gap and not self.checked["gaps"]:
            found.append("no gap reported")
        if self.golden.expect_sum and not any(s.moved for s in self.sums):
            found.append("no sum done")
        if self.golden.expect_sum and any(s.line.text in self.checks("amount") for s in self.sums):
            found.append("a sum's amount does not hold")
        if self.golden.expect_sum and self.unread:
            found.append(f"{len(self.unread)} factor(s) not read")
        return found

    def to_confirm(self) -> List[str]:
        """What the golden expects and the draft has, but only a reader can tell for the right one."""
        found = []
        if self.golden.expect_gap and self.checked is not None and self.checked["gaps"]:
            found.append("is this the gap that was meant?")
        if self.golden.expect_sum and any(s.moved for s in self.sums):
            found.append("is this the sum that was meant, and done on every line it needs?")
        return found

    def unnamed(self) -> List[Tuple[str, str]]:
        """Where and how the model says "the original" or "the variation" to the cook."""
        if self.checked is None:
            return []
        said = [
            *(("was", line["was"]) for part in ("ingredients", "steps") for line in self.checked[part]),
            *(("reason", line["reason"]) for line in self.checked["left_out"]),
            *(("gap", gap) for gap in self.checked["gaps"]),
        ]
        return [(where, text) for where, text in said if _NAMES_NO_RECIPE.search(text)]


def write_draft(client: Any, golden: Golden, run: int, original: SourceRecipe, variation: SourceRecipe) -> Draft:
    """Write one full recipe and check it, timed and with its usage tallied. A failure is the draft's result."""
    draft = Draft(golden, run)
    record = usage_module.record_claude

    def capture(step: str, model: str, used: object | None) -> None:
        draft.models.append(model)
        draft.usage.add(used)

    usage_module.record_claude = capture  # type: ignore[assignment]
    started = time.monotonic()
    try:
        raw = write_full_recipe(client, original, variation, model=FULL_RECIPE_MODEL, timeout=FULL_RECIPE_TIMEOUT_SECS)
        draft.checked = check_draft(raw, original, variation)
        draft.sums = sums_of(raw, original, variation)
        draft.unread = unread_factors(raw, draft.checked)
    except (AgentTimeout, AgentFailed, FullRecipeUnusable) as exc:
        draft.error = f"{type(exc).__name__}: {exc}"  # each says what was wrong, never in the answer's words
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: one failed draft must not lose the paid rest; it fails the check
        draft.error = error_name(exc)
        log.error("%s, run %d: %s", golden.id, run, error_name_and_frames(exc))
    finally:
        usage_module.record_claude = record
        draft.seconds = time.monotonic() - started
    return draft


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

def _lines(title: str, lines: Sequence[Dict[str, str]]) -> List[str]:
    marks = {"same": "", "added": " [added]"}
    return ["", f"{title}:", *(f"- {ln['text']}{marks.get(ln['mark'], f' [was: {ln['was']}]')}" for ln in lines)]


def _section(draft: Draft) -> List[str]:
    failures = draft.failures()
    out = [
        "", f"## {draft.golden.id}, run {draft.run}: {'FAILED' if failures else 'passed'}", "",
        f"{draft.seconds:.0f} s, {draft.usage.input_tokens} tokens in, {draft.usage.output_tokens} out, "
        f"${estimate_cost(draft.usage):.3f}, {', '.join(draft.models) or 'no answer'}", "",
        *(f"- FAILED: {failure}" for failure in failures),
    ]
    if draft.checked is None:
        return out
    out += [
        *(f"- gap: {gap}" for gap in draft.checked["gaps"]),
        *(f"- Not used: {text}" for text in draft.checks("not_used")),
        *(f"- Check this amount: {text}" for text in draft.checks("amount")),
        *(f"- sum, x {s.line.factor}: {s.line.text} (was {s.line.was}){'' if s.moved else ' - NO FIGURE CHANGED'}"
          for s in draft.sums),
        *(f'- FACTOR NOT READ, "{factor}": {text}' for factor, text in draft.unread),
        *(f"- READ: {question}" for question in draft.to_confirm()),
        *(f'- a {where} says "the original" or "the variation": {text}' for where, text in draft.unnamed()),
        *_lines("Ingredients", draft.checked["ingredients"]),
        *_lines("Steps", draft.checked["steps"]),
        "", "Left out:",
        *(f"- {ln['text']} ({ln['recipe']}): {ln['reason']}" for ln in draft.checked["left_out"]),
        "", f"Servings: {draft.checked['servings']}; prep: {draft.checked['prep_time']}; "
            f"cook: {draft.checked['cook_time']}",
    ]
    return out


def _summary(drafts: Sequence[Draft], wanted: int) -> str:
    stopped = f"STOPPED after {len(drafts)} of {wanted} drafts; " if len(drafts) < wanted else ""
    return (f"{stopped}{sum(bool(d.failures()) for d in drafts)} of {len(drafts)} drafts failed, "
            f"{sum(len(d.to_confirm()) for d in drafts)} to confirm by reading, "
            f"{sum(len(d.unnamed()) for d in drafts)} texts name no recipe, "
            f"about ${sum(estimate_cost(d.usage) for d in drafts):.2f}")


def render_report(drafts: Sequence[Draft], wanted: int) -> str:
    out = ["# Full recipe goldens", "", _summary(drafts, wanted)]
    for draft in drafts:
        out += _section(draft)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def model_client() -> Any:
    import anthropic  # noqa: PLC0415

    from recipeparser.config import anthropic_secret  # noqa: PLC0415
    key = anthropic_secret()
    if key is None:
        raise SystemExit("ANTHROPIC_API_KEY must be set.")
    return anthropic.Anthropic(api_key=key)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = arguments(__doc__, argv)
    goldens = chosen([g for g in load_goldens() if g.original_id is not None], args.only)
    frozen = read_frozen(args.recipes)
    if not args.yes:
        print(f"Would write {len(goldens)} full recipes {RUNS} times with {FULL_RECIPE_MODEL}, from the recipes of "
              f"{args.user} and {len(frozen)} frozen texts, into {args.out}. Nothing was read or asked. "
              "Pass --yes to go ahead: it costs about 8 cents a draft.", file=sys.stderr)
        return 2

    sb, client = supabase_client(), model_client()
    ids = {id_ for g in goldens for id_ in (g.recipe_id, g.original_id) if id_ is not None}
    rows = read_recipes(sb, args.user, [g.recipe_id for g in goldens], ids, RECIPE_COLUMNS, frozen)
    # All of them before the first is paid for.
    sources: Dict[str, SourceRecipe] = {}
    for id_, row in rows.items():
        try:
            sources[id_] = source_recipe(row, sb, args.user)
        except HTTPException:  # the reader has logged why
            raise SystemExit(f"Recipe {id_} cannot be read as the endpoint reads it.") from None

    drafts: List[Draft] = []

    def write_report() -> None:
        write_text(str(args.out), render_report(drafts, RUNS * len(goldens)))

    for run in range(1, RUNS + 1):
        for golden in goldens:
            assert golden.original_id is not None
            draft = write_draft(client, golden, run, sources[golden.original_id], sources[golden.recipe_id])
            drafts.append(draft)
            # After each, however the run ends: what is there was paid for.
            unless_in_use(write_report)
            log.info("%s, run %d: %s; %.0f s", golden.id, run, "; ".join(draft.failures()) or "passed", draft.seconds)
    try:
        write_report()
    except RefusedError as exc:
        raise SystemExit(str(exc)) from None
    log.info("Wrote %s: %s", args.out, _summary(drafts, RUNS * len(goldens)))
    return 1 if any(draft.failures() for draft in drafts) else 0


if __name__ == "__main__":
    raise SystemExit(main())
