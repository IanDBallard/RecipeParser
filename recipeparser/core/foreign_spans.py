"""
recipeparser/core/foreign_spans.py — times and yields written in French, German, Italian, Spanish or Dutch.

durations.py and servings.py read English, and are a contract with Cayenne's twins. A recipe's minutes and servings
are read once, at import, from the text as its source wrote it, and a translation brings no second reading. So this
module reads the other languages, and only what the English readers leave unread.

A time is read whole or not at all: every word must have its place in it, so a form these tables lack leaves the time
unread and never a wrong number. What is stored as text stays the source's own words. Pure: no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from recipeparser.core.durations import Span, _normalise, parse_duration, parse_servings


def _any(words: str) -> str:
    """``words`` as a regex alternation, the longest first."""
    return "(?:" + "|".join(sorted(words.split(), key=len, reverse=True)) + ")"


def _tidy(text: str) -> str:
    return re.sub("[\u2010\u2011]", "-", _normalise(text).replace("\u2019", "'"))


# ── times ───────────────────────────────────────────────────────────────────────────────────────────────────────

_DAY = _any("d day days dag dagen tag tage tagen jour jours giorno giorni día dia días dias") + r"\b"
_HOUR = _any(
    "h hr hrs hour hours uur uren uurtje u stunde stunden std heure heures ora ore hora horas") + r"(?![^\W\d_])\.?"
_MINUTE = _any(
    "min mins minute minutes minuut minuten minuutje minuutjes minuto minuti minutos mn m") + r"(?![^\W\d_])\.?"
_AND = r"(?:(?:en|und|et|e|ed|y)\s+)?"
_ONE = r"(?:een|eine|une|un|una)"
# A whole number, with a half or a quarter: "1.30 uur" may be an hour and a half and "1.440" a day, so neither is read.
_N = r"(\d{1,3}(?:[.,](?:5|25|75))?(?:\s+(?:1/2|1/3|2/3|1/4|3/4))?|1/2|1/3|2/3|1/4|3/4)(?![\d/.,]*\d)"
_SMALL = {"een": 1, "eine": 1, "un": 1, "une": 1, "drie": 3, "drei": 3, "trois": 3, "tre": 3, "tres": 3}
_HALVES = {"anderhalf": 1.5, "anderthalb": 1.5, "eineinhalb": 1.5, "zweieinhalb": 2.5, "dreieinhalb": 3.5,
           "tweeënhalf": 2.5, "tweeenhalf": 2.5, "drieënhalf": 3.5, "drieenhalf": 3.5}
_QUARTERS = r"(?:kwartier(?:tje)?|viertelstunden?|quarts? d'heure|quart[oi] d'ora|cuartos? de hora)"
#: The pieces of a time, the first that matches read: its pattern, and what it is, by rank: a day 3, an hour 2, less 1.
_PIECES = [(name, rank, re.compile(pattern + r"(?![^\W\d_])")) for name, rank, pattern in (
    ("hour and part", 1, rf"(?:{_N}|{_ONE})\s*{_HOUR}\s+{_AND}(1/2|1/4|3/4)"),
    ("hour and half", 1, rf"(?:(?:{_N}|{_ONE})\s*)?(?:heures? et demie?|or[ae] e mezz[ao]|horas? y media)"),
    ("hour and half", 1, r"(un)'ora e mezz[ao]"),
    ("hour and quarter", 1, rf"(?:{_N}|{_ONE})\s*(?:heures? et quart|or[ae] e un quarto|horas? y cuarto)"),
    ("and a half hours", 1, rf"{_N}\s*(?:en een half|und eine halbe|einhalb)\s+{_HOUR}"),
    ("halves", 1, rf"({'|'.join(_HALVES)})\s+{_HOUR}"),
    ("three quarters", 1, r"(?:dreiviertelstunde|drei ?viertel ?stunden?)"),
    ("half", 1, rf"(?:(?:1|{_ONE})\s+)?(?:half ?uur(?:tje)?|halbe stunde|demi[ -]heure|media hora|mezz'ora|mezza ora)"),
    ("quarters", 1, rf"(?:([1-5]|{'|'.join(_SMALL)})\s+)?{_QUARTERS}"),
    ("days", 3, rf"{_N}\s*{_DAY}"),
    ("hours", 2, rf"{_N}\s*{_HOUR}"),
    ("minutes", 1, rf"{_N}\s*{_MINUTE}"),
    ("one hour", 2, rf"(?:(?:een|eine|une|una)\s+{_HOUR}|un'ora)"),
    ("one day", 3, rf"{_ONE}\s+{_DAY}"),
)]
_BARE_MINUTES = re.compile(r"([0-5]?\d)(?![\d.,/]|\s*[^\W\d_])")
_BARE = re.compile(rf"{_N}$")
_RANGE = re.compile(r"\s*-\s*(?=\d)|\s+(?:to|tot|à|a|bis)\s+")
_ABOUT = r"(?:ca|circa|ongeveer|etwa|ungefähr|environ|env|aproximadamente|unos|unas)\b\.?\s*"
_TIME_LEAD = re.compile(rf"^(?:{_ABOUT})?(?:(?:de|da|van|von|tussen)\s+(?=.*\d.*(?:-|\b(?:to|tot|à|a|bis)\b)))?")
# What follows the time: "+ 2 uur rijzen", "(plus Ruhezeit)", ", dann ruhen". A comma between digits is a decimal.
_TIME_REST = re.compile(r"\s*(?:\+|\(|,(?!\d)|\b(?:plus|zzgl|più|más)\b\.?)")
#: "2 Std., 30 Min.": the comma joins the minutes to the hours.
_PART_AFTER_COMMA = re.compile(rf",\s+(?=\d{{1,2}}\s*{_MINUTE})")
_PLUS = re.compile(r"^(\(?)(?:zzgl|più|más)\b\.?")


def _value(number: Optional[str]) -> float:
    """"1 1/2", "1,5" or None, which stands for an article, as a number."""
    if number is None or number == "un":
        return 1.0
    total = 0.0
    for part in number.replace(",", ".").split():
        top, _, bottom = part.partition("/")
        total += float(top) / float(bottom) if bottom else float(top)
    return total


def _piece_minutes(name: str, match: "re.Match[str]") -> float:
    groups = match.groups()
    if name == "hour and part":
        return 60 * (_value(groups[0]) + _value(groups[1]))
    if name in ("hour and half", "and a half hours"):
        return 60 * (_value(groups[0]) + 0.5)
    if name == "hour and quarter":
        return 60 * (_value(groups[0]) + 0.25)
    if name == "halves":
        return 60 * _HALVES[groups[0]]
    if name == "quarters":
        return 15 * (1 if groups[0] is None else _SMALL.get(groups[0]) or int(groups[0]))
    fixed = {"three quarters": 45, "half": 30, "one hour": 60, "one day": 1440}
    return fixed[name] if name in fixed else _value(groups[0]) * {"days": 1440, "hours": 60, "minutes": 1}[name]


def _side(text: str) -> Optional[Tuple[float, str]]:
    """The minutes of one time, read whole, and the name of its first piece; None where any of it is not understood."""
    total, at, rank, first = 0.0, 0, 4, ""
    while at < len(text):
        found = next(((n, r, m) for n, r, p in _PIECES if (m := p.match(text, at)) is not None), None)
        if found is None:
            bare = _BARE_MINUTES.match(text, at) if rank == 2 else None  # "1 h 30"
            if bare is None or text[bare.end():].strip():
                return None
            return total + int(bare.group(1)), first
        name, own, match = found
        if own >= rank:  # "20 minuten 1 uur", or a number no unit follows: not one time
            return None
        total, rank, first = total + _piece_minutes(name, match), own, first or name
        at = match.end()
        joined = re.compile(rf"\s*{_AND}").match(text, at)
        at = joined.end() if joined else at
    return (total, first) if first else None


def _foreign_time(head: str) -> Optional[Tuple[int, int]]:
    head = _TIME_LEAD.sub("", head).strip()
    sides = _RANGE.split(head)
    if len(sides) > 2:
        return None
    high = _side(sides[-1])
    if high is None:
        return None
    if len(sides) == 1:
        low: Optional[float] = high[0]
    elif _BARE.match(sides[0]) and high[1] in ("days", "hours", "minutes"):  # "15 à 20 minuten"
        low = _value(sides[0]) * {"days": 1440, "hours": 60, "minutes": 1}[high[1]]
    else:
        side = _side(sides[0])
        low = None if side is None else side[0]
    if low is None or not 0 < low <= high[0]:
        return None
    return int(round(low)), int(round(high[0]))


def read_time(text: Optional[str]) -> Span:
    """``parse_duration``, and where it cannot read the time, one in any of the languages; its note as written."""
    span = parse_duration(text)
    if not text or not text.strip():
        return span
    norm = _tidy(text)
    norm = _PART_AFTER_COMMA.sub(" ", norm)
    rest = _TIME_REST.search(norm)
    head, tail = (norm[:rest.start()], norm[rest.start():].strip()) if rest else (norm, "")
    # What parse_duration misreads: it ends a time at a decimal comma ("1,5 uur"), and adds "1/2" as half a minute.
    misread = re.search(r"\d,\d|[^\W\d_]\.?\s+\d/\d", head) is not None
    if span.min is not None and not misread:
        return span
    found = _foreign_time(head)
    if found is None:
        return Span(None, None, re.sub(r"\s+", " ", text).strip()) if misread else span
    note = parse_duration("1 min " + _PLUS.sub(r"\1plus", tail)).note if tail else None
    return Span(found[0], found[1], note)


# ── yields ──────────────────────────────────────────────────────────────────────────────────────────────────────

def _table(entries: Dict[str, str]) -> Dict[str, str]:
    """{"people": "personen eters"} as {"personen": "people", "eters": "people"}."""
    return {word: meaning for meaning, words in entries.items() for word in words.split()}


_PEOPLE = _table({
    "people": "personen persoon personnes personne persone persona personas comensales eters",
    "servings": "porties portie portionen porzioni porzione raciones ración racion porciones porción porcion",
})
_COUNTED = _table({
    "slices": "plakken plakjes punten scheiben scheibe tranches tranche fette fetta rebanadas",
    "pieces": "stuks stukken stukjes stück stücke stk pièces pièce morceaux pezzi pezzo piezas pieza trozos",
    "cookies": "koekjes plätzchen kekse galletas",
    "rolls": "broodjes brötchen semmeln panecillos",
    "pancakes": "pannenkoeken pannenkoekjes pfannkuchen tortitas",
    "waffles": "wafels waffeln gaufres",
    "balls": "ballen balletjes gehaktballen kugeln bällchen boulettes polpette albóndigas",
    # A bake whole, which the tins or the model turn into servings.
    "cake": "taart taarten vlaai kuchen torten gâteaux bizcocho tartas",
    "loaf": "brood broden brot brote laib laibe pagnotta",
    "tin": "bakvorm bakblik springform blech backblech kastenform moule moules teglia stampo molde moldes",
    # A container keeps its own count.
    "jars": "potten potjes potje gläser glazen einmachgläser bocaux bocal vasetti vasetto barattoli barattolo tarros "
            "tarro frascos frasco",
    "bottles": "flessen fles flaschen flasche bouteilles bouteille bottiglie bottiglia botellas botella",
    "litres": "litri litro litros",
    "dozen": "dozijn dutzend dozzina dozzine docena docenas douzaine douzaines",
})
#: Words an English yield borrows ("12 tartes", "4 crostata slices"): a bake only where there is one of it, and those
#: that also name a small pastry ("pain au chocolat", "pastel de nata") only alone.
_BORROWED = _table({"cake": "torte torta tarte tarta gâteau crostata"})
_BORROWED_ALONE = _table({"cake": "pastel", "loaf": "pain pane pan"})
_YIELD_WORDS = {**_PEOPLE, **_COUNTED}
_WORD = re.compile(r"[^\W\d_]+")
_LEAD = (r"(?:(?:goed )?voor|levert|opbrengst|aantal|für|ergibt|reicht für|pour|donne|per|dosi per|para|rinde|salen|"
         rf"(?:aantal )?{_any(' '.join(_PEOPLE))}\s*:)")
_SIZE = (  # "4 Portionen à 250 g" is no range, and "ergibt 500 g" no count
    r"(?!\s*(?:g|gr|gram|gramm|grammes|grammi|gramos|kg|kilo|ml|cl|dl|l|cm|x|min|minuten|minutes)\b)"
)
_YIELD = re.compile(
    rf"^(?P<lead>{_LEAD}\s*:?\s*)?(?P<about>{_ABOUT})?(?P<low>\d+)\b{_SIZE}"
    rf"(?:\s*(?P<by>-|/|\b(?:tot|à|a|bis|to)\b)\s*(?P<high>\d+)\b{_SIZE})?(?![\d.,/]*\d)\s*(?P<rest>.*)$"
)


def _foreign_yield(text: Optional[str]) -> Optional["re.Match[str]"]:
    """The yield's number, range and what it counts, where its words are not English; else None."""
    match = _YIELD.match(_tidy(text)) if text else None
    if match is None or match["rest"][:1].isdigit():  # "1 1/2 Blech"
        return None
    low, high = int(match["low"]), int(match["high"] or 0)
    if high and (high <= low or match["by"] == "/" and (low < 2 or (low, high) in ((2, 3), (3, 4)))):  # "3/4 litro"
        return None
    words = _WORD.findall(match["rest"])
    known = any(w in _YIELD_WORDS for w in words) or _one_bake(match) is not None
    # After "für" a noun may be anything ("für 1 Auflaufform"): only a bare number, or a word that is known.
    return match if known or match["lead"] and not words else None


