"""The paid check of the lines that name a recipe by its place (scripts/place_goldens.py) and its labels, with no
model, network or database. The recipes here are made up."""
from __future__ import annotations

import json
import logging
import re
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from scripts import place_goldens, suggestion_pass
from scripts.place_goldens import Goldens, Label, Score, Suggestion, load_goldens, score
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions

COOK = "22222222-2222-4222-8222-222222222222"
STEW, RING, SOUP, PIE = (f"55555555-5555-4555-8555-55555555555{n}" for n in (1, 2, 3, 4))


def _id(n: int) -> str:
    return str(uuid.UUID(int=n))


# -- the labels -------------------------------------------------------------------------------------


def test_there_are_96_lines_and_100_other_recipes() -> None:
    goldens = load_goldens()
    assert Counter(line.kind for line in goldens.lines) == {
        "text": 35, "result": 32, "other": 20, "either": 5, "absent": 4}
    assert sum(line.near for line in goldens.lines if line.kind == "result") == 29
    assert len({line.id for line in goldens.lines}) == 96
    assert len(goldens.others) == 100
    assert not goldens.others & {line.recipe_id for line in goldens.lines}
    assert len(goldens.also_right) == 9


def test_the_file_holds_ids_places_and_kinds_only() -> None:
    """So that no title and no line of a cookbook gets into git."""
    held = yaml.safe_load(place_goldens.GOLDENS.read_text(encoding="utf-8"))
    assert set(held) == {"lines", "others", "also_right"}
    for entry in held["lines"] + held["also_right"]:
        assert set(entry) <= {"id", "recipe_id", "at", "kind", "near", "targets"}
        assert re.fullmatch(r"line-\d\d|also-\d\d", entry["id"])
        assert type(entry["at"]) is int
        assert entry.get("kind") in {None, "result", "either", "absent", "text", "other"}
        assert entry.get("near") in {None, True}
    for id_ in held["others"] + [e["recipe_id"] for e in held["lines"] + held["also_right"]] + [
            target for e in held["lines"] + held["also_right"] for target in e.get("targets", [])]:
        assert str(uuid.UUID(id_)) == id_


def _write(path: Path, **over: Any) -> Path:
    held: dict[str, Any] = {
        "lines": [{"id": "line-01", "recipe_id": RING, "at": 0, "kind": "result", "near": True, "targets": [STEW]}],
        "others": [PIE],
        "also_right": [{"id": "also-01", "recipe_id": RING, "at": 1, "targets": [SOUP]}],
    }
    path.write_text(yaml.safe_dump(held | over), "utf-8")
    return path


def test_a_file_of_labels_is_read(tmp_path: Path) -> None:
    assert load_goldens(_write(tmp_path / "g.yaml")) == Goldens(
        [Label("line-01", RING, 0, "result", True, frozenset({STEW}))], frozenset({PIE}),
        [Label("also-01", RING, 1, "also", False, frozenset({SOUP}))])


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"line": "Secret stew"}, "line-01.*unknown"),
        ({"id": "Secret stew"}, "entry 1"),
        ({"recipe_id": "Secret stew"}, "line-01.*recipe_id"),
        ({"targets": ["Secret stew"]}, "line-01.*targets"),
        ({"targets": "Secret stew"}, "line-01.*targets"),
        ({"targets": [RING]}, "line-01.*itself"),
        ({"targets": []}, "line-01.*result"),
        ({"kind": "Secret stew"}, "line-01.*kind"),
        ({"kind": "text", "near": False}, "line-01.*text"),
        ({"near": "Secret stew"}, "line-01.*near"),
        ({"kind": "either", "targets": []}, "line-01.*near"),
        ({"at": "Secret stew"}, "line-01.*at"),
        ({"at": True}, "line-01.*at"),
        ({"at": -1}, "line-01.*at"),
        ({"at": 1}, "also-01.*second label"),
        ({"recipe_id": PIE}, "line-01.*others"),
    ],
)
def test_the_loader_refuses_what_is_no_label_without_quoting_it(
    tmp_path: Path, entry: dict[str, Any], message: str,
) -> None:
    line = {"id": "line-01", "recipe_id": RING, "at": 0, "kind": "result", "near": True, "targets": [STEW], **entry}
    with pytest.raises(ValueError, match=message) as refused:
        load_goldens(_write(tmp_path / "g.yaml", lines=[line]))
    assert "Secret stew" not in str(refused.value)


