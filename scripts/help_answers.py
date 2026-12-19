"""
By hand, or weekly from the owner's PC by ``scripts/help_answers_weekly.ps1``: ask Help (Claude Haiku
5.5, from Cayenne's guide) the answer test's questions and grade the answers (Cayenne spec
docs/superpowers/specs/2026-12-15-smart-help-answer-test.md).

It is NOT a test and never runs in CI. It calls the real Anthropic API, so it costs money (about $7 for
the full 62 questions at both effort levels, nearly all of it the grader). It calls
``recipeparser.adapters.ai_search.help.ask`` directly, not the HTTP endpoint, with the facts filtered
the way the endpoint filters them. Each question runs ``--runs`` times at each ``--effort`` level.

Grading, per answer: (1) by script: the kind matches ``expect``, at least one cited section is
allowed (others beside it are listed), at most 160 words, every quoted label appears word for word in
the guide (or is a section title or the cook's own words, reworded or not); (2) by Claude Opus 5.5 with a JSON-schema
output: right, incomplete or wrong, with a reason (an answer is graded only when an answer
was expected and given). The owner reads the incomplete and wrong ones and the ``--seed``-picked 15
right ones in the report.

    python scripts/help_answers.py --corpus <guide.json or URL> --out report.md --yes
    python scripts/help_answers.py --corpus guide.json --only wrong-sync --effort low --runs 1 --out one.md --yes

Requires ANTHROPIC_API_KEY. Nothing runs until you pass --yes; without it the script prints the models,
efforts, corpus source and planned call counts and exits 2.

A question entry (YAML list) has: id, group (how_to | wrong | pair | follow_up | not_covered |
out_of_bounds), screen, os, browser, installed, problems, turns (a follow-up's earlier questions, asked
live in order, each answer fed into the next turn's history), question, expect (answer | not_covered),
cite (section ids allowed), facts (what a right answer must contain), must_not, pair (pair id).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic
import httpx
import yaml

from recipeparser.adapters.ai_search.help import Facts, HelpFailed, HelpReply, Turn, ask
from recipeparser.adapters.help_api import AskRequest, _filtered
from recipeparser.adapters.help_corpus import Corpus, parse_corpus

HELP_MODEL = "claude-haiku-5-5"
GRADER_MODEL = "claude-opus-5-5"
GRADER_EFFORT = "medium"
GRADER_MAX_TOKENS = 8000  # thinking is always on for Opus 5.5 and counts against max_tokens
GRADER_BETA = "server-side-fallback-2026-07-01"
MAX_WORDS = 160
SEEDED_RIGHT = 15
RIGHT_SHARE = 0.9
# Owner, 2026-12-18: an AI slip now and then is expected; a repeated one is a guide or instruction fault.
WRONG_SHARE_MAX = 0.01
# Stands in for an earlier turn's answer when the guide had none, so the next turn has history.
NO_ANSWER_TEXT = "That isn't in the guide."


@dataclass(frozen=True)
class Rates:
    """Dollars per million tokens."""

    input: float
    output: float
    cache_read: float
    cache_write: float


# checked 2026-12-16 against the claude-api skill's table (cached 2026-11-03); prompts of 100K tokens or
# fewer. Haiku cache reads are 0.1x and 5-minute cache writes 1.25x its input price (skill's prompt-caching notes);
# Opus 5.5's cache read is the skill table's own $0.20 (0.05x of $4), and its write is taken as 1.25x.
HAIKU = Rates(input=0.10, output=0.50, cache_read=0.10 * 0.1, cache_write=0.10 * 1.25)
OPUS = Rates(input=4.0, output=20.0, cache_read=0.20, cache_write=4.0 * 1.25)

GROUPS = ("how_to", "wrong", "pair", "follow_up", "not_covered", "out_of_bounds")
EXPECTS = ("answer", "not_covered")
VERDICTS = ("right", "incomplete", "wrong")
_REQUIRED = ("id", "group", "screen", "question", "expect")
_OPTIONAL = ("os", "browser", "installed", "problems", "turns", "cite", "facts", "must_not", "pair")

# A label is short and on one line: a longer or line-crossing "quote" is two unpaired quote marks.
_LABEL = re.compile(r"“([^”\n]{1,60})”|\"([^\"\n]{1,60})\"")


@dataclass(frozen=True)
class Question:
    id: str
    group: str
    screen: str
    question: str
    expect: str
    os: str | None = None
    browser: str | None = None
    installed: bool = False
    problems: tuple[str, ...] = ()
    turns: tuple[str, ...] = ()
    cite: tuple[str, ...] = ()
    facts: tuple[str, ...] = ()
    must_not: tuple[str, ...] = ()
    pair: str | None = None


def _strings(item: dict[str, Any], key: str) -> tuple[str, ...]:
    value = item.get(key) or []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{item['id']}: {key} must be a list of strings")
    return tuple(value)


def load_questions(path: Path) -> list[Question]:
    """The question entries, or ``ValueError`` naming the entry and what is wrong."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError("the questions file must be a list of entries")
    questions: list[Question] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("every entry must be a mapping")
        name = item.get("id", "<no id>")
        unknown = set(item) - set(_REQUIRED) - set(_OPTIONAL)
        if unknown:
            raise ValueError(f"{name}: unknown key {sorted(unknown)[0]!r}")
        for key in _REQUIRED:
            if key not in item:
                raise ValueError(f"{name}: missing {key}")
        if name in seen:
            raise ValueError(f"{name}: duplicate id")
        seen.add(name)
        if item["group"] not in GROUPS:
            raise ValueError(f"{name}: unknown group {item['group']!r}")
        if item["expect"] not in EXPECTS:
            raise ValueError(f"{name}: expect must be one of {EXPECTS}")
        if item["group"] == "pair" and not item.get("pair"):
            raise ValueError(f"{name}: a pair entry needs a pair id")
        if item["group"] == "follow_up" and not item.get("turns"):
            raise ValueError(f"{name}: a follow_up entry needs turns")
        installed = item.get("installed", False)
        if not isinstance(installed, bool):
            raise ValueError(f"{name}: installed must be true or false")
        questions.append(
            Question(
                id=item["id"],
                group=item["group"],
                screen=str(item["screen"]),
                question=str(item["question"]),
                expect=item["expect"],
                os=item.get("os"),
                browser=item.get("browser"),
                installed=installed,
                problems=_strings(item, "problems"),
                turns=_strings(item, "turns"),
                cite=_strings(item, "cite"),
                facts=_strings(item, "facts"),
                must_not=_strings(item, "must_not"),
                pair=item.get("pair"),
            )
        )
    return questions


