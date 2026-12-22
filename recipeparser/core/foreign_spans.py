"""
recipeparser/core/foreign_spans.py — times and yields written in French, German, Italian, Spanish or Dutch, rewritten
so that durations.py and servings.py, which read English and are a contract with Cayenne's twins, read their numbers.

A recipe's minutes and servings are read once, at import, from the text as its source wrote it: a translation brings
no second reading. Only the numbers come from the rewritten text; what is stored as text is the source's own. A text
with a word these tables lack is given back as it came, so nothing is guessed. Pure: no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from recipeparser.core.durations import Span, _normalise, parse_duration, parse_servings


def _table(entries: Dict[str, str]) -> Dict[str, str]:
    """{"min": "minuten minuti"} as {"minuten": "min", "minuti": "min"}."""
    return {word: meaning for meaning, words in entries.items() for word in words.split()}


# ── times ───────────────────────────────────────────────────────────────────────────────────────────────────────

_TIME_WORDS = _table({
    "min": "min mins minute minutes minuut minuten minuutje minuutjes minuto minuti minutos mn m",
    "hour": "h hr hrs hour hours uur uren uurtje u stunde stunden std heure heures ora ore hora horas",
    "day": "d day days dag dagen tag tage tagen jour jours giorno giorni día dia días dias",
    "to": "to tot à a bis",
})
_AND = frozenset("en und et e ed y".split())
#: Parts of an hour, and hours and a half, as the phrase each language writes; the longest first.
_TIME_PHRASES = [(re.compile(rf"\b{pattern}\b"), text) for pattern, text in (
    (r"(?:drie kwartier|dreiviertelstunde|drei ?viertel ?stunden?|(?:les )?trois[ -]quarts d'heure|"
     r"tre quarti d'ora|tres cuartos de hora)", "45 min"),
    (r"(?:anderhalf uur|(?:anderthalb|eineinhalb) stunden?|une heure et demie|un'ora e mezz[ao]|(?:una )?hora y media)",
     "90 min"),
    (r"(?:(?:een )?half ?uur(?:tje)?|(?:eine )?halbe stunde|(?:une )?demi[ -]heure|mezz'ora|mezza ora|media hora)",
     "30 min"),
    (r"(?:(?:een )?kwartier(?:tje)?|(?:eine )?viertelstunde|(?:un )?quart d'heure|(?:un )?quarto d'ora|"
     r"(?:un )?cuarto de hora)", "15 min"),
    (r"(\d+) (?:heures? et demie|or[ae] e mezz[ao]|horas? y media)", r"\1 1/2 hour"),
    (r"(?:een uur|eine stunde|une heure|un'ora|una hora)", "1 hour"),
)]
_TIME_TOKEN = re.compile(r"\s*(?:(\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)|([^\W\d_]+)\.?|(-))")
# What follows the time: "+ 2 uur rijzen", "(plus Ruhezeit)", ", dann ruhen". A comma between digits is a decimal.
_TIME_REST = re.compile(r"\s*(?:\+|\(|,(?!\d)|\b(?:plus|zzgl|più|más)\b)")


def _english_time(head: str) -> Optional[str]:
    """``head``, a time with nothing beside it, in English words; None where it holds anything else."""
    for pattern, text in _TIME_PHRASES:
        head = pattern.sub(text, head)
    head = re.sub(r"(\d),(\d)", r"\1.\2", head)
    out: List[str] = []
    at = 0
    while head[at:].strip():
        token = _TIME_TOKEN.match(head, at)
        if token is None:
            return None
        number, word, dash = token.groups()
        if number:
            out.append(number)
        elif dash:
            out.append("to")
        elif word in _TIME_WORDS:
            out.append(_TIME_WORDS[word])
        elif not (word in _AND and out):
            return None
        at = token.end()
    return " ".join(out)


def read_time(text: Optional[str]) -> Span:
    """``parse_duration`` of a time in any of the languages, its note in the source's own words."""
    span = parse_duration(text)
    if not text or (span.min is not None and span.note is None):
        return span
    norm = _normalise(text)
    rest = _TIME_REST.search(norm)
    head, tail = (norm[:rest.start()], norm[rest.start():].strip()) if rest else (norm, "")
    english = _english_time(head)
    if english is None:
        return span
    read = parse_duration(f"{english} {tail}".strip())
    return read if read.min is not None else span


