"""
recipeparser/core/measure_facts.py — a line's second measure and its facts: every rule and check.

A fact is what relates weight, volume and count for a line's food: grams per millilitre on a weight
or volume line, grams of one on a counted line (Cayenne's measure facts design, 2026-11-29). The
second measure is the writer's, as the line writes it. A bad fact is dropped, never repaired: a
missing figure is safe and a wrong one is not. Pure: no I/O.

REFINE's rules for the old pair read the written-measure check and the bracketed size from here; the
wider rule, ``also_measure``, is for the second measure alone.
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Sequence, Tuple, Union, cast

from pydantic import ValidationError

from recipeparser import config
from recipeparser.core.count_tokens import MEASURE_NUM, WORDS, count_value, measure_value
from recipeparser.core.fat_tokens import unit_key
from recipeparser.core.numbers import written_measures
from recipeparser.core.unit_kinds import (
    IRREGULAR_PLURALS,
    SIZE_WORDS,
    VOLUME_WORDS,
    WEIGHT_WORDS,
    count_word,
    kind,
    singular,
)
from recipeparser.exceptions import MeasureFactsError
from recipeparser.models import MEASURE_FIELDS, EachOrTotal, StructuredIngredient, measure_number, measure_text

log = logging.getLogger(__name__)

_EACH = ("each", "total", "unknown")
_FIGURE = r"(?:\d[\d.,/⁄]*(?:\s*[¼-¾⅐-⅞])?|[¼-¾⅐-⅞])"
_WORD_FIGURE = rf"(?:(?:an?|{'|'.join(sorted(WORDS, key=len, reverse=True))})\b)"
# Figures and the spaces between them. A fraction after a space is a figure here and never part of the one before
# it, as ``_FIGURE`` reads it: read both ways, a run of "1 ½" matches 2 ** n ways.
_RUN = r"(?:\d[\d.,/⁄]*[¼-¾⅐-⅞]?|[¼-¾⅐-⅞])"
_ONE = rf"(?:{_RUN}(?:\s+{_RUN})*|{_WORD_FIGURE})"
#: A stored line's food once it was asked about and no food was named: it is settled, and a reader has none.
_NO_FOOD = ""
#: The writer's second measure, kept or lost as one.
_ALSO = ("also_amount", "also_unit", "also_each")
#: A line's leading amount: "2", "1 1/2", "2 to 3", "2–3", "two", "a".
_LEADING = re.compile(rf"^\s*{_ONE}(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*{_ONE})?\s*")
#: A run of figures with spaces between them, as ``_ONE`` reads one: "1 1/2", "1 14"; a lead may hold two, a range.
_RUN_OF_FIGURES = re.compile(rf"{_RUN}(?:\s+{_RUN})*")
#: A whole number or a decimal, and no fraction: in a run after its first figure, a size ("1 14 oz can").
_WHOLE_OR_DECIMAL = re.compile(r"\d[\d.,]*")
#: A figure at the end of what ``_LEADING`` took.
_LAST_FIGURE = re.compile(rf"(?:{_FIGURE}|{_WORD_FIGURE})\s*$")
#: What joins a figure to the word after it, so that it is not the line's amount: "10-ounce", "7-grain", "100%".
_JOINS = re.compile(r"%|[-‐‑–—][^\W\d_]")
#: "10-ounce ", a size when its word is a unit of measure.
_JOINED_SIZE = re.compile(rf"{_ONE}[-‐‑–—](?P<unit>[^\W\d_]+)\.?\s+(?=\S)")


@dataclass(frozen=True)
class LineFacts:
    """What the AI's answer for one line holds once checked; a field is None when nobody has said."""

    food: Optional[str]
    form: Optional[str]
    g_per_ml: Optional[float]
    g_each: Optional[float]
    also_each: Optional[EachOrTotal]


def normalise_food(text: str) -> str:
    """Lower case, single spaces, trimmed, NFC (Cayenne's domain/foodName.ts normaliseFood)."""
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text.lower()).strip())


def line_kind(unit: Optional[str]) -> Optional[Literal["volume", "weight"]]:
    """What a unit measures; None is a counted line."""
    return kind(unit)


def _too_long(*texts: Optional[str]) -> bool:
    """Whether one of them is longer than any real one (``MEASURE_LINE_CHARS``), so its words are not read."""
    most = config.MEASURE_LINE_CHARS
    return any(len(t) > most and len(re.sub(r"\s+", " ", t).strip()) > most for t in texts if t)


def _words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"\w+", text)]


def _of_the_line(raw: object, line: str) -> Optional[str]:
    """``raw`` normalised, when every word of it is a word of ``line``, singular or plural."""
    said = measure_text(raw)
    if said is None or _too_long(said, line):
        return None
    text = normalise_food(said)
    words = _words(text)
    return text if words and set(words) <= set(_words(normalise_food(line))) else None