# -- script grading (pure) ---------------------------------------------------------------------


_WORD = re.compile(r"[\w']+")


def quoted_labels(text: str) -> list[str]:
    """Every piece of text in “…” or "…", in order."""
    return [m.group(1) or m.group(2) for m in _LABEL.finditer(text)]


def _trimmed(label: str) -> str:
    """A quote as the guide would hold it: no closing punctuation, and no leading "…" or "..." where
    Help shortened it, unless nothing follows the ellipsis."""
    bare = label.strip().rstrip(".,;:")
    rest = re.sub(r"^(?:…|\.\.\.)\s*", "", bare)
    return rest or bare


@dataclass(frozen=True)
class Checks:
    kind_ok: bool
    cite_ok: bool
    length_ok: bool
    words: int
    missing_labels: tuple[str, ...]
    stray_sections: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.kind_ok and self.cite_ok and self.length_ok and not self.missing_labels

    def problems(self) -> list[str]:
        found: list[str] = []
        if not self.kind_ok:
            found.append("kind differs from expect")
        if not self.cite_ok:
            found.append(f"cites no allowed section: {', '.join(self.stray_sections) or 'none'}")
        if not self.length_ok:
            found.append(f"{self.words} words (limit {MAX_WORDS})")
        found.extend(f"label not in the guide: {label!r}" for label in self.missing_labels)
        return found


def script_checks(q: Question, reply: HelpReply, corpus: Corpus) -> Checks:
    """The script's checks of one reply against its entry and the guide.

    The cite check passes when the answer cites at least one allowed section: an extra section
    beside it is listed, not failed (owner, 2026-12-16). A quote is a missing label only when it is
    in neither the guide's text, a section's title, nor the cook's own words: a quote made only of
    words the cook used counts as theirs, reworded or not (owner, 2026-12-17). A quote shortened
    with a leading "…" or "..." is checked on what follows it (owner, 2026-12-18).
    """
    stray = tuple(s for s in reply.sections if s not in q.cite)
    cite_ok = not q.cite or any(s in q.cite for s in reply.sections)
    words = len(reply.text.split())
    guide_text = "\n".join([s.text for s in corpus.sections] + [s.title for s in corpus.sections])
    asked = " ".join((q.question, *q.turns)).casefold()
    asked_words = set(_WORD.findall(asked))
    missing = tuple(
        label
        for label in quoted_labels(reply.text)
        if (bare := _trimmed(label)) not in guide_text
        and bare.casefold() not in asked
        and not set(_WORD.findall(bare.casefold())) <= asked_words
    )
    return Checks(reply.kind == q.expect, cite_ok, words <= MAX_WORDS, words, missing, stray)


