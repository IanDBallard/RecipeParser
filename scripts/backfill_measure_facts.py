"""
One-off (Cayenne's measure facts, step 3): every stored ingredient line with an amount gets its measure facts.
Design: Cayenne docs/superpowers/specs/2026-11-29-measure-facts-design.md, *The backfill*.

Classes, planned together and reported apart. A plan is of class 1 alone or of all four: a class of the others planned
by itself loses something a later one could not give back.
    1  the writer's second measure, from the line's own words and pair
    2  the food and form a reply names, and each-or-total beside a stored second measure
    5  the key's figure on a weight or volume line
    6  the key's figure on a counted line

This script only reads and plans. ``plan`` writes SQL files, each one transaction of at most 100 recipes: a guarded
UPDATE per recipe, a verification SELECT, and ROLLBACK -- or COMMIT with --commit. The guard is the md5 of the array
as the database writes it, body_rev, derived_rev and not facts_due, so an edit, a regeneration, a facts write or a
queued recipe between the read and the write wins. Numbers the script does not change are written back as read.

    # read; the files hold owner data: keep them out of every repository
    python scripts/backfill_measure_facts.py snapshot --out <records>/snapshot.jsonl --env-file <file>
    # plan; guards-NNN.sql counts, read-only, the rows NNN.sql would change
    python scripts/backfill_measure_facts.py plan --snapshot <records>/snapshot.jsonl --classes 1 \
        --sql <records>/sql --record <records>/record.jsonl
    # ask each text the snapshot's lines need an answer for; paid for, and only with --live
    python scripts/backfill_measure_facts.py ask --snapshot <records>/snapshot.jsonl --replies <records>/replies.jsonl \
        --max-calls 20 [--daily-ceiling 500] --env-file <file> --live
    # undo, guarded by what was written
    python scripts/backfill_measure_facts.py undo --record <records>/record.jsonl --sql <records>/undo

Where a recipe was written by more than one pass, undo the newest pass first: the undo of an older one leaves a row
that a newer one wrote.

``ask`` goes on where its replies file ends, and refuses one made with another model, prompt, batch or truth file, one
another run holds, a model that was not scored, and a database that holds none of the snapshot's recipes. The model's
and the database's keys are the --env-file's and nothing else's. It stops before a batch when AI is paused, a recipe
waits in the facts queue, an import runs, one of these cannot be read, or fewer than two calls are left of --max-calls
(this run's) or --daily-ceiling (any 24 hours', every run's on that file, so Google's Pacific day's too). Each call is
counted before it is made, re-asks and retries too, so neither is passed: a batch whose retries would pass one is
dropped. A text left out of two replies is given up only where the model has shown it is well (``ask``). Its exit
codes: 0 every text has its reply, or none was to be asked (no --live); 2 refused before any call; 3 stopped by a brake
or the budget; 4 by a quota or a cancel; 5 by three batches in a row with no answer that names a food; 6 every text was
asked and some are unread; 1 anything else. Run again, the same command asks the texts never tried, then those tried
and left unread, in smaller batches each time, so a text that can never be read holds up no other for long.

The SQL is pure ASCII, so it survives any shell or code page. A verification shortfall is rows that moved since the
snapshot: they were left alone. Nothing here prints or logs a line's words.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, TypeVar, Union
from urllib.parse import urlsplit

import httpx
from google.genai import errors as genai_errors
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser import gemini  # noqa: E402
from recipeparser.core.count_tokens import WORDS  # noqa: E402
from recipeparser.core.measure_facts import (  # noqa: E402
    _LEADING,
    FactKey,
    _close,
    _leading_figure,
    apply_facts,
    due_dicts,
    fact_key,
    line_kind,
    normalise_food,
)
from recipeparser.core.rate_limiter import GlobalRateLimiter  # noqa: E402
from recipeparser.core.stored_facts import (  # noqa: E402
    BATCH,
    Reply,
    StoredLine,
    _normalised,
    ask_lines,
    read_reply,
)
from recipeparser.core.unit_kinds import VOLUME_WORDS, WEIGHT_WORDS  # noqa: E402
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError  # noqa: E402
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient  # noqa: E402
from scripts import measure_benchmark  # noqa: E402

T = TypeVar("T")
#: The record of what was scored, and with which model.
SCORES = Path(__file__).resolve().parents[1] / "config" / "architecture" / "measure_benchmark.json"

PAGE = 500
CHUNK = 100
#: How deep a recipe's array may be nested: far past any real one, and far short of what Python can walk.
DEPTH = 100
ALSO, FOOD, DENSITY, ITEM = 1, 2, 5, 6
CLASSES = (ALSO, FOOD, DENSITY, ITEM)
_FOOD_FIELDS = ("measure_food", "measure_form")
COLUMNS = "id,text:structured_ingredients::text,body_rev,derived_rev,facts_due"

#: A reply as the ask leaves it: the row's, or an empty one for a line given up. A text never read has none.
Said = Union[Reply, Mapping[str, object]]
Sheet = Mapping[FactKey, Union[float, Decimal, None]]


# ── numbers as read ────────────────────────────────────────────────────────────

def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is no JSON number")


def parse(text: str) -> Any:
    """JSON with each number as read: an integer, or a ``Decimal`` of its own digits."""
    return json.loads(text, parse_float=Decimal, parse_int=int, parse_constant=_no_constant)


def dump(value: Any, room: int = DEPTH) -> str:
    """
    ``value`` as ASCII JSON, spaced as Postgres spaces jsonb. A ``Decimal`` is its own digits, with no exponent
    where Postgres writes none, so an array ``parse`` read is the same array to the last digit.
    """
    if value is None or isinstance(value, (bool, str)):
        return json.dumps(value)
    if isinstance(value, int):
        return int.__repr__(value)
    if isinstance(value, Decimal):
        exponent = value.as_tuple().exponent
        if not isinstance(exponent, int):
            raise ValueError("a number JSON cannot hold")
        return format(value, "f") if exponent <= 0 else str(value)
    if isinstance(value, float):
        return json.dumps(value, allow_nan=False)
    if room <= 0:
        raise ValueError("nested too deep")
    if isinstance(value, list):
        return "[" + ", ".join(dump(held, room - 1) for held in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("a JSON object's keys are text")
        return "{" + ", ".join(f"{json.dumps(key)}: {dump(held, room - 1)}" for key, held in value.items()) + "}"
    raise TypeError(f"{type(value).__name__} is not JSON")


# ── rows ───────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Row:
    """A recipe as read: ``text`` is its array as Postgres writes it, ``lines`` that parsed, numbers as read."""

    id: str
    text: Optional[str]
    lines: Any
    body_rev: int
    derived_rev: int
    facts_due: bool

    @property
    def md5(self) -> str:
        """What Postgres gives for ``md5(structured_ingredients::text)``."""
        return _md5(self.text or "")


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def _checked(record: Mapping[str, Any]) -> None:
    """The values that go into SQL as they are, or decide whether a row is written, refused when of another type."""
    uuid.UUID(record["id"])
    for name in ("body_rev", "derived_rev"):
        if type(record[name]) is not int:
            raise TypeError(f"{name} must be an integer")


#: A row's lines when its text holds what cannot be read and written back.
UNREADABLE = object()


def _lines_of(text: str) -> Any:
    try:
        lines = parse(text)
        dump(lines)
    except (ValueError, ArithmeticError, RecursionError):  # a number or a nesting past what Python holds
        return UNREADABLE
    return lines


def read_row(record: Mapping[str, Any]) -> Row:
    """
    A row of the snapshot. One of the wrong types raises: every guard is made of these. A text that cannot be read
    is this row's loss alone.
    """
    text, due = record["text"], record["facts_due"]
    _checked(record)
    if type(due) is not bool or not (text is None or isinstance(text, str)):
        raise TypeError("facts_due must be a boolean and text a string")
    lines = None if text is None else _lines_of(text)
    return Row(record["id"], text, lines, record["body_rev"], record["derived_rev"], due)


def snapshot(client: Any) -> List[Dict[str, Any]]:
    """Every recipe's array as text, with what guards it, by id: a row deleted or added meanwhile moves no page."""
    records: List[Dict[str, Any]] = []
    while True:
        query = client.table("recipes").select(COLUMNS).order("id").limit(PAGE)
        page = (query.gt("id", records[-1]["id"]) if records else query).execute().data or []
        if not page:
            return records
        records.extend(page)


