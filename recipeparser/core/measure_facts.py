"""
recipeparser/core/measure_facts.py — the checks on the AI's measure facts.

A fact is what relates weight, volume and count for a line's food: grams per millilitre on a weight
or volume line, grams of one on a counted line (Cayenne's measure facts design, 2026-11-29). A bad
fact is dropped, never repaired: a missing figure is safe and a wrong one is not. Pure: no I/O.

Only the benchmark calls this in slice 1; nothing is stored or shown.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal, Mapping, Optional, cast

from recipeparser import config
from recipeparser.core.count_tokens import WORDS
from recipeparser.core.numbers import written_measures
from recipeparser.core.unit_kinds import IRREGULAR_PLURALS, kind, singular

Each = Literal["each", "total", "unknown"]

_EACH = ("each", "total", "unknown")
_FIGURE = r"(?:\d[\d.,/⁄]*(?:\s*[¼-¾⅐-⅞])?|[¼-¾⅐-⅞])"
_WORD_FIGURE = rf"(?:(?:an?|{'|'.join(sorted(WORDS, key=len, reverse=True))})\b)"
_ONE = rf"(?:{_FIGURE}(?:\s+{_FIGURE})*|{_WORD_FIGURE})"
#: A line's leading amount: "2", "1 1/2", "2 to 3", "2–3", "two", "a".
_LEADING = re.compile(rf"^\s*{_ONE}(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*{_ONE})?\s*")


@dataclass(frozen=True)
class LineFacts:
    """What the AI's answer for one line holds once checked; a field is None when nobody has said."""

    food: Optional[str]
    form: Optional[str]
    g_per_ml: Optional[float]
    g_each: Optional[float]
    also_each: Optional[Each]


def normalise_food(text: str) -> str:
    """Lower case, single spaces, trimmed, NFC (Cayenne's domain/foodName.ts normaliseFood)."""
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text.lower()).strip())


def line_kind(unit: Optional[str]) -> Optional[Literal["volume", "weight"]]:
    """What a unit measures; None is a counted line."""
    return kind(unit)


def _words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"\w+", text)]


def _of_the_line(raw: object, line: str) -> Optional[str]:
    """``raw`` normalised, when every word of it is a word of ``line``, singular or plural."""
    if not isinstance(raw, str):
        return None
    text = normalise_food(raw)
    words = _words(text)
    return text if words and set(words) <= set(_words(normalise_food(line))) else None


def _own_text(line: str, unit: Optional[str]) -> str:
    """The line without its leading figures and unit, normalised; the whole line when that leaves nothing."""
    whole = normalise_food(line)
    rest = _LEADING.sub("", whole, count=1)
    if unit:
        heads = normalise_food(unit).replace(".", "").split(" ")
        one = singular(heads.pop())
        # A plural that is not the singular and an ending ("leaves") is spelt out.
        last = "|".join(re.escape(w) for w in (one, *(p for p, s in IRREGULAR_PLURALS.items() if s == one)))
        name = r"\.?\s*".join([*(re.escape(h) for h in heads), f"(?:{last})"])
        rest = re.sub(rf"^{name}(?:e?s)?\.?(?![^\W\d_])\s*(?:of\b\s*)?", "", rest, count=1)
    return rest.strip() or whole


def _figure(raw: object, bounds: tuple[float, float]) -> Optional[float]:
    """``raw`` to four figures, when a number in ``bounds``; NaN, infinity and one too big for a float are not."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not bounds[0] <= raw <= bounds[1]:
        return None
    return float(f"{raw:.4g}")


def check_facts(line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object]) -> LineFacts:
    """``raw``, the AI's answer for ``line``, holding only what the line can carry."""
    measures = line_kind(unit)
    counted = measures is None and amount is not None and amount > 0
    each = raw.get("also_each")
    return LineFacts(
        food=_of_the_line(raw.get("food"), line) or _own_text(line, unit),
        form=_of_the_line(raw.get("form"), line),
        g_per_ml=_figure(raw.get("g_per_ml"), config.MEASURE_G_PER_ML) if measures is not None else None,
        g_each=_figure(raw.get("g_each"), config.MEASURE_G_EACH) if counted else None,
        also_each=cast(Each, each) if counted and each in _EACH else None,
    )


