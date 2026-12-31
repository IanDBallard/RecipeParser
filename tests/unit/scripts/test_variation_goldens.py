"""The paid checks of recipe variations (scripts/full_recipe_goldens.py and scripts/find_goldens.py) and the
goldens they read, with no model, network or database.

The runs go through ``main``, so what is asserted is the exit code, the report and what the log holds.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml

from scripts import find_goldens, full_recipe_goldens, variation_goldens
from scripts.variation_goldens import Golden, load_goldens
from tests.unit import share_fakes
from tests.unit.scripts.fake_supabase import FakeSupabase
from tests.unit.variation_fakes import VariationDecisions

COOK = "22222222-2222-4222-8222-222222222222"
BAKE, CUMIN, PIE = (f"55555555-5555-4555-8555-55555555555{n}" for n in (1, 2, 3))
PAIR = Golden("variation-01", CUMIN, BAKE)
ALONE = Golden("neither-02", PIE, None)


# -- the entries ------------------------------------------------------------------------------------


def test_there_are_twenty_entries_eleven_with_an_original() -> None:
    entries = load_goldens()
    assert len(entries) == 20
    assert len({e.id for e in entries}) == len({e.recipe_id for e in entries}) == 20
    pairs = [e for e in entries if e.original_id is not None]
    assert len(pairs) == 11
    assert not {e.recipe_id for e in entries} & {e.original_id for e in pairs}


def test_the_file_holds_ids_and_flags_only() -> None:
    """So that no title and no line of a cookbook gets into git."""
    for entry in yaml.safe_load(variation_goldens.GOLDENS.read_text(encoding="utf-8")):
        assert set(entry) <= {"id", "recipe_id", "original_id", "expect_gap", "expect_sum"}
        assert re.fullmatch(r"(variation|uses|neither)-\d\d", entry["id"])
        for key in ("recipe_id", "original_id"):
            assert entry[key] is None or str(uuid.UUID(entry[key])) == entry[key]
        assert {entry.get("expect_gap"), entry.get("expect_sum")} <= {None, True}


def test_two_pairs_expect_a_gap_and_a_sum() -> None:
    entries = load_goldens()
    assert sorted(e.recipe_id[:8] for e in entries if e.expect_gap) == ["79b881af", "d04b8ff8"]
    assert sorted(e.recipe_id[:8] for e in entries if e.expect_sum) == ["79b881af", "d04b8ff8"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"title": "Secret stew"}, "unknown"),
        ({"recipe_id": "Secret stew"}, "recipe_id"),
        ({"original_id": "Secret stew"}, "original_id"),
        ({"original_id": CUMIN}, "itself"),
        ({"expect_gap": "maybe"}, "expect_gap"),
        ({"original_id": None, "expect_sum": True}, "no original"),
    ],
)
def test_the_loader_refuses_what_is_not_an_id_or_a_flag(tmp_path: Path, entry: dict, message: str) -> None:
    path = tmp_path / "g.yaml"
    path.write_text(yaml.safe_dump([{"id": "uses-01", "recipe_id": CUMIN, "original_id": BAKE, **entry}]), "utf-8")
    with pytest.raises(ValueError, match=message) as refused:
        load_goldens(path)
    assert "Secret stew" not in str(refused.value)


@pytest.mark.parametrize("named", [{"id": "Secret stew"}, {"id": "variation-1"}, {"id": 7}, {}])
def test_the_loader_names_an_entry_with_no_neutral_id_by_its_place(tmp_path: Path, named: dict) -> None:
    """The id is what both scripts log, so a recipe's title must not stand there."""
    path = tmp_path / "g.yaml"
    entries = [{"id": "uses-01", "recipe_id": PIE, "original_id": None}, {**named, "recipe_id": CUMIN, "title": "x"}]
    path.write_text(yaml.safe_dump(entries), "utf-8")
    with pytest.raises(ValueError, match="entry 2") as refused:
        load_goldens(path)
    assert "Secret stew" not in str(refused.value)