def write_lines(records: Sequence[Mapping[str, Any]], path: Path) -> None:
    """One JSON object a line, in a new file: one that exists is never written over."""
    with path.open("x", encoding="ascii", newline="\n") as out:
        out.writelines(json.dumps(record) + "\n" for record in records)


def _read_lines(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="ascii").split("\n") if line]


def load_rows(path: Path) -> List[Row]:
    return [read_row(record) for record in _read_lines(path)]


# ── the plan ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Change:
    """One recipe's planned write. ``facts_due`` is None where the plan does not write the flag (class 1 alone)."""

    id: str
    before: str
    md5: str
    written: str
    body_rev: int
    derived_rev: int
    facts_due: Optional[bool]

    @property
    def moves_lines(self) -> bool:
        """Whether it writes the array; if not, it writes ``facts_due`` alone, to queue a line never read."""
        return dump(parse(self.before)) != self.written


@dataclass
class Report:
    """A plan in counts: never a line's words."""

    planned: int = 0
    flag_alone: int = 0
    still_due: int = 0
    needed: int = 0
    unread: int = 0
    lines: "Counter[int]" = field(default_factory=Counter)
    skipped: "Counter[str]" = field(default_factory=Counter)
    figures: "Counter[str]" = field(default_factory=Counter)

    def text(self) -> str:
        rows = [
            f"texts unread: {self.unread} of {self.needed} that need an answer",
            f"recipes planned: {self.planned}",
            f"  of them for the flag alone: {self.flag_alone}",
            f"  of them queued for the worker: {self.still_due}",
        ]
        rows += [f"  lines of class {cls}: {self.lines[cls]}" for cls in CLASSES]
        rows += [f"  a line's figure: {why}: {n}" for why, n in sorted(self.figures.items())]
        rows += [f"recipes skipped, {why}: {n}" for why, n in sorted(self.skipped.items())]
        return "\n".join(rows)


def text_key(text: str) -> str:
    """What a line's text is held by: a hash of it as rows are matched (NFKC, single spaces, case folded)."""
    return hashlib.sha256(_normalised(text).encode("utf-8")).hexdigest()


_MEASURE_WORDS = "|".join(re.escape(w) for w in sorted(VOLUME_WORDS | WEIGHT_WORDS, key=len, reverse=True))
_FIGURE_WORDS = "|".join(sorted({*WORDS, "half", "quarter"}, key=len, reverse=True))
#: The end of a figure, in digits or words, and what may join it to a unit.
_FIGURE_END = rf"(?:[\d\u00bc-\u00be\u2150-\u215e]|\b(?:an?|{_FIGURE_WORDS})(?=[\s\-\u2010\u2011\u2012\u2013\u2014]))"
_JOIN = r"[\s\-\u2010\u2011\u2012\u2013\u2014]*"
#: A figure with a weight's or a volume's unit straight after it.
_MEASURE_FIGURE = re.compile(rf"{_FIGURE_END}{_JOIN}(?:{_MEASURE_WORDS})(?![^\W\d_])")
#: The words and marks of a length. They only tell that a line writes one.
_LENGTH_WORDS = r"inch(?:es)?|cms?|mms?|(?:centi|milli)met(?:re|er)s?"
_LENGTH = re.compile(rf"(?:{_LENGTH_WORDS}|in\.)(?![^\W\d_])")
#: A figure with a length after it: a word of one, "in." (or "in" with no space), or an inch mark with no space.
_LENGTH_FIGURE = re.compile(
    rf"{_FIGURE_END}(?:{_JOIN}(?P<unit>{_LENGTH.pattern})"
    r"|(?:[\-\u2010\u2011]?in(?![^\W\d_])|[\"\u2033\u201d]|''|\u2032\u2032))"
)


def _is_own_amount(read: StructuredIngredient, text: str, unit_at: int) -> bool:
    """
    Whether the length at ``unit_at`` is what the line counts ("2 inches ginger"): its figure opens the line and is
    the stored amount, with no hyphen between, and the stored unit opens with a length. Else a line of one 2-inch
    piece, stored as two pieces, would take a piece's figure.
    """
    lead = _LEADING.match(text)
    if lead is None or lead.end() != unit_at or not text[unit_at - 1].isspace() or read.amount is None:
        return False
    figure = _leading_figure(text, read.unit)
    return _LENGTH.match(normalise_food(read.unit or "")) is not None and _close(figure, read.amount)


def writes_size(line: Mapping[str, object], read: StructuredIngredient) -> bool:
    """
    Whether a counted line's own words write a size, so that its figure is its own and no key's: it holds a second
    measure, or its text writes a figure with a weight's or a volume's unit after it, or with a length that is not
    the line's own amount ("2-inch piece ginger"; so also "in 1-inch pieces"). A count's amount and unit are no
    weight or volume, so such a figure is not the line's amount, wherever it stands ("1 pound can beans").

    The lengths are a list of words that name one, to tell that a line writes a size. They are not a unit-conversion
    table: no unit's size is stored (P2).
    """
    if line_kind(read.unit) is not None:
        return False
    text = normalise_food(read.fallback_string)
    # As stored, not as ``read`` has it: the model reads a Decimal there as null.
    if line.get("also_amount") is not None or _MEASURE_FIGURE.search(text) is not None:
        return True
    return any(
        not _is_own_amount(read, text, m.start("unit")) for m in _LENGTH_FIGURE.finditer(text)
    )


