"""
One-off (Cayenne's measure facts, step 3): every stored ingredient line with an amount gets its measure facts.
Design: Cayenne docs/superpowers/specs/2026-11-29-measure-facts-design.md, *The backfill*.

Classes, planned together and reported apart. A plan is of class 1 alone, of 1, 2, 5 and 6, or of class 3 alone: a
class of 2, 5 and 6 planned by itself loses something a later one could not give back.
    1  the writer's second measure, settled from the line's own words on every line; an open count line its reply's
       each-or-total (the recompute)
    2  the food and form a reply names, and each-or-total beside a stored second measure (the full plan's)
    3  the state a text's stored reply gave, on a weight or volume line with an amount and none
    5  the key's figure on a weight or volume line
    6  the key's figure on a counted line

This script only reads and plans. ``plan`` writes SQL files, each one transaction of at most 100 recipes: a guarded
UPDATE per recipe, a verification SELECT, and ROLLBACK -- or COMMIT with --commit. The guard is the md5 of the array
as the database writes it, body_rev, derived_rev and not facts_due, so an edit, a regeneration, a facts write or a
queued recipe between the read and the write wins. Numbers the script does not change are written back as read.

A campaign, in order. <r> is the records folder: made by hand, outside every repository, as its files hold owner data.
Each file is new at every pass (here -1 is pass 1's) but replies.jsonl, which the whole campaign goes on with. That
file is step 3's; the recompute keeps its own, recompute-replies.jsonl.

    # 1. read; <env> holds SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY, and for --live GOOGLE_API_KEY
    python scripts/backfill_measure_facts.py snapshot --out <r>/snapshot-1.jsonl --env-file <env>
    # 2. ask each text the snapshot's lines need an answer for; paid for, and only with --live
    python scripts/backfill_measure_facts.py ask --snapshot <r>/snapshot-1.jsonl --replies <r>/replies.jsonl \
        --max-calls 20 [--daily-ceiling 500] --env-file <env> --live
    # 3. where 2 took long: a snapshot again, and the texts it adds asked. A sheet is of one snapshot and of the replies
    #    as they are, so neither is touched between 4 and 6
    # 4. one figure for each key, scored against the truth file
    python scripts/backfill_measure_facts.py sheet --snapshot <r>/snapshot-1.jsonl --replies <r>/replies.jsonl \
        --truth tests/fixtures/measure_truth.json --out <r>/sheet-1.csv --first
    # 5. the owner edits owner_value in <r>/sheet-1.csv, and saves it as a CSV in UTF-8
    # 6. plan every class from the sheet: to look at (each NNN.sql ends in ROLLBACK), and the same to write
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-1.jsonl --classes 1,2,5,6 \
        --replies <r>/replies.jsonl --sheet <r>/sheet-1.csv --sql <r>/dry-1 --record <r>/dry-1.jsonl
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-1.jsonl --classes 1,2,5,6 \
        --replies <r>/replies.jsonl --sheet <r>/sheet-1.csv --sql <r>/sql-1 --record <r>/record-1.jsonl --commit
    # 7. the way back, BEFORE anything is committed: the record of every pass so far, oldest first
    python scripts/backfill_measure_facts.py undo <r>/record-1.jsonl --out <r>/undo-1 --commit
    # 8. guards-001.sql (read-only: how many rows 001.sql would change), then dry-1/001.sql, then sql-1/001.sql, its
    #    verification read, then the rest, one file at a time
    psql -v ON_ERROR_STOP=1 -f <r>/sql-1/001.sql
    # 9. once the facts queue has no claimable work, again from 1, with the sheet of the pass before and every
    #    record so far
    python scripts/backfill_measure_facts.py sheet ... --out <r>/sheet-2.csv --previous <r>/sheet-1.csv
    python scripts/backfill_measure_facts.py undo <r>/record-1.jsonl <r>/record-2.jsonl --out <r>/undo-2 --commit

The campaign ends when a plan has no recipe: ``plan`` then exits 0, whatever is given up or unread.

Class 3 is a campaign of its own, once Cayenne's step 4b is live. It reads the state each text's reply in replies.jsonl
gave, makes no call and needs no sheet, and a line whose text has no answered reply stays null. Its record goes after
every record so far, and so does its undo. Here -s is its pass's:

    python scripts/backfill_measure_facts.py snapshot --out <r>/snapshot-s.jsonl --env-file <env>
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-s.jsonl --classes 3 \
        --replies <r>/replies.jsonl --sql <r>/dry-s --record <r>/dry-s.jsonl
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-s.jsonl --classes 3 \
        --replies <r>/replies.jsonl --sql <r>/sql-s --record <r>/record-s.jsonl --commit
    python scripts/backfill_measure_facts.py undo <r>/record-1.jsonl ... <r>/record-s.jsonl --out <r>/undo-s --commit
    # then guards-001.sql, dry-s/001.sql, and sql-s/001.sql and the rest, one file at a time, as in 8

It runs again, from a new snapshot (-s numbered on), until a plan has no recipe.

The recompute is a campaign of its own, after class 3's. It settles every stored line's second measure from its own
words, and asks again only the open count lines whose figure moved; a reply gives it each or total and nothing else.
Its replies go in recompute-replies.jsonl, apart from replies.jsonl. Here -r1 is its first pass's, and a second pass
(-r2) is numbered on:

    # 1. read-only snapshot of production, and a read-only recipes export for measure-census --recipes, on the
    #    owner's yes
    python scripts/backfill_measure_facts.py snapshot --out <r>/snapshot-r1.jsonl --env-file <env>
    # 2. the dry plan, without replies: the count by outcome, the keys to ask and the listing
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-r1.jsonl --classes 1 \
        --sql <r>/dry-r1 --record <r>/dry-r1.jsonl --to-ask <r>/ask-r1.txt --listing <r>/listing-r1.jsonl
    # 3. once the facts queue has no claimable work, ask those keys: paid for, the call count stated, the owner's yes
    python scripts/backfill_measure_facts.py ask --snapshot <r>/snapshot-r1.jsonl --keys <r>/ask-r1.txt \
        --replies <r>/recompute-replies.jsonl --max-calls N --env-file <env> --live
    # 4. the dry plan again with the replies, through Cayenne's measure-census --states <record> --recipes <the
    #    export of 1>, to the owner
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-r1.jsonl --classes 1 \
        --replies <r>/recompute-replies.jsonl --sql <r>/dry-r1b --record <r>/dry-r1b.jsonl \
        --listing <r>/listing-r1b.jsonl
    # 5. the committed plan, which writes record-r1.jsonl; nothing is run yet
    python scripts/backfill_measure_facts.py plan --snapshot <r>/snapshot-r1.jsonl --classes 1 \
        --replies <r>/recompute-replies.jsonl --sql <r>/sql-r1 --record <r>/record-r1.jsonl \
        --listing <r>/listing-r1c.jsonl --commit
    # 6. the way back, BEFORE anything is committed: every record so far, oldest first; then guards-001.sql,
    #    dry-r1b/001.sql, and sql-r1/001.sql and the rest, one file at a time
    python scripts/backfill_measure_facts.py undo <r>/record-1.jsonl ... <r>/record-r1.jsonl --out <r>/undo-r1 \
        --commit
    # 7. one more pass from a new snapshot (-r2), once the facts queue has no claimable work, by the same gates

The recompute ends when a pass plans no recipe; its listing then names every recipe it did not write, with its reason.

Without ON_ERROR_STOP psql goes on after a failed statement. No savepoint and no ON_ERROR_ROLLBACK: a chunk is one
transaction, and the verification asks which rows this one wrote. A chunk that fails, or is a deadlock's victim, has
written nothing: run the same file again. A row that a file run twice has written is left, by its guard.

To go back, run undo-01.sql, undo-02.sql and so on of the last folder, in that order: the newest write is undone first.
To go back over the newest pass alone, run its files (each names its pass and its chunk) and stop. Two passes that
planned one write of a row cannot be told apart by it, so an older pass's file run first can take back a row that its
own pass never wrote. Each record's first line has its id and the time it was made, and ``undo`` refuses one with none,
one that is there twice, and any that are not in the order of their times. It cannot tell that a record was left out,
or that a dry plan's is there. After the whole campaign was undone and begun again, only the records made since are
given: an older one's writes are gone.

To delete when the undo window has passed, and class 3 and the recompute are run, all in <r>: snapshot-*.jsonl,
replies.jsonl and recompute-replies.jsonl and their .lock files, ask-*.txt, listing-*.jsonl, sheet-*.csv and every
copy a spreadsheet made, dry-* and sql-* (folders and records), undo-*, and record-*.jsonl, the before-images, last.

``ask`` goes on where its replies file ends, and refuses one made with another model, prompt, batch or truth file, one
another run holds, a model that was not scored, and a database that holds none of the snapshot's recipes. The model's
and the database's keys are the --env-file's and nothing else's. It stops before a batch when AI is paused, a recipe in
the facts queue can be claimed or is being worked on (one whose claim is held, or whose derived data is stale, is
counted and printed, and is no brake), an import runs, one of these cannot be read, or fewer than two calls are left of
--max-calls (this run's) or --daily-ceiling (any 24 hours', every run's on that file, so Google's Pacific day's too).
Each call is counted before it is made, re-asks and retries too, so neither is passed: a batch whose retries would pass
one is dropped. A text left out of two replies is given up only where the model has shown it is well (``ask``). Its
exit codes: 0 every text has its reply, or none was to be asked (no --live); 2 refused before any call; 3 stopped by a
brake or the budget; 4 by a quota or a cancel; 5 by three batches in a row with no answer that names a food; 6 every
text was asked and some are unread; 1 anything else. Run again, the same command asks the texts never tried, then those
tried and left unread, in smaller batches each time, so a text that can never be read holds up no other for long. One
that was asked by itself and is unread still is said: go on without it, by ``plan --allow-unread``.

``sheet`` takes a key's figure from its different texts, one vote each: a reply's answer, or where a text has none the
worker's on its lines. On a later pass it is given the sheet before (a first one is refused where the library looks
written), whose keys keep their figures: a line written from that sheet would vote with what was written on it, and the
figures would move with every pass. The owner writes ``owner_value`` and nothing else (a sort aside): a number, or
"none", which gives the key no figure: none is written on its lines, and one stored is left as it is. To remove a wrong
figure already written, undo its chunk, and first every newer one. The sheet's ``owner_value`` is the only way a
correction reaches a plan.

The SQL is pure ASCII, so it survives any shell or code page. A verification shortfall is rows that moved since the
snapshot: they were left alone. Nothing here prints or logs a line's words.
"""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import json
import os
import re
import statistics
import sys
import uuid
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from typing import (
    Any,
    BinaryIO,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Literal,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
    Union,
    cast,
    get_args,
)
from urllib.parse import urlsplit

