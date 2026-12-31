"""
recipeparser/core/lost_ingredients.py — the ingredient lines a page states and its text came without.

The page reader can drop part of an ingredient list without a word, a whole sub-list of it at a time, and the recipe
then looks complete (a tapioca pudding came without its tapioca, 2026-12-31). A page that states its recipe in JSON-LD
gives each line as it is written, so a lost one is copied from there: no model is asked.

A wrong or doubled ingredient is worse than a missing one, so a line is lost only when three things hold: the text has
no such line (one it has was left out by extraction: a tool, a note, another recipe's), the recipe has nothing like it,
and the lists agree on the rest.

An amount can be lost alone: the list lost the line, and extraction took the food's name from a step. A line without an
amount is given the one the page states for that food (``_with_amounts``). Pure: no I/O.
"""
from __future__ import annotations

import functools
import logging
from typing import Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Sequence, Set, Tuple

from recipeparser import config
from recipeparser.core.convention import Convention
from recipeparser.core.fat_tokens import QUANTITY_VOCABULARY
from recipeparser.core.headings import heading_shape, is_bold_heading
from recipeparser.core.markdown_links import replace_links
from recipeparser.core.models import StatedIngredients
from recipeparser.core.numbers import written_values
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
_MAX_CHARACTERS = 20_000


class _Line(NamedTuple):
    """What an ingredient line says: the words that name its food, its numbers by value, and how many words it has."""

    foods: FrozenSet[str]
    amounts: FrozenSet[float]
    words: int


def with_lost_ingredients(
    recipes: Sequence[RecipeExtraction], stated: Sequence[StatedIngredients], text: str, conv: Convention,
    *, only_one: bool,
) -> List[RecipeExtraction]:
    """``recipes``, taken from ``text``, each with the lines its page states for it and its text lost, in their place.

    ``conv`` is how the page writes its figures. ``only_one`` False says the text held other recipes that were
    dropped, so a lone one here is not the page's only one.
    """
    alone = only_one and len(recipes) == 1
    recipes = list(recipes)
    rows = functools.cache(lambda: _rows(text, conv))  # read once, and only when a line may be lost
    lists = [_list_of(recipe, recipes, stated, alone) for recipe in recipes]
    # A dish before its parts: an amount it takes is no longer theirs.
    for at in sorted(range(len(recipes)), key=lambda at: not lists[at]):
        others = [line for other in recipes if other is not recipes[at] for line in other.ingredients]
        lines = lists[at] or _list_of_the_whole(recipes[at], stated, conv)
        recipes[at] = _with_amounts(recipes[at], lines, others, rows, conv, part=not lists[at])
    result = []
    for recipe in recipes:
        others = [line for other in recipes if other is not recipe for line in other.ingredients]
        result.append(_completed(recipe, _list_of(recipe, recipes, stated, alone), others, rows, conv))
    return result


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
    if len(named) != 1 or sum(same_name(recipe.name, one.name) for one in recipes) > 1 or _too_long(named[0]):
        return ()
    return named[0].lines if same_ingredients(recipe.ingredients, named[0].lines) else ()


def _list_of_the_whole(
    recipe: RecipeExtraction, stated: Sequence[StatedIngredients], conv: Convention
) -> Tuple[str, ...]:
    """The lines of the one stated dish that ``recipe`` is a part of, by its name and its amounts; else none.

    A page can state one recipe that is taken as two: how to cook the pearls, and the pudding made of them.
    """
    words = set(telling_words(recipe.name))
    wholes = [one for one in stated if words and words < set(telling_words(one.name))]
    if len(wholes) != 1 or any(same_name(recipe.name, one.name) for one in stated) or _too_long(wholes[0]):
        return ()
    says = [_read(line, conv) for line in wholes[0].lines]
    measured = [line for line in (_read(line, conv) for line in recipe.ingredients) if line.foods and line.amounts]
    same = sum(any(_shared(line.foods, one.foods) and _agree(line, one) for one in says) for line in measured)
    return wholes[0].lines if measured and 2 * same >= len(measured) else ()


