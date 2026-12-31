"""
recipeparser/core/placing.py — where in a text an extracted recipe stands, and which part of a split text it is of.

A text too long for one call is read in parts that overlap (``io/readers/parts.py``), so a recipe near a cut is in
two of them: whole in one, perhaps torn in the other. Each part owns a stretch of its text, the stretches meet
without overlapping, and a recipe is kept only by the part whose stretch its first ingredient stands in. Where that
is is told by its own lines, which EXTRACT copies; nothing here knows any sign of a book's layout.

The parts do not speak to each other, so two that hold a recipe whole must place it alike, or neither may keep it.
So a recipe is placed where its lines stand closest together, which both see, and never by which of its lines
stand only once: "1 cup flour" may do so in one part and not in the other. Nor is it placed at its middle: one
line that one reply leaves out would move that from a pastry's list to its filling's.
Pure: no I/O.
"""
from __future__ import annotations

import bisect
import logging
import unicodedata
from typing import List, Optional, Sequence, Set, Tuple

from recipeparser.models import RecipeExtraction

log = logging.getLogger(__name__)

#: A line the text does not hold is looked for by its first letters: a copied one can differ at its end (a page
#: number left out, a tidied note).
_FIRST_LETTERS = 30
#: A recipe's lines are looked for within twice their own length, and a headnote's worth more: what stands between
#: them is the book's.
_SPREAD = 2
_HEADNOTE_CHARS = 3_000


def _folded(text: str) -> Tuple[str, List[int]]:
    """
    ``text``'s letters and digits, and each one's place in it. Case, accents, spaces, punctuation and the way a
    figure is typeset are left out ("½" is "1/2", "２" is "2"), since a copied line can differ in any of them.
    """
    letters: List[str] = []
    places: List[int] = []
    for place, char in enumerate(text):
        for letter in unicodedata.normalize("NFKD", char).casefold():
            if letter.isalnum():
                letters.append(letter)
                places.append(place)
    return "".join(letters), places


def _is_spaced(letter: str) -> bool:
    """Whether words of ``letter``'s script are told apart by spaces, as those of scripts with capitals are."""
    return letter.isdigit() or letter.upper() != letter.lower()


class _Text:
    """A text in which a copied line is found."""

    def __init__(self, text: str) -> None:
        self._letters, self._places = _folded(text)

    def places(self, line: str) -> List[int]:
        """Everywhere ``line`` stands in the text, in order."""
        letters, _ = _folded(line)
        return self._places_of(letters) or self._places_of(letters[:_FIRST_LETTERS], is_start=True)

    def _places_of(self, letters: str, is_start: bool = False) -> List[int]:
        found: List[int] = []
        at = self._letters.find(letters) if letters else -1
        while at != -1:
            if not self._parts_a_word(at) and (is_start or not self._parts_a_word(at + len(letters))):
                found.append(self._places[at])
            at = self._letters.find(letters, at + 1)
        return found

    def _parts_a_word(self, at: int) -> bool:
        """Whether the letters before and at ``at`` are of one word or figure: "1 egg" is not in "11 eggs"."""
        if not 0 < at < len(self._letters):
            return False
        apart = self._places[at] - self._places[at - 1]
        return apart == 0 or (apart == 1 and _is_spaced(self._letters[at - 1]) and _is_spaced(self._letters[at]))


def _places(recipe: RecipeExtraction, text: _Text) -> Set[int]:
    """
    Where a recipe stands: at the first of its ingredients, where the most of its lines stand closest together.
    More than one place when that is so in more than one, none when the text holds none of its lines.
    """
    lines = [*recipe.ingredients, *recipe.directions, recipe.name]
    found = [text.places(line) for line in lines]
    reach = _SPREAD * sum(map(len, lines)) + _HEADNOTE_CHARS
    best: Tuple[int, int] = (0, 0)
    places: Set[int] = set()
    for start in {place for of_line in found for place in of_line}:
        near = [_first_within(of_line, start, start + reach) for of_line in found]
        held = [place for place in near if place is not None]
        close = (len(held), start - max(held))
        if close < best:
            continue
        if close > best:
            best, places = close, set()
        foods = [place for place in near[: len(recipe.ingredients)] if place is not None]
        places.add(min(foods or held))
    return places


def _first_within(places: Sequence[int], low: int, high: int) -> Optional[int]:
    at = bisect.bisect_left(places, low)
    return places[at] if at < len(places) and places[at] <= high else None


def owned_recipes(
    recipes: Sequence[RecipeExtraction], dropped: Sequence[str], text: str, own: Tuple[int, int]
) -> Tuple[List[RecipeExtraction], List[str]]:
    """
    The recipes that stand in ``text[own[0]:own[1]]``, and those of the ``dropped`` titles that do. One that may
    stand there is kept, and so is one found nowhere: a recipe imported twice is seen, one that is lost is not.
    """
    searched = _Text(text)

    def is_own(recipe: RecipeExtraction) -> bool:
        places = _places(recipe, searched)
        if not places:
            log.warning("Where %r stands in its part could not be told; it is kept.", recipe.name)
        elif not any(own[0] <= place < own[1] for place in places):
            log.info("%r stands in a neighbouring part, which gives it.", recipe.name)
            return False
        return True

    titles = [title for title in dropped if is_own(RecipeExtraction(name=title, ingredients=[], directions=[]))]
    return [recipe for recipe in recipes if is_own(recipe)], titles
