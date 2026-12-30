"""Whether a classified food is in its recipe line's own words (Cayenne batch 94, F-911).

In a long call with many known foods the classifier grabs a nearby one: cloves came back as
allspice, clementines as oranges, beef stock as chicken broth (2026-11-29). Every wrong food of
that call shared no word with its line. Pure: no I/O, no model.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List

# How a food is kept, cut or sized says nothing about which food it is, and joining words are in every line.
_NOT_THE_FOOD = frozenset(
    "fresh dried ground whole large small medium chopped sliced grated shredded minced diced "
    "and or of the a with to".split()
)
_WORD_RE = re.compile(r"[^\W\d_]+")
# Letters with no decomposition of their own (casefold already makes ß "ss"), and apostrophes, which join
# a word rather than end it: the "s" of "goat's" is no word to share.
_LETTERS = str.maketrans({
    "œ": "oe", "æ": "ae", "ø": "o", "ł": "l", "đ": "d", "ı": "i", "'": "", "\u2019": "",
})


def plain_words(text: str) -> List[str]:
    """The words of the text in lower case, without digits, accents or apostrophes."""
    plain = unicodedata.normalize("NFKD", text.casefold().translate(_LETTERS))
    return _WORD_RE.findall("".join(c for c in plain if not unicodedata.combining(c)))


def _forms(word: str) -> set[str]:
    """The word and what it may be the plural of; two words are the same when their forms meet."""
    forms = {word}
    if word.endswith("s"):
        forms.add(word[:-1])
    if word.endswith("es"):
        forms.add(word[:-2])
    if word.endswith("ies"):
        forms.add(word[:-3] + "y")
    if word.endswith("ves"):
        forms.update((word[:-3] + "f", word[:-3] + "fe"))
    return forms


def same_word(a: str, b: str) -> bool:
    """True when two plain words are equal or one may be the plural of the other."""
    return not _forms(a).isdisjoint(_forms(b))


def _share_a_compound(food: List[str], line: List[str]) -> bool:
    """"corn flour" beside "cornflour", either way round; never a word inside another ("egg", "eggplant")."""
    if len(food) > 1 and any(same_word("".join(food), w) for w in line):
        return True
    pairs = ["".join(pair) for pair in zip(line, line[1:], strict=False)]
    return any(same_word(f, p) for f in food for p in pairs)


def shares_a_word(food: str, *texts: str) -> bool:
    """True when a word that names *food* is in one of *texts*: plurals, accents and compounds aside."""
    food_words = plain_words(food)
    naming = [w for w in food_words if w not in _NOT_THE_FOOD]
    for text in texts:
        line = plain_words(text)
        if any(same_word(f, w) for f in naming for w in line if w not in _NOT_THE_FOOD):
            return True
        if _share_a_compound(food_words, line):
            return True
    return False


def same_food(a: str, b: str) -> bool:
    """True when two answers name one food, word for word, plurals and accents aside."""
    one, two = plain_words(a), plain_words(b)
    return bool(one) and len(one) == len(two) and all(same_word(x, y) for x, y in zip(one, two, strict=True))


def own_words(name: str) -> str:
    """The line's own name for its food, up to the first comma or bracket; '' only for a blank name."""
    whole = name.strip().lower()
    return re.split(r"[,(]", whole, maxsplit=1)[0].strip() or whole
