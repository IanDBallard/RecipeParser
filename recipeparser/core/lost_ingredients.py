"""
recipeparser/core/lost_ingredients.py — the ingredient lines a page states and its text came without.

The page reader can drop part of an ingredient list without a word, a whole sub-list of it at a time, and the recipe
then looks complete (a tapioca pudding came without its tapioca, 2026-12-31). A page that states its recipe in JSON-LD
gives each line as it is written, so a lost one is copied from there: no model is asked. A line is lost only when the
recipe has nothing like it; in doubt nothing is added. Pure: no I/O.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from typing import Dict, FrozenSet, Iterable, List, Sequence, Set, Tuple

from recipeparser import config
from recipeparser.core.fat_tokens import QUANTITY_VOCABULARY
from recipeparser.core.headings import heading_shape, is_bold_heading
from recipeparser.core.models import StatedIngredients
from recipeparser.core.post_recipe import telling_words
from recipeparser.core.recipe_words import words_of
from recipeparser.models import RecipeExtraction
from recipeparser.shopping_words import plain_words, same_word

logger = logging.getLogger(__name__)

# How much, how it is cut or how good it is: words that name no food.
_NO_FOOD = QUANTITY_VOCABULARY | frozenset(
    "fresh freshly dried ground whole chopped sliced grated shredded minced diced finely thinly peeled each per "
    "with for in into on taste optional needed more".split()
)
# More is no recipe's list, and each line is compared with each of the recipe's.
_MAX_LINES = 200
_FIGURE = re.compile(r"\d+")


def with_lost_ingredients(
    recipes: Sequence[RecipeExtraction], stated: Sequence[StatedIngredients], *, only_one: bool = True
) -> List[RecipeExtraction]:
    """``recipes``, each with the lines its page states for it and it lacks, in the page's order.

    ``only_one`` False says the text held others that were dropped, so a lone one here is not the page's only one.
    """
    alone = only_one and len(recipes) == 1
    return [_completed(recipe, _list_of(recipe, recipes, stated, alone)) for recipe in recipes]


def food_lines(lines: Iterable[str]) -> List[str]:
    return [line for line in lines if line.strip() and not is_bold_heading(line)]


def same_name(name: str, other: str) -> bool:
    """Whether two names have the same telling words, so a variation is never its base recipe."""
    words = set(telling_words(name))
    return bool(words) and words == set(telling_words(other))


def same_ingredients(lines: Sequence[str], others: Sequence[str]) -> bool:
    """Whether ``others`` hold three quarters of the words of ``lines``, or more."""
    words = words_of("\n".join(food_lines(lines)))
    return bool(words) and 4 * len(words & words_of("\n".join(others))) >= 3 * len(words)


def _list_of(
    recipe: RecipeExtraction, recipes: Sequence[RecipeExtraction], stated: Sequence[StatedIngredients], alone: bool
) -> Tuple[str, ...]:
    """The lines the page states for ``recipe``: under its name, or as the only recipe of the page; else none."""
    named = [one for one in stated if same_name(recipe.name, one.name)]
    if not named and alone:
        named = list(stated)
    if len(named) != 1 or sum(same_name(recipe.name, one.name) for one in recipes) > 1:
        return ()
    if len(named[0].lines) > _MAX_LINES:
        logger.info("The page states %d ingredient lines for %r: not compared.", len(named[0].lines), recipe.name)
        return ()
    return named[0].lines if same_ingredients(recipe.ingredients, named[0].lines) else ()


def _completed(recipe: RecipeExtraction, stated: Sequence[str]) -> RecipeExtraction:
    has = recipe.ingredients
    pairs = _pairs(stated, has)
    taken = {place: at for at, place in pairs.items()}
    # What each of the recipe's lines names beyond the stated line it is.
    beyond = [_without(_foods(line), _foods(stated[taken[place]]) if place in taken else frozenset())
              for place, line in enumerate(has)]
    lost = _lost(stated, has, pairs, beyond)
    if not lost:
        return recipe
    logger.warning("The text of %r lacked %d ingredient line(s) its page states: they were added.",
                   recipe.name, len(lost))
    added: Dict[int, List[str]] = {}
    place = -1  # the recipe's line that the last stated one is; -1 above them all
    for at, line in enumerate(stated):
        place = pairs.get(at, place)
        if at in lost:
            added.setdefault(place, []).append(line)
    lines = list(added.get(-1, []))
    for place, line in enumerate(has):
        lines += [line, *added.get(place, [])]
    return recipe.model_copy(update={"ingredients": lines})


def _lost(
    stated: Sequence[str], has: Sequence[str], pairs: Dict[int, int], beyond: Sequence[FrozenSet[str]]
) -> Set[int]:
    """Which of the stated lines the recipe lacks, by their place."""
    other_foods: Set[int] = set()
    other_uses: Set[int] = set()
    for at, line in enumerate(stated):
        foods = _foods(line)
        # "Salt & pepper" holds the stated "Black pepper" too, though it is already paired with "Salt".
        if at in pairs or not foods or heading_shape(line) == "heading" or any(_shared(foods, b) for b in beyond):
            continue
        same = [other for other in has if not _without(foods, _foods(other))]
        if not same:
            other_foods.add(at)
        elif not any(_figures(line) <= _figures(other) for other in same):
            other_uses.add(at)
    # Half of the foods again with other amounts is the list stated in both measures, not a food used twice.
    lost = other_foods if 2 * len(other_uses) >= len(pairs) else other_foods | other_uses
    # A page may state its tools among its ingredients: few of those have a figure.
    measured = sum(any(c.isnumeric() for c in stated[at]) for at in lost)
    return lost if measured >= config.POST_MIN_MEASURED_SHARE * len(lost) else set()


def _pairs(stated: Sequence[str], has: Sequence[str]) -> Dict[int, int]:
    """Which of the recipe's lines each stated line is, the likest first; each is used once."""
    scored = []
    for at, line in enumerate(stated):
        for place, other in enumerate(has):
            if _shared(_foods(line), _foods(other)):
                one, two = _signs(line), _signs(other)
                scored.append((-len(one & two) / len(one | two), abs(at - place), at, place))
    pairs: Dict[int, int] = {}
    used: Set[int] = set()
    for _, _, at, place in sorted(scored):
        if at not in pairs and place not in used:
            pairs[at] = place
            used.add(place)
    return pairs


def _signs(line: str) -> FrozenSet[str]:
    """The words and figures of a line, by which one is likened to another."""
    return frozenset(plain_words(line)) | _figures(line)


def _figures(line: str) -> FrozenSet[str]:
    return frozenset(_FIGURE.findall(unicodedata.normalize("NFKC", line)))


def _foods(line: str) -> FrozenSet[str]:
    return frozenset(word for word in plain_words(line) if len(word) > 1 and word not in _NO_FOOD)


def _shared(words: FrozenSet[str], others: FrozenSet[str]) -> bool:
    return any(_in(word, others) for word in words)


def _without(words: FrozenSet[str], others: FrozenSet[str]) -> FrozenSet[str]:
    return frozenset(word for word in words if not _in(word, others))


def _in(word: str, words: FrozenSet[str]) -> bool:
    return any(same_word(word, other) for other in words)
