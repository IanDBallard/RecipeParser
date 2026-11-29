"""The measure benchmark's scoring (Cayenne's measure facts design, slice 1)."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from scripts.measure_benchmark import Case, Score, cases, passes, score, spread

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
    ]


def _case(index: int, kind: Any, truth: float) -> Case:
    return Case(index, "line", None, 1, kind, "food", truth)


@pytest.mark.parametrize(
    ("kind", "answer", "right"),
    [
        ("cup", 115.0, 1),
        ("cup", 85.0, 1),
        ("cup", 115.1, 0),
        ("spoon", 84.9, 0),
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
        ([_run(70, 60, 79)] * 3, FLOUR, "under 80% of items are right"),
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
