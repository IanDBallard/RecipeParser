"""The TAG stage (Cayenne Fix Roadmap F-246): one axis per call, and one axis's
failure costs only that axis. No model in sight; the categorise call is a fake."""
from __future__ import annotations

from functools import partial
from typing import Dict, List, Optional

import pytest

from recipeparser.core.roles import ROLES_BATCH_SIZE, judge
from recipeparser.core.stages.tag import (
    JUDGING_STOPPED,
    ROLES_STOP_AFTER,
    TAG_BATCH_SIZE,
    JudgeRun,
    TagFailure,
    judge_roles,
    tag_batch,
)
from recipeparser.decisions import DecisionsAPIError
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from tests.unit.role_fakes import RoleDecisions


class _Recipe:
    def __init__(self, title: str) -> None:
        self.title = title
        self.ingredient_lines = [f"{title} ingredient"]
        self.direction_steps = [f"Cook the {title}."]
        self.grid_categories: Dict[str, List[str]] = {"Stale": ["Old"]}
        self.categories: List[str] = ["Old"]
        self.roles: Optional[List[str]] = None


AXES = {"Cuisine": ["Italian", "Thai"], "Protein": ["Chicken", "Egg"]}


class _Answers:
    """Answers by axis; an axis in ``fail`` raises that many times before answering."""

    def __init__(self, by_axis: Dict[str, Dict[str, List[str]]], fail: Dict[str, int] = None) -> None:
        self.by_axis = by_axis
        self.fail = dict(fail or {})
        self.calls: List[tuple] = []

    def __call__(self, rows, axes):
        (axis,) = axes
        self.calls.append((axis, [r["id"] for r in rows]))
        if self.fail.get(axis, 0) > 0:
            self.fail[axis] -= 1
            raise RuntimeError(f"{axis} is down")
        return self.by_axis.get(axis, {})


def test_five_recipes_to_a_call():
    # Ten carried stock-based soups into Vegetarian beside vegetarian neighbours (2026-10-05).
    assert TAG_BATCH_SIZE == 5


def test_each_axis_is_asked_alone_over_every_recipe():
    answers = _Answers({})
    tag_batch([_Recipe("a"), _Recipe("b")], AXES, None, answers)
    assert answers.calls == [("Cuisine", ["recipe-1", "recipe-2"]), ("Protein", ["recipe-1", "recipe-2"])]


def test_the_prompt_reads_title_and_the_verbatim_lines():
    seen = []
    tag_batch([_Recipe("a")], {"Cuisine": ["Italian"]}, None, lambda rows, axes: seen.extend(rows) or {})
    assert seen == [{"id": "recipe-1", "title": "a", "ingredient_lines": ["a ingredient"],
                     "direction_steps": ["Cook the a."]}]


def test_the_answers_replace_whatever_the_recipe_carried():
    gnocchi, curry = _Recipe("gnocchi"), _Recipe("curry")
    answers = _Answers({
        "Cuisine": {"recipe-1": ["Italian"], "recipe-2": ["Thai"]},
        "Protein": {"recipe-2": ["Chicken"]},
    })
    assert tag_batch([gnocchi, curry], AXES, None, answers) == []
    assert gnocchi.grid_categories == {"Cuisine": ["Italian"]}
    assert gnocchi.categories == ["Italian"]
    assert curry.grid_categories == {"Cuisine": ["Thai"], "Protein": ["Chicken"]}
    assert curry.categories == ["Thai", "Chicken"]


def test_a_tag_not_offered_on_that_axis_is_not_written():
    recipe = _Recipe("gnocchi")
    tag_batch([recipe], AXES, None, _Answers({"Cuisine": {"recipe-1": ["Italian", "Egg", "Pasta"]}}))
    assert recipe.grid_categories == {"Cuisine": ["Italian"]}


def test_a_second_try_rescues_an_axis():
    recipe = _Recipe("curry")
    answers = _Answers({"Protein": {"recipe-1": ["Chicken"]}}, fail={"Protein": 1})
    assert tag_batch([recipe], AXES, None, answers) == []
    assert recipe.grid_categories == {"Protein": ["Chicken"]}
    assert [a for a, _ in answers.calls] == ["Cuisine", "Protein", "Protein"]