def _too_long(stated: StatedIngredients) -> bool:
    if len(stated.lines) <= _MAX_LINES and sum(map(len, stated.lines)) <= _MAX_CHARACTERS:
        return False
    logger.info("The page states %d ingredient lines for %r: not compared.", len(stated.lines), stated.name)
    return True


def _with_amounts(
    recipe: RecipeExtraction, stated: Sequence[str], others: Sequence[str], rows: Callable[[], List[_Line]],
    conv: Convention, *, part: bool,
) -> RecipeExtraction:
    """``recipe``, a line that names a food and no amount replaced by the page's line for it, where the text lost that.

    Only where one stated line names the food, it names no other, and it says all that the recipe's line does. Where
    another line of the recipe names the food too, the page does not say whose the amount is. A food that ``others``,
    the page's other recipes, have an amount of is theirs, and so is one they name where this is ``part`` of a dish.
    """
    if not stated:
        return recipe
    says = [_read(line, conv) for line in stated]
    has = [_NOTHING if _is_heading(line) else _read(line, conv) for line in recipe.ingredients]
    found: Dict[int, int] = {}
    for place, bare in enumerate(has):
        if not bare.foods or bare.amounts:
            continue
        naming = [at for at, line in enumerate(says) if _all_in(bare.foods, line.foods)]
        if len(naming) != 1:
            continue
        [at] = naming
        said = frozenset(plain_words(stated[at]))
        if (says[at].amounts and _all_in(says[at].foods, bare.foods)
                and _all_in(frozenset(plain_words(recipe.ingredients[place])), said)
                and not any(_all_in(bare.foods, line.foods) and (line.amounts or _all_in(line.foods, bare.foods))
                            for other, line in enumerate(has) if other != place)):
            found[place] = at
    if not found:
        return recipe
    theirs = [_read(line, conv) for line in others]
    found = {place: at for place, at in found.items() if not any(
        _all_in(says[at].foods, line.foods) and (line.amounts or (part and _all_in(line.foods, says[at].foods)))
        for line in theirs) and not _holds(rows(), says[at], apart=True)}
    if not found:
        return recipe
    logger.warning("The text of %r lacked %d amount(s) its page states: they were added.", recipe.name, len(found))
    lines = [stated[found[place]] if place in found else line for place, line in enumerate(recipe.ingredients)]
    return recipe.model_copy(update={"ingredients": lines})


def _completed(
    recipe: RecipeExtraction, stated: Sequence[str], others: Sequence[str], rows: Callable[[], List[_Line]],
    conv: Convention,
) -> RecipeExtraction:
    if not stated:
        return recipe
    has = [_NOTHING if _is_heading(line) else _read(line, conv) for line in recipe.ingredients]
    says = [_NOTHING if _is_heading(line) else _read(line, conv) for line in stated]
    pairs = _pairs(says, has)
    lost = _lost(says, has, pairs)
    if lost:  # what another recipe of the page has is its own: a frosting beside its cake
        elsewhere = [_read(line, conv).foods for line in others]
        lost = {at for at in lost if not any(_all_in(says[at].foods, foods) for foods in elsewhere)
                and not _holds(rows(), says[at])}
    # A page may state its tools among its ingredients: few of those have a figure.
    if not lost or sum(bool(says[at].amounts) for at in lost) < config.POST_MIN_MEASURED_SHARE * len(lost):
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
    for place, line in enumerate(recipe.ingredients):
        lines += [line, *added.get(place, [])]
    return recipe.model_copy(update={"ingredients": lines})


