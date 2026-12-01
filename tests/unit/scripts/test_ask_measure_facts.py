"""scripts/backfill_measure_facts.py ask — each stored line's words asked once, resumably, behind its brakes.

Every line here is invented. The model, the database and the day are stubs: nothing is called, paid for or read.
"""

from __future__ import annotations

import ast
import json
import re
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
DAY = "2026-12-01"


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
        if name not in ("select", "eq", "in_", "limit"):
            raise AssertionError(f"the brakes only read: {name}")

        def add(*args: Any, **kwargs: Any) -> "Query":
            self._said.append((name, *args, *sorted(kwargs.items())))
            return self

        return add

    def execute(self) -> Any:
        self._base.read.append(self._said)
        if self._base.error is not None and self._said[0] == self._base.error[0]:
            raise self._base.error[1]
        if self._said[0] == "ai_settings":
            return SimpleNamespace(data=[{"paused": self._base.paused}], count=None)
        return SimpleNamespace(data=[], count={"recipes": self._base.queued, "ingestion_jobs": self._base.jobs}[
            self._said[0]])


class Base:
    """The database as the brakes read it."""

    def __init__(self) -> None:
        self.paused, self.queued, self.jobs = False, 0, 0
        self.read: List[List[Any]] = []
        self.error: Any = None

    def table(self, name: str) -> Query:
        return Query(self, name)


