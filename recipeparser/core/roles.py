"""
core.roles: is a recipe a Dish, a Component, or both.

A *Dish* is what people sit down and eat or drink as it is; a *Component* is what cooks
make to use in or with other dishes: an ingredient or part that other recipes commonly
call for, or a condiment such as a chutney, a salsa or a pickle. Both can be true
(hummus, pulled pork, naan), so the Decisions API is asked two separate yes/no questions per recipe. The answer is
recorded only as category links, which is the caller's business: this module judges
and writes nothing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Dict, List, Literal, Mapping, Sequence, Tuple

from recipeparser.config import ROLE_MIN_CHANCE, ROLES_TIMEOUT_SECS
from recipeparser.core.regen import raw_body_column
from recipeparser.decisions import ask, choice_questions

Role = Literal["dish", "component"]
ROLES: Tuple[Role, ...] = ("dish", "component")
ROLE_KEYS: Dict[Role, str] = {"dish": "role.dish", "component": "role.component"}
#: The most recipes one request is asked about: the size the judge was measured at.
ROLES_BATCH_SIZE = 10

#: Without it the judge calls a braise a Component when only its sauce is written out.
_VARIATION = (
    "A cookbook variation may give only what changes from another recipe, so its text may be no more than a "
    "sauce, a topping, a stuffing or a flavoring. Then judge the finished food its title names, not the part "
    "written out."
)

_QUESTIONS: Dict[Role, str] = {
    "dish": (
        "Do people sit down and eat or drink this as it is: a main dish, a side, a starter, a snack, a drink, "
        "a dessert, a bread, or a dip eaten with bread, chips or vegetables? A raw dough or batter, "
        "a seasoning, a stock, a condiment or a sauce that only goes on or into other food is not. " + _VARIATION
    ),
    "component": (
        "Is this something cooks make to use in or with other dishes: an ingredient or part that other recipes "
        "commonly call for, such as a stock, a sauce, a pastry, hummus, pulled pork or naan, or a condiment, "
        "such as a chutney, a salsa or a pickle? A dish that is only ever eaten as itself, such as a lasagne, "
        "is not, and neither is a dish that merely contains one of these. " + _VARIATION
    ),
}

_CRITERIA = {"yes": "Yes", "no": "No"}

_INPUT = (
    "You are filing a household's recipes. Each question is about one recipe, given as JSON; "
    "answer it yes or no."
)


@dataclass(frozen=True)
class RoleAnswer:
    dish: float  # chance of yes
    component: float
    roles: Tuple[Role, ...]  # in ROLES order, never empty


def roles_from(dish: float, component: float, minimum: float = ROLE_MIN_CHANCE) -> Tuple[Role, ...]:
    """The roles whose chance of yes reaches *minimum*.

    Every recipe has a role, so when neither does the likelier one is given, and Dish
    on a tie.
    """
    chances: Dict[Role, float] = {"dish": dish, "component": component}
    reached = tuple(role for role in ROLES if chances[role] >= minimum)
    if reached:
        return reached
    return ("component",) if component > dish else ("dish",)


def _recipe_json(recipe: Mapping[str, Any]) -> str:
    """The recipe as one JSON object, so its text cannot be taken for the question's."""
    title = str(recipe.get("title") or "")
    lines = raw_body_column(recipe, "ingredient_lines")
    if not any(line.strip() for line in lines):
        raise ValueError(f"judge(): {title!r} has no ingredient lines; leave it out")
    return json.dumps(
        {"title": title, "ingredients": lines, "directions": raw_body_column(recipe, "direction_steps")},
        ensure_ascii=False,
    )


def judge(client: Any, recipes: Sequence[Mapping[str, Any]]) -> List[RoleAnswer]:
    """One Decisions request; one ``RoleAnswer`` per recipe, in the order given.

    Each row has ``title``, ``ingredient_lines`` and ``direction_steps``. A recipe with no
    ingredient lines raises ``ValueError`` before anything is asked: there is too little to
    judge. ``ask``'s errors are the caller's to handle.
    """
    if not recipes:
        return []
    prompts = [
        f"{_QUESTIONS[role]}\nRecipe: {encoded}"
        for encoded in map(_recipe_json, recipes)
        for role in ROLES
    ]
    answers = ask(
        client,
        input=_INPUT,
        questions=choice_questions(prompts, _CRITERIA),
        timeout=ROLES_TIMEOUT_SECS,
        step="roles",
    )
    # The API reports confidence in the answer it chose.
    yes = [confidence if choice == "yes" else 1 - confidence for choice, confidence in answers]
    return [RoleAnswer(dish, component, roles_from(dish, component)) for dish, component in zip(yes[::2], yes[1::2])]
