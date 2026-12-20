"""
recipeparser/core/measure_words.py — the words reader: which written figure is a line's second measure.

It takes a line's words, its unit and its amount and gives a figure, its unit and, on a count line, whether
the words make it each item's or the total, or nothing (Cayenne's measure facts design, step 5, goal 1).
It is a leaf: it imports only ``config``, ``convention``, ``count_tokens``, ``numbers`` and ``unit_kinds``, and it
names no measure field, so ``measure_facts`` stays their one owner and calls it. Pure: no I/O.

Its restore of dropped counts reads the bracket grammar.
"""

from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache
from typing import Literal, NamedTuple, Optional, Tuple

from recipeparser import config
from recipeparser.core.convention import Convention, figure_pattern, figures, separators
from recipeparser.core.count_tokens import WORDS, count_value, measure_num, measure_value
from recipeparser.core.numbers import NUMBER, written_measures
from recipeparser.core.unit_kinds import VOLUME_WORDS, WEIGHT_WORDS, kind, singular

#: Whether a count line's second measure is each item's or the total; None where the words do not settle it.
Settled = Optional[Literal["each", "total"]]

#: A written figure: "1 1/2", "3/4", "250", "1.5" (``numbers.NUMBER``). REFINE's restore of dropped counts reads it.
_NUM = NUMBER.pattern

_WORD_FIGURE = rf"(?:(?:an?|{'|'.join(sorted(WORDS, key=len, reverse=True))})\b)"
# Figures and the spaces between them. A fraction after a space is a figure here and never part of the one before
# it: read both ways, a run of "1 ½" matches 2 ** n ways.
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


def writes_measure(line: str, amount: float, unit: Optional[str], conv: Convention) -> bool:
    """Whether ``line``, read under ``conv``, writes ``amount`` in ``unit`` (D3, Fix Roadmap F-011)."""
    tol = _tolerance(amount)
    return any(abs(v - amount) <= tol and _writes_unit(after, unit) for v, after in written_measures(line, conv))


def _bracket(low: str, num: str, unit: str, said: str) -> str:
    """A size in brackets, with the patterns of its range's lower end, its figure, its unit and what it says after."""
    return rf"\(\s*(?:about\s+)?(?:{low}\s*-?\s*(?:to|-)\s*)?{num}\s*-?\s*{unit}{said}\s*\)"


# A size in brackets: "(4- to 5-pound)", "(about 8 lb)", "(400g each)". Group 1 is the (larger)
# figure, group 2 its unit.
_SIZE_BRACKET = _bracket(rf"(?:{_NUM})", rf"({_NUM})", r"([a-z][a-z. ]*?)", r"(?:\s+each)?")
# A count with its size in brackets: "1 (4- to 5-pound) brisket", "2 (14-ounce) cans", "1 (400g) tin".
_BRACKETED_SIZE_RE = re.compile(rf"^\s*(?:{_NUM})\s*{_SIZE_BRACKET}", re.IGNORECASE)
_LEADING_COUNT_RE = re.compile(rf"^\s*({_NUM})")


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
# The patterns of a second measure
# ---------------------------------------------------------------------------

_MEASURE_WORD = "|".join(re.escape(w) for w in sorted(VOLUME_WORDS | WEIGHT_WORDS, key=len, reverse=True))


class _SizePatterns(NamedTuple):
    """The patterns of a second measure's size, as one convention writes its figures."""

    also_bracket: str  #: _SIZE_BRACKET, and a second figure after a slash ("(14-ounce/400 g)"), and a total
    also_bracket_re: "re.Pattern[str]"
    count_then_bracket: "re.Pattern[str]"  #: "2 (5-pound) chickens", "two (14-ounce) cans"
    times: "re.Pattern[str]"  #: "2 x 400 g tins"
    each_outside: "re.Pattern[str]"  #: "150 g each", never the end of a longer figure ("1,150 g each")


def _size_num(conv: Convention) -> str:
    """
    A size's figure as ``conv`` writes it, read by ``_figure_value``. Where the decimal mark is the point and the
    group the comma (English), it is today's ``NUMBER``: a comma group is never read here, so "1,150 g each" is not
    "150 g each" (the figure after a comma is read by ``_later``). Elsewhere it is ``convention.figure_pattern``:
    German "(1.500 g)" is 1500 g and "2 x 1,5 kg" 1.5 kg.
    """
    if separators(conv) == (".", ","):
        return _NUM
    return rf"\d+\s+\d+/\d+|\d+/\d+|{figure_pattern(conv)}"