def test_an_axis_that_fails_twice_costs_only_that_axis():
    a, b = _Recipe("a"), _Recipe("b")
    answers = _Answers({"Protein": {"recipe-1": ["Egg"]}}, fail={"Cuisine": 2})
    failures = tag_batch([a, b], AXES, None, answers)
    assert failures == [TagFailure("Cuisine", ["a", "b"], "Cuisine is down")]
    assert a.grid_categories == {"Protein": ["Egg"]}
    assert b.grid_categories == {}
    assert [x for x, _ in answers.calls] == ["Cuisine", "Cuisine", "Protein"]


def test_an_axis_with_no_tags_is_not_asked():
    answers = _Answers({})
    tag_batch([_Recipe("a")], {"Empty": [], "Cuisine": ["Italian"]}, None, answers)
    assert [x for x, _ in answers.calls] == ["Cuisine"]


def test_a_used_up_daily_quota_stops_tagging_rather_than_failing_one_axis():
    # exceptions.py: a quota error stops the run; read as a TagFailure, every later
    # axis would make the same doomed call twice.
    import pytest

    from recipeparser.exceptions import DailyQuotaExhaustedError
    calls = []

    def spent(rows, axes):
        calls.append(axes)
        raise DailyQuotaExhaustedError(3600)
    with pytest.raises(DailyQuotaExhaustedError):
        tag_batch([_Recipe("a")], AXES, None, spent)
    assert len(calls) == 1


def test_a_component_is_not_asked_for_an_axis_in_component_skip():
    component, dish = _Recipe("pie crust"), _Recipe("roast chicken")
    component.roles = ["component"]
    dish.roles = ["dish"]
    answers = _Answers({"Meal": {"recipe-2": ["Dinner"]}, "Cuisine": {"recipe-1": ["Italian"], "recipe-2": ["Thai"]}})
    axes = {"Meal": ["Dinner"], "Cuisine": ["Italian", "Thai"]}
    tag_batch([component, dish], axes, None, answers, component_skip={"Meal"})
    assert answers.calls == [("Meal", ["recipe-2"]), ("Cuisine", ["recipe-1", "recipe-2"])]
    # Row ids stay those of the whole batch, so an answer still lands on the recipe it names.
    assert dish.grid_categories == {"Meal": ["Dinner"], "Cuisine": ["Thai"]}
    assert component.grid_categories == {"Cuisine": ["Italian"]}


def test_a_recipe_that_is_both_or_unjudged_is_asked_for_an_axis_in_component_skip():
    both, unjudged = _Recipe("hummus"), _Recipe("mystery")
    both.roles = ["dish", "component"]
    answers = _Answers({})
    tag_batch([both, unjudged], {"Meal": ["Dinner"]}, None, answers, component_skip={"Meal"})
    assert answers.calls == [("Meal", ["recipe-1", "recipe-2"])]


# ── The Role judge (core.roles), asked before the axes ────────────────────────


def _ask(client):
    return partial(judge, client)


def test_each_recipe_gets_the_roles_the_judge_gave_it():
    stock, hummus, stew = _Recipe("stock"), _Recipe("hummus"), _Recipe("stew")
    client = RoleDecisions({"stock": ["component"], "hummus": ["dish", "component"]})
    assert judge_roles([stock, hummus, stew], _ask(client)) == []
    assert [r.roles for r in (stock, hummus, stew)] == [["component"], ["dish", "component"], ["dish"]]
    assert client.calls == 1


def test_a_recipe_with_no_ingredients_is_not_judged():
    empty, blank, stew = _Recipe("note"), _Recipe("blank"), _Recipe("stew")
    empty.ingredient_lines, blank.ingredient_lines = [], ["  "]
    client = RoleDecisions()
    assert judge_roles([empty, blank, stew], _ask(client)) == []
    assert client.asked == [["stew"]]
    assert (empty.roles, blank.roles, stew.roles) == (None, None, ["dish"])
    # Nothing to judge: nothing asked.
    assert judge_roles([empty], _ask(client)) == [] and client.calls == 1


def test_a_second_try_rescues_the_judge():
    stew = _Recipe("stew")
    client = RoleDecisions(errors=[DecisionsAPIError(503, "busy")])
    assert judge_roles([stew], _ask(client)) == []
    assert stew.roles == ["dish"] and client.calls == 2


def test_a_judge_that_fails_twice_leaves_the_recipes_unjudged_and_says_so():
    a, b, empty = _Recipe("a"), _Recipe("b"), _Recipe("empty")
    empty.ingredient_lines = []
    client = RoleDecisions(errors=[DecisionsAPIError(500, "down"), DecisionsAPIError(500, "still down")])
    assert judge_roles([a, empty, b], _ask(client)) == [TagFailure("Used as", ["a", "b"], "DecisionsAPIError 500")]
    assert (a.roles, b.roles) == (None, None) and client.calls == 2