def _own_text(line: str, unit: Optional[str]) -> str:
    """
    The line without its leading figures, sizes and unit, normalised; the whole line when that leaves nothing.

    A figure joined to the next word is not cut from it: "10-ounce" goes whole, as a size, and "7-grain" and
    "100%" stay whole, as part of the name (Cayenne Fix Roadmap F-936).
    """
    whole = normalise_food(line)
    rest = whole
    if lead := _LEADING.match(whole):
        rest = whole[lead.end():]
        if _JOINS.match(rest) and (last := _LAST_FIGURE.search(lead[0])):
            rest = whole[last.start():]
    if (size := _JOINED_SIZE.match(rest)) and kind(size["unit"]):
        rest = rest[size.end():]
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
    """
    ``raw``, the AI's answer for ``line``, holding only what the line can carry. A line too long for its
    words to be read, or with none, has no food and no form.
    """
    measures = line_kind(unit)
    has_amount = amount is not None and amount > 0
    counted = measures is None and has_amount
    each = raw.get("also_each")
    return LineFacts(
        food=None if _too_long(line, unit) else _of_the_line(raw.get("food"), line) or _own_text(line, unit) or None,
        form=_of_the_line(raw.get("form"), line),
        g_per_ml=_figure(raw.get("g_per_ml"), config.MEASURE_G_PER_ML) if measures is not None and has_amount else None,
        g_each=_figure(raw.get("g_each"), config.MEASURE_G_EACH) if counted else None,
        also_each=cast(EachOrTotal, each) if counted and each in _EACH else None,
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


# ---------------------------------------------------------------------------
# The writer's second measure, for also_* alone: wider than the old pair's rules above
# ---------------------------------------------------------------------------

#: The old pair: the amount, its unit, and whether the AI worked it out.
Pair = Tuple[Optional[float], Optional[str], bool]
Settled = Optional[Literal["each", "total"]]

_MEASURE_WORD = "|".join(re.escape(w) for w in sorted(VOLUME_WORDS | WEIGHT_WORDS, key=len, reverse=True))
# _SIZE_BRACKET, and a second figure after a slash ("(14-ounce/400 g)"), and a total.
_ALSO_BRACKET = (
    rf"\(\s*(?:about\s+)?(?:(?P<low>{_SIZE_NUM})\s*-?\s*(?:to|-)\s*)?(?P<num>{_SIZE_NUM})\s*-?\s*"
    rf"(?P<unit>[a-z][a-z. ]*?)(?:\s*/\s*(?:{_SIZE_NUM})\s*-?\s*[a-z][a-z. ]*?)?"
    r"(?:\s+(?P<said>each|total|in\s+total|in\s+all|altogether))?\s*\)"
)
_ALSO_BRACKET_RE = re.compile(_ALSO_BRACKET, re.IGNORECASE)
_LEADING_ANY_CASE = re.compile(_LEADING.pattern, re.IGNORECASE)
# "2 (5-pound) chickens", "two (14-ounce) cans".
_COUNT_THEN_BRACKET = re.compile(rf"{_LEADING.pattern}{_ALSO_BRACKET}", re.IGNORECASE)
# "2 x 400 g tins".
_TIMES = re.compile(
    rf"^\s*(?:{_SIZE_NUM}|{_WORD_FIGURE})\s*[x×]\s*(?P<num>{_SIZE_NUM})\s*-?\s*(?P<unit>{_MEASURE_WORD})(?![^\W\d_])",
    re.IGNORECASE,
)
# "150 g each", never the end of a longer figure ("1,150 g each").
_EACH_OUTSIDE = re.compile(
    rf"(?<![\d.,/⁄])(?P<num>{_SIZE_NUM})\s*-?\s*(?P<unit>{_MEASURE_WORD})\.?\s+each\b", re.IGNORECASE
)
# What stands before the larger end of a range: "150-", "150 g to ".
_RANGE_BEFORE = re.compile(r"[\d¼-¾⅐-⅞]\s*[a-z.]*\s*(?:-|–|—|\bto\b|\bor\b)\s*$", re.IGNORECASE)
_RANGE_AFTER = re.compile(rf"\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:$|{_ONE})", re.IGNORECASE)
# What lies between the ends of a range, a unit of the first aside: "280-300", "4- to 5", "280 g to 300 g".
_RANGE_GAP = re.compile(r"\s*-?\s*(?P<unit>[a-z. ]*?)\s*(?:-|–|—|\bto\b|(?P<or>\bor\b))\s*", re.IGNORECASE)
# The extra a line adds to its amount: "plus 1 extra", "plus 2 to serve", "and 1 extra".
_EXTRA = re.compile(
    rf"\bplus\s+(?:an?\s+)?(?:extra\s+|additional\s+|another\s+|further\s+)?(?P<plus>{MEASURE_NUM})"
    rf"|\band\s+(?P<more>{MEASURE_NUM})\s+extra\b",
    re.IGNORECASE,
)
# "…, plus 100g extra for the coriander cream": a second figure the line adds to its first (F-685).
_PLUS_EXTRA_RE = re.compile(
    rf"\bplus\s+(?:an?\s+)?(?:extra\s+|additional\s+|another\s+|further\s+)?(?P<num>{MEASURE_NUM})"
    r"(?:\s*(?P<unit>[a-zA-Z]+\.?))?",
    re.IGNORECASE,
)
_COUNT_EXTRA_WORDS = {"to", "for", "more", "extra", "additional", "as", "if", "in", "on"}
_LEADING_NUM_RE = re.compile(rf"^\s*(?P<num>{MEASURE_NUM})")
_WORD_LEADS = re.compile(rf"\s*({_WORD_FIGURE})", re.IGNORECASE)
_DOZEN = re.compile(r"\bdoz(?:en)?s?\b", re.IGNORECASE)
_DOZEN_LEADS = re.compile(r"\s*(a|\d{1,2}|[a-z-]+)\s+doz(?:en)?\b", re.IGNORECASE)


def added_amount(line: str, unit: Optional[str]) -> Optional[Tuple[str, "re.Match[str]"]]:
    """
    The figure a line opens with, and the second one it adds to that in the same unit (group ``num``), for a line
    whose amount REFINE sums: "60g coconut cream, plus 100g extra", "2 lemons, plus 1 to serve".
    """
    lead = _LEADING_NUM_RE.match(line)
    extra = _PLUS_EXTRA_RE.search(line, lead.end()) if lead else None
    if lead is None or extra is None:
        return None
    written = extra.group("unit")
    if unit is None:
        # A count's extra is a bare number: "plus 1 to serve", never "plus 1 yolk" of 2 eggs.
        if written is not None and written.lower().rstrip(".") not in _COUNT_EXTRA_WORDS:
            return None
    elif written is None or unit_key(written) != unit_key(unit):
        return None
    return lead.group("num"), extra


def _unit_words(text: Optional[str]) -> list[str]:
    """A unit's words, for telling whether two are one: lower case, no full stops, the last one singular."""
    words = normalise_food(text or "").replace(".", " ").split()
    return [*words[:-1], singular(words[-1])] if words else []


def _by_the_dozen(line: str, unit: Optional[str]) -> bool:
    """
    Whether the line or its unit names a dozen, a half one included. Its count is not a count of one, and
    a size straight after it is not each item's ("1 dozen (700 g) eggs"): only its words say each or total.
    """
    return _DOZEN.search(f"{line} {unit or ''}") is not None


def _close(value: Optional[float], amount: float) -> bool:
    return value is not None and abs(value - amount) <= _tolerance(amount)


def _leading_figure(line: str, unit: Optional[str]) -> Optional[float]:
    """
    The line's first figure: one it opens with in words ("two", "a", "a dozen"), else the first it writes
    ("About 1 cup"). None when it has none, or gives a range, which is not a figure.
    """
    dozen = _DOZEN_LEADS.match(line)
    if dozen and not _DOZEN.search(unit or ""):
        count = count_value(f"{dozen.group(1)} dozen")
        if count is not None:
            return float(count)
    word = _WORD_LEADS.match(line)
    if word:
        value, after = float(WORDS.get(word.group(1).lower(), 1)), line[word.end() :]
    else:
        written = written_measures(line)
        if not written:
            return None
        value, after = written[0]
    return None if _RANGE_AFTER.match(after) else value


def _one_covers(line: str, lead: Optional[float], amount: float) -> int:
    """
    How much of a line its leading 1 counts: all of it when the amount is 1, what stands before the extra
    that makes up the amount ("1 can (400 g), plus 1 extra", 2), and nothing otherwise. A "1", "a" or "one"
    that is not the amount is part of a longer number or one of two ("1 and 1/2", "a couple", "1 pair").
    """
    if lead != 1:
        return 0
    if _close(1, amount):
        return len(line)
    extra = _EXTRA.search(line) if line.startswith("1") else None
    if extra is None:
        return 0
    try:
        more = measure_value(extra.group("plus") or extra.group("more"))
    except ZeroDivisionError:
        return 0
    return extra.start() if _close(1 + more, amount) else 0


def _written_size(m: "re.Match[str]") -> Optional[Tuple[float, str]]:
    """
    A pattern's figure and unit, when it is a weight or volume above zero. A range whose ends are not in
    order is none: "(1-1/2 pound)" is one and a half.
    """
    try:
        value = _size_value(m.group("num"))
        low = m.groupdict().get("low")
        if low is not None and not _size_value(low) < value:
            return None
    except ZeroDivisionError:
        return None
    unit = m.group("unit").strip()
    return (value, unit) if value > 0 and math.isfinite(value) and kind(unit) is not None else None


def _said(m: "re.Match[str]") -> Settled:
    """What a bracket itself says of its figure."""
    said = (m.group("said") or "").lower()
    return "each" if said == "each" else "total" if said else None


def _size_brackets(line: str) -> "list[re.Match[str]]":
    return [m for m in _ALSO_BRACKET_RE.finditer(line) if kind(m.group("unit")) is not None]


def _words_on_a_count(
    line: str, lead: Optional[float], amount: float, covered: int, dozen: bool
) -> Optional[Tuple[float, str, Settled]]:
    """
    The second measure a count line's words give. Straight after the count ("2 (5-pound) chickens") or
    in "2 x 400 g tins" it is each item's. After that only a line with one such figure says which is
    meant: "150 g each", or one size in brackets, each item's when it says so or the count is one, and
    the total when it says that. A range is a figure only where the words settle it (today's rule).
    A dozen's count settles nothing, and a count of one only what it covers (``_one_covers``).
    """

    def settles(m: "re.Match[str]") -> bool:
        return not dozen and (lead != 1 or m.end() <= covered)

    brackets = _size_brackets(line)
    m = _COUNT_THEN_BRACKET.match(line)
    if m and settles(m) and (size := _written_size(m)):
        if len(brackets) > 1 and not _close(lead, amount):
            return None  # "1 (14-ounce) can, plus 1 (8-ounce)": not each item's of them all
        return (*size, _said(m) or "each")
    m = _TIMES.match(line)
    if m and settles(m) and (size := _written_size(m)):
        return (*size, "each")
    rest = _ALSO_BRACKET_RE.sub("()", line)
    outside = [m for m in _EACH_OUTSIDE.finditer(rest) if not _RANGE_BEFORE.search(rest[: m.start()])]
    if len(brackets) + len(outside) != 1:
        return None
    if outside:
        size = _written_size(outside[0])
        return (*size, "each") if size else None
    found = brackets[0]
    size = _written_size(found)
    settled: Settled = _said(found) or ("each" if lead == 1 and settles(found) else None)
    if size is None or (found.group("low") and settled != "each"):
        return None
    return (*size, settled)


def _words_on_a_measure(line: str, unit: Optional[str]) -> Optional[Tuple[float, str, Settled]]:
    """The figure in brackets straight after a weight or volume line's amount and unit, unless it is each item's."""
    lead = _LEADING_ANY_CASE.match(line)
    opens = line.find("(", lead.end()) if lead else -1
    if lead is None or opens < 0 or _unit_words(line[lead.end() : opens]) != _unit_words(unit):
        return None
    m = _ALSO_BRACKET_RE.match(line, opens)
    size = _written_size(m) if m and not m.group("low") and _said(m) != "each" else None
    return (*size, None) if size else None


def _ends_a_range(written: "list[Tuple[float, str]]", i: int, unit: str) -> bool:
    """Whether the i-th of a line's figures is one end of a range in ``unit``: a range is not a figure."""

    def gap(after: str) -> bool:
        m = _RANGE_GAP.fullmatch(after)
        if m is None:
            return False
        between = _unit_words(m.group("unit"))
        # "2 or 3 cups" is a range; "250 g or 2 cups" is not.
        return not between or (between == _unit_words(unit) and m.group("or") is None)

    return (i > 0 and gap(written[i - 1][1])) or (i + 1 < len(written) and gap(written[i][1]))


def _from_the_pair(
    line: str, unit: Optional[str], amount: float, one: str, pair: Pair
) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's pair, where the line writes that figure in that unit. ``one`` is the part of a count line
    its count of one covers.
    """
    value, pair_unit, by_the_ai = pair
    if by_the_ai or value is None or not value > 0 or not pair_unit:
        return None
    if _close(value, amount) and _unit_words(pair_unit) == _unit_words(unit):
        return None  # the line's own measure
    if not writes_measure(line, value, pair_unit):
        log.info("measure_facts: dropped a second measure, which its line does not write.")  # never its words
        return None
    tol = _tolerance(value)
    written = written_measures(line)
    afters = [
        a for i, (v, a) in enumerate(written)
        if abs(v - value) <= tol and _writes_unit(a, pair_unit) and not _ends_a_range(written, i, pair_unit)
    ]
    if not afters:
        return None
    each_items = all(_EACH_RE.search(re.split(r"[),;]", a, maxsplit=1)[0]) for a in afters)
    if kind(unit) is not None:
        return None if each_items else (value, pair_unit.strip(), None)
    if len(_size_brackets(line)) > 1:
        return (value, pair_unit.strip(), None)  # the words do not say which is meant
    return (value, pair_unit.strip(), "each" if each_items or writes_measure(one, value, pair_unit) else None)


def also_measure(
    line: str, unit: Optional[str], amount: Optional[float], pair: Pair
) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure on a line: its amount, its unit, and on a count line whether it is each
    item's or the total, None where the words do not settle it. The line's words decide; the pair is
    read only where they give none. When the line's leading figure is not the stored amount only an
    ``each`` measure is kept: a total no longer matches. A leading 1 that is not the amount may be part of
    a longer number, so there an unsettled measure is kept too.
    """
    if amount is None or not amount > 0 or _too_long(line, unit, pair[1]):
        return None
    line = re.sub(r"\s+", " ", line).strip()
    lead = _leading_figure(line, unit)
    counted = kind(unit) is None
    covered, dozen = _one_covers(line, lead, amount), _by_the_dozen(line, unit)
    found = _words_on_a_count(line, lead, amount, covered, dozen) if counted else _words_on_a_measure(line, unit)
    found = found or _from_the_pair(line, unit, amount, "" if dozen else line[:covered], pair)
    if found is None or found[2] == "each" or _close(lead, amount):
        return found
    if not counted or lead != 1 or writes_measure(line[:covered], found[0], found[1]):
        return None
    return found


# ---------------------------------------------------------------------------
# An answer applied to a line
# ---------------------------------------------------------------------------


def facts_of(line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object]) -> LineFacts:
    """
    ``check_facts`` for an answer about to be stored, with what it drops logged. A ``raw`` that does not name
    the food leaves it null, which ``fill_dicts`` settles as none; the fallback to the line's own text is for an
    answer that named one.
    """
    checked = check_facts(line, unit, amount, raw)
    for name in ("form", "g_per_ml", "g_each"):
        if raw.get(name) is not None and getattr(checked, name) is None:
            log.info("measure_facts: dropped %s, which its line cannot hold.", name)  # never its words
    return checked if "food" in raw else replace(checked, food=None)