import httpx
from google.genai import errors as genai_errors
from pydantic import AwareDatetime, TypeAdapter, ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser import config, gemini  # noqa: E402
from recipeparser.core.count_tokens import WORDS  # noqa: E402
from recipeparser.core.measure_facts import (  # noqa: E402
    _ALSO,
    OUTCOMES,
    FactKey,
    LineFacts,
    NoKey,
    WhyNotTaken,
    _as_number,
    _key_text,
    apply_facts,
    check_facts,
    due_dicts,
    fact_key,
    facts_of,
    fill_dict,
    held_state,
    is_asked_again,
    key_or_why,
    key_singular,
    line_kind,
    normalised_text,
    settle_line,
    taken_each,
)
from recipeparser.core.measure_words import (  # noqa: E402
    _LEADING,
    _MEASURE_WORD,
    _close,
    _leading_figure,
    normalise_food,
)
from recipeparser.core.rate_limiter import GlobalRateLimiter  # noqa: E402
from recipeparser.core.stored_facts import (  # noqa: E402
    BATCH,
    Reply,
    StoredLine,
    ask_lines,
    read_reply,
)
from recipeparser.core.unit_kinds import SIZE_WORDS  # noqa: E402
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
ALSO, FOOD, STATE, DENSITY, ITEM = 1, 2, 3, 5, 6
#: The reply's outcome of its own: an each or total taken from it, beside the outcome of the line's words.
TAKEN = "each or total from its reply"
#: Why an asked line is left open, as ``report.left`` lists it.
_LINE_WHY = frozenset({"not answered", "given up", *get_args(WhyNotTaken)})
CLASSES = (ALSO, FOOD, DENSITY, ITEM)
_FOOD_FIELDS = ("measure_food", "measure_form")
COLUMNS = (
    "id,text:structured_ingredients::text,body_rev,derived_rev,facts_due,derived_attempts,derived_attempts_rev,"
    "facts_claimed_at"
)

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
    derived_attempts: int
    derived_attempts_rev: int
    facts_claimed_at: Optional[str]
    read_at: str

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


def _checked_read(record: Mapping[str, Any]) -> None:
    """What a snapshot's row holds beyond a change's: its attempts, its claim and when it was read."""
    for name in ("derived_attempts", "derived_attempts_rev"):
        if type(record[name]) is not int:
            raise TypeError(f"{name} must be an integer")
    claimed = record["facts_claimed_at"]
    if claimed is not None and not isinstance(claimed, str):
        raise TypeError("facts_claimed_at must be None or a string")
    try:
        _TIME.validate_python(record["read_at"])
    except ValidationError as err:
        raise TypeError("read_at must be a time with its zone") from err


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
    _checked_read(record)
    if type(due) is not bool or not (text is None or isinstance(text, str)):
        raise TypeError("facts_due must be a boolean and text a string")
    lines = None if text is None else _lines_of(text)
    return Row(
        record["id"], text, lines, record["body_rev"], record["derived_rev"], due, record["derived_attempts"],
        record["derived_attempts_rev"], record["facts_claimed_at"], record["read_at"],
    )


def snapshot(client: Any) -> List[Dict[str, Any]]:
    """Every recipe's array as text, with what guards it, by id: a row deleted or added meanwhile moves no page."""
    records: List[Dict[str, Any]] = []
    while True:
        query = client.table("recipes").select(COLUMNS).order("id").limit(PAGE)
        page = (query.gt("id", records[-1]["id"]) if records else query).execute().data or []
        if not page:
            return records
        at = _now().isoformat()  # when this page came back
        records.extend({**record, "read_at": at} for record in page)


def write_lines(records: Sequence[Mapping[str, Any]], path: Path) -> None:
    """One JSON object a line, in a new file: one that exists is never written over."""
    with path.open("x", encoding="ascii", newline="\n") as out:
        out.writelines(json.dumps(record) + "\n" for record in records)


def _read_lines(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="ascii").split("\n") if line]


def load_rows(path: Path) -> List[Row]:
    """
    A snapshot's rows.

    Raises:
        RefusedError: a line of it is not a snapshot's, as the census's are not.
    """
    wanted = {
        "id", "text", "body_rev", "derived_rev", "facts_due", "derived_attempts", "derived_attempts_rev",
        "facts_claimed_at", "read_at",
    }
    try:
        records = _read_lines(path)
    except (ValueError, RecursionError):
        records = [{}]
    if not all(isinstance(record, dict) and wanted <= record.keys() for record in records):
        raise RefusedError(f"{path} is not a snapshot: read one with this script's snapshot command")
    return [read_row(record) for record in records]


# ── the plan ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Change:
    """One recipe's planned write. ``facts_due`` is None where the plan does not write the flag (class 1 or 3)."""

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
    given_up: int = 0
    lines: "Counter[int]" = field(default_factory=Counter)
    recompute: bool = False
    outcomes: "Counter[str]" = field(default_factory=Counter)
    moved: List[Dict[str, object]] = field(default_factory=list)
    to_ask: Set[str] = field(default_factory=set)
    skipped: "Counter[str]" = field(default_factory=Counter)
    left: List[Dict[str, object]] = field(default_factory=list)
    figures: "Counter[str]" = field(default_factory=Counter)

    def texts(self) -> List[str]:
        return [
            f"texts unread: {self.unread} of {self.needed} that need an answer",
            f"texts given up: {self.given_up} of {self.needed} that need an answer",
        ]

    def text(self) -> str:
        rows = [
            *self.texts(),
            f"recipes planned: {self.planned}",
            f"  of them for the flag alone: {self.flag_alone}",
            f"  of them queued for the worker: {self.still_due}",
        ]
        if self.recompute:
            rows += [f"  lines {outcome}: {self.outcomes[outcome]}" for outcome in OUTCOMES[1:]]
            rows += [f"  lines {TAKEN}: {self.outcomes[TAKEN]}", f"  texts to ask: {len(self.to_ask)}"]
            open_lines = Counter(str(e["why"]) for e in self.left if "text" in e and e["why"] in _LINE_WHY)
            rows += [f"  asked lines left open, {why}: {n}" for why, n in sorted(open_lines.items())]
        else:
            shown = (STATE,) if STATE in self.lines else CLASSES  # class 3 is planned alone
            rows += [f"  lines of class {cls}: {self.lines[cls]}" for cls in shown]
        rows += [f"  a line's figure: {why}: {n}" for why, n in sorted(self.figures.items())]
        rows += [f"recipes skipped, {why}: {n}" for why, n in sorted(self.skipped.items())]
        return "\n".join(rows)


def text_key(text: str) -> str:
    """What a line's text is held by: a hash of it as rows are matched (NFKC, single spaces, case folded)."""
    return hashlib.sha256(normalised_text(text).encode("utf-8")).hexdigest()


_FIGURE_WORDS = "|".join(sorted({*WORDS, "half", "quarter"}, key=len, reverse=True))
#: The end of a figure, in digits or words, and what may join it to a unit.
_FIGURE_END = rf"(?:[\d\u00bc-\u00be\u2150-\u215e]|\b(?:an?|{_FIGURE_WORDS})(?=[\s\-\u2010\u2011\u2012\u2013\u2014]))"
_JOIN = r"[\s\-\u2010\u2011\u2012\u2013\u2014]*"
#: A figure with a weight's or a volume's unit straight after it.
_MEASURE_FIGURE = re.compile(rf"{_FIGURE_END}{_JOIN}(?:{_MEASURE_WORD})(?![^\W\d_])")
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


def line_key(
    line: Mapping[str, object], read: StructuredIngredient, reply: Optional[Said]
) -> Union[FactKey, NoKey]:
    """
    The key of a stored line's figure, or why it has none, as the food and form ``line`` holds once its answer is in
    it. Its text's reply is read for the unit and amount even where the line already holds a food, so the key of a
    line this plan fills is its key on the next plan too.
    """
    food, form = line.get("measure_food"), line.get("measure_form")
    if not isinstance(food, str):
        return "shape"
    unit, amount = (reply.unit, reply.amount) if isinstance(reply, Reply) else (None, None)
    return key_or_why(read, food, form if isinstance(form, str) else None, unit, amount)


@dataclass(frozen=True)
class _Keyed:
    """A stored line, what was said of it and the key of its figure: the one reading of both the sheet and the plan.
    ``named`` is the line with its food; ``settled`` says that it is one to ask about and has an answer."""

    read: StructuredIngredient
    text: str
    reply: Optional[Said]
    waiting: bool
    answer: Optional[Mapping[str, object]]
    named: Dict[str, Any]
    asked: bool
    settled: bool
    key: Optional[FactKey]
    sized: bool
    disagrees: bool

    @property
    def why_own(self) -> Optional[str]:
        """Why a settled line whose reply counts the same keeps its own figure: it takes no key's and has no vote."""
        return "its words write a size" if self.sized else "it has no key" if self.key is None else None

    @property
    def why_out(self) -> Optional[str]:
        """Why a line asked about is in no key of the sheet."""
        if not self.settled:
            return "not answered"
        return "its reply counts something else" if self.disagrees else self.why_own


def _keyed(line: Mapping[str, Any], replies: Mapping[str, Said]) -> _Keyed:
    read = StructuredIngredient.model_validate(line)
    asked = read.kind == "ingredient" and read.amount is not None
    text = text_key(read.fallback_string)
    reply = replies.get(text)
    waiting = line.get("measure_food") in (None, "")
    # A line that has its food keeps it, so it takes nothing of a reply: an empty answer, and its key's figure.
    answer = (reply.answer if isinstance(reply, Reply) else reply) if waiting else {}
    named = apply_facts(line, answer, figure=None, keep_own=False)
    settled = asked and answer is not None
    found = line_key(named, read, reply) if settled else None
    key = found if isinstance(found, FactKey) else None
    sized = settled and writes_size(named, read)
    return _Keyed(read, text, reply, waiting, answer, named, asked, settled, key, sized, found == "disagrees")


def _planned_line(
    line: Mapping[str, Any], replies: Mapping[str, Said], sheet: Sheet, report: Report
) -> Dict[str, Any]:
    """
    A stored line as the full plan writes it. Where its reply counts something else no figure is written and a stored
    one is left; nor is the reply's each-or-total taken, which is of what it counts. Its food and form are.
    """
    this = _keyed(line, replies)
    if not this.settled:
        report.figures["not answered"] += this.asked
        return this.named
    reply_unit, reply_amount = (this.reply.unit, this.reply.amount) if isinstance(this.reply, Reply) else (None, None)
    taken = taken_each(
        this.read, this.named.get("measure_food"), this.named.get("measure_form"), this.answer or {},
        reply_unit, reply_amount, take_unknown=True,
    )
    answer = {**this.answer, "also_each": taken.each} if this.answer else this.answer
    if this.disagrees:
        report.figures[f"none, {this.why_out}"] += 1
        return apply_facts(line, answer, figure=None, keep_own=False)
    own = this.why_own
    figure = sheet.get(this.key) if own is None and this.key is not None else None
    report.figures[f"its own, {own}" if own else "its key has none" if figure is None else "its key's"] += 1
    return apply_facts(line, answer, figure=figure, keep_own=own is not None)


def _planned_lines(
    lines: Sequence[Mapping[str, Any]], replies: Mapping[str, Said], sheet: Sheet, report: Report
) -> List[Dict[str, Any]]:
    return [_planned_line(line, replies, sheet, report) for line in lines]


def _food_of(line: Mapping[str, Any], reply: Reply) -> object:
    food = line.get("measure_food")
    if isinstance(food, str) and food:
        return food
    return apply_facts(line, reply.answer, figure=None, keep_own=False).get("measure_food")