def test_a_quota_429_from_the_decisions_api_is_not_tried_again():
    # As the region step reads it: the Decisions client raises its own 429, never DailyQuotaExhaustedError.
    stew = _Recipe("stew")
    client = RoleDecisions(errors=[DecisionsAPIError(429, "quota spent")])
    assert judge_roles([stew], _ask(client)) == [TagFailure("Used as", ["stew"], "DecisionsAPIError 429")]
    assert stew.roles is None and client.calls == 1


@pytest.mark.parametrize("stop", [DailyQuotaExhaustedError(3600), JobCancelledError("cancelled")])
def test_a_stop_in_the_judge_is_not_a_failure(stop):
    client = RoleDecisions(errors=[stop])
    with pytest.raises(type(stop)):
        judge_roles([_Recipe("stew")], _ask(client))
    assert client.calls == 1


def _many(n: int = 23):
    """``n`` recipes and the roles each is to get: no two neighbours alike, so a shifted answer shows."""
    cycle = (["dish"], ["component"], ["dish", "component"])
    recipes = [_Recipe(f"r{i:02}") for i in range(n)]
    return recipes, {r.title: cycle[i % 3] for i, r in enumerate(recipes)}


def test_at_most_ten_recipes_go_in_one_request():
    recipes, roles = _many()
    client = RoleDecisions(roles)
    assert ROLES_BATCH_SIZE == 10
    assert judge_roles(recipes, _ask(client)) == []
    assert [len(titles) for titles in client.asked] == [10, 10, 3]
    assert {r.title: r.roles for r in recipes} == roles


def test_a_group_that_fails_twice_costs_only_that_group():
    recipes, roles = _many()
    titles = [r.title for r in recipes]
    client = RoleDecisions(roles, errors=[None, DecisionsAPIError(500, "down"), DecisionsAPIError(500, "still down")])
    assert judge_roles(recipes, _ask(client)) == [TagFailure("Used as", titles[10:20], "DecisionsAPIError 500")]
    assert [r.roles for r in recipes[10:20]] == [None] * 10
    assert {r.title: r.roles for r in recipes[:10] + recipes[20:]} == {t: roles[t] for t in titles[:10] + titles[20:]}
    assert client.calls == 4


def test_a_429_gives_up_on_the_groups_still_to_ask():
    recipes, _roles = _many()
    titles = [r.title for r in recipes]
    client = RoleDecisions(errors=[DecisionsAPIError(429, "quota spent")])
    assert judge_roles(recipes, _ask(client)) == [
        TagFailure("Used as", group, "DecisionsAPIError 429") for group in (titles[:10], titles[10:20], titles[20:])
    ]
    assert client.calls == 1 and all(r.roles is None for r in recipes)


def test_neither_the_log_nor_the_reason_quotes_the_services_own_error(caplog):
    # The API may quote the recipe back in it.
    client = RoleDecisions(errors=[DecisionsAPIError(400, "bad input: Aunt May's stew")] * 2)
    (failure,) = judge_roles([_Recipe("stew")], _ask(client))
    assert failure.reason == "DecisionsAPIError 400"
    assert "DecisionsAPIError 400" in caplog.text and "Aunt May" not in caplog.text


def test_three_failed_groups_in_a_row_stop_the_judging_inside_one_batch(caplog):
    recipes, _roles = _many(45)
    titles = [r.title for r in recipes]
    client = RoleDecisions(errors=[DecisionsAPIError(500, "down")] * 100)
    assert ROLES_STOP_AFTER == 3
    failures = judge_roles(recipes, _ask(client), JudgeRun())
    assert client.calls == 6
    assert [f.titles for f in failures] == [titles[i:i + 10] for i in range(0, 45, 10)]
    assert [f.reason for f in failures] == ["DecisionsAPIError 500"] * 3 + [JUDGING_STOPPED] * 2


def test_a_429_counts_as_one_failed_group_however_many_it_gave_up_on():
    client = RoleDecisions(errors=[DecisionsAPIError(429, "quota spent")] * 100)
    run = JudgeRun()
    reasons = [[f.reason for f in judge_roles(_many()[0], _ask(client), run)] for _batch in range(4)]
    assert client.calls == 3  # one per batch, until the third
    assert reasons == [["DecisionsAPIError 429"] * 3] * 3 + [[JUDGING_STOPPED] * 3]