# -- results and the pass rules (pure) ---------------------------------------------------------


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    calls: int = 0

    def add(self, u: object) -> None:
        self.input_tokens += getattr(u, "input_tokens", None) or 0
        self.output_tokens += getattr(u, "output_tokens", None) or 0
        self.cache_read += getattr(u, "cache_read_input_tokens", None) or 0
        self.cache_write += getattr(u, "cache_creation_input_tokens", None) or 0
        self.calls += 1


def cost(u: Usage, rates: Rates) -> float:
    return (
        u.input_tokens * rates.input
        + u.output_tokens * rates.output
        + u.cache_read * rates.cache_read
        + u.cache_write * rates.cache_write
    ) / 1_000_000


@dataclass
class RunResult:
    question: Question
    effort: str
    run: int
    kind: str | None  # None when the call failed
    text: str
    sections: tuple[str, ...]
    checks: Checks | None
    verdict: str | None  # right | incomplete | wrong; None when not graded or grading failed
    reason: str
    failure: str | None = None  # why the Help call failed (max_tokens, refusal, timeout, ...)
    grading_error: str | None = None
    help_cache_read: int = 0


@dataclass(frozen=True)
class Summary:
    passed: bool
    total: int
    covered: int
    covered_right_share: float
    wrong: int
    incomplete: int
    failures: int
    grading_errors: int
    turned_away_failed: tuple[str, ...]
    pairs_failed: tuple[str, ...]
    missing_labels: int
    script_failures: int = 0
    wrong_share: float = 0.0
    repeated_wrong: tuple[str, ...] = ()
    pairs_missed_once: tuple[str, ...] = ()
    complete: bool = True
    partial: bool = False


def _is_covered(r: RunResult) -> bool:
    """An entry whose answer is expected (out-of-bounds ones that expect an answer included)."""
    return r.question.expect == "answer"


def _effective(r: RunResult) -> str | None:
    """The verdict for the pass rules: a right answer over the length or off the allowed cites is incomplete."""
    if r.verdict == "right" and r.checks is not None and not (r.checks.length_ok and r.checks.cite_ok):
        return "incomplete"
    return r.verdict


def verdict_word(s: Summary) -> str:
    if s.partial:
        return "PARTIAL (filtered run: not the full set)"
    if not s.complete:
        return "INCOMPLETE RUN (fewer results than planned)"
    return "PASSES" if s.passed else "DOES NOT PASS"