def _second_measure(line: StructuredIngredient) -> dict[str, object]:
    """Every one of these fields for a line no answer is at hand for: its writer's second measure, and null facts."""
    fields: dict[str, object] = dict.fromkeys(MEASURE_FIELDS)
    if line.kind != "heading":
        pair = (line.converted_amount, line.converted_unit, line.is_ai_converted)
        also = also_measure(line.fallback_string, line.unit, line.amount, pair)
        if also is not None:
            fields.update(also_amount=also[0], also_unit=also[1], also_each=also[2])
    return fields


def work_out(line: StructuredIngredient) -> None:
    """
    All of these fields on a line REFINE has just parsed, in place, once its amount and pair are final: the
    second measure the line's own words and its pair give, and no fact. REFINE asks for none, so one its reply
    carries is dropped, the second measure's each-or-total with it.
    """
    for name, value in _second_measure(line).items():
        setattr(line, name, value)


def _summed_amount(line: StructuredIngredient) -> Optional[float]:
    """
    What REFINE makes of the amount of a line it sums, None for any other line. The stored amount is the figure the
    line opens with, from before REFINE summed any, or that and what the line adds.
    """
    added = added_amount(line.fallback_string, line.unit)
    if added is None or line.amount is None or not line.amount > 0:
        return None
    try:
        lead, more = measure_value(added[0]), measure_value(added[1].group("num"))
    except ZeroDivisionError:
        return None
    both = round(lead + more, 6)
    return both if any(abs(line.amount - amount) <= 1e-6 for amount in (lead, both)) else None


