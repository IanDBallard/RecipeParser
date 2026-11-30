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
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Optional, Sequence, Tuple, cast

from recipeparser import config
from recipeparser.core.count_tokens import WORDS, count_value
from recipeparser.core.numbers import written_measures
from recipeparser.core.unit_kinds import IRREGULAR_PLURALS, VOLUME_WORDS, WEIGHT_WORDS, kind, singular
from recipeparser.exceptions import MeasureFactsError
from recipeparser.models import MEASURE_FIELDS, EachOrTotal, StructuredIngredient

log = logging.getLogger(__name__)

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
    also_each: Optional[EachOrTotal]
    also_amount: Optional[float] = None
    also_unit: Optional[str] = None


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
    has_amount = amount is not None and amount > 0
    counted = measures is None and has_amount
    each = raw.get("also_each")
    return LineFacts(
        food=_of_the_line(raw.get("food"), line) or _own_text(line, unit),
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


def _opens_a_longer_number(line: str, lead: Optional[float], amount: float) -> bool:
    """
    Whether the "a", "an" or "one" a line opens with is not its count: the amount is not 1, so it is part of
    a longer number ("a couple", "a hundred", "a half") and settles nothing.
    """
    word = _WORD_LEADS.match(line)
    return word is not None and word.group(1).lower() in ("a", "an", "one") and lead == 1 and not _close(1, amount)


def _written_size(m: "re.Match[str]") -> Optional[Tuple[float, str]]:
    """A pattern's figure and unit, when it is a weight or volume above zero."""
    try:
        value = _size_value(m.group("num"))
    except ZeroDivisionError:
        return None
    unit = m.group("unit").strip()
    return (value, unit) if value > 0 and kind(unit) is not None else None


def _said(m: "re.Match[str]") -> Settled:
    """What a bracket itself says of its figure."""
    said = (m.group("said") or "").lower()
    return "each" if said == "each" else "total" if said else None


def _size_brackets(line: str) -> "list[re.Match[str]]":
    return [m for m in _ALSO_BRACKET_RE.finditer(line) if kind(m.group("unit")) is not None]


def _words_on_a_count(
    line: str, lead: Optional[float], amount: float, count_settles: bool
) -> Optional[Tuple[float, str, Settled]]:
    """
    The second measure a count line's words give. Straight after the count ("2 (5-pound) chickens") or
    in "2 x 400 g tins" it is each item's. After that only a line with one such figure says which is
    meant: "150 g each", or one size in brackets, each item's when it says so or the count is one, and
    the total when it says that. A range is a figure only where the words settle it (today's rule).
    Where the count settles nothing, only its words do.
    """
    brackets = _size_brackets(line)
    m = _COUNT_THEN_BRACKET.match(line)
    if m and count_settles and (size := _written_size(m)):
        if len(brackets) > 1 and not _close(lead, amount):
            return None  # "1 (14-ounce) can, plus 1 (8-ounce)": not each item's of them all
        return (*size, _said(m) or "each")
    m = _TIMES.match(line)
    if m and count_settles and (size := _written_size(m)):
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
    settled: Settled = _said(found) or ("each" if lead == 1 and count_settles else None)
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


def _from_the_pair(
    line: str, unit: Optional[str], amount: float, one: bool, pair: Pair
) -> Optional[Tuple[float, str, Settled]]:
    """The writer's pair, where the line writes that figure in that unit."""
    value, pair_unit, by_the_ai = pair
    if by_the_ai or value is None or not value > 0 or not pair_unit:
        return None
    if _close(value, amount) and _unit_words(pair_unit) == _unit_words(unit):
        return None  # the line's own measure
    if not writes_measure(line, value, pair_unit):
        log.info("measure_facts: dropped a second measure of %s %s, which its line does not write.", value, pair_unit)
        return None
    tol = _tolerance(value)
    afters = [a for v, a in written_measures(line) if abs(v - value) <= tol and _writes_unit(a, pair_unit)]
    each_items = all(_EACH_RE.search(re.split(r"[),;]", a, maxsplit=1)[0]) for a in afters)
    if kind(unit) is not None:
        return None if each_items else (value, pair_unit.strip(), None)
    return (value, pair_unit.strip(), "each" if each_items or one else None)


def also_measure(
    line: str, unit: Optional[str], amount: Optional[float], pair: Pair
) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure on a line: its amount, its unit, and on a count line whether it is each
    item's or the total, None where the words do not settle it. The line's words decide; the pair is
    read only where they give none. When the line's leading figure is not the stored amount only an
    ``each`` measure is kept: a total no longer matches.
    """
    if amount is None or not amount > 0:
        return None
    lead = _leading_figure(line, unit)
    counted = kind(unit) is None
    longer = counted and _opens_a_longer_number(line, lead, amount)
    count_settles = not longer and not _by_the_dozen(line, unit)
    found = _words_on_a_count(line, lead, amount, count_settles) if counted else _words_on_a_measure(line, unit)
    found = found or _from_the_pair(line, unit, amount, lead == 1 and count_settles, pair)
    if found is None or (found[2] != "each" and not longer and not _close(lead, amount)):
        return None
    return found


# ---------------------------------------------------------------------------
# An answer applied to a line
# ---------------------------------------------------------------------------


def facts_of(
    line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object], pair: Pair
) -> LineFacts:
    """
    ``check_facts`` with the second measure, for an answer about to be stored. A ``raw`` that does not
    name the food leaves it null, so the line stays due; the fallback to the line's own text is for an
    answer that named one. The answer's each-or-total fills what the words do not settle.
    """
    checked = check_facts(line, unit, amount, raw)
    for name in ("form", "g_per_ml", "g_each"):
        if raw.get(name) is not None and getattr(checked, name) is None:
            log.info("measure_facts: dropped %s %r, which its line cannot hold.", name, raw.get(name))
    also = also_measure(line, unit, amount, pair)
    each: Optional[EachOrTotal] = None
    if also is not None and line_kind(unit) is None:
        each = also[2] or checked.also_each
    return LineFacts(
        food=checked.food if "food" in raw else None,
        form=checked.form,
        g_per_ml=checked.g_per_ml,
        g_each=checked.g_each,
        also_each=each,
        also_amount=also[0] if also else None,
        also_unit=also[1] if also else None,
    )


def due(lines: Sequence[StructuredIngredient]) -> bool:
    """Whether a line still waits for an answer: an ingredient with an amount and no measure_food."""
    return any(x.kind == "ingredient" and x.amount is not None and x.measure_food is None for x in lines)


def fill_dict(line: Mapping[str, object], facts: LineFacts) -> dict[str, object]:
    """
    A stored line with ``facts`` in its null fields; every other key is as read. The second measure is
    one thing: its amount and unit are filled together, and its each-or-total only beside that measure.
    """
    out = dict(line)
    new: dict[str, object] = {
        "measure_food": facts.food,
        "measure_form": facts.form,
        "g_per_ml": facts.g_per_ml,
        "g_each": facts.g_each,
    }
    measure = {"also_amount": facts.also_amount, "also_unit": facts.also_unit}
    stored = {name: line.get(name) for name in measure}
    if stored == measure or not any(v is not None for v in stored.values()):
        new |= {**measure, "also_each": facts.also_each}
    out.update({name: value for name, value in new.items() if value is not None and line.get(name) is None})
    return out


def settle_measures(line: StructuredIngredient) -> None:
    """
    What a line keeps of these fields, in place, once REFINE has made it a heading or changed its amount:
    a heading nothing; any other line its facts, and a second measure only when that is each item's.
    """
    if line.kind == "heading":
        lost: Tuple[str, ...] = MEASURE_FIELDS
    elif line.also_each != "each":
        lost = ("also_amount", "also_unit", "also_each")
    else:
        return
    for name in lost:
        setattr(line, name, None)


# ---------------------------------------------------------------------------
# The one serialiser
# ---------------------------------------------------------------------------


def _refusal(line: StructuredIngredient) -> Optional[str]:
    """Why a line may not be written, or None."""
    heading, measures = line.kind == "heading", line_kind(line.unit)
    for name, value, (low, high), wrong_kind in (
        ("g_per_ml", line.g_per_ml, config.MEASURE_G_PER_ML, heading or measures is None),
        ("g_each", line.g_each, config.MEASURE_G_EACH, heading or measures is not None),
    ):
        if value is None:
            continue
        if wrong_kind:
            return f"{name} on a line of the wrong kind"
        if not low <= value <= high:  # NaN and infinity too
            return f"{name} out of range"
    if line.also_amount is not None:
        if not math.isfinite(line.also_amount):
            return "also_amount not finite"
        if not (line.also_unit or "").strip():
            return "also_amount with no also_unit"
    return None


def dump_lines(lines: Sequence[StructuredIngredient]) -> list[dict[str, Any]]:
    """
    The lines as they are stored, in place of ``model_dump`` by every writer of them. Only refuses: the
    caller has run the checks, so what it refuses is a defect.

    Raises:
        MeasureFactsError: a fact of the wrong kind, not finite or out of range, or an also_amount with
            no also_unit.
    """
    for line in lines:
        reason = _refusal(line)
        if reason is not None:
            raise MeasureFactsError(f"dump_lines(): ingredient '{line.id}': {reason}.")
    return [line.model_dump() for line in lines]