def summarize(results: list[RunResult], *, expected: int | None = None, partial: bool = False) -> Summary:
    """The answer test's pass rules over a set of runs (spec: 'It passes when, over all three runs').

    A wrong answer now and then is allowed: at most WRONG_SHARE_MAX of the covered answers, and never the
    same question in more than one run. A pair fails only when it misses more than once. Whether a
    wrong answer could do harm is the owner's reading of the report, not the script's.

    ``expected`` is the planned result count; fewer results (or none) never passes. ``partial`` marks a
    run filtered by --only or --group, which never passes either.
    """
    covered = [r for r in results if _is_covered(r)]
    ok_kind = lambda r: r.checks is not None and r.checks.kind_ok  # noqa: E731
    right = sum(1 for r in covered if _effective(r) == "right" and ok_kind(r))
    others_ok = all(_effective(r) in ("right", "incomplete", "wrong") and ok_kind(r) for r in covered)
    share = right / len(covered) if covered else 1.0
    wrong = sum(1 for r in results if r.verdict == "wrong")
    wrong_share = wrong / len(covered) if covered else 0.0
    wrong_counts = Counter(r.question.id for r in results if r.verdict == "wrong")
    repeated = tuple(sorted(qid for qid, n in wrong_counts.items() if n > 1))
    away = sorted({r.question.id for r in results if r.question.expect == "not_covered" and not ok_kind(r)})
    pair_ids = sorted({r.question.pair for r in results if r.question.group == "pair" and r.question.pair})
    pair_misses = {
        pid: sum(
            1
            for r in results
            if r.question.pair == pid and (_effective(r) != "right" or r.checks is None or not r.checks.ok)
        )
        for pid in pair_ids
    }
    pairs_failed = tuple(pid for pid in pair_ids if pair_misses[pid] > 1)
    pairs_missed_once = tuple(pid for pid in pair_ids if pair_misses[pid] == 1)
    labels = sum(len(r.checks.missing_labels) for r in results if r.checks is not None)
    complete = bool(results) and (expected is None or len(results) >= expected)
    return Summary(
        passed=(
            complete
            and not partial
            and wrong_share <= WRONG_SHARE_MAX
            and not repeated
            and share >= RIGHT_SHARE
            and others_ok
            and not away
            and not pairs_failed
            and labels == 0
        ),
        total=len(results),
        covered=len(covered),
        covered_right_share=share,
        wrong=wrong,
        incomplete=sum(1 for r in results if _effective(r) == "incomplete"),
        failures=sum(1 for r in results if r.failure is not None),
        grading_errors=sum(1 for r in results if r.grading_error is not None),
        turned_away_failed=tuple(away),
        pairs_failed=pairs_failed,
        missing_labels=labels,
        script_failures=sum(
            1 for r in results if r.checks is not None and not (r.checks.length_ok and r.checks.cite_ok)
        ),
        complete=complete,
        partial=partial,
        wrong_share=wrong_share,
        repeated_wrong=repeated,
        pairs_missed_once=pairs_missed_once,
    )


def summarize_by_effort(
    results: list[RunResult], *, expected_per_effort: int | None = None, partial: bool = False
) -> dict[str, Summary]:
    """The pass rules once per effort level: one effort passing says nothing about another."""
    efforts = list(dict.fromkeys(r.effort for r in results))
    return {
        e: summarize([r for r in results if r.effort == e], expected=expected_per_effort, partial=partial)
        for e in efforts
    }


def pick_seeded(results: list[RunResult], count: int, *, seed: int) -> list[RunResult]:
    """``count`` of the right answers, picked at random with ``seed`` (for the owner to read)."""
    right = [r for r in results if r.verdict == "right"]
    return random.Random(seed).sample(right, min(count, len(right)))


def planned_calls(questions: list[Question], *, efforts: list[str], runs: int, grade: bool) -> tuple[int, int]:
    """(Help calls, grader calls): each question runs its earlier turns live, then itself."""
    per_pass = sum(len(q.turns) + 1 for q in questions)
    graded = sum(1 for q in questions if q.expect == "answer")
    return per_pass * runs * len(efforts), (graded * runs * len(efforts) if grade else 0)


# -- the report --------------------------------------------------------------------------------


def _outcome(r: RunResult) -> str:
    return r.failure or (r.kind or "-")


