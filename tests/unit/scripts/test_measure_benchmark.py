"""The measure benchmark's scoring (Cayenne's measure facts design, slice 1)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List

import pytest

from recipeparser import gemini
from recipeparser.exceptions import DailyQuotaExhaustedError
from scripts import measure_benchmark
from scripts.measure_benchmark import (
    Case,
    Score,
    answers,
    batches,
    cases,
    flours,
    held_out,
    passes,
    report,
    run,
    score,
    spread,
    stamp,
)

TRUTH: Dict[str, Any] = {
    "source": "test",
    "densities": [
        {"fdcId": 1, "food": "almonds", "form": "sliced", "state": "solid", "g_per_ml": 0.4, "from": "cup"},
        {"fdcId": 2, "food": "honey", "form": None, "state": "liquid", "g_per_ml": 1.4, "from": "tbsp"},
        {"fdcId": 3, "food": "salt", "form": None, "state": "solid", "g_per_ml": 1.2, "from": "tsp"},
    ],
    "items": [
        {"fdcId": 4, "food": "onions", "form": "large", "count_word": "", "g_each": 150},
        {"fdcId": 5, "food": "garlic", "form": None, "count_word": "clove", "g_each": 3},
        {"fdcId": 6, "food": "basil", "form": None, "count_word": "leaf", "g_each": 0.5},
    ],
}


def test_cases_write_a_line_for_each_truth() -> None:
    assert [(c.index, c.line, c.unit, c.amount, c.kind, c.food, c.truth) for c in cases(TRUTH)] == [
        (0, "1 cup sliced almonds", "cup", 1, "cup", "almonds", 0.4),
        (1, "1 tbsp honey", "tbsp", 1, "spoon", "honey", 1.4),
        (2, "1 tsp salt", "tsp", 1, "spoon", "salt", 1.2),
        (3, "2 large onions", None, 2, "item", "onions", 150),
        (4, "2 cloves garlic", "cloves", 2, "item", "garlic", 3),
        (5, "2 leaves basil", "leaves", 2, "item", "basil", 0.5),
        (6, "100 g sliced almonds", "g", 100, "weight", "almonds", 0.4),
        (7, "100 g honey", "g", 100, "weight", "honey", 1.4),
        (8, "100 g salt", "g", 100, "weight", "salt", 1.2),
    ]


def test_a_weight_line_is_asked_once_for_a_food_and_form_with_its_cup_figure_first() -> None:
    rows = [
        {"fdcId": 1, "food": "oats", "form": None, "state": "solid", "g_per_ml": 0.4, "from": "tbsp"},
        {"fdcId": 1, "food": "oats", "form": None, "state": "solid", "g_per_ml": 0.34, "from": "cup"},
    ]
    weights = [c for c in cases({"densities": rows, "items": []}) if c.kind == "weight"]
    assert [(c.index, c.line, c.truth) for c in weights] == [(2, "100 g oats", 0.34)]


def test_a_sized_count_has_its_size_first() -> None:
    items = [{"fdcId": 7, "food": "celery", "form": "medium", "count_word": "stalk", "g_each": 40}]
    (only,) = cases({"densities": [], "items": items})
    assert (only.line, only.unit) == ("2 medium stalks celery", "stalks")


def _case(index: int, kind: Any, truth: float) -> Case:
    return Case(index, "line", None, 1, kind, "food", truth)


@pytest.mark.parametrize(
    ("kind", "answer", "right"),
    [
        ("cup", 115.0, 1),
        ("cup", 85.0, 1),
        ("cup", 115.1, 0),
        ("spoon", 84.9, 0),
        ("weight", 115.0, 1),
        ("weight", 115.1, 0),
        ("item", 125.0, 1),
        ("item", 75.0, 1),
        ("item", 125.1, 0),
        ("item", 74.9, 0),
    ],
)
def test_a_density_is_right_within_15_percent_and_an_item_within_25(kind: str, answer: float, right: int) -> None:
    assert score([_case(0, kind, 100.0)], {0: answer})[kind] == Score(kind, 1, 1, right)


def test_a_missing_answer_lowers_answered_and_right() -> None:
    asked = [_case(0, "cup", 1.0), _case(1, "cup", 1.0)]
    assert score(asked, {0: 1.0})["cup"] == Score("cup", 2, 1, 1)


def test_an_answer_for_no_case_is_ignored() -> None:
    assert score([_case(0, "cup", 1.0)], {0: 1.0, 9: 1.0})["cup"] == Score("cup", 1, 1, 1)


def _run(cup: int, spoon: int, item: int, answered: int = 100, item_answered: int = 100) -> Dict[str, Score]:
    return {
        "cup": Score("cup", 100, answered, cup),
        "spoon": Score("spoon", 100, answered, spoon),
        "weight": Score("weight", 100, answered, 50),
        "item": Score("item", 100, item_answered, item),
    }


def test_spread_is_the_mean_and_half_the_range() -> None:
    assert spread([_run(50, 0, 0), _run(60, 0, 0), _run(58, 0, 0)], "cup") == pytest.approx((0.56, 0.05))


TODAY: List[Dict[str, Score]] = [_run(50, 40, 0), _run(54, 44, 0), _run(52, 42, 0)]
GOOD: List[Dict[str, Score]] = [_run(70, 60, 85), _run(72, 62, 86), _run(71, 61, 84)]
FLOUR = {"flour": 0.507, "chickpea flour": 0.389, "rice flour": 0.668, "cornmeal": 0.516}


def test_a_prompt_that_holds_every_rule_passes() -> None:
    assert passes(TODAY, GOOD, FLOUR) == []


@pytest.mark.parametrize(
    ("new", "flour", "reason"),
    [
        ([_run(54, 60, 85)] * 3, FLOUR, "cups are no better than today's beyond the spread"),
        ([_run(70, 44, 85)] * 3, FLOUR, "spoons are no better than today's beyond the spread"),
        ([_run(70, 60, 85, answered=94)] * 3, FLOUR, "under 95% of weight and volume lines have a fact"),
        ([_run(70, 60, 84, item_answered=84)] * 3, FLOUR, "under 85% of counted lines have a fact"),
        (
            GOOD,
            {**FLOUR, "chickpea flour": 0.507, "rice flour": 0.507, "cornmeal": 0.507},
            "the three flours are all on the prompt's flour figure",
        ),
        (GOOD, {"flour": 0.507}, "a flour has no figure"),
    ],
)
def test_each_failed_rule_is_named(new: List[Dict[str, Score]], flour: Dict[str, float], reason: str) -> None:
    assert passes(TODAY, new, flour) == [reason]


def test_items_accuracy_is_reported_and_not_in_the_mark() -> None:
    assert passes(TODAY, [_run(70, 60, 10)] * 3, FLOUR) == []


def test_weight_lines_count_in_coverage_and_not_in_the_accuracy() -> None:
    def weight(answered: int, right: int) -> Dict[str, Score]:
        return {**_run(70, 60, 85), "weight": Score("weight", 100, answered, right)}

    assert passes(TODAY, [weight(100, 0)] * 3, FLOUR) == []
    short = "under 95% of weight and volume lines have a fact"
    assert passes(TODAY, [weight(80, 80)] * 3, FLOUR) == [short]


def test_better_means_better_by_more_than_the_larger_half_range() -> None:
    wide = [_run(60, 60, 85), _run(52, 60, 85), _run(56, 60, 85)]  # mean 56, half-range 4; today 52
    assert passes(TODAY, wide, FLOUR) == ["cups are no better than today's beyond the spread"]


def test_two_flours_on_the_figure_are_not_all_three() -> None:
    assert passes(TODAY, GOOD, {**FLOUR, "chickpea flour": 0.507, "rice flour": 0.507}) == []


@pytest.mark.parametrize("partial", [{}, {**_run(70, 60, 85), "item": Score("item", 40, 40, 40)}])
def test_a_partial_run_scores_nothing(partial: Dict[str, Score]) -> None:
    assert passes(TODAY, [*GOOD[:2], partial], FLOUR) == ["a run is partial"]
    assert passes([*TODAY[:2], partial], GOOD, FLOUR) == ["a run is partial"]


def test_fewer_than_three_runs_do_not_pass() -> None:
    assert passes(TODAY, GOOD[:2], FLOUR) == ["three runs of each are needed"]


# ---------------------------------------------------------------------------
# The runner
# ---------------------------------------------------------------------------


def _client(reply: Callable[[str], str]) -> Any:
    def generate_content(**kwargs: Any) -> Any:
        return SimpleNamespace(text=reply(kwargs["contents"]), usage_metadata=None, candidates=[])

    return SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))


def _rows(**fact: Any) -> Callable[[str], str]:
    """A reply that gives every line of a batch ``fact``."""

    def reply(prompt: str) -> str:
        rows = [{"line_index": n, **fact} for n in range(60)]
        return json.dumps({"structured_ingredients": rows})

    return reply


def test_a_run_is_recorded(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    asked = [c for c in cases(TRUTH) if c.kind != "weight"]
    run("refine", _client(_rows(g_per_ml=0.4, g_each=150)), out, asked)
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["kind"] == "refine" and record["partial"] is False
    assert record["model"] and record["date"]
    assert answers(record, asked) == {0: 0.4, 1: 0.4, 2: 0.4, 3: 150, 4: 150, 5: 150}


def test_the_first_of_two_rows_for_a_line_counts_and_a_line_index_must_be_one() -> None:
    rows = [
        {"line_index": 0, "g_per_ml": 0.4},
        {"line_index": 0, "g_per_ml": 1.4},
        {"line_index": -1, "g_per_ml": 1.4},
        {"line_index": 9, "g_per_ml": 1.4},
        {"line_index": True, "g_per_ml": 1.4},
        None,
        "row",
    ]
    asked = cases(TRUTH)[:2]
    record = {**stamp("refine"), "partial": False, "batches": [{"cases": [0, 1], "reply": rows}]}
    assert answers(record, asked) == {0: 0.4}


@pytest.mark.parametrize("reply", ['{"structured_ingredients": 5}', '{"structured_ingredients": {"a": 1}}', "[]"])
def test_a_reply_that_is_not_a_list_of_rows_is_unreadable(tmp_path: Path, reply: str) -> None:
    run("refine", _client(lambda _: reply), tmp_path / "r.json", cases(TRUTH))
    record = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert [b["reply"] for b in record["batches"]] == [None]
    assert answers(record, cases(TRUTH)) == {}


def test_apart_puts_weight_lines_in_batches_of_their_own(tmp_path: Path) -> None:
    run("refine", _client(_rows(g_per_ml=0.4)), tmp_path / "r.json", cases(TRUTH), packing=measure_benchmark.APART)
    record = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    by_index = {c.index: c for c in cases(TRUTH)}
    kinds = [{"weight" if by_index[n].kind == "weight" else "rest" for n in b["cases"]} for b in record["batches"]]
    assert kinds == [{"rest"}, {"weight"}]


def test_a_run_says_what_it_was_run_with(tmp_path: Path) -> None:
    run("refine", _client(_rows(g_per_ml=0.4)), tmp_path / "r.json", cases(TRUTH))
    record = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert record["rules"] == gemini.measure_hash()
    assert record["batch"] == measure_benchmark.BATCH
    assert record["packing"] == "mixed"
    assert record["truth"] == measure_benchmark.truth_hash()
    run("today", _client(_rows()), tmp_path / "t.json", cases(TRUTH))
    assert json.loads((tmp_path / "t.json").read_text(encoding="utf-8"))["rules"] is None


def test_only_refine_is_asked_and_todays_recorded_runs_are_read() -> None:
    """Measure facts step 5: "today" read REFINE's old pair, so no new one is asked; step 1's are read."""
    assert measure_benchmark.RUN_KINDS == ("refine",)
    assert measure_benchmark.RECORDED_KINDS == ("today", "refine")


def test_a_run_is_not_written_over(tmp_path: Path) -> None:
    out = tmp_path / "r.json"
    out.write_text("paid for", encoding="utf-8")
    with pytest.raises(FileExistsError):
        run("refine", _client(_rows(g_per_ml=0.4)), out, cases(TRUTH))
    assert out.read_text(encoding="utf-8") == "paid for"


def test_a_run_asks_refine_with_the_rules_and_reads_the_line_index(tmp_path: Path) -> None:
    sent: List[str] = []

    def refine(prompt: str) -> str:
        sent.append(prompt)
        return json.dumps({"structured_ingredients": [{"line_index": 1, "measure_food": "honey", "g_per_ml": 1.4}]})

    asked = cases(TRUTH)[:2]
    run("refine", _client(refine), tmp_path / "r.json", asked)
    assert "6. MEASURES:" in sent[0]
    assert answers(json.loads((tmp_path / "r.json").read_text(encoding="utf-8")), asked) == {1: 1.4}


def test_todays_run_asks_todays_prompt_and_keeps_the_pairs(tmp_path: Path) -> None:
    sent: List[str] = []

    def refine(prompt: str) -> str:
        sent.append(prompt)
        row = {"line_index": 0, "amount": 1, "unit": "cup", "converted_amount": 95, "converted_unit": "g"}
        return json.dumps({"structured_ingredients": [row]})

    out = tmp_path / "t.json"
    run("today", _client(refine), out, cases(TRUTH)[:1])
    assert "6. MEASURES:" not in sent[0]
    assert json.loads(out.read_text(encoding="utf-8"))["batches"][0]["reply"][0]["converted_amount"] == 95


def test_a_reply_that_is_not_readable_costs_its_batch(tmp_path: Path) -> None:
    run("refine", _client(lambda _: "not json"), tmp_path / "r.json", cases(TRUTH))
    record = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert record["partial"] is False
    assert answers(record, cases(TRUTH)) == {}


def test_a_run_file_holds_the_replies_as_given(tmp_path: Path) -> None:
    reply = {"structured_ingredients": [{"line_index": 9, "x": 1}, None, {"fallback_string": "1 cup sliced almonds"}]}
    limits: List[int] = []
    limiter: Any = SimpleNamespace(wait_then_record_start=lambda: limits.append(1))
    run("refine", _client(lambda _: json.dumps(reply)), tmp_path / "r.json", cases(TRUTH), limiter=limiter)
    record = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    given = {**stamp("refine"), "date": record["date"], "partial": False}
    given["batches"] = [{"cases": list(range(9)), "reply": reply["structured_ingredients"]}]
    assert (tmp_path / "r.json").read_text(encoding="utf-8") == json.dumps(given, ensure_ascii=False, indent=1)
    assert limits == [1]


def test_a_fact_the_checks_drop_is_no_answer(tmp_path: Path) -> None:
    reply = json.dumps({"structured_ingredients": [{"line_index": 0, "g_per_ml": 9.0}]})
    run("refine", _client(lambda _: reply), tmp_path / "r.json", cases(TRUTH))
    assert answers(json.loads((tmp_path / "r.json").read_text(encoding="utf-8")), cases(TRUTH)) == {}


@pytest.mark.parametrize("error", [DailyQuotaExhaustedError(None), RuntimeError("gone"), ValueError("a refused call")])
def test_a_run_that_stops_writes_what_it_has_as_partial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    monkeypatch.setattr(measure_benchmark, "BATCH", 3)
    monkeypatch.setattr(gemini, "BACKOFF_BASE_SECS", 0)
    sent: List[str] = []

    def reply(prompt: str) -> str:
        sent.append(prompt)
        if len(sent) > 1:
            raise error
        return _rows(g_per_ml=0.4)(prompt)

    out = tmp_path / "run.json"
    with pytest.raises(type(error)):
        run("refine", _client(reply), out, cases(TRUTH))
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["partial"] is True
    assert len(record["batches"]) == 1


def test_a_partial_run_has_no_answers_to_score(tmp_path: Path) -> None:
    rows = [{"line_index": 0, "g_per_ml": 0.4}]
    record = {**stamp("refine"), "partial": True, "batches": [{"cases": [0], "reply": rows}]}
    with pytest.raises(ValueError, match="partial"):
        answers(record, cases(TRUTH))


def test_the_record_is_of_the_batch_it_was_scored_with() -> None:
    path = measure_benchmark.ROOT / "config" / "architecture" / "measure_benchmark.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["batch"] == measure_benchmark.BATCH
    assert record["packing"] == measure_benchmark.PACKING


def test_the_record_keeps_the_scores_of_the_other_packing_apart() -> None:
    path = measure_benchmark.ROOT / "config" / "architecture" / "measure_benchmark.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    (earlier,) = record["earlier"]
    assert earlier["packing"] == measure_benchmark.APART
    assert earlier["hash"] != record["hash"] == gemini.measure_hash()
    asked = held_out(cases(json.loads(measure_benchmark.TRUTH.read_text(encoding="utf-8"))))
    for scores in (record["scores"], earlier["scores"]):
        assert set(scores) == set(measure_benchmark.RECORDED_KINDS)
        for kinds in scores.values():
            assert set(kinds) == set(measure_benchmark.KINDS)
            for kind, found in kinds.items():
                whole = sum(c.kind == kind for c in asked)
                assert [int(n.split("/")[1]) for n in found["answered"]] == [whole] * measure_benchmark.RUNS


def test_batches_spread_like_foods_apart_and_ask_each_case_once() -> None:
    asked = [_case(n, "cup", 1.0) for n in range(45)]
    found = batches(asked, 20)
    assert len(found) == 3 and max(map(len, found)) <= 20
    assert sorted(c.index for b in found for c in b) == list(range(45))
    assert [c.index for c in found[0]][:2] == [0, 3]


def test_a_foods_lines_are_all_in_one_half() -> None:
    asked = [_case(0, "cup", 1.0), _case(1, "spoon", 1.0)]
    assert len(held_out(asked)) in (0, 2)


def test_the_halves_are_about_even_and_never_change() -> None:
    truth = json.loads(measure_benchmark.TRUTH.read_text(encoding="utf-8"))
    asked = cases(truth)
    held = held_out(asked)
    for kind in ("cup", "spoon", "item", "weight"):
        share = sum(c.kind == kind for c in held) / sum(c.kind == kind for c in asked)
        assert 0.35 <= share <= 0.65, kind
    assert held_out(list(reversed(asked))) == list(reversed(held))


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def test_a_flours_figure_is_the_mean_of_the_runs_that_gave_one() -> None:
    wheat = Case(0, "1 cup flour", "cup", 1, "cup", "flour", 0.53)
    asked = [wheat, Case(1, "1 cup rice flour", "cup", 1, "cup", "rice flour", 0.67)]
    assert flours(asked, [{0: 0.5, 1: 0.6}, {0: 0.6}]) == {"flour": pytest.approx(0.55), "rice flour": 0.6}


def _record(folder: Path, kind: str, n: int, off: Any = (), **more: Any) -> None:
    """A run that gives each case its truth, or twice it for the kinds in ``off``."""
    asked = cases(TRUTH)
    rows = [
        {"line_index": i, "g_per_ml": c.truth * (2 if c.kind in off else 1), "g_each": c.truth}
        for i, c in enumerate(asked)
    ]
    record = {**stamp(kind), "partial": False, "batches": [{"cases": [c.index for c in asked], "reply": rows}], **more}
    (folder / f"{kind}-{n}.json").write_text(json.dumps(record), encoding="utf-8")


def _pairs(folder: Path, n: int, text: str) -> None:
    (folder / f"today-{n}.pairs.json").write_text(text, encoding="utf-8")


def _report(folder: Path, monkeypatch: pytest.MonkeyPatch, held: Callable[[Case], bool] = lambda _: True) -> str:
    monkeypatch.setattr(measure_benchmark, "held_out", lambda asked: [c for c in asked if held(c)])
    return report(folder, cases(TRUTH))


def test_the_report_scores_each_kind_and_says_why_a_new_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in (1, 2, 3):
        _record(tmp_path, "today", n)
        _pairs(tmp_path, n, '{"0": 0.4, "6": 0.4}')
        _record(tmp_path, "refine", n)
    text = _report(tmp_path, monkeypatch)
    assert "today    cup    right 100% +/- 0%  answered 1/1 1/1 1/1" in text
    assert "today    spoon  right   0% +/- 0%  answered 0/2 0/2 0/2" in text
    assert "today    weight right  33% +/- 0%  answered 1/3 1/3 1/3" in text
    assert "refine   item   right 100% +/- 0%  answered 3/3 3/3 3/3" in text
    assert "refine   weight right 100% +/- 0%  answered 3/3 3/3 3/3" in text
    reasons = "cups are no better than today's beyond the spread; a flour has no figure"
    assert f"refine on the half held out: fails: {reasons}" in text


def test_the_verdict_is_of_the_half_held_out_and_not_of_all_the_foods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Today answers the cup rightly, and the new ask is wrong on cups. On the half with no cup there is
    # nothing to fail on but the flours, so a verdict of all the foods would name the cups.
    for n in (1, 2, 3):
        _record(tmp_path, "today", n)
        _pairs(tmp_path, n, '{"0": 0.4}')
        _record(tmp_path, "refine", n, off=("cup",))
    everything = _report(tmp_path, monkeypatch)
    assert "cups are no better than today's beyond the spread" in everything.splitlines()[-1]
    rest = _report(tmp_path, monkeypatch, lambda c: c.kind != "cup")
    assert "cups are" not in rest.splitlines()[-1]


def test_like_for_like_is_of_the_half_and_of_each_todays_own_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Run 1 of today answers honey (1) rightly; run 2 answers salt (2) wrongly; run 3 answers nothing.
    for n, pairs in ((1, '{"1": 1.4}'), (2, '{"2": 9.0}'), (3, "{}")):
        _record(tmp_path, "today", n)
        _pairs(tmp_path, n, pairs)
        _record(tmp_path, "refine", n)
    lines = _report(tmp_path, monkeypatch).splitlines()
    assert "on the spoons today answers: today 50%, refine 100%" in lines
    only_honey = _report(tmp_path, monkeypatch, lambda c: c.food == "honey").splitlines()
    held = only_honey[only_honey.index("-- held out") :]
    assert "on the spoons today answers: today 100%, refine 100%" in held


def test_flours_are_judged_on_all_the_foods(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [("flour", 0.53), ("chickpea flour", 0.39), ("rice flour", 0.67), ("cornmeal", 0.52)]
    truth = {
        "densities": [
            *(
                {"fdcId": 1, "food": f, "form": None, "state": "solid", "g_per_ml": g, "from": "cup"}
                for f, g in rows
            ),
            {"fdcId": 2, "food": "honey", "form": None, "state": "liquid", "g_per_ml": 1.4, "from": "tbsp"},
        ],
        "items": [{"fdcId": 3, "food": "onions", "form": "large", "count_word": "", "g_each": 150}],
    }
    asked = cases(truth)
    for n in (1, 2, 3):
        reply = [{"line_index": i, "g_per_ml": c.truth, "g_each": c.truth} for i, c in enumerate(asked)]
        for kind in ("today", "refine"):
            record = {**stamp(kind), "partial": False, "batches": [{"cases": [c.index for c in asked], "reply": reply}]}
            (tmp_path / f"{kind}-{n}.json").write_text(json.dumps(record), encoding="utf-8")
        _pairs(tmp_path, n, "{}")
    # Wheat, chickpea and rice are in the other half, so a flour rule of the half alone has no figure.
    flours_out = ("flour", "chickpea flour", "rice flour")
    monkeypatch.setattr(measure_benchmark, "held_out", lambda a: [c for c in a if c.food not in flours_out])
    assert report(tmp_path, asked).splitlines()[-1] == "refine on the half held out: passes"


def test_the_report_refuses_a_run_of_other_rules_or_of_another_truth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("rules", "batch", "truth", "packing"):
        _record(tmp_path, "refine", 1, **{key: "other"})
        assert _report(tmp_path, monkeypatch) == f"refine-1.json is of another {key}: not scored"


def test_the_report_says_a_partial_run_is_one(tmp_path: Path) -> None:
    _record(tmp_path, "refine", 1, partial=True)
    assert report(tmp_path, cases(TRUTH)) == "refine-1.json is partial: not scored"


def test_the_report_needs_todays_pairs(tmp_path: Path) -> None:
    _record(tmp_path, "today", 1)
    with pytest.raises(FileNotFoundError):
        report(tmp_path, cases(TRUTH))


# ---------------------------------------------------------------------------
# Mixed packing: REFINE's recipes mix cups, weights and counts
# ---------------------------------------------------------------------------


def test_mixed_packing_puts_the_weight_lines_in_the_batches_of_the_rest() -> None:
    asked = cases(json.loads(measure_benchmark.TRUTH.read_text(encoding="utf-8")))
    mixed = measure_benchmark.packed(asked)
    assert mixed == batches(asked, measure_benchmark.BATCH)
    assert sorted(c.index for b in mixed for c in b) == sorted(c.index for c in asked)
    assert all(any(c.kind == "weight" for c in b) for b in mixed)
    apart = measure_benchmark.packed(asked, measure_benchmark.APART)
    assert any(all(c.kind == "weight" for c in b) for b in apart)


def test_a_stamp_holds_the_packing_it_is_given() -> None:
    assert stamp("refine")["packing"] == measure_benchmark.PACKING
    assert stamp("refine", "weight lines apart")["packing"] == "weight lines apart"


def test_a_run_is_stamped_with_its_packing_and_asks_the_batches_of_it(tmp_path: Path) -> None:
    asked = cases(TRUTH)
    out = tmp_path / "r.json"
    run("refine", _client(_rows(g_per_ml=0.4)), out, asked, packing=measure_benchmark.APART)
    record = json.loads(out.read_text(encoding="utf-8"))
    assert record["packing"] == "weight lines apart"
    assert [b["cases"] for b in record["batches"]] == [
        [c.index for c in b] for b in measure_benchmark.packed(asked, measure_benchmark.APART)
    ]


def test_a_run_of_one_packing_is_not_scored_with_the_other(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _record(tmp_path, "refine", 1, packing=measure_benchmark.APART)
    assert _report(tmp_path, monkeypatch) == "refine-1.json is of another packing: not scored"
    monkeypatch.setattr(measure_benchmark, "held_out", lambda asked: list(asked))
    assert "refine-1.json" not in report(tmp_path, cases(TRUTH), packing=measure_benchmark.APART)


def test_the_report_of_runs_apart_refuses_a_mixed_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _record(tmp_path, "refine", 1)
    monkeypatch.setattr(measure_benchmark, "held_out", lambda asked: list(asked))
    text = report(tmp_path, cases(TRUTH), packing=measure_benchmark.APART)
    assert text == "refine-1.json is of another packing: not scored"