def _one_bake(match: "re.Match[str]") -> Optional[str]:
    """What one of a borrowed word is ("1 torta di mele" a cake), else None."""
    if match["low"] != "1" or match["high"]:
        return None
    first = _WORD.match(match["rest"])
    return _BORROWED_ALONE.get(match["rest"]) or (_BORROWED.get(first.group(0)) if first else None)


def english_yield(text: Optional[str]) -> Optional[str]:
    """
    A yield with its foreign words in English, for telling what its number counts: "voor 4 personen" is "4 people",
    "1 taart" is "1 cake". Any other text is given back as it came.
    """
    match = _foreign_yield(text)
    if match is None:
        return text
    rest = _one_bake(match) or _WORD.sub(lambda w: _YIELD_WORDS.get(w.group(0), w.group(0)), match["rest"])
    number = match["low"] + (f"-{match['high']}" if match["high"] else "")
    return f"{'about ' if match['about'] else ''}{number} {rest}".strip()


def read_servings(text: Optional[str]) -> Span:
    """``parse_servings`` of a yield in any of the languages; what it counts stays in the source's own words."""
    match = _foreign_yield(text)
    if match is None:
        return parse_servings(text)
    kept: List[str] = [match["about"].strip()] if match["about"] else []
    counts = re.sub(r"\s+", " ", _WORD.sub(lambda w: "" if w.group(0) in _PEOPLE else w.group(0), match["rest"]))
    kept.append(counts.strip(" ,"))
    low = int(match["low"])
    return Span(low, int(match["high"] or low), " ".join(k for k in kept if k) or None)


# ── both ────────────────────────────────────────────────────────────────────────────────────────────────────────

def span_columns(
    prep: Span, cook: Span, servings_text: Optional[str], fallback_base_servings: Optional[int],
) -> Dict[str, Any]:
    """``duration_columns`` for times already read and a yield in any of the languages."""
    s = read_servings(servings_text)
    return {
        "prep_min_minutes": prep.min, "prep_max_minutes": prep.max, "prep_note": prep.note,
        "cook_min_minutes": cook.min, "cook_max_minutes": cook.max, "cook_note": cook.note,
        "servings_min": s.min, "servings_max": s.max, "servings_note": s.note,
        "base_servings": s.min if s.min is not None else fallback_base_servings,
    }