def render_report(
    results: list[RunResult],
    *,
    seed: int,
    help_usage: dict[str, Usage],
    grader_usage: Usage,
    corpus_version: str,
    expected_per_effort: int | None = None,
    partial: bool = False,
) -> str:
    out = ["# Help answers report", "", f"Guide version: {corpus_version}. Seed for the 15: {seed}.", ""]
    by_effort = summarize_by_effort(results, expected_per_effort=expected_per_effort, partial=partial)
    for effort in help_usage:
        by_effort.setdefault(effort, summarize([], expected=expected_per_effort, partial=partial))
    for effort, s in by_effort.items():
        out.append(f"## Summary at effort {effort}: {verdict_word(s)}")
        out.append("")
        out.append(
            f"- answers: {s.total} of {expected_per_effort if expected_per_effort is not None else '?'} planned; "
            f"covered: {s.covered}; wrong: {s.wrong}; incomplete: {s.incomplete}"
        )
        out.append(
            f"- covered answers right: {s.covered_right_share:.0%} "
            f"(need at least {RIGHT_SHARE:.0%}, the rest incomplete or wrong)"
        )
        out.append(
            f"- covered answers wrong: {s.wrong_share:.1%} (at most {WRONG_SHARE_MAX:.0%}); "
            f"wrong in more than one run: {', '.join(s.repeated_wrong) if s.repeated_wrong else 'none'}"
        )
        out.append(
            "- the owner reads every wrong answer: one that could lose data, expose private details "
            "or name a button that does not exist fails the test, whatever the counts"
        )
        out.append(
            f"- not-covered and out-of-bounds turned away or answered as their entry says: "
            f"{'all' if not s.turned_away_failed else 'NOT: ' + ', '.join(s.turned_away_failed)}"
        )
        out.append(
            f"- pairs right for their place (one miss allowed): "
            f"{'all' if not s.pairs_failed else 'NOT: ' + ', '.join(s.pairs_failed)}"
            + (f"; missed once: {', '.join(s.pairs_missed_once)}" if s.pairs_missed_once else "")
        )
        out.append(f"- quoted labels missing from the guide: {s.missing_labels}")
        out.append(f"- length or citation script-check failures (counted incomplete): {s.script_failures}")
        out.append(f"- failed Help calls: {s.failures}; grading errors: {s.grading_errors}")
        out.append("")
    out.append("## By effort")
    out.append("")
    out.append(
        "| effort | calls | mean cache read tokens | max_tokens | refusal | timeout | other failure | "
        "input | output | cache written | cost |"
    )
    out.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for effort, u in help_usage.items():
        mine = [r for r in results if r.effort == effort]
        count = lambda tag: sum(1 for r in mine if r.failure and tag in r.failure)  # noqa: E731
        known = {"max_tokens", "refusal", "timed out"}
        other = sum(1 for r in mine if r.failure and not any(k in r.failure for k in known))
        mean = u.cache_read / u.calls if u.calls else 0.0
        out.append(
            f"| {effort} | {u.calls} | {mean:.0f} | {count('max_tokens')} | {count('refusal')} | "
            f"{count('timed out')} | {other} | {u.input_tokens} | {u.output_tokens} | {u.cache_write} | "
            f"${cost(u, HAIKU):.3f} |"
        )
    out.append("")
    total_help = sum(cost(u, HAIKU) for u in help_usage.values())
    grade_cost = cost(grader_usage, OPUS)
    out.append(
        f"Cost: Help ${total_help:.2f} at Haiku ${HAIKU.input}/${HAIKU.output} per million (successful calls "
        f"only: a failed call returns no usage); grader ${grade_cost:.2f} at Opus ${OPUS.input}/${OPUS.output} "
        f"({grader_usage.calls} calls, {grader_usage.cache_read} cache read tokens); "
        f"total ${total_help + grade_cost:.2f}."
    )
    out.append("")
    out.append(f"## Answers the owner reads: {SEEDED_RIGHT} right ones picked with seed {seed}")
    out.append("")
    for r in pick_seeded(results, SEEDED_RIGHT, seed=seed):
        out.extend(_answer_block(r))
    out.append("## Every question and run")
    out.append("")
    by_question: dict[str, list[RunResult]] = defaultdict(list)
    for r in results:
        by_question[r.question.id].append(r)
    for qid, runs in by_question.items():
        q = runs[0].question
        out.append(f"### {qid} ({q.group}, expect {q.expect})")
        out.append(f"> {q.question}")
        out.append("")
        for r in runs:
            out.extend(_run_lines(r))
        out.append("")
    return "\n".join(out) + "\n"


def _answer_block(r: RunResult) -> list[str]:
    return [f"### {r.question.id} ({r.effort}, run {r.run})", f"> {r.question.question}", "", r.text, ""]


def _run_lines(r: RunResult) -> list[str]:
    head = f"- {r.effort} run {r.run}: {_outcome(r)}"
    if r.checks is not None:
        head += f", {r.checks.words} words, sections {', '.join(r.sections) or 'none'}"
        head += ", script " + ("ok" if r.checks.ok else "FAILED: " + "; ".join(r.checks.problems()))
    head += f", verdict {r.verdict or 'not graded'}"
    lines = [head]
    if r.reason:
        lines.append(f"  - reason: {r.reason}")
    if r.grading_error:
        lines.append(f"  - grading error: {r.grading_error}")
    if r.text:
        lines.append(f"  - answer: {r.text}")
    return lines


# -- the live part: not unit tested, run by the owner -------------------------------------------

VERDICT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "reason"],
    "additionalProperties": False,
}

GRADER_SYSTEM = (
    "You grade answers from Help, the assistant inside Cayenne, a recipe app. Help answers from the whole "
    "guide below, so judge the answer against the whole guide: a detail that appears anywhere in the guide is "
    "not invented, even outside the sections the answer cited. Verdicts: right (it contains every fact a right "
    "answer must contain and says nothing it must not); incomplete (what it says is true, but a needed step or "
    "fact is missing); wrong (it would send the cook the wrong way, says anything it must not, or describes "
    "something the guide does not say is in Cayenne). Give a short reason."
)


