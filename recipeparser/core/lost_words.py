"""
recipeparser/core/lost_words.py — a token that holds its use where its words belong gets the words back.

The model sometimes writes ``{{ing_01|all}}`` for ``{{ing_01|flour|all}}``, so that "Combine all ingredients in a
bowl" is read as "Combine all, all and all in a bowl" (Cayenne F-1163). The step has lost its words; the recipe's
own directions still have them. The step and its source are lined up word by word, and what the source has between
the words on each side of such a token takes the token's place: "all ingredients", a food's name, or nothing.

REFINE runs this on every import, and ``scripts/backfill_lost_words.py`` ran it over the stored recipes. Pure: no I/O.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from recipeparser.core.fat_tokens import (
    QUANTITY_WORDS,
    TOKEN_RE,
    fold,
    ingredient_token,
    is_special_id,
    names_no_ingredient,
    parse_use,
    strip_fat_tokens,
)
from recipeparser.core.recipe_words import INGREDIENTS_WORDS, words_in
from recipeparser.models import StructuredIngredient, TokenizedDirection

_KEYWORDS = ("all", "rest", "none")
_WORD_RE = re.compile(r"\w+|[^\w\s]")
#: What may stand between the tokens of one run, besides marks.
_JOINING = frozenset(("and", "or"))
#: Words that do not say which food is meant.
_SMALL_WORDS = frozenset("a an the and or of for with in to from".split())
#: How much of a step, besides the lost words, its source must have for the two to be the same step.
_SAME_STEP = 2 / 3
_SENTENCE_END = re.compile(r"[.!?](?:\s|$)")
_NEXT_WORD = re.compile(r"\s*(\w+)")
_LONGEST_NAME = 4


class Restored(NamedTuple):
    directions: List[TokenizedDirection]
    restored: List[Tuple[str, str]]  # what the step said, and the source's words now in its place
    left: int  # steps with a lost word that could not be lined up with the source


class _Word(NamedTuple):
    text: str  # folded and lower case; a lost word is unlike every other
    start: int
    end: int
    token: Optional["re.Match[str]"] = None  # the token whose words are lost
    inside: bool = False  # in a token, and not its last word: the text cannot be cut after it


def holds_its_use(match: "re.Match[str]") -> bool:
    """Whether a token's words are a bare "all", "rest" or "none"."""
    return not is_special_id(match[1]) and match[2].strip().lower() in _KEYWORDS


def _plain_words(text: str, offset: int = 0) -> List[_Word]:
    return [_Word(m[0].lower(), offset + m.start(), offset + m.end()) for m in _WORD_RE.finditer(fold(text))]


def _step_words(text: str) -> List[_Word]:
    """The step's words, each with its place in ``text``; a token's first and last word reach to its braces."""
    words: List[_Word] = []
    last = 0
    for match in TOKEN_RE.finditer(text):
        words += _plain_words(text[last:match.start()], last)
        last = match.end()
        if holds_its_use(match):
            words.append(_Word(f"\0{match.start()}", match.start(), match.end(), match))
            continue
        own = _plain_words(match[2])
        words += [
            _Word(w.text, match.start(), match.end(), inside=n < len(own) - 1) for n, w in enumerate(own)
        ]
    return words + _plain_words(text[last:], last)


def _is_word(word: _Word) -> bool:
    """Whether this is one of the step's own words: not a lost one, a mark, or an "and" that may join lost ones."""
    return word.token is None and word.text[0].isalnum() and word.text not in _JOINING


def _source_step(step: List[_Word], source: Sequence[str]) -> Optional[Tuple[str, List[_Word], "SequenceMatcher[str]"]]:
    """The source step that has most of the step's other words, or None when none has enough of them."""
    wanted = sum(_is_word(w) for w in step)
    best: Optional[Tuple[Tuple[float, float], str, List[_Word], "SequenceMatcher[str]"]] = None
    for text in source:
        words = _plain_words(text)
        lined_up = SequenceMatcher(None, [w.text for w in step], [w.text for w in words], autojunk=False)
        found = sum(_is_word(step[a + n]) for a, _, size in lined_up.get_matching_blocks() for n in range(size))
        score = (found / wanted if wanted else 0.0, lined_up.ratio())
        if best is None or score > best[0]:
            best = (score, text, words, lined_up)
    return best[1:] if best is not None and best[0][0] >= _SAME_STEP else None


