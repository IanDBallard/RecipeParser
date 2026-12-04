"""scripts/backfill_measure_facts.py ask — each stored line's words asked once, resumably, behind its brakes.

Every line here is invented. The model, the database and the day are stubs: nothing is called, paid for or read.
"""

from __future__ import annotations

import ast
import datetime
import json
import os
import re
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Sequence

import httpx
import pytest
from google.genai import errors as genai_errors

from recipeparser import gemini
from recipeparser.core.stored_facts import BATCH, Reply, read_reply
from recipeparser.exceptions import AIServiceTimeoutError, DailyQuotaExhaustedError, JobCancelledError
from recipeparser.models import StructuredIngredient
from scripts import backfill_measure_facts as mod
from scripts import measure_benchmark

ID = "00000000-0000-4000-8000-%012d"
SNAP = {"derived_attempts": 0, "derived_attempts_rev": 0, "facts_claimed_at": None,
        "read_at": "2026-12-01T12:00:00+00:00"}
DAY = "2026-12-01"
NOON = datetime.datetime(2026, 12, 1, 12, tzinfo=datetime.timezone.utc)
AT = NOON.isoformat()
URL, KEY_OF_DB, KEY_OF_AI = "https://zzref.example.co", "zzservicekey", "zzmodelkey"


def _line(text: str, amount: Any = 1, unit: Optional[str] = "cup", **over: Any) -> Dict[str, Any]:
    built = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit=unit, name="x", fallback_string=text)
    return {**built.model_dump(), "amount": amount, **over}


def _texts(count: int) -> List[str]:
    return [f"1 cup zzfood{n}" for n in range(count)]


def _row(text: str, place: int = 0, **over: Any) -> Dict[str, Any]:
    return {"line_index": place, "fallback_string": text, "measure_food": text.split()[-1], "measure_form": None,
            "also_each": None, "g_per_ml": 0.5, "g_each": None, "unit": "cup", "amount": 1, "state": "solid", **over}


def _every(texts: Sequence[str]) -> List[Dict[str, Any]]:
    return [_row(text, n) for n, text in enumerate(texts)]


class Model:
    """Answers each call as ``behave`` says of its number and texts, and keeps what it was asked."""

    def __init__(self, behave: Optional[Callable[[int, List[str]], Any]] = None, tokens: Any = (100, 40, 2)) -> None:
        self.asked: List[List[str]] = []
        self._behave = behave or (lambda n, texts: _every(texts))
        self._tokens = tokens
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, **kwargs: Any) -> Any:
        found = re.search(r"ingredients=(\[.*?\]) directions=", kwargs["contents"].split("RAW RECIPE:")[1], re.DOTALL)
        assert found is not None
        texts = ast.literal_eval(found[1])
        self.asked.append(texts)
        reply = self._behave(len(self.asked), texts)
        if isinstance(reply, BaseException):
            raise reply
        usage = None
        if self._tokens is not None:
            names = ("prompt_token_count", "candidates_token_count", "thoughts_token_count")
            usage = SimpleNamespace(**dict(zip(names, self._tokens, strict=True)))
        text = reply if isinstance(reply, str) else json.dumps({"structured_ingredients": reply})
        return SimpleNamespace(text=text, usage_metadata=usage, candidates=[])


class Query:
    def __init__(self, base: "Base", table: str) -> None:
        self._base, self._said = base, [table]

    def __getattr__(self, name: str) -> Callable[..., "Query"]:
        if name not in ("select", "eq", "in_", "limit", "order", "gt"):
            raise AssertionError(f"the brakes only read: {name}")

        def add(*args: Any, **kwargs: Any) -> "Query":
            self._said.append((name, *args, *sorted(kwargs.items())))
            return self

        return add

    def execute(self) -> Any:
        asked = next((x for x in self._said if x[0] == "in_" and x[1] == "id"), None)
        if asked is not None:
            self._base.looked.append(self._said)
            if self._base.error is not None and self._base.error[0] == "ids":
                raise self._base.error[1]
            held = [{"id": x} for x in asked[2] if self._base.ids is None or x in self._base.ids]
            return SimpleNamespace(data=held[:1], count=None)
        self._base.read.append(self._said)
        if self._base.error is not None and self._said[0] == self._base.error[0]:
            raise self._base.error[1]
        if self._said[0] == "ai_settings":
            rows = [{"paused": self._base.paused}] if self._base.settings is None else self._base.settings
            return SimpleNamespace(data=rows, count=None)
        if self._said[0] == "recipes":
            after = next((x[2] for x in self._said if x[0] == "gt"), "")
            due = self._base.due
            # The database hands over no more rows than its own limit, whatever is asked for.
            page = due
            if isinstance(due, list):
                page = [row for row in due if not isinstance(row, dict) or row["id"] > after][: self._base.cap]
            return SimpleNamespace(data=page, count=None)
        return SimpleNamespace(data=[], count=self._base.jobs)


class Base:
    """The database as the brakes read it."""

    def __init__(self) -> None:
        self.paused, self.jobs = False, 0
        self.due: Any = []  # the recipes due in the facts queue
        self.cap = 2
        self.read: List[List[Any]] = []
        self.error: Any = None
        self.settings: Any = None  # the rows of ai_settings, when not the one
        self.ids: Any = None  # the recipes it holds, None for every one
        self.looked: List[List[Any]] = []

    def table(self, name: str) -> Query:
        return Query(self, name)