def _class_one(row: Row, replies: Mapping[str, Said], report: Report) -> List[Dict[str, Any]]:
    """
    Each line of ``row`` as class 1 writes it: its second measure settled against the one it held, and, for a line
    asked again, the each or total of its text's reply where it takes one. A line settled "unchanged" is the line as
    read, to the digit. Moved lines are counted by outcome and listed in ``report.moved``; an asked line left open is
    listed, with why, in ``report.left``.
    """
    planned: List[Dict[str, Any]] = []
    for place, line in enumerate(row.lines):
        read = StructuredIngredient.model_validate(line)
        settled = settle_line(read, line)
        out = dict(line) if settled.outcome == "unchanged" else {**line, **settled.fields}
        key = text_key(read.fallback_string)
        taken = None
        if is_asked_again(read, settled):
            report.to_ask.add(key)
            reply = replies.get(key)
            why: Optional[str]
            if reply is None:
                why = "not answered"
            elif not isinstance(reply, Reply):
                why = "given up"
            else:
                taken = taken_each(
                    read, _food_of(line, reply), line.get("measure_form"), reply.answer, reply.unit, reply.amount,
                    take_unknown=False,
                )
                why = taken.why_not
                if taken.each is not None:
                    out = fill_dict(out, LineFacts(None, None, None, None, taken.each))
            if why is not None:
                report.left.append({"id": row.id, "why": why, "line": place, "text": key})
        got = taken.each if taken is not None else None
        if settled.outcome != "unchanged":
            report.outcomes[settled.outcome] += 1
        if got is not None:
            report.outcomes[TAKEN] += 1
        if settled.outcome != "unchanged" or got is not None:
            report.moved.append(
                {"id": row.id, "line": place, "text": key, "outcome": settled.outcome, "taken": got}
            )
        planned.append(out)
    return planned


def _planned_state(line: Mapping[str, Any], replies: Replies, report: Report) -> Dict[str, Any]:
    """
    A stored line as class 3 writes it: as read, with the state its text's reply gave where ``held_state`` takes it.
    A line that could take a state and whose text has no answered reply is counted, as "state: no reply". A row
    with a line the model refuses never comes here (``_why_skipped``), so such a line raises.
    """
    read = StructuredIngredient.model_validate(line)
    text = text_key(read.fallback_string)
    state = held_state(read, replies.states.get(text))
    if state is not None:
        report.figures[f"state {state}"] += 1
        return {**line, "state": state}
    if held_state(read, "solid") is not None and not isinstance(replies.said.get(text), Reply):
        report.figures["state: no reply"] += 1
    return dict(line)


def _classes_moved(line: Mapping[str, Any], planned: Mapping[str, Any]) -> List[int]:
    moved = {name for name in MEASURE_FIELDS if line.get(name) is not planned.get(name)}
    added = moved & {"also_amount", "also_unit"}
    found = {ALSO} if added else set()
    if moved & set(_FOOD_FIELDS) or ("also_each" in moved and not added):
        found.add(FOOD)
    found |= {cls for cls, name in ((DENSITY, "g_per_ml"), (ITEM, "g_each")) if name in moved}
    return sorted(found)


def _state_moved(line: Mapping[str, Any], planned: Mapping[str, Any]) -> List[int]:
    return [STATE] if line.get("state") != planned.get("state") else []


def _only_facts_move(row: Row, written: str) -> None:
    """The array about to be written, read back, is the one read in every key but the facts', to the digit."""

    def rest(lines: Sequence[Mapping[str, Any]]) -> List[str]:
        return [dump({k: v for k, v in line.items() if k not in MEASURE_FIELDS}) for line in lines]

    if rest(parse(written)) != rest(row.lines):
        raise RuntimeError(f"recipe {row.id}: the plan moves more than a line's facts")


def _only_also_moves(row: Row, written: str) -> None:
    """The array about to be written, read back, is the one read in every key but the three ``also_*``, to the digit."""

    def rest(lines: Sequence[Mapping[str, Any]]) -> List[str]:
        return [dump({k: v for k, v in line.items() if k not in _ALSO}) for line in lines]

    if rest(parse(written)) != rest(row.lines):
        raise RuntimeError(f"recipe {row.id}: the plan moves more than a line's second measure")


def _only_state_moves(row: Row, written: str) -> None:
    """The array about to be written, read back, is the one read in every key but ``state``, to the digit."""

    def rest(lines: Sequence[Mapping[str, Any]]) -> List[str]:
        return [dump({k: v for k, v in line.items() if k != "state"}) for line in lines]

    if rest(parse(written)) != rest(row.lines):
        raise RuntimeError(f"recipe {row.id}: the plan moves more than a line's state")


def _food_not_text(line: Mapping[str, Any]) -> bool:
    return not isinstance(line.get("measure_food"), (str, type(None)))


def _why_skipped(row: Row) -> Optional[str]:
    if row.facts_due:
        queued = {"body_rev": row.body_rev, "derived_rev": row.derived_rev, "facts_claimed_at": row.facts_claimed_at}
        return {"stale": "stale", "held": "queued, held", "waiting": "queued"}[
            _claimable(queued, _TIME.validate_python(row.read_at))
        ]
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
    if any(_food_not_text(line) for line in row.lines):
        # The model reads it as null and the rules do not fill it, so the line would be due for ever.
        return "a food that is not text"
    return None


def _left(row: Row, why: str) -> Dict[str, object]:
    """
    One recipe not written, by id and why; a stale one with its revisions and attempts, a line by its place
    (``line`` is the 0-based place, as in ``due_dicts``).
    """
    entry: Dict[str, object] = {"id": row.id, "why": why}
    if why == "stale":
        entry.update(
            body_rev=row.body_rev, derived_rev=row.derived_rev, derived_attempts=row.derived_attempts,
            derived_attempts_rev=row.derived_attempts_rev,
        )
    elif why == "a line the model refuses":
        place = next(i for i, line in enumerate(row.lines) if not _model_reads(line))
        entry.update(line=place, text=_key_of(row.lines[place]))
    elif why == "a food that is not text":
        place = next(i for i, line in enumerate(row.lines) if _food_not_text(line))
        entry.update(line=place, text=_key_of(row.lines[place]))
    return entry


def _model_reads(line: Any) -> bool:
    try:
        due_dicts([line])
    except ValidationError:
        return False
    return True


def _key_of(line: Any) -> Optional[str]:
    """A line's ``text_key``, or None where its ``fallback_string`` is not text (or the line is no object)."""
    text = line.get("fallback_string") if isinstance(line, dict) else None
    return text_key(text) if isinstance(text, str) else None


def _held_rows(rows: Sequence[Row], report: Report) -> List[Row]:
    """The rows a plan is of; the others are counted by why they are not, and each is left in ``report.left``."""
    if len({row.id for row in rows}) < len(rows):
        raise ValueError("a recipe was read twice")
    held: List[Row] = []
    for row in rows:
        why = _why_skipped(row)
        if why is None:
            held.append(row)
        else:
            report.skipped[why] += 1
            report.left.append(_left(row, why))
    return held


class TooManyUnreadError(ValueError):
    """More was never read or given up than a full plan may leave, or would be queued for the worker."""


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
    """
    Of the rows to be planned, the texts that a full plan would settle or queue, those unread and those given up. One
    whose every line is settled with no food is not among them, unless its reply gives a line of it a food.
    """
    texts: Set[str] = set()
    for row in rows:
        texts.update(text_key(line.fallback_string) for line in due_dicts(row.lines).values())
        for line in row.lines:
            if line.get("measure_food") == "":
                this = _keyed(line, replies)
                if this.named["measure_food"]:
                    texts.add(this.text)
    report.needed, report.unread = len(texts), len(texts - replies.keys())
    report.given_up = sum(not isinstance(replies[text], Reply) for text in texts & replies.keys())