@lru_cache(maxsize=None)
def _sizes(conv: Convention) -> _SizePatterns:
    num = _size_num(conv)
    also = _bracket(
        rf"(?P<low>{num})",
        rf"(?P<num>{num})",
        rf"(?P<unit>[a-z][a-z. ]*?)(?:\s*/\s*(?:{num})\s*-?\s*[a-z][a-z. ]*?)?",
        r"(?:\s+(?P<said>each|total|in\s+total|in\s+all|altogether))?",
    )
    return _SizePatterns(
        also_bracket=also,
        also_bracket_re=re.compile(also, re.IGNORECASE),
        count_then_bracket=re.compile(rf"{_LEADING.pattern}{also}", re.IGNORECASE),
        times=re.compile(
            rf"^\s*(?:{_NUM}|{_WORD_FIGURE})\s*[x×]\s*(?P<num>{num})\s*-?\s*(?P<unit>{_MEASURE_WORD})(?![^\W\d_])",
            re.IGNORECASE,
        ),
        each_outside=re.compile(
            rf"(?<![\d.,/⁄])(?P<num>{num})\s*-?\s*(?P<unit>{_MEASURE_WORD})\.?\s+each\b", re.IGNORECASE
        ),
    )


# What stands before the larger end of a range: "150-", "150 g to ".
_RANGE_BEFORE = re.compile(r"[\d¼-¾⅐-⅞]\s*[a-z.]*\s*(?:-|–|—|\bto\b|\bor\b)\s*$", re.IGNORECASE)
_RANGE_AFTER = re.compile(rf"\s*(?:-|–|—|\bto\b|\bor\b)\s*(?:$|{_ONE})", re.IGNORECASE)
# What lies between the ends of a range, a unit of the first aside: "280-300", "4- to 5", "280 g to 300 g".
_RANGE_GAP = re.compile(r"\s*-?\s*(?P<unit>[a-z. ]*?)\s*(?:-|–|—|\bto\b|(?P<or>\bor\b))\s*", re.IGNORECASE)


