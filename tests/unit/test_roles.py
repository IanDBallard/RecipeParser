"""core.roles: is a recipe a Dish, a Component, or both."""
from __future__ import annotations

import json

import pytest

from recipeparser import usage
from recipeparser.config import ROLES_TIMEOUT_SECS
from recipeparser.core.roles import ROLE_KEYS, ROLES, judge, roles_from
from recipeparser.decisions import DecisionsAPIError

HUMMUS = {
    "title": "Hummus",
    "ingredient_lines": ["400 g chickpeas", "2 tbsp tahini"],
    "direction_steps": ["Blend until smooth."],
}
LASAGNE = {
    "title": "Lasagne",
    "ingredient_lines": ["12 sheets lasagne"],
    "direction_steps": ["Layer and bake."],
}
STOCK = {
    "title": "Chicken stock",
    "ingredient_lines": ["1 chicken carcass"],
    "direction_steps": ["Simmer for three hours."],
}


# The owner accepted these wordings: the questions from a sample of 100 recipes on 2026-12-26, and
# what they say of variations, doughs and batters from a trial of 2,170 on 2026-12-27.
# Changing any of it needs a new sample.
VARIATION = (
    "A cookbook variation may give only what changes from another recipe, so its text may be no more than a "
    "sauce, a topping, a stuffing or a flavoring. Then judge the finished food its title names, not the part "
    "written out."
)
DISH_QUESTION = (
    "Do people sit down and eat or drink this as it is: a main dish, a side, a starter, a snack, a drink, "
    "a dessert, a bread, or a dip eaten with bread, chips or vegetables? A raw dough or batter, a seasoning, "
    "a stock, a condiment or a sauce that only goes on or into other food is not. " + VARIATION
)
COMPONENT_QUESTION = (
    "Is this something cooks make to use in or with other dishes: an ingredient or part that other recipes "
    "commonly call for, such as a stock, a sauce, a pastry, hummus, pulled pork or naan, or a condiment, "
    "such as a chutney, a salsa or a pickle? A dish that is only ever eaten as itself, such as a lasagne, "
    "is not, and neither is a dish that merely contains one of these. " + VARIATION
)


class FakeDecisions:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


def _reply(*answers):
    return {"answers": {f"q{i}": {"choice": c, "confidence": p} for i, (c, p) in enumerate(answers)}}


@pytest.fixture(autouse=True)
def recorded(monkeypatch):
    calls = []
    monkeypatch.setattr(usage, "record_interaction", lambda step, model, reply_usage: calls.append(step))
    return calls


def test_the_two_roles_and_their_category_keys():
    assert ROLES == ("dish", "component")
    assert ROLE_KEYS == {"dish": "role.dish", "component": "role.component"}


@pytest.mark.parametrize("dish, component, expected", [
    (0.9, 0.8, ("dish", "component")),
    (0.9, 0.1, ("dish",)),
    (0.1, 0.9, ("component",)),
    (0.5, 0.5, ("dish", "component")),   # at the threshold counts
    (0.2, 0.4, ("component",)),          # neither: the likelier
    (0.4, 0.2, ("dish",)),
    (0.3, 0.3, ("dish",)),               # neither, tied
])
def test_roles_from(dish, component, expected):
    assert roles_from(dish, component, 0.5) == expected


def test_a_no_is_turned_into_the_chance_of_yes():
    [a] = judge(FakeDecisions(_reply(("no", 0.75), ("yes", 0.75))), [HUMMUS])
    assert (a.dish, a.component, a.roles) == (0.25, 0.75, ("component",))


def test_two_recipes_keep_their_own_answers():
    a, b = judge(FakeDecisions(_reply(("yes", .9), ("no", .9), ("no", .9), ("yes", .9))), [LASAGNE, STOCK])
    assert (a.roles, b.roles) == (("dish",), ("component",))


def test_one_request_asks_two_yes_no_questions_per_recipe(recorded):
    client = FakeDecisions(_reply(*[("yes", 0.9)] * 4))
    judge(client, [HUMMUS, STOCK])
    [sent] = client.calls
    assert sent["timeout"] == ROLES_TIMEOUT_SECS
    questions = list(sent["questions"].values())
    assert [q["type"] for q in questions] == ["choice"] * 4
    assert all(list(q["criteria"]) == ["yes", "no"] for q in questions)
    # Dish then Component, recipe by recipe.
    asked = [q["instructions"].split("\nRecipe: ")[0] for q in questions]
    assert asked == [DISH_QUESTION, COMPONENT_QUESTION] * 2
    assert ["Hummus" in q["instructions"] for q in questions] == [True, True, False, False]
    assert recorded == ["roles"]


def test_the_question_carries_title_lines_and_directions():
    recipe = {
        "title": 'Cr\u00e8me "anglaise"',
        "ingredient_lines": [f"line {i}" for i in range(60)],
        "direction_steps": ["Whisk.\nStop before it boils."],
    }
    client = FakeDecisions(_reply(("yes", 0.9), ("yes", 0.9)))
    judge(client, [recipe])
    encoded = json.dumps(
        {
            "title": recipe["title"],
            "ingredients": recipe["ingredient_lines"],
            "directions": recipe["direction_steps"],
        },
        ensure_ascii=False,
    )
    assert len(client.calls[0]["questions"]) == 2
    for question in client.calls[0]["questions"].values():
        assert question["instructions"].endswith(encoded)


def test_a_recipe_with_no_directions_is_still_judged():
    [a] = judge(FakeDecisions(_reply(("yes", 0.9), ("no", 0.9))), [{**HUMMUS, "direction_steps": None}])
    assert a.roles == ("dish",)


@pytest.mark.parametrize("lines", [[], None, ["", "   "]])
def test_a_recipe_with_no_ingredients_is_refused(lines):
    client = FakeDecisions({})
    with pytest.raises(ValueError):
        judge(client, [HUMMUS, {**STOCK, "ingredient_lines": lines}])
    assert client.calls == []


def test_a_body_column_that_is_not_a_list_is_refused():
    client = FakeDecisions({})
    with pytest.raises(TypeError):
        judge(client, [{**HUMMUS, "ingredient_lines": '["400 g chickpeas"]'}])
    assert client.calls == []


def test_no_recipes_asks_nothing():
    client = FakeDecisions({})
    assert judge(client, []) == []
    assert client.calls == []


def test_an_unreadable_reply_is_the_callers_to_handle():
    with pytest.raises(DecisionsAPIError):
        judge(FakeDecisions(_reply(("yes", 0.9))), [HUMMUS])
