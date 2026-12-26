"""
scripts/role_plan.py -- the rules and the files of scripts/judge_roles.py: what applying or undoing
one recipe does, the plan, and the results file. No database and no model.
"""
from __future__ import annotations

import csv
import json
import os
from collections import Counter
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any, BinaryIO, Collection, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from recipeparser.core.roles import ROLES, Role

PLAN_COLUMNS = ["user_id", "recipe_id", "title", "roles_now", "roles_proposed", "p_dish", "p_component",
                "used_as_detected", "kind"]

Roles = Tuple[Role, ...]  # in ROLES order
#: How a set of roles is written in both kinds of file.
ROLES_BY_WORD: Dict[str, Roles] = {"": (), "dish": ("dish",), "component": ("component",), "dish+component": ROLES}


def word(roles: Roles) -> str:
    return "+".join(roles)


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PlanLine:
    user_id: str
    recipe_id: str
    title: str
    roles_now: Roles
    roles_proposed: Roles
    p_dish: str  # both empty for a cook's answer
    p_component: str
    used_as_detected: str  # this and kind as they were: what the old rule would move a tag by
    kind: str

    def row(self) -> List[str]:
        return [word(cell) if isinstance(cell, tuple) else cell for cell in astuple(self)]


@dataclass(frozen=True)
class Live:
    """What the database says of one recipe now; null is empty."""
    roles: Roles
    used_as: Optional[str]
    used_as_detected: str
    kind: str


class Record(NamedTuple):
    """One line of a results file. ``found`` and ``wrote`` are None where they do not apply."""
    recipe_id: str
    user_id: str
    state: str
    found: Optional[Roles]
    wrote: Optional[Roles]


class Decision(NamedTuple):
    action: str  # "write", or the state to record without writing
    roles: Optional[Roles] = None


STATES = ("begun", "done", "skipped", "gone", "rejudge")
#: How each of the two lines a results file holds begins. A test holds them to what is written.
RECORD_START = b'{"recipe_id": "'
UNDONE_START = b'{"state": "undone", "undo": "'


def cooks_answer(used_as: Optional[str], recipe_id: str, repaired: Collection[str]) -> Optional[Role]:
    """The role a cook chose in the old editor, or None. The repair's own marks are not a cook's."""
    if used_as is None or (used_as == "component" and recipe_id in repaired):
        return None
    for role in ROLES:
        if used_as == role:
            return role
    raise ValueError(f"Recipe {recipe_id} has an unknown used_as {used_as!r}.")


def decide(line: PlanLine, live: Optional[Live], repaired: Collection[str]) -> Decision:
    """What applying one plan line does, for a recipe not yet begun."""
    if live is None:
        return Decision("gone")
    answer = cooks_answer(live.used_as, line.recipe_id, repaired)
    if answer is not None:
        return Decision("write", (answer,))
    if live.roles in (line.roles_now, line.roles_proposed):
        return Decision("write", line.roles_proposed)
    if (live.used_as_detected, live.kind) != (line.used_as_detected, line.kind):
        return Decision("rejudge")  # edited, so the old rule may have moved the tag
    return Decision("skipped")  # nothing else moves a tag: a cook used the new pills


def steps(now: Roles, target: Roles) -> List[Tuple[str, Role]]:
    """The writes from ``now`` to ``target``, in order: every "add" before any "drop", so a run cut
    short never leaves a recipe bare."""
    return [*(("add", role) for role in ROLES if role in target and role not in now),
            *(("drop", role) for role in ROLES if role in now and role not in target)]


def on_the_way(now: Roles, found: Roles, wrote: Roles) -> bool:
    """Whether ``now`` is a state a write from ``found`` to ``wrote`` passes through, both ends included.

    This is how a half-written recipe is told from one a cook has changed since: a begun recipe
    with any other tags is a cook's, and is left alone.
    """
    tags = set(found)
    passed = [set(tags)]
    for op, role in steps(found, wrote):
        if op == "add":
            tags.add(role)
        else:
            tags.remove(role)
        passed.append(set(tags))
    return set(now) in passed