@lru_cache(maxsize=None)
def _extra(conv: Convention) -> "re.Pattern[str]":
    """The extra a line adds to its amount, as ``conv`` writes it: "plus 1 extra", "plus 2 to serve", "and 1 extra"."""
    return re.compile(
        rf"\bplus\s+(?:an?\s+)?(?:extra\s+|additional\s+|another\s+|further\s+)?(?P<plus>{measure_num(conv)})"
        rf"|\band\s+(?P<more>{measure_num(conv)})\s+extra\b",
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


def _leading_figure(line: str, unit: Optional[str], conv: Convention) -> Optional[float]:
    """
    The line's first figure: one it opens with in words ("two", "a", "a dozen"), else the first it writes
    ("About 1 cup"), read under ``conv``. None when it has none, or gives a range, which is not a figure.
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
        written = written_measures(line, conv)
        if not written:
            return None
        value, after = written[0]
    return None if _RANGE_AFTER.match(after) else value


def _one_covers(line: str, lead: Optional[float], amount: float, conv: Convention) -> int:
    """
    How much of a line its leading 1 counts: all of it when the amount is 1, what stands before the extra
    that makes up the amount ("1 can (400 g), plus 1 extra", 2), and nothing otherwise. A "1", "a" or "one"
    that is not the amount is part of a longer number or one of two ("1 and 1/2", "a couple", "1 pair").
    """
    if lead != 1:
        return 0
    if _close(1, amount):
        return len(line)
    extra = _extra(conv).search(line) if line.startswith("1") else None
    if extra is None:
        return 0
    try:
        more = measure_value(extra.group("plus") or extra.group("more"), conv)
    except ZeroDivisionError:
        return 0
    return extra.start() if more is not None and _close(1 + more, amount) else 0


def _written_size(m: "re.Match[str]", conv: Convention) -> Optional[Tuple[float, str]]:
    """
    A pattern's figure and unit, read under ``conv``, when it is a weight or volume above zero. A range whose
    ends are not in order is none: "(1-1/2 pound)" is one and a half.
    """
    value = _figure_value(m.group("num"), conv)
    if value is None:
        return None
    low = m.groupdict().get("low")
    if low is not None:
        low_value = _figure_value(low, conv)
        if low_value is None or not low_value < value:
            return None
    unit = m.group("unit").strip()
    return (value, unit) if value > 0 and math.isfinite(value) and kind(unit) is not None else None


def _said(m: "re.Match[str]") -> Settled:
    """What a bracket itself says of its figure."""
    said = (m.group("said") or "").lower()
    return "each" if said == "each" else "total" if said else None


def _size_brackets(line: str, conv: Convention) -> "list[re.Match[str]]":
    return [m for m in _sizes(conv).also_bracket_re.finditer(line) if kind(m.group("unit")) is not None]


def _words_on_a_count(
    line: str, lead: Optional[float], amount: float, covered: int, dozen: bool, conv: Convention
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

    sizes = _sizes(conv)
    brackets = _size_brackets(line, conv)
    m = sizes.count_then_bracket.match(line)
    if m and settles(m) and (size := _written_size(m, conv)):
        if len(brackets) > 1 and not _close(lead, amount):
            return None  # "1 (14-ounce) can, plus 1 (8-ounce)": not each item's of them all
        return (*size, _said(m) or "each")
    m = sizes.times.match(line)
    if m and settles(m) and (size := _written_size(m, conv)):
        return (*size, "each")
    rest = sizes.also_bracket_re.sub("()", line)
    outside = [m for m in sizes.each_outside.finditer(rest) if not _RANGE_BEFORE.search(rest[: m.start()])]
    if len(brackets) + len(outside) != 1:
        return None
    if outside:
        size = _written_size(outside[0], conv)
        return (*size, "each") if size else None
    found = brackets[0]
    size = _written_size(found, conv)
    settled: Settled = _said(found) or ("each" if lead == 1 and settles(found) else None)
    if size is None or (found.group("low") and settled != "each"):
        return None
    return (*size, settled)


def _words_on_a_measure(line: str, unit: Optional[str], conv: Convention) -> Optional[Tuple[float, str, Settled]]:
    """The figure in brackets straight after a weight or volume line's amount and unit, unless it is each item's."""
    lead = _LEADING_ANY_CASE.match(line)
    opens = line.find("(", lead.end()) if lead else -1
    if lead is None or opens < 0 or _unit_words(line[lead.end() : opens]) != _unit_words(unit):
        return None
    m = _sizes(conv).also_bracket_re.match(line, opens)
    size = _written_size(m, conv) if m and not m.group("low") and _said(m) != "each" else None
    return (*size, None) if size else None


def _a_range_gap(after: str, unit: str) -> bool:
    """Whether ``after``, what lies between two figures, makes them the ends of a range in ``unit``."""
    m = _RANGE_GAP.fullmatch(after)
    if m is None:
        return False
    between = _unit_words(m.group("unit"))
    # "2 or 3 cups" is a range; "250 g or 2 cups" is not.
    return not between or (between == _unit_words(unit) and m.group("or") is None)


# ---------------------------------------------------------------------------
# Every other figure a line writes: the slash, a later bracket, "about" after a comma, "or"
# ---------------------------------------------------------------------------

_GLYPH = "¼-¾⅐-⅞"
#: Never the end of a longer figure: "1,150", "1.5", ". 6", "1/2" ("cup/240 g" is a figure after a slash).
_FIGURE_STARTS = r"(?<![\d.,⁄])(?<!\d/)(?<![\s(\[]\.\s)"
_HOW_FULL = (
    r"(?:(?:loosely|lightly|firmly|well|tightly)\s+)?"
    r"(?:heap(?:ing|ed)|packed|level|scant|generous|rounded|pressed[\s-]down)"
)


class _LaterPatterns(NamedTuple):
    """The patterns of a line's later figures, as one convention writes them."""

    any_figure: "re.Pattern[str]"  #: any figure, never the end of a longer one
    #: A weight or volume a line writes: "240 g", "5 ½ oz", "⅓ packed cup", "15-ounce" (``joined``), "250g".
    written: "re.Pattern[str]"
    #: A weight or volume straight after a comma, with no "each" in its part: another ingredient ("1 egg, ⅛ tsp salt").
    another_ingredient: "re.Pattern[str]"


@lru_cache(maxsize=None)
def _later(conv: Convention) -> _LaterPatterns:
    """
    A later figure as ``conv`` writes it: a mixed number, a fraction, a figure of ``convention.figure_pattern``
    ("1,500", "1.500", "1,5", and French "1 500" or Swiss "1'500"), and a fraction glyph alone or after a whole ("½",
    "5 ½", "3½"); each read by ``_figure_value``. Under English the figure is today's, commas and points only.
    """
    num = rf"\d+\s+(?:and|&)\s+\d+/\d+|\d+\s*[{_GLYPH}]|\d+\s+\d+/\d+|\d+/\d+|{figure_pattern(conv)}|[{_GLYPH}]"
    written = re.compile(
        rf"{_FIGURE_STARTS}(?P<num>{num})\s*(?P<joined>-)?\s*(?:{_HOW_FULL}\s+)?"
        rf"(?P<word>(?:{_MEASURE_WORD})(?![^\W\d_])\.?)",
        re.IGNORECASE,
    )
    return _LaterPatterns(
        any_figure=re.compile(rf"{_FIGURE_STARTS}(?:{num})"),
        written=written,
        another_ingredient=re.compile(rf",\s*(?:and\s+)?{written.pattern}(?![^,;]*\beach\b)", re.IGNORECASE),
    )

_METRIC = re.compile(
    r"g|gm|gms|grams?|kg|kgs|kilos?|kilograms?|ml|mls|millilit(?:er|re)s?|l|lit(?:er|re)s?|cl|dl"
    r"|(?:centi|deci)lit(?:er|re)s?",
)
_ABOUT = r"(?:about|approximately|approx\.?|roughly|around|nearly|~|≈)"
#: "about N u" after a comma: ", about 250 g", ", each about ½ pound".
_COMMA_ABOUT = re.compile(rf",\s*(?P<each>each\s+)?{_ABOUT}\s*$", re.IGNORECASE)
_OR = re.compile(rf"\bor\s+(?:{_ABOUT}\s*)?$", re.IGNORECASE)
_SLASH = re.compile(rf"\s*/\s*(?:{_ABOUT}\s*)?", re.IGNORECASE)
#: A count, its words, and a slash: "3 eggs / ".
_COUNT_SLASH = re.compile(r"(?:[^,;()\[\]/]|\d/\d)*/\s*")
#: Words alone before a run-on figure: "1 cup tapioca pearls 160 grams", "50 g rye flour about 1/3 cup".
_RUN_ON = re.compile(rf"(?:[^\W\d_]|[\s'’-])*?(?:\b{_ABOUT}\s*)?", re.IGNORECASE)
#: What a run on may not carry: another food, a use, or a substitute.
_NOT_RUN_ON = re.compile(r"\b(?:or|and|plus|minus|with|for|from|to|than|per|each|makes?|yields?|serves?)\b", re.I)
#: The end of a run-on figure's words: the line's end, a mark or a bracket.
_RUN_ENDS = re.compile(r"\s*(?:$|[,;(\[])")
#: What adds to a figure: "¾ cup plus 2 tbsp", "1 cup minus 1 tbsp".
_SUM = re.compile(r"\s*(?:\bplus\b|\+|\bminus\b|\band\b)\s*", re.IGNORECASE)
_EACH_AFTER = re.compile(r"\s*each\b", re.IGNORECASE)
_SAID_TOTAL = re.compile(r"\b(?:total|in\s+total|in\s+all|altogether)\b", re.IGNORECASE)
_A_FRACTION = rf"(?:\b(?:half|third|thirds|quarter|quarters)|[{_GLYPH}]|\d+/\d+)\s+(?:of\s+)?"
_OF_A_RECIPE = r"(?:recipe|batch|batter|dough|mixture|quantity|amount)\b"
#: A fraction of a recipe: "½ the recipe", "a third of the batter", and a line that opens "¼ recipe pesto" ("or ½
#: recipe" after a shop-bought pastry's measure is its alternative, and the measure stands; "½ batter (100 g)"
#: names no recipe).
_PART_OF_A_RECIPE = re.compile(
    rf"{_A_FRACTION}(?:the|this|a)\s+{_OF_A_RECIPE}|^\s*{_A_FRACTION}(?:recipe|batch)\b", re.IGNORECASE
)
#: Before a bracket's figure: a sub-recipe, a page, another food, a use or a yield ("(see crust, 250 g)").
_ELSEWHERE = re.compile(
    r"\b(?:see|recipes?|pages?|pg|makes?|making|yields?|serves?|for|from|reserv\w*|divided|into|per|with|then"
    r"|batch|batter|dough|mixture|of\s+the|of\s+which)\b|\+|=",
    re.IGNORECASE,
)
#: Between a line's own measure and a bracket: another food's or a use's bracket follows ("plus some (¾ cup) stock").
_BEFORE_A_BRACKET = re.compile(r"\b(?:plus|reserv\w*)\b|\+", re.IGNORECASE)
#: An extra with no figure: "plus more for kneading" is not another food.
_PLUS_MORE = re.compile(r"\bplus\s+(?:more|extra|additional)\b[^,;(\[]*", re.IGNORECASE)
#: "or" and a count: a substitute with a count of its own ("3 tomatoes, or 1 (14-ounce) can").
_OR_A_COUNT = re.compile(rf"\bor\s+(?:{_ONE})\s", re.IGNORECASE)
#: A part of a counted food, not the food: "2 lemons (juice of, about 6 tbsp)".
_A_PART = re.compile(r"\b(?:zest|juice|juiced|rind|seeds)\b", re.IGNORECASE)
#: What the food is when it is weighed or measured; a cut ("grated", "sliced") is none.
_STATES = frozenset({
    "cooked", "uncooked", "raw", "fresh", "dried", "dry", "frozen", "thawed", "defrosted", "drained", "undrained",
    "soaked", "unsoaked", "rehydrated", "reconstituted", "boiled", "trimmed", "untrimmed", "shelled", "unshelled",
    "peeled", "unpeeled", "pitted", "unpitted", "boned", "deboned", "boneless", "hulled", "cleaned",
    # A measure taken before or after a change: "(2 oz after rehydrating)", "325 g once peeled".
    "before", "after", "once",
})
#: The words a bracket of sizes holds besides its figures: "(about 5 oz; 155 g)", "(12-ounce, or 340 g)".
_SIZE_TALK = frozenset({
    "about", "approximately", "approx", "roughly", "around", "nearly", "or", "each", "total", "in", "all",
    "altogether", "heaping", "heaped", "packed", "level", "scant", "generous", "rounded", "loosely", "lightly",
    "firmly", "well", "tightly", "plus", "minus", "by", "weight", "volume",
})
_NOT_THE_FOOD = frozenset({"of", "the", "a", "an"})


def _letters(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"[^\W\d_]+", text.lower())]


