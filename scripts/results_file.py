"""
scripts/results_file.py -- the files of an operator script that plans, writes and undoes: the plan's CSV, or
a paid run's report, and the results file that lets a killed run go on. No database, no model, and no rule of
any one script.

A results file holds one JSON line for each state that what a run works on, a recipe or a suggestion, reaches:
its record's ``key`` says which one it is. The script that owns the file says what a line holds: ``parse``
turns one into its record and raises ValueError for one that is not its own, and ``dump`` gives the line back,
with ``recipe_id`` first, since a torn line is known by how it begins.

A script may name the ``command`` a results file is kept for. The file's first line then says it, and a file
that says another, or none, is refused: an undo's file would otherwise pass for an apply's.
"""
from __future__ import annotations

import csv
import json
import logging
import os
from contextlib import contextmanager
from pathlib import Path
from typing import (
    Any,
    BinaryIO,
    Callable,
    Dict,
    Generic,
    Iterable,
    Iterator,
    List,
    Mapping,
    Optional,
    Protocol,
    Self,
    Sequence,
    Tuple,
    TypeVar,
)

log = logging.getLogger("results-file")

#: How each of the two lines a results file holds begins, after the one that names its command. A test holds
#: them to what is written.
RECORD_START = b'{"recipe_id": "'
UNDONE_START = b'{"state": "undone", "undo": "'


class RefusedError(ValueError):
    """What the operator named cannot be worked with: a file, or an account. The message is for the operator,
    and holds no text of a recipe. A script shows it without a traceback, and any other error with one."""


class InUseError(RefusedError):
    """A finished file could not take its place, because another program holds the old one open."""


class HasKey(Protocol):
    @property
    def key(self) -> str: ...


R = TypeVar("R", bound=HasKey)
Parse = Callable[[Mapping[str, Any]], R]


def outside_git(path: Path, holds: str) -> None:
    """Refuse a path inside any git checkout, this one, another worktree or another repository."""
    if any((folder / ".git").exists() for folder in path.resolve().parents):
        raise SystemExit(f"{path} is in a git checkout, and {holds} a cookbook's text; name a file outside.")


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


def _part(path: str) -> str:
    return f"{path}.part"


@contextmanager
def _writing_part(path: str) -> Iterator[None]:
    try:
        yield
    except PermissionError:
        raise InUseError(f"{_part(path)} could not be written; another program may have it open. "
                         "Close it there.") from None


def _move_into_place(path: str) -> None:
    try:
        os.replace(_part(path), path)
    except PermissionError:
        raise InUseError(f"{path} could not be replaced; another program may have it open. "
                         f"{_part(path)} holds the whole file.") from None


def write_csv(path: str, columns: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    """Written beside and moved into place, so a killed run leaves the last whole file."""
    with _writing_part(path), open(_part(path), "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows([columns, *rows])
    _move_into_place(path)


def write_text(path: str, text: str) -> None:
    """Written beside and moved into place, as ``write_csv`` does."""
    with _writing_part(path):
        Path(_part(path)).write_text(text, encoding="utf-8")
    _move_into_place(path)


def unless_in_use(write: Callable[[], None]) -> None:
    """One of the writes of a paid run before its last: a file in use is logged, and the run goes on."""
    try:
        write()
    except InUseError as exc:
        log.warning("%s The run goes on.", exc)


def _command_line(command: str) -> bytes:
    return json.dumps({"command": command}).encode("utf-8")


def _read(path: str, parse: Parse[R], command: Optional[str]) -> Tuple[List[R], Optional[str]]:
    """A results file's records, oldest first, and the undo file named by its ``undone`` line, if any.

    A line counts once its newline is on disk. A last line without one was cut off by a kill, before
    the write it announces, and is passed over if it is the beginning of a line of ours; anything
    else that cannot be read is an error, since the file may be somebody's letter.
    """
    records: List[R] = []
    undone: Optional[str] = None
    *whole, rest = Path(path).read_bytes().split(b"\n")
    starts: Tuple[bytes, ...] = (RECORD_START, UNDONE_START)
    first = 1
    if command is not None and whole:
        if whole.pop(0) != _command_line(command):
            raise RefusedError(f"The first line of {path} does not name the command '{command}'; it may be "
                               "another command's. It is left as it is.")
        first = 2
    elif command is not None:
        starts = (_command_line(command),)
    for n, raw in enumerate(whole, start=first):
        try:
            if raw.startswith(UNDONE_START):
                undone = str(json.loads(raw)["undo"])
            else:
                records.append(parse(json.loads(raw)))
        except (ValueError, KeyError, TypeError) as exc:
            raise RefusedError(f"Line {n} of {path} cannot be read ({type(exc).__name__}).") from None
    if not any(rest[:len(start)] == start[:len(rest)] for start in starts):
        raise RefusedError(f"The end of {path} is not a line of a results file. It is left as it is.")
    return records, undone


def read_results(path: str, parse: Parse[R], command: Optional[str] = None) -> List[R]:
    return _read(path, parse, command)[0]


def undone_by(path: str, parse: Parse[R], command: Optional[str] = None) -> Optional[str]:
    """The undo file of the undo that has been run on this results file, or None."""
    return _read(path, parse, command)[1]


def fold(records: Iterable[R]) -> Dict[str, R]:
    """Each key's last record, which is its state."""
    return {record.key: record for record in records}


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
    empty file, and everything already settled would be weighed again.
    """

    def __init__(self, path: str, *, new: bool, parse: Parse[R], dump: Callable[[R], Mapping[str, Any]],
                 command: Optional[str] = None) -> None:
        if new and os.path.exists(path):
            raise RefusedError(f"{path} is there already; leave --new out to go on with it.")
        if not new and not os.path.exists(path):
            raise RefusedError(f"{path} is not there. Check the name, or give --new to start it.")
        records, undone = ([], None) if new else _read(path, parse, command)
        if undone is not None:
            raise RefusedError(f"What {path} records has been undone, with {undone}, and does not resume. "
                               "Make a new plan and a new results file.")
        self.last = fold(records)
        self._path = path
        self._dump = dump
        self._command = command

    def __enter__(self) -> Self:
        self._file = _open_to_append(self._path)
        if self._command is not None and os.path.getsize(self._path) == 0:
            _append(self._file, {"command": self._command})
        return self

    def __exit__(self, *_exc: object) -> None:
        self._file.close()

    def record(self, record: R) -> None:
        _append(self._file, self._dump(record))
        self.last[record.key] = record