def line_key(line: Mapping[str, object], read: StructuredIngredient, reply: Optional[Said]) -> Optional[FactKey]:
    """
    The key of a stored line's figure, as the food and form ``line`` holds once its answer is in it. Its text's reply
    is read for the unit and amount even where the line already holds a food, so the key of a line this plan fills
    is its key on the next plan too.
    """
    food, form = line.get("measure_food"), line.get("measure_form")
    if not isinstance(food, str):
        return None
    unit, amount = (reply.unit, reply.amount) if isinstance(reply, Reply) else (None, None)
    return fact_key(read, food, form if isinstance(form, str) else None, unit, amount)


def _planned_line(
    line: Mapping[str, Any], replies: Mapping[str, Said], sheet: Sheet, report: Report
) -> Dict[str, Any]:
    """A stored line as the full plan writes it."""
    read = StructuredIngredient.model_validate(line)
    asked = read.kind == "ingredient" and read.amount is not None
    reply = replies.get(text_key(read.fallback_string))
    waiting = line.get("measure_food") in (None, "")
    # A line that has its food keeps it, so it takes nothing of a reply: an empty answer, and its key's figure.
    answer = (reply.answer if isinstance(reply, Reply) else reply) if waiting else {}
    named = apply_facts(line, answer, figure=None, keep_own=False)
    if answer is None or not asked:
        report.figures["not answered"] += asked
        return named
    key = line_key(named, read, reply)
    sized = writes_size(named, read)
    figure = sheet.get(key) if key is not None and not sized else None
    report.figures[
        "its own, its words write a size" if sized
        else "its own, it has no key" if key is None
        else "its key has none" if figure is None
        else "its key's"
    ] += 1
    return apply_facts(line, answer, figure=figure, keep_own=key is None or sized)


def _planned_lines(
    lines: Sequence[Mapping[str, Any]], replies: Mapping[str, Said], sheet: Sheet, full: bool, report: Report
) -> List[Dict[str, Any]]:
    if full:
        return [_planned_line(line, replies, sheet, report) for line in lines]
    return [apply_facts(line, None, figure=None, keep_own=False) for line in lines]


def _classes_moved(line: Mapping[str, Any], planned: Mapping[str, Any]) -> List[int]:
    moved = {name for name in MEASURE_FIELDS if line.get(name) is not planned.get(name)}
    added = moved & {"also_amount", "also_unit"}
    found = {ALSO} if added else set()
    if moved & set(_FOOD_FIELDS) or ("also_each" in moved and not added):
        found.add(FOOD)
    found |= {cls for cls, name in ((DENSITY, "g_per_ml"), (ITEM, "g_each")) if name in moved}
    return sorted(found)


def _only_facts_move(row: Row, written: str) -> None:
    """The array about to be written, read back, is the one read in every key but the facts', to the digit."""

    def rest(lines: Sequence[Mapping[str, Any]]) -> List[str]:
        return [dump({k: v for k, v in line.items() if k not in MEASURE_FIELDS}) for line in lines]

    if rest(parse(written)) != rest(row.lines):
        raise RuntimeError(f"recipe {row.id}: the plan moves more than a line's facts")


def _why_skipped(row: Row) -> Optional[str]:
    if row.facts_due:
        return "queued"
    if row.derived_rev != row.body_rev:
        return "stale"
    if row.text is None:
        return "no lines"
    if row.lines is UNREADABLE:
        return "unreadable"
    if not isinstance(row.lines, list):
        return "not an array"
    try:
        due_dicts(row.lines)
    except ValidationError:
        return "a line the model refuses"
    if any(not isinstance(line.get("measure_food"), (str, type(None))) for line in row.lines):
        # The model reads it as null and the rules do not fill it, so the line would be due for ever.
        return "a food that is not text"
    return None


class TooManyUnreadError(ValueError):
    """More was never read than a full plan may queue for the worker."""


def _needed(rows: Sequence[Row]) -> Dict[str, StructuredIngredient]:
    """The first line of each text, by ``text_key``, of the lines that can be asked about and have no food."""
    texts: Dict[str, StructuredIngredient] = {}
    for row in rows:
        none = [{**line, "measure_food": None} if line.get("measure_food") == "" else line for line in row.lines]
        for line in due_dicts(none).values():
            texts.setdefault(text_key(line.fallback_string), line)
    return texts


def texts_to_ask(rows: Sequence[Row]) -> Dict[str, StructuredIngredient]:
    """One line of each text that a full plan of ``rows`` needs an answer for."""
    return _needed([row for row in rows if _why_skipped(row) is None])


def _count_unread(rows: Sequence[Row], replies: Mapping[str, Said], report: Report) -> None:
    """Of the rows to be planned, the texts that need an answer, and those unread."""
    texts = _needed(rows).keys()
    report.needed, report.unread = len(texts), len(texts - replies.keys())


def plan(
    rows: Sequence[Row], replies: Mapping[str, Said], sheet: Sheet, classes: Sequence[int],
    report: Optional[Report] = None, *, allow_unread: int = 0, allow_queued: int = 0,
) -> List[Change]:
    """
    Each recipe's write, of class 1 alone or of all four. ``replies`` are by ``text_key``, ``sheet`` by key.
    ``report`` is filled in. Only a full plan writes ``facts_due``: a row with a line never read is queued for the
    worker, by its flag alone where nothing else of it moves.

    Raises:
        TooManyUnreadError: more than one in a hundred of the texts that need an answer were never read, and more
            than ``allow_unread`` of them; or more than two in a hundred of the recipes planned would be queued, and
            more than ``allow_queued`` of them, as one common text could. The worker asks each, and that is paid for.
    """
    if tuple(classes) not in ((ALSO,), CLASSES):
        raise ValueError(f"a plan's classes are {(ALSO,)} or {CLASSES}")
    if len({row.id for row in rows}) < len(rows):
        raise ValueError("a recipe was read twice")
    full = tuple(classes) == CLASSES
    report = Report() if report is None else report
    held: List[Row] = []
    for row in rows:
        why = _why_skipped(row)
        if why is None:
            held.append(row)
        else:
            report.skipped[why] += 1
    if full:
        _count_unread(held, replies, report)
    changes: List[Change] = []
    for row in held:
        planned = _planned_lines(row.lines, replies, sheet, full, report)
        written = dump(planned)
        due = bool(due_dicts(planned)) if full else None
        change = Change(row.id, row.text or "", row.md5, written, row.body_rev, row.derived_rev, due)
        if not change.moves_lines and not due:
            report.skipped["unchanged"] += 1
            continue
        _only_facts_move(row, written)
        changes.append(change)
        report.planned += 1
        report.flag_alone += not change.moves_lines
        report.still_due += bool(due)
        for line, new in zip(row.lines, planned, strict=True):
            report.lines.update(_classes_moved(line, new))
    # Only a full plan counts either of them.
    over = []
    if report.unread * 100 > report.needed and report.unread > allow_unread:
        over.append(f"--allow-unread {report.unread}")
    if report.still_due * 100 > 2 * report.planned and report.still_due > allow_queued:
        over.append(f"--allow-queued {report.still_due}")
    if over:
        raise TooManyUnreadError(
            f"{report.unread} of {report.needed} texts that need an answer were never read (the limit is 1%), and "
            f"{report.still_due} of {report.planned} recipes would be queued for the worker (2%): ask the texts, or "
            f"pass {' '.join(over)}"
        )
    return changes


