"""
recipeparser/core/temperatures.py — find the temperatures a direction states and wrap each in a
temperature token (Cayenne's oven temperatures design, D2-D5), for the backfill and after REFINE's model.

Deterministic, and only for the forms that leave no doubt: a figure with its unit ("350°F", "180C",
"350 degrees F"), a Gas Mark, and runs of these that give one setting several ways ("180°C/160°C
fan/gas mark 4"), and a range in one scale ("155–160°F", "120-125°F (49-52°C)") as one reading, low end
first (Cayenne temperature ranges, P2). A bare number, a bare range and a described oven are left for the
model (``needs_model``); "18 and 21°C", a range with a fan figure, and one end of any range are never
tagged. No word changes: tokens are spliced around the text that is there.

Pure: no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from recipeparser.core.fat_tokens import TEMP_PREFIX, TOKEN_RE, celsius, locate, parse_temp_value, temp_token

_DEGREE = re.compile(
    r"(?<![\d.])(-?\d{1,3}(?:\.\d)?)\s*(?:(?:°|º|˚|degrees?\s+|deg\.?\s*)\s*(C|F|Celsius|Centigrade|Fahrenheit)\b|([℃℉]))",
    re.IGNORECASE,
)
# A range with its unit after the high end: "155–160°F", "155°F–160°F", "150°F to 155°F", "155-160 degrees F",
# "350 degrees to 375 degrees F", and one with a bare letter on both ends, "180C-200C" (F-978).
_DEGREE_RANGE = re.compile(
    r"(?<![\d.])(-?\d{1,3}(?:\.\d)?)\s*(?:[°º˚]\s*([CF])?|degrees?(?:\s+([CF])\b)?|(?-i:([CF]))\b)?"
    r"\s*(?:[-–—]|to)\s*(-?\d{1,3}(?:\.\d)?)\s*"
    r"(?:(?:°|º|˚|degrees?\s+|deg\.?\s*)\s*(C|F|Celsius|Centigrade|Fahrenheit)\b|([℃℉])|(?-i:(C|F))\b)",
    re.IGNORECASE,
)
_BARE = re.compile(r"(?<![\d.,])(\d{3})\s?(C|F)\b")  # case-sensitive: "180C", "350 F"; never "2 C flour"
_GAS = re.compile(
    r"\bgas(?:\s+mark)?\s*(¼|½|1/4|1/2|[1-9])"
    r"(?![\d/])(?!\s*(?:times?|burners?|rings?|hobs?|min(?:ute)?s?|hours?|hrs?|sec(?:ond)?s?)\b)",
    re.IGNORECASE,
)
_FAN_AFTER = re.compile(
    r"\s*(?:\(\s*)?(?:fan(?:[- ](?:forced|assisted))?|convection)(?:\s+oven)?(?:\s*\))?", re.IGNORECASE
)
_FAN_WORD = r"(?:fan(?:[- ](?:forced|assisted))?|convection)(?:\s+oven)?"
_FAN_BEFORE = re.compile(_FAN_WORD + r"[\s:]*$", re.IGNORECASE)
_GAP = re.compile(r"^[\s/,()\[\]]*(?:or)?[\s/,()\[\]]*(?:" + _FAN_WORD + r"[\s/,():\[\]]*)?$", re.IGNORECASE)
_CONVENTIONAL_CLOSE = re.compile(r"^(?:\s*(?:conventional|regular|standard)(?:\s+oven)?)?\s*\)", re.IGNORECASE)
_RANGE_BEFORE = re.compile(
    r"(?:\d\s*(?:°\s*[CF]?|degrees?(?:\s+[CF])?|(?-i:[CF]))?\s*(?:[-–—]|to)|\d\s*/|\d[\d.]*\s*(?:°\s*[CF]?)?\s+and)\s*$",
    re.IGNORECASE,
)
_RANGE_AFTER = re.compile(
    r"^\s*(?:[°º˚]\s*[CF]?\s*|degrees?(?:\s+[CF]\b)?\s*|(?-i:[CF])\b\s*)?(?:[-–—]|to)\s*\d", re.IGNORECASE
)
# "from 350 to 425°F" is a change of setting, never a range: tagged, the kitchen would drop the "to".
_FROM_BEFORE = re.compile(r"\bfrom\s*$", re.IGNORECASE)
_FAN_WITHIN = re.compile(r"\b" + _FAN_WORD, re.IGNORECASE)
_RANGE_WITHIN = re.compile(r"\d\s*(?:[°º˚]\s*[CF]?\s*)?(?:[-–—]|to)\s*\d", re.IGNORECASE)
# The unit words that belong to a figure the model quoted bare: "350" + " degrees", "550°" + "F".
_UNIT_AFTER = re.compile(
    r"(?:\s*[°º˚]\s*(?:[CF]\b)?|\s*degrees?(?:\s+(?:[CF]\b|Celsius|Fahrenheit|Centigrade))?|\s?(?-i:[CF])\b|\s*[℃℉])",
    re.IGNORECASE,
)
_OVEN_WORDS = re.compile(r"\b(?:oven|bake[sd]?|baking|roast(?:s|ed|ing)?|pre-?heat(?:s|ed|ing)?)\b", re.IGNORECASE)
# Words that make a figure a probe, oil or sugar reading rather than an oven setting. Not "centre",
# "temperature", "inside" or "water": the live library writes them in ordinary oven sentences ("a rack
# in the center of the oven", "reduce oven temperature", "a water bath"); a probe sentence names its
# thermometer or says the food reads/reaches the figure.
_PROBE_WORDS = re.compile(
    r"\b(?:thermometer|internal|reads?|registers?|reach(?:es|ed)?|shows?|core|probe"
    r"|oil|fry|frying|deep-fry|fat|syrup|sugar|caramel|candy|boil)\b",
    re.IGNORECASE,
)
_CLAUSE_START = ".,;!?("
_CLAUSE_END = ".,;!?)"
_DESCRIBED_OVEN = re.compile(r"\b(?:(?:very|moderately)\s+)?(?:slow|cool|moderate|hot|quick)\s+oven\b", re.IGNORECASE)
_BARE_OVEN_NUMBER = re.compile(
    # A degree sign followed by a unit is the rule's; a bare one ("375°") is the model's to read.
    r"(?<![\d.,/-])([1-4]\d\d|500)(?!\d|[.,]\d|/|\s*(?:[°º˚]\s*[CF]\b|[℃℉]|[-–—]|x|×|%|g\b|kg|ml|cm|mm|in\b|inch|min|hour|hr|sec|C\b|F\b))",
    re.IGNORECASE,
)
# Two bare oven figures joined as a range ("bake at 350-375"): the model's to read (temperature ranges P3).
_BARE_OVEN_RANGE = re.compile(
    r"(?<![\d.,/-])([1-4]\d\d|500)\s*(?:[-–—]|to)\s*([1-4]\d\d|500)"
    r"(?!\d|[.,]\d|\s*(?:[°º˚]\s*[CF]\b|[℃℉]|x|×|%|g\b|kg|ml|cm|mm|in\b|inch|min|hour|hr|sec|C\b|F\b))",
    re.IGNORECASE,
)
_MARKS = {"¼": 0.25, "1/4": 0.25, "½": 0.5, "1/2": 0.5}


@dataclass
class Found:
    start: int
    end: int
    value: str
    words: str


@dataclass
class _Reading:
    start: int
    end: int
    scale: str  # "C" | "F" | "gas"
    number: float
    fan: bool = False
    high: Optional[float] = None  # a range's high end; number is its low end


def _number(n: float) -> str:
    return str(int(n)) if n == int(n) else str(n)


def token_spans(text: str) -> List[Tuple[int, int]]:
    return [(m.start(), m.end()) for m in TOKEN_RE.finditer(text)]


def overlaps(start: int, end: int, spans: Sequence[Tuple[int, int]]) -> bool:
    return any(start < e and s < end for s, e in spans)


def _sentence(text: str, start: int, end: int) -> str:
    left = max(text.rfind(c, 0, start) for c in ".!?;")
    right = min((i for i in (text.find(c, end) for c in ".!?;") if i >= 0), default=len(text))
    return text[left + 1:right]


def _readings(text: str) -> List[_Reading]:
    spans = token_spans(text)
    found: List[_Reading] = []
    for m in _DEGREE_RANGE.finditer(text):
        if m.group(8) and not (m.group(4) and len(m.group(1)) == 3 and len(m.group(5)) == 3):
            continue  # a bare letter only on both ends of three-digit figures, as _BARE: "180C-200C", never "1C-2C"
        low_unit = m.group(2) or m.group(3) or m.group(4)
        unit = m.group(6) or m.group(7) or m.group(8)
        scale = "F" if unit[0].upper() == "F" or unit == "℉" else "C"
        low, high = float(m.group(1)), float(m.group(5))
        if (low_unit is None or low_unit.upper() == scale) and low < high \
                and not _FROM_BEFORE.search(text, 0, m.start()):
            found.append(_Reading(m.start(), m.end(), scale, low, high=high))
    for m in _DEGREE.finditer(text):
        unit = m.group(2) or m.group(3)  # a letter or word, or one of the one-character signs ℃ ℉
        scale = "F" if unit[0].upper() == "F" or unit == "℉" else "C"
        found.append(_Reading(m.start(), m.end(), scale, float(m.group(1))))
    for m in _BARE.finditer(text):
        found.append(_Reading(m.start(), m.end(), m.group(2), float(m.group(1))))
    for m in _GAS.finditer(text):
        mark = _MARKS.get(m.group(1)) or float(m.group(1))
        found.append(_Reading(m.start(), m.end(), "gas", mark))
    found.sort(key=lambda r: (r.start, -r.end))
    kept: List[_Reading] = []
    for r in found:
        if kept and r.start < kept[-1].end:
            continue  # "350°F" matched by both patterns: keep the first, longest
        if overlaps(r.start, r.end, spans):
            continue  # inside a token already there
        if _RANGE_BEFORE.search(text[:r.start]) or _RANGE_AFTER.match(text[r.end:]):
            continue  # one end of a range, or a range in a longer one ("18 and 21°C"): never tagged
        if r.scale != "gas":
            fan = _FAN_AFTER.match(text, r.end)
            if fan and fan.end() > r.end and not re.match(r"\s*\d", text[fan.end():]):
                r.end, r.fan = fan.end(), True  # "180°C fan"; not "180°C (fan 160°C)", where fan labels the next
            elif _FAN_BEFORE.search(text[:r.start]):
                r.fan = True  # "(fan 160°C)": the word before labels this figure
        kept.append(r)
    return kept


def _runs(text: str, readings: List[_Reading]) -> List[List[_Reading]]:
    runs: List[List[_Reading]] = []
    for r in readings:
        if runs and _GAP.match(text[runs[-1][-1].end:r.start]):
            runs[-1].append(r)
        else:
            runs.append([r])
    return runs


def _value(text: str, run: List[_Reading]) -> Optional[str]:
    degrees = [r for r in run if r.scale != "gas" and not r.fan]
    gas = [r for r in run if r.scale == "gas"]
    fans = [r for r in run if r.fan]
    main = degrees[0] if degrees else (gas[0] if gas else None)
    fan = fans[0] if fans else None
    if fan is not None and any(r.high is not None for r in run):
        return None  # a range never takes a fan figure, and a fan figure is never a range (G2)
    before = text[:run[0].start]
    clause = before[max(before.rfind(c) for c in _CLAUSE_START) + 1:]
    tail = text[run[-1].end:]
    clause += tail[:min((i for i in (tail.find(c) for c in _CLAUSE_END) if i >= 0), default=len(tail))]
    main_c = None if main is None or main.scale == "gas" else celsius(main.scale, main.number)
    oven = bool(gas or fan) or (
        _OVEN_WORDS.search(clause) is not None and _PROBE_WORDS.search(clause) is None
        and main_c is not None and main_c >= 100
    )
    parts: List[str] = []
    if main is not None:
        if main.scale == "gas":
            parts.append(f"gas{_number(main.number)}")
        elif main.high is not None:
            parts.append(f"{_number(main.number)}{main.scale}-{_number(main.high)}{main.scale}")
        else:
            parts.append(f"{_number(main.number)}{main.scale}")
    if oven and fan is None:
        parts.append("oven")
    if fan is not None:
        if main is not None:
            parts.append("oven")
        parts.append(f"fan={_number(fan.number)}{fan.scale}")
    value = ",".join(parts)
    return value if parse_temp_value(value) is not None else None


def find_temperatures(text: str) -> List[Found]:
    """Every clear temperature in ``text``, as runs; positions are ``text``'s. Never inside a token."""
    out: List[Found] = []
    for run in _runs(text, _readings(text)):
        start, end = run[0].start, run[-1].end
        words = text[start:end]
        if words.count("(") > words.count(")") and (close := _CONVENTIONAL_CLOSE.match(text[end:])):
            end += close.end()
            words = text[start:end]
        if words.count("[") > words.count("]") and (square := re.match(r"\s*\]", text[end:])):
            end += square.end()
            words = text[start:end]
        plain = [r for r in run if not r.fan]
        if len({r.scale for r in plain}) < len(plain):
            continue  # two figures of one scale: a range or an alternative, never tagged
        value = _value(text, run)
        if value is not None:
            out.append(Found(start, end, value, words))
    return out