def plan(
    rows: Sequence[Row], replies: Union[Mapping[str, Said], Replies], sheet: Sheet, classes: Sequence[int],
    report: Optional[Report] = None, *, allow_unread: int = 0, allow_given_up: int = 0, allow_queued: int = 0,
) -> List[Change]:
    """
    Each recipe's write, of class 1 alone, of 1, 2, 5 and 6, or of class 3 alone. ``replies`` are by ``text_key``,
    ``sheet`` by key; class 3 takes the ``Replies`` read, whose states it writes, and no sheet. ``report`` is filled
    in. Only a full plan writes ``facts_due``: a row with a line never read is queued for the worker, by its flag
    alone where nothing else of it moves. Class 3 leaves a line whose text has no answered reply as it is, so neither
    limit below is of it.

    Raises:
        TooManyUnreadError: more than one in a hundred of the texts that need an answer were never read or were given
            up, and more than ``allow_unread`` were never read or more than ``allow_given_up`` given up; or more than
            two in a hundred of the recipes planned would be queued, and more than ``allow_queued`` of them, as one
            common text could. The worker asks each, and that is paid for. A plan of no recipe is never refused.
    """
    if tuple(classes) not in ((ALSO,), (STATE,), CLASSES):
        raise ValueError(f"a plan's classes are {(ALSO,)}, {(STATE,)} or {CLASSES}")
    full, state, one = tuple(classes) == CLASSES, tuple(classes) == (STATE,), tuple(classes) == (ALSO,)
    if state != isinstance(replies, Replies):
        raise TypeError("class 3, and only class 3, takes the Replies read, for their states")
    said: Mapping[str, Said] = {} if isinstance(replies, Replies) else replies
    report = Report() if report is None else report
    if state:
        report.lines[STATE] += 0  # so that the report is of class 3, whatever it writes
    report.recompute = one
    held = _held_rows(rows, report)
    if full:
        _count_unread(held, said, report)
    changes: List[Change] = []
    for row in held:
        if isinstance(replies, Replies):
            planned = [_planned_state(line, replies, report) for line in row.lines]
        elif one:
            planned = _class_one(row, said, report)
        else:
            planned = _planned_lines(row.lines, said, sheet, report)
        written = dump(planned)
        due = bool(due_dicts(planned)) if full else None
        change = Change(row.id, row.text or "", row.md5, written, row.body_rev, row.derived_rev, due)
        if not change.moves_lines and not due:
            report.skipped["unchanged"] += 1
            report.left.append({"id": row.id, "why": "unchanged"})
            continue
        (_only_state_moves if state else _only_also_moves if one else _only_facts_move)(row, written)
        changes.append(change)
        report.planned += 1
        report.flag_alone += not change.moves_lines
        report.still_due += bool(due)
        if not one:  # class 1 counts by outcome, in ``_class_one``
            moved = _state_moved if state else _classes_moved
            for line, new in zip(row.lines, planned, strict=True):
                report.lines.update(moved(line, new))
    # Only a full plan counts either of them.
    over, texts_over = [], (report.unread + report.given_up) * 100 > report.needed
    if texts_over and report.unread > allow_unread:
        over.append(f"--allow-unread {report.unread}")
    if texts_over and report.given_up > allow_given_up:
        over.append(f"--allow-given-up {report.given_up}")
    if report.still_due * 100 > 2 * report.planned and report.still_due > allow_queued:
        over.append(f"--allow-queued {report.still_due}")
    if over and changes:
        raise TooManyUnreadError(
            f"{report.unread} of {report.needed} texts that need an answer were never read and {report.given_up} were "
            f"given up (the limit is 1% together), and {report.still_due} of {report.planned} recipes would be queued "
            f"for the worker (2%): ask the texts, or pass {' '.join(over)}"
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


def _update(c: Change, text: str, due: Optional[bool], where: str, unclaim: bool = False) -> str:
    """``text`` as the array where the change moves it, and ``due`` as the flag where it writes that. ``unclaim`` takes
    the worker's claim off: a row with one that is held waits it out when it is queued again."""
    sets = [f"structured_ingredients = {_jsonb(text)}"] if c.moves_lines else []
    if due is not None:
        sets.append(f"facts_due = {'true' if due else 'false'}")
    if unclaim:
        sets.append("facts_claimed_at = null")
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


def render_undo(record: Sequence[Change], commit: bool = False, note: str = "") -> str:
    """
    The way back: each row still as its write left it gets its first text, and is not queued where the write said
    whether it was, nor claimed where the write queued it. ``note`` is each transaction's comment.
    """
    return "\n".join(
        _transaction(
            [
                _update(c, c.before, None if c.facts_due is None else False, _as_written(c), unclaim=bool(c.facts_due))
                for c in part
            ],
            [_as_read(c, "r.") for c in part],
            commit,
            note,
        )
        for part in chunks(record)
    )


def undo_files(records: Sequence[Sequence[Change]], commit: bool = False) -> List[Tuple[str, str]]:
    """
    The way back over a campaign's ``records``, oldest first: a file for each chunk that was planned, the last chunk of
    the newest pass first, named in the order they are run in.
    """
    parts = [(p, n, part) for p, record in enumerate(records, 1) for n, part in enumerate(chunks(record), 1)][::-1]
    width = max(2, len(str(len(parts))))
    files = []
    for at, (p, n, part) in enumerate(parts, 1):
        name = f"undo-{at:0{width}}.sql"
        note = (
            f"-- {name} of {len(parts)}: takes back {n:03}.sql of pass {p} of {len(records)}.\n"
            "-- Run these files in the order of their numbers: the newest write is undone first. An older one run\n"
            "-- before a newer one can take back rows that its own pass never wrote.\n"
        )
        files.append((name, render_undo(part, commit, note)))
    return files


# ── the record ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Record:
    """A plan's record: its id, when it was made (UTC) and its changes, in the plan's order."""

    id: str
    created: datetime.datetime
    changes: List[Change]


_RECORD_ID = re.compile(r"[0-9a-f]{32}")


def write_record(changes: Sequence[Change], path: Path) -> None:
    """The record's id and time, then each recipe's before-image, its hash and what is written, a line each."""
    header = {"record": uuid.uuid4().hex, "created": _now().isoformat()}
    write_lines([header, *(asdict(c) for c in changes)], path)


def read_record(path: Path) -> Record:
    """A record. One with no header, or whose text is not its hash's, raises ``ValueError`` or ``TypeError``."""
    header, *lines = _read_lines(path)
    if set(header) != {"record", "created"}:
        raise ValueError("the first line is no record's header")
    if not _RECORD_ID.fullmatch(header["record"]):
        raise ValueError("no record's id")
    record = Record(header["record"], _checked_time(header["created"]), [Change(**held) for held in lines])
    for c in record.changes:
        _checked(asdict(c))
        if _md5(c.before) != c.md5:
            raise ValueError(f"recipe {c.id}: the record's text is not its hash's")
    return record


def read_campaign(paths: Sequence[Path]) -> List[List[Change]]:
    """
    The changes of every pass, oldest first.

    Raises:
        RefusedError: a record is missing, has no header or is there twice, or they are not in the order of their
            times, each later than the one before: two of one time, to the microsecond, are refused. So is one that
            read a lower revision of a recipe than one before it, as a clock set back would have it.
    """
    records: List[Record] = []
    seen: Dict[str, Path] = {}
    revisions: Dict[str, Tuple[int, int]] = {}
    for path in paths:
        try:
            record = read_record(path)
        except (OSError, ValueError, TypeError, AttributeError, RecursionError) as exc:
            raise RefusedError(f"{path} is not a whole record of a plan: {type(exc).__name__}") from exc
        if record.id in seen:
            raise RefusedError(f"{path} is the same record as {seen[record.id]}: give each once")
        seen[record.id] = path
        if records and record.created <= records[-1].created:
            raise RefusedError(f"{path} was not made after the record before it: give the records oldest first")
        for c in record.changes:
            if (c.body_rev, c.derived_rev) < revisions.get(c.id, (0, 0)):
                raise RefusedError(f"{path} read recipe {c.id} before a record before it did: give them oldest first")
            revisions[c.id] = c.body_rev, c.derived_rev
        records.append(record)
    return [record.changes for record in records]


# ── the replies file ───────────────────────────────────────────────────────────

class RefusedError(Exception):
    """Why a command may not go on. Its message holds no word of a line."""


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
    After the stamp a line is of a call (written before it is made, so one that gives nothing is known too), of a
    call's tokens, of a batch's texts that were tried, or of a text's reply. ``tried`` is how many times each text was,
    whether or not it was read; a batch that the quota or a cancel stopped was not.
    """

    stamp: Mapping[str, Any]
    said: Dict[str, Said] = field(default_factory=dict)
    #: By ``text_key``, the state an answered text's reply gave, where it gave one. Only class 3 reads it.
    states: Dict[str, str] = field(default_factory=dict)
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
            if isinstance(state, str):
                self.states[key] = state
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
class Queue:
    """
    The recipes due in the facts queue: those that a worker can claim now or has claimed, and those that none can, as
    the claim is held (more than ``HELD`` ahead) or the derived data is stale.
    """

    waiting: int = 0
    held: int = 0
    stale: int = 0

    def text(self) -> str:
        stuck = self.held + self.stale
        return f"recipes due that no worker can claim now: {stuck} ({self.held} held, {self.stale} stale)"


@dataclass(frozen=True)
class Brakes:
    """What stops a run before a batch. Each is read anew, and one that cannot be read is on."""

    paused: Callable[[], bool]
    queue: Callable[[], Queue]
    importing: Callable[[], int]
    #: The queue as it was last read.
    last: List[Queue] = field(default_factory=list)

    def why(self) -> Optional[str]:
        try:
            if self.paused():
                return "AI is paused"
            self.last[:] = [self.queue()]
            if waiting := self.last[0].waiting:
                return f"{waiting} recipes wait in the facts queue"
            if jobs := self.importing():
                return f"{jobs} import jobs are running"
        except BrakeUnreadError as exc:
            return f"a brake could not be read: {exc}"
        return None


def _read(query: Callable[[], T]) -> T:
    """What ``query`` gives. Whatever keeps it from being read is a ``BrakeUnreadError``."""
    from supabase import PostgrestAPIError  # noqa: PLC0415

    try:
        return query()
    except (httpx.HTTPError, OSError, ValueError, TypeError, LookupError, PostgrestAPIError) as exc:
        raise BrakeUnreadError(type(exc).__name__) from exc


#: How far ahead a claim must be to be a hold. A failed ask's is about a day; a worker's own claim is of the database's
#: clock, which may be ahead of this one.
HELD = datetime.timedelta(minutes=10)
_TIME: TypeAdapter[datetime.datetime] = TypeAdapter(AwareDatetime)


def _claimable(row: Mapping[str, Any], now: datetime.datetime) -> str:
    """Which of a ``Queue``'s a row due is. One that is not as the database's are raises."""
    for name in ("body_rev", "derived_rev"):
        if type(row[name]) is not int:
            raise TypeError(f"{name} must be an integer")
    claimed = row["facts_claimed_at"]
    if claimed is not None and not isinstance(claimed, str):
        raise TypeError("facts_claimed_at must be a time")
    held = claimed is not None and _TIME.validate_python(claimed) > now + HELD
    return "stale" if row["derived_rev"] != row["body_rev"] else "held" if held else "waiting"


def _read_queue(sb: Any) -> Queue:
    """Every recipe due, read a page at a time, by id."""
    now, after = _now(), ""
    found: "Counter[str]" = Counter()
    while True:
        query = sb.table("recipes").select("id,body_rev,derived_rev,facts_claimed_at").eq("facts_due", True)
        page = (query.gt("id", after) if after else query).order("id").limit(PAGE).execute().data
        if not isinstance(page, list):
            raise TypeError("no rows")
        if not page:
            return Queue(**found)
        found.update(_claimable(row, now) for row in page)
        after = page[-1]["id"]


def read_brakes(sb: Any) -> Brakes:
    """The brakes as the database holds them. Every query only reads, and an answer not as it should be is none."""

    def paused() -> bool:
        # As AiGate.paused asks it, which reads a missing row as not paused.
        rows: Any = _read(lambda: sb.table("ai_settings").select("paused").eq("id", True).limit(1).execute().data)
        values = [row.get("paused") for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        if len(values) != 1 or not isinstance(values[0], bool):
            raise BrakeUnreadError("ai_settings has no one row that says")
        return values[0]

    def importing() -> int:
        found: Any = _read(
            lambda: sb.table("ingestion_jobs").select("id", count="exact")
            .eq("kind", "ingest").in_("status", ["pending", "running"]).limit(1).execute().count
        )
        if type(found) is not int:
            raise BrakeUnreadError("no count")
        return found

    return Brakes(paused=paused, queue=lambda: _read(lambda: _read_queue(sb)), importing=importing)


#: How many of the snapshot's recipes are looked for in the database whose brakes are to be read.
PROBE = 50


def check_database(sb: Any, rows: Sequence[Row]) -> None:
    """Refuses a database that holds none of the snapshot's recipes: its brakes would be another's."""
    try:
        ids = [row.id for row in rows[:PROBE]]
        found: Any = _read(lambda: sb.table("recipes").select("id").in_("id", ids).limit(1).execute().data)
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
        made, stopped = client.made, False
        lines = [StoredLine(n, x.fallback_string, x.unit, x.amount) for n, (_, x) in enumerate(batch)]
        found: Mapping[int, Union[_Kept, Mapping[str, object]]] = {}
        try:
            found = ask_lines(lines, client, limiter=limiter, read=kept)
        except (DailyQuotaExhaustedError, JobCancelledError) as exc:
            stopped = True
            report.why = f"the quota or a cancel: {type(exc).__name__}"
            return QUOTA
        except CallsSpentError:
            return end("a batch's retries spent the calls allowed, so nothing of it is kept", STOPPED)
        except _FAILS as exc:
            if isinstance(exc, genai_errors.APIError) and exc.code == 429:
                stopped = True
                report.why = "the rate limit held through every retry"
                return QUOTA
            report.failed[type(exc).__name__] += 1
        finally:
            if client.made > made and not stopped:
                journal.append([{"tried": [key for key, _ in batch]}])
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


# ── the sheet ──────────────────────────────────────────────────────────────────

#: A density key is its volume answers' where it has so many texts of them, and a key of so many lines needs them too.
ENOUGH_TEXTS = 3
MANY_LINES = 20
#: The highest answer over the lowest, or a seed over the median or the median over it, that is worth a look.
SPREAD = 1.5
#: How far the median may be under its own answers on the cup rows, and on how many rows that is a comparison.
WORSE = 0.05
COMPARABLE = 30
#: The keys the hand check begins with.
COMMONEST = 300
ScoreKind = Literal["cup", "spoon", "item"]
SCORE_KINDS: Tuple[ScoreKind, ...] = ("cup", "spoon", "item")

#: The foods whose weight of one is a cited constant of Cayenne's cayenne-web/src/lib/domain/convert.ts, where the
#: app weighs them: ``FOODS.eggs`` { whole, yolk, white } (convert.ts:88), found by ``isEggLine``'s word
#: (measurable.ts:36), ``FOODS.yolk`` (convert.ts:89) and ``FOODS.white`` (convert.ts:91), the last of which reads a
#: name that is only the whites too. Their figure is never seeded, so the constant stays the only owner of it.
EGG_PARTS: Mapping[str, str] = {"egg": "whole", "yolk": "yolk", "white": "white"}


def is_egg_key(key: FactKey) -> bool:
    """Whether a cited constant may answer a key: any food with the word egg or yolk, and the whites alone."""
    words = [key_singular(word) for word in key.food.split()]
    named = [word for word in words if word not in SIZE_WORDS]
    return "egg" in words or "yolk" in words or named == ["white"]


def _key_of_food(food: str, form: Optional[str], unit: Optional[str]) -> FactKey:
    """A truth row's key, by ``fact_key``: of a line that is its food, with its count word or any measure as unit."""
    line = StructuredIngredient(
        id="truth", kind="ingredient", amount=1, unit=unit, name=food, fallback_string=food
    )
    key = fact_key(line, food, form, None)
    if key is None:
        raise ValueError("a row of the truth file has no key")
    return key


def truth_densities(truth: Mapping[str, Any]) -> Dict[FactKey, Tuple[ScoreKind, float]]:
    """Each density key's true figure, one row for each: a cup's where it has one, as the surest, else the first."""
    found: Dict[FactKey, Tuple[ScoreKind, float]] = {}
    for row in truth["densities"]:
        key = _key_of_food(row["food"], row["form"], row["from"])
        kind: ScoreKind = "cup" if row["from"] == "cup" else "spoon"
        if key not in found or (kind == "cup" and found[key][0] != "cup"):
            found[key] = (kind, row["g_per_ml"])
    return found


def truth_items(truth: Mapping[str, Any]) -> Dict[FactKey, float]:
    """Each item key's true figure: the first row's of each."""
    found: Dict[FactKey, float] = {}
    for row in truth["items"]:
        found.setdefault(_key_of_food(row["food"], row["form"], row["count_word"] or None), row["g_each"])
    return found


def seeds(truth: Mapping[str, Any]) -> Dict[FactKey, float]:
    """
    The FoodData Central figure of each key that takes one, but an egg's. A density key's is the grams per millilitre
    of a truth row of its food and form, a cup's where there is one (``truth_densities``). An item key's is a truth
    row of its food, form and count word, or, for a key of no form where every row of its food and count word is a
    size, the row of ``medium``.
    """
    densities = {key: figure for key, (_, figure) in truth_densities(truth).items() if not is_egg_key(key)}
    items = {key: figure for key, figure in truth_items(truth).items() if not is_egg_key(key)}
    forms: Dict[FactKey, Dict[Optional[str], float]] = defaultdict(dict)
    for key, figure in items.items():
        forms[replace(key, form=None)][key.form] = figure
    for bare, figures_of in forms.items():
        if set(figures_of) <= set(measure_benchmark.SIZES) and "medium" in figures_of:
            items[bare] = figures_of["medium"]
    return {**densities, **items}


def _rounded(value: float) -> float:
    return float(f"{value:.4g}")


def _middle(values: Iterable[float]) -> float:
    """The median, the mean of the middle two where they are even, at four significant figures."""
    return _rounded(statistics.median(values))


@dataclass
class _Tally:
    """
    What a key's lines say. ``votes`` are by text, then by whether the line is a volume: a text has one vote, a
    volume's before a weight's.
    """

    lines: int = 0
    states: Set[str] = field(default_factory=set)
    names: Set[str] = field(default_factory=set)
    votes: Dict[str, Dict[bool, List[float]]] = field(default_factory=lambda: defaultdict(dict))

    def vote(self, text: str, volume: bool, figure: Optional[float]) -> None:
        if figure is not None:
            self.votes[text].setdefault(volume, []).append(figure)

    def by_measure(self) -> Tuple[List[float], List[float]]:
        """Each text's vote: the volume texts', and the others'."""
        volume: List[float] = []
        rest: List[float] = []
        for said in self.votes.values():
            of_volume = True in said
            (volume if of_volume else rest).append(_middle(said[of_volume]))
        return volume, rest


def _checked_figure(read: StructuredIngredient, raw: Mapping[str, object], key: FactKey) -> Optional[float]:
    facts = check_facts(read.fallback_string, read.unit, read.amount, raw)
    return facts.g_per_ml if key.kind == "density" else facts.g_each


def _reply_key(this: _Keyed) -> Union[FactKey, NoKey, None]:
    """The key of the line's text's reply: the line's own where it is waiting, or the one it would have if it were, so
    that a worker's food, unlike the reply's, is not given the reply's figure."""
    if not isinstance(this.reply, Reply):
        return None
    if this.waiting:
        return this.key
    facts = facts_of(this.read.fallback_string, this.read.unit, this.read.amount, this.reply.answer)
    return line_key({"measure_food": facts.food, "measure_form": facts.form}, this.read, this.reply)


def _take_votes(this: _Keyed, key: FactKey, line: Mapping[str, Any], tally: _Tally) -> None:
    """A line's vote: its reply's answer, or its worker's where the reply is of another key or there is none. A reply
    of this key that gives no figure leaves the line none: what it stores is what was written from others' votes."""
    volume = line_kind(this.read.unit) == "volume"
    if isinstance(this.reply, Reply) and _reply_key(this) == key:
        tally.vote(this.text, volume, _checked_figure(this.read, this.reply.answer, key))
        return
    name = "g_per_ml" if key.kind == "density" else "g_each"
    # A line that waits has a reply of its key, so this one has its food.
    tally.vote(this.text, volume, _checked_figure(this.read, {name: _as_number(line.get(name))}, key))


@dataclass
class SheetRow:
    """A key's row. Its figure is the owner's value where one was given, else FoodData Central's, else the median."""

    key: FactKey
    lines: int
    texts: int
    volume_texts: int
    weight_texts: int
    median: Optional[float]
    low: Optional[float]
    high: Optional[float]
    source: str
    fdc: Optional[float]
    flags: List[str] = field(default_factory=list)
    owner_value: str = ""

    @property
    def figure(self) -> Optional[float]:
        return self.fdc if self.fdc is not None else self.median


def _singulars(word: str) -> Set[str]:
    """The words ``word`` may be the plural of, itself among them, however unlikely."""
    found = {word}
    for end, instead in (("s", ""), ("es", ""), ("ves", "f"), ("ves", "fe")):
        if word.endswith(end):
            found.add(word[: -len(end)] + instead)
    return found


def _unmerged(tallies: Mapping[FactKey, _Tally]) -> Dict[FactKey, Set[str]]:
    """The other foods each key may be one food with: keys alike but for a plural that ``key_singular`` did not fold."""
    alike: Dict[Tuple[FactKey, str, str], Set[FactKey]] = defaultdict(set)
    for key, tally in tallies.items():
        rest = replace(key, food="")
        for name in tally.names:
            head, _, last = name.rpartition(" ")
            for way in _singulars(last):
                alike[rest, head, way].add(key)
    found: Dict[FactKey, Set[str]] = defaultdict(set)
    for keys in alike.values():
        for key in keys:
            found[key] |= {other.food for other in keys if other != key}
    return found


def _row_of(key: FactKey, tally: _Tally, seed: Optional[float]) -> Tuple[SheetRow, List[float]]:
    """A key's row, and the answers its median is of."""
    volume, rest = tally.by_measure()
    by_volume = len(volume) >= ENOUGH_TEXTS
    votes = volume if by_volume else volume + rest
    median = _middle(votes) if votes else None
    of_density = key.kind == "density"
    source = "fdc" if seed is not None else "none" if median is None else "volume" if by_volume else "all"
    row = SheetRow(
        key, tally.lines, len(volume) + len(rest), len(volume), len(rest) if of_density else 0, median,
        min(votes, default=None), max(votes, default=None), source, seed,
    )
    if row.low is not None and row.high is not None and row.high > SPREAD * row.low:
        row.flags.append("spread")
    if seed is not None and median is not None and max(seed, median) > SPREAD * min(seed, median):
        row.flags.append("far from fdc")
    if row.texts < ENOUGH_TEXTS and row.lines >= MANY_LINES:
        row.flags.append("few texts")
    if len(tally.states) > 1:
        row.flags.append("states differ")
    if row.figure is None:
        row.flags.append("no figure")
    return row, votes


@dataclass(frozen=True)
class SheetScore:
    """
    Of the truth's rows of one kind that a key of the sheet matches: how many medians are right, and the share of the
    answers they are of that are right, each row's mean counted once.
    """

    kind: ScoreKind
    rows: int
    right: int
    own: float
    recorded: float

    @property
    def share(self) -> float:
        return self.right / self.rows if self.rows else 0.0

    def text(self) -> str:
        recorded = f"recorded {self.recorded:.1%}"
        if not self.rows:
            return f"{self.kind}: no row matched; {recorded}"
        return (
            f"{self.kind}: the median is right on {self.right} of {self.rows} rows ({self.share:.1%}), its own answers "
            f"on {self.own:.1%}; {recorded}"
        )


def score_sheet(
    truth: Mapping[str, Any], answers: Mapping[FactKey, Tuple[Optional[float], Sequence[float]]]
) -> List[SheetScore]:
    """The medians, never a seed or an owner's value, against the truth, by key and not by state."""
    rows: Dict[FactKey, Tuple[ScoreKind, float]] = dict(truth_densities(truth))
    rows.update({key: ("item", figure) for key, figure in truth_items(truth).items()})
    recorded = json.loads(SCORES.read_text(encoding="utf-8"))["scores"]["refine"]
    found: List[SheetScore] = []
    for kind in SCORE_KINDS:
        rights: List[bool] = []
        shares: List[float] = []
        for key, (of_kind, true) in rows.items():
            median, votes = answers.get(key, (None, ()))
            if of_kind != kind or median is None:
                continue
            near = [abs(figure - true) <= measure_benchmark.TOLERANCE[kind] * true + 1e-9 for figure in votes]
            rights.append(abs(median - true) <= measure_benchmark.TOLERANCE[kind] * true + 1e-9)
            shares.append(sum(near) / len(near))
        own = sum(shares) / len(shares) if shares else 0.0
        found.append(SheetScore(kind, len(rights), sum(rights), own, recorded[kind]["right"]))
    return found


def _compared(scores: Sequence[SheetScore]) -> Optional[SheetScore]:
    """The cup rows' score, where there are enough of them to compare."""
    cups = next(score for score in scores if score.kind == "cup")
    return cups if cups.rows >= COMPARABLE else None


def check_scores(scores: Sequence[SheetScore]) -> None:
    """Refuses a sheet whose medians are right more than five points less often than their own answers, on the cups."""
    cups = _compared(scores)
    if cups is not None and cups.share < cups.own - WORSE - 1e-9:
        raise RefusedError(
            f"the median is right on {cups.share:.1%} of {cups.rows} cup rows and its own answers on {cups.own:.1%}: "
            "more than 5 points under, so no sheet is written"
        )


@dataclass
class BuiltSheet:
    """The sheet's rows, its scores and what it counted: never a food."""

    rows: List[SheetRow]
    scores: List[SheetScore]
    skipped: "Counter[str]"
    out: "Counter[str]"
    asked: Report = field(default_factory=Report)
    kept: int = 0

    def text(self) -> str:
        with_figure = [row for row in self.rows if row.figure is not None]
        seeded = [row for row in self.rows if row.source == "fdc"]
        keyed, common = (sum(row.lines for row in rows) for rows in (self.rows, self.rows[:COMMONEST]))
        flags = Counter(flag.split(":")[0] for row in self.rows for flag in row.flags)
        kinds = Counter(row.key.kind for row in self.rows)
        lines = [
            *self.asked.texts(),
            f"keys: {len(self.rows)} ({kinds['density']} densities, {kinds['item']} items)",
            f"  of them of the previous sheet: {self.kept}",
            f"  of them of no line now: {sum(not row.lines for row in self.rows)}",
            f"  of them with a figure: {len(with_figure)}",
            f"  of them seeded: {len(seeded)}",
            f"  of them with an owner's value: {sum(bool(row.owner_value) for row in self.rows)}",
            f"lines with a key: {keyed}",
            f"  of them of the {COMMONEST} commonest keys: {common}",
            f"  of them of a seeded key: {sum(row.lines for row in seeded)}",
            *(f"lines with no key: {why}: {n}" for why, n in sorted(self.out.items())),
            *(f"keys flagged, {flag}: {n}" for flag, n in sorted(flags.items())),
            *(f"recipes skipped, {why}: {n}" for why, n in sorted(self.skipped.items())),
            *(score.text() for score in self.scores),
        ]
        if _compared(self.scores) is None:
            lines.append(f"under {COMPARABLE} cup rows matched: no comparison was possible")
        return "\n".join(lines)


def build_sheet(
    rows: Sequence[Row], replies: Mapping[str, Said], truth: Mapping[str, Any], previous: Sequence[SheetRow] = ()
) -> BuiltSheet:
    """
    One row for each key that the lines a full plan of ``rows`` would write hold, the commonest first. A line votes,
    and is counted, under the key its plan gives it (``_keyed``).

    A key of ``previous``, the sheet a pass before was planned from, is as it is there but for its count of lines,
    which is none where no line holds it now. What is stored by then may be that sheet's own figures, so its keys are
    not worked out again, and only the other keys are, and are scored.
    """
    tallies: Dict[FactKey, _Tally] = defaultdict(_Tally)
    out: "Counter[str]" = Counter()
    asked = Report()
    held = _held_rows(rows, asked)
    _count_unread(held, replies, asked)
    for row in held:
        for line in row.lines:
            this = _keyed(line, replies)
            why = this.why_out
            if why is not None:
                out.update([why] * this.asked)
                continue
            key = cast(FactKey, this.key)
            tally = tallies[key]
            tally.lines += 1
            tally.names.add(_key_text(this.named["measure_food"]))
            if this.read.state is not None:
                tally.states.add(this.read.state)
            _take_votes(this, key, line, tally)
    seeded = seeds(truth)
    kept = [replace(row, lines=tallies[row.key].lines if row.key in tallies else 0) for row in previous]
    before = {row.key for row in kept}
    made = {key: _row_of(key, tally, seeded.get(key)) for key, tally in tallies.items() if key not in before}
    _flag_neighbours([row for row, _ in made.values()], kept, _unmerged(tallies))
    scores = score_sheet(truth, {key: (row.median, votes) for key, (row, votes) in made.items()})
    found = [*kept, *(row for row, _ in made.values())]
    found.sort(key=lambda row: (-row.lines, *_key_cells(row.key)))
    return BuiltSheet(found, scores, asked.skipped, out, asked, len(kept))


def _flag_neighbours(
    made: Sequence[SheetRow], kept: Sequence[SheetRow], unmerged: Mapping[FactKey, Set[str]]
) -> None:
    """The flags of ``made`` that name another key: a plural not folded, and a food whose last word is a seeded
    key's of its kind."""
    last: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
    for row in (*made, *kept):
        if row.source == "fdc":
            last[row.key.kind, row.key.food.split(" ")[-1]].add(row.key.food)
    for row in made:
        key = row.key
        if unmerged.get(key):
            row.flags.append(f"plural: {', '.join(sorted(unmerged[key]))}")
        seeded = last.get((key.kind, key.food.split(" ")[-1]))
        if row.source != "fdc" and seeded:
            row.flags.append(f"like seeded: {', '.join(sorted(seeded))}")


# ── the sheet's file ───────────────────────────────────────────────────────────

#: The sheet's columns. ``median`` is the answers' figure, and ``fdc`` the figure in its place where source is fdc.
SHEET_COLUMNS = (
    "kind", "food", "form", "count_word", "lines", "texts", "volume_texts", "weight_texts", "median", "low", "high",
    "source", "owner_value", "flag", "fdc", "check",
)
#: The column the owner may change, and the one that says whether another was.
_OWNERS, _CHECK = "owner_value", "check"
_SOURCES = ("volume", "all", "fdc", "none")
_TITLE = "# measure facts sheet"
_STAMPS = ("snapshot", "replies", "truth", "rules", "model", "rows")
#: What a sheet and the one before it must both be of.
_SAME = ("truth", "rules", "model")
_STAMP = re.compile(rf"{_TITLE}" + "".join(
    rf" {name}=(?P<{name}>{'[A-Za-z0-9._-]+' if name == 'model' else '[0-9a-f]{64}'})" for name in _STAMPS
))
_NUMBER = re.compile(r"\d{1,12}(?:\.\d{1,12})?", re.ASCII)
_COUNT = re.compile(r"\d{1,9}", re.ASCII)
#: What opens a cell that a spreadsheet may read as a formula, or that is the mark put before one.
_GUARDED = "=+-@\t\r'＝＋－＠"
_ROW_ONE = 3


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _plain(number: Union[float, Decimal]) -> str:
    """A number's digits, with no exponent and no zeros after the last: the same of 0.5 and 0.50."""
    return format(Decimal(str(number)).normalize(), "f")


def _guarded(cell: str) -> str:
    return f"'{cell}" if cell and cell[0] in _GUARDED else cell


def _unguarded(cell: str) -> str:
    return cell[1:] if cell.startswith("'") else cell


def _key_cells(key: FactKey) -> Tuple[str, str, str, str]:
    return key.kind, key.food, key.form or "", key.count_word


def _cells(row: SheetRow) -> List[str]:
    """A row's cells in the order of the columns, each as text: the last of them is ``_row_check``'s of the others."""

    def figure(number: Optional[float]) -> str:
        return "" if number is None else _plain(number)

    counts = [str(n) for n in (row.lines, row.texts, row.volume_texts, row.weight_texts)]
    cells = [
        *_key_cells(row.key), *counts, figure(row.median), figure(row.low), figure(row.high), row.source,
        row.owner_value, "; ".join(row.flags), figure(row.fdc),
    ]
    return [*cells, _row_check(cells)]


def _row_check(cells: Sequence[str]) -> str:
    """A short hash of what the owner may not change in a row, so that it is named; a letter first, or a spreadsheet
    may take it for a number."""
    mine = [cell for name, cell in zip(SHEET_COLUMNS[:-1], cells, strict=True) if name != _OWNERS]
    return "r" + hashlib.sha256(json.dumps(mine).encode("ascii")).hexdigest()[:12]


def _rows_hash(made: Mapping[str, str], rows: Sequence[SheetRow]) -> str:
    """A hash of a sheet but for its order and what the owner may change, so a row lost is noticed."""
    held = sorted([*_key_cells(row.key), _cells(row)[-1]] for row in rows)
    return hashlib.sha256(json.dumps([[made[name] for name in _STAMPS[:-1]], held]).encode("ascii")).hexdigest()


def write_sheet(rows: Sequence[SheetRow], made: Mapping[str, str], path: Path) -> None:
    """A new CSV, as a spreadsheet opens it: UTF-8 with its mark, what it was built from on the first line."""
    stamp = {**made, "rows": _rows_hash(made, rows)}
    out = io.StringIO()
    out.write(" ".join([_TITLE, *(f"{name}={stamp[name]}" for name in _STAMPS)]) + "\r\n")
    sheet = csv.writer(out)
    sheet.writerow(SHEET_COLUMNS)
    sheet.writerows([_guarded(cell) for cell in _cells(row)] for row in rows)
    data = out.getvalue().encode("utf-8-sig")
    with path.open("xb") as file:
        file.write(data)


def _bounds(key: FactKey) -> Tuple[float, float]:
    return config.MEASURE_G_PER_ML if key.kind == "density" else config.MEASURE_G_EACH


def _cell_figure(cell: str, key: FactKey) -> Optional[float]:
    """A figure's cell. Raises ``ValueError`` for one that is no plain number, or outside what its kind may be."""
    if not cell:
        return None
    if not _NUMBER.fullmatch(cell):
        raise ValueError("not a plain number")
    low, high = _bounds(key)
    if not low <= float(cell) <= high:
        raise ValueError(f"not from {_plain(low)} to {_plain(high)}")
    return float(cell)


def _is_none(owner_value: str) -> bool:
    return owner_value.casefold() == "none"


def _row_from(cells: Sequence[str]) -> SheetRow:
    """A row as read. Raises ``ValueError``, whose message holds no cell."""
    if len(cells) > len(SHEET_COLUMNS):
        raise ValueError("more cells than columns")
    # A spreadsheet may leave out the empty cells a row ends with.
    held = dict.fromkeys(SHEET_COLUMNS, "")
    held.update(zip(SHEET_COLUMNS, map(_unguarded, cells)))  # noqa: B905
    kind, food = held["kind"], held["food"]
    if kind not in ("density", "item") or not food or held["source"] not in _SOURCES:
        raise ValueError("no row of a sheet")
    key = FactKey(cast(Literal["density", "item"], kind), food, held["form"] or None, held["count_word"])
    counts = [held[name] for name in ("lines", "texts", "volume_texts", "weight_texts")]
    if not all(map(_COUNT.fullmatch, counts)):
        raise ValueError("a count that is no whole number")
    median, low, high, fdc = (_cell_figure(held[name], key) for name in ("median", "low", "high", "fdc"))
    owner_value = held["owner_value"].strip()
    lines, texts, volume_texts, weight_texts = map(int, counts)
    row = SheetRow(
        key, lines, texts, volume_texts, weight_texts, median, low, high, held["source"], fdc,
        [flag.strip() for flag in held["flag"].split(";") if flag.strip()], owner_value,
    )
    if not _is_none(owner_value):
        try:
            _cell_figure(owner_value, key)
        except ValueError as exc:
            raise ValueError(f"owner_value is {exc}, and not none") from None
    if _cells(row)[-1] != held[_CHECK]:
        raise ValueError("a cell other than owner_value was changed")
    return row


def read_sheet(path: Path) -> Tuple[Dict[str, str], List[SheetRow]]:
    """
    A sheet's file: what it was built from, and its rows.

    Raises:
        RefusedError: it is not whole, or not as it was written but for what the owner may change. A row is named by
            its number in the file and its kind, never by its food.
    """
    try:
        cells = list(csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="")))
    except (UnicodeDecodeError, csv.Error):
        raise RefusedError(f"{path} is not a CSV in UTF-8: save it as one") from None
    stamp = _STAMP.fullmatch(cells[0][0].rstrip()) if cells and cells[0] else None
    if stamp is None or any(cells[0][1:]):
        raise RefusedError(f"{path}: its first line is not a sheet's stamp")
    if len(cells) < 2 or tuple(cells[1]) != SHEET_COLUMNS:
        raise RefusedError(f"{path}: its second line is not a sheet's columns, with commas between them")
    made, rows, seen = stamp.groupdict(), [], set()
    for number, held in enumerate(cells[2:], _ROW_ONE):
        if not any(held):
            continue  # an empty line at the end
        kind = held[0] if held[0] in ("density", "item") else "no kind"
        try:
            row = _row_from(held)
        except ValueError as exc:
            raise RefusedError(f"{path}: row {number} ({kind}): {exc}") from None
        if row.key in seen:
            raise RefusedError(f"{path}: row {number} ({kind}): a key that is there twice")
        seen.add(row.key)
        rows.append(row)
    if _rows_hash(made, rows) != made["rows"]:
        raise RefusedError(f"{path}: a row was added or lost, or its first line was changed")
    return made, rows