# ── SQL ────────────────────────────────────────────────────────────────────────

def _quote(text: str) -> str:
    """A string literal in pure ASCII, so the file survives any shell or code page on its way to psql.

    Non-ASCII text becomes a Unicode escape literal (U&'...', with standard_conforming_strings on).
    """
    if text.isascii():
        return "'" + text.replace("'", "''") + "'"
    out = []
    for ch in text:
        if ch == "'":
            out.append("''")
        elif ch == "\\":
            out.append("\\\\")
        elif ch.isascii():
            out.append(ch)
        elif ord(ch) <= 0xFFFF:
            out.append(f"\\{ord(ch):04x}")
        else:
            out.append(f"\\+{ord(ch):06X}")
    return "U&'" + "".join(out) + "'"


def _jsonb(text: str) -> str:
    return f"{_quote(text)}::jsonb"


def _id(change: Change, of: str = "") -> str:
    return f"{of}id = {_quote(change.id)}::uuid"


def _hash_is(value: str, of: str = "") -> str:
    return f"md5({of}structured_ingredients::text) = {value}"


def _count(matches: Sequence[str], name: str) -> str:
    """How many rows match any of ``matches``, beside how many were planned."""
    any_of = "\n    or ".join(f"({match})" for match in matches) or "false"
    return (
        f"select (select count(*) from public.recipes r\n  where {any_of}) as {name},\n  {len(matches)} as planned;\n"
    )


def chunks(changes: Sequence[Change]) -> List[Sequence[Change]]:
    return [changes[n : n + CHUNK] for n in range(0, len(changes), CHUNK)]


def _transaction(statements: Sequence[str], matches: Sequence[str], commit: bool, note: str = "") -> str:
    """
    ``matches`` are what each row holds once written; that this transaction wrote it is asked of each, because a row
    it left may hold the same.
    """
    here = [f"{match} and r.xmin = pg_current_xact_id()::xid" for match in matches]
    return (
        f"begin;\nset local standard_conforming_strings = on;\n{note}\n" + "\n".join(statements)
        + "\n\n-- changed should equal planned; a shortfall is rows that moved.\n"
        + _count(here, "changed") + f"\n{'commit' if commit else 'rollback'};\n"
    )


def _update(c: Change, text: str, due: Optional[bool], where: str) -> str:
    """``text`` as the array where the change moves it, and ``due`` as the flag where it writes that."""
    sets = [f"structured_ingredients = {_jsonb(text)}"] if c.moves_lines else []
    if due is not None:
        sets.append(f"facts_due = {'true' if due else 'false'}")
    return f"update public.recipes set {', '.join(sets)}\n where {where};"


def _revisions(c: Change, of: str, due: bool) -> str:
    flag = f"{of}facts_due" if due else f"not {of}facts_due"
    return f"{of}body_rev = {c.body_rev} and {of}derived_rev = {c.derived_rev} and {flag}"


def _as_written(c: Change, of: str = "") -> str:
    """The row as its write left it: the array, by the database's own text of it, the revisions and the flag."""
    array = _hash_is(f"md5({_jsonb(c.written)}::text)", of)
    return f"{_id(c, of)} and {array} and {_revisions(c, of, bool(c.facts_due))}"


def _as_read(c: Change, of: str = "") -> str:
    """The row as it was read: its array, its revisions, and not queued."""
    return f"{_id(c, of)} and {_hash_is(_quote(c.md5), of)} and {_revisions(c, of, False)}"


def render_sql(changes: Sequence[Change], commit: bool) -> str:
    """The writes: each hundred a transaction of its own, ending in ROLLBACK unless ``commit``."""
    return "\n".join(
        _transaction(
            [_update(c, c.written, c.facts_due, _as_read(c)) for c in part],
            [_as_written(c, "r.") for c in part],
            commit,
        )
        for part in chunks(changes)
    )


def guards_sql(changes: Sequence[Change]) -> str:
    """Read-only: how many of the planned rows would pass their guard now."""
    return _count([_as_read(c, "r.") for c in changes], "pass")


def render_undo(record: Sequence[Change], commit: bool = False) -> str:
    """
    The way back: each row still as its write left it gets its first text, and is not queued where the write said
    whether it was. Undo the newest of several passes first: a row a newer one wrote is left.
    """
    note = "-- The newest pass is undone first: this leaves a row that a newer one wrote.\n"
    return "\n".join(
        _transaction(
            [_update(c, c.before, None if c.facts_due is None else False, _as_written(c)) for c in part],
            [_as_read(c, "r.") for c in part],
            commit,
            note,
        )
        for part in chunks(record)
    )


# ── the record ─────────────────────────────────────────────────────────────────

def write_record(changes: Sequence[Change], path: Path) -> None:
    """The before-image, its hash and what is written, one recipe a line, in the plan's order."""
    write_lines([asdict(c) for c in changes], path)


def read_record(path: Path) -> List[Change]:
    record = [Change(**held) for held in _read_lines(path)]
    for c in record:
        _checked(asdict(c))
        if _md5(c.before) != c.md5:
            raise ValueError(f"recipe {c.id}: the record's text is not its hash's")
    return record


# ── the replies file ───────────────────────────────────────────────────────────

class RefusedError(Exception):
    """Why ``ask`` may not start."""


class RepliesError(Exception):
    """The replies file is not one a run may go on with. Its message holds no word of a line."""


TOKENS = ("prompt_tokens", "output_tokens", "thought_tokens")
_CALL = frozenset({"call", "at"})
_TOKENS = frozenset({"call", *TOKENS})
_TRIED = frozenset({"tried"})
_TEXT = frozenset({"key", "outcome", "answer", "unit", "amount", "state", "call", "day"})
_KEY = re.compile(r"[0-9a-f]{64}")


