"""The file code the operator scripts share (scripts/results_file.py), with a record of the test's own.

test_role_plan.py and test_find_variations.py cover it with the two real records.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, NamedTuple

import pytest

from scripts import results_file
from scripts.results_file import RECORD_START, UNDONE_START, Results, fold, mark_undone, read_csv, undone_by, write_csv


class _Record(NamedTuple):
    recipe_id: str
    state: str


def _parse(entry: Mapping[str, Any]) -> _Record:
    record = _Record(entry["recipe_id"], entry["state"])
    if record.state not in ("begun", "done"):
        raise ValueError("a private line")
    return record


def _dump(record: _Record) -> Dict[str, Any]:
    return record._asdict()


def _results(path, *, new: bool = False) -> Results[_Record]:
    return Results(str(path), new=new, parse=_parse, dump=_dump)


def _read(path) -> List[_Record]:
    return results_file.read_results(str(path), _parse)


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