def splice(text: str, found: Sequence[Found]) -> str:
    pieces: List[str] = []
    cursor = 0
    for f in sorted(found, key=lambda f: f.start):
        pieces.append(text[cursor:f.start])
        pieces.append(temp_token(f.value, f.words))
        cursor = f.end
    pieces.append(text[cursor:])
    return "".join(pieces)


def needs_model(text: str) -> bool:
    """Whether a step, after the splice, may still state a temperature only a model can read: a
    described oven, or a bare figure in a sentence about the oven."""
    plain = TOKEN_RE.sub(lambda m: " " if m.group(1).startswith("temp:") else m.group(2), text)
    if _DESCRIBED_OVEN.search(plain):
        return True
    for pattern in (_BARE_OVEN_NUMBER, _BARE_OVEN_RANGE):
        for m in pattern.finditer(plain):
            if _OVEN_WORDS.search(_sentence(plain, m.start(), m.end())):
                return True
    return False


def unit_end(text: str, end: int) -> int:
    """Where a temperature's words end once the unit words that follow ``end`` are taken in: a model
    quoting "350" in "350 degrees" would leave "degrees" outside, and the kitchen would read
    "180°C degrees"."""
    m = _UNIT_AFTER.match(text, end)
    return m.end() if m and not text.startswith("{{", m.end()) else end


