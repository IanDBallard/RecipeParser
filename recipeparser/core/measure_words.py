"""
recipeparser/core/measure_words.py — the words reader: which written figure is a line's second measure.

It takes a line's words, its unit and its amount and gives a figure, its unit and, on a count line, whether
the words make it each item's or the total, or nothing (Cayenne's measure facts design, step 5, goal 1).
It is a leaf: it imports only ``config``, ``count_tokens``, ``numbers`` and ``unit_kinds``, and it names no
measure field, so ``measure_facts`` stays their one owner and calls it. Pure: no I/O.

REFINE's rules for the old pair read the written-measure check and the bracketed size from here too.
"""

from __future__ import annotations

import math
import re
import unicodedata
from typing import List, Literal, NamedTuple, Optional, Tuple

from recipeparser import config
from recipeparser.core.count_tokens import MEASURE_NUM, WORDS, count_value, measure_value
from recipeparser.core.numbers import NUMBER, written_measures
from recipeparser.core.unit_kinds import VOLUME_WORDS, WEIGHT_WORDS, kind, singular

#: Whether a count line's second measure is each item's or the total; None where the words do not settle it.
Settled = Optional[Literal["each", "total"]]

#: A written figure: "1 1/2", "3/4", "250", "1.5" (``numbers.NUMBER``).
_NUM = NUMBER.pattern

_WORD_FIGURE = rf"(?:(?:an?|{'|'.join(sorted(WORDS, key=len, reverse=True))})\b)"
# Figures and the spaces between them. A fraction after a space is a figure here and never part of the one before
# it, as ``_FIGURE`` reads it: read both ways, a run of "1 ½" matches 2 ** n ways.
_RUN = r"(?:\d[\d.,/⁄]*[¼-¾⅐-⅞]?|[¼-¾⅐-⅞])"
_ONE = rf"(?:{_RUN}(?:\s+{_RUN})*|{_WORD_FIGURE})"
#: A line's leading amount: "2", "1 1/2", "2 to 3", "2–3", "two", "a".
_LEADING = re.compile(rf"^\s*{_ONE}(?:\s*(?:-|–|—|\bto\b|\bor\b)\s*{_ONE})?\s*")
_LEADING_ANY_CASE = re.compile(_LEADING.pattern, re.IGNORECASE)


def normalise_food(text: str) -> str:
    """Lower case, single spaces, trimmed, NFC (Cayenne's domain/foodName.ts normaliseFood)."""
    return unicodedata.normalize("NFC", re.sub(r"\s+", " ", text.lower()).strip())


def _too_long(*texts: Optional[str]) -> bool:
    """Whether one of them is longer than any real one (``MEASURE_LINE_CHARS``), so its words are not read."""
    most = config.MEASURE_LINE_CHARS
    return any(len(t) > most and len(re.sub(r"\s+", " ", t).strip()) > most for t in texts if t)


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


def _bracket(low: str, num: str, unit: str, said: str) -> str:
    """A size in brackets, with the patterns of its range's lower end, its figure, its unit and what it says after."""
    return rf"\(\s*(?:about\s+)?(?:{low}\s*-?\s*(?:to|-)\s*)?{num}\s*-?\s*{unit}{said}\s*\)"


# A size in brackets: "(4- to 5-pound)", "(about 8 lb)", "(400g each)". Group 1 is the (larger)
# figure, group 2 its unit.
_SIZE_BRACKET = _bracket(rf"(?:{_NUM})", rf"({_NUM})", r"([a-z][a-z. ]*?)", r"(?:\s+each)?")
# A count with its size in brackets: "1 (4- to 5-pound) brisket", "2 (14-ounce) cans", "1 (400g) tin".
_BRACKETED_SIZE_RE = re.compile(rf"^\s*(?:{_NUM})\s*{_SIZE_BRACKET}", re.IGNORECASE)
_LEADING_COUNT_RE = re.compile(rf"^\s*({_NUM})")
_EACH_RE = re.compile(r"\beach\b", re.IGNORECASE)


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
# The writer's second measure: wider than the old pair's rules above
# ---------------------------------------------------------------------------

_MEASURE_WORD = "|".join(re.escape(w) for w in sorted(VOLUME_WORDS | WEIGHT_WORDS, key=len, reverse=True))