def _measured(unit: Optional[str]) -> Optional[str]:
    """A unit without the words for how full it is: "packed cups" is "cups"."""
    return re.sub(rf"^{_HOW_FULL}\s+", "", (unit or "").strip(), flags=re.IGNORECASE) if unit else unit


def _figure_value(num: str, conv: Convention) -> Optional[float]:
    """
    A figure of ``_later(conv)`` or of ``_sizes(conv)`` by value, read under ``conv``; None for a zero denominator or
    two figures. Every figure ``convention.figure_pattern`` matches ("1,5", "1.500", "1 500" in French, "1'500" in
    Swiss German) is read by ``convention.figures``; only a mixed number or a fraction reaches ``_size_value``.
    """
    num = re.sub(r"\s+(?:and|&)\s+", " ", num)
    glyph = re.fullmatch(rf"(\d*)\s*([{_GLYPH}])", num)
    if glyph:
        return float(glyph.group(1) or 0) + unicodedata.numeric(glyph.group(2))
    if re.fullmatch(figure_pattern(conv), num):
        read = figures(num, conv)
        return read[0][0] if len(read) == 1 else None
    try:
        return _size_value(num)
    except ZeroDivisionError:
        return None


def _system(word: Optional[str]) -> Tuple[Optional[str], bool]:
    """What a unit measures, and whether it is metric: "cup" and "ml" are one kind of two systems."""
    word = _measured(word)
    return kind(word), _METRIC.fullmatch(re.sub(r"\.$", "", (word or "").strip().lower())) is not None