def in_range(text: str, start: int, end: int, *, whole: bool = False) -> bool:
    """Whether the figure at ``text[start:end]`` is one end of a range ("500 to 550°", "18 and 21°C"),
    which is never tagged. With ``whole`` the span is itself a range a value holds, so only the text
    around it is read."""
    return bool((not whole and _RANGE_WITHIN.search(text[start:end])) or _RANGE_BEFORE.search(text[:start])
                or _RANGE_AFTER.match(text[end:]))


def place_temperature_mentions(text: str, mentions: Sequence[Tuple[str, str, str]]) -> Tuple[str, List[str]]:
    """Splice the model's ``(quote, context, value)`` mentions into ``text`` where each quote is found
    verbatim, outside every token, its words widened over the unit words that follow. A bad value, a
    quote not found or found twice without a context to tell them apart, one overlapping a token or
    another placement, or one that is part of a range, is dropped and reported."""
    dropped: List[str] = []
    placed: List[Found] = []
    for quote, context, value in mentions:
        parsed = parse_temp_value(value)
        if parsed is None or not quote or any(c in quote for c in "{}|"):
            dropped.append(f"{quote!r}: unusable value {value!r} or quote")
            continue
        spans = token_spans(text) + [(p.start, p.end) for p in placed]
        starts = [s for s in locate(text, quote, context)
                  if not overlaps(s, unit_end(text, s + len(quote)), spans)]
        if len(starts) != 1:
            dropped.append(f"{quote!r} ({context!r}): {len(starts)} free placement(s)")
            continue
        start = starts[0]
        end = unit_end(text, start + len(quote))
        if in_range(text, start, end, whole=parsed.high is not None):
            dropped.append(f"{quote!r}: part of a range")
            continue
        placed.append(Found(start, end, value, text[start:end]))
    return splice(text, placed), dropped