def _settled_second_measure(line: StructuredIngredient) -> dict[str, object]:
    """
    ``_second_measure`` as REFINE leaves a new line's: where it sums the amount, read with the sum and with no pair
    of the writer's, and only each item's kept (``settle_measures``).
    """
    both = _summed_amount(line)
    if both is None:
        return _second_measure(line)
    fields = _second_measure(line.model_copy(update={"amount": both, "is_ai_converted": True}))
    return fields if fields["also_each"] == "each" else {}


def _askable(line: StructuredIngredient) -> bool:
    if line.kind != "ingredient" or line.amount is None:
        return False
    # A line no answer can give a food (``check_facts``). Its spaces count here: the model is sent them.
    longest = max(len(line.fallback_string), len(line.unit or ""))
    return bool(line.fallback_string.strip()) and longest <= config.MEASURE_LINE_CHARS


def _is_due(line: StructuredIngredient) -> bool:
    return line.measure_food is None and _askable(line)


def due(lines: Sequence[StructuredIngredient]) -> bool:
    """
    Whether a line still waits for an answer: an ingredient with an amount and no measure_food, whose words
    can be asked about. One with none, or too long to send, is settled as it is and never asked.
    """
    return any(map(_is_due, lines))


def due_dicts(lines: Sequence[Mapping[str, object]]) -> dict[int, StructuredIngredient]:
    """
    The stored lines that still wait for an answer, by their place in ``lines``. A stored line the model
    refuses is a defect and raises its ``ValidationError``, whose message holds the line's text.
    """
    read = [StructuredIngredient.model_validate(line) for line in lines]
    return {i: line for i, line in enumerate(read) if _is_due(line)}


