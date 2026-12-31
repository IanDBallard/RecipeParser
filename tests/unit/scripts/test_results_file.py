"""The file code the operator scripts share (scripts/results_file.py), with a record of the test's own.

test_role_plan.py, test_find_variations.py and test_find_references.py cover it with the real records.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any, Dict, List, Mapping, NamedTuple, Optional

import pytest

from scripts import results_file
from scripts.results_file import (
    RECORD_START,
    UNDONE_START,
    InUseError,
    Results,
    fold,
    mark_undone,
    read_csv,
    undone_by,
    unless_in_use,
    write_csv,
    write_text,
)


class _Record(NamedTuple):
    recipe_id: str
    state: str

    @property
    def key(self) -> str:
        return self.recipe_id


def _parse(entry: Mapping[str, Any]) -> _Record:
    record = _Record(entry["recipe_id"], entry["state"])
    if record.state not in ("begun", "done"):
        raise ValueError("a private line")
    return record


def _dump(record: _Record) -> Dict[str, Any]:
    return record._asdict()


def _results(path, *, new: bool = False, command: Optional[str] = None) -> Results[_Record]:
    return Results(str(path), new=new, parse=_parse, dump=_dump, command=command)


def _read(path, command: Optional[str] = None) -> List[_Record]:
    return results_file.read_results(str(path), _parse, command)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "r.jsonl"


def test_a_record_is_on_disk_when_record_returns_and_is_the_recipes_state(path):
    with _results(path, new=True) as results:
        for state in ("begun", "done"):
            results.record(_Record("r1", state))
            assert _read(path)[-1] == results.last["r1"] == _Record("r1", state)
    assert fold(_read(path)) == {"r1": _Record("r1", "done")}


def test_a_file_is_gone_on_with(path):
    with _results(path, new=True) as results:
        results.record(_Record("r1", "done"))
    with _results(path) as results:
        assert results.last == {"r1": _Record("r1", "done")}
        results.record(_Record("r2", "begun"))
    assert [r.recipe_id for r in _read(path)] == ["r1", "r2"]


def test_new_must_agree_with_whether_the_file_is_there(path):
    with pytest.raises(ValueError, match="--new"):
        _results(path)
    assert not path.exists()
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="--new"):
        _results(path, new=True)


def test_a_line_torn_anywhere_is_passed_over_and_cut_off_before_the_next(path):
    with _results(path, new=True) as results:
        results.record(_Record("r1", "done"))
    whole = path.read_bytes()
    assert whole.startswith(RECORD_START)
    for length in range(1, len(whole)):
        path.write_bytes(whole + whole[:length])
        assert _read(path) == [_Record("r1", "done")]
        with _results(path) as results:
            results.record(_Record("r2", "done"))
        assert [r.recipe_id for r in _read(path)] == ["r1", "r2"]


@pytest.mark.parametrize("content", [b"a letter", b'{"recipe_id": "r1", "state": "odd"}\n', b"[]\n", b"3\n", b"\n"])
def test_a_file_that_is_not_ours_is_refused_untouched_and_not_quoted(path, content):
    path.write_bytes(content)
    with pytest.raises(ValueError, match="r.jsonl") as refused:
        _results(path)
    assert path.read_bytes() == content
    assert "letter" not in str(refused.value) and "private" not in str(refused.value)


def test_what_was_undone_does_not_resume(path):
    with _results(path, new=True) as results:
        results.record(_Record("r1", "done"))
    assert undone_by(str(path), _parse) is None
    mark_undone(str(path), "u.jsonl")
    line = path.read_bytes().splitlines()[-1]
    assert line.startswith(UNDONE_START) and json.loads(line) == {"state": "undone", "undo": "u.jsonl"}
    assert undone_by(str(path), _parse) == "u.jsonl" and _read(path) == [_Record("r1", "done")]
    with pytest.raises(ValueError, match="u.jsonl"):
        _results(path)


def test_a_file_without_a_command_holds_records_alone(path):
    """As judge_roles.py writes and reads it."""
    with _results(path, new=True) as results:
        assert path.read_bytes() == b""
        results.record(_Record("r1", "done"))
    assert path.read_bytes() == b'{"recipe_id": "r1", "state": "done"}\n'


def test_a_command_is_the_files_first_line_and_another_command_is_refused_it(path):
    with _results(path, new=True, command="undo") as results:
        assert path.read_bytes() == b'{"command": "undo"}\n'  # before the first record
        results.record(_Record("r1", "done"))
    with _results(path, command="undo") as results:
        assert results.last == {"r1": _Record("r1", "done")}
    assert path.read_bytes().count(b"command") == 1 and _read(path, "undo") == [_Record("r1", "done")]
    before = path.read_bytes()
    for command in ("apply", None):
        with pytest.raises(ValueError, match="r.jsonl"):
            _results(path, command=command)
        with pytest.raises(ValueError, match="r.jsonl"):
            _read(path, command)
    assert path.read_bytes() == before


def test_a_file_that_names_no_command_is_refused_one(path):
    with _results(path, new=True) as results:
        results.record(_Record("r1", "done"))
    with pytest.raises(ValueError, match="apply"):
        _results(path, command="apply")


def test_a_command_torn_anywhere_is_written_again(path):
    whole = b'{"command": "undo"}\n'
    for length in range(len(whole)):
        path.write_bytes(whole[:length])
        with _results(path, command="undo") as results:
            assert path.read_bytes() == whole and results.last == {}
    path.write_bytes(whole[:-2])
    with pytest.raises(ValueError, match="r.jsonl"):
        _results(path, command="apply")
    assert path.read_bytes() == whole[:-2]


def test_a_file_in_use_is_left_and_the_part_holds_the_whole(tmp_path, monkeypatch, caplog):
    path = str(tmp_path / "p.csv")
    write_csv(path, ["a"], [["old"]])

    def in_use(_source, _target):
        raise PermissionError(13, "in use")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", in_use)
        with pytest.raises(InUseError, match=r"p\.csv\.part"):
            write_csv(path, ["a"], [["new"]])
        with caplog.at_level(logging.WARNING):
            unless_in_use(lambda: write_csv(path, ["a"], [["new"]]))
        assert "p.csv" in caplog.text
    assert read_csv(path, ["a"]) == [{"a": "old"}] and read_csv(f"{path}.part", ["a"]) == [{"a": "new"}]


def test_only_a_file_in_use_is_gone_on_from():
    def another_fault():
        raise PermissionError(13, "the folder")

    with pytest.raises(PermissionError):
        unless_in_use(another_fault)


def test_a_text_is_moved_into_place(tmp_path):
    path = tmp_path / "r.md"
    for text in ("one", "caf\u00e9"):
        write_text(str(path), text)
        assert path.read_text("utf-8") == text and [p.name for p in tmp_path.iterdir()] == ["r.md"]


def test_a_csv_round_trips_and_a_write_cut_short_leaves_the_last_whole_one(tmp_path):
    path = str(tmp_path / "p.csv")
    write_csv(path, ["a", "b"], [["1", 'x, "y"\nz']])

    def cut_short():
        yield ["2", "new"]
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        write_csv(path, ["a", "b"], cut_short())
    assert read_csv(path, ["a", "b"]) == [{"a": "1", "b": 'x, "y"\nz'}]
    with pytest.raises(ValueError, match="columns"):
        read_csv(path, ["a"])
    assert read_csv(path, ["a"], exact=False)[0]["a"] == "1"


@pytest.mark.parametrize("write", [
    lambda path: results_file.write_csv(path, ["a"], [["1"]]),
    lambda path: results_file.write_text(path, "1"),
], ids=["csv", "text"])
def test_a_part_file_that_is_open_elsewhere_does_not_end_a_paid_run(write, tmp_path, monkeypatch, caplog):
    path = str(tmp_path / "plan.csv")

    def held(*_args, **_kwargs):
        raise PermissionError(13, "in use")

    monkeypatch.setattr("builtins.open", held)
    monkeypatch.setattr(results_file.Path, "write_text", held)
    with pytest.raises(results_file.InUseError, match="plan.csv.part could not be written"):
        write(path)
    results_file.unless_in_use(lambda: write(path))
    assert "The run goes on." in caplog.text