def take_overrides(rows: List[SheetRow], overrides: Sequence[SheetRow]) -> List[str]:
    """
    Each owner's value of ``overrides``, an earlier sheet's rows, on the row of its key, in place. One of a key that
    is not in ``rows`` is added to them, as a row of no line; what is returned names it by its place in the overrides.

    Raises:
        RefusedError: a key whose row has another owner's value, by its place.
    """
    warnings: List[str] = []
    by_key = {row.key: row for row in rows}
    for number, override in enumerate(overrides, _ROW_ONE):
        if not override.owner_value:
            continue
        where, row = f"the overrides' row {number} ({override.key.kind})", by_key.get(override.key)
        if row is None:
            warnings.append(f"{where}: no line has its key now; it is kept, with its owner_value")
            rows.append(replace(override, lines=0))
            continue
        if row.owner_value and row.owner_value.casefold() != override.owner_value.casefold():
            raise RefusedError(f"{where}: the sheet has another owner_value for its key")
        row.owner_value = override.owner_value
    return warnings


def figures(rows: Sequence[SheetRow]) -> Dict[FactKey, Optional[float]]:
    """What a plan writes by key: None, so nothing, where the owner said none. A key with no figure is not in it."""
    found: Dict[FactKey, Optional[float]] = {}
    for row in rows:
        if _is_none(row.owner_value):
            found[row.key] = None
        elif row.owner_value:
            found[row.key] = _rounded(float(row.owner_value))
        elif row.figure is not None:
            found[row.key] = row.figure
    return found