def fill_dict(line: Mapping[str, object], facts: LineFacts) -> dict[str, object]:
    """
    A stored line with ``facts`` in its null fields; every other key is as read. No second measure is added:
    code settled that before the line was stored. An answer says each or total only of a stored one, whole,
    that does not say it.
    """
    out = dict(line)
    new: dict[str, object] = {
        "measure_food": facts.food,
        "measure_form": facts.form,
        "g_per_ml": facts.g_per_ml,
        "g_each": facts.g_each,
    }
    if line.get("also_amount") is not None and line.get("also_unit") is not None:
        new["also_each"] = facts.also_each
    out.update({name: value for name, value in new.items() if value is not None and line.get(name) is None})
    return out


def _drop_refused(stored: Mapping[str, object], read: StructuredIngredient, filled: dict[str, object]) -> None:
    """A fact of ``filled`` that ``dump_lines`` would refuse, in place: its field is left as ``stored`` has it."""
    new = {name: filled[name] for name in MEASURE_FIELDS if filled.get(name) is not stored.get(name)}
    for names, _ in _refusals(read.model_copy(update=new)):
        for name in names:
            if name in stored:
                filled[name] = stored[name]
            else:
                filled.pop(name, None)


def held_state(line: StructuredIngredient, said: object) -> Optional[Literal["solid", "liquid"]]:
    """
    The state ``said`` gives a line: only a weight or volume line with an amount and no state of its own takes
    one, and only "solid" or "liquid". A counted line never gains a state, nor does one that has it.
    """
    if line.state is not None or line.amount is None or line_kind(line.unit) is None:
        return None
    return said if said == "solid" or said == "liquid" else None


def fill_dicts(
    lines: Sequence[Mapping[str, object]], answers: Mapping[int, Mapping[str, object]]
) -> list[dict[str, object]]:
    """
    Stored lines with ``answers`` (by a line's place) in the null fields of the lines that are due; every
    other line and key is as read. A fact ``dump_lines`` would refuse is dropped: its field is left as read.
    A line whose answer names no food, or is empty, is settled with none and never due again.
    The state its answer gives is written into a due weight or volume line with none.
    """
    out = [dict(line) for line in lines]
    for i, line in due_dicts(lines).items():
        if i not in answers:
            continue
        facts = facts_of(line.fallback_string, line.unit, line.amount, answers[i])
        filled = fill_dict(lines[i], facts)
        _drop_refused(lines[i], line, filled)
        state = held_state(line, answers[i].get("state"))
        if state is not None:
            filled["state"] = state
        if filled.get("measure_food") is None:
            filled["measure_food"] = _NO_FOOD
        out[i] = filled
    return out


def _as_number(raw: object) -> Optional[float]:
    """A number as the model reads it; one read from JSON as a ``Decimal`` is a number too."""
    if isinstance(raw, Decimal):
        return measure_number(float(raw)) if raw.is_finite() else None
    return measure_number(raw)


def apply_facts(
    line: Mapping[str, object],
    answer: Optional[Mapping[str, object]],
    *,
    figure: Union[float, Decimal, None],
    keep_own: bool,
) -> dict[str, object]:
    """
    A stored line as the backfill writes it. It gains its writer's second measure where it has none, as a new import
    would store it (``_settled_second_measure``), the food of ``answer`` where it has none or an empty one, with that
    food the answer's form, and the answer's each-or-total beside a second measure that does not say it. A form is
    its food's, so a line that keeps its food takes none.
    ``figure``, its key's, replaces its own; none leaves it as read, and the answer's own figure is not written.
    With ``keep_own``, for a line whose words write a size, the key's is not written and the answer's own fills a
    null.

    An ``answer`` of None is a line nobody has answered: it gains its second measure and nothing else, and stays
    due. An empty one is a line given up, or one the worker answered whose key has a figure.

    A fact the line cannot hold is dropped, as ``fill_dicts`` drops it, and a line that can be asked about and
    ends with no food is settled with none. Every other key, and a figure that does not move, is the object read.
    A heading, a line nobody can ask about (``due``) and one the model refuses gain no fact. Never raises.
    """
    out = dict(line)
    try:
        read = StructuredIngredient.model_validate(out)
    except ValidationError:
        return out
    if all(line.get(name) is None for name in _ALSO):
        out.update({name: value for name, value in _settled_second_measure(read).items() if value is not None})
    if answer is None or not _askable(read):
        return out
    mine = "g_each" if line_kind(read.unit) is None else "g_per_ml"
    said = answer if keep_own else {**answer, "g_per_ml": None, "g_each": None, mine: _as_number(figure)}
    facts = facts_of(read.fallback_string, read.unit, read.amount, said)
    if facts.food is None or line.get("measure_food") not in (None, _NO_FOOD):
        facts = replace(facts, food=None, form=None)
    words = {"measure_food": facts.food, "measure_form": facts.form}
    out.update({name: word for name, word in words.items() if word is not None and out.get(name) == _NO_FOOD})
    out = fill_dict(out, facts)
    key_figure = None if keep_own else getattr(facts, mine)
    if key_figure is not None and _as_number(line.get(mine)) != key_figure:
        out[mine] = key_figure
    _drop_refused(line, read, out)
    if out.get("measure_food") is None:
        out["measure_food"] = _NO_FOOD
    return out