def test_the_loader_refuses_an_entry_that_is_no_mapping_without_quoting_it(tmp_path: Path) -> None:
    path = tmp_path / "g.yaml"
    path.write_text("- Secret stew\n", "utf-8")
    with pytest.raises(ValueError, match="entry 1") as refused:
        load_goldens(path)
    assert "Secret stew" not in str(refused.value)


def test_the_loader_refuses_an_entry_without_an_original_id_and_a_second_of_one_name(tmp_path: Path) -> None:
    path = tmp_path / "g.yaml"
    path.write_text(yaml.safe_dump([{"id": "uses-01", "recipe_id": CUMIN}]), "utf-8")
    with pytest.raises(ValueError, match="original_id"):
        load_goldens(path)
    path.write_text(yaml.safe_dump([{"id": "uses-01", "recipe_id": CUMIN, "original_id": BAKE}] * 2), "utf-8")
    with pytest.raises(ValueError, match="second"):
        load_goldens(path)


# -- what both scripts refuse -----------------------------------------------------------------------

both = pytest.mark.parametrize("script", [full_recipe_goldens, find_goldens])


def _boom(*_a: object, **_k: object) -> None:
    raise AssertionError("a client was built")


@both
def test_without_yes_nothing_is_built(script: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(script, "supabase_client", _boom)
    monkeypatch.setattr(script, "model_client", _boom)
    assert script.main(["--user", COOK, "--out", str(tmp_path / "r.md")]) == 2
    assert not (tmp_path / "r.md").exists()


@both
def test_a_file_with_recipe_text_may_not_stand_in_a_git_checkout(script: Any, tmp_path: Path) -> None:
    """The report and the frozen texts hold a cookbook's words. A worktree's ``.git`` is a file."""
    (tmp_path / "repo" / "deep").mkdir(parents=True)
    (tmp_path / "repo" / ".git").write_text("gitdir: elsewhere", "utf-8")
    inside = tmp_path / "repo" / "deep" / "f"
    with pytest.raises(SystemExit, match="git checkout"):
        script.main(["--user", COOK, "--out", str(inside)])
    inside.write_text("{}", "utf-8")
    with pytest.raises(SystemExit, match="git checkout"):
        script.main(["--user", COOK, "--out", str(tmp_path / "r.md"), "--recipes", str(inside)])


@both
def test_a_bad_command_line_is_refused_before_anything_is_spent(script: Any, tmp_path: Path) -> None:
    out = tmp_path / "r.md"
    with pytest.raises(SystemExit, match="no-such"):
        script.main(["--user", COOK, "--out", str(out), "--only", "no-such"])
    with pytest.raises(SystemExit, match="folder"):
        script.main(["--user", COOK, "--out", str(tmp_path / "nowhere" / "r.md")])
    out.write_text("an earlier paid report", "utf-8")
    with pytest.raises(SystemExit, match="there already"):
        script.main(["--user", COOK, "--out", str(out)])
    assert out.read_text("utf-8") == "an earlier paid report"


# -- the runs ---------------------------------------------------------------------------------------


def _recipe(recipe_id: str, title: str, lines: list[str], steps: list[str], **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": recipe_id, "user_id": COOK, "title": title, "ingredient_lines": lines, "direction_steps": steps,
        "notes": None, "language": "en", "source_region": "US", "recipe_originals": {"language": "en"},
        "short_version": None, "source_key": "book:bakes", "copied_from_recipe_id": None,
        "created_at": "2026-12-28T10:00:00+00:00",
    }
    for name, unit in (("servings", ""), ("prep", "_minutes"), ("cook", "_minutes")):
        row |= {f"{name}_min{unit}": None, f"{name}_max{unit}": None, f"{name}_note": None}
    return row | over


def _recipes() -> list[dict[str, Any]]:
    return [
        _recipe(BAKE, "Plain lentil bake", ["2 cups lentils"], ["Bake for 30 minutes."]),
        _recipe(CUMIN, "Lentil bake with cumin", ["1 teaspoon cumin"], ["Make Plain lentil bake with cumin."]),
        _recipe(PIE, "Onion pie", ["1 onion"], ["Bake it."]),
    ]


def _line(text: str, *sources: str, mark: str = "same", factor: str = "1", was: str = "") -> dict[str, Any]:
    return {"text": text, "from": list(sources), "mark": mark, "factor": factor, "was": was}


DOUBLED = _line("4 cups lentils", "OI1", mark="changed", factor="2", was="2 cups; doubled")


def _answer(**over: Any) -> dict[str, Any]:
    return {
        "ingredients": [_line("", "OI1"), _line("1 teaspoon cumin", "VI1", mark="added")],
        "steps": [_line("", "OS1", "VS1")],
        "left_out": [], "gaps": [], "servings": "", "prep_time": "", "cook_time": "", **over,
    }


class Writer:
    """Anthropic's client: answers each request with the next of ``script``, the last again and again."""

    def __init__(self, *script: Any) -> None:
        self.script, self.requests = list(script), []

    def with_options(self, **_: Any) -> Any:
        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=self._create)))

    def _create(self, **request: Any) -> Any:
        self.requests.append(request)
        answer = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(answer, BaseException):
            raise answer
        return SimpleNamespace(
            stop_reason="end_turn", model="the-model", content=[SimpleNamespace(type="text", text=json.dumps(answer))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=1000),
        )