# _SIZE_BRACKET, and a second figure after a slash ("(14-ounce/400 g)"), and a total.
_ALSO_BRACKET = _bracket(
    rf"(?P<low>{_NUM})",
    rf"(?P<num>{_NUM})",
    rf"(?P<unit>[a-z][a-z. ]*?)(?:\s*/\s*(?:{_NUM})\s*-?\s*[a-z][a-z. ]*?)?",
    r"(?:\s+(?P<said>each|total|in\s+total|in\s+all|altogether))?",
)
_ALSO_BRACKET_RE = re.compile(_ALSO_BRACKET, re.IGNORECASE)
# "2 (5-pound) chickens", "two (14-ounce) cans".
_COUNT_THEN_BRACKET = re.compile(rf"{_LEADING.pattern}{_ALSO_BRACKET}", re.IGNORECASE)
# "2 x 400 g tins".
_TIMES = re.compile(
    rf"^\s*(?:{_NUM}|{_WORD_FIGURE})\s*[x×]\s*(?P<num>{_NUM})\s*-?\s*(?P<unit>{_MEASURE_WORD})(?![^\W\d_])",
    re.IGNORECASE,
)
# "150 g each", never the end of a longer figure ("1,150 g each").
_EACH_OUTSIDE = re.compile(
    rf"(?<![\d.,/⁄])(?P<num>{_NUM})\s*-?\s*(?P<unit>{_MEASURE_WORD})\.?\s+each\b", re.IGNORECASE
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
_WORD_LEADS = re.compile(rf"\s*({_WORD_FIGURE})", re.IGNORECASE)
_DOZEN = re.compile(r"\bdoz(?:en)?s?\b", re.IGNORECASE)
_DOZEN_LEADS = re.compile(r"\s*(a|\d{1,2}|[a-z-]+)\s+doz(?:en)?\b", re.IGNORECASE)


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


def _ends_a_range(written: "List[Tuple[float, str]]", i: int, unit: str) -> bool:
    """Whether the i-th of a line's figures is one end of a range in ``unit``: a range is not a figure."""

    def gap(after: str) -> bool:
        m = _RANGE_GAP.fullmatch(after)
        if m is None:
            return False
        between = _unit_words(m.group("unit"))
        # "2 or 3 cups" is a range; "250 g or 2 cups" is not.
        return not between or (between == _unit_words(unit) and m.group("or") is None)

    return (i > 0 and gap(written[i - 1][1])) or (i + 1 < len(written) and gap(written[i][1]))


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


class _Reading(NamedTuple):
    """What the words of a line give, and what the leading-figure rule needs to judge any second measure of it."""

    line: str  #: the line, single spaced and trimmed
    lead: Optional[float]  #: its leading figure (``_leading_figure``)
    counted: bool  #: whether it is a count line
    covered: int  #: how much of it a leading 1 counts (``_one_covers``)
    dozen: bool  #: whether it names a dozen
    found: Optional[Tuple[float, str, Settled]]  #: the second measure its words give, before the rule


def _read_words(line: str, unit: Optional[str], amount: float) -> _Reading:
    """The words' second measure of a line whose amount is above zero, and what the rule after it needs."""
    line = re.sub(r"\s+", " ", line).strip()
    lead = _leading_figure(line, unit)
    counted = kind(unit) is None
    covered, dozen = _one_covers(line, lead, amount), _by_the_dozen(line, unit)
    found = _words_on_a_count(line, lead, amount, covered, dozen) if counted else _words_on_a_measure(line, unit)
    return _Reading(line, lead, counted, covered, dozen, found)


def _kept_by_the_lead(
    reading: _Reading, amount: float, found: Optional[Tuple[float, str, Settled]]
) -> Optional[Tuple[float, str, Settled]]:
    """
    ``found``, a second measure of ``reading``'s line, when the leading-figure rule keeps it. When the line's
    leading figure is not the stored amount only an ``each`` measure is kept: a total no longer matches. A
    leading 1 that is not the amount may be part of a longer number, so there an unsettled measure is kept too.
    """
    if found is None or found[2] == "each" or _close(reading.lead, amount):
        return found
    one = reading.line[: reading.covered]
    if not reading.counted or reading.lead != 1 or writes_measure(one, found[0], found[1]):
        return None
    return found


def read_second_measure(line: str, unit: Optional[str], amount: float) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure as a line's words give it: its amount, its unit, and on a count line whether it
    is each item's or the total, None where the words do not settle it. Nothing for a line with no amount above
    zero, or one too long for its words to be read.
    """
    if amount is None or not amount > 0 or _too_long(line, unit):
        return None
    reading = _read_words(line, unit, amount)
    return _kept_by_the_lead(reading, amount, reading.found)
