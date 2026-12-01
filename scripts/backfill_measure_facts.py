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
    # undo, guarded by what was written
    python scripts/backfill_measure_facts.py undo --record <records>/record.jsonl --sql <records>/undo

Where a recipe was written by more than one pass, undo the newest pass first: the undo of an older one leaves a row
that a newer one wrote.

The SQL is pure ASCII, so it survives any shell or code page. A verification shortfall is rows that moved since the
snapshot: they were left alone. Nothing here prints or logs a line's words.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, Union

from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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
from recipeparser.core.stored_facts import Reply, _normalised  # noqa: E402
from recipeparser.core.unit_kinds import VOLUME_WORDS, WEIGHT_WORDS  # noqa: E402
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient  # noqa: E402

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


def _count_unread(rows: Sequence[Row], replies: Mapping[str, Said], report: Report) -> None:
    """Of the rows to be planned, the texts of the lines that can be asked about and have no food, and those unread."""
    texts = set()
    for row in rows:
        none = [{**line, "measure_food": None} if line.get("measure_food") == "" else line for line in row.lines]
        texts |= {text_key(line.fallback_string) for line in due_dicts(none).values()}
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


# ── the command ────────────────────────────────────────────────────────────────

def _client(env_file: Optional[Path]) -> Any:
    from supabase import create_client  # noqa: PLC0415

    env: Dict[str, str] = dict(os.environ)
    if env_file is not None:
        from dotenv import dotenv_values  # noqa: PLC0415

        env.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    return create_client(env["SUPABASE_URL"], env["SUPABASE_SERVICE_ROLE_KEY"])


def _refused(path: Path) -> Optional[str]:
    """Why a file of owner data may not go there."""
    if any((parent / ".git").exists() for parent in path.resolve().parents):
        return f"{path} is inside a repository"
    return f"{path} exists, and is never written over" if path.exists() else None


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


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Cayenne's measure facts: the backfill's plan, SQL and undo.")
    subs = ap.add_subparsers(dest="what", required=True)
    read = subs.add_parser("snapshot", help="Read every recipe's array, as text, into a new file.")
    read.add_argument("--out", type=Path, required=True)
    read.add_argument("--env-file", type=Path, help="Read SUPABASE_URL and the service key from this file.")
    make = subs.add_parser("plan", help="Write the guarded SQL and its record.")
    make.add_argument("--snapshot", type=Path, required=True)
    make.add_argument("--classes", type=_classes, required=True, help="1 or 1,2,5,6 (for now 1 alone).")
    back = subs.add_parser("undo", help="Write the SQL that takes a record's writes back.")
    for sub in (make, back):
        sub.add_argument("--sql", type=Path, required=True, help="A new folder, outside any repository.")
        sub.add_argument("--record", type=Path, required=True)
        sub.add_argument("--commit", action="store_true", help="End each transaction in COMMIT, not ROLLBACK.")
    args = ap.parse_args(argv)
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