class World:
    """One library, the goldens and the models, and the scripts run against them."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
        self.tmp, self._patch, self._caplog, self.report = tmp_path, monkeypatch, caplog, ""
        self.rows = _recipes()
        self.goldens = [PAIR, ALONE]
        self.frozen: Any = None
        caplog.set_level(logging.INFO)

    def _run(self, script: Any, db: Any, client: Any, *more: str) -> int:
        self._patch.setattr(script, "load_goldens", lambda: self.goldens)
        self._patch.setattr(script, "supabase_client", lambda: db)
        self._patch.setattr(script, "model_client", lambda: client)
        out = self.tmp / "report.md"
        out.unlink(missing_ok=True)
        args = ["--user", COOK, "--out", str(out), "--yes", *more]
        if self.frozen is not None:
            (self.tmp / "frozen.json").write_text(json.dumps(self.frozen), "utf-8")
            args += ["--recipes", str(self.tmp / "frozen.json")]
        try:
            return script.main(args)
        finally:
            self.report = out.read_text("utf-8") if out.exists() else ""

    def write(self, client: Writer, *more: str) -> int:
        db = share_fakes.FakeSupabase()
        db.tables["recipes"] = self.rows
        return self._run(full_recipe_goldens, db, client, *more)

    def find(self, client: VariationDecisions, *more: str) -> int:
        return self._run(find_goldens, FakeSupabase(self.rows, []), client, *more)

    def no_text_in_the_log(self) -> None:
        for words in ("lentil", "cumin", "onion"):
            assert words not in self._caplog.text.lower()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> World:
    return World(tmp_path, monkeypatch, caplog)


# -- full_recipe_goldens.py


def test_each_pair_is_written_twice_and_the_report_holds_the_drafts(world: World) -> None:
    client = Writer(_answer())
    assert world.write(client) == 0
    assert len(client.requests) == 2  # the entry with no original is not written
    assert "Plain lentil bake" in client.requests[0]["messages"][0]["content"]
    assert world.report.count("2 cups lentils") == 2
    assert "0 of 2 drafts failed" in world.report
    assert "$0.05" in world.report  # 2 x (1,000 in at $4 and 1,000 out at $20 a million)
    world.no_text_in_the_log()


def test_a_source_line_not_accounted_for_fails_the_check_in_either_run(world: World) -> None:
    lost = _answer(ingredients=[_line("", "OI1")])
    assert world.write(Writer(_answer(), lost)) == 1
    assert "1 of 2 drafts failed" in world.report
    assert "Not used: 1 teaspoon cumin" in world.report
    world.no_text_in_the_log()


def test_an_expected_gap_must_be_reported(world: World) -> None:
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_gap=True)]
    assert world.write(Writer(_answer())) == 1
    assert world.write(Writer(_answer(gaps=["No oven temperature is given."]))) == 0
    assert "No oven temperature is given." in world.report


def test_an_expected_sum_must_be_done_and_hold(world: World) -> None:
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    assert world.write(Writer(_answer())) == 1
    cumin = _line("1 teaspoon cumin", "VI1", mark="added")
    assert world.write(Writer(_answer(ingredients=[DOUBLED, cumin]))) == 0
    assert "x 2: 4 cups lentils (was 2 cups; doubled)" in world.report
    wrong = {**DOUBLED, "text": "5 cups lentils"}
    assert world.write(Writer(_answer(ingredients=[wrong, cumin]))) == 1
    assert "Check this amount: 5 cups lentils" in world.report


@pytest.mark.parametrize(
    "line",
    [
        {**DOUBLED, "text": "2 cups lentils"},  # says x 2 and keeps the amount
        _line("", "OI1", factor="2"),  # the code copies the original's words
        {**DOUBLED, "text": "2 cups red lentils", "factor": "1.0"},
        {**DOUBLED, "text": "Lentils"},
    ],
)
def test_a_factor_with_no_figure_changed_is_no_sum(world: World, line: dict[str, Any]) -> None:
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    answer = _answer(ingredients=[line, _line("1 teaspoon cumin", "VI1", mark="added")])
    assert world.write(Writer(answer)) == 1
    assert "FAILED: no sum done" in world.report
    assert "READ" not in world.report


def test_a_sum_that_changes_no_figure_is_marked_beside_one_that_does(world: World) -> None:
    """It is not a failure: "a 1-lb. can" made twice is rightly "two 1-lb. cans"."""
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    kept = _line("1 teaspoon cumin", "VI1", mark="changed", factor="2", was="1 teaspoon")
    assert world.write(Writer(_answer(ingredients=[DOUBLED, kept]))) == 0
    assert "x 2: 1 teaspoon cumin (was 1 teaspoon) - NO FIGURE CHANGED" in world.report
    assert world.report.count("NO FIGURE CHANGED") == 2  # one line, two runs


def test_a_sum_is_compared_with_the_originals_line_and_not_with_the_words_that_ask_for_it(world: World) -> None:
    """"Half the lentils" writes a half, and so does the right answer."""
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    world.rows[0]["ingredient_lines"], world.rows[1]["ingredient_lines"] = ["1 cup lentils"], ["Half the lentils"]
    halved = _line("1/2 cup lentils", "OI1", "VI1", mark="changed", factor="1/2", was="1 cup")
    assert world.write(Writer(_answer(ingredients=[halved]))) == 0
    assert "NO FIGURE CHANGED" not in world.report


def test_what_only_a_reader_can_confirm_is_asked_in_the_report(world: World) -> None:
    """Any gap and any sum pass, so "passed" alone would say more than was checked."""
    gap, cumin = "No oven temperature is given.", _line("1 teaspoon cumin", "VI1", mark="added")
    both_met = Writer(_answer(ingredients=[DOUBLED, cumin], gaps=[gap]))
    assert world.write(both_met) == 0
    assert "READ" not in world.report and "0 to confirm by reading" in world.report  # nothing was expected
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_gap=True, expect_sum=True)]
    assert world.write(both_met) == 0
    assert world.report.count("- READ: is this the gap that was meant?") == 2
    assert world.report.count("- READ: is this the sum that was meant, and done on every line it needs?") == 2
    assert "4 to confirm by reading" in world.report


def test_words_that_name_no_recipe_are_reported_and_fail_nothing(world: World) -> None:
    client = Writer(_answer(
        ingredients=[{**DOUBLED, "was": "2 cups in The Original"}],
        left_out=[{"id": "VI1", "reason": "the variation drops it"}],
        gaps=["The original gives no temperature.", "Originally baked in a tin."],
    ))
    assert world.write(client, "--only", "variation-01") == 0
    assert world.report.count('says "the original" or "the variation"') == 6  # three places, two runs


def test_a_failed_call_costs_that_draft_only(world: World) -> None:
    assert world.write(Writer(RuntimeError("about lentils"), _answer())) == 1
    assert "1 of 2 drafts failed" in world.report and "RuntimeError" in world.report
    world.no_text_in_the_log()


def test_a_stopped_run_keeps_what_was_paid_for_and_says_so(world: World) -> None:
    with pytest.raises(KeyboardInterrupt):
        world.write(Writer(_answer(), KeyboardInterrupt()))
    assert "STOPPED after 1 of 2 drafts" in world.report and "2 cups lentils" in world.report


def test_the_report_is_on_disk_before_the_next_draft_is_asked_for(world: World) -> None:
    """So a kill that lets nothing more run loses the draft under way at most."""
    client, seen, report = Writer(_answer()), [], world.tmp / "report.md"
    create = client._create

    def look_and_create(**request: Any) -> Any:
        seen.append(report.read_text("utf-8") if report.exists() else "")
        return create(**request)

    client._create = look_and_create  # type: ignore[method-assign]
    assert world.write(client) == 0
    assert seen[0] == "" and "STOPPED after 1 of 2 drafts" in seen[1] and "2 cups lentils" in seen[1]
    assert "STOPPED" not in world.report and not (world.tmp / "report.md.part").exists()


def test_a_report_open_in_another_program_does_not_end_the_run(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def in_use(_source: str, _target: str) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(os, "replace", in_use)
    client = Writer(_answer())
    with pytest.raises(SystemExit, match=r"report\.md\.part"):
        world.write(client)
    assert len(client.requests) == 2
    assert "0 of 2 drafts failed" in (world.tmp / "report.md.part").read_text("utf-8")


@pytest.mark.parametrize("factor", ["2x", "two", "1 1/2", "2/0"])
def test_a_factor_that_cannot_be_read_fails_a_golden_that_expects_a_sum(world: World, factor: str) -> None:
    """The amount beside it is wrong, and the good sum must not hide that."""
    wrong = _line("5 teaspoons cumin", "VI1", mark="changed", factor=factor, was="1 teaspoon")
    client = Writer(_answer(ingredients=[DOUBLED, wrong]))
    assert world.write(client) == 0  # no sum is expected: reported only
    assert world.report.count(f'FACTOR NOT READ, "{factor}": 5 teaspoons cumin') == 2
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    assert world.write(client) == 1
    assert "FAILED: 1 factor(s) not read" in world.report
    world.no_text_in_the_log()


def test_a_blank_factor_is_no_sum_and_no_fault(world: World) -> None:
    world.goldens = [Golden("variation-01", CUMIN, BAKE, expect_sum=True)]
    cumin = _line("1 teaspoon cumin", "VI1", mark="added", factor=" ")
    assert world.write(Writer(_answer(ingredients=[DOUBLED, cumin]))) == 0
    assert "NOT READ" not in world.report


def test_an_answer_that_cannot_be_followed_says_why(world: World) -> None:
    assert world.write(Writer(_answer(steps=[_line("", "OS9")]))) == 1
    assert "FullRecipeUnusable: step 1 names a source line that does not exist" in world.report


def test_frozen_text_stands_over_the_live_row_and_the_rest_is_read_live(world: World) -> None:
    """A variation whose full recipe was saved is no variation any more."""
    row = world.rows[1]
    world.frozen = {CUMIN[:8]: {k: row[k] for k in ("id", "title", "ingredient_lines", "direction_steps", "notes")}
                    | {"base_servings": 99}}
    row |= {"ingredient_lines": ["2 cups lentils", "1 teaspoon cumin"], "short_version": "{}", "servings_note": "Six"}
    client = Writer(_answer())
    assert world.write(client) == 0
    shown = client.requests[0]["messages"][0]["content"].split("VARIATION")[1]
    assert "VI1: 1 teaspoon cumin" in shown and "2 cups lentils" not in shown and "99" not in shown
    assert "Six" in shown


@pytest.mark.parametrize("script", ["write", "find"])
def test_a_variation_that_is_one_no_more_stops_the_run_before_it_costs(world: World, script: str) -> None:
    world.rows[1]["short_version"] = "{}"
    client = Writer(_answer()) if script == "write" else VariationDecisions()
    with pytest.raises(SystemExit, match=f"--recipes.*{CUMIN}"):
        getattr(world, script)(client)
    assert not (client.requests if isinstance(client, Writer) else client.calls)


@pytest.mark.parametrize("script", ["write", "find"])
def test_a_recipe_that_is_not_the_cooks_stops_the_run_before_it_costs(world: World, script: str) -> None:
    world.rows[1]["user_id"] = "someone else"
    client = Writer(_answer()) if script == "write" else VariationDecisions()
    with pytest.raises(SystemExit, match=CUMIN):
        getattr(world, script)(client)
    assert not (client.requests if isinstance(client, Writer) else client.calls)


@pytest.mark.parametrize("frozen", [[], {}, ["Lentil"], {"a": {"id": CUMIN, "title": "Lentil"}}, {"a": "Lentil"}])
def test_a_frozen_file_of_another_shape_is_refused_without_quoting_it(world: World, frozen: Any) -> None:
    world.frozen = frozen
    with pytest.raises(SystemExit) as refused:
        world.write(Writer(_answer()))
    assert "frozen.json" in str(refused.value) and "Lentil" not in str(refused.value)


# -- find_goldens.py


def test_a_variation_found_with_its_original_passes(world: World) -> None:
    client = VariationDecisions({"Lentil bake with cumin": "Plain lentil bake"})
    assert world.find(client) == 0
    assert client.judged == [["Lentil bake with cumin", "Onion pie"]]
    assert client.picked == ["Lentil bake with cumin"]
    assert "1 of 1 variations found with the right original" in world.report
    world.no_text_in_the_log()


@pytest.mark.parametrize(
    ("originals", "said"),
    [
        ({}, "not judged a variation"),
        ({"Lentil bake with cumin": None}, "no original found"),
        ({"Lentil bake with cumin": "Onion pie"}, "the wrong original"),
    ],
)
def test_a_variation_missed_fails(world: World, originals: dict[str, str | None], said: str) -> None:
    assert world.find(VariationDecisions(originals)) == 1
    assert said in world.report
    assert "0 of 1 variations found with the right original" in world.report
    world.no_text_in_the_log()


def test_a_yes_on_a_recipe_that_is_no_variation_is_reported_and_fails_nothing(world: World) -> None:
    client = VariationDecisions({"Lentil bake with cumin": "Plain lentil bake", "Onion pie": "Plain lentil bake"})
    assert world.find(client) == 0
    assert "1 of 1 others judged a variation" in world.report


def test_a_request_that_fails_is_a_miss_named_without_its_message(world: World) -> None:
    assert world.find(VariationDecisions({}, [httpx.ReadTimeout("about lentils")])) == 1
    assert "ReadTimeout" in world.report
    late = VariationDecisions({"Lentil bake with cumin": "Plain lentil bake"}, [None, httpx.ReadTimeout("lentils")])
    assert world.find(late) == 1
    assert "ReadTimeout" in world.report
    world.no_text_in_the_log()


def test_the_finder_reads_the_frozen_text_of_every_recipe_it_is_offered(world: World) -> None:
    keys = ("id", "title", "ingredient_lines", "direction_steps", "notes")
    world.frozen = {row["id"]: {k: row[k] for k in keys} for row in world.rows[:2]}
    for row in world.rows[:2]:
        row |= {"title": "Renamed", "short_version": "{}"}
    assert world.find(VariationDecisions({"Lentil bake with cumin": "Plain lentil bake"})) == 0


def test_a_recipe_the_finder_would_not_ask_about_stops_the_run(world: World) -> None:
    world.rows[1]["source_key"] = None
    client = VariationDecisions()
    with pytest.raises(SystemExit, match=CUMIN):
        world.find(client)
    assert not client.calls


def test_neither_script_writes_to_the_database(world: World) -> None:
    before = json.dumps(world.rows)
    world.write(Writer(_answer()))
    world.find(VariationDecisions({"Lentil bake with cumin": "Plain lentil bake"}))
    assert json.dumps(world.rows) == before