def _lost(says: Sequence[_Line], has: Sequence[_Line], pairs: Dict[int, int]) -> Set[int]:
    """Which of the stated lines the recipe has nothing like, by their place; none when the lists disagree."""
    of = {place: at for at, place in pairs.items()}
    if any(line.foods and line.amounts and place not in of for place, line in enumerate(has)):
        return set()  # the page may state that line too, in words of its own: "4 green onions", "4 Tomate(n)"
    unlike = [line for place, line in enumerate(has) if place in of and not _agree(line, says[of[place]])]
    # What a line names beyond the stated one it is: "Salt & pepper", beside a stated "Salt" and a "Pepper".
    beyond = [_without(line.foods, says[of[place]].foods) for place, line in enumerate(has) if place in of]
    unpaired = [at for at, line in enumerate(says) if line.foods and at not in pairs]
    again = [at for at in unpaired if any(_all_in(says[at].foods, line.foods) for line in has)]
    if 2 * len(again) >= len(pairs):  # the list in both measures, not a food or two used twice
        unpaired = [at for at in unpaired if at not in again]
    lost = set()
    for at in unpaired:
        line = says[at]
        # A total and its portions, an egg and its parts.
        if any(_shared(line.foods, other.foods) for other in unlike) or any(_shared(line.foods, b) for b in beyond):
            continue
        if any(_all_in(line.foods, other.foods) and line.amounts <= other.amounts for other in has):
            continue
        lost.add(at)
    return lost


def _agree(line: _Line, other: _Line) -> bool:
    """Whether two lines say the same, though one may say more: "1 onion" and "1 large onion (see note 2)"."""
    foods = _all_in(other.foods, line.foods) or _all_in(line.foods, other.foods)
    if bool(line.amounts) != bool(other.amounts):
        return False
    return foods and (line.amounts <= other.amounts or other.amounts <= line.amounts)


def _pairs(says: Sequence[_Line], has: Sequence[_Line]) -> Dict[int, int]:
    """Which of the recipe's lines each stated line is, the likest first; each is used once."""
    scored = []
    for at, line in enumerate(says):
        for place, other in enumerate(has):
            if _shared(line.foods, other.foods):
                foods = sum(_in(word, other.foods) for word in line.foods)
                alike = (foods + len(line.amounts & other.amounts)) / (
                    len(line.foods) + len(other.foods) - foods + len(line.amounts | other.amounts))
                scored.append((-alike, abs(at - place), at, place))
    pairs: Dict[int, int] = {}
    used: Set[int] = set()
    for _, _, at, place in sorted(scored):
        if at not in pairs and place not in used:
            pairs[at] = place
            used.add(place)
    return pairs


def _rows(text: str, conv: Convention) -> List[_Line]:
    """The lines of ``text`` that say anything. A link can stand against the word before it: "1 tsp[vanilla](…)"."""
    read = (_read(replace_links(line, lambda link: f" {link.label} "), conv) for line in text.splitlines())
    return [line for line in read if line.words or line.amounts]


def _holds(rows: Sequence[_Line], line: _Line, *, apart: bool = False) -> bool:
    """Whether a line of the text is ``line``, or up to three in a row: some pages part amount, unit and food.

    A step that tells what to do with it is longer, and is not. ``apart``: rows in a row that name another food are
    not it either, so the 1 of "1 tsp salt" is not the amount of the "coriander" below it.
    """
    row: List[_Line] = []
    for shown in rows:
        row = [shown, *row[:2]]
        joined = _NOTHING
        for back, part in enumerate(row):
            joined = _Line(joined.foods | part.foods, joined.amounts | part.amounts, joined.words + part.words)
            if joined.words > 2 * line.words + 4 or (apart and back and not _all_in(joined.foods, line.foods)):
                break
            if _all_in(line.foods, joined.foods) and line.amounts <= joined.amounts:
                return True
    return False


def _is_heading(line: str) -> bool:
    return is_bold_heading(line) or heading_shape(line) == "heading"


def _read(line: str, conv: Convention) -> _Line:
    words = plain_words(line)
    foods = frozenset(word for word in words if len(word) > 1 and word not in _NO_FOOD)
    return _Line(foods, frozenset(round(value, 2) for value in written_values(line, conv)), len(words))


_NOTHING = _Line(frozenset(), frozenset(), 0)


def _shared(words: FrozenSet[str], others: FrozenSet[str]) -> bool:
    return any(_in(word, others) for word in words)


def _without(words: FrozenSet[str], others: FrozenSet[str]) -> FrozenSet[str]:
    return frozenset(word for word in words if not _in(word, others))


def _all_in(words: FrozenSet[str], others: FrozenSet[str]) -> bool:
    return all(_in(word, others) for word in words)


def _in(word: str, words: FrozenSet[str]) -> bool:
    return word in words or any(same_word(word, other) for other in words)