def _bracket_of(line: str, at: int) -> Optional[Tuple[int, int]]:
    """The innermost bracket ``at`` stands in, open and close (the line's end when it is never closed)."""
    opens: list[int] = []
    for i, c in enumerate(line[:at]):
        if c in "([":
            opens.append(i)
        elif c in ")]" and opens:
            opens.pop()
    if not opens:
        return None
    depth, end = 0, len(line)
    for i in range(at, len(line)):
        if line[i] in "([":
            depth += 1
        elif line[i] in ")]":
            if depth == 0:
                end = i
                break
            depth -= 1
    return opens[-1], end


def _a_list(inside: str, conv: Convention) -> bool:
    """Whether a bracket lists the measures of other things: "(1 cup flour, 1 tsp baking powder)"."""
    written = _later(conv).written
    parts = [p for p in re.split(r"[,;]|\band\b", inside) if written.search(p)]
    return sum(1 for p in parts if set(_letters(written.sub(" ", p))) - _SIZE_TALK) > 1


#: A count of pieces to a weight: "21/25 count", "31/40 size", "51 to 60 size". Prawns are sold so, as prepared.
_SIZE_COUNT = re.compile(r"\d+\s*(?:/|-|–|to)\s*\d+\s*(?:count|ct|size)\b", re.IGNORECASE)
#: How prawns sold by count are prepared: beside a count of pieces, "peeled and deveined" is the food as sold.
_AS_SOLD = frozenset({"peeled"})
#: "total trimmed weight" is what the figure weighs, not a change after it; "cooked weight" and "dry weight" are.
_TRIMMED_WEIGHT = re.compile(r"\btrimmed\s+weight\b", re.IGNORECASE)


def _another_state(segment: str, rest: str) -> bool:
    """
    Whether ``segment`` gives the food a state its line's other words do not: "(200 g uncooked)". "trimmed weight"
    names the figure's own weight, and beside a count of pieces ("21/25 count, peeled and deveined") "peeled" is the
    food as sold; neither is a change. "before", "after" and "once", and any other state, still are.
    """
    states = set(_letters(_TRIMMED_WEIGHT.sub(" ", segment))) & _STATES - set(_letters(rest))
    if _SIZE_COUNT.search(segment):
        states -= _AS_SOLD
    return bool(states)


def _ends_a_range(line: str, figures: "list[re.Match[str]]", m: "re.Match[str]", unit: str) -> bool:
    """Whether a written figure is one end of a range in ``unit``, by what lies between it and its neighbours."""
    at = next((j for j, f in enumerate(figures) if f.start() == m.start()), None)
    if at is None:
        return False
    before = at > 0 and _a_range_gap(line[figures[at - 1].end() : m.start()], unit)
    after = at + 1 < len(figures) and _a_range_gap(line[figures[at].end() : figures[at + 1].start()], unit)
    return before or after


def _a_substitute(line: str, food_from: int, at_or: int, m: "re.Match[str]", unit: Optional[str]) -> bool:
    """
    Whether a figure after "or" is a substitute. The words after it, up to a mark, must be the food's words as the
    line wrote them before "or", or none; straight after a weight or volume line's own measure the words after it
    are the food. A count line has no measure of its own to stand beside: "A 2-inch piece or ½ tsp dried peel".
    """
    said = _letters(re.sub(r"\([^)]*\)?", " ", line[food_from:at_or]))
    food = set(said) - _NOT_THE_FOOD - set(_letters(unit or ""))
    after = set(_letters(re.split(r"[,;(\[]", line[m.end() :], maxsplit=1)[0])) - _NOT_THE_FOOD
    return (kind(unit) is None and not food) or (bool(food) and bool(after) and after != food)