def _bad_range(text: str, m: "re.Match[str]") -> bool:
    """A range token holding a fan figure (G2), or a change of setting ("from 350 to 425°F")."""
    return bool(_FAN_WITHIN.search(m.group(2)) or _FROM_BEFORE.search(text, 0, m.start()))


def _is_range(token_id: str) -> bool:
    parsed = parse_temp_value(token_id[len(TEMP_PREFIX):])
    return parsed is not None and parsed.high is not None


def repair_tokens(text: str) -> Tuple[str, List[str]]:
    """The temperature tokens already in ``text``, mended: a token followed by its unit words takes
    them in; a token that is one end of a range, or holds one its value does not, is unwrapped to its
    words, and a token whose value is a range is kept. No word changes. Returns
    the text and one line per change."""
    changes: List[str] = []
    out: List[str] = []
    cursor = 0
    for m in TOKEN_RE.finditer(text):
        out.append(text[cursor:m.start()])
        cursor = m.end()
        if not m.group(1).startswith(TEMP_PREFIX):
            out.append(m.group(0))
        elif in_range(text, m.start(), m.end(), whole=_is_range(m.group(1))) or (
                _RANGE_WITHIN.search(m.group(2)) and (not _is_range(m.group(1)) or _bad_range(text, m))):
            changes.append(f"unwrapped range {m.group(2)!r}")
            out.append(m.group(2))
        else:
            end = unit_end(text, m.end())
            if end > m.end():
                changes.append(f"{m.group(2)!r} took in {text[m.end():end]!r}")
            out.append("{{" + m.group(1) + "|" + m.group(2) + text[m.end():end] + "}}")
            cursor = end
    out.append(text[cursor:])
    return "".join(out), changes