def _now() -> datetime.datetime:
    """The time, in UTC."""
    return datetime.datetime.now(datetime.timezone.utc)


def _today() -> str:
    return _now().date().isoformat()


def _checked_day(raw: Any) -> None:
    if not isinstance(raw, str) or datetime.date.fromisoformat(raw).isoformat() != raw:
        raise ValueError("no day")


def _checked_time(raw: Any) -> datetime.datetime:
    time = datetime.datetime.fromisoformat(raw)
    if time.utcoffset() != datetime.timedelta(0) or time.isoformat() != raw:
        raise ValueError("no time")
    return time


#: The daily ceiling's window. Google counts a Pacific day, which this holds whole and needs no time zone's rules for.
DAY = datetime.timedelta(hours=24)


@dataclass
class Replies:
    """
    A replies file as read: its stamp, what was said of each text by ``text_key``, and the calls and tokens spent.
    After the stamp a line is of a batch's texts about to be tried, of a call (both written before it is made, so one
    that gives nothing is known too), of a call's tokens, or of a text's reply. ``tried`` is how many times each text
    was, whether or not it was read.
    """

    stamp: Mapping[str, Any]
    said: Dict[str, Said] = field(default_factory=dict)
    tried: "Counter[str]" = field(default_factory=Counter)
    calls: int = 0
    made_at: List[datetime.datetime] = field(default_factory=list)
    tokens: "Counter[str]" = field(default_factory=Counter)
    end: int = 0
    cut: int = 0

    def take(self, record: Any) -> None:
        """One line after the stamp. A malformed one raises ``ValueError`` or ``TypeError``."""
        keys = frozenset(record) if isinstance(record, dict) else None
        if keys == _CALL:
            time = _checked_time(record["at"])
            if type(record["call"]) is not int or record["call"] != self.calls + 1:
                raise ValueError("a call out of its turn")
            self.calls += 1
            self.made_at.append(time)
        elif keys == _TRIED:
            tried = record["tried"]
            if not isinstance(tried, list) or not tried or not all(map(_KEY.fullmatch, tried)):
                raise ValueError("no texts' keys")
            if len(set(tried)) < len(tried):
                raise ValueError("a text tried twice in one batch")
            self.tried.update(tried)
        elif keys == _TOKENS:
            counts = {name: record[name] for name in TOKENS if record[name] is not None}
            if record["call"] != self.calls or any(type(n) is not int or n < 0 for n in counts.values()):
                raise ValueError("tokens of no call")
            self.tokens.update(counts)
        elif keys == _TEXT:
            self._take_text(record)
        else:
            raise ValueError("no line of a replies file")

    def lately(self) -> int:
        """The calls made in the last 24 hours, or later than now by this clock."""
        since = _now() - DAY
        return sum(time > since for time in self.made_at)

    def _take_text(self, record: Mapping[str, Any]) -> None:
        key, call, answer, state = record["key"], record["call"], record["answer"], record["state"]
        _checked_day(record["day"])
        if not _KEY.fullmatch(key) or key in self.said:
            raise ValueError("no text's key, or one that is there twice")
        if type(call) is not int or not 1 <= call <= self.calls:
            raise ValueError("a reply of no call")
        if not isinstance(answer, dict) or not (state is None or isinstance(state, str)):
            raise TypeError("no answer")
        rest = [record["unit"], record["amount"], state]
        if record["outcome"] == "answered" and answer:
            reply = Reply(answer, record["unit"], record["amount"])
            if [reply.unit, reply.amount] != rest[:2]:
                raise TypeError("a unit or an amount of the wrong type")
            self.said[key] = reply
        elif record["outcome"] == "given_up" and not answer and rest == [None] * 3:
            self.said[key] = {}
        else:
            raise ValueError("no outcome")


def read_replies(path: Path) -> Replies:
    """
    A replies file. A last line that was cut is not read: ``cut`` is its length, ``end`` where the whole lines end.

    Raises:
        RepliesError: it has no whole first line, or a whole line that is malformed.
    """
    data = path.read_bytes()
    end = data.rfind(b"\n") + 1
    replies: Optional[Replies] = None
    for n, line in enumerate(data[:end].split(b"\n")[:-1], 1):
        try:
            record = json.loads(line.decode("ascii"), parse_constant=_no_constant)
            if replies is None:
                replies = Replies(dict(record), end=end, cut=len(data) - end)
            else:
                replies.take(record)
        except (ValueError, TypeError, RecursionError):
            raise RepliesError(f"{path}: line {n} is malformed") from None
    if replies is None:
        raise RepliesError(f"{path}: line 1 is not a whole line, so it is no replies file")
    return replies


def check_stamp(replies: Replies, stamp: Mapping[str, Any], path: Path) -> None:
    """Refuses a file of another model, prompt, batch or truth file: its replies and this run's are not one set."""
    held = {name: value for name, value in replies.stamp.items() if name != "created"}
    if held != stamp:
        raise RepliesError(f"{path} was made with {dict(replies.stamp)}, and this run is of {dict(stamp)}")


class Journal:
    """The one writer of a replies file: what is appended is on the disk before ``append`` returns."""

    def __init__(self, path: Path, replies: Replies) -> None:
        self._replies = replies
        self._out: BinaryIO
        if replies.end:
            self._out = path.open("r+b")
            if self._out.seek(0, os.SEEK_END) != replies.end + replies.cut:
                raise RepliesError("another run is writing the replies file")
            self._out.truncate(replies.end)
        else:
            self._out = path.open("xb")
            self._write([replies.stamp])

    def append(self, records: Sequence[Mapping[str, Any]]) -> None:
        self._write(records)
        for record in records:
            self._replies.take(record)

    def _write(self, records: Sequence[Mapping[str, Any]]) -> None:
        data = "".join(json.dumps(record, allow_nan=False) + "\n" for record in records).encode("ascii")
        try:
            if self._out.seek(0, os.SEEK_END) != self._replies.end:
                raise RepliesError("another run is writing the replies file")
            self._out.write(data)
            self._out.flush()
            os.fsync(self._out.fileno())
        except OSError as exc:
            raise RepliesError(f"the replies file cannot be written: {type(exc).__name__}") from exc
        self._replies.end += len(data)

    def close(self) -> None:
        try:
            self._out.close()  # tries again what a failed write left
        except OSError as exc:
            raise RepliesError(f"the replies file cannot be written: {type(exc).__name__}") from exc