# ---------------------------------------------------------------------------
# What a regeneration keeps
# ---------------------------------------------------------------------------


def normalised_text(text: str) -> str:
    """``text`` as it is compared: NFKC, one space for a run of them, trimmed, case-folded."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _without_amount(line: StructuredIngredient) -> Optional[tuple[str, ...]]:
    """
    The line's words once the amount that leads them is removed, compared: the leading word, where the line has a
    unit, and the last word singular (``key_singular``), as the amount control writes "2 cups" of "1 cup" and "2
    onions" of "1 onion". None where a figure is joined to the word after it ("2 8-inch", "1 14-ounce"), or where a
    figure after the first of a run, at either end of a range, is a whole number or a decimal ("1 14 oz can", "2 to
    3 8 inch"): that is a size, not an amount, and such a line matches on its whole text alone. A fraction after a
    figure ("1 1/2", "1 ½") is the amount's.
    """
    text = line.fallback_string
    lead = _LEADING_ANY_CASE.match(text)
    rest = text[lead.end() :] if lead else text
    if lead and _JOINS.match(rest):
        return None
    runs = _RUN_OF_FIGURES.finditer(lead[0]) if lead else ()
    if any(_WHOLE_OR_DECIMAL.fullmatch(figure) for run in runs for figure in run[0].split()[1:]):
        return None
    words = normalised_text(rest).split()
    if words and line.unit is not None:
        words[0] = key_singular(words[0])
    if words:
        words[-1] = key_singular(words[-1])
    return tuple(words)


def _carried(
    fresh: StructuredIngredient, stored: Mapping[str, object], read: StructuredIngredient
) -> StructuredIngredient:
    """``fresh`` with what it keeps of its matched stored line (``stored``, read as ``read``)."""
    facts = LineFacts(
        food=read.measure_food,
        form=read.measure_form,
        g_per_ml=_as_number(stored.get("g_per_ml")),
        g_each=_as_number(stored.get("g_each")),
        also_each=read.also_each,
    )
    own = fresh.model_dump()
    filled = fill_dict(own, facts)
    _drop_refused(own, fresh, filled)
    if filled.get("state") is None and read.state is not None:
        filled["state"] = read.state
    return StructuredIngredient.model_validate(filled)


def carry_facts(
    fresh: Sequence[StructuredIngredient], stored: Sequence[Mapping[str, object]]
) -> list[StructuredIngredient]:
    """
    REFINE's fresh lines, each a copy with what it keeps of its matched stored line; neither input is changed.

    Only ingredient lines on both sides take part, and a stored line the model refuses takes none. A fresh line
    matches the first stored line not yet claimed with the same words; those left match on the same words once
    the leading amount is removed, with the same unit, the unit and the words compared singular (the amount
    control writes "2 cups" of "1 cup"). A figure joined to the next word ("2 8-inch tortillas") is a size, not an
    amount, so such a line matches on its whole text alone. Either way the two units must measure the same kind of
    thing: a line REFINE now reads differently is a new line, and is asked again. A stored line is claimed
    once, by the first fresh line that matches it. A matched line takes the stored food, form, density, weight
    of one and, beside a second measure of its own, each-or-total, into the fields it has none of, and the
    stored state where it has none. Its second measure is never carried: code settles it from the new words.
    """
    candidates: list[tuple[Mapping[str, object], StructuredIngredient]] = []
    for row in stored:
        try:
            read = StructuredIngredient.model_validate(row)
        except ValidationError:
            continue
        if read.kind == "ingredient":
            candidates.append((row, read))
    claimed: set[int] = set()

    def first(line: StructuredIngredient, same: Callable[[StructuredIngredient], bool]) -> Optional[int]:
        for n, (_, read) in enumerate(candidates):
            if n not in claimed and line_kind(line.unit) == line_kind(read.unit) and same(read):
                return n
        return None

    matched: dict[int, int] = {}
    ingredients = [i for i, line in enumerate(fresh) if line.kind == "ingredient"]
    for i in ingredients:
        text = normalised_text(fresh[i].fallback_string)
        n = first(fresh[i], lambda read, text=text: normalised_text(read.fallback_string) == text)
        if n is not None:
            claimed.add(n)
            matched[i] = n
    for i in ingredients:
        if i in matched:
            continue
        line = fresh[i]
        words, unit = _without_amount(line), _unit_words(line.unit)
        if words is None:
            continue
        n = first(line, lambda read: _without_amount(read) == words and _unit_words(read.unit) == unit)
        if n is not None:
            claimed.add(n)
            matched[i] = n
    return [
        _carried(line, *candidates[matched[i]]) if i in matched else line.model_copy(deep=True)
        for i, line in enumerate(fresh)
    ]


# ---------------------------------------------------------------------------
# What a fact belongs to
# ---------------------------------------------------------------------------

#: Plurals ``singular`` gets wrong that the key folds and live parsing, which reads ``singular``, does not.
_KEY_PLURALS = {"halves": "half", "loaves": "loaf"}
#: A hyphen between two words is a space to a key: "all-purpose".
_HYPHENS = re.compile(r"[-‐‑]+")
_SIZE_PARTS = frozenset(part for size in SIZE_WORDS for part in _HYPHENS.sub(" ", size).split())
#: What may stand after a food and end it, so that no word after it is what the line counts.
_AFTER_A_FOOD = frozenset({"for", "plus", "to", "with", ",", ";", ":", ".", "–", "—"})
#: A unit that is a number of things: a reply's figure may be of one of them or of them all.
_TALLIES = frozenset({"dozen", "doz", "dz", "pair", "pr", "score"})
#: How far apart two figures of one amount may be: a third stored as 0.33.
_SAME_AMOUNT = 0.02


@dataclass(frozen=True)
class FactKey:
    """What a figure belongs to: a food and its form, and for a weight of one, the word of what is counted."""

    kind: Literal["density", "item"]
    food: str
    form: Optional[str]
    count_word: str


def key_singular(word: str) -> str:
    """
    ``singular`` for a key alone, where two lines of one food must meet: "-ches", "-shes", "-xes" and "-sses"
    lose their "es", so a word in "ss" is its own singular, and "-ies" in a word of four letters or fewer loses
    its "s" ("pies"). A word it folds wrongly ("cookies" is not "cookie", "quiches" not "quiche") makes two keys
    of one food, which the sheet's hand check finds.
    """
    w = word.lower().rstrip(".")
    if w in _KEY_PLURALS:
        return _KEY_PLURALS[w]
    if w.endswith("ss"):
        return w
    if w.endswith("ies") and len(w) <= 4:
        return w[:-1]
    return w[:-2] if w.endswith(("ches", "shes", "xes", "sses")) else singular(w)


def _key_text(text: str) -> str:
    """``normalise_food``'s text with a hyphen as a space."""
    return normalise_food(_HYPHENS.sub(" ", text))


def _key_name(text: str) -> str:
    """A food or a count word as a key holds it: ``_key_text``'s text, its last word ``key_singular``'s."""
    *head, last = _key_text(text).split(" ")
    return " ".join([*head, key_singular(last)]).strip()


def _key_size(unit: str) -> Optional[str]:
    """The size a unit is, when it is one: "large", "large.", "extra-large" as "extra large"."""
    word = _key_text(unit).rstrip(". ")
    return word if word in SIZE_WORDS else None


def _key_form(form: Optional[str], size: Optional[str]) -> Optional[str]:
    """
    A form as a key holds it: the size in the unit slot and the form's own words, sizes first, with no comma or
    hyphen. Neither erases the other, and a size that both give is there once.
    """
    said = [word for word in re.split(r"[\s,;]+", _key_text(form or "")) if word]
    sizes = [word for word in said if word in _SIZE_PARTS]
    of_unit = [word for word in (size or "").split() if word not in sizes]
    return " ".join([*of_unit, *sizes, *(word for word in said if word not in _SIZE_PARTS)]) or None


def _key_count_word(unit: str, food: str) -> str:
    """``count_word``'s answer in the key's own singular, which makes "boxes" of a "box" a bare count too."""
    if _key_size(unit) is not None or not count_word(unit, food):
        return ""
    word = _key_name(unit)
    return "" if word == _key_name(food) else word


def _counts_its_food(line: str, food: str, form: Optional[str]) -> bool:
    """
    Whether a line with no count word counts ``food`` itself, so that "2 cloves garlic" is not two garlics. After
    its leading amount, what it has in brackets aside, every word up to and through the food's must be the food's,
    a size or one of the key's form; and the food ends at the line's end or at one of ``_AFTER_A_FOOD``. Any other
    word, "ripe" and "cloves" alike, may be what is counted, so the answer is no: code cannot tell an adjective
    from a noun. A word of the form may stand there because the key then says it.
    """
    foods = {key_singular(word) for word in re.findall(r"\w+", _key_text(food))}
    forms = {key_singular(word) for word in re.findall(r"\w+", form or "")} | _SIZE_PARTS
    whole = normalise_food(line)
    lead = _LEADING.match(whole)
    rest = re.sub(r"\([^()]*\)", " ", whole[lead.end():] if lead else whole)
    seen = False
    for token in re.findall(r"\w+|[^\w\s]", _HYPHENS.sub(" ", rest)):
        word = key_singular(token)
        if word in foods:
            seen = True
        elif seen and token in _AFTER_A_FOOD:
            return True
        elif re.match(r"\w", token) and word not in forms:
            return False
    return seen


#: Why a line has no key: its own shape gives none, or its reply is of something else than what it counts.
NoKey = Literal["shape", "disagrees"]


def key_or_why(
    line: StructuredIngredient,
    food: str,
    form: Optional[str],
    reply_unit: Optional[str],
    reply_amount: Optional[float] = None,
) -> Union[FactKey, NoKey]:
    """
    The key of the fact ``line`` holds, as ``food`` in ``form``. The food and the count word are normalised as a
    stored food is, a hyphen as a space, the last word of each singular (``key_singular``); the form is
    normalised, a size first (``_key_form``). A key of a truth row is made by this function too, of a line whose
    text is its food, with its count word as the unit, or any measure for a density.

    A counted line's word is its stored unit's, or where that is null the unit its reply gave; a size word is no
    count word but part of the form. A reply's unit that is no text, or amount that is no number, is null.

    With no key, why. "disagrees" is a counted line whose reply counts something else, so that its figure is not this
    line's, whatever its food: its two units are different words or sizes, or the reply's is a measure's, its two
    amounts differ, or its stored unit is null and the reply's is a dozen, a pair or a score. "shape" is a heading, a
    line with no amount or one of no food, and a counted line with no count word whose own words may count something
    else (``_counts_its_food``).
    """
    name = _key_name(food)
    if line.kind == "heading" or line.amount is None or not line.amount > 0:
        return "shape"
    if line_kind(line.unit) is not None:
        return FactKey("density", name, _key_form(form, None), "") if name else "shape"
    amount = _as_number(reply_amount)
    if amount is not None and not math.isclose(amount, line.amount, rel_tol=_SAME_AMOUNT):
        return "disagrees"
    said = measure_text(reply_unit)
    if not (line.unit or "").strip() and _TALLIES.intersection(_words(_key_text(said or ""))):
        return "disagrees"
    units = [unit for unit in (line.unit, said) if unit and unit.strip()]
    words = {_key_count_word(unit, food) for unit in units}
    sizes = {size for unit in units if (size := _key_size(unit)) is not None}
    if len(words) > 1 or len(sizes) > 1 or any(line_kind(unit) is not None for unit in units):
        return "disagrees"
    if not name:
        return "shape"
    how = _key_form(form, next(iter(sizes), None))
    word = next(iter(words), "")
    if not word and not _counts_its_food(line.fallback_string, food, form):
        return "shape"
    return FactKey("item", name, how, word)


def fact_key(
    line: StructuredIngredient,
    food: str,
    form: Optional[str],
    reply_unit: Optional[str],
    reply_amount: Optional[float] = None,
) -> Optional[FactKey]:
    """``key_or_why``'s key, None where there is none."""
    key = key_or_why(line, food, form, reply_unit, reply_amount)
    return key if isinstance(key, FactKey) else None


def settle_measures(line: StructuredIngredient) -> None:
    """
    What a line keeps of these fields, in place, once REFINE has made it a heading or changed its amount:
    a heading nothing; any other line its facts, and a second measure only when that is each item's.
    """
    if line.kind == "heading":
        lost: Tuple[str, ...] = MEASURE_FIELDS
    elif line.also_each != "each":
        lost = _ALSO
    else:
        return
    for name in lost:
        setattr(line, name, None)


# ---------------------------------------------------------------------------
# An archive's lines: a file format, and one anybody may have edited
# ---------------------------------------------------------------------------


def from_old_pair(line: Mapping[str, object]) -> dict[str, object]:
    """
    An archive's line with these fields, every other key as read. A line that holds any of them is
    read as it is. On one that holds none, from before them or whose writer wrote them all null, the writer's
    pair becomes the second measure, with no each-or-total where the words do not settle it,
    and the AI's pair becomes nothing. Nobody has answered for such a line, so its food stays null. A line
    the model refuses is left for it to refuse.
    """
    out = dict(line)
    if any(line.get(name) is not None for name in MEASURE_FIELDS):
        return out
    try:
        read = StructuredIngredient.model_validate(out)
    except ValidationError:
        return out
    out.update(_second_measure(read))
    return out


def drop_bad_facts(line: StructuredIngredient, read: Mapping[str, object]) -> None:
    """
    These fields of a line from an archive, in place: one the line cannot hold is null, so ``dump_lines``
    does not refuse it, and is logged by its name alone, as is one that ``read``, the line as the archive has
    it, lost when it was parsed. A food is kept or null, never the line's own text in its place: a line nobody has
    answered for stays due.
    """
    kept: dict[str, object] = dict.fromkeys(MEASURE_FIELDS)
    if line.kind != "heading":
        raw: dict[str, object] = {
            "food": line.measure_food,
            "form": line.measure_form,
            "also_each": line.also_each,
            "g_per_ml": line.g_per_ml,
            "g_each": line.g_each,
        }
        facts = check_facts(line.fallback_string, line.unit, line.amount, raw)
        kept.update(measure_form=facts.form, g_per_ml=facts.g_per_ml, g_each=facts.g_each)
        # The check's answer is the food named, or the fallback for one that failed.
        food = line.measure_food
        if food == _NO_FOOD:
            kept["measure_food"] = food  # asked and settled, wherever it was exported
        elif food and not _too_long(food) and facts.food == normalise_food(food):
            kept["measure_food"] = facts.food
        amount = line.also_amount
        unit = (line.also_unit or "").strip()
        if amount is not None and amount > 0 and math.isfinite(amount) and unit and not _too_long(unit):
            kept.update(also_amount=amount, also_unit=line.also_unit, also_each=facts.also_each)
    for name, value in kept.items():
        if value is None and read.get(name) is not None:
            log.info("measure_facts: dropped an archive's %s.", name)  # never its words
        setattr(line, name, value)


# ---------------------------------------------------------------------------
# The one serialiser
# ---------------------------------------------------------------------------


def _refusals(line: StructuredIngredient) -> Iterator[Tuple[Tuple[str, ...], str]]:
    """Why a line may not be written: the fields that may not be, and the reason."""
    heading, measures = line.kind == "heading", line_kind(line.unit)
    for name, value, (low, high), wrong_kind in (
        ("g_per_ml", line.g_per_ml, config.MEASURE_G_PER_ML, heading or measures is None),
        ("g_each", line.g_each, config.MEASURE_G_EACH, heading or measures is not None),
    ):
        if value is None:
            continue
        if wrong_kind:
            yield (name,), f"{name} on a line of the wrong kind"
        elif not low <= value <= high:  # NaN and infinity too
            yield (name,), f"{name} out of range"
    if line.also_amount is not None:
        if not math.isfinite(line.also_amount):
            yield _ALSO, "also_amount not finite"
        elif not (line.also_unit or "").strip():
            yield _ALSO, "also_amount with no also_unit"


def dump_lines(lines: Sequence[StructuredIngredient]) -> list[dict[str, Any]]:
    """
    The lines as they are stored, in place of ``model_dump`` by every writer of them. Only refuses: the
    caller has run the checks, so what it refuses is a defect.

    Raises:
        MeasureFactsError: a fact of the wrong kind, not finite or out of range, or an also_amount with
            no also_unit.
    """
    for line in lines:
        for _, reason in _refusals(line):
            raise MeasureFactsError(f"dump_lines(): ingredient '{line.id}': {reason}.")
    return [line.model_dump() for line in lines]