# ── the command ────────────────────────────────────────────────────────────────

def _database(url: str, key: str) -> Any:
    from supabase import create_client  # noqa: PLC0415

    return create_client(url, key)


def _gemini_client(key: str) -> Any:
    """The client whose calls are paid for, by ``key`` whatever the environment holds: built under ``ask --live``."""
    from google import genai  # noqa: PLC0415

    return genai.Client(api_key=key, vertexai=False)


_DATABASE_KEYS = ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY")


@dataclass(frozen=True)
class LiveKeys:
    """Whose database a run reads, and whose account a paid one is of."""

    url: str
    database: str = field(repr=False)
    model: str = field(repr=False, default="")

    @property
    def project(self) -> str:
        return (urlsplit(self.url).hostname or "").split(".")[0]


def live_keys(env_file: Path, names: Sequence[str] = (*_DATABASE_KEYS, "GOOGLE_API_KEY")) -> LiveKeys:
    """The keys as ``env_file`` has them, none taken from the environment. Raises ``RefusedError`` for one missing."""
    from dotenv import dotenv_values  # noqa: PLC0415

    if not env_file.is_file():
        raise RefusedError(f"{env_file} does not exist")
    held = dotenv_values(env_file, interpolate=False)
    values = []
    for name in names:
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


def _no_folder(path: Path) -> Optional[str]:
    """Why a file may not go there: its folder is made by hand, so that a name mistyped starts no other."""
    folder = path.resolve().parent
    return None if folder.is_dir() else f"the folder {folder} does not exist: make it first"


