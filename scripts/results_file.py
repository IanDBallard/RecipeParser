"""
scripts/results_file.py -- the files of an operator script that plans, writes and undoes: the plan's CSV,
and the results file that lets a killed run go on. No database, no model, and no rule of any one script.

A results file holds one JSON line for each state a recipe reaches. The script that owns it says what a
line holds: ``parse`` turns one into its record and raises ValueError for one that is not its own, and
``dump`` gives the line back, with ``recipe_id`` first, since a torn line is known by how it begins.
"""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
from typing import (
    Any,
    BinaryIO,
    Callable,
    Dict,
    Generic,
    Iterable,
    List,
    Mapping,
    Optional,
    Protocol,
    Self,
    Sequence,
    Tuple,
    TypeVar,
)

#: How each of the two lines a results file holds begins. A test holds them to what is written.
RECORD_START = b'{"recipe_id": "'
UNDONE_START = b'{"state": "undone", "undo": "'


class RefusedError(ValueError):
    """What the operator named cannot be worked with: a file, or an account. The message is for the operator,
    and holds no text of a recipe. A script shows it without a traceback, and any other error with one."""


class HasRecipe(Protocol):
    @property
    def recipe_id(self) -> str: ...


R = TypeVar("R", bound=HasRecipe)
Parse = Callable[[Mapping[str, Any]], R]


def read_csv(path: str, columns: Sequence[str], *, exact: bool = True) -> List[Dict[str, str]]:
    """The rows of a CSV with these columns, and no others when ``exact``. A byte order mark is allowed."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            header, *rows = [*csv.reader(f, strict=True)] or [[]]
    except (csv.Error, UnicodeDecodeError) as exc:
        raise RefusedError(f"{path} cannot be read as a CSV file: {exc}.") from None
    if header != list(columns) if exact else not set(columns) <= set(header):
        raise RefusedError(f"{path} does not have the columns {', '.join(columns)}.")
    for n, cells in enumerate(rows, start=1):
        if len(cells) != len(header):
            raise RefusedError(f"Line {n} after the header of {path} has {len(cells)} cells, not {len(header)}.")
    return [dict(zip(header, cells)) for cells in rows]


def write_csv(path: str, columns: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    """Written beside and moved into place, so a killed run leaves the last whole file."""
    part = f"{path}.part"
    with open(part, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([columns, *rows])
    os.replace(part, path)


def _read(path: str, parse: Parse[R]) -> Tuple[List[R], Optional[str]]:
    """A results file's records, oldest first, and the undo file named by its ``undone`` line, if any.

    A line counts once its newline is on disk. A last line without one was cut off by a kill, before
    the write it announces, and is passed over if it is the beginning of a line of ours; anything
    else that cannot be read is an error, since the file may be somebody's letter.
    """
    records: List[R] = []
    undone: Optional[str] = None
    *whole, rest = Path(path).read_bytes().split(b"\n")
    for n, raw in enumerate(whole, start=1):
        try:
            if raw.startswith(UNDONE_START):
                undone = str(json.loads(raw)["undo"])
            else:
                records.append(parse(json.loads(raw)))
        except (ValueError, KeyError, TypeError) as exc:
            raise RefusedError(f"Line {n} of {path} cannot be read ({type(exc).__name__}).") from None
    if not any(rest[:len(start)] == start[:len(rest)] for start in (RECORD_START, UNDONE_START)):
        raise RefusedError(f"The end of {path} is not a line of a results file. It is left as it is.")
    return records, undone


def read_results(path: str, parse: Parse[R]) -> List[R]:
    return _read(path, parse)[0]


def undone_by(path: str, parse: Parse[R]) -> Optional[str]:
    """The undo file of the undo that has been run on this results file, or None."""
    return _read(path, parse)[1]


def fold(records: Iterable[R]) -> Dict[str, R]:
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


class Results(Generic[R]):
    """A results file being added to. ``record`` returns once the line is on disk.

    ``new`` says whether the operator means to start one: a mistyped name would otherwise start an
    empty file, and every recipe already settled would be weighed again.
    """

    def __init__(self, path: str, *, new: bool, parse: Parse[R], dump: Callable[[R], Mapping[str, Any]]) -> None:
        if new and os.path.exists(path):
            raise RefusedError(f"{path} is there already; leave --new out to go on with it.")
        if not new and not os.path.exists(path):
            raise RefusedError(f"{path} is not there. Check the name, or give --new to start it.")
        records, undone = ([], None) if new else _read(path, parse)
        if undone is not None:
            raise RefusedError(f"What {path} records has been undone, with {undone}, and does not resume. "
                               "Make a new plan and a new results file.")
        self.last = fold(records)
        self._path = path
        self._dump = dump

    def __enter__(self) -> Self:
        self._file = _open_to_append(self._path)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._file.close()

    def record(self, record: R) -> None:
        _append(self._file, self._dump(record))
        self.last[record.recipe_id] = record