class Run:
    """The command, its model and database stubbed, over one snapshot and one replies file."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder, self.replies = tmp_path, tmp_path / "replies.jsonl"
        self.base, self.day, self.built = Base(), DAY, 0
        self._patch = monkeypatch
        monkeypatch.setattr(mod, "_today", lambda: self.day)
        monkeypatch.setattr(mod, "GlobalRateLimiter", lambda: None)
        monkeypatch.setattr(mod, "_client", lambda env: self.base)
        monkeypatch.setattr(gemini, "BACKOFF_BASE_SECS", 0)
        self.snapshot(*map(_line, _texts(1)))

    def snapshot(self, *lines: Dict[str, Any]) -> None:
        self.records([{"id": ID % 1, "text": json.dumps(lines), "body_rev": 1, "derived_rev": 1, "facts_due": False}])

    def records(self, records: Sequence[Dict[str, Any]]) -> None:
        path = self.folder / "snapshot.jsonl"
        path.unlink(missing_ok=True)
        mod.write_lines(records, path)

    def texts(self, count: int) -> List[str]:
        texts = _texts(count)
        self.snapshot(*map(_line, texts))
        return texts

    def argv(self, max_calls: Any = 1000, ceiling: Any = None, live: bool = True) -> List[str]:
        more = ["--live"] if live else []
        if ceiling is not None:
            more += ["--daily-ceiling", str(ceiling)]
        return ["ask", "--snapshot", str(self.folder / "snapshot.jsonl"), "--replies", str(self.replies),
                "--max-calls", str(max_calls), *more]

    def __call__(self, model: Model, **kwargs: Any) -> int:
        def build(env: Any) -> Model:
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
        return [r["call"] for r in self.written() if set(r) == {"call", "day"}]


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
    assert sorted(_flat(model)) == sorted(texts) and [len(b) for b in model.asked] == [15, 15, 15]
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
    changes = mod.plan(mod.load_rows(run.folder / "snapshot.jsonl"), said, {}, mod.CLASSES)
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
    assert len(_flat(first)) == 15 and sorted(_flat(first) + _flat(second)) == sorted(texts)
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
    good = {"body_rev": 1, "derived_rev": 1, "facts_due": False}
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
    assert first.asked == [order[n::3] for n in range(3)]  # neighbours apart
    # Alike at any size: a text more moves no other.
    fewer = mod.ask_order({mod.text_key(t): t for t in texts[:-1]})
    assert fewer == [t for t in order if t != texts[-1]]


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
    run(Model(lambda n, texts: [{"fallback_string": texts[0]}]))
    (held,) = run.said().values()
    assert held["outcome"] == "answered" and (held["unit"], held["amount"], held["state"]) == (None, None, None)
    assert mod.read_replies(run.replies).said[held["key"]] == read_reply({})


def test_hostile_values_of_a_row_are_written_and_read_back(run: Run) -> None:
    row = {"measure_food": "a\x00", "measure_form": "\ud800", "also_each": [], "g_per_ml": 10**400, "g_each": "x",
           "unit": "crème\n ", "amount": 10**300, "state": "\ud800"}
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
    assert run(model) == mod.DONE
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
    assert run(Model(lambda n, asked: [_row(texts[0])] if n == 1 else "not json")) == mod.DONE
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
    run.day = "2026-12-02"
    assert run(model, max_calls=4, ceiling=5) == mod.STOPPED and len(model.asked) == 7


def test_calls_that_gave_nothing_are_in_the_days_count_when_a_run_resumes(run: Run) -> None:
    run.texts(200)
    failed = Model(lambda n, texts: ValueError("odd"))
    assert run(failed, ceiling=4) == mod.FAILED and len(failed.asked) == 3 and run.said() == {}
    model = Model()
    assert run(model, ceiling=4) == mod.STOPPED and model.asked == []


def test_the_day_is_read_at_each_call(run: Run) -> None:
    run.texts(200)

    def behave(n: int, texts: List[str]) -> Any:
        run.day = DAY if n < 3 else "2026-12-02"
        return _every(texts)

    model = Model(behave)
    assert run(model, ceiling=4) == mod.STOPPED
    assert [r["day"] for r in run.written() if set(r) == {"call", "day"}] == [DAY] * 3 + ["2026-12-02"] * 3


def test_the_day_is_utcs() -> None:
    import datetime

    assert mod._today() == datetime.datetime.now(datetime.timezone.utc).date().isoformat()


# ---------------------------------------------------------------------------
# The brakes
# ---------------------------------------------------------------------------


def _set(base: Base, name: str) -> None:
    setattr(base, name, {"paused": True, "queued": 3, "jobs": 2}[name])


BRAKES = [("paused", "paused"), ("queued", "3 recipes"), ("jobs", "2 import")]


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
    assert queue == ["recipes", ("select", "id", ("count", "exact")), ("eq", "facts_due", True), ("limit", 1)]
    assert jobs == ["ingestion_jobs", ("select", "id", ("count", "exact")), ("eq", "kind", "ingest"),
                    ("in_", "status", ["pending", "running"]), ("limit", 1)]


@pytest.mark.parametrize("table", ["ai_settings", "recipes", "ingestion_jobs"])
@pytest.mark.parametrize("error", [httpx.ConnectError("x"), OSError("x")])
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


@pytest.mark.parametrize("name", ["queued", "jobs"])
@pytest.mark.parametrize("count", [None, "0"])
def test_a_count_that_is_none_is_a_brake_that_is_on(run: Run, name: str, count: Any) -> None:
    setattr(run.base, name, count)
    model = Model()
    assert run(model) == mod.STOPPED and model.asked == []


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
    assert run(model) == mod.DONE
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
    assert run(model) == mod.DONE and len(model.asked) == 10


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


def test_another_run_on_the_same_file_stops_this_one(run: Run) -> None:
    run.texts(60)

    def behave(n: int, texts: List[str]) -> Any:
        if n == 2:
            with run.replies.open("ab") as out:
                out.write(b'{"call": 3, "day": "2026-12-01"}\n')
        return _every(texts)

    model = Model(behave)
    with pytest.raises(mod.RepliesError):
        run(model)
    assert len(model.asked) == 2


def test_a_line_written_since_the_file_was_read_is_not_cut_off(run: Run) -> None:
    run(Model())
    held = mod.read_replies(run.replies)
    with run.replies.open("ab") as out:
        out.write(b'{"call": 2, "day": "2026-12-01"}\n')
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
CALL = {"call": 1, "day": DAY}
TOKENS = {"call": 1, "prompt_tokens": 5, "output_tokens": None, "thought_tokens": 0}
BAD: List[Any] = [
    b"", b"zzsecret", b"[]", b"5", b"null", b'"x"', b"{}", b"\xff", b'{"call": 1',
    b'{"call": NaN, "day": "2026-12-01"}',
    b"[" * 100_000,
    {"call": 2, "day": DAY}, {"call": 0, "day": DAY}, {"call": True, "day": DAY}, {"call": "1", "day": DAY},
    {"call": 1, "day": "20261201"}, {"call": 1, "day": 5}, {"call": 1}, {**CALL, "x": 1},
    {**TOKENS, "call": 2}, {**TOKENS, "prompt_tokens": "5"}, {**TOKENS, "prompt_tokens": -1},
    {**TOKENS, "output_tokens": True},
    {**TEXT, "key": "A" * 64}, {**TEXT, "key": "a" * 63}, {**TEXT, "key": "a" * 65},
    {**TEXT, "key": 5}, {**TEXT, "outcome": "unread"},
    {**TEXT, "answer": {}}, {**TEXT, "answer": None}, {**TEXT, "answer": []}, {**TEXT, "unit": 5},
    {**TEXT, "amount": "1"}, {**TEXT, "amount": True}, {**TEXT, "state": 5}, {**TEXT, "call": 2}, {**TEXT, "call": 0},
    {**TEXT, "call": True}, {**TEXT, "call": 1.0},
    {**TEXT, "answer": [1]}, {**TEXT, "answer": "x"}, {**TEXT, "answer": {"g_per_ml": float("nan")}},
    {**TEXT, "day": "x"}, {**TEXT, "x": 1}, {**TEXT, "outcome": "given_up"},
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
    more = [CALL, TOKENS, TEXT, {**TEXT, "key": "b" * 64, "outcome": "given_up", "answer": {}}]
    run.replies.write_bytes(b"".join(x + b"\n" for x in [stamp, *(json.dumps(r).encode() for r in more)]))
    held = mod.read_replies(run.replies)
    assert held.said == {KEY: Reply({"food": "x"}, None, None), "b" * 64: {}}
    assert (held.calls, held.days[DAY], held.tokens["prompt_tokens"]) == (1, 1, 5)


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
    run.day = "2026-12-09"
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


def test_without_live_nothing_is_built_called_or_written(run: Run, capsys: pytest.CaptureFixture[str]) -> None:
    run.texts(45)
    model = Model()
    assert run(model, live=False) == mod.DONE
    assert (run.built, model.asked, run.base.read, run.replies.exists()) == (0, [], [], False)
    out = capsys.readouterr().out
    assert "45 texts to ask" in out and "3 calls" in out and "--live" in out


@pytest.mark.parametrize("more", [[], ["--max-calls"], ["--max-calls", "0"], ["--max-calls", "-1"],
                                  ["--max-calls", "x"], ["--max-calls", "5", "--daily-ceiling", "0"]])
def test_the_budget_is_required_and_above_nothing(run: Run, more: List[str]) -> None:
    argv = run.argv()
    at = argv.index("--max-calls")
    run._patch.setattr(mod, "_gemini_client", lambda env: pytest.fail("built"))
    with pytest.raises(SystemExit):
        mod.main([*argv[:at], *more, "--live"])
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


def test_a_key_is_needed_to_go_live(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit):
        mod._gemini_client(None)


def test_the_exit_codes_are_all_different() -> None:
    assert len({mod.DONE, 1, 2, mod.STOPPED, mod.QUOTA, mod.FAILED}) == 6 and mod.DONE == 0