@pytest.mark.parametrize("over", [{"others": ["Secret stew"]}, {"others": [PIE, PIE]}, {"Secret stew": []},
                                  {"lines": ["Secret stew"]}, {"lines": "Secret stew"}])
def test_the_loader_refuses_a_file_of_another_shape_without_quoting_it(tmp_path: Path, over: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as refused:
        load_goldens(_write(tmp_path / "g.yaml", **over))
    assert "Secret stew" not in str(refused.value)


# -- the marks --------------------------------------------------------------------------------------

#: 29 result lines near their recipe, 3 far from it, one that is no result, and 100 other recipes.
_LINES = [Label(f"line-{n:02}", _id(n), 0, "result", n <= 29, frozenset({_id(900 + n)})) for n in range(1, 33)]
_TEXT = Label("line-33", _id(33), 0, "text", False, frozenset())
_OTHERS = [_id(n) for n in range(200, 300)]
_ALSO = Label("also-01", _OTHERS[0], 4, "also", False, frozenset({_id(999)}))
_MADE_UP = Goldens([*_LINES, _TEXT], frozenset(_OTHERS), [_ALSO])


def _found(count: int) -> list[Suggestion]:
    """The right suggestions for the first ``count`` lines; the first 29 are the near ones."""
    return [Suggestion(line.recipe_id, line.at, *line.targets) for line in _LINES[:count]]


def _wrong(count: int) -> list[Suggestion]:
    """Suggestions on a line of a labelled recipe that has no label."""
    return [Suggestion(_id(33), 10 + n, _id(998)) for n in range(count)]


def _met(suggestions: list[Suggestion], unasked: frozenset[str] = frozenset()) -> list[bool]:
    return [met for _, met in score(_MADE_UP, suggestions, unasked).marks()]


def test_24_of_the_29_near_lines_are_enough_and_23_are_not() -> None:
    assert _met(_found(24)) == [True, True, True]
    assert _met(_found(23)) == [False, True, True]
    assert _met(_found(23) + _found(32)[29:]) == [False, True, True]  # a line that is not near does not count here


def test_nine_in_ten_right_are_enough_and_fewer_are_not() -> None:
    assert _met(_found(27) + _wrong(3)) == [True, True, True]
    assert _met(_found(26) + _wrong(3)) == [True, False, True]


def test_two_others_with_a_wrong_suggestion_are_allowed_and_three_are_not() -> None:
    wrong = [Suggestion(id_, 0, _id(998)) for id_ in _OTHERS[1:4]]
    assert _met(_found(32) + wrong[:2]) == [True, True, True]
    assert _met(_found(32) + wrong) == [True, True, False]


def test_the_others_are_counted_as_recipes() -> None:
    wrong = [Suggestion(_OTHERS[1], at, _id(998)) for at in range(3)]
    result = score(_MADE_UP, _found(32) + wrong, frozenset())
    assert (result.wrong_others, result.made, result.right) == (1, 35, 32)


def test_a_suggestion_on_a_line_with_no_label_is_wrong_unless_also_right_lists_it() -> None:
    listed = Suggestion(_ALSO.recipe_id, 4, _id(999))
    assert score(_MADE_UP, [listed], frozenset()).right == 1
    for other in (listed._replace(at=5), listed._replace(target_id=_id(998)), listed._replace(recipe_id=_OTHERS[1])):
        result = score(_MADE_UP, [other], frozenset())
        assert (result.right, result.wrong_others) == (0, 1)


def test_a_labelled_line_is_right_only_with_one_of_its_targets() -> None:
    either = Label("line-34", _id(34), 0, "either", True, frozenset({_id(1), _id(2)}))
    goldens = Goldens([either, _TEXT, _LINES[0]], frozenset(), [])
    for target, right in ((_id(1), 1), (_id(2), 1), (_id(3), 0)):
        result = score(goldens, [Suggestion(_id(34), 0, target)], frozenset())
        assert (result.right, result.near_found, result.near) == (right, 0, 1)  # only a result line is awaited
    assert score(goldens, [Suggestion(_TEXT.recipe_id, 0, _id(1))], frozenset()).right == 0
    assert score(goldens, [Suggestion(_LINES[0].recipe_id, 0, _id(1))], frozenset()).near_found == 0


def test_marks_met_with_a_recipe_not_asked_to_the_end_are_not_enough() -> None:
    """One that failed has no wrong suggestion, and would help the second and third marks."""
    whole = score(_MADE_UP, _found(32), frozenset())
    assert whole.passed
    assert not score(_MADE_UP, _found(32), frozenset({_OTHERS[5]})).passed
    assert not Score(near_found=23, near=29, right=30, made=30, wrong_others=0, others=100, unasked=0).passed


# -- the run ----------------------------------------------------------------------------------------


def _recipe(recipe_id: str, title: str, lines: list[str], hour: int, **over: Any) -> dict[str, Any]:
    return {
        "id": recipe_id, "user_id": COOK, "title": title, "ingredient_lines": lines, "direction_steps": ["Cook it."],
        "notes": None, "short_version": None, "source_key": "book:rings", "copied_from_recipe_id": None,
        "created_at": f"2026-12-28T{hour:02}:00:00+00:00", **over,
    }


class World:
    """One library, its labels and the model, and the script run against them."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        self.tmp, self._patch, self._caplog, self.report = tmp_path, monkeypatch, caplog, ""
        self.rows = [
            _recipe(STEW, "Lentil ragout", ["1 cup lentils"], 1),
            _recipe(RING, "Lentil ring", ["1 egg", "The preceding ragout", "Butter"], 2),
            _recipe(SOUP, "Onion soup", ["The preceding notes on onions"], 3),
            _recipe(PIE, "Leek pie", ["2 leeks", "The preceding soup"], 4),
        ]
        self.goldens = Goldens(
            [Label("line-01", RING, 1, "result", True, frozenset({STEW})),
             Label("line-02", SOUP, 0, "text", False, frozenset())],
            frozenset({PIE}), [])
        self.frozen: Any = None
        caplog.set_level(logging.INFO)
        monkeypatch.setattr(suggestion_pass, "sleep", lambda _seconds: None)

    def run(self, client: VariationDecisions, *more: str, yes: bool = True, db: Any = None) -> int:
        self._patch.setattr(place_goldens, "load_goldens", lambda: self.goldens)
        self._patch.setattr(place_goldens, "supabase_client", lambda: db or FakeSupabase(self.rows, []))
        self._patch.setattr(place_goldens, "model_client", lambda: client)
        out = self.tmp / "report.md"
        out.unlink(missing_ok=True)
        args = ["--user", COOK, "--out", str(out), *more] + ["--yes"] * yes
        if self.frozen is not None:
            (self.tmp / "frozen.json").write_text(json.dumps(self.frozen), "utf-8")
            args += ["--recipes", str(self.tmp / "frozen.json")]
        try:
            return place_goldens.main(args)
        finally:
            self.report = out.read_text("utf-8") if out.exists() else ""

    def no_text_in_the_log(self) -> None:
        for words in ("ragout", "lentil", "onion", "leek", "preceding"):
            assert words not in self._caplog.text.lower()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> World:
    return World(tmp_path, monkeypatch, caplog)


RIGHT = {"Lentil ring": {"The preceding ragout": "Lentil ragout"}}


def _boom(*_a: object, **_k: object) -> None:
    raise AssertionError("a client was built")


def test_without_yes_nothing_is_built(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(place_goldens, "supabase_client", _boom)
    monkeypatch.setattr(place_goldens, "model_client", _boom)
    assert place_goldens.main(["--user", COOK, "--out", str(tmp_path / "r.md")]) == 2
    assert not (tmp_path / "r.md").exists()


def test_an_unknown_entry_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="no-such"):
        place_goldens.main(["--user", COOK, "--out", str(tmp_path / "r.md"), "--only", "no-such"])


def test_the_three_questions_are_asked_and_a_right_suggestion_passes(world: World) -> None:
    client = VariationDecisions(references=RIGHT)
    assert world.run(client) == 0
    assert client.asked == [
        ("uses_judge", ["Lentil ring", "Onion soup", "Leek pie"]),
        ("uses_lines", ["1 egg", "The preceding ragout", "Butter"]),
        ("uses_recipe", ["The preceding ragout"]),
    ]
    assert "1 of 1 lines" in world.report and "1 of 1 suggestions" in world.report
    assert "Lentil ring" in world.report and "Lentil ragout" in world.report
    world.no_text_in_the_log()


@pytest.mark.parametrize(
    ("references", "said"),
    [
        ({}, "recipe judged to have no such line"),
        ({"Lentil ring": {}}, "line judged no result"),
        ({"Lentil ring": {"The preceding ragout": None}}, "no recipe found"),
        ({"Lentil ring": {"The preceding ragout": "Onion soup"}}, "WRONG"),
    ],
)
def test_a_line_missed_fails_and_the_report_says_where(world: World, references: Any, said: str) -> None:
    assert world.run(VariationDecisions(references=references)) == 1
    assert said in world.report and "0 of 1 lines" in world.report
    world.no_text_in_the_log()


def test_a_wrong_suggestion_on_another_recipe_is_counted_there(world: World) -> None:
    references = RIGHT | {"Leek pie": {"The preceding soup": "Onion soup"}}
    assert world.run(VariationDecisions(references=references)) == 1  # one in two is right
    assert "1 of 1 other recipes" in world.report
    world.goldens = world.goldens._replace(also_right=[Label("also-01", PIE, 1, "also", False, frozenset({SOUP}))])
    assert world.run(VariationDecisions(references=references)) == 0
    assert "0 of 1 other recipes" in world.report


def test_the_report_shows_the_kind_of_a_suggestions_label(world: World) -> None:
    """So that a line for which none would be right too can be told apart."""
    references = RIGHT | {"Leek pie": {"The preceding soup": "Onion soup"}}
    world.goldens.lines[0] = Label("line-01", RING, 1, "either", True, frozenset({STEW}))
    world.run(VariationDecisions(references=references))
    assert "- right, line-01 (either), " in world.report and "- WRONG, no label, " in world.report


def test_only_asks_about_the_one_lines_recipe(world: World) -> None:
    client = VariationDecisions(references=RIGHT)
    assert world.run(client, "--only", "line-01") == 0
    assert client.asked[0] == ("uses_judge", ["Lentil ring"])


def test_a_request_is_tried_twice_and_a_second_failure_is_named_without_its_message(world: World) -> None:
    late = httpx.ReadTimeout("about ragout")
    assert world.run(VariationDecisions(references=RIGHT, errors=[late])) == 0
    for errors in ([late, late], [None, late, late], [None, None, late, late]):
        assert world.run(VariationDecisions(references=RIGHT, errors=errors)) == 1
        assert "ReadTimeout" in world.report and "NOT ASKED TO THE END" in world.report
        assert "about ragout" not in world.report
    world.no_text_in_the_log()


@pytest.mark.parametrize("lines", [["The preceding ragout"], ["1 egg", "Butter", "The preceding ragout"],
                                   ["The preceding ragout", "The preceding ragout"]])
def test_a_label_whose_line_is_not_at_its_place_stops_the_run_and_is_named(world: World, lines: list[str]) -> None:
    world.rows[1]["ingredient_lines"] = lines
    client = VariationDecisions(references=RIGHT)
    with pytest.raises(SystemExit, match="line-01") as refused:
        world.run(client)
    assert "line-02" not in str(refused.value) and "ragout" not in str(refused.value)
    assert not client.calls


def test_the_places_in_the_frozen_texts_are_checked_without_yes(world: World) -> None:
    world.frozen = world.rows
    assert world.run(VariationDecisions(), yes=False) == 2
    world.rows[1]["ingredient_lines"] = ["1 egg"]
    with pytest.raises(SystemExit, match="line-01"):
        world.run(VariationDecisions(), yes=False)


def test_a_label_whose_recipe_is_not_beside_it_stops_the_run(world: World) -> None:
    world.rows[0]["source_key"] = "book:another"
    client = VariationDecisions(references=RIGHT)
    with pytest.raises(SystemExit, match="line-01"):
        world.run(client)
    assert not client.calls


@pytest.mark.parametrize("row", [1, 3])
def test_a_recipe_the_finder_would_not_ask_about_stops_the_run(world: World, row: int) -> None:
    """One of the others, or one with a line that means a recipe."""
    world.rows[row]["source_key"] = None
    client = VariationDecisions()
    with pytest.raises(SystemExit, match=world.rows[row]["id"]):
        world.run(client)
    assert not client.calls


def test_one_for_which_nothing_would_be_right_is_passed_over_as_the_finder_does(world: World) -> None:
    world.rows[2]["source_key"] = None
    client = VariationDecisions(references=RIGHT)
    assert world.run(client) == 0
    assert client.asked[0] == ("uses_judge", ["Lentil ring", "Leek pie"])
    assert "2 recipes were asked about" in world.report
    assert "Not asked about, as the finder would not: line-02" in world.report


def test_the_dry_run_says_how_many_the_finder_would_ask_about(world: World, capsys: pytest.CaptureFixture[str]) -> None:
    world.frozen = world.rows
    assert world.run(VariationDecisions(), yes=False) == 2
    assert "Would ask about 3 recipes" in capsys.readouterr().err
    world.rows[2]["source_key"] = None
    assert world.run(VariationDecisions(), yes=False) == 2
    said = capsys.readouterr().err
    assert "Would ask about 2 recipes" in said and "Not asked about, as the finder would not: line-02" in said


def test_the_dry_run_takes_frozen_texts_that_do_not_say_whether_the_finder_would_ask(
    world: World, capsys: pytest.CaptureFixture[str],
) -> None:
    """Only the text must be in the file; the source and the rest may be read live."""
    keys = ("id", "title", "ingredient_lines", "direction_steps", "notes")
    world.frozen = [{key: row[key] for key in keys} for row in world.rows]
    assert world.run(VariationDecisions(), yes=False) == 2
    assert "Would ask about 3 recipes" in capsys.readouterr().err


@pytest.mark.parametrize("frozen", [False, True])
def test_a_run_that_would_ask_nothing_is_stopped_and_not_passed(world: World, frozen: bool) -> None:
    world.rows[2]["source_key"] = None
    world.frozen = world.rows if frozen else None
    client = VariationDecisions()
    for yes in (True, False) if frozen else (True,):
        with pytest.raises(SystemExit, match="Nothing to ask.*line-02") as refused:
            world.run(client, "--only", "line-02", yes=yes)
        assert refused.value.code not in (0, None)
    assert not client.calls and not world.report


@pytest.mark.parametrize("column", [None, "[\"The preceding ragout\"]"])
def test_an_ingredient_column_that_is_no_list_is_a_line_not_at_its_place(world: World, column: str | None) -> None:
    world.rows[1]["ingredient_lines"] = column
    world.frozen = world.rows
    with pytest.raises(SystemExit, match="not at its place.*line-01") as refused:
        world.run(VariationDecisions())
    assert "ragout" not in str(refused.value)


def test_the_frozen_texts_may_be_a_list_and_stand_over_the_live_ones(world: World) -> None:
    """A saved copy of a library is a list of its recipes."""
    world.frozen = json.loads(json.dumps(world.rows))
    for row in world.rows:
        row |= {"title": "Renamed", "ingredient_lines": ["1 changed line"], "short_version": "{}"}
    assert world.run(VariationDecisions(references=RIGHT)) == 0


def test_the_recipes_are_read_a_hundred_at_a_time(world: World) -> None:
    """Their ids travel in the request's address, which has a limit."""
    more = [_recipe(_id(n), f"Dish {n}", ["1 egg"], 5) for n in range(1, 151)]
    world.rows += more
    world.goldens = world.goldens._replace(others=frozenset(row["id"] for row in more))
    db, sizes = FakeSupabase(world.rows, []), []
    db.about_to_read = lambda _table, filters: sizes.append(len(filters.get("id", [])))
    client = VariationDecisions(references=RIGHT)
    assert world.run(client, db=db) == 0
    assert [size for size in sizes if size] == [100, 52]
    assert sum(len(titles) for step, titles in client.asked if step == "uses_judge") == 152


def test_nothing_is_written_to_the_database(world: World) -> None:
    before = json.dumps(world.rows)
    world.run(VariationDecisions(references=RIGHT))
    assert json.dumps(world.rows) == before