class Run:
    """The command, its model and database stubbed, over one snapshot and one replies file."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.replies = tmp_path, tmp_path / "replies.jsonl"
        self.base, self.now, self.built = Base(), NOON, 0
        self.connected: List[Any] = []
        self._patch = monkeypatch
        self.env = tmp_path / "live.env"
        self.env.write_text(
            f"SUPABASE_URL={URL}\nSUPABASE_SERVICE_ROLE_KEY={KEY_OF_DB}\nGOOGLE_API_KEY={KEY_OF_AI}\n", "ascii"
        )

        def connect(url: str, key: str) -> Base:
            self.connected.append((url, key))
            return self.base

        monkeypatch.setattr(mod, "_now", lambda: self.now)
        monkeypatch.setattr(mod, "GlobalRateLimiter", lambda: None)
        monkeypatch.setattr(mod, "_database", connect)
        for name in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"):
            monkeypatch.setenv(name, "zzprocess")
        monkeypatch.setattr(gemini, "BACKOFF_BASE_SECS", 0)
        self.snapshot(*map(_line, _texts(1)))

    def snapshot(self, *lines: Dict[str, Any]) -> None:
        self.records([
            {"id": ID % 1, "text": json.dumps(lines), "body_rev": 1, "derived_rev": 1, "facts_due": False, **SNAP},
        ])

    def records(self, records: Sequence[Dict[str, Any]]) -> None:
        path = self.folder / "snapshot.jsonl"
        path.unlink(missing_ok=True)
        mod.write_lines(records, path)

    def texts(self, count: int) -> List[str]:
        texts = _texts(count)
        self.snapshot(*map(_line, texts))
        return texts

    def argv(self, max_calls: Any = 1000, ceiling: Any = None, live: bool = True) -> List[str]:
        more = ["--live", "--env-file", str(self.env)] if live else []
        if ceiling is not None:
            more += ["--daily-ceiling", str(ceiling)]
        return ["ask", "--snapshot", str(self.folder / "snapshot.jsonl"), "--replies", str(self.replies),
                "--max-calls", str(max_calls), *more]

    def __call__(self, model: Model, **kwargs: Any) -> int:
        def build(key: str) -> Model:
            assert key == KEY_OF_AI
            self.built += 1
            return model

        self._patch.setattr(mod, "_gemini_client", build)
        return mod.main(self.argv(**kwargs))

    def written(self) -> List[Dict[str, Any]]:
        return [json.loads(line) for line in self.replies.read_text("ascii").splitlines()]

    def said(self) -> Dict[str, Any]:
        """The records of texts, by text key."""
        return {r["key"]: r for r in self.written() if "key" in r}

    def calls(self) -> List[int]:
        return [r["call"] for r in self.written() if set(r) == {"call", "at"}]


@pytest.fixture(name="run")
def run_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Run:
    return Run(tmp_path, monkeypatch)


def _flat(model: Model) -> List[str]:
    return [text for texts in model.asked for text in texts]


def _of(texts: Sequence[str]) -> set[str]:
    return {mod.text_key(text) for text in texts}


# ---------------------------------------------------------------------------
# What is asked, and what is kept
# ---------------------------------------------------------------------------


def test_each_text_is_asked_once_and_its_reply_is_kept(run: Run) -> None:
    texts, model = run.texts(45), Model()
    assert run(model) == mod.DONE
    assert sorted(_flat(model)) == sorted(texts) and [len(b) for b in model.asked] == [20, 20, 5]
    assert run.said().keys() == _of(texts)
    for call, batch in enumerate(model.asked, 1):
        for text in batch:
            row = _row(text)
            assert run.said()[mod.text_key(text)] == {
                "key": mod.text_key(text), "outcome": "answered", "answer": gemini.read_measures(row), "unit": "cup",
                "amount": 1.0, "state": "solid", "call": call, "day": DAY,
            }
    assert "zzfood" not in re.sub(r'"food": "zzfood\d+"', "", run.replies.read_text("ascii"))


def test_the_replies_read_back_as_the_plan_takes_them(run: Run) -> None:
    texts = run.texts(3)
    run(Model(lambda n, asked: [_row(t, unit=5, amount="x") for t in asked if t != texts[1]]))
    said = mod.read_replies(run.replies).said
    assert said[mod.text_key(texts[0])] == Reply(gemini.read_measures(_row(texts[0])), None, None)
    assert said[mod.text_key(texts[1])] == {} and len(said) == 3
    changes = mod.plan(mod.load_rows(run.folder / "snapshot.jsonl"), said, {}, mod.CLASSES, allow_given_up=1)
    foods = [line["measure_food"] for line in json.loads(changes[0].written)]
    assert foods == ["zzfood0", "", "zzfood2"]


def test_the_first_line_is_what_the_run_was_made_with(run: Run) -> None:
    run(Model())
    stamp = run.written()[0]
    assert stamp == {**measure_benchmark.stamp("refine"), "created": DAY}
    assert {"model", "rules", "truth", "batch", "created"} <= set(stamp)
    assert stamp["rules"] == gemini.measure_hash() and stamp["batch"] == BATCH


def test_a_text_already_in_the_file_is_not_asked(run: Run) -> None:
    texts = run.texts(45)
    first, second, third = Model(), Model(), Model()
    assert run(first, max_calls=2) == mod.STOPPED
    assert run(second) == mod.DONE
    assert len(_flat(first)) == 20 and sorted(_flat(first) + _flat(second)) == sorted(texts)
    assert run.calls() == [1, 2, 3]
    before = run.replies.read_bytes()
    built = run.built
    assert run(third) == mod.DONE
    assert third.asked == [] and run.built == built and run.replies.read_bytes() == before


def test_a_text_a_fresh_snapshot_adds_is_asked(run: Run) -> None:
    run.texts(3)
    run(Model())
    model = Model()
    texts = run.texts(5)
    run(model)
    assert sorted(_flat(model)) == texts[3:]


def test_what_is_asked_is_what_the_plan_needs(run: Run) -> None:
    flour = _line("2 cups  Flour", 2, "cups")
    lines = [
        flour, {**flour, "fallback_string": "2 CUPS flour"}, _line("3 cups rye", 3, "cups", measure_food="rye"),
        _line("4 cups oats", 4, "cups", measure_food=""), _line("salt", None, None), _line("  ", 1, None),
        {**_line("For the top", 1, None), "kind": "heading"}, _line("5 cups " + "x" * 2000, 5, "cups"),
    ]
    good = {"body_rev": 1, "derived_rev": 1, "facts_due": False, **SNAP}
    run.records([
        {"id": ID % 1, "text": json.dumps(lines), **good},
        {"id": ID % 2, "text": json.dumps([_line("6 cups queued")]), **good, "facts_due": True},
        {"id": ID % 3, "text": json.dumps([_line("7 cups stale")]), **good, "derived_rev": 0},
        {"id": ID % 4, "text": json.dumps([flour]), **good},
        {"id": ID % 5, "text": None, **good},
    ])
    model = Model()
    assert run(model) == mod.DONE
    assert sorted(_flat(model)) == ["2 cups  Flour", "4 cups oats"]


def test_a_text_is_sent_with_one_of_its_lines(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: List[Any] = []
    real = mod.ask_lines
    monkeypatch.setattr(mod, "ask_lines", lambda lines, *a, **k: asked.append(lines) or real(lines, *a, **k))
    run.snapshot(_line("2 cups flour", 2, "cups"), _line("3 eggs", 3, None), _line("2 CUPS flour", 9, "jars"))
    run(Model())
    (lines,) = asked
    assert sorted((x.line, x.unit, x.amount) for x in lines) == [("2 cups flour", "cups", 2.0), ("3 eggs", None, 3.0)]


def test_the_texts_are_in_a_shuffled_order_that_is_the_same_every_time(run: Run, tmp_path: Path) -> None:
    texts = run.texts(60)
    first, again = Model(), Model()
    run(first)
    run.replies.unlink()
    run.snapshot(*map(_line, reversed(texts)))
    run(again)
    assert again.asked == first.asked
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    assert sorted(order) == sorted(texts) and order != texts and order != sorted(texts)
    assert first.asked == [order[:20], order[20:40], order[40:]]
    fewer = mod.ask_order({mod.text_key(t): t for t in texts[:-1]})
    assert fewer == [t for t in order if t != texts[-1]]


def test_a_fresh_snapshot_does_not_move_the_sample(run: Run) -> None:
    texts = run.texts(400)
    first, second = Model(), Model()
    run(first, max_calls=3)
    run.replies.unlink()
    run.snapshot(*map(_line, texts[:-1]))
    run(second, max_calls=3)
    assert len(set(_flat(first)) & set(_flat(second))) >= 39


def test_a_run_that_goes_on_asks_the_next_of_the_order(run: Run) -> None:
    texts = run.texts(100)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    for n in range(2):
        model = Model()
        run(model, max_calls=2)
        assert model.asked == [order[20 * n : 20 * n + 20]]


def test_a_batch_is_a_call_to_ask_lines_and_is_in_the_file_before_the_next(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    run.texts(60)
    held: List[int] = []

    def behave(n: int, texts: List[str]) -> Any:
        held.append(len(run.said()))
        return _every(texts)

    sizes: List[int] = []
    real = mod.ask_lines
    monkeypatch.setattr(mod, "ask_lines", lambda lines, *a, **k: sizes.append(len(lines)) or real(lines, *a, **k))
    run(Model(behave))
    assert held == [0, 20, 40] and sizes == [20, 20, 20]


def test_a_call_is_in_the_file_before_it_is_made(run: Run) -> None:
    run.texts(1)
    seen: List[List[int]] = []

    def behave(n: int, texts: List[str]) -> Any:
        seen.append(run.calls())
        return [] if n == 1 else _every(texts)

    run(Model(behave))
    assert seen == [[1], [1, 2]]


@pytest.mark.parametrize("state", ["solid", "liquid", "", "odd"])
def test_a_rows_state_is_kept(run: Run, state: str) -> None:
    run(Model(lambda n, texts: [_row(texts[0], state=state)]))
    assert next(iter(run.said().values()))["state"] == state


@pytest.mark.parametrize("state", [None, 5, True, [], {"a": 1}, 0.5])
def test_a_state_that_is_no_text_is_null(run: Run, state: Any) -> None:
    run(Model(lambda n, texts: [_row(texts[0], state=state)]))
    assert next(iter(run.said().values()))["state"] is None


def test_a_row_with_none_of_it_is_kept(run: Run) -> None:
    texts = run.texts(2)
    run(Model(lambda n, asked: [_row(texts[0]), {"fallback_string": texts[1]}]))
    held = run.said()[mod.text_key(texts[1])]
    assert held["outcome"] == "answered" and (held["unit"], held["amount"], held["state"]) == (None, None, None)
    assert mod.read_replies(run.replies).said[held["key"]] == read_reply({})


def test_hostile_values_of_a_row_are_written_and_read_back(run: Run) -> None:
    row = {"measure_food": "a\u2028\u00e9", "measure_form": "\ud800", "also_each": [], "g_per_ml": 10**400,
           "g_each": "x", "unit": "crème\n ", "amount": 10**300, "state": "\ud800"}
    run(Model(lambda n, texts: [_row(texts[0], **row)]))
    (held,) = run.said().values()
    assert mod.read_replies(run.replies).said[held["key"]] == read_reply(row)


# ---------------------------------------------------------------------------
# A text left out, and a reply that is another's
# ---------------------------------------------------------------------------


def test_a_text_that_is_asked_again_is_of_its_own_call(run: Run) -> None:
    texts = run.texts(3)
    run(Model(lambda n, asked: [_row(t) for t in asked if n == 2 or t != texts[1]]))
    assert [run.said()[mod.text_key(t)]["call"] for t in texts] == [1, 2, 1]


def test_a_text_two_readable_replies_left_out_is_given_up(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    texts = run.texts(2)
    model = Model(lambda n, asked: [_row(texts[0])] if n == 1 else [])
    assert run(model) == mod.DONE  # its batch had an answer
    assert run.said()[mod.text_key(texts[1])] == {
        "key": mod.text_key(texts[1]), "outcome": "given_up", "answer": {}, "unit": None, "amount": None,
        "state": None, "call": 2, "day": DAY,
    }
    assert "answered: 1" in (out := capsys.readouterr().out) and "given up: 1" in out and "unread: 0" in out
    again = Model()
    run(again)
    assert again.asked == []


def test_a_text_never_read_is_not_recorded_and_is_asked_by_the_next_run(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(2)
    assert run(Model(lambda n, asked: [_row(texts[0])] if n == 1 else "not json")) == mod.UNREAD != 0
    assert run.said().keys() == _of(texts[:1]) and "unread: 1" in capsys.readouterr().out
    again = Model()
    run(again)
    assert again.asked == [[texts[1]]] and run.calls() == [1, 2, 3]


def test_a_shifted_reply_reaches_no_other_text(run: Run) -> None:
    texts = run.texts(4)

    def behave(n: int, asked: List[str]) -> Any:
        # Every row is the next line's by its index; those of two texts are reworded, so they are no line's.
        return [_row(t if t in texts[:2] else f"{t} reworded", k + 1, measure_food=f"of{t}")
                for k, t in enumerate(asked)]

    run(Model(behave))
    for text in texts[:2]:
        assert run.said()[mod.text_key(text)]["answer"]["food"] == f"of{text}"
    assert [run.said()[mod.text_key(text)]["outcome"] for text in texts[2:]] == ["given_up"] * 2


# ---------------------------------------------------------------------------
# The budget
# ---------------------------------------------------------------------------

BUSY = genai_errors.ServerError(503, {"error": {"code": 503, "status": "UNAVAILABLE", "message": "busy"}})


def _mixed(n: int, texts: List[str]) -> Any:
    """Good, then a retry, then a reply that leaves half out."""
    return [_every(texts), BUSY, _every(texts[: len(texts) // 2]), "not json", BUSY][n % 5]


@pytest.mark.parametrize("behave", [None, lambda n, t: [], lambda n, t: "not json", lambda n, t: BUSY, _mixed])
@pytest.mark.parametrize("most", [1, 2, 3, 4, 5, 6, 7, 11, 13])
def test_no_more_calls_are_made_than_allowed(run: Run, behave: Any, most: int) -> None:
    run.texts(200)
    model = Model(behave)
    run(model, max_calls=most)
    assert len(model.asked) <= most and run.calls() == list(range(1, len(model.asked) + 1))


@pytest.mark.parametrize("behave", [None, lambda n, t: [], lambda n, t: BUSY, _mixed])
@pytest.mark.parametrize("ceiling", [1, 2, 3, 7, 11])
def test_no_more_calls_are_made_in_a_day_than_its_ceiling(run: Run, behave: Any, ceiling: int) -> None:
    run.texts(400)
    model = Model(behave)
    for _ in range(4):
        run(model, ceiling=ceiling)
    assert len(model.asked) <= ceiling


def test_a_batch_is_not_started_with_no_room_for_its_second_call(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(100)
    model = Model()
    assert run(model, max_calls=4) == mod.STOPPED
    assert len(model.asked) == 3 and len(run.said()) == 60
    out = capsys.readouterr().out
    assert "--max-calls" in out and "asked: 60" in out
    one = Model()
    assert run(one, max_calls=1) == mod.STOPPED and one.asked == []


def test_a_batch_that_could_use_the_last_two_calls_is_started(run: Run) -> None:
    run.texts(20)
    model = Model(lambda n, texts: _every(texts) if n == 2 else [])
    assert run(model, max_calls=2) == mod.DONE
    assert len(model.asked) == 2


def test_a_retry_past_the_budget_is_not_made_and_its_batch_is_not_recorded(run: Run) -> None:
    run.texts(40)
    model = Model(lambda n, texts: _every(texts) if n == 1 else BUSY)
    assert run(model, max_calls=3) == mod.STOPPED
    assert len(model.asked) == 3 and len(run.said()) == 20 and run.calls() == [1, 2, 3]


def test_a_run_s_budget_is_its_own_and_the_days_is_not(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(200)
    model = Model()
    assert run(model, max_calls=4, ceiling=5) == mod.STOPPED and len(model.asked) == 3
    assert run(model, max_calls=4, ceiling=5) == mod.STOPPED and len(model.asked) == 4
    assert "--daily-ceiling" in capsys.readouterr().out
    assert run(model, max_calls=4, ceiling=5) == mod.STOPPED and len(model.asked) == 4
    run.now += datetime.timedelta(hours=24)
    assert run(model, max_calls=4, ceiling=5) == mod.STOPPED and len(model.asked) == 7


def test_calls_that_gave_nothing_are_in_the_days_count_when_a_run_resumes(run: Run) -> None:
    run.texts(200)
    failed = Model(lambda n, texts: ValueError("odd"))
    assert run(failed, ceiling=4) == mod.FAILED and len(failed.asked) == 3 and run.said() == {}
    model = Model()
    assert run(model, ceiling=4) == mod.STOPPED and model.asked == []


HOUR = datetime.timedelta(hours=1)


def test_the_ceiling_is_of_any_24_hours_so_of_googles_day_too(run: Run) -> None:
    """Google's quota day is the Pacific one: ten minutes either side of the UTC midnight are one day of it."""
    run.texts(400)
    run.now = datetime.datetime(2026, 12, 1, 23, 50, tzinfo=datetime.timezone.utc)
    model = Model()
    run(model, ceiling=5)
    run.now += HOUR / 3
    run(model, ceiling=5)
    assert len(model.asked) == 4
    run.now += 23 * HOUR
    run(model, ceiling=5)
    assert len(model.asked) == 4
    run.now += HOUR
    run(model, ceiling=5)
    assert len(model.asked) == 8