# ── yields ──────────────────────────────────────────────────────────────────────────────────────────────────────

_YIELD_WORDS = _table({
    "people": "personen persoon person personnes personne persone persona personas comensales eters",
    "servings": "porties portie portionen portion porzioni porzione raciones ración racion porciones porción porcion",
    "about": "ca circa ongeveer etwa ungefähr environ env aproximadamente unos unas",
    "to": "à a bis tot",
    # What a yield counts.
    "slices": "plakken plakjes punten scheiben scheibe tranches tranche fette fetta rebanadas",
    "pieces": "stuks stukken stukjes stück stücke stk pièces pièce morceaux pezzi pezzo piezas pieza trozos parts",
    "cookies": "koekjes plätzchen kekse biscotti galletas",
    "rolls": "broodjes brötchen semmeln panini panecillos",
    "pancakes": "pannenkoeken pannenkoekjes pfannkuchen gaufrettes tortitas",
    "waffles": "wafels waffeln gaufres",
    "balls": "ballen balletjes gehaktballen kugeln bällchen boulettes polpette albóndigas",
    # A bake whole, which the tins or the model turn into servings.
    "cake": "taart taarten vlaai kuchen torte torten gâteau gâteaux torta torte tarta tartas pastel bizcocho crostata "
            "crostate tarte tartes",
    "loaf": "brood broden brot brote laib laibe pain pains pane pagnotta pan panes",
    "tin": "bakvorm bakblik springform blech backblech kastenform moule moules teglia stampo molde moldes",
    # A container keeps its own count.
    "jars": "potten potjes pot potje glas gläser glazen einmachgläser bocaux bocal vasetti vasetto barattoli barattolo "
            "tarros tarro frascos frasco",
    "bottles": "flessen fles flaschen flasche bouteilles bouteille bottiglie bottiglia botellas botella",
    "litres": "litri litro litros",
})
#: What opens a yield and holds no count: "voor 4 personen", "ergibt 12 Stück".
_YIELD_LEAD = re.compile(
    r"^(?:(?:goed )?voor|levert|opbrengst|aantal|für|ergibt|reicht für|pour|donne|per|dosi per|para|rinde|salen)\b"
    r"\s*:?\s*"
)
_WORD = re.compile(r"([^\W\d_]+)(\.?)")
_COUNTS_PEOPLE = frozenset(("people", "servings"))


def english_yield(text: Optional[str]) -> Optional[str]:
    """
    A yield with its foreign words in English, for reading its number and what it counts: "voor 4 personen" is
    "4 people", "1 taart" is "1 cake". An English yield is given back as it came.
    """
    if not text or not text.strip():
        return text
    norm = _normalise(text)
    body = _YIELD_LEAD.sub("", norm)
    foreign = body != norm or any(_foreign(w.group(1)) for w in _WORD.finditer(body))
    if not foreign:
        return text
    return _WORD.sub(lambda w: _YIELD_WORDS.get(w.group(1), w.group(0)), body)


def _foreign(word: str) -> bool:
    """Whether ``word`` marks a yield as foreign: not one an English yield also writes ("person", "pot", "a")."""
    return word in _YIELD_WORDS and word not in _ENGLISH_TOO


_ENGLISH_TOO = frozenset("person portion a to pot parts pan pains".split())


def read_servings(text: Optional[str]) -> Span:
    """``parse_servings`` of a yield in any of the languages. What it counts stays in the source's own words."""
    span, english = parse_servings(text), english_yield(text)
    if english is text:
        return span
    read = parse_servings(english)
    if read.min is None:
        return span
    note = span.note if span.min is not None else read.note
    return Span(read.min, read.max, None if read.note is None else note)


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
