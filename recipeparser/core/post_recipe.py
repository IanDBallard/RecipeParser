"""Whether a post's recipe is complete, and whether a linked page's recipe is the post's dish: rules 5 and 6
of docs/superpowers/specs/2026-12-29-social-post-links-design.md. Pure: no I/O, no model.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterator, List, Optional, Pattern, Sequence, Tuple

from recipeparser import config
from recipeparser.core.headings import is_bold_heading
from recipeparser.core.markdown_links import BALANCED_TARGET
from recipeparser.core.markdown_links import links as markdown_links
from recipeparser.models import RecipeExtraction
from recipeparser.shopping_words import plain_words, same_word

# Rule 6's whole list: words that name no dish.
_FILLER = frozenset(
    "the a an and of for in on with to is my our your this it i you so or at from by no "
    "easy best quick simple perfect homemade recipe recipes video how make".split()
)
_HASHTAG = re.compile(r"#(\w+)")

# An address goes up to a space, quote or bracket, but may hold balanced round brackets ("soup_(easy)") that hold
# no address of their own. A straight apostrophe may stand inside one.
_SIGN = r"[^\s\"“”<>()\[\]{}]"
_TO_ITS_END = rf"{_SIGN}++(?:\((?:(?!https?://){_SIGN})*+\){_SIGN}*+)*+"
#: An http(s) address: the only kind that is a link.
ADDRESS: Pattern[str] = re.compile(rf"https?://{_TO_ITS_END}", re.IGNORECASE)
# One written without its http:// too, which is no link but is no word either.
_ANY_ADDRESS = re.compile(rf"(?:https?://|(?<![\w.-])www\.){_TO_ITS_END}", re.IGNORECASE)
# A Markdown label that is itself an address, often cut short. In running text a bare "soup.It" is two words.
_ADDRESS_LABEL = re.compile(r"(?:https?://|www\.)\S*|[\w-]+(?:\.[\w-]+)+(?:/\S*|\.*|…)", re.IGNORECASE)
# What is left of an address that a bracket cut, up to a space or the next address.
_CUT_OFF = re.compile(r"[<>()\[\]{}](?:(?!https?://)\S)*+", re.IGNORECASE)
_CUT_OFF_TARGET = re.compile(r"(?:(?!https?://)[^\s\[])++", re.IGNORECASE)
_ENCLOSED = frozenset({"()", "[]", "{}", "<>"})


def written(text: str, address: Pattern[str] = ADDRESS) -> Iterator[Tuple[str, Optional[str]]]:
    """The text in order, as words and the address written after them, if any.

    A Markdown link gives its label and its target. A label that is itself an address holds no words, nor does what
    a bracket cut off an address. A picture's own address is no link, and its label no words.
    """
    pos = 0
    for link in markdown_links(text, target=BALANCED_TARGET):
        # The label starts at the innermost bracket: a stray "[" far before it must not swallow what stands between.
        opened = text.rindex("[", link.start, link.start + 1 + len(link.label))
        yield from _bare(text[pos:opened], address)
        pos = link.end
        if link.target.count("(") > link.target.count(")"):  # cut at its first ")"
            cut_off = _CUT_OFF_TARGET.match(text, pos)
            pos = cut_off.end() if cut_off else pos
        if text[max(opened - 1, 0):opened] == "!":
            continue
        label = text[opened + 1:link.start + 1 + len(link.label)].strip()
        words = "" if _ADDRESS_LABEL.fullmatch(label) else " ".join(words for words, _ in _bare(label, address))
        target = ADDRESS.match(link.target.strip())
        yield words, target[0] if target else None
    yield from _bare(text[pos:], address)


def _bare(text: str, address: Pattern[str]) -> Iterator[Tuple[str, Optional[str]]]:
    pos = 0
    while match := address.search(text, pos):
        start, end = match.span()
        yield text[pos:start], match[0]
        cut_off = _CUT_OFF.match(text, end)
        # One in brackets of its own, "(https://…)", was not cut: what follows it is the author's.
        pos = cut_off.end() if cut_off and text[max(start - 1, 0):start] + text[end] not in _ENCLOSED else end
    yield text[pos:], None


def without_addresses(text: str) -> str:
    """The text with a space where each address stood, and each Markdown link as its label."""
    return " ".join(words for words, _ in written(text, _ANY_ADDRESS))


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