def _one_of_two_sizes(line: str, m: "re.Match[str]", later: "list[re.Match[str]]") -> bool:
    """
    Whether a count line writes another size past ``m`` after "or", "plus" or "and" and a count: "1 ham (7 lb) or 2
    small (3 lb)", "1 (14-ounce) can and 1 (8-ounce) can".
    """
    for w in later:
        gap = line[m.end() : w.start()]
        if re.search(rf"\b(?:or|plus)\b|\+|\band\s+(?:{_ONE})\s", gap, re.I) and set(_letters(gap)) - _SIZE_TALK:
            return True
    return False


class _Scan(NamedTuple):
    """A line's weights and volumes past its own measure, and what reading them needs."""

    line: str
    written: "list[re.Match[str]]"  #: every weight or volume past the line's own measure, in order
    figures: "list[re.Match[str]]"  #: every figure of the line
    own_end: int  #: where the line's own measure ends: its start on a count line
    lead_end: int  #: where its leading amount ends


def _scan(reading: "_Reading", unit: Optional[str], amount: float) -> _Scan:
    """
    The figures past a line's own measure. On a weight or volume line its own is its first figure when that leads
    or is its amount in its unit, with what a sum adds to it ("¾ cup plus 2 tbsp / 100 g"). A bare "c" past it is a
    temperature as often as a cup ("(at 180 C)"), so it is not read.
    """
    line = reading.line
    lead = _LEADING_ANY_CASE.match(line)
    lead_end = lead.end() if lead else 0
    later = _later(reading.conv)
    written, own_end = list(later.written.finditer(line)), 0
    if not reading.counted:
        own_end = lead_end
        first = written[0] if written else None
        if first and (
            first.start() < lead_end
            or (
                _close(_figure_value(first.group("num"), reading.conv), amount)
                and _unit_words(first.group("word")) == _unit_words(_measured(unit))
            )
        ):
            own, written = first, written[1:]
            # A sum ("¾ cup plus 1 tbsp") or a second unit ("1 lb 3 oz") is part of the line's own measure.
            while written and _adds_to(line, own, written[0]) and kind(written[0].group("word")) == kind(unit):
                own, written = written[0], written[1:]
            own_end = own.end()
    elif (
        written
        and _unit_words(written[0].group("word")) == _unit_words(_measured(unit))
        and (written[0].start() < lead_end or _close(_figure_value(written[0].group("num"), reading.conv), amount))
    ):
        # A count line whose unit is a measure with a fullness word ("1/2 packed cup/100 g"): that is its own figure.
        own_end, written = written[0].end(), written[1:]
    written = [m for m in written if m.group("word").lower() != "c"]
    return _Scan(line, written, list(later.any_figure.finditer(line)), own_end, lead_end)


def _runs_on(line: str, words: str, m: "re.Match[str]") -> bool:
    """Whether ``m`` runs on from the line's own measure past its food's words alone, and ends them."""
    return bool(
        words.strip() and _RUN_ON.fullmatch(words) and not _NOT_RUN_ON.search(words) and _RUN_ENDS.match(line, m.end())
    )


def _outermost(line: str, at: int) -> Optional[int]:
    """Where the outermost bracket ``at`` stands in opens: "(20-oz [567-g])" is one bracket of sizes."""
    depth, opened = 0, None
    for i, c in enumerate(line[:at]):
        if c in "([":
            opened = i if depth == 0 else opened
            depth += 1
        elif c in ")]" and depth:
            depth -= 1
    return opened if depth else None


def _adds_to(line: str, m: "re.Match[str]", nxt: "re.Match[str]") -> bool:
    """Whether the figure after ``m`` adds to it: a sum ("¾ cup plus 2 tbsp") or two units' measure ("1 lb 2 oz")."""
    gap = line[m.end() : nxt.start()]
    if gap.strip() == "":
        return kind(m.group("word")) == kind(nxt.group("word"))
    return _SUM.fullmatch(gap) is not None and _system(m.group("word")) == _system(nxt.group("word"))


def _a_count_settles(reading: "_Reading", m: "re.Match[str]", said: Settled) -> Settled:
    """Each where a count of one covers the figure ``m`` (not a dozen's), else ``said``."""
    if not reading.dozen and reading.lead == 1 and m.end() <= reading.covered:
        return "each"
    return said