def _refused(path: Path) -> Optional[str]:
    """Why a new file, or a new folder, of owner data may not go there."""
    exists = f"{path} exists, and is never written over" if path.exists() else None
    return _in_a_repository(path) or exists or _no_folder(path)


def _not_there(args: argparse.Namespace) -> Optional[str]:
    """Which file a command reads is missing. ``ask`` starts its replies file where there is none."""
    reads = ["snapshot", "sheet", "truth", "previous", "overrides", "keys"]
    reads += [] if args.what == "ask" else ["replies"]
    for path in (getattr(args, name, None) for name in reads):
        if path is not None and not path.is_file():
            return f"{path} does not exist"
    return None


def _write_sql(files: Sequence[Tuple[str, str]], folder: Path) -> None:
    folder.mkdir()
    for name, sql in files:
        with (folder / name).open("x", encoding="ascii", newline="\n") as out:
            out.write(sql)


def _classes(text: str) -> Tuple[int, ...]:
    for classes in ((ALSO,), CLASSES, (STATE,)):
        if text == ",".join(map(str, classes)):
            return classes
    raise argparse.ArgumentTypeError(
        "give 1 or 1,2,5,6, or 3 alone. Other classes apart lose something: 2 before 1 loses the each-or-total of a "
        "second measure that 1 adds, and 2 before 5 and 6 loses a line's own figure, which is taken with its food"
    )


def _above_nothing(text: str) -> int:
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("at least 1")
    return number


def _not_below_nothing(text: str) -> int:
    number = int(text)
    if number < 0:
        raise argparse.ArgumentTypeError("not below 0")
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


_KEY = re.compile(r"[0-9a-f]{64}")


def read_keys(path: Path) -> List[str]:
    """The keys of a file of one a line, unique, in first-seen order. A blank line is dropped."""
    keys: Dict[str, None] = {}
    try:
        # A UTF-8 BOM is what some editors write; any other byte beyond ASCII is no key's.
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise RefusedError(f"{path} is not ASCII text: write it with plan --to-ask") from exc
    for n, line in enumerate(text.splitlines(), 1):
        if line.strip():
            if not _KEY.fullmatch(line.strip()):
                raise RefusedError(f"{path}: line {n} is no text's key")
            keys.setdefault(line.strip())
    return list(keys)


def keyed_texts(rows: Sequence[Row], keys: Sequence[str]) -> Dict[str, StructuredIngredient]:
    """For each key, the first line of that ``text_key`` among the rows a plan holds."""
    wanted = set(keys)
    found: Dict[str, StructuredIngredient] = {}
    for row in rows:
        if _why_skipped(row) is None:
            for line in row.lines:
                key = _key_of(line)
                if key in wanted and key not in found:
                    found[key] = StructuredIngredient.model_validate(
                        {**line, "measure_food": None} if line.get("measure_food") == "" else line
                    )
    if len(found) < len(wanted):
        raise RefusedError(
            f"{len(wanted) - len(found)} keys are of no line of this snapshot: plan --classes 1 --to-ask from this "
            "snapshot"
        )
    return {key: found[key] for key in keys}


def _to_ask(args: argparse.Namespace) -> Tuple[Replies, List[Row], Dict[str, StructuredIngredient], int]:
    """The replies held, the snapshot's rows, the texts they need, and how many calls they are, re-asks aside."""
    replies, rows = _held(args.replies), load_rows(args.snapshot)
    if replies.cut:
        print(f"1 cut line, of {replies.cut} bytes, is dropped from the end of the replies file")
    texts = texts_to_ask(rows) if args.keys is None else keyed_texts(rows, read_keys(args.keys))
    left, calls = len(texts.keys() - replies.said.keys()), len(batches_to_ask(texts, replies))
    if left:
        print(f"{left} texts to ask of {len(texts)}: {calls} calls, and up to as many again for re-asks")
    else:
        print(f"nothing to ask: {len(texts)} texts, and each has its reply")
    return replies, rows, texts, calls


def asked_alone(tried: int) -> bool:
    """Whether a text tried so many times has been in a call by itself."""
    return tried > 0 and batch_size(tried - 1) == 1


def _say_stuck(texts: Mapping[str, StructuredIngredient], replies: Replies, recompute: bool) -> None:
    """Prints how to finish without the texts that were asked by themselves and are unread still."""
    stuck = sum(asked_alone(replies.tried[key]) for key in texts.keys() - replies.said.keys())
    if stuck and recompute:
        print(
            f"{stuck} texts were asked by themselves and are unread still. To finish without them go on to plan "
            "--classes 1 with these replies: their lines stay open and are listed."
        )
    elif stuck:
        print(
            f"{stuck} texts were asked by themselves and are unread still. To finish without them go on to sheet and "
            f"plan: their recipes are queued for the worker. Where plan refuses, pass --allow-unread {stuck}, or the "
            "count it names, and --allow-queued where it names that"
        )


def _ask(args: argparse.Namespace) -> int:
    """The ``ask`` command. Raises ``RefusedError`` before any call, and before the replies file is touched."""
    _check_scored()
    if not args.live:
        replies, _, texts, calls = _to_ask(args)
        if calls:
            print("nothing was called: pass --live to ask them")
        _say_stuck(texts, replies, recompute=args.keys is not None)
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
        brakes = read_brakes(database)
        try:
            return ask(texts, client, journal, replies, brakes, report, GlobalRateLimiter())
        finally:
            for queue in brakes.last:
                print(queue.text())
            print(report.text(client.made, replies))
            _say_stuck(texts, replies, recompute=args.keys is not None)
            journal.close()


def _made_with(args: argparse.Namespace, truth: str) -> Tuple[Replies, Dict[str, str]]:
    """The replies of a sheet or a full plan, which must be of this model, prompt and truth file; and what to stamp."""
    _check_scored()
    try:
        replies = read_replies(args.replies)
        check_stamp(replies, {**measure_benchmark.stamp("refine"), "truth": truth}, args.replies)
    except RepliesError as exc:
        raise RefusedError(str(exc)) from exc
    if replies.cut:
        print(f"1 cut line, of {replies.cut} bytes, at the end of the replies file is not read")
    same = {name: str(replies.stamp[name]) for name in _SAME}
    return replies, {"snapshot": _sha(args.snapshot), "replies": _sha(args.replies), **same}


def _previous(path: Optional[Path], made: Mapping[str, str]) -> List[SheetRow]:
    """The rows of the sheet before this one, which must be of the same model, rules and truth file."""
    if path is None:
        return []
    held, rows = read_sheet(path)
    for name in _SAME:
        if held[name] != made[name]:
            raise RefusedError(f"{path} was built with another {name}")
    return rows


#: A first sheet is refused where more lines than this of the snapshot hold a food. One chunk writes about 935.
WRITTEN = 500


def _check_first(rows: Sequence[Row]) -> None:
    """Refuses a first sheet of a library that looks written: its figures would be worked out again from what a pass
    wrote, and the owner's values lost."""
    held = [line for row in rows if isinstance(row.lines, list) for line in row.lines if isinstance(line, dict)]
    foods = sum(isinstance(line.get("measure_food"), str) and line["measure_food"] != "" for line in held)
    if foods > WRITTEN:
        raise RefusedError(
            f"{foods} lines of the snapshot have a food, so a pass looks to have been written: pass --previous and the "
            "sheet it was planned from, or --first --really-first if none was"
        )


def _sheet_command(args: argparse.Namespace) -> int:
    """The ``sheet`` command. The scores and counts are printed before a refusal, which writes nothing."""
    with lock(args.replies):
        replies, made = _made_with(args, measure_benchmark.truth_hash(args.truth))
        rows = load_rows(args.snapshot)
    if args.first and not args.really_first:
        _check_first(rows)
    truth = json.loads(args.truth.read_text(encoding="utf-8"))
    built = build_sheet(rows, replies.said, truth, _previous(args.previous, made))
    if args.overrides is not None:
        for warning in take_overrides(built.rows, read_sheet(args.overrides)[1]):
            print(warning)
    print(built.text())
    check_scores(built.scores)
    write_sheet(built.rows, made, args.out)
    return 0