def _same_food_word(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return long in (short, short + "s", short + "es", short[:-1] + "ies")


def _in_name(word: str, name: str) -> bool:
    return any(_same_food_word(word, own) for own in words_in(name))


def _names_line(words: str, name: str) -> bool:
    """Whether ``words`` are a name for the one ingredient ``name``, with no quantity of their own."""
    said = words_in(words)
    return (
        0 < len(said) <= _LONGEST_NAME
        and re.search(r"[^\w\s'’-]|_", words) is None
        and _JOINING.isdisjoint(said)
        and INGREDIENTS_WORDS.isdisjoint(said)
        and not QUANTITY_WORDS.search(words)
        and not names_no_ingredient(words, name)
        and any(w not in _SMALL_WORDS and _in_name(w, name) for w in said)
    )


def _name_after(text: str, at: int, name: str) -> int:
    """Where the words right after ``at`` that are the ingredient's own name end; ``at`` when there are none."""
    end = at
    while (match := _NEXT_WORD.match(text, end)) and _in_name(match[1], name):
        end = match.end()
    return end if _names_line(text[at:end], name) else at


def _use(match: "re.Match[str]", other_uses: Set[str]) -> str:
    """The use a token meant; "none" where another mention's amount would no longer be shown beside it."""
    use = parse_use(match[3] if match[3] is not None else match[2]).kind
    shared = other_uses - {"none"}
    if (use == "all" and not shared) or (use == "rest" and shared <= {"part"}):
        return use
    return "none"


def _restore_step(
    direction: TokenizedDirection, source: Sequence[str], names: Dict[str, str], uses: Dict[str, Set[str]]
) -> Tuple[str, List[Tuple[str, str]], bool]:
    """The step's text with its lost words back, what changed, and whether a lost word stays."""
    text = direction.text
    step = _step_words(text)
    found = _source_step(step, source)
    if found is None:
        return text, [], True
    source_text, words, lined_up = found
    pieces: List[str] = []
    restored: List[Tuple[str, str]] = []
    cursor, left = 0, False
    for tag, a, b, c, d in lined_up.get_opcodes():
        tokens = [w.token for w in step[a:b] if w.token is not None]
        if tag == "equal" or not tokens:
            continue
        # The run and the source's words, each with the space around it.
        start, end = step[a - 1].end if a else 0, step[b].start if b < len(step) else len(text)
        low, high = words[c - 1].end if c else 0, words[d].start if d < len(words) else len(source_text)
        said, there = strip_fat_tokens(text[start:end]), source_text[low:high]
        if fold(said).lower().split() == fold(there).lower().split():
            continue  # the source has the bare word here
        if (
            any(_is_word(w) for w in step[a:b])
            or (a and step[a - 1].inside)
            or _SENTENCE_END.search(there)
            or any(mark in there for mark in "{}|")
        ):
            left = True
            continue
        written = there
        if len(tokens) == 1 and direction.kind != "heading" and tokens[0][1] in names:
            token, name, bare = tokens[0], names[tokens[0][1]], there.strip()
            others = uses.setdefault(token[1], set())
            if _names_line(bare, name):
                use = _use(token, others)
                others.add(use)
                written = there.replace(bare, ingredient_token(token[1], bare, use), 1)
            elif not bare and (after := _name_after(text, end, name)) > end:
                use = _use(token, others)
                others.add(use)
                written, end = there + ingredient_token(token[1], text[end:after], use), after
        pieces += [text[cursor:start], written]
        cursor = end
        restored.append((" ".join(said.split()), " ".join(there.split())))
    return "".join(pieces) + text[cursor:], restored, left


def restore_lost_words(
    directions: Sequence[TokenizedDirection], source: Sequence[str], ingredients: Sequence[StructuredIngredient]
) -> Restored:
    """
    The directions with every token whose words are a bare "all", "rest" or "none" replaced by what ``source``, the
    recipe's own steps, has in its place. Where that is one ingredient's name, before or after the token, the name
    carries the token; words for all of them ("all ingredients") carry none. These stay as they are:

    - a bare word that the source has there too ("the rest of the water");
    - one in a step that the source does not have, or writes in another way there. ``left`` counts these steps.

    Everything else in a step stays, and no amount that another mention shows is lost.
    """
    names = {ing.id: ing.name for ing in ingredients}
    uses: Dict[str, Set[str]] = {}
    for d in directions:
        for match in TOKEN_RE.finditer(d.text):
            if not is_special_id(match[1]) and not holds_its_use(match):
                uses.setdefault(match[1], set()).add(parse_use(match[3]).kind)
    out: List[TokenizedDirection] = []
    restored: List[Tuple[str, str]] = []
    left = 0
    for d in directions:
        if not any(holds_its_use(m) for m in TOKEN_RE.finditer(d.text)):
            out.append(d)
            continue
        text, changed, stays = _restore_step(d, source, names, uses)
        out.append(TokenizedDirection(step=d.step, kind=d.kind, text=text))
        restored += changed
        left += stays
    return Restored(out, restored, left)