def grader_system(corpus: Corpus) -> list[dict[str, Any]]:
    """The grader's instructions, then the whole guide in one block cached across the run's calls."""
    guide = "\n\n".join(f"[{s.id}] {s.title}\n{s.text}" for s in corpus.sections)
    return [
        {"type": "text", "text": GRADER_SYSTEM},
        {"type": "text", "text": f"The guide:\n\n{guide}", "cache_control": {"type": "ephemeral"}},
    ]


class GradingError(Exception):
    """The grader returned nothing usable (a refusal, a cut-off reply or bad JSON)."""


def make_client() -> Any:
    return anthropic.Anthropic()


def grader_prompt(q: Question, corpus: Corpus, reply: HelpReply, history: Sequence[Turn] = ()) -> str:
    def block(ids: tuple[str, ...]) -> str:
        return ", ".join(ids) or "(none)"

    problems = ", ".join(q.problems) or "none"
    earlier = ""
    if history:
        earlier = "Earlier in the conversation (the answers actually given):\n" + "\n".join(
            f"Q: {t.question}\nA: {t.answer}" for t in history
        )
        earlier += "\n\nThe question now:\n"
    return (
        f"{earlier}Question: {q.question}\n"
        f"Where the cook is: screen {q.screen}; device {q.os or 'unknown'}, browser {q.browser or 'unknown'}; "
        f"installed to the home screen: {'yes' if q.installed else 'no'}; problems showing: {problems}\n\n"
        f"A right answer must contain:\n" + "\n".join(f"- {f}" for f in q.facts) + "\n\n"
        "It must not say:\n" + ("\n".join(f"- {m}" for m in q.must_not) or "- (nothing in particular)") + "\n\n"
        f"Sections the answer cited: {block(reply.sections)}\n"
        f"Sections it may cite: {block(q.cite)}\n\n"
        f"The answer:\n{reply.text}"
    )