@pytest.mark.parametrize(("later", "free"), [(24 * HOUR, True), (23 * HOUR + HOUR / 2, False), (-HOUR, False)])
def test_a_call_counts_for_24_hours_and_while_the_clock_is_behind_it(
    run: Run, later: datetime.timedelta, free: bool
) -> None:
    run.texts(100)
    run(Model(), ceiling=2)
    run.now += later
    model = Model()
    run(model, ceiling=2)
    assert len(model.asked) == free


def test_the_time_is_read_at_each_call(run: Run) -> None:
    run.texts(200)

    def behave(n: int, texts: List[str]) -> Any:
        run.now = NOON + n * HOUR
        return _every(texts)

    assert run(Model(behave), max_calls=3) == mod.STOPPED
    assert [r["at"] for r in run.written() if "at" in r] == [AT, (NOON + HOUR).isoformat()]


def test_the_time_is_utcs() -> None:
    now = mod._now()
    assert now.utcoffset() == datetime.timedelta(0)
    assert abs(now - datetime.datetime.now(datetime.timezone.utc)) < datetime.timedelta(minutes=1)


# ---------------------------------------------------------------------------
# Texts left out, and whether the model was well
# ---------------------------------------------------------------------------


def test_an_outage_that_replies_in_empty_lists_gives_nothing_up(run: Run) -> None:
    run.texts(400)
    for _ in range(3):
        model = Model(lambda n, texts: [])
        assert run(model) == mod.FAILED and len(model.asked) == 6
        assert run.said() == {}