def decide_undo(applied: Record, live: Optional[Live]) -> Decision:
    """What undoing one applied recipe does. Only tags that are still apply's own are put back."""
    if live is None:
        return Decision("gone")
    assert applied.found is not None and applied.wrote is not None  # read_results saw to it
    if applied.state == "done":
        ours = live.roles == applied.wrote
    else:  # begun: apply was stopped somewhere on its way
        ours = on_the_way(live.roles, applied.found, applied.wrote)
    return Decision("write", applied.found) if ours else Decision("skipped")


def rests_on(old: PlanLine, user_id: str, live: Live) -> bool:
    """Whether a judged line's reasons still hold, so ``plan --update`` can keep it unasked."""
    judged = bool(old.p_dish and old.p_component)  # else it was a cook's answer, since withdrawn
    return judged and (old.user_id, old.roles_now, old.used_as_detected, old.kind) == (
        user_id, live.roles, live.used_as_detected, live.kind)


def summarise(lines: Collection[PlanLine]) -> List[str]:
    changes = Counter(f"{word(line.roles_now) or 'none'} -> {word(line.roles_proposed)}"
                      for line in lines if line.roles_now != line.roles_proposed)
    return [*(f"{change}: {count}" for change, count in sorted(changes.items())),
            f"unchanged: {len(lines) - sum(changes.values())}",
            f"of all these, cooks' answers: {sum(not line.p_dish for line in lines)}"]


# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------

def read_csv(path: str, columns: Sequence[str], *, exact: bool = True) -> List[Dict[str, str]]:
    """The rows of a CSV with these columns, and no others when ``exact``. A byte order mark is allowed."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            header, *rows = [*csv.reader(f, strict=True)] or [[]]
    except (csv.Error, UnicodeDecodeError) as exc:
        raise ValueError(f"{path} cannot be read as a CSV file: {exc}.") from None
    if header != list(columns) if exact else not set(columns) <= set(header):
        raise ValueError(f"{path} does not have the columns {', '.join(columns)}.")
    for n, cells in enumerate(rows, start=1):
        if len(cells) != len(header):
            raise ValueError(f"Line {n} after the header of {path} has {len(cells)} cells, not {len(header)}.")
    return [dict(zip(header, cells)) for cells in rows]


def write_csv(path: str, columns: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    """Written beside and moved into place, so a killed run leaves the last whole file."""
    part = f"{path}.part"
    with open(part, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([columns, *rows])
    os.replace(part, path)


def read_repaired(path: str) -> Set[str]:
    """The recipes the December repair marked Component. Refuses a file that names none."""
    rows = read_csv(path, ["recipe_id", "title", "decision", "old_yield_spec", "old_updated_at"], exact=False)
    repaired = {row["recipe_id"] for row in rows if row["decision"] == "Component"}
    if not repaired:
        raise ValueError(f"{path} has no Component row, so it is not the December repair's undo file.")
    return repaired


def read_plan(path: str) -> List[PlanLine]:
    lines: Dict[str, PlanLine] = {}
    for n, row in enumerate(read_csv(path, PLAN_COLUMNS), start=1):
        rid = row["recipe_id"]
        if not rid or not row["user_id"]:
            raise ValueError(f"Plan line {n} of {path} lacks an account or a recipe.")
        if rid in lines:
            raise ValueError(f"Plan line {n} of {path} is a second one for recipe {rid}.")
        now, proposed = ROLES_BY_WORD.get(row["roles_now"]), ROLES_BY_WORD.get(row["roles_proposed"])
        if now is None or not proposed:
            raise ValueError(f"Plan line {n} of {path} (recipe {rid}) has an unknown role, or proposes none.")
        lines[rid] = PlanLine(row["user_id"], rid, row["title"], now, proposed, row["p_dish"], row["p_component"],
                              row["used_as_detected"], row["kind"])
    return list(lines.values())


def _parse_record(raw: bytes) -> Record:
    entry = json.loads(raw)
    found, wrote = (None if entry[k] is None else ROLES_BY_WORD[entry[k]] for k in ("found", "wrote"))
    record = Record(entry["recipe_id"], entry["user_id"], entry["state"], found, wrote)
    if record.state not in STATES or not record.recipe_id or not record.user_id:
        raise ValueError("unknown state, or no recipe or account")
    if record.state in ("begun", "done") and (found is None or wrote is None):
        raise ValueError("does not say what was found and written")
    return record


def _read(path: str) -> Tuple[List[Record], Optional[str]]:
    """A results file's records, oldest first, and the undo file named by its ``undone`` line, if any.

    A line counts once its newline is on disk. A last line without one was cut off by a kill, before
    the write it announces, and is passed over if it is the beginning of a line of ours; anything
    else that cannot be read is an error, since the file may be somebody's letter.
    """
    records: List[Record] = []
    undone: Optional[str] = None
    *whole, rest = Path(path).read_bytes().split(b"\n")
    for n, raw in enumerate(whole, start=1):
        try:
            if raw.startswith(UNDONE_START):
                undone = str(json.loads(raw)["undo"])
            else:
                records.append(_parse_record(raw))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"Line {n} of {path} cannot be read ({type(exc).__name__}).") from None
    if not any(rest[:len(start)] == start[:len(rest)] for start in (RECORD_START, UNDONE_START)):
        raise ValueError(f"The end of {path} is not a line of a results file. It is left as it is.")
    return records, undone


def read_results(path: str) -> List[Record]:
    return _read(path)[0]


def undone_by(path: str) -> Optional[str]:
    """The undo file of the undo that has been run on this results file, or None."""
    return _read(path)[1]


def fold(records: Iterable[Record]) -> Dict[str, Record]:
    """Each recipe's last record, which is its state."""
    return {record.recipe_id: record for record in records}