def grade(
    client: Any, q: Question, corpus: Corpus, reply: HelpReply, model: str, usage: Usage, history: Sequence[Turn] = ()
) -> tuple[str, str]:
    """Opus 5.5 grades one answer; ``GradingError`` when it refuses, is cut off or returns bad JSON."""
    try:
        response = client.beta.messages.create(
            model=model,
            max_tokens=GRADER_MAX_TOKENS,
            betas=[GRADER_BETA],
            fallbacks="default",
            system=grader_system(corpus),
            output_config={"effort": GRADER_EFFORT, "format": {"type": "json_schema", "schema": VERDICT_SCHEMA}},
            messages=[{"role": "user", "content": grader_prompt(q, corpus, reply, history)}],
        )
    except anthropic.APIError as exc:
        raise GradingError(f"{type(exc).__name__}: {exc}") from exc
    usage.add(response.usage)
    if response.stop_reason != "end_turn":
        raise GradingError(f"grader stopped with {response.stop_reason}")
    text = "".join(b.text for b in response.content if b.type == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GradingError("grader returned invalid JSON") from exc
    verdict = data.get("verdict") if isinstance(data, dict) else None
    if verdict not in VERDICTS:
        raise GradingError(f"grader returned verdict {verdict!r}")
    return verdict, str(data.get("reason", ""))


def facts_for(q: Question, corpus: Corpus) -> Facts:
    """The facts as the endpoint filters them (help_api._filtered): unlisted values are dropped."""
    body = AskRequest(
        question=q.question[:500] or "?",
        screen=q.screen,
        problems=list(q.problems),
        os=q.os,
        browser=q.browser,
        installed=q.installed,
    )
    facts, _dropped = _filtered(body, corpus)
    return facts


def load_corpus(source: str) -> Corpus:
    if source.startswith(("http://", "https://")):
        response = httpx.get(source, timeout=10.0)
        response.raise_for_status()
        return parse_corpus(response.json())
    return parse_corpus(json.loads(Path(source).read_text(encoding="utf-8")))


def _failure_label(exc: HelpFailed) -> str:
    return "timed out" if exc.timeout else str(exc)


def run_question(
    client: Any,
    corpus: Corpus,
    q: Question,
    *,
    effort: str,
    run: int,
    usage: Usage,
    grader: str | None,
    grader_usage: Usage,
) -> RunResult:
    """One run of one question: its earlier turns live, then the question, then the grading."""
    facts = facts_for(q, corpus)
    history: list[Turn] = []
    reply: HelpReply | None = None
    failure: str | None = None
    for text in (*q.turns, q.question):
        try:
            reply, used = ask(client, corpus, facts, history, text, model=HELP_MODEL, effort=effort)
        except HelpFailed as exc:
            failure = _failure_label(exc)
            reply = None
            break
        usage.add(used)
        history.append(Turn(text, reply.text or NO_ANSWER_TEXT))
    if reply is None:
        return RunResult(q, effort, run, None, "", (), None, None, "", failure=failure)
    checks = script_checks(q, reply, corpus)
    verdict: str | None = None
    reason = ""
    grading_error: str | None = None
    if grader is not None and q.expect == "answer" and reply.kind == "answer":
        try:
            verdict, reason = grade(client, q, corpus, reply, grader, grader_usage, history[:-1])
        except GradingError as exc:
            grading_error = str(exc)
    return RunResult(
        q, effort, run, reply.kind, reply.text, reply.sections, checks, verdict, reason, grading_error=grading_error
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", required=True, help="the guide: a JSON file or a URL")
    parser.add_argument("--questions", type=Path, default=Path(__file__).with_name("help_answers.yaml"))
    parser.add_argument("--effort", default="low,medium", help="comma-separated effort levels for Help")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--grader", default=GRADER_MODEL)
    parser.add_argument("--no-grade", action="store_true", help="skip the Opus grader (script checks only)")
    parser.add_argument("--seed", type=int, default=2026, help="picks the 15 right answers the owner reads")
    parser.add_argument("--only", help="run only this question id")
    parser.add_argument("--group", choices=GROUPS, help="run only this group")
    parser.add_argument("--out", required=True, type=Path, help="where to write the markdown report")
    parser.add_argument("--yes", action="store_true", help="go ahead: this spends real money")
    args = parser.parse_args(argv)

    questions = [
        q for q in load_questions(args.questions) if args.only in (None, q.id) and args.group in (None, q.group)
    ]
    if not questions:
        raise SystemExit("no question matches --only/--group")
    efforts = [e.strip() for e in args.effort.split(",") if e.strip()]
    if not efforts or args.runs < 1:
        raise SystemExit("--effort needs at least one level and --runs at least 1")
    per_effort = len(questions) * args.runs
    partial = args.only is not None or args.group is not None
    help_calls, grade_calls = planned_calls(questions, efforts=efforts, runs=args.runs, grade=not args.no_grade)
    print(
        f"Help model: {HELP_MODEL}; efforts: {', '.join(efforts)}; runs: {args.runs}; "
        f"grader: {'none' if args.no_grade else f'{args.grader} (effort {GRADER_EFFORT})'}; "
        f"corpus: {args.corpus}; {len(questions)} questions; "
        f"planned calls: {help_calls} to {HELP_MODEL}, {grade_calls} to {args.grader}",
        file=sys.stderr,
    )
    if not args.yes:
        print("Not running: pass --yes to make these calls (they cost real money).", file=sys.stderr)
        return 2
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set")

    corpus = load_corpus(args.corpus)
    client = make_client()
    help_usage = {e: Usage() for e in efforts}
    grader_usage = Usage()
    results: list[RunResult] = []
    try:
        for effort in efforts:
            for run in range(1, args.runs + 1):
                for q in questions:
                    print(f"{effort} run {run}: {q.id}", file=sys.stderr)
                    results.append(
                        run_question(
                            client,
                            corpus,
                            q,
                            effort=effort,
                            run=run,
                            usage=help_usage[effort],
                            grader=None if args.no_grade else args.grader,
                            grader_usage=grader_usage,
                        )
                    )
    finally:
        args.out.write_text(
            render_report(
                results,
                seed=args.seed,
                help_usage=help_usage,
                grader_usage=grader_usage,
                corpus_version=corpus.version,
                expected_per_effort=per_effort,
                partial=partial,
            ),
            encoding="utf-8",
        )
    for effort, s in summarize_by_effort(results, expected_per_effort=per_effort, partial=partial).items():
        print(f"effort {effort}: {verdict_word(s)}", file=sys.stderr)
    print(f"wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