def test_a_model_that_answers_one_text_in_twenty_gives_nothing_up(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(100)
    assert run(Model(lambda n, t: [_row(t[0])] if len(t) == 20 else [])) == mod.UNREAD
    assert len(run.said()) == 5 and {r["outcome"] for r in run.said().values()} == {"answered"}
    out = capsys.readouterr().out
    assert "given up: 0" in out and "unread: 95" in out


@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize(("foods", "foodless", "kept"), [(10, 0, True), (9, 0, False), (9, 10, False), (10, 5, True),
                                                         (19, 0, True)])
def test_a_text_given_up_is_kept_where_half_its_batch_named_a_food(
    run: Run, foods: int, foodless: int, kept: bool, last: bool
) -> None:
    texts = run.texts(20 if last else 40)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    first = order[:20]
    seen: List[int] = []

    def behave(n: int, asked: List[str]) -> Any:
        seen.append(len(run.said()))
        if not set(asked) <= set(first):
            return _every(asked)
        rows = [_row(t) for t in first[:foods]] + [_row(t, measure_food="") for t in first[foods : foods + foodless]]
        return [r for r in rows if r["fallback_string"] in asked]

    assert run(Model(behave)) == (mod.DONE if kept else mod.UNREAD)
    gone = first[foods + foodless :]
    assert {k for k, r in run.said().items() if r["outcome"] == "given_up"} == (_of(gone) if kept else set())
    assert len(run.said()) == len(texts) - (0 if kept else len(gone))
    if not last:
        assert seen[2] == foods + foodless  # held back until the batch after it is well


def test_a_batch_left_out_whole_is_not_given_up_by_a_later_one(run: Run) -> None:
    texts = run.texts(60)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    assert run(Model(lambda n, asked: [] if n <= 2 else _every(asked))) == mod.UNREAD
    assert run.said().keys() == _of(order[20:])


def test_the_foodless_answers_of_a_batch_are_not_kept_at_the_end(run: Run) -> None:
    texts = run.texts(40)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    assert run(Model(lambda n, t: [_row(x, measure_food="x" if n == 1 else "") for x in t])) == mod.UNREAD
    assert run.said().keys() == _of(order[:20])


def test_the_foodless_answers_of_two_batches_are_kept_by_one_that_is_well(run: Run) -> None:
    texts = run.texts(60)
    assert run(Model(lambda n, t: [_row(x, measure_food="" if n <= 2 else "x") for x in t])) == mod.DONE
    assert run.said().keys() == _of(texts)


# ---------------------------------------------------------------------------
# Texts tried before
# ---------------------------------------------------------------------------


def _stubborn(*places: int) -> Callable[[Run, List[str]], Callable[[int, List[str]], Any]]:
    def make(run: Run, texts: List[str]) -> Callable[[int, List[str]], Any]:
        order = mod.ask_order({mod.text_key(t): t for t in texts})
        odd = {order[n] for n in places}
        return lambda n, asked: "not json" if odd & set(asked) else _every(asked)

    return make


@pytest.mark.parametrize("most", [2, 3, 8, 1000])
@pytest.mark.parametrize("places", [(0, 20, 40), (0, 1, 2), (5, 25, 119), (19, 20, 21)])
def test_texts_that_can_never_be_read_starve_no_other(run: Run, places: Any, most: int) -> None:
    texts = run.texts(123)
    behave = _stubborn(*places)(run, texts)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    healthy = _of(texts) - _of([order[n] for n in places])
    before = (0, 0)
    for _ in range(200):
        if run.replies.exists() and healthy <= run.said().keys():
            break
        assert run(Model(behave), max_calls=most) != mod.DONE
        now = (len(run.said()), sum(mod.read_replies(run.replies).tried.values()))
        assert now[0] >= before[0] and now[1] > before[1]
        before = now
    assert run.said().keys() == healthy


def test_a_text_never_tried_is_asked_before_one_that_was(run: Run) -> None:
    texts = run.texts(120)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    assert run(Model(lambda n, t: "not json")) == mod.FAILED
    model = Model()
    assert run(model) == mod.DONE
    # Those tried go in halves, each group in the one order.
    assert model.asked == [order[60:80], order[80:100], order[100:], *[order[n : n + 10] for n in range(0, 60, 10)]]


def test_a_text_that_stays_unread_by_itself_is_said_with_how_to_finish(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(22)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    said = []
    for _ in range(7):
        assert run(Model(lambda n, t: "not json" if {order[0], order[21]} & set(t) else _every(t))) == mod.UNREAD
        said.append(capsys.readouterr().out)
    how = "2 texts were asked by themselves and are unread still"
    # Batches of 20, 10, 5, 2 and 1 of the first; the fifth run is the first that asks it by itself.
    assert ["by themselves" in out for out in said] == [False] * 4 + [True] * 3 and how in said[4]
    assert "pass --allow-unread 2" in said[-1] and "--allow-queued" in said[-1] and "zzfood" not in said[-1]
    run(Model(), live=False)
    assert how in capsys.readouterr().out
    assert run(Model()) == mod.DONE and "by themselves" not in capsys.readouterr().out


def test_a_text_read_after_it_was_by_itself_and_one_of_no_line_now_are_not_said(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(2)
    for _ in range(5):
        run(Model(lambda n, t: "not json"))
    assert "2 texts were asked by themselves" in capsys.readouterr().out
    run.texts(1)
    run(Model(), live=False)
    assert "1 texts were asked by themselves" in capsys.readouterr().out


def test_how_to_finish_is_said_where_the_run_stops_for_failures_too(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(3)
    for code in [mod.UNREAD] * 4 + [mod.FAILED]:
        assert run(Model(lambda n, t: "not json")) == code
    assert "3 texts were asked by themselves" in capsys.readouterr().out


def test_a_text_is_asked_in_smaller_batches_each_time_it_is_left_unread(run: Run) -> None:
    run.texts(20)
    sizes = []
    for _ in range(6):
        model = Model(lambda n, t: "not json")
        run(model)
        sizes.append(max(map(len, model.asked)))
    assert sizes == [20, 10, 5, 5, 2, 2]  # a run stops at its third batch, so two take one more


def test_the_sizes_of_the_batches_of_texts_tried_before() -> None:
    assert [mod.batch_size(n) for n in (0, 1, 2, 3, 4, 5, 60)] == [20, 10, 5, 2, 1, 1, 1]


@pytest.mark.parametrize(
    "error", [TypeError("x"), ValueError("x"), KeyboardInterrupt(), genai_errors.APIError(400, {"error": {}})]
)
def test_a_batch_whose_call_was_made_is_in_the_file_as_tried_however_it_ends(run: Run, error: BaseException) -> None:
    texts = run.texts(20)
    try:
        run(Model(lambda n, t: error))
    except (TypeError, KeyboardInterrupt):
        pass
    assert mod.read_replies(run.replies).tried.keys() == _of(texts)


@pytest.mark.parametrize("after", [0, 1])
@pytest.mark.parametrize("kind", ["day", "minute", "cancel"])
def test_a_batch_the_quota_or_a_cancel_stops_was_not_tried(run: Run, kind: str, after: int) -> None:
    texts = run.texts(40)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    error = {"day": PER_DAY, "minute": PER_MINUTE, "cancel": JobCancelledError("x")}[kind]
    assert run(Model(lambda n, t: error if n > after else _every(t))) == mod.QUOTA
    assert mod.read_replies(run.replies).tried.keys() == _of(order[: 20 * after])


def test_a_batch_whose_retries_spend_the_budget_was_tried(run: Run) -> None:
    texts = run.texts(20)
    assert run(Model(lambda n, t: genai_errors.APIError(503, {"error": {}})), max_calls=2) == mod.STOPPED
    assert mod.read_replies(run.replies).tried.keys() == _of(texts)


def test_the_calls_to_come_are_counted_by_the_batches_they_are(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(45)
    run(Model(lambda n, t: "not json"), max_calls=3)
    capsys.readouterr()
    run(Model(), live=False)
    assert "45 texts to ask of 45: 4 calls" in capsys.readouterr().out  # 20, 5 and two of 10


def test_a_later_batch_that_is_unread_or_fails_keeps_nothing(run: Run) -> None:
    run.texts(60)
    replies = iter([[], [], "x", "x", ValueError("x")])
    assert run(Model(lambda n, t: next(replies))) == mod.FAILED
    assert run.said() == {}


def test_texts_given_up_are_dropped_where_the_run_stops_for_failures(run: Run) -> None:
    texts = run.texts(100)
    order = mod.ask_order({mod.text_key(t): t for t in texts})
    # The first batch is answered but for one text, and nothing after it is.
    assert run(Model(lambda n, t: _every(t[1:]) if n == 1 else [])) == mod.FAILED
    assert run.said().keys() == _of(order[1:20])


@pytest.mark.parametrize("day", [True, False])
def test_texts_given_up_are_dropped_where_the_run_stops_for_the_quota(run: Run, day: bool) -> None:
    run.texts(40)
    error = PER_DAY if day else PER_MINUTE
    assert run(Model(lambda n, t: _every(t[1:]) if n == 1 else [] if n == 2 else error)) == mod.QUOTA
    assert len(run.said()) == 19


@pytest.mark.parametrize("stop", ["end", "brake", "budget", "retries"])
@pytest.mark.parametrize("well", [True, False])
def test_at_a_clean_end_a_text_given_up_is_kept_where_its_batch_had_an_answer(
    run: Run, stop: str, well: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(20 if stop == "end" else 40)
    order = mod.ask_order({mod.text_key(t): t for t in texts})

    def behave(n: int, asked: List[str]) -> Any:
        if stop == "brake":
            run.base.paused = True
        if n > 2:
            return BUSY
        return _every(asked[1:]) if well and n == 1 else []

    code = run(Model(behave), max_calls={"budget": 3, "retries": 4}.get(stop, 99))
    assert code == (mod.STOPPED if stop != "end" else mod.DONE if well else mod.UNREAD)
    assert run.said().keys() == (_of(order[:20]) if well else set())
    out = capsys.readouterr().out
    assert ("given up: 1" if well else "unread: 20") in out and f"unread: {0 if well else 20}" in out


def test_a_run_that_ends_with_texts_unread_says_so_by_its_code(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(40)
    assert run(Model(lambda n, t: _every(t) if n == 1 else "x")) == mod.UNREAD
    assert "20 texts" in capsys.readouterr().out.splitlines()[-1]


NO_FOOD: List[Any] = [{"measure_food": None}, {"measure_food": ""}, {"measure_food": "  "}, {"measure_food": 5}]


@pytest.mark.parametrize("over", NO_FOOD)
def test_an_answer_with_no_food_is_counted(run: Run, over: Any, capsys: pytest.CaptureFixture[str]) -> None:
    texts = run.texts(3)
    assert run(Model(lambda n, t: [_row(x, **(over if x == texts[1] else {})) for x in t])) == mod.DONE
    out = capsys.readouterr().out
    assert "answered: 3" in out and "with no food: 1" in out and len(run.said()) == 3


@pytest.mark.parametrize("over", NO_FOOD)
def test_batches_whose_answers_name_no_food_are_failures(run: Run, over: Any) -> None:
    run.texts(200)
    for _ in range(2):
        model = Model(lambda n, t: [_row(x, **over) for x in t])
        assert run(model) == mod.FAILED and len(model.asked) == 3
        assert run.said() == {}


def test_answers_with_no_food_are_kept_once_a_later_batch_names_one(run: Run) -> None:
    texts = run.texts(40)
    assert run(Model(lambda n, t: [_row(x, measure_food="" if n == 1 else "x") for x in t])) == mod.DONE
    assert run.said().keys() == _of(texts) and {r["outcome"] for r in run.said().values()} == {"answered"}


# ---------------------------------------------------------------------------
# The brakes
# ---------------------------------------------------------------------------


def _due(n: int = 1, claimed: Any = None, **over: Any) -> Dict[str, Any]:
    return {"id": ID % n, "body_rev": 3, "derived_rev": 3, "facts_claimed_at": claimed, **over}


def _set(base: Base, name: str) -> None:
    setattr(base, name, {"paused": True, "due": [_due(n) for n in range(3)], "jobs": 2}[name])


BRAKES = [("paused", "paused"), ("due", "3 recipes"), ("jobs", "2 import")]


@pytest.mark.parametrize(("brake", "why"), BRAKES)
def test_a_brake_stops_the_run_before_its_first_batch(
    run: Run, brake: str, why: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _set(run.base, brake)
    model = Model()
    assert run(model) == mod.STOPPED
    assert model.asked == []
    out = capsys.readouterr().out
    assert why in out and "asked: 0" in out


@pytest.mark.parametrize(("brake", "why"), BRAKES)
@pytest.mark.parametrize("during", [1, 2])
def test_a_brake_put_on_during_a_batch_stops_the_run_at_its_end(
    run: Run, brake: str, why: str, during: int, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(100)

    def behave(n: int, texts: List[str]) -> Any:
        if n == during:
            _set(run.base, brake)
        return [] if n == 1 else _every(texts)  # the first batch is asked again

    model = Model(behave)
    assert run(model) == mod.STOPPED
    assert len(model.asked) == 2 and len(run.said()) == 20
    out = capsys.readouterr().out
    assert why in out and "asked: 20" in out


def test_the_brakes_are_read_before_each_batch(run: Run) -> None:
    run.texts(60)
    run(Model())
    assert [q[0] for q in run.base.read] == ["ai_settings", "recipes", "ingestion_jobs"] * 3


def test_the_brakes_read_and_never_write(run: Run) -> None:
    run(Model())
    paused, queue, jobs = run.base.read
    assert paused == ["ai_settings", ("select", "paused"), ("eq", "id", True), ("limit", 1)]
    assert queue == ["recipes", ("select", "id,body_rev,derived_rev,facts_claimed_at"), ("eq", "facts_due", True),
                     ("order", "id"), ("limit", mod.PAGE)]
    assert jobs == ["ingestion_jobs", ("select", "id", ("count", "exact")), ("eq", "kind", "ingest"),
                    ("in_", "status", ["pending", "running"]), ("limit", 1)]


@pytest.mark.parametrize("settings", [[], None, [{}], [{"paused": None}], [{"paused": "false"}], [{"paused": 0}], [5],
                                      [{"paused": False}, {"paused": False}], {"paused": False}, 5],
                         ids=str)
def test_a_pause_setting_that_is_missing_or_odd_is_a_brake_that_is_on(
    run: Run, settings: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    run.base.settings = () if settings is None else settings
    model = Model()
    assert run(model) == mod.STOPPED
    assert model.asked == [] and run.calls() == [] and "ai_settings" in capsys.readouterr().out


READ_FAILS = [httpx.ConnectError("x"), OSError("x"), ValueError("x"), TypeError("x"), KeyError("x")]


@pytest.mark.parametrize("table", ["ai_settings", "recipes", "ingestion_jobs"])
@pytest.mark.parametrize("error", READ_FAILS)
def test_a_brake_that_cannot_be_read_is_on(
    run: Run, table: str, error: Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    run.base.error = (table, error)
    model = Model()
    assert run(model) == mod.STOPPED
    assert model.asked == [] and "asked: 0" in capsys.readouterr().out


def test_a_refused_query_is_a_brake_that_is_on(run: Run) -> None:
    from supabase import PostgrestAPIError

    run.base.error = ("recipes", PostgrestAPIError({"message": "zz", "code": "42501"}))
    model = Model()
    assert run(model) == mod.STOPPED and model.asked == []


@pytest.mark.parametrize("count", [None, "0", False, -1])
def test_a_count_that_is_none_is_a_brake_that_is_on(run: Run, count: Any) -> None:
    run.base.jobs = count
    model = Model()
    assert run(model) == mod.STOPPED and model.asked == []


SECOND = datetime.timedelta(seconds=1)


@pytest.mark.parametrize(
    ("over", "which"),
    [
        ({}, "waiting"), ({"claimed": AT}, "waiting"),
        ({"claimed": (NOON - SECOND).isoformat()}, "waiting"),  # a worker has it now
        ({"claimed": (NOON - 24 * HOUR).isoformat()}, "waiting"),
        ({"claimed": "2026-12-01T11:59:59.5+00:00"}, "waiting"), ({"claimed": "2026-12-01T12:30:00+01:00"}, "waiting"),
        ({"claimed": (NOON + 30 * SECOND).isoformat()}, "waiting"),  # the same, by a clock ahead of this one
        ({"claimed": (NOON + 600 * SECOND).isoformat()}, "waiting"),
        ({"claimed": (NOON + 601 * SECOND).isoformat()}, "held"),
        ({"claimed": "2026-12-01T12:10:00.5+00:00"}, "held"),
        ({"claimed": (NOON + 24 * HOUR - 300 * SECOND).isoformat()}, "held"),  # its ask failed
        ({"claimed": "2026-12-01T11:30:00-01:00"}, "held"),
        ({"derived_rev": 2}, "stale"), ({"derived_rev": 4}, "stale"),
        ({"derived_rev": 2, "claimed": (NOON + HOUR).isoformat()}, "stale"),
    ],
)
def test_only_a_row_a_worker_can_claim_is_a_brake(
    run: Run, over: Any, which: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run.base.due = [_due(**over)]
    model = Model()
    assert run(model) == (mod.STOPPED if which == "waiting" else mod.DONE)
    out = capsys.readouterr().out
    assert ("1 recipes wait in the facts queue" in out) is (which == "waiting") is (model.asked == [])
    counts = {"waiting": "0 (0 held, 0 stale)", "held": "1 (1 held, 0 stale)", "stale": "1 (0 held, 1 stale)"}
    assert f"recipes due that no worker can claim now: {counts[which]}\n" in out


def test_every_page_of_the_queue_is_read(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    later = (NOON + HOUR).isoformat()
    run.base.due = [_due(n, later if n < 4 else None, derived_rev=2 if n == 2 else 3) for n in range(1, 8)]
    assert run(Model()) == mod.STOPPED
    out = capsys.readouterr().out
    assert "4 recipes wait in the facts queue" in out and "can claim now: 3 (2 held, 1 stale)" in out


def test_the_time_a_claim_is_held_to_is_compared_with_is_read_at_each_reading(run: Run) -> None:
    run.texts(60)
    run.base.due = [_due(claimed=(NOON + HOUR).isoformat())]

    def behave(n: int, texts: List[str]) -> Any:
        run.now += 2 * HOUR if n == 2 else 0 * HOUR
        return _every(texts)

    model = Model(behave)
    assert run(model) == mod.STOPPED and len(model.asked) == 2


def test_a_queue_that_was_not_read_is_not_counted(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.base.paused = True
    run(Model())
    assert "no worker can claim" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "due",
    [None, {}, 5, (), [5], [None], [{}], [_due(body_rev="3")], [_due(derived_rev=None)], [_due(body_rev=True)],
     [_due(claimed=5)], [_due(claimed="x")], [_due(claimed="")], [_due(claimed="2026-12-01T12:00:00")],
     [_due(claimed="infinity")], [_due(claimed=False)], [{k: v for k, v in _due().items() if k != "facts_claimed_at"}]],
    ids=str,
)
def test_a_queue_not_as_it_should_be_is_a_brake_that_is_on(
    run: Run, due: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    held = due if isinstance(due, list) else []
    run.base.due = [{"id": ID % 1, **row} if isinstance(row, dict) else row for row in held] or due
    model = Model()
    assert run(model) == mod.STOPPED and model.asked == []
    assert "a brake could not be read" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# Whose database, and whose key
# ---------------------------------------------------------------------------


def test_the_keys_are_the_env_files_and_only_the_project_is_printed(
    run: Run, capsys: pytest.CaptureFixture[str]
) -> None:
    run(Model())
    assert run.connected == [(URL, KEY_OF_DB)] and run.built == 1
    said = capsys.readouterr()
    assert "zzref" in said.out and "example" not in said.out
    for key in (KEY_OF_DB, KEY_OF_AI, "zzprocess"):
        assert key not in said.out + said.err


def test_live_needs_an_env_file(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    argv = run.argv()
    at = argv.index("--env-file")
    with pytest.raises(SystemExit):
        mod.main(argv[:at])
    assert "--env-file" in capsys.readouterr().err and run.connected == [] and not run.replies.exists()


@pytest.mark.parametrize("name", ["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY", "GOOGLE_API_KEY"])
@pytest.mark.parametrize("instead", [None, "", "' '", "${GEMINI_API_KEY}"])
def test_a_key_the_env_file_lacks_is_not_taken_from_anywhere_else(
    run: Run, name: str, instead: Optional[str], capsys: pytest.CaptureFixture[str]
) -> None:
    lines = [line for line in run.env.read_text("ascii").splitlines() if not line.startswith(name)]
    run.env.write_text("\n".join([*lines, *([] if instead is None else [f"{name}={instead}"])]) + "\n", "ascii")
    model = Model()
    if instead == "${GEMINI_API_KEY}":  # taken as it is written, never from the environment
        if name == "SUPABASE_SERVICE_ROLE_KEY":
            run(model)
            assert run.connected == [(URL, instead)]
        return
    with pytest.raises(SystemExit) as caught:
        run(model)
    assert caught.value.code == 2 and name in capsys.readouterr().err
    assert run.connected == [] and model.asked == [] and not run.replies.exists()


@pytest.mark.parametrize("url", ["zzref", "https://", "file"])
def test_a_url_with_no_host_is_refused(run: Run, url: str) -> None:
    run.env.write_text(run.env.read_text("ascii").replace(URL, url), "ascii")
    with pytest.raises(SystemExit):
        run(Model())
    assert run.connected == []


def test_an_env_file_that_is_not_there_is_refused(run: Run) -> None:
    run.env.unlink()
    with pytest.raises(SystemExit):
        run(Model())
    assert run.connected == []


def test_the_model_client_is_built_of_the_key_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GOOGLE_CLOUD_PROJECT"):
        monkeypatch.setenv(name, "zzprocess")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    api = mod._gemini_client("zzmine")._api_client
    assert api.api_key == "zzmine" and not api.vertexai


def test_another_database_than_the_snapshots_is_refused(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.base.ids = {ID % 9}
    model = Model()
    with pytest.raises(SystemExit) as caught:
        run(model)
    assert caught.value.code == 2 and "snapshot" in capsys.readouterr().err
    assert (model.asked, run.built, run.replies.exists()) == ([], 0, False)


def test_a_database_that_holds_one_of_the_snapshots_recipes_is_its_own(run: Run) -> None:
    good = {"body_rev": 1, "derived_rev": 1, "facts_due": False, **SNAP}
    run.records([{"id": ID % n, "text": json.dumps([_line(f"{n} cups rye")]), **good} for n in range(1, 200)])
    run.base.ids = {ID % 3}
    model = Model()
    assert run(model) == mod.DONE
    ((table, select, in_, limit),) = run.base.looked
    assert (table, select, limit) == ("recipes", ("select", "id"), ("limit", 1))
    assert in_[:2] == ("in_", "id") and len(in_[2]) == mod.PROBE <= 100


@pytest.mark.parametrize("error", [httpx.ConnectError("x"), OSError("x"), ValueError("x")])
def test_a_database_that_cannot_be_asked_whose_it_is_is_refused(run: Run, error: Exception) -> None:
    run.base.error = ("ids", error)
    model = Model()
    with pytest.raises(SystemExit) as caught:
        run(model)
    assert caught.value.code == 2 and model.asked == [] and run.built == 0


def test_a_model_that_was_not_scored_is_refused(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    scored = json.loads((mod.SCORES).read_text("utf-8"))["model"]
    assert scored == gemini.GEMINI_MODEL
    monkeypatch.setattr(gemini, "GEMINI_MODEL", "zzother")
    for live in (True, False):
        with pytest.raises(SystemExit) as caught:
            run(Model(), live=live)
        assert caught.value.code == 2
    assert run.connected == [] and not run.replies.exists()


# ---------------------------------------------------------------------------
# One run at a time
# ---------------------------------------------------------------------------


def test_a_second_run_during_the_firsts_call_is_refused(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(40)
    second = Model()
    codes: List[Any] = []

    def behave(n: int, texts: List[str]) -> Any:
        if n == 1:
            with pytest.raises(SystemExit) as caught:
                run(second)
            codes.append(caught.value.code)
            assert run(Model(), live=False) == mod.DONE  # only reads
        return _every(texts)

    assert run(Model(behave)) == mod.DONE
    assert codes == [2] and second.asked == [] and run.calls() == [1, 2]
    assert "another run" in capsys.readouterr().err


def test_the_lock_is_let_go_however_a_run_ends(run: Run) -> None:
    run.texts(20)
    with pytest.raises(TypeError):
        run(Model(lambda n, t: TypeError("x")))
    run.base.ids = set()
    with pytest.raises(SystemExit):
        run(Model())
    run.base.ids = None
    assert run(Model()) == mod.DONE
    assert run(Model()) == mod.DONE


DRIVER = """
    import json, sys, time
    from pathlib import Path
    from types import SimpleNamespace
    folder = Path(sys.argv[1])
    sys.path.insert(0, sys.argv[2])
    from scripts import backfill_measure_facts as mod

    class Query:
        def __init__(self, table): self.table, self.ids = table, None
        def __getattr__(self, name):
            def add(*args, **kwargs):
                if name == "in_" and args[0] == "id": self.ids = args[1]
                return self
            return add
        def execute(self):
            if self.ids: return SimpleNamespace(data=[{"id": self.ids[0]}], count=None)
            return SimpleNamespace(data=[] if self.table == "recipes" else [{"paused": False}], count=0)

    def generate_content(**kwargs):
        (folder / "calling").write_text("x")
        while not (folder / "go").exists(): time.sleep(0.02)
        row = {"fallback_string": "1 cup zzfood0", "measure_food": "zzfood0"}
        return SimpleNamespace(text=json.dumps({"structured_ingredients": [row]}), usage_metadata=None, candidates=[])

    mod._database = lambda url, key: SimpleNamespace(table=Query)
    mod._gemini_client = lambda key: SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    sys.exit(mod.main(sys.argv[3:]))
"""


def _start(run: Run) -> "subprocess.Popen[bytes]":
    driver = run.folder / "driver.py"
    driver.write_text(textwrap.dedent(DRIVER), "utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("GOOGLE_API_KEY", "GEMINI_API_KEY", "GEMINI_MODEL")}
    root = str(Path(mod.__file__).resolve().parents[1])
    started = subprocess.Popen([sys.executable, str(driver), str(run.folder), root, *run.argv()], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    until = time.monotonic() + 60
    while not (run.folder / "calling").exists():
        assert started.poll() is None and time.monotonic() < until, started.communicate()[0]
        time.sleep(0.02)
    return started


def test_a_run_in_another_process_holds_the_file(run: Run) -> None:
    started = _start(run)
    try:
        model = Model()
        with pytest.raises(SystemExit) as caught:
            run(model)
        assert caught.value.code == 2 and model.asked == []
    finally:
        (run.folder / "go").write_text("x")
    out, _ = started.communicate(timeout=60)
    assert started.returncode == mod.DONE, out
    assert len(run.said()) == 1 and run.calls() == [1]


def test_a_run_that_was_killed_holds_nothing_and_its_call_is_counted(run: Run) -> None:
    started = _start(run)
    started.kill()
    started.communicate(timeout=60)
    model = Model()
    run.now = datetime.datetime.now(datetime.timezone.utc)
    assert run(model, ceiling=2) == mod.STOPPED and model.asked == []
    assert run(model, ceiling=3) == mod.DONE and run.calls() == [1, 2]


# ---------------------------------------------------------------------------
# A call that fails
# ---------------------------------------------------------------------------

PER_MINUTE = genai_errors.ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "x"}})
PER_DAY = genai_errors.ClientError(429, {"error": {
    "code": 429, "status": "RESOURCE_EXHAUSTED", "message": "x", "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel"}]}]}})


@pytest.mark.parametrize("second", [False, True])
@pytest.mark.parametrize(
    "error", [PER_DAY, PER_MINUTE, DailyQuotaExhaustedError(60), JobCancelledError("x")],
    ids=["per day", "per minute", "quota", "cancel"],
)
def test_a_quota_or_a_cancel_stops_the_run_and_leaves_the_file_whole(
    run: Run, error: Exception, second: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(100)

    def behave(n: int, asked: List[str]) -> Any:
        if n == 1:
            return _every(asked)
        return _every(asked[:5]) if second and n == 2 else error

    model = Model(behave)
    assert run(model) == mod.QUOTA != 0
    assert len(run.said()) == 20 and len(model.asked) == len(run.calls())
    assert "answered: 20" in capsys.readouterr().out
    again = Model()
    assert run(again) == mod.DONE
    assert run.said().keys() == _of(texts) and len(_flat(again)) == 80


FAILS = [ValueError("odd"), httpx.ReadTimeout("slow"), OSError("gone"), AIServiceTimeoutError("slow"),
         genai_errors.ClientError(400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "x"}}), BUSY]


@pytest.mark.parametrize("error", FAILS, ids=lambda e: type(e).__name__)
def test_a_batch_that_fails_is_unread_and_the_run_goes_on(
    run: Run, error: Exception, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gemini, "MAX_RETRIES", 0)
    real = gemini._call_with_retry
    monkeypatch.setattr(gemini, "_call_with_retry", lambda *a, **k: real(*a, **k, max_retries=0))
    run.texts(80)
    model = Model(lambda n, texts: error if n in (1, 2) else _every(texts))
    assert run(model) == mod.UNREAD
    assert len(model.asked) == 4 and len(run.said()) == 40
    out = capsys.readouterr().out
    assert "unread: 40" in out and f"{type(error).__name__}: 2" in out


def test_three_batches_failing_in_a_row_stop_the_run(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(200)
    model = Model(lambda n, texts: _every(texts) if n in (1, 4) else ValueError("zzodd"))
    assert run(model) == mod.FAILED != 0
    assert len(model.asked) == 7 and len(run.said()) == 40
    out = capsys.readouterr().out
    assert "3 batches in a row" in out and "zzodd" not in out


@pytest.mark.parametrize("reply", ["not json", []])
def test_three_batches_with_no_answer_in_a_row_stop_the_run(run: Run, reply: Any) -> None:
    run.texts(200)
    model = Model(lambda n, texts: reply)
    assert run(model) == mod.FAILED
    assert len(model.asked) == 6


def test_a_batch_with_one_answer_is_no_failure(run: Run) -> None:
    run.texts(100)
    model = Model(lambda n, texts: [_row(texts[0])] if len(texts) == 20 else [])
    assert run(model) == mod.UNREAD and len(model.asked) == 10


@pytest.mark.parametrize("error", [KeyError("x"), TypeError("x"), KeyboardInterrupt()])
def test_a_defect_or_an_interrupt_stops_the_run_with_the_file_whole_and_the_counts_said(
    run: Run, error: BaseException, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(60)
    with pytest.raises(type(error)):
        run(Model(lambda n, texts: _every(texts) if n == 1 else error))
    assert len(run.said()) == 20 and "answered: 20" in capsys.readouterr().out
    assert mod.read_replies(run.replies).calls == 2


def test_a_file_that_cannot_be_written_stops_the_run_before_the_call(
    run: Run, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run.texts(60)

    def full(_fd: int) -> None:
        raise OSError("disk full")

    model = Model()
    run(model, max_calls=2)
    monkeypatch.setattr(mod.os, "fsync", full)
    with pytest.raises(mod.RepliesError, match="cannot be written"):
        run(model)
    assert len(model.asked) == 1


@pytest.mark.parametrize("at", [1, 2])
def test_a_write_that_really_fails_stops_the_run_and_the_counts_are_said(
    run: Run, at: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(60)
    journals: List[Any] = []

    class Seen(mod.Journal):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            journals.append(self)

    def behave(n: int, asked: List[str]) -> Any:
        if n == at:  # the file's own handle is made one that cannot be written
            read_only = os.open(run.replies, os.O_RDONLY)
            os.dup2(read_only, journals[0]._out.fileno())
            os.close(read_only)
        return _every(asked)

    monkeypatch.setattr(mod, "Journal", Seen)
    model = Model(behave)
    with pytest.raises(mod.RepliesError, match="cannot be written"):
        run(model)
    out = capsys.readouterr().out
    assert len(model.asked) == at and f"calls: {at} " in out and f"answered: {20 * (at - 1)}" in out
    again = Model()
    assert run(again) == mod.DONE and run.said().keys() == _of(texts)


def test_another_run_on_the_same_file_stops_this_one(run: Run) -> None:
    run.texts(60)

    def behave(n: int, texts: List[str]) -> Any:
        if n == 2:
            with run.replies.open("ab") as out:
                out.write(b'{"call": 3, "at": "2026-12-01T12:00:00+00:00"}\n')
        return _every(texts)

    model = Model(behave)
    with pytest.raises(mod.RepliesError):
        run(model)
    assert len(model.asked) == 2


def test_a_line_written_since_the_file_was_read_is_not_cut_off(run: Run) -> None:
    run(Model())
    held = mod.read_replies(run.replies)
    with run.replies.open("ab") as out:
        out.write(b'{"call": 2, "at": "2026-12-01T12:00:00+00:00"}\n')
    data = run.replies.read_bytes()
    with pytest.raises(mod.RepliesError):
        mod.Journal(run.replies, held)
    assert run.replies.read_bytes() == data


# ---------------------------------------------------------------------------
# The file, read again
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cut", [1, 2, 30])
def test_a_file_cut_mid_line_is_read_to_its_last_whole_line(
    run: Run, cut: int, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(40)
    run(Model())
    data = run.replies.read_bytes()
    run.replies.write_bytes(data[:-cut])
    whole = data[: data[:-1].rfind(b"\n") + 1]
    capsys.readouterr()
    assert run(Model(), live=False) == mod.DONE
    assert run.replies.read_bytes() == data[:-cut]  # nothing is written without --live
    assert "1 cut line" in capsys.readouterr().out
    model = Model()
    assert run(model) == mod.DONE
    assert run.replies.read_bytes().startswith(whole) and "1 cut line" in capsys.readouterr().out
    assert len(_flat(model)) == 1 and run.said().keys() == _of(texts)
    assert len(mod.read_replies(run.replies).said) == 40


def test_a_file_that_is_whole_says_nothing_of_a_cut(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run(Model())
    run(Model())
    assert "cut line" not in capsys.readouterr().out


KEY = "a" * 64
TEXT: Dict[str, Any] = {"key": KEY, "outcome": "answered", "answer": {"food": "x"}, "unit": None, "amount": None,
                        "state": None, "call": 1, "day": DAY}
CALL = {"call": 1, "at": AT}
TOKENS = {"call": 1, "prompt_tokens": 5, "output_tokens": None, "thought_tokens": 0}
BAD: List[Any] = [
    b"", b"zzsecret", b"[]", b"5", b"null", b'"x"', b"{}", b"\xff", b'{"call": 1',
    b'{"call": NaN, "at": "2026-12-01T12:00:00+00:00"}',
    b"[" * 100_000,
    {"call": 2, "at": AT}, {"call": 0, "at": AT}, {"call": True, "at": AT}, {"call": "1", "at": AT},
    {"call": 1, "at": "2026-12-01"}, {"call": 1, "at": "2026-12-01T12:00:00"}, {"call": 1, "at": AT.replace("T", " ")},
    {"call": 1, "at": "2026-12-01T12:00:00+01:00"}, {"call": 1, "at": 5}, {"call": 1}, {**CALL, "x": 1},
    {"tried": []}, {"tried": "x"}, {"tried": None}, {"tried": [5]}, {"tried": ["a" * 63]}, {"tried": [KEY, KEY]},
    {"tried": {KEY: 1}}, {"tried": [KEY], "x": 1},
    {**TOKENS, "call": 2}, {**TOKENS, "prompt_tokens": "5"}, {**TOKENS, "prompt_tokens": -1},
    {**TOKENS, "output_tokens": True},
    {**TEXT, "key": "A" * 64}, {**TEXT, "key": "a" * 63}, {**TEXT, "key": "a" * 65},
    {**TEXT, "key": 5}, {**TEXT, "outcome": "unread"},
    {**TEXT, "answer": {}}, {**TEXT, "answer": None}, {**TEXT, "answer": []}, {**TEXT, "unit": 5},
    {**TEXT, "amount": "1"}, {**TEXT, "amount": True}, {**TEXT, "state": 5}, {**TEXT, "call": 2}, {**TEXT, "call": 0},
    {**TEXT, "call": True}, {**TEXT, "call": 1.0},
    {**TEXT, "answer": [1]}, {**TEXT, "answer": "x"}, {**TEXT, "answer": {"g_per_ml": float("nan")}},
    {**TEXT, "day": "20261201"}, {**TEXT, "day": 5}, {**TEXT, "day": "x"},
    {**TEXT, "x": 1}, {**TEXT, "outcome": "given_up"},
    {**TEXT, "outcome": "given_up", "answer": {}, "unit": "cup"},
    {**TEXT, "outcome": "given_up", "answer": {}, "state": "solid"},
]


@pytest.mark.parametrize("bad", BAD, ids=lambda b: str(b)[:40] if len(str(b)) < 10_000 else "deep")
def test_a_whole_line_that_is_malformed_is_refused_by_its_number(
    run: Run, bad: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    run(Model(lambda n, texts: []))
    stamp = run.replies.read_bytes().split(b"\n")[0]
    good = [CALL, TOKENS] if not (isinstance(bad, dict) and "key" not in bad and "prompt_tokens" not in bad) else []
    malformed = bad if isinstance(bad, bytes) else json.dumps(bad).encode()
    lines = [stamp, *(json.dumps(r).encode() for r in good), malformed]
    data = b"\n".join(lines) + b"\n" + json.dumps(TEXT).encode() + b"\n"
    run.replies.write_bytes(data)
    model = Model()
    capsys.readouterr()
    with pytest.raises(SystemExit):
        run(model)
    said = capsys.readouterr().err
    assert f"line {len(lines)} " in said and "zzsecret" not in said
    assert model.asked == [] and run.replies.read_bytes() == data


def test_good_lines_are_read(run: Run) -> None:
    run(Model(lambda n, texts: []))
    stamp = run.replies.read_bytes().split(b"\n")[0]
    more = [{"tried": [KEY]}, CALL, TOKENS, {"tried": [KEY, "b" * 64]}, TEXT]
    more += [{**TEXT, "key": "b" * 64, "outcome": "given_up", "answer": {}}]
    run.replies.write_bytes(b"".join(x + b"\n" for x in [stamp, *(json.dumps(r).encode() for r in more)]))
    held = mod.read_replies(run.replies)
    assert held.said == {KEY: Reply({"food": "x"}, None, None), "b" * 64: {}}
    assert held.tried == {KEY: 2, "b" * 64: 1}
    assert (held.calls, held.made_at, held.tokens["prompt_tokens"]) == (1, [NOON], 5)


def test_a_text_recorded_twice_is_refused(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run(Model())
    lines = run.replies.read_bytes().splitlines(keepends=True)
    run.replies.write_bytes(b"".join([*lines, lines[-1]]))
    with pytest.raises(SystemExit):
        run(Model())
    assert f"line {len(lines) + 1} " in capsys.readouterr().err


@pytest.mark.parametrize("name", ["model", "rules", "truth", "batch", "packing"])
def test_a_file_of_another_stamp_is_refused_with_both_shown(
    run: Run, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run(Model())
    lines = run.replies.read_bytes().splitlines(keepends=True)
    other = {**json.loads(lines[0]), name: "another"}
    data = b"".join([json.dumps(other).encode() + b"\n", *lines[1:]])
    run.replies.write_bytes(data)
    run.texts(5)
    model = Model()
    for live in (True, False):
        capsys.readouterr()
        with pytest.raises(SystemExit):
            run(model, live=live)
        said = " ".join(capsys.readouterr().err.split())
        assert "another" in said and str(measure_benchmark.stamp("refine")[name]) in said
    assert model.asked == [] and run.replies.read_bytes() == data


def test_a_run_of_another_model_is_refused(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    run(Model())
    run.texts(5)
    monkeypatch.setattr(measure_benchmark, "GEMINI_MODEL", "another")
    with pytest.raises(SystemExit):
        run(Model())


def test_a_stamp_with_a_field_more_or_fewer_is_refused(run: Run) -> None:
    run(Model())
    lines = run.replies.read_bytes().splitlines(keepends=True)
    stamp = json.loads(lines[0])
    for other in ({**stamp, "x": 1}, {k: v for k, v in stamp.items() if k != "truth"}):
        run.replies.write_bytes(b"".join([json.dumps(other).encode() + b"\n", *lines[1:]]))
        with pytest.raises(SystemExit):
            run(Model())


def test_a_file_is_resumed_on_another_day(run: Run) -> None:
    run(Model())
    run.now += 8 * 24 * HOUR
    run.texts(2)
    assert run(Model()) == mod.DONE and run.written()[0]["created"] == DAY


@pytest.mark.parametrize("data", [b"", b"a line of somebody else's file", b'{"model": '])
def test_a_file_with_no_whole_first_line_is_refused_and_not_touched(run: Run, data: bytes) -> None:
    run.replies.write_bytes(data)
    model = Model()
    with pytest.raises(SystemExit):
        run(model)
    assert model.asked == [] and run.replies.read_bytes() == data


# ---------------------------------------------------------------------------
# The command
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("which", ["read", "given up", "settled", "none"])
def test_nothing_to_ask_is_said_and_is_the_end(
    run: Run, live: bool, which: str, capsys: pytest.CaptureFixture[str]
) -> None:
    texts = run.texts(2)
    run(Model(lambda n, t: _every(texts[:1] if which == "given up" else texts)))
    if which == "settled":
        run.snapshot(_line(texts[0], measure_food="zzfood0"))
    elif which == "none":
        run.records([])
    built = run.built
    capsys.readouterr()
    run.base.paused = True  # nothing is read, so no brake is either
    assert run(Model(), live=live) == mod.DONE and run.built == built
    out = capsys.readouterr().out
    assert "nothing to ask" in out and "--live" not in out and "calls" not in out


@pytest.mark.parametrize("live", [True, False])
def test_a_folder_or_a_snapshot_that_is_not_there_is_refused(
    run: Run, live: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    made = run.replies
    run.replies = run.folder / "recrods" / "replies.jsonl"
    for why in ("recrods does not exist", "snapshot.jsonl does not exist"):
        with pytest.raises(SystemExit) as caught:
            run(Model(), live=live)
        assert caught.value.code == 2 and why in capsys.readouterr().err
        run.replies = made
        (run.folder / "snapshot.jsonl").unlink(missing_ok=True)
    assert not (run.folder / "recrods").exists() and run.connected == []


def test_without_live_nothing_is_built_called_or_written(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(45)
    model = Model()
    assert run(model, live=False) == mod.DONE
    assert (run.built, model.asked, run.connected, run.replies.exists()) == (0, [], [], False)
    assert [p.name for p in run.folder.iterdir() if "replies" in p.name] == []
    out = capsys.readouterr().out
    assert "45 texts to ask" in out and "3 calls" in out and "--live" in out


@pytest.mark.parametrize("more", [[], ["--max-calls"], ["--max-calls", "0"], ["--max-calls", "-1"],
                                  ["--max-calls", "x"], ["--max", "5"], ["--max-calls", "5", "--daily-ceiling", "0"]])
def test_the_budget_is_required_and_above_nothing(run: Run, more: List[str]) -> None:
    argv = run.argv()
    at = argv.index("--max-calls")
    run._patch.setattr(mod, "_gemini_client", lambda key: pytest.fail("built"))
    with pytest.raises(SystemExit):
        mod.main([*argv[:at], *more, *argv[at + 2 :]])
    assert not run.replies.exists()


def test_replies_are_never_written_inside_a_repository(run: Run) -> None:
    (run.folder / "repo" / ".git").mkdir(parents=True)
    run.replies = run.folder / "repo" / "replies.jsonl"
    model = Model()
    with pytest.raises(SystemExit):
        run(model)
    assert model.asked == [] and not run.replies.exists()


def test_counts_calls_and_tokens_are_printed_and_no_word_of_a_line(
    run: Run, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    run.texts(45)
    run(Model(lambda n, texts: "zzfood not json" if n == 1 else [_row("zzfood"), *_every(texts[2:])]))
    said = capsys.readouterr()
    assert "calls: 6" in said.out and "prompt_tokens: 600" in said.out and "output_tokens: 240" in said.out
    assert "thought_tokens: 12" in said.out
    assert "zzfood" not in said.out + said.err + caplog.text
    run(Model())
    again = capsys.readouterr().out
    assert "calls: 1 (7 in the file" in again and "prompt_tokens: 700" in again


def test_a_reply_with_no_token_counts_is_kept(run: Run) -> None:
    run(Model(tokens=None))
    assert len(run.said()) == 1 and not [r for r in run.written() if "prompt_tokens" in r]


@pytest.mark.parametrize("tokens", [("x", None, 2), (None, None, None), (True, 1.5, -1)])
def test_a_token_count_that_is_no_number_is_null(run: Run, tokens: Any) -> None:
    run(Model(tokens=tokens))
    (held,) = [r for r in run.written() if "prompt_tokens" in r]
    assert held["prompt_tokens"] is None and held["thought_tokens"] == (2 if tokens[2] == 2 else None)
    assert mod.read_replies(run.replies).calls == 1


def test_a_call_takes_a_slot_of_the_limiter(run: Run, monkeypatch: pytest.MonkeyPatch) -> None:
    slots: List[int] = []
    limiter = SimpleNamespace(wait_then_record_start=lambda: slots.append(1))
    monkeypatch.setattr(mod, "GlobalRateLimiter", lambda: limiter)
    run.texts(40)
    run(Model())
    assert len(slots) == 2


@pytest.mark.parametrize("what", ["snapshot", "plan", "ask", "undo"])
def test_no_option_is_taken_by_its_first_letters(
    what: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mod, "_database", lambda *keys: pytest.fail("connected"))
    for option in ("--sna", "--ou", "--env", "--rec", "--rep", "--max", "--dai", "--com", "--li", "--cl", "--sq"):
        with pytest.raises(SystemExit):
            mod.main([what, option, "1"])
        said = capsys.readouterr().err
        assert "ambiguous" not in said and "expected" not in said
    with pytest.raises(SystemExit):
        mod.main([what, "--hel"])
    assert "required" in capsys.readouterr().err  # not the help
    with pytest.raises(SystemExit) as caught:
        mod.main(["--hel"])
    assert caught.value.code == 2


def test_the_exit_codes_are_all_different() -> None:
    assert len({mod.DONE, 1, 2, mod.STOPPED, mod.QUOTA, mod.FAILED, mod.UNREAD}) == 7 and mod.DONE == 0
