"""Whether a post's recipe is complete, and whether a linked page's recipe is the post's dish: rules 5 and 6
of docs/superpowers/specs/2026-12-29-social-post-links-design.md. Pure: no I/O, no model.
"""
from __future__ import annotations

import re
import unicodedata
from typing import List, Optional, Pattern, Sequence

from recipeparser import config
from recipeparser.core.headings import is_bold_heading
from recipeparser.models import RecipeExtraction
from recipeparser.shopping_words import plain_words, same_word

# Rule 6's whole list: words that name no dish.
_FILLER = frozenset(
    "the a an and of for in on with to is my our your this it i you so or at from by no "
    "easy best quick simple perfect homemade recipe recipes video how make".split()
)
_HASHTAG = re.compile(r"#(\w+)")

# An http(s) address, up to a space, quote or bracket. A straight apostrophe may stand inside an address.
ADDRESS: Pattern[str] = re.compile(r"https?://[^\s\"“”<>()\[\]{}]+", re.IGNORECASE)


def without_addresses(text: str) -> str:
    """The text with a space where each address stood."""
    return ADDRESS.sub(" ", text)


def words_in_post(text: str) -> List[str]:
    """The plain words of the text, with styled letters read as ordinary ones."""
    return plain_words(unicodedata.normalize("NFKC", text))


def telling_words(text: str) -> List[str]:
    """The words that tell which dish it is: no filler, each once, in order."""
    return [word for word in dict.fromkeys(words_in_post(text)) if word not in _FILLER]


def is_complete(recipe: RecipeExtraction) -> bool:
    """Rule 5: enough ingredients, enough of them with a figure, and a method. Headings and blank lines never count."""
    ingredients = _lines(recipe.ingredients)
    steps = _lines(recipe.directions)
    if len(ingredients) < config.POST_MIN_INGREDIENTS:
        return False
    measured = sum(any(c.isnumeric() for c in line) for line in ingredients)
    if measured / len(ingredients) < config.POST_MIN_MEASURED_SHARE:
        return False
    return len(steps) >= config.POST_MIN_STEPS or any(
        len(step.split()) >= config.POST_MIN_STEP_WORDS for step in steps
    )


def is_same_dish(name: str, post_text: str) -> bool:
    """Rule 6: every telling word of the name stands in the post, or one hashtag holds them all joined in order."""
    telling = telling_words(name)
    if not telling:
        return False
    text = without_addresses(post_text)
    in_post = set(words_in_post(text))
    if all(any(same_word(word, other) for other in in_post) for word in telling):
        return True
    if len(telling) < 2:
        return False
    joined = ("".join(telling), "".join(words_in_post(name)))
    hashtags = ["".join(plain_words(tag)) for tag in _HASHTAG.findall(unicodedata.normalize("NFKC", text))]
    return any(name_joined in tag for tag in hashtags for name_joined in joined)


def best_match(recipes: Sequence[RecipeExtraction], post_text: str) -> Optional[RecipeExtraction]:
    """The complete recipe of the post's dish with the most telling words; of equals, the first on the page."""
    matches = [r for r in recipes if is_complete(r) and is_same_dish(r.name, post_text)]
    return max(matches, key=lambda r: len(telling_words(r.name)), default=None)


def _lines(entries: Sequence[str]) -> List[str]:
    return [entry for entry in entries if entry.strip() and not is_bold_heading(entry)]
