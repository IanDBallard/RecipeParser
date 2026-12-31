"""
recipeparser/core/lost_ingredients.py — the ingredient lines a page states and its text came without.

The page reader can drop part of an ingredient list without a word, a whole sub-list of it at a time, and the recipe
then looks complete (a tapioca pudding came without its tapioca, 2026-12-31). A page that states its recipe in JSON-LD
gives each line as it is written, so a lost one is copied from there: no model is asked.

A wrong or doubled ingredient is worse than a missing one, so a line is lost only when three things hold: the text has
no such line (one it has was left out by extraction: a tool, a note, another recipe's), the recipe has nothing like it,
and the lists agree on the rest. Pure: no I/O.
"""
from __future__ import annotations

import logging
from typing import Dict, FrozenSet, Iterable, List, NamedTuple, Sequence, Set, Tuple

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
    return [_completed(recipe, _list_of(recipe, recipes, stated, alone), text, conv) for recipe in recipes]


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
    if len(named[0].lines) > _MAX_LINES or sum(map(len, named[0].lines)) > _MAX_CHARACTERS:
        logger.info("The page states %d ingredient lines for %r: not compared.", len(named[0].lines), recipe.name)
        return ()
    return named[0].lines if same_ingredients(recipe.ingredients, named[0].lines) else ()


def _completed(recipe: RecipeExtraction, stated: Sequence[str], text: str, conv: Convention) -> RecipeExtraction:
    if not stated:
        return recipe
    has = [_NOTHING if _is_heading(line) else _read(line, conv) for line in recipe.ingredients]
    says = [_NOTHING if _is_heading(line) else _read(line, conv) for line in stated]
    pairs = _pairs(says, has)
    lost = _lost(says, has, pairs)
    lost = {at for at in lost if not _holds(text, says[at], conv)} if lost else lost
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
    unpaired = [at for at, line in enumerate(says) if line.foods and at not in pairs]
    again = [at for at in unpaired if any(_all_in(says[at].foods, line.foods) for line in has)]
    if 2 * len(again) >= len(pairs):  # the list in both measures, not a food or two used twice
        unpaired = [at for at in unpaired if at not in again]
    lost = set()
    for at in unpaired:
        line = says[at]
        # A line that holds two ("Salt & pepper"), a total and its portions, an egg and its parts.
        if any(_shared(line.foods, other.foods) for other in unlike):
            continue
        if any(_all_in(line.foods, other.foods) and line.amounts <= other.amounts for other in has):
            continue
        lost.add(at)
    return lost


def _agree(line: _Line, other: _Line) -> bool:
    """Whether two lines say the same, though one may say more: "1 onion" and "1 large onion (see note 2)"."""
    foods = _all_in(other.foods, line.foods) or _all_in(line.foods, other.foods)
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


def _holds(text: str, line: _Line, conv: Convention) -> bool:
    """Whether a line of ``text`` is ``line``, or two that follow each other: some pages part the amount from the food.

    A step that tells what to do with it is longer, and is not. A link can stand against the word before it.
    """
    before = _NOTHING
    for written in text.splitlines():
        shown = _read(replace_links(written, lambda link: f" {link.label} "), conv)
        if not shown.words and not shown.amounts:
            continue
        both = _Line(before.foods | shown.foods, before.amounts | shown.amounts, before.words + shown.words)
        if any(one.words <= 2 * line.words + 4 and _all_in(line.foods, one.foods) and line.amounts <= one.amounts
               for one in (shown, both)):
            return True
        before = shown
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


def _all_in(words: FrozenSet[str], others: FrozenSet[str]) -> bool:
    return all(_in(word, others) for word in words)


def _in(word: str, words: FrozenSet[str]) -> bool:
    return word in words or any(same_word(word, other) for other in words)
