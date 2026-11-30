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