@contextmanager
def lock(path: Path) -> Iterator[None]:
    """
    Holds ``path`` for one run, by the operating system's lock on a file beside it, which a run that is killed lets
    go too. The file stays: to delete it would let a second run lock another of its name.

    Raises:
        RefusedError: another run holds it.
    """
    with Path(f"{path.resolve()}.lock").open("ab") as held:
        try:
            if sys.platform == "win32":
                import msvcrt  # noqa: PLC0415

                msvcrt.locking(held.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # noqa: PLC0415

                fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RefusedError(f"{path}: another run holds it") from exc
        yield


# ── asking ─────────────────────────────────────────────────────────────────────

#: The exit codes of ``ask``, beside argparse's 2 for a refusal and Python's 1 for a defect.
DONE, STOPPED, QUOTA, FAILED, UNREAD = 0, 3, 4, 5, 6
#: The calls a batch takes where each succeeds: its own, and one for the texts that one left out.
CALLS_A_BATCH = 2
FAILURES = 3
SEED = "measure facts, 2026-12-01"
#: How a call fails. Anything else is a defect and ends the run.
_FAILS = (genai_errors.APIError, httpx.HTTPError, OSError, ValueError, RuntimeError)


class CallsSpentError(Exception):
    """A call that may not be made: the run's calls, or the day's, are spent."""


class BrakeUnreadError(Exception):
    """A brake whose state could not be read, so it is on."""


def ask_order(texts: Mapping[str, T]) -> List[T]:
    """``texts`` shuffled, alike every time, and a text more or less reorders no other: the first of it is a sample."""
    return [texts[key] for key in sorted(texts, key=lambda key: hashlib.sha256(f"{SEED}:{key}".encode()).digest())]


def batch_size(tried: int) -> int:
    """How many texts that were tried so many times share a call: half as many each time, so one that spoils its
    call's reply is soon alone."""
    return max(1, BATCH >> tried)


def batches_to_ask(texts: Mapping[str, T], replies: Replies) -> List[List[Tuple[str, T]]]:
    """
    The texts ``replies`` holds nothing of, by key, in the batches they are asked in: those never tried first, then
    those tried once and left unread, and so on, each group in ``ask_order``.
    """
    groups: Dict[int, List[Tuple[str, T]]] = defaultdict(list)
    for key, text in ask_order({key: (key, text) for key, text in texts.items() if key not in replies.said}):
        groups[replies.tried[key]].append((key, text))
    found: List[List[Tuple[str, T]]] = []
    for tried, group in sorted(groups.items(), key=lambda item: item[0]):
        size = batch_size(tried)
        found += [group[start : start + size] for start in range(0, len(group), size)]
    return found


class CountedClient:
    """
    A model client that counts each call it makes, a re-ask's and a retry's too, in the replies file before it makes
    it, and makes none past the run's budget or the day's.
    """

    def __init__(
        self, client: Any, journal: Journal, replies: Replies, *, max_calls: int, ceiling: Optional[int]
    ) -> None:
        self.models = self
        self.made = 0
        self._client, self._journal, self._replies = client, journal, replies
        self._max_calls, self._ceiling = max_calls, ceiling

    def why_no_room(self, calls: int) -> Optional[str]:
        """Why ``calls`` more may not be made now."""
        if self._max_calls - self.made < calls:
            return "--max-calls leaves no room for another batch"
        if self._ceiling is not None and self._ceiling - self._replies.lately() < calls:
            return "--daily-ceiling leaves no room for another batch today"
        return None

    def generate_content(self, **kwargs: Any) -> Any:
        if self.why_no_room(1) is not None:
            raise CallsSpentError("the calls allowed are spent")
        self._journal.append([{"call": self._replies.calls + 1, "at": _now().isoformat()}])
        self.made += 1
        response = self._client.models.generate_content(**kwargs)
        used = getattr(response, "usage_metadata", None)
        if used is not None:
            counts = [getattr(used, f"{name}_token_count", None) for name in ("prompt", "candidates", "thoughts")]
            kept = [n if type(n) is int and n >= 0 else None for n in counts]
            self._journal.append([{"call": self._replies.calls, **dict(zip(TOKENS, kept, strict=True))}])
        return response


@dataclass(frozen=True)
class Brakes:
    """What stops a run before a batch. Each is read anew, and one that cannot be read is on."""

    paused: Callable[[], bool]
    queued: Callable[[], int]
    importing: Callable[[], int]

    def why(self) -> Optional[str]:
        try:
            if self.paused():
                return "AI is paused"
            if queued := self.queued():
                return f"{queued} recipes wait in the facts queue"
            if jobs := self.importing():
                return f"{jobs} import jobs are running"
        except BrakeUnreadError as exc:
            return f"a brake could not be read: {exc}"
        return None


def _read(query: Callable[[], Any]) -> Any:
    """A query's result. Whatever keeps it from being read is a ``BrakeUnreadError``."""
    from supabase import PostgrestAPIError  # noqa: PLC0415

    try:
        return query().limit(1).execute()
    except (httpx.HTTPError, OSError, ValueError, TypeError, LookupError, PostgrestAPIError) as exc:
        raise BrakeUnreadError(type(exc).__name__) from exc


def read_brakes(sb: Any) -> Brakes:
    """The brakes as the database holds them. Every query only reads, and an answer not as it should be is none."""

    def paused() -> bool:
        # As AiGate.paused asks it, which reads a missing row as not paused.
        rows = _read(lambda: sb.table("ai_settings").select("paused").eq("id", True)).data
        values = [row.get("paused") for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        if len(values) != 1 or not isinstance(values[0], bool):
            raise BrakeUnreadError("ai_settings has no one row that says")
        return values[0]

    def count(query: Callable[[], Any]) -> int:
        found = _read(query).count
        if type(found) is not int:
            raise BrakeUnreadError("no count")
        return found

    return Brakes(
        paused=paused,
        queued=lambda: count(lambda: sb.table("recipes").select("id", count="exact").eq("facts_due", True)),
        importing=lambda: count(
            lambda: sb.table("ingestion_jobs").select("id", count="exact")
            .eq("kind", "ingest").in_("status", ["pending", "running"])
        ),
    )


#: How many of the snapshot's recipes are looked for in the database whose brakes are to be read.
PROBE = 50


def check_database(sb: Any, rows: Sequence[Row]) -> None:
    """Refuses a database that holds none of the snapshot's recipes: its brakes would be another's."""
    try:
        found = _read(lambda: sb.table("recipes").select("id").in_("id", [row.id for row in rows[:PROBE]])).data
    except BrakeUnreadError as exc:
        raise RefusedError(f"whether the database is the snapshot's could not be read: {exc}") from exc
    if not found:
        raise RefusedError("the database holds none of the snapshot's recipes")


@dataclass(frozen=True)
class _Kept:
    """What is kept of a text's row."""

    reply: Reply
    state: Optional[str]
    call: int


@dataclass
class Asked:
    """A run in counts: never a line's words."""

    asked: int = 0
    answered: int = 0
    no_food: int = 0
    given_up: int = 0
    failed: "Counter[str]" = field(default_factory=Counter)
    why: str = "an error"

    @property
    def unread(self) -> int:
        return self.asked - self.answered - self.given_up

    def kept(self, records: Sequence[Mapping[str, Any]]) -> None:
        """Counts texts that are now in the file."""
        for record in records:
            if record["outcome"] == "answered":
                self.answered += 1
                self.no_food += not _names_food(record)
            else:
                self.given_up += 1

    def text(self, made: int, replies: Replies) -> str:
        rows = [
            f"asked: {self.asked}",
            f"answered: {self.answered}",
            f"  of them with no food: {self.no_food}",
            f"given up: {self.given_up}",
            f"unread: {self.unread}",
            f"calls: {made} ({replies.calls} in the file, {replies.lately()} in the last 24 hours)",
            *(f"{name}: {replies.tokens[name]} in the file" for name in TOKENS),
            *(f"batches failed, {name}: {n}" for name, n in sorted(self.failed.items())),
            f"ended: {self.why}",
        ]
        return "\n".join(rows)


def _text_record(key: str, got: Union[_Kept, Mapping[str, object]], call: int) -> Dict[str, Any]:
    """A text's line: its reply, or given up after ``call``."""
    if not isinstance(got, _Kept):
        nothing: Dict[str, Any] = {"answer": {}, "unit": None, "amount": None, "state": None}
        return {"key": key, "outcome": "given_up", **nothing, "call": call, "day": _today()}
    reply = got.reply
    return {
        "key": key, "outcome": "answered", "answer": dict(reply.answer), "unit": reply.unit, "amount": reply.amount,
        "state": got.state, "call": got.call, "day": _today(),
    }


def _names_food(record: Mapping[str, Any]) -> bool:
    food = record["answer"].get("food")
    return isinstance(food, str) and bool(food.strip())


def ask(
    texts: Mapping[str, StructuredIngredient], client: CountedClient, journal: Journal, replies: Replies,
    brakes: Brakes, report: Asked, limiter: Optional[GlobalRateLimiter] = None,
) -> int:
    """
    Asks each text that ``replies`` holds nothing of, a batch at a time, each batch in the file before the next; the
    exit code. Stops before a batch at a brake or where the budget has no room for it. A quota or a cancel stops it
    and nothing of that batch is kept. A batch whose call fails is unread, and the third in a row that is not well
    stops it.

    A batch is well when an answer of it names a food. What a batch gave up is kept only where half its texts or more
    were answered with a food, and is held back until a later batch is well; so is all that one which is not well
    answered. An outage whose replies read and are empty, or nearly so, settles no text. At a clean end, at a brake or
    at the budget, what was given up and is held back is kept and the rest is unread; where the run stops for anything
    else all that is held back is unread. An unread text is asked by the next run (``batches_to_ask``).
    """

    def kept(row: Dict[str, Any]) -> _Kept:
        state = row.get("state")
        return _Kept(read_reply(row), state if isinstance(state, str) else None, replies.calls)

    def write(records: Sequence[Mapping[str, Any]]) -> None:
        if records:
            journal.append(records)
            report.kept(records)

    def end(why: str, code: int) -> int:
        write([record for record in held if record["outcome"] == "given_up"])
        report.why = why
        return code

    in_a_row = 0
    held: List[Dict[str, Any]] = []
    for batch in batches_to_ask(texts, replies):
        why = client.why_no_room(CALLS_A_BATCH) or brakes.why()
        if why is not None:
            return end(why, STOPPED)
        journal.append([{"tried": [key for key, _ in batch]}])
        lines = [StoredLine(n, x.fallback_string, x.unit, x.amount) for n, (_, x) in enumerate(batch)]
        found: Mapping[int, Union[_Kept, Mapping[str, object]]] = {}
        try:
            found = ask_lines(lines, client, limiter=limiter, read=kept)
        except (DailyQuotaExhaustedError, JobCancelledError) as exc:
            report.why = f"the quota or a cancel: {type(exc).__name__}"
            return QUOTA
        except CallsSpentError:
            return end("a batch's retries spent the calls allowed, so nothing of it is kept", STOPPED)
        except _FAILS as exc:
            if isinstance(exc, genai_errors.APIError) and exc.code == 429:
                report.why = "the rate limit held through every retry"
                return QUOTA
            report.failed[type(exc).__name__] += 1
        records = [_text_record(key, found[n], replies.calls) for n, (key, _) in enumerate(batch) if n in found]
        report.asked += len(batch)
        answered = [record for record in records if record["outcome"] == "answered"]
        foods = sum(map(_names_food, records))
        if foods:
            write(held + answered)
            held = [record for record in records if record["outcome"] == "given_up" and 2 * foods >= len(batch)]
            in_a_row = 0
            continue
        held += answered
        in_a_row += 1
        if in_a_row == FAILURES:
            report.why = f"{FAILURES} batches in a row had no answer that names a food"
            return FAILED
    end("every text was asked", DONE)
    if report.unread:
        report.why = f"every text was asked, and {report.unread} texts are unread: the same command asks them again"
        return UNREAD
    return DONE


# ── the command ────────────────────────────────────────────────────────────────

def _database(url: str, key: str) -> Any:
    from supabase import create_client  # noqa: PLC0415

    return create_client(url, key)


def _gemini_client(key: str) -> Any:
    """The client whose calls are paid for, by ``key`` whatever the environment holds: built under ``ask --live``."""
    from google import genai  # noqa: PLC0415

    return genai.Client(api_key=key, vertexai=False)


def _client(env_file: Optional[Path]) -> Any:
    env: Dict[str, str] = dict(os.environ)
    if env_file is not None:
        from dotenv import dotenv_values  # noqa: PLC0415

        env.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    return _database(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"])


@dataclass(frozen=True)
class LiveKeys:
    """Whose database and whose account a paid run is of."""

    url: str
    database: str = field(repr=False)
    model: str = field(repr=False)

    @property
    def project(self) -> str:
        return (urlsplit(self.url).hostname or "").split(".")[0]


def live_keys(env_file: Path) -> LiveKeys:
    """The keys as ``env_file`` has them, none taken from the environment. Raises ``RefusedError`` for one missing."""
    from dotenv import dotenv_values  # noqa: PLC0415

    held = dotenv_values(env_file, interpolate=False)
    values = []
    for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_API_KEY"):
        value = (held.get(name) or "").strip()
        if not value:
            raise RefusedError(f"{env_file} has no {name}")
        values.append(value)
    keys = LiveKeys(*values)
    if not keys.project:
        raise RefusedError(f"{env_file}: SUPABASE_URL names no host")
    return keys


def _in_a_repository(path: Path) -> Optional[str]:
    """Why a file of owner data may not be there, whether it exists or not."""
    inside = any((parent / ".git").exists() for parent in path.resolve().parents)
    return f"{path} is inside a repository" if inside else None


def _refused(path: Path) -> Optional[str]:
    """Why a new file of owner data may not go there."""
    return _in_a_repository(path) or (f"{path} exists, and is never written over" if path.exists() else None)


def _write_sql(files: Sequence[Tuple[str, str]], folder: Path) -> None:
    folder.mkdir(parents=True)
    for name, sql in files:
        with (folder / name).open("x", encoding="ascii", newline="\n") as out:
            out.write(sql)


def _classes(text: str) -> Tuple[int, ...]:
    for classes in ((ALSO,), CLASSES):
        if text == ",".join(map(str, classes)):
            return classes
    raise argparse.ArgumentTypeError(
        "give 1 or 1,2,5,6. Other classes apart lose something: 2 before 1 loses the each-or-total of a second "
        "measure that 1 adds, and 2 before 5 and 6 loses a line's own figure, which is taken with its food"
    )


def _above_nothing(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("at least 1")
    return number


def _check_scored() -> None:
    """Refuses a model other than the one whose score is recorded."""
    scored = json.loads(SCORES.read_text(encoding="utf-8"))["model"]
    if gemini.GEMINI_MODEL != scored:
        raise RefusedError(f"the model is {gemini.GEMINI_MODEL}, and {scored} is the one that was scored")


def _held(path: Path) -> Replies:
    """The replies a run goes on with."""
    stamp = measure_benchmark.stamp("refine")
    try:
        replies = read_replies(path) if path.exists() else Replies({**stamp, "created": _today()})
        check_stamp(replies, stamp, path)
    except RepliesError as exc:
        raise RefusedError(str(exc)) from exc
    return replies


def _to_ask(args: argparse.Namespace) -> Tuple[Replies, List[Row], Dict[str, StructuredIngredient], int]:
    """The replies held, the snapshot's rows, the texts they need, and how many calls they are, re-asks aside."""
    replies, rows = _held(args.replies), load_rows(args.snapshot)
    if replies.cut:
        print(f"1 cut line, of {replies.cut} bytes, is dropped from the end of the replies file")
    texts = texts_to_ask(rows)
    left, calls = len(texts.keys() - replies.said.keys()), len(batches_to_ask(texts, replies))
    print(f"{left} texts to ask of {len(texts)}: {calls} calls, and up to as many again for re-asks")
    return replies, rows, texts, calls


def _ask(args: argparse.Namespace) -> int:
    """The ``ask`` command. Raises ``RefusedError`` before any call, and before the replies file is touched."""
    _check_scored()
    if not args.live:
        if _to_ask(args)[-1]:
            print("nothing was called: pass --live to ask them")
        return DONE
    keys = live_keys(args.env_file)
    with lock(args.replies):
        replies, rows, texts, calls = _to_ask(args)
        if not calls:
            return DONE
        print(f"project: {keys.project}")
        database = _database(keys.url, keys.database)
        check_database(database, rows)
        model, report = _gemini_client(keys.model), Asked()
        journal = Journal(args.replies, replies)
        client = CountedClient(model, journal, replies, max_calls=args.max_calls, ceiling=args.daily_ceiling)
        try:
            return ask(texts, client, journal, replies, read_brakes(database), report, GlobalRateLimiter())
        finally:
            print(report.text(client.made, replies))
            journal.close()


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Cayenne's measure facts: the backfill's plan, SQL and undo.", allow_abbrev=False
    )
    subs = ap.add_subparsers(dest="what", required=True)
    read = subs.add_parser("snapshot", help="Read every recipe's array, as text, into a new file.", allow_abbrev=False)
    read.add_argument("--out", type=Path, required=True)
    read.add_argument("--env-file", type=Path, help="Read SUPABASE_URL and the service key from this file.")
    make = subs.add_parser("plan", help="Write the guarded SQL and its record.", allow_abbrev=False)
    make.add_argument("--snapshot", type=Path, required=True)
    make.add_argument("--classes", type=_classes, required=True, help="1 or 1,2,5,6 (for now 1 alone).")
    put = subs.add_parser("ask", help="Ask the texts with no reply yet (paid, only with --live).", allow_abbrev=False)
    put.add_argument("--snapshot", type=Path, required=True)
    put.add_argument("--replies", type=Path, required=True, help="Outside any repository; gone on with if it exists.")
    put.add_argument("--max-calls", type=_above_nothing, required=True, help="This run's calls, retries included.")
    put.add_argument("--daily-ceiling", type=_above_nothing, help="The calls of any 24 hours, every run's on the file.")
    put.add_argument("--env-file", type=Path, help="Holds GOOGLE_API_KEY, SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    put.add_argument("--live", action="store_true", help="Make the calls.")
    back = subs.add_parser("undo", help="Write the SQL that takes a record's writes back.", allow_abbrev=False)
    for sub in (make, back):
        sub.add_argument("--sql", type=Path, required=True, help="A new folder, outside any repository.")
        sub.add_argument("--record", type=Path, required=True)
        sub.add_argument("--commit", action="store_true", help="End each transaction in COMMIT, not ROLLBACK.")
    args = ap.parse_args(argv)
    if args.what == "ask":
        if why := _in_a_repository(args.replies):
            ap.error(why)
        if args.live and args.env_file is None:
            ap.error("--live needs --env-file: whose database and whose account is never taken from the environment")
        try:
            return _ask(args)
        except RefusedError as exc:
            ap.error(str(exc))
    outputs = {"snapshot": ["out"], "plan": ["sql", "record"], "undo": ["sql"]}[args.what]
    for why in filter(None, (_refused(getattr(args, name)) for name in outputs)):
        ap.error(why)
    if args.what == "snapshot":
        records = snapshot(_client(args.env_file))
        write_lines(records, args.out)
        print(f"{len(records)} recipes read")
        return 0
    if args.what == "undo":
        record = read_record(args.record)
        undos = [(f"{n:03}.sql", render_undo(part, args.commit)) for n, part in enumerate(chunks(record), 1)]
        _write_sql(undos, args.sql)
        print(f"{len(record)} recipes to undo")
        return 0
    if args.classes != (ALSO,):
        ap.error("--classes: 1,2,5,6 cannot be planned until this command reads the replies and the sheet")
    report = Report()
    changes = plan(load_rows(args.snapshot), {}, {}, args.classes, report)
    write_record(changes, args.record)  # before any SQL that could be run: it is the only way back
    files: List[Tuple[str, str]] = []
    for n, part in enumerate(chunks(changes), 1):
        files += [(f"{n:03}.sql", render_sql(part, args.commit)), (f"guards-{n:03}.sql", guards_sql(part))]
    _write_sql(files, args.sql)
    print(report.text())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