def _open_to_append(path: str) -> BinaryIO:
    """Open a file ``_read`` has accepted. A torn last line is cut off, or the next one would be
    joined to it and neither could be read; whole lines are never touched."""
    file = open(path, "ab")
    file.truncate(Path(path).read_bytes().rfind(b"\n") + 1)
    return file


def _append(file: BinaryIO, entry: Mapping[str, Any]) -> None:
    """Add one line. Returns once it is on disk."""
    file.write(json.dumps(entry).encode("utf-8") + b"\n")
    file.flush()
    os.fsync(file.fileno())


def mark_undone(path: str, undo: str) -> None:
    """Record in an apply's results file that ``undo`` is putting its work back, so it never resumes."""
    with _open_to_append(path) as file:
        _append(file, {"state": "undone", "undo": undo})


class Results:
    """A results file being added to. ``record`` returns once the line is on disk.

    ``new`` says whether the operator means to start one: a mistyped name would otherwise start an
    empty file, and every recipe already settled would be weighed again.
    """

    def __init__(self, path: str, *, new: bool) -> None:
        if new and os.path.exists(path):
            raise ValueError(f"{path} is there already; leave --new out to go on with it.")
        if not new and not os.path.exists(path):
            raise ValueError(f"{path} is not there. Check the name, or give --new to start it.")
        records, undone = ([], None) if new else _read(path)
        if undone is not None:
            raise ValueError(f"What {path} records has been undone, with {undone}, and does not resume. "
                             "Make a new plan and a new results file.")
        self.last = fold(records)
        self._path = path

    def __enter__(self) -> "Results":
        self._file = _open_to_append(self._path)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._file.close()

    def record(self, record: Record) -> None:
        entry = record._asdict()
        for name, roles in (("found", record.found), ("wrote", record.wrote)):
            entry[name] = None if roles is None else word(roles)
        _append(self._file, entry)
        self.last[record.recipe_id] = record