def _planned_sheet(args: argparse.Namespace) -> Tuple[Mapping[str, Said], Sheet]:
    """A full plan's replies and figures. The sheet must be of this snapshot, these replies and this truth file."""
    with lock(args.replies):
        replies, made = _made_with(args, measure_benchmark.truth_hash())
    held, rows = read_sheet(args.sheet)
    for name, value in made.items():
        if held[name] != value:
            raise RefusedError(f"{args.sheet} was built from another {name}")
    return replies.said, figures(rows)


def _stated(path: Path) -> Replies:
    """Class 3's replies: their states are what it writes. It makes no call, so any model's replies file is read."""
    with lock(path):
        try:
            replies = read_replies(path)
        except RepliesError as exc:
            raise RefusedError(str(exc)) from exc
    if replies.cut:
        print(f"1 cut line, of {replies.cut} bytes, at the end of the replies file is not read")
    return replies


def _recompute_replies(path: Path) -> Mapping[str, Said]:
    """Class 1's replies: of this model and prompt, since each is read for its each or total."""
    with lock(path):
        replies = _held(path)
    if replies.cut:
        print(f"1 cut line, of {replies.cut} bytes, at the end of the replies file is not read")
    return replies.said


def _write_asked(report: Report, to_ask: Optional[Path], listing: Optional[Path]) -> None:
    """Class 1's keys to ask, one a line, and its listing: the lines moved, then the lines left."""
    if to_ask is not None:
        with to_ask.open("x", encoding="ascii", newline="\n") as out:
            out.writelines(key + "\n" for key in sorted(report.to_ask))
    if listing is not None:
        write_lines([*({"kind": "moved", **m} for m in report.moved), *({"kind": "left", **x} for x in report.left)],
                    listing)


def _plan_command(args: argparse.Namespace) -> int:
    replies: Union[Mapping[str, Said], Replies]
    sheet: Sheet
    if args.classes == (STATE,):
        replies, sheet = _stated(args.replies), {}
    elif args.classes == (ALSO,):
        replies, sheet = (_recompute_replies(args.replies) if args.replies is not None else {}), {}
    else:
        replies, sheet = _planned_sheet(args)
    report = Report()
    try:
        changes = plan(
            load_rows(args.snapshot), replies, sheet, args.classes, report, allow_unread=args.allow_unread or 0,
            allow_given_up=args.allow_given_up or 0, allow_queued=args.allow_queued or 0,
        )
    except TooManyUnreadError as exc:
        raise RefusedError(str(exc)) from exc
    write_record(changes, args.record)  # before any SQL that could be run: it is the only way back
    _write_asked(report, args.to_ask, args.listing)
    files: List[Tuple[str, str]] = []
    for n, part in enumerate(chunks(changes), 1):
        files += [(f"{n:03}.sql", render_sql(part, args.commit)), (f"guards-{n:03}.sql", guards_sql(part))]
    _write_sql(files, args.sql)
    print(report.text())
    return 0


def _why_not_planned(args: argparse.Namespace) -> Optional[str]:
    """Why ``plan``'s options do not go together."""
    if args.classes != (ALSO,) and (args.to_ask is not None or args.listing is not None):
        return "--to-ask and --listing are class 1's"
    if args.classes == CLASSES:
        wanted = args.replies is None or args.sheet is None
        return "--classes 1,2,5,6 needs --replies and --sheet" if wanted else None
    limits = ("allow_unread", "allow_given_up", "allow_queued")
    if args.classes == (STATE,):
        if args.replies is None:
            return "--classes 3 needs --replies: the state of each text is its reply's"
        extra = ["--" + name.replace("_", "-") for name in ("sheet", *limits) if getattr(args, name) is not None]
        why = "--classes 3 reads no sheet, and leaves a line with no reply as it is"
        return f"{why}: leave out {', '.join(extra)}" if extra else None
    extra = ["--" + name.replace("_", "-") for name in ("sheet", *limits) if getattr(args, name) is not None]
    return f"--classes 1 reads no sheet and has no limits: leave out {', '.join(extra)}" if extra else None


def _why_not_sheet(args: argparse.Namespace) -> Optional[str]:
    """Why ``sheet``'s options do not go together."""
    if args.previous is not None and args.overrides is not None:
        return "--overrides is for --first: the previous sheet holds its own owner_value of each key"
    if args.previous is not None and args.really_first:
        return "--really-first is for --first"
    return None


def _why_not(args: argparse.Namespace) -> Optional[str]:
    """Why a command may not start."""
    if args.what == "ask":
        if args.live and args.env_file is None:
            return "--live needs --env-file: whose database and whose account is never taken from the environment"
        # The replies file is gone on with, so it may be there.
        return _in_a_repository(args.replies) or _no_folder(args.replies) or _not_there(args)
    outputs = {"snapshot": ["out"], "sheet": ["out"], "plan": ["sql", "record"], "undo": ["out"]}[args.what]
    given = [getattr(args, name) for name in outputs]
    if args.what == "plan":
        given += [path for path in (args.to_ask, args.listing) if path is not None]
        named: Dict[Path, str] = {}
        flags = {"--sql": args.sql, "--record": args.record, "--to-ask": args.to_ask, "--listing": args.listing}
        for flag, path in flags.items():
            if path is not None and named.setdefault(path.resolve(), flag) != flag:
                return f"{named[path.resolve()]} and {flag} must be different paths: both are {path}"
    for why in filter(None, map(_refused, given)):
        return why
    together = {"plan": _why_not_planned, "sheet": _why_not_sheet}.get(args.what)
    if together is not None and (why_not := together(args)):
        return why_not
    replies: Optional[Path] = getattr(args, "replies", None)
    # They are locked by a file beside them.
    return (_in_a_repository(replies) if replies is not None else None) or _not_there(args)


def _snapshot_command(args: argparse.Namespace) -> int:
    keys = live_keys(args.env_file, _DATABASE_KEYS)
    print(f"project: {keys.project}")
    records = snapshot(_database(keys.url, keys.database))
    write_lines(records, args.out)
    print(f"{len(records)} recipes read")
    return 0


def _undo_command(args: argparse.Namespace) -> int:
    records = read_campaign(args.records)
    files = undo_files(records, args.commit)
    _write_sql(files, args.out)
    for n, record in enumerate(records, 1):
        print(f"pass {n}: {len(record)} recipes to undo")
    print(f"{len(files)} files: run them in the order of their numbers, the newest write first")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Cayenne's measure facts: the backfill's plan, SQL and undo.", allow_abbrev=False
    )
    subs = ap.add_subparsers(dest="what", required=True)
    read = subs.add_parser("snapshot", help="Read every recipe's array, as text, into a new file.", allow_abbrev=False)
    read.add_argument("--out", type=Path, required=True)
    read.add_argument(
        "--env-file", type=Path, required=True,
        help="Holds SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY, which are never taken from the environment.",
    )
    make = subs.add_parser("plan", help="Write the guarded SQL and its record.", allow_abbrev=False)
    make.add_argument("--snapshot", type=Path, required=True)
    make.add_argument(
        "--classes", type=_classes, required=True,
        help="1 (with --replies, its own), or 1,2,5,6 with --replies and --sheet, or 3 with --replies alone.",
    )
    make.add_argument("--replies", type=Path, help="The replies the sheet was built from; for 3, the campaign's.")
    make.add_argument(
        "--sheet", type=Path,
        help="The sheet, built from this snapshot and these replies. Its owner_value wins over its figure; \"none\" "
        "there gives the key no figure: none is written on its lines, and one stored is left as it is.",
    )
    make.add_argument(
        "--allow-unread", type=_not_below_nothing,
        help="How many texts may be unread, where those and the ones given up are over 1%%.",
    )
    make.add_argument("--allow-given-up", type=_not_below_nothing, help="How many may have been given up, there.")
    make.add_argument("--allow-queued", type=_not_below_nothing, help="How many recipes may be queued past 2%%.")
    figure = subs.add_parser("sheet", help="One figure for each key, scored, for the hand check.", allow_abbrev=False)
    figure.add_argument("--snapshot", type=Path, required=True)
    figure.add_argument("--replies", type=Path, required=True, help="Of this model, prompt and truth file.")
    figure.add_argument("--truth", type=Path, required=True, help="The benchmark's truth file.")
    figure.add_argument("--out", type=Path, required=True, help="A new CSV, outside any repository.")
    which = figure.add_mutually_exclusive_group(required=True)
    which.add_argument("--first", action="store_true", help="Work out every key: no sheet has been written from.")
    which.add_argument(
        "--previous", type=Path,
        help="The sheet the pass before was planned from. A key in it keeps its figure, source and owner_value, "
        "and only the others are worked out.",
    )
    figure.add_argument(
        "--overrides", type=Path,
        help="With --first alone: a sheet the owner has filled in, whose owner_value of each key, a number or "
        "\"none\", is taken into this one. One of a key that no line has now is kept, and named by its row.",
    )
    figure.add_argument(
        "--really-first", action="store_true",
        help=f"With --first: no pass was written, though more than {WRITTEN} lines of the snapshot hold a food.",
    )
    put = subs.add_parser("ask", help="Ask the texts with no reply yet (paid, only with --live).", allow_abbrev=False)
    put.add_argument("--snapshot", type=Path, required=True)
    put.add_argument("--replies", type=Path, required=True, help="Outside any repository; gone on with if it exists.")
    put.add_argument("--max-calls", type=_above_nothing, required=True, help="This run's calls, retries included.")
    put.add_argument("--daily-ceiling", type=_above_nothing, help="The calls of any 24 hours, every run's on the file.")
    put.add_argument("--env-file", type=Path, help="Holds GOOGLE_API_KEY, SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.")
    put.add_argument("--keys", type=Path, help="The recompute's: ask only the texts of these keys, one a line.")
    put.add_argument("--live", action="store_true", help="Make the calls.")
    make.add_argument("--sql", type=Path, required=True, help="A new folder, outside any repository.")
    make.add_argument(
        "--to-ask", type=Path, help="Class 1: a new file of the keys of the lines asked again, one a line."
    )
    make.add_argument("--listing", type=Path, help="Class 1: a new JSONL file of the lines moved and left.")
    make.add_argument("--record", type=Path, required=True, help="A new file, outside any repository.")
    back = subs.add_parser("undo", help="Write the SQL that takes a campaign's writes back.", allow_abbrev=False)
    back.add_argument(
        "records", type=Path, nargs="+", metavar="RECORD",
        help="The record of every pass of the campaign, oldest first, one about to be committed too. Give them all: "
        "that one was left out cannot be told, and an older pass undone before a newer one can take back rows that "
        "it never wrote.",
    )
    back.add_argument("--out", type=Path, required=True, help="A new folder, outside any repository.")
    for sub in (make, back):
        sub.add_argument("--commit", action="store_true", help="End each transaction in COMMIT, not ROLLBACK.")
    args = ap.parse_args(argv)
    if why := _why_not(args):
        ap.error(why)
    commands = {
        "snapshot": _snapshot_command, "ask": _ask, "sheet": _sheet_command, "plan": _plan_command,
        "undo": _undo_command,
    }
    try:
        return commands[args.what](args)
    except RefusedError as exc:
        ap.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