def _tolerance(value: float) -> float:
    """Half the last decimal place ``value`` states: 0.333 matches 1/3, 0.3 matches 0.33."""
    text = repr(float(value))
    decimals = len(text.split(".", 1)[1]) if "." in text and "e" not in text else 0
    return 0.5 * 10 ** -decimals


def _writes_unit(text: str, unit: Optional[str]) -> bool:
    """
    True when ``text`` names ``unit`` as a word: in any case, singular or plural, a full stop after
    each word or none ("oz." is "oz", "cup" is "cups", "fl oz" is "fl. oz."). Letters may not adjoin
    it, digits may: "250g" writes "g", "grated" does not.
    """
    word = re.sub(r"\.$", "", re.sub(r"\s+", " ", (unit or "").strip().lower()))
    if not word:
        return False
    if len(word) > 2 and word.endswith("s"):
        word = word[:-1]
    body = r"\.?\s*".join(re.escape(w) for w in word.split(" "))
    return re.search(r"(?<![^\W\d_])" + body + r"s?(?![^\W\d_])", text.lower()) is not None


def writes_measure(line: str, amount: float, unit: Optional[str]) -> bool:
    """Whether ``line`` writes ``amount`` in ``unit`` (D3, Fix Roadmap F-011)."""
    tol = _tolerance(amount)
    return any(abs(v - amount) <= tol and _writes_unit(after, unit) for v, after in written_measures(line))


_SIZE_NUM = r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?"
# A size in brackets: "(4- to 5-pound)", "(about 8 lb)", "(400g each)". Group 1 is the (larger)
# figure, group 2 its unit.
_SIZE_BRACKET = (
    rf"\(\s*(?:about\s+)?(?:(?:{_SIZE_NUM})\s*-?\s*(?:to|-)\s*)?({_SIZE_NUM})\s*-?\s*"
    r"([a-z][a-z. ]*?)(?:\s+each)?\s*\)"
)
_SIZE_BRACKET_RE = re.compile(_SIZE_BRACKET, re.IGNORECASE)
# A count with its size in brackets: "1 (4- to 5-pound) brisket", "2 (14-ounce) cans", "1 (400g) tin".
_BRACKETED_SIZE_RE = re.compile(rf"^\s*(?:{_SIZE_NUM})\s*{_SIZE_BRACKET}", re.IGNORECASE)
# A count and then words: "1 standing rib roast (about 8 lb)" (F-858).
_COUNT_THEN_WORD_RE = re.compile(rf"^\s*(?:{_SIZE_NUM})\s+[^\d\s(]")
_LEADING_COUNT_RE = re.compile(rf"^\s*({_SIZE_NUM})")
_EACH_RE = re.compile(r"\beach\b", re.IGNORECASE)


def _bracketed_size(line: str) -> re.Match[str] | None:
    """
    The size in brackets on a counted line: straight after the count ("1 (4- to 5-pound) brisket"),
    or after the food's name ("1 standing rib roast (about 8 lb)", F-858) when it is the line's only
    bracketed size; two ("1 ham (about 7 lb) or 2 small (3 lb) hams") say nothing about which is meant.
    After the name, the size is each item's only when the count is 1 or the bracket says "each":
    otherwise it is the total ("9 large egg whites (about 280-300 gms)", Cayenne F-892).
    """
    m = _BRACKETED_SIZE_RE.match(line)
    if m or not _COUNT_THEN_WORD_RE.match(line):
        return m
    sizes = list(_SIZE_BRACKET_RE.finditer(line))
    if len(sizes) != 1:
        return None
    count = _size_value(_LEADING_COUNT_RE.match(line).group(1))
    if count != 1 and not _EACH_RE.search(sizes[0].group(0)):
        return None
    return sizes[0]


def _size_value(token: str) -> float:
    total = 0.0
    for part in token.split():
        if "/" in part:
            num, den = part.split("/", 1)
            total += float(num) / float(den)
        else:
            total += float(part)
    return total