def _after_another_food(line: str, start: int, opens: int) -> bool:
    """
    Whether a weight or volume line's bracket follows "or", a figure and another food: "1 lb knuckle or 2 trotters
    (900 g)" is the substitute's size. A bracket before the "or" ("1 lb 5 oz (600 g) knuckle or 2 lb (900 g)
    trotter") is not, nor one after a list of the food's names ("4 oz feta or queso fresco (about 1 cup)").
    """
    return _OR_A_COUNT.search(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", line[start:opens])) is not None


def _a_total(line: str, m: "re.Match[str]", value: float, closes: int, conv: Convention) -> bool:
    """
    Whether a bracket says its figure ``m`` is the total. Another figure in ``m``'s own unit beside it ("(450 g; 900 g
    total)", "(450 g; total 900 g)") is what "total" names, and leaves ``m`` open; the same total in another unit
    ("(about 1 ¼ pounds; 560 g total)") does not.
    """
    tail = line[m.end() : closes]
    if not _SAID_TOTAL.search(tail):
        return False
    own = _unit_words(m.group("word"))
    for w in _later(conv).written.finditer(tail):
        if _unit_words(w.group("word")) == own and not _close(_figure_value(w.group("num"), conv), value):
            return False
    return True


def _in_a_bracket(
    reading: "_Reading", scan: _Scan, m: "re.Match[str]", value: float, bracket: Tuple[int, int], sizes: int
) -> Optional[Tuple[float, str, Settled]]:
    """
    A bracket's figure, or None where the bracket is refused: a sub-recipe, a page, another food, a use, a list,
    a state the line does not have, a part of a counted food, a container's size, or each item's on a weight or
    volume line. On a count line it settles as today: what it says, else each for a count of one, if it is the
    line's only bracket of sizes.
    """
    line, word = scan.line, m.group("word")
    inside = line[bracket[0] + 1 : bracket[1]]
    part = re.split(r"[,;]", line[m.end() : bracket[1]], maxsplit=1)[0]
    if _ELSEWHERE.search(line[bracket[0] : m.end()] + part) or re.search(r"\bor\b", line[bracket[0] : m.start()], re.I):
        return None
    between = _PLUS_MORE.sub(" ", line[scan.own_end : bracket[0]])
    if _BEFORE_A_BRACKET.search(between) or (
        reading.counted and (_OR_A_COUNT.search(between, scan.lead_end) or _A_PART.search(between, scan.lead_end))
    ):
        return None  # another food's bracket ("…, plus some (¾ cup) stock"), a substitute's, or a part's
    if not reading.counted and _after_another_food(line, scan.lead_end, bracket[0]):
        return None
    outside = line[: bracket[0]] + line[bracket[1] + 1 :]
    if _a_list(inside, reading.conv) or _another_state(inside, outside) or (reading.counted and _A_PART.search(inside)):
        return None
    if m.group("joined") and not reading.counted:
        return None  # a container's size: "2 cups (one 15-ounce can)"
    each = _EACH_AFTER.match(part) is not None
    if not reading.counted:
        return None if each else (value, word, None)
    said: Settled = "each" if each else "total" if _a_total(line, m, value, bracket[1], reading.conv) else None
    opens = _outermost(line, m.start())
    if said is None and not reading.dozen and opens is not None and _LEADING_ANY_CASE.fullmatch(line[:opens]):
        said = "each"  # straight after the count: "2 (14-oz [400-g]) cans"
    return (value, word, said or (_a_count_settles(reading, m, None) if sizes == 1 else None))


def _second_figure(reading: "_Reading", unit: Optional[str], amount: float) -> Optional[Tuple[float, str, Settled]]:
    """
    The first weight or volume written past the line's own measure, of the other kind or system on a weight or volume
    line: after a slash ("1 cup / 240 g"), in a bracket ("½ lb mushrooms (about 2 cups)"), after a comma and "about"
    ("1 large potato, about 250 g") or after "or" ("1 lb or about 2 cups livers"). Any other figure first, a range,
    a substitute or a refusal gives nothing; a sum is no figure, and the next one is read. On a count line a bracket
    settles as today, a size straight after the count is each item's, and the rest are totals unless the words say
    each.
    """
    scan = _scan(reading, unit, amount)
    line, counted, written = scan.line, reading.counted, scan.written
    own = _system(unit)
    sizes = len({_outermost(line, m.start()) for m in written} - {None})
    previous, summed = scan.own_end, -1
    for i, m in enumerate(written):
        word = m.group("word")
        value = _figure_value(m.group("num"), reading.conv)
        before, previous = line[previous : m.start()], m.end()
        if value is None or not 0 < value < math.inf or _ends_a_range(line, scan.figures, m, word):
            return None
        nxt = written[i + 1] if i + 1 < len(written) else None
        if i <= summed:
            continue
        if nxt is not None and _adds_to(line, m, nxt):
            summed = i + 1  # "¾ cup plus 2 tbsp", "1 lb 2 oz": no one figure
            continue
        other = counted or _system(word) != own
        if counted and _one_of_two_sizes(line, m, written[i + 1 :]):
            return None
        bracket = _bracket_of(line, m.start())
        if bracket and bracket[0] >= scan.own_end:
            if not other:
                continue
            return _in_a_bracket(reading, scan, m, value, bracket, sizes)
        each = _EACH_AFTER.match(line, m.end()) is not None
        if counted and _LEADING_ANY_CASE.fullmatch(before):
            return (value, word, "each")  # a size straight after the count: "2 8-oz steaks"
        about, at_or = _COMMA_ABOUT.search(before), _OR.search(before)
        if _SLASH.fullmatch(before) or (counted and scan.lead_end and _COUNT_SLASH.fullmatch(before)):
            if not other:
                continue  # "2 pints / 1 quart / 1 litre": the first of the other kind or system
        elif about is not None:
            segment = re.split(r"[,;(\[]", line[m.start() :], maxsplit=1)[0]
            rest = line[: m.start()] + line[m.start() + len(segment) :]
            if _another_state(segment, rest) or (counted and _A_PART.search(segment)):
                return None
            each = each or about.group("each") is not None
        elif at_or is not None:
            if _a_substitute(line, scan.lead_end, m.start() - len(at_or.group(0)), m, unit):
                return None
        elif not _runs_on(line, before[scan.lead_end :] if counted and m.start() == len(before) else before, m):
            return None  # another ingredient's figure, or words between that are not the food's alone
        if not other or (m.group("joined") and not counted):
            return None
        if not counted:
            return None if each else (value, word, None)
        return (value, word, "each" if each else _a_count_settles(reading, m, "total"))
    return None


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
    conv: Convention  #: the convention its figures are read under


def _read_words(line: str, unit: Optional[str], amount: float, conv: Convention) -> _Reading:
    """The words' second measure of a line whose amount is above zero, and what the rule after it needs."""
    line = re.sub(r"\s+", " ", line).strip()
    lead = _leading_figure(line, unit, conv)
    counted = kind(unit) is None  # one rule for a line's kind: ``unit_kinds.kind``, as ``measure_facts`` reads it
    covered, dozen = _one_covers(line, lead, amount, conv), _by_the_dozen(line, unit)
    if counted:
        found = _words_on_a_count(line, lead, amount, covered, dozen, conv)
    else:
        found = _words_on_a_measure(line, unit, conv)
    return _Reading(line, lead, counted, covered, dozen, found, conv)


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
    if not reading.counted or reading.lead != 1 or writes_measure(one, found[0], found[1], reading.conv):
        return None
    return found


def _in_two_units(reading: _Reading, unit: Optional[str]) -> Optional[float]:
    """
    The leading figure of a weight or volume line whose own measure is written in two units ("1 lb 3 oz"), else None.
    The stored amount is that figure or the whole in the first unit, between it and the next whole one (1.1875).
    """
    if reading.counted:
        return None
    lead = _LEADING_ANY_CASE.match(reading.line)
    written = list(_later(reading.conv).written.finditer(reading.line))
    if lead is None or len(written) < 2 or written[0].start() >= lead.end():
        return None
    first, second = written[:2]
    if reading.line[first.end() : second.start()].strip() or kind(first.group("word")) != kind(second.group("word")):
        return None
    if _unit_words(first.group("word")) != _unit_words(unit) or kind(unit) is None:
        return None
    return _figure_value(first.group("num"), reading.conv)


def _today_refused(reading: _Reading, unit: Optional[str]) -> bool:
    """
    Whether what the words read before step 5 found is refused now: on a weight or volume line one of the same kind
    and system ("½ pint (1 cup)"), and on a count line a bracket's figure after another ingredient's ("1 egg, ⅛ tsp
    salt, and ½ tsp oil (3 ml)") or after a part of the food ("1 lemon, ½ juiced (about 30 ml)").
    """
    if not reading.counted:
        return reading.found is not None and _system(reading.found[1]) == _system(unit)
    if reading.found is None:
        return False
    value, line, conv = reading.found[0], reading.line, reading.conv
    found_at = [m.start() for m in _size_brackets(line, conv) if (_written_size(m, conv) or (None,))[0] == value]
    found_at += [
        m.start() for m in _sizes(conv).each_outside.finditer(line) if _figure_value(m.group("num"), conv) == value
    ]
    count = _later(conv).any_figure.search(reading.line)
    if found_at and count is not None and _A_PART.search(reading.line, count.end(), min(found_at)):
        return True  # a part named after the count is not the counted food; "zest of 1 lime (…)" names its food
    other = _later(conv).another_ingredient.search(reading.line)
    return other is not None and (not found_at or min(found_at) > other.start())


def read_second_measure(
    line: str, unit: Optional[str], amount: float, conv: Convention
) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure as a line's words give it: its amount, its unit, and on a count line whether it
    is each item's or the total, None where the words do not settle it. Nothing for a line with no amount above
    zero, one too long for its words to be read, or one that writes a fraction of a recipe. Its lead, its extra
    and its later figures are read under ``conv``, whose language must be known: it settles one amount (D3).
    """
    if conv.language is None:
        raise ValueError("a second measure is read under a known language")
    if amount is None or not amount > 0 or _too_long(line, unit) or _PART_OF_A_RECIPE.search(line):
        return None
    reading = _read_words(line, unit, amount, conv)
    if reading.found is not None and _today_refused(reading, unit):
        if reading.counted:
            return None
        reading = reading._replace(found=None)
    found = reading.found or _second_figure(reading, unit, amount)
    whole = _in_two_units(reading, unit)
    if found is not None and whole is not None and whole < amount < whole + 1:
        return found  # "1 lb 3 oz (540 g)" stored as 1.1875 lb: the line's own amount, in its first unit
    return _kept_by_the_lead(reading, amount, found)
