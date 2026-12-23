"""
recipeparser/core/number_words.py — the number words of recipe text, one table keyed by language (D3).

A language's entry holds every word its readers read as a number: the cardinals and fractions the numbers check
counts in a source, the tens and plural fractions that build a compound from them, and the counts from one to
ninety-nine that ``count_tokens`` wraps (Cayenne's domain/countWords.ts spells the same). What only the numbers
check reads stands apart, in ``EXACT_WORDS``. Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping, TypeVar

_V = TypeVar("_V", int, float)

_ONES = [
    "", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen",
]
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def _word(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return _TENS[n // 10] + ("" if n % 10 == 0 else "-" + _ONES[n % 10])


@dataclass(frozen=True)
class LanguageWords:
    """The number words of one language."""

    cardinals: Mapping[str, int]  #: a word for a whole number, alone: "two", "twenty", "hundred", "dozen"
    fractions: Mapping[str, float]  #: a word for a fraction: "half", "thirds"
    tens: frozenset[str]  #: the cardinals a unit word may follow to make a compound ("twenty-five")
    plural_fractions: frozenset[str]  #: the fractions a cardinal may lead ("two thirds")
    counts: Mapping[str, int]  #: every number word from one to ninety-nine, as a count is written
    #: the stems of the words for a hundred and a thousand, as a glued number holds them ("tausend", "mila")
    large_stems: frozenset[str] = frozenset()
    #: a word glued between the parts of a number ("hundertundfünfzig")
    joiners: frozenset[str] = frozenset()


_EN = LanguageWords(
    cardinals=MappingProxyType({
        "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
        "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
        "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
        "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
        "hundred": 100, "dozen": 12,
    }),
    fractions=MappingProxyType({
        "half": 1 / 2, "halves": 1 / 2, "third": 1 / 3, "thirds": 1 / 3,
        "quarter": 1 / 4, "quarters": 1 / 4, "fourth": 1 / 4, "fourths": 1 / 4,
        "eighth": 1 / 8, "eighths": 1 / 8,
    }),
    tens=frozenset({"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"}),
    plural_fractions=frozenset({"halves", "thirds", "quarters", "fourths", "eighths"}),
    counts=MappingProxyType({_word(n): n for n in range(1, 100)}),
    large_stems=frozenset({"hundred", "thousand"}),
)



def _fold(word: str) -> str:
    """``word`` with its accents dropped and "ß" as "ss", as a writer or a model without them spells it."""
    return "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).replace("ß", "ss")


_TRANSLITERATED = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _spellings(word: str) -> set[str]:
    """``word`` as written, folded, and with its umlauts written out ("fünf", "funf", "fuenf")."""
    return {word, _fold(word), word.translate(_TRANSLITERATED)}


def _folded(table: dict[str, _V]) -> dict[str, _V]:
    """
    ``table`` with every word's other spellings beside it (``_spellings``). Another spelling never takes another
    word's value: one that would raises ValueError.
    """
    folded = dict(table)
    for word, value in table.items():
        for spelling in _spellings(word):
            other = folded.setdefault(spelling, value)
            if other != value:
                raise ValueError(f"{spelling!r} spells {word!r} onto another value: {other} and {value}")
    return folded


def _all_spellings(words: set[str]) -> frozenset[str]:
    return frozenset(spelling for word in words for spelling in _spellings(word))


def _entry(
    cardinals: dict[str, int], fractions: dict[str, float], tens: set[str], plural_fractions: set[str],
    large_stems: set[str], joiners: frozenset[str] = frozenset(),
) -> LanguageWords:
    """
    A language's entry, every word also in its folded spelling ("veintidos", "dreissig", "moitie"): its counts are
    its cardinals from one to ninety-nine.
    """
    cardinals = _folded(cardinals)
    return LanguageWords(
        cardinals=MappingProxyType(cardinals),
        fractions=MappingProxyType(_folded(fractions)),
        tens=_all_spellings(tens),
        plural_fractions=_all_spellings(plural_fractions),
        counts=MappingProxyType({w: n for w, n in cardinals.items() if 1 <= n <= 99}),
        large_stems=_all_spellings(large_stems),
        joiners=joiners,
    )


def _glued(
    heads: dict[int, list[str]], below: dict[int, list[str]], elide: bool = False, joiner: str = "",
) -> dict[str, int]:
    """
    Every one-word number a language glues from ``heads`` (each round hundred's or thousand's spellings) and
    ``below`` (the spellings of each smaller number): "zweihundertfünfzig", "centocinquanta", "tremilacinquecento".
    ``elide`` drops a head's last vowel before a vowel too, as Italian does ("centottanta" beside "centoottanta");
    ``joiner`` also glues a head to a number below a hundred through it ("duemilaeuno", "centoeuno"). A spelling
    generated twice with two values raises ValueError.
    """
    words: dict[str, int] = {}

    def add(word: str, value: int) -> None:
        if words.setdefault(word, value) != value:
            raise ValueError(f"{word!r} is generated as both {words[word]} and {value}")

    for h, spellings in heads.items():
        for head in spellings:
            add(head, h)
            for n, tails in below.items():
                for tail in tails:
                    add(head + tail, h + n)
                    if elide and tail[0] in "aeiou":
                        add(head[:-1] + tail, h + n)
                    if joiner and n < 100:
                        add(head + joiner + tail, h + n)
    return words


def _by_value(words: dict[str, int]) -> dict[int, list[str]]:
    """``words`` turned about: each value's spellings."""
    spellings: dict[int, list[str]] = {}
    for word, value in words.items():
        spellings.setdefault(value, []).append(word)
    return spellings


# The other translatable languages (D3), a starting table the builder tunes against a corpus of translated
# recipes. A word that is also the language's indefinite article ("un", "une", "ein", "eine", "una") is not
# read as one, as English never reads "a" or "an": "un pizzico di sale" and "a pinch of salt" write no number.
# A compound is spelled as the language writes it, with its hyphens; the numbers check reads a hyphen as a space.

_FR_ONES = [
    "zéro", "", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze", "douze",
    "treize", "quatorze", "quinze", "seize",
]
_FR_TENS = {20: "vingt", 30: "trente", 40: "quarante", 50: "cinquante", 60: "soixante",
            70: "septante", 80: "huitante", 90: "nonante"}  # 70, 80, 90: the Belgian and Swiss tens


def _fr(n: int) -> list[str]:
    """Every way French writes ``n`` (0 to 99, never 1 alone)."""
    if n < 17:
        return [_FR_ONES[n]]
    if n < 20:
        return ["dix-" + _FR_ONES[n - 10]]
    if n == 80:
        return ["quatre-vingts", "quatre-vingt", "huitante", "octante"]
    tens, unit = (n // 10) * 10, n % 10
    forms = []
    if tens in _FR_TENS:
        forms += _tens_and(_FR_TENS[tens], unit, "et")
    if 70 <= n < 80:
        forms += ["soixante et onze"] if n == 71 else ["soixante-" + f for f in _fr(n - 60)]
    if n > 80:
        forms += ["quatre-vingt-" + f for f in ([*_fr(n - 80)] if n != 81 else ["un"])]
    if tens == 80:
        forms += [f.replace("huitante", "octante") for f in forms if f.startswith("huitante")]
    return forms


def _tens_and(tens: str, unit: int, conjunction: str) -> list[str]:
    if unit == 0:
        return [tens]
    if unit == 1:
        return [f"{tens} {conjunction} un", f"{tens} {conjunction} une"]
    return [f"{tens}-{_FR_ONES[unit]}"]


_FR = _entry(
    cardinals={**{f: n for n in (0, *range(2, 100)) for f in _fr(n)}, "cent": 100, "cents": 100, "mille": 1000},
    fractions={"demi": 1 / 2, "demie": 1 / 2, "moitié": 1 / 2, "tiers": 1 / 3, "quart": 1 / 4, "quarts": 1 / 4,
               "huitième": 1 / 8, "huitièmes": 1 / 8},
    tens={"vingt", "trente", "quarante", "cinquante", "soixante", "septante", "huitante", "octante", "nonante"},
    plural_fractions={"tiers", "quarts", "huitièmes"},
    large_stems={"cent", "mille"},
)

_DE_ONES = [
    "null", "eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun", "zehn", "elf", "zwölf",
    "dreizehn", "vierzehn", "fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn",
]
_DE_TENS = ["", "", "zwanzig", "dreißig", "vierzig", "fünfzig", "sechzig", "siebzig", "achtzig", "neunzig"]


def _de(n: int) -> str:
    if n < 20:
        return _DE_ONES[n]
    unit = n % 10
    return _DE_TENS[n // 10] if unit == 0 else ("ein" if unit == 1 else _DE_ONES[unit]) + "und" + _DE_TENS[n // 10]


_DE_BELOW_100 = {1: ["eins", "ein"], **{n: [_de(n)] for n in range(2, 100)}}  # "hunderteins" and "hundertein"
_DE_HUNDREDS = _glued(
    # 1100 to 1900 also as "elfhundert" to "neunzehnhundert"
    {100 * h: (["hundert", "einhundert"] if h == 1 else [_DE_ONES[h] + "hundert"]) for h in range(1, 20)},
    _DE_BELOW_100)
_DE_THOUSANDS = _glued(
    {1000 * t: (["tausend", "eintausend"] if t == 1 else [_DE_ONES[t] + "tausend"]) for t in range(1, 10)},
    {**_DE_BELOW_100, **{n: w for n, w in _by_value(_DE_HUNDREDS).items() if n < 1000}})
_DE = _entry(
    # "dreissig", the Swiss spelling with no ß, is its folded spelling
    cardinals={**{_de(n): n for n in range(100)}, **_DE_HUNDREDS, **_DE_THOUSANDS},
    fractions={"halb": 1 / 2, "halbe": 1 / 2, "halben": 1 / 2, "halber": 1 / 2, "halbes": 1 / 2, "hälfte": 1 / 2,
               "drittel": 1 / 3, "viertel": 1 / 4, "achtel": 1 / 8, "dreiviertel": 3 / 4,
               "anderthalb": 3 / 2, "eineinhalb": 3 / 2, **{_DE_ONES[n] + "einhalb": n + 1 / 2 for n in range(2, 10)}},
    tens=set(_DE_TENS[2:]),
    plural_fractions={"drittel", "viertel", "achtel"},
    large_stems={"hundert", "tausend"},
    joiners=frozenset({"und"}),
)

_IT_ONES = [
    "zero", "", "due", "tre", "quattro", "cinque", "sei", "sette", "otto", "nove", "dieci", "undici", "dodici",
    "tredici", "quattordici", "quindici", "sedici", "diciassette", "diciotto", "diciannove",
]
_IT_TENS = ["", "", "venti", "trenta", "quaranta", "cinquanta", "sessanta", "settanta", "ottanta", "novanta"]


def _it(n: int) -> list[str]:
    """Every way Italian writes ``n`` (0 to 99, never 1 alone: "uno" and "una" are also its articles)."""
    if n < 20:
        return [_IT_ONES[n]]
    tens, unit = _IT_TENS[n // 10], n % 10
    if unit == 0:
        return [tens]
    if unit in (1, 8):
        return [tens[:-1] + ("uno" if unit == 1 else "otto")]  # "ventuno", "trentotto"
    if unit == 3:
        return [tens + "tré", tens + "tre"]
    return [tens + _IT_ONES[unit]]


_IT_BELOW_100 = {1: ["uno"], **{n: _it(n) for n in range(2, 100)}}
_IT_HUNDREDS = _glued({100 * h: ["cento" if h == 1 else _IT_ONES[h] + "cento"] for h in range(1, 10)},
                      _IT_BELOW_100, elide=True, joiner="e")
_IT_THOUSANDS = _glued({1000 * t: ["mille" if t == 1 else _IT_ONES[t] + "mila"] for t in range(1, 10)},
                       {**_IT_BELOW_100, **_by_value(_IT_HUNDREDS)}, joiner="e")
_IT = _entry(
    cardinals={**{f: n for n in (0, *range(2, 100)) for f in _it(n)}, **_IT_HUNDREDS, **_IT_THOUSANDS},
    # "mezz'ora": the elided "mezzo" before a vowel, read as a word of its own
    fractions={"mezzo": 1 / 2, "mezz": 1 / 2, "mezza": 1 / 2, "mezzi": 1 / 2, "mezze": 1 / 2, "metà": 1 / 2,
               "terzo": 1 / 3, "terzi": 1 / 3, "quarto": 1 / 4, "quarti": 1 / 4, "ottavo": 1 / 8, "ottavi": 1 / 8},
    tens=set(_IT_TENS[2:]),
    plural_fractions={"terzi", "quarti", "ottavi"},
    large_stems={"cento", "mille", "mila"},
    joiners=frozenset({"e"}),
)

_ES_ONES = [
    "cero", "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "once", "doce",
    "trece", "catorce", "quince", "dieciséis", "diecisiete", "dieciocho", "diecinueve", "veinte", "veintiuno",
    "veintidós", "veintitrés", "veinticuatro", "veinticinco", "veintiséis", "veintisiete", "veintiocho",
    "veintinueve",
]
_ES_TENS = ["", "", "", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta", "ochenta", "noventa"]


def _es(n: int) -> list[str]:
    """Every way Spanish writes ``n`` (0 to 99; "uno" is read, its articles "un" and "una" alone are not)."""
    if n < 30:
        return [_ES_ONES[n], "veintiún", "veintiuna"] if n == 21 else [_ES_ONES[n]]
    tens, unit = _ES_TENS[n // 10], n % 10
    if unit == 0:
        return [tens]
    if unit == 1:
        return [f"{tens} y uno", f"{tens} y un", f"{tens} y una"]
    return [f"{tens} y {_ES_ONES[unit]}"]


_ES_HUNDREDS = {200: "doscientos", 300: "trescientos", 400: "cuatrocientos", 500: "quinientos", 600: "seiscientos",
                700: "setecientos", 800: "ochocientos", 900: "novecientos"}
_ES = _entry(
    # A hundred and its tens are separate words ("doscientos cincuenta"): the numbers check sums them.
    cardinals={**{f: n for n in range(100) for f in _es(n)}, "cien": 100, "ciento": 100, "mil": 1000,
               **{w: n for n, w in _ES_HUNDREDS.items()}, **{w[:-2] + "as": n for n, w in _ES_HUNDREDS.items()}},
    fractions={"medio": 1 / 2, "media": 1 / 2, "medios": 1 / 2, "medias": 1 / 2, "mitad": 1 / 2,
               "tercio": 1 / 3, "tercios": 1 / 3, "cuarto": 1 / 4, "cuartos": 1 / 4, "octavo": 1 / 8, "octavos": 1 / 8},
    tens={"veinte", *_ES_TENS[3:]},
    plural_fractions={"tercios", "cuartos", "octavos"},
    large_stems={"cient", "mil"},
)

_NL_ONES = [
    "nul", "een", "twee", "drie", "vier", "vijf", "zes", "zeven", "acht", "negen", "tien", "elf", "twaalf",
    "dertien", "veertien", "vijftien", "zestien", "zeventien", "achttien", "negentien",
]
_NL_TENS = ["", "", "twintig", "dertig", "veertig", "vijftig", "zestig", "zeventig", "tachtig", "negentig"]


def _nl_and(word: str) -> str:
    """``word`` with "en" glued to it, which takes a diaeresis after an e: "vieren", "tweeën"."""
    return word + ("ën" if word.endswith("e") else "en")


def _nl(n: int) -> str:
    if n < 20:
        return _NL_ONES[n]
    unit = n % 10
    return _NL_TENS[n // 10] if unit == 0 else _nl_and(_NL_ONES[unit]) + _NL_TENS[n // 10]


_NL_BELOW_100 = {n: [_nl(n)] for n in range(1, 100)}  # "honderdeen"; "een" alone is also the article, and not read
_NL_HUNDREDS = _glued(
    # 1100 to 1900 also as "elfhonderd" to "negentienhonderd"
    {100 * h: ["honderd" if h == 1 else _NL_ONES[h] + "honderd"] for h in range(1, 20) if h != 10},
    _NL_BELOW_100, joiner="en")
_NL_THOUSANDS = _glued(
    {1000 * t: ["duizend" if t == 1 else _NL_ONES[t] + "duizend"] for t in range(1, 10)},
    {**_NL_BELOW_100, **{n: w for n, w in _by_value(_NL_HUNDREDS).items() if n < 1000}}, joiner="en")
_NL_PARTS = {3: "derde", 4: "vierde", 5: "vijfde", 6: "zesde", 8: "achtste"}
_NL = _entry(
    cardinals={**{_nl(n): n for n in (0, *range(2, 100))}, **_NL_HUNDREDS, **_NL_THOUSANDS},
    # "kwartier" is a quarter of an hour, and "halfuur" half of one
    fractions={"half": 1 / 2, "halve": 1 / 2, "helft": 1 / 2, "halfuur": 1 / 2, "halfuurtje": 1 / 2,
               "derde": 1 / 3, "derden": 1 / 3, "kwart": 1 / 4, "kwarten": 1 / 4, "kwartier": 1 / 4,
               "kwartiertje": 1 / 4, "achtste": 1 / 8, "achtsten": 1 / 8, "driekwart": 3 / 4,
               # "eenderde", "tweederde", "drievierde"
               **{_NL_ONES[n] + part: n / d for d, part in _NL_PARTS.items() for n in range(1, d)},
               "anderhalf": 3 / 2, "anderhalve": 3 / 2,
               **{_nl_and(_NL_ONES[n]) + half: n + 1 / 2 for n in range(1, 13) for half in ("half", "halve")}},
    tens=set(_NL_TENS[2:]),
    plural_fractions={"derde", "derden", "kwart", "kwarten", "kwartier", "achtste", "achtsten"},
    large_stems={"honderd", "duizend"},
    joiners=frozenset({"en"}),
)

#: Every language whose number words are read, by its language code.
NUMBER_WORDS: Mapping[str, LanguageWords] = MappingProxyType({
    "en": _EN, "fr": _FR, "de": _DE, "it": _IT, "es": _ES, "nl": _NL,
})


# ── what the numbers check reads beside the table ───────────────────────────────────────────────────────────────
#
# ``count_tokens`` and ``unmatched_numbers`` read NUMBER_WORDS, and Cayenne's client mirrors part of it, so what only
# the numbers check reads stands apart, here. The check folds a text before it reads it (lower case, no accents, "ß"
# as "ss"), so everything below is spelled folded.
#
# A word goes in only where it holds a value whoever writes it ("dozzina", "twice", "halbieren"), and a phrase is set
# aside only where it can write none. Where a phrase can be read both ways the check refuses.


@dataclass(frozen=True)
class ExactWords:
    """What the numbers check reads in one language beside its ``LanguageWords``."""

    cardinals: Mapping[str, int]  #: more words for a whole number: "twice", "beide"
    fractions: Mapping[str, float]  #: more words for a part: "fifths", "Viertelstunde"
    #: an ordinal from the third on: a place ("la terza volta"), and a part only before "parte" or "of" ("la terza
    #: parte", "a third of"). The first and the second are read in no language: "second" is also time.
    ordinals: Mapping[str, int]
    part_nouns: frozenset[str]  #: "parte", "Teil": an ordinal before it is a part
    of_words: frozenset[str]  #: "of", "di": an ordinal before it is a part
    #: a word that cuts in two or four ("halve", "halbieren"): a division, never an amount
    splits: Mapping[str, int]
    #: the forms of the verbs that cut ("tagliate", "coupez"): "in due" after one is a cut. Listed forms, never a
    #: stem, which nouns share ("tagliatelle", "parte").
    cutters: "re.Pattern[str]"
    clause_ends: frozenset[str]  #: what opens another clause ("que", "then"): a verb past it cuts nothing here
    cut_ends: frozenset[str]  #: what may follow a cut's number ("in due e", "en deux les")
    plural_fractions: frozenset[str]  #: those of ``fractions`` a number may lead ("three fifths")
    groups: Mapping[str, int]  #: a word for a group, which a number or a half multiplies ("half a dozen" 6)
    articles: frozenset[str]  #: the indefinite article: one only where the check can tell it is
    definite: frozenset[str]  #: the definite article: "il quarto uovo" is the fourth egg
    amounts: frozenset[str]  #: a unit whose article counts it: "un'ora" is "1 hour"
    adjectives: frozenset[str]  #: what may stand between the article and such a unit ("eine gute Stunde")
    measures: frozenset[str]  #: every unit a half may follow ("taza y media")
    conjunctions: frozenset[str]  #: what joins a number to its half ("due e mezzo")
    halves: frozenset[str]  #: the half such a conjunction joins
    half_takes_article: bool  #: whether that half is written with an article ("and a half")
    ranges: frozenset[str]  #: what stands between the ends of a range ("uno o due", "ein bis zwei")
    into: frozenset[str]  #: "in" of "cut in two"
    #: the plain parts something is cut into ("in vier Teile"); not portions, which also part a dose ("add in three")
    pieces: frozenset[str]
    evenly: frozenset[str]  #: what may stand before them ("gleich große")
    function_words: frozenset[str]  #: words that never name a food: a half before one belongs to what came before it
    nouns: frozenset[str]  #: foods and their portions: a half before one is its own ("un uovo e mezzo limone")
    prepared: frozenset[str]  #: how a food is prepared: after a half, it still speaks of the food before it
    percent: tuple[tuple[str, str], ...]  #: "pour cent" after a number: a percent sign, not a hundred
    vague: frozenset[str]  #: after an article, an amount that is no number ("ein paar")
    #: phrases rewritten before a text is read: to IDLE where they write no number, or to the figure they write
    rewrites: tuple[tuple["re.Pattern[str]", str], ...]


#: Stands where a phrase that writes no number stood; it ends a run of words, so its neighbours never join.
IDLE = " ; "
# The marks below are characters of the private use area, which no recipe holds (the check removes any it finds) and
# the figure reader never reads: none is a digit, a sign or a space, so a mark ends every run of figures, and "à
# mi-cuisson 1/2" or "au centre 2 200" never joins a mark to the figure beside it. The check reads each as a token.
#: Stands where a phrase writes one without a figure ("une des", "eine der"): read as the figure 1.
ONE = " \ue001 "
#: Stands where a phrase writes two without a figure ("le double de", "die doppelte Menge"): read as the figure 2.
TWO = " \ue002 "
#: Stands where a phrase reads two ways, so that its column is refused.
DOUBT = " \ue010 "
#: Stands where a phrase names the middle ("in mezzo alla farina", "au milieu"): a place, which only another middle
#: matches, so that a half the translation puts there instead is caught.
MIDDLE = " \ue011 "
#: Stands where a phrase cuts in two ("a metà", "in half"), or is halfway, which every language writes as such a cut.
CUT_IN_TWO = " \ue012 "
CUT_IN_FOUR = " \ue014 "  #: where a phrase cuts in four ("quarter the onions")
_END = r"(?=\s*(?:[^\w\s-]|$))"  # the end of the phrase: a mark, or the end of the line


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _rules(*rules: tuple[str, str]) -> tuple[tuple["re.Pattern[str]", str], ...]:
    return tuple((re.compile(pattern), replacement) for pattern, replacement in rules)


def _parts(names: dict[int, str]) -> dict[str, float]:
    """Each word of ``names`` as one part of its key: {5: "fifth fifths"} reads both as 1/5."""
    return {word: 1 / n for n, words in names.items() for word in words.split()}


def _exact(
    cardinals: dict[str, int], fractions: dict[str, float], plurals: str, groups: dict[str, int], percent: tuple[
        tuple[str, str], ...], half_takes_article: bool, rewrites: tuple[tuple["re.Pattern[str]", str], ...],
    ordinals: dict[str, int], splits: dict[str, int], cutters: str, **sets: str,
) -> ExactWords:
    return ExactWords(
        cardinals=MappingProxyType(cardinals), fractions=MappingProxyType(fractions), plural_fractions=_set(plurals),
        groups=MappingProxyType(groups), percent=percent, half_takes_article=half_takes_article, rewrites=rewrites,
        ordinals=MappingProxyType(ordinals), splits=MappingProxyType(splits), cutters=re.compile(cutters),
        **{name: _set(words) for name, words in sets.items()},
    )


def _ranked(names: dict[int, str]) -> dict[str, int]:
    """Each word of ``names`` as its key: {3: "third"}."""
    return {word: n for n, words in names.items() for word in words.split()}


_EXACT_EN = _exact(
    cardinals={"thousand": 1000, "twice": 2, "thrice": 3, "both": 2, "twofold": 2, "threefold": 3, "triple": 3,
               "tripled": 3},
    fractions=_parts({5: "fifths", 6: "sixths", 7: "sevenths", 9: "ninths", 10: "tenths"}),
    ordinals=_ranked({3: "third", 4: "fourth", 5: "fifth", 6: "sixth", 7: "seventh", 8: "eighth", 9: "ninth",
                      10: "tenth"}),
    part_nouns="part", of_words="of",
    splits={"halve": 2, "halved": 2, "halving": 2, "quartered": 4, "quartering": 4},
    cutters=r"cut|cuts|cutting|slice|sliced|slicing|divide|divides|divided|dividing|split|splits|splitting|break|"
            r"breaks|breaking|broken|tear|tears|tearing|torn|chop|chops|chopped|chopping|fold|folds|folded|folding|"
            r"carve|carves|carved|carving",
    clause_ends="that which who where when then once while",
    cut_ends="and then the lengthwise lengthways crosswise crossways widthwise horizontally vertically",
    plurals="fifths sixths sevenths ninths tenths",
    groups={"dozen": 12},
    percent=(),
    half_takes_article=True,
    rewrites=_rules(
        # A manner, not a count. "two at a time" still writes its two.
        (r"\bone (?:at a time|by one|after the other|after another)\b", IDLE),
        (r"\b(on|from|to|at|along) one (?=(?:side|end|edge|corner)\b)", r"\1 ; "),
        (r"\bone(?=-(?:pot|pan|tray|bowl)\b)", IDLE),
        (r"\bin one go\b", IDLE),
        # "une nuit" is an article, and "overnight" no number, so neither is the one of "for one night". "Two nights"
        # writes its two, and "one night and a half" its one and a half.
        (r"(?<![\w-])one (?=(?:full |whole )?night\b(?! and a half\b))", IDLE),
        (r"\bfour-spice\b", IDLE),  # quatre-épices
        (r"\bthree kings?'?s? (?=cake\b|bread\b)", IDLE),  # Dreikönigskuchen
        (r"\bhalf[ -]moons?\b", IDLE),  # a shape
        (r"\bonce (?=or twice\b)", ONE),
        # "until twice its size" is "until doubled", which no language's reader counts. "Add twice its volume of
        # water" is an amount.
        (r"\b(until|till) ((?:it is |they are |it has |they have )?(?:about |almost |nearly |roughly )?)"
         r"twice (?:its|their) (?:original )?(?:size|volume)\b", r"\1 \2 ; "),
        # "Cut in half." and "in half lengthwise", never "in half a glass" or "fold in half of it"
        (r"\bin half(?=\s*(?:[^\w\s-]|$)|\s+(?:and|then|or|again|lengthwise|lengthways|crosswise|crossways|"
         r"horizontally|vertically)\b)|\binto halves\b|\bhalfway\b|\bmidway\b|\bhalf[- ](?:fill|full|filled)\b",
         CUT_IN_TWO),
        (r"(?<!\ba )(?<!\bone )(?<!\bthe )(?<!\beach )(?<!\bevery )\bquarter (?=the\b|them\b|it\b|each\b)",
         CUT_IN_FOUR),
        (r"\bdouble (?=the (?:amount|quantity|weight)\b)", TWO),
        (r"\b(?:middle|centre|center|centred|centered)\b", MIDDLE),
        (r"\bpound cakes?\b", IDLE),  # no pound
    ),
    articles="a an", definite="the", amounts="hour minute litre liter kilo kilogram kilogramme pound",
    adjectives="good full whole further additional extra",
    measures="hour hours hr hrs h minute minutes min mins day days week weeks month months year years cup cups "
             "teaspoon teaspoons tsp tablespoon tablespoons tbsp glass glasses litre litres liter liters l dl cl ml "
             "kilo kilos kilogram kilograms kg gram grams g pound pounds lb lbs ounce ounces oz pint pints quart "
             "quarts inch inches cm centimetre centimetres centimeter centimeters",
    conjunctions="and", halves="half", ranges="or to", into="in into",
    pieces="pieces parts sections segments wedges", evenly="equal even equally sized",
    function_words="of at in on until till for before after over from with then and while if as by per the "
                   "lengthwise lengthways crosswise crossways widthwise horizontally vertically across along",
    nouns="",
    prepared="chopped sliced diced grated peeled minced crushed", vague="few little bit couple lot",
)

_EXACT_FR = _exact(
    cardinals={"triple": 3},
    fractions=_parts({2: "moities demis demies", 3: "troisiemes", 4: "quatriemes", 5: "cinquiemes", 6: "sixiemes",
                      7: "septiemes", 9: "neuviemes", 10: "dixiemes"}),
    ordinals=_ranked({3: "troisieme", 4: "quatrieme", 5: "cinquieme", 6: "sixieme", 7: "septieme", 8: "huitieme",
                      9: "neuvieme", 10: "dixieme"}),
    part_nouns="partie part", of_words="de d du des",
    splits={},
    cutters=r"(?:coup|divis|partag|separ|pli)(?:e|es|ez|er|ent|ons|ant|ee|ees)|tranch(?:ez|er|ons|ant|ee|ees)|"
            r"ouvr(?:e|ez|ir|ons|ant)|ouverte?s?|fend(?:s|ez|re|ons|ant|u|ue|us|ues)|"
            r"(?:eminc|hach|decoup)(?:e|es|ez|er|ent|ons|ant|ee|ees)",
    clause_ends="que qui qu dont ou quand puis ensuite lorsque pendant",
    cut_ends="et puis le la les dans longitudinalement horizontalement",
    plurals="cinquiemes sixiemes septiemes neuviemes dixiemes",
    groups={"huitaine": 8, "dizaine": 10, "dizaines": 10, "douzaine": 12, "douzaines": 12, "quinzaine": 15,
            "vingtaine": 20, "trentaine": 30, "quarantaine": 40, "cinquantaine": 50, "soixantaine": 60,
            "centaine": 100, "centaines": 100},
    percent=(("pour", "cent"),),
    half_takes_article=False,
    rewrites=_rules(
        (r"\bmille(?:-feuilles?| feuille)\b", IDLE),  # "mille feuilles", a thousand sheets, is a number
        # The cake. "Coupé en quatre quarts" is a cut, and "quatre quarts d'heure" a time.
        (r"\bquatre-quarts\b|(?<!\ben )(?<!\bles )\bquatre quarts\b(?! d)", IDLE),
        (r"\bquatre-epices\b", IDLE),  # the mix; "les quatre épices", with no hyphen, may count four spices
        (r"\bquatre-heures\b", IDLE),  # a child's afternoon snack
        (r"\bdemi(?:[- ](?:sel|ecremee?s?)|-(?:glace|sec|lunes?))\b", IDLE),
        (r"\bun livre\b", IDLE),  # a book; the pound is "une livre"
        # "et demi-citron" opens the next food, where "et demi" alone ends the number before it.
        (r"\bet demi-(?=\w)", "et une demi-"),
        (r"\b(cuillere)(s?) a (?:soupe|cafe|the|dessert)\b", r"\1e\2"),
        (r"\bune? (?=des\b|de (?:ces|mes|tes|ses|nos|vos|leurs)\b|d'entre\b)", ONE),
        # New, not nine: only where no noun follows. "Le fouet neuf fois" is nine times.
        (r"\b(torchon|couteau|pinceau|bocal|moule|linge|chiffon|tamis|fouet) neuf"
         r"(?=\s*(?:[^\w\s-]|$)|\s+(?:et|ou|pour|avec|dans|sur|puis|que|qui)\b)", r"\1 ; "),
        (r"\bmilieu\b|\bcentre\b", MIDDLE),
        (r"\b(?:a )?mi-(?:cuisson|hauteur|parcours|chemin|temps)\b|\ba moitie\b(?! d)", CUT_IN_TWO),
        (r"\ble double (?=d(?:e|u|es)\b|d')(?!d[eu] (?:son |leur )?(?:volume|taille)\b|de sa\b)", TWO),
    ),
    articles="un une", definite="le la l les", amounts="heure minute litre kilo kilogramme livre",
    adjectives="autre bonne petite pleine grosse seule bon petit",
    measures="heure heures h minute minutes min mn jour jours semaine semaines mois an ans tasse tasses cuilleree "
             "cuillerees cuillere cuilleres verre verres litre litres l dl cl ml kilo kilos kg gramme grammes g livre "
             "livres cm centimetre centimetres",
    conjunctions="et", halves="demi demie", ranges="ou a", into="en",
    pieces="morceaux parts parties quartiers", evenly="",
    function_words="de d du des au aux dans sur pour par avec et puis le la les l si environ avant apres selon chaque "
                   "en",
    nouns="", prepared="", vague="peu",
)


def _de_derived() -> dict[str, float]:
    """
    The words German glues from a number and what it counts: "zweimal" 2, "dreistündig" 3, "halbstündige" 1/2,
    "Dreikornbrot" 3. "einmal" is not among them, as "once" is no number in English.
    """
    values: dict[str, float] = {**{_de(n): n for n in range(2, 61)}, "halb": 1 / 2}
    values.update({_DE_ONES[n] + "einhalb": n + 1 / 2 for n in range(2, 10)})
    words: dict[str, float] = {}
    for word, value in values.items():
        words.update({word + "mal": value, word + "korn": value, word + "kornbrot": value})
        for stem in ("fach", "stündig", "minütig", "tägig", "teilig", "lagig"):
            words.update({word + stem + ending: value for ending in ("", "e", "en", "er", "es", "em")})
    return words


def _de_endings(stem: str) -> str:
    return " ".join(stem + ending for ending in ("", "n", "r", "s", "m"))


_EXACT_DE = _exact(
    cardinals=_folded({"beide": 2, "beiden": 2, "beider": 2, "beides": 2, "beidseitig": 2, "fünfgewürz": 5,
                       "fünfgewürzpulver": 5}),
    fractions=_folded({
        **_de_derived(),
        **_parts({
            2: "einhalb hälften halbgar", 3: "eindrittel",
            4: "einviertel viertelstunde viertelstunden viertelliter viertelpfund",
            5: "fünftel", 6: "sechstel", 7: "siebtel", 8: "achtelliter", 9: "neuntel", 10: "zehntel"}),
        "zweidrittel": 2 / 3, "dreiviertelstunde": 3 / 4, "dreiviertelstunden": 3 / 4, "dreiviertelliter": 3 / 4,
        "anderthalbe": 3 / 2, "anderthalben": 3 / 2, "eineinviertel": 5 / 4,
        **{_DE_ONES[n] + "einviertel": n + 1 / 4 for n in range(2, 10)},
    }),
    ordinals=_folded(_ranked({  # "achte" is also "take care"
        3: _de_endings("dritte"), 4: _de_endings("vierte"), 5: _de_endings("fünfte"), 6: _de_endings("sechste"),
        7: _de_endings("siebte") + " " + _de_endings("siebente"), 9: _de_endings("neunte"),
        10: _de_endings("zehnte")})),
    part_nouns="teil", of_words="der des von",
    splits=_folded({**{w: 2 for w in "halbieren halbiere halbiert halbierte halbierten halbierter halbiertes halbvoll "
                                    "halbhoch".split()},
                    **{w: 4 for w in "vierteln viertele geviertelt geviertelte geviertelten".split()}}),
    cutters=r"(?:zer|durch|klein)?schneid(?:e|en|et|est)?|(?:zer|durch|klein)?geschnitten(?:e[nmrs]?)?|"
            r"(?:zer)?teil(?:e|en|t|st)|(?:zer)?geteilt(?:e[nmrs]?)?|"
            r"zerteilt(?:e[nmrs]?)?|brech(?:e|en|t)|brich|gebrochen(?:e[nmrs]?)?|halbier(?:e|en|t)|"
            r"halbiert(?:e[nmrs]?)?|falt(?:e|en|et)|gefaltet(?:e[nmrs]?)?|hack(?:e|en|t)|gehackt(?:e[nmrs]?)?",
    clause_ends="deren dessen welche welcher welches dann danach wenn sobald wahrend",  # "der", "die": articles too
    cut_ends="und dann den die das langs quer waagerecht schneiden teilen brechen",
    plurals="funftel fuenftel sechstel siebtel neuntel zehntel viertelstunden",
    groups={"dutzend": 12},
    percent=(),
    half_takes_article=True,
    rewrites=_rules(
        # "acht geben", "in acht nehmen": to take care. "Geben Sie acht Eier dazu" still writes eight.
        (r"\b(gib|gebt|geben sie) acht(?=,? (?:dass|darauf|ob)\b)", r"\1 ; "),
        (r"\bin acht (?=nehmen\b|genommen\b)|\bausser acht\b", IDLE),
        (r"\beine?s? nach de[mr] ander\w+", IDLE),
        (r"\beine[rs]? (?=(?:der|von|meiner|deiner|unserer|ihrer)\b)", ONE),
        (r"\bein(?:mal|-)? (?=(?:bis|oder) )", ONE),
        (r"\bdoppelt so\b", TWO + IDLE),
        (r"\bdie doppelte (?=menge\b|anzahl\b)", TWO),
        (r"\bmitte\b|\bmittig\b", MIDDLE),  # not "mittlere", which is also medium heat
        (r"\bzur halfte\b|\bauf halber hohe\b|\bnach (?:der )?halfte der \w*zeit\b|\bnach halber \w*zeit\b",
         CUT_IN_TWO),
    ),
    articles="ein eine einen einem einer eines", definite="der die das den dem des",
    amounts="stunde minute liter kilo kilogramm pfund stundchen",
    adjectives="gute guten knappe knappen weitere weiteren ganze ganzen volle vollen gut knapp",
    measures="stunde stunden std h minute minuten min tag tage tagen woche wochen monat monate jahr jahre tasse tassen "
             "essloffel el teeloffel tl glas glaser becher liter l dl cl ml kilo kilogramm kg gramm g pfund cm "
             "zentimeter",
    conjunctions="und", halves="halb halbe halben halber halbes", ranges="oder bis", into="in",
    pieces="teile teilen stucke stucken", evenly="gleich gleiche grosse gleichgrosse gleichmassige",
    function_words="und von vom zum zur mit bei auf im in an am fur der die das den dem des nach vor dann langs quer "
                   "waagerecht horizontal schneiden brechen zerteilen geschnitten geteilt",
    nouns="", prepared="", vague="paar wenig bisschen",
)

_EXACT_IT = _exact(
    cardinals={"entrambi": 2, "entrambe": 2, "ambedue": 2, "ambo": 2, "triplo": 3, "tripla": 3},
    fractions={
        **_parts({2: "mezzora", 3: "terze", 4: "quarte",
                  5: "quinti quinte", 6: "sesti seste", 7: "settimi settime", 8: "ottave", 9: "noni none",
                  10: "decimi decime"}),
        "trequarti": 3 / 4,
    },
    ordinals=_ranked({3: "terzo terza", 4: "quarto quarta", 5: "quinto quinta", 6: "sesto sesta",
                      7: "settimo settima", 8: "ottavo ottava", 9: "nono nona", 10: "decimo decima"}),
    part_nouns="parte", of_words="di d del dello della dell dei degli delle",
    splits={w: 2 for w in "dimezzare dimezzate dimezzato dimezzata dimezzati dimezzatele".split()},
    cutters=r"(?:tagli|tagliuzz|affett|spacc|trit|divid|spezz|sezion|pieg)"
            r"(?:a|are|ate|ato|ata|ati|ando|ere|ete|endo)(?:l[aeio]|ne|gli|glie)*|"
            r"dividi|divis[oaie]|apr(?:i|ire|ite|endo)(?:l[aeio]|ne)*|apert[oaie]",
    clause_ends="che cui quando poi dopo mentre quindi",
    cut_ends="e ed poi il lo la i gli le nel longitudinalmente orizzontalmente verticalmente",
    plurals="terze quarte quinti quinte sesti seste settimi settime ottave noni none decimi decime",
    groups={"decina": 10, "decine": 10, "dozzina": 12, "dozzine": 12, "quindicina": 15, "ventina": 20, "trentina": 30,
            "quarantina": 40, "cinquantina": 50, "sessantina": 60, "centinaio": 100, "centinaia": 100},
    percent=(("per", "cento"),),
    half_takes_article=False,
    rewrites=_rules(
        (r"\bun'(?=\w)", "un "),
        # "you are", never "six": only before what a person can be. "Se sei persone" still writes six.
        (r"\b(se|quando|tu|non) sei (?=di fretta\b|a dieta\b|alle prime\b|una? \w|(?:pront|sicur|vegetarian|vegan|"
         r"allergic|intolleran|celiac|golos|abituat)\w+)", r"\1 ; "),
        # The middle. "In mezzo litro d'acqua" writes a half, so only before "to the", or at the end of the phrase.
        (r"\bin mezzo (?=(?:a|ad|al|allo|alla|all|ai|agli|alle)\b)", MIDDLE),
        (r"\bin mezzo" + _END, DOUBT),  # in the middle, or in half ("tagliate le mele in mezzo")
        (r"\ba meta\b|\ba mezz(?:a |')altezza\b", CUT_IN_TWO),
        # "nel mezzo litro" is the only half it writes
        (r"\bnel mezzo\b(?! (?:litro|chilo|kg|l|etto|bicchiere|cucchiaio|cucchiaino)\b)", MIDDLE),
        (r"\b(ripiano|griglia|parte) di mezzo" + _END, r"\1" + MIDDLE),
        (r"\bcentro\b", MIDDLE),
        (r"\bper mezzo (?=di\b|del\b|della\b)", IDLE),
        (r"\bdi mezza stagionatura\b", IDLE),
        (r"\btorta (?:ai )?quattro quarti\b", IDLE),
        (r"\bun[oa] (?=(?:dei|degli|delle)\b|di (?:loro|quest\w+|quell\w+)\b)", ONE),
        (r"\bil doppio (?=(?:di|del|dello|della|dell|dei|degli|delle)\b)"
         r"(?!del (?:suo |loro )?volume\b|della sua\b|delle dimensioni\b)", TWO),
    ),
    articles="un uno una", definite="il lo la l i gli le", amounts="ora oretta minuto litro chilo chilogrammo kilo",
    adjectives="altra altro buona buon intera intero",
    measures="ora ore h minuto minuti min giorno giorni settimana settimane mese mesi anno anni tazza tazze cucchiaio "
             "cucchiai cucchiaino cucchiaini bicchiere bicchieri litro litri l dl cl ml chilo chili kilo kg grammi g "
             "etto etti cm centimetro centimetri",
    conjunctions="e ed", halves="mezzo mezza", ranges="o a", into="in",
    pieces="pezzi parti spicchi", evenly="",
    function_words="di d del dello della dell dei degli delle ad al allo alla all ai agli alle nel nella nell per con "
                   "da dal dalla fino finche e ed poi su sul sulla il lo la l i gli le se prima dopo circa ogni mentre "
                   "longitudinalmente orizzontalmente verticalmente",
    nouns="limone lime arancia cipolla scalogno carota patata peperone pomodoro melanzana zucchina zucca mela pera "
          "banana uovo spicchio bustina cubetto fetta barattolo mazzetto rametto gambo foglia dose mestolo",
    prepared="tritata tritato affettata affettato grattugiata grattugiato tagliata tagliato sbucciata sbucciato",
    vague="po poco pochino paio",
)

# What may follow "a fuego medio" for "medio" to be the heat: never a food, a unit or "de", for "pon al fuego medio
# litro de agua" and "medio de la leche" write a half.
_ES_AFTER_HEAT = (
    r"(?=\s*(?:[^\w\s-]|$)|\s+(?:\d|[\u00bc-\u00be\u2150-\u215e]|(?:y|o|a|al|en|con|sin|por|para|durante|hasta|unos|unas|el|la|los|las|que|"
    r"mientras|removiendo|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|once|doce|quince|veinte|veinticinco|treinta|"
    r"cuarenta|cocina|cocinar|cuece|cocer|sofrie|sofreir|frie|freir|dora|dorar|calienta|calentar|rehoga|saltea)\b))"
)
_ES_AFTER_SIZE = _ES_AFTER_HEAT[:-1] + r"|\s+(?:pelad|cortad|picad|lavad|cocid|troced|trocead|rallad)[oa]s?\b)"
_ES_LEVEL = r"(?:[ -](?:alto|alta|bajo|baja))"

_EXACT_ES = _exact(
    cardinals={
        "ambos": 2, "ambas": 2, "triple": 3,
        # "treintaicinco", in one word
        **{f"{tens}i{_fold(_ES_ONES[u])}": 10 * t + u for t, tens in enumerate(_ES_TENS) if tens for u in range(1, 10)},
    },
    fractions={
        **_parts({2: "mitades", 3: "terceras", 4: "cuartas", 5: "quintos quintas", 6: "sextos sextas",
                  7: "septimos septimas", 8: "octavas", 9: "novenos novenas", 10: "decimos decimas"}),
    },
    ordinals=_ranked({3: "tercer tercero tercera", 4: "cuarto cuarta", 5: "quinto quinta", 6: "sexto sexta",
                      7: "septimo septima", 8: "octavo octava", 9: "noveno novena", 10: "decimo decima"}),
    part_nouns="parte", of_words="de del",
    splits={},
    cutters=r"(?:cort|separ)(?:a|ar|ad|ado|ada|ados|adas|ando|e|en|amos)(?:l[oa]s?|se)*|"
            r"dobl(?:a|ar|ad|ado|ada|ados|adas|ando|amos)(?:l[oa]s?|se)*|"
            r"divid(?:e|ir|id|ido|ida|idos|idas|iendo|en|imos)(?:l[oa]s?|se)*|"
            r"part(?:ir|id|ido|ida|idos|idas|iendo|imos)(?:l[oa]s?|se)*|parte(?:l[oa]s?|se)+|abr(?:e|ir|id|en|iendo)(?:l[oa]s?)*|abiert[oa]s?|"
            r"trocea(?:r|d|do|da|dos|das|ndo)?(?:l[oa]s?)*|(?:rebana|pica)(?:r|d|do|da|dos|das|ndo)?(?:l[oa]s?)*",
    clause_ends="que cual cuales donde cuando luego despues mientras",
    cut_ends="y e luego el la los las longitudinalmente horizontalmente",
    plurals="terceras cuartas quintos quintas sextos sextas septimos septimas octavas novenos novenas decimos decimas",
    groups={"decena": 10, "decenas": 10, "docena": 12, "docenas": 12, "quincena": 15, "veintena": 20, "treintena": 30,
            "cincuentena": 50, "centenar": 100, "centenares": 100},
    percent=(("por", "ciento"), ("por", "cien")),
    half_takes_article=False,
    rewrites=_rules(
        (rf"\bmedi[oa]{_ES_LEVEL}\b", IDLE),
        # The adjective agrees with its noun: "al horno media hora" writes a half.
        (rf"\b(fuego(?: a)?|calor|horno|termino|punto) medio{_ES_AFTER_HEAT}", r"\1 ; "),
        (rf"\b(temperatura|potencia|velocidad|intensidad|llama|altura) media{_ES_AFTER_HEAT}", r"\1 ; "),
        (rf"\b(tamano|grosor|calibre) medio{_ES_AFTER_SIZE}", r"\1 ; "),
        (r"\ba medio fuego\b", IDLE),
        # The middle. "En medio litro de agua" writes a half.
        (r"\ben (?:el )?medio(?: (?=(?:de|del)\b)|" + _END + ")", MIDDLE),
        (r"\bcentro\b", MIDDLE),
        (r"\bpor medio (?=de\b|del\b)", IDLE),
        (r"\b(rejilla|bandeja|balda|parte) (?:del|de en) medio" + _END, r"\1" + MIDDLE),
        (r"\b(?:por|hasta) la mitad\b(?! de)|\ba la mitad de la coccion\b|\ba media (?:coccion|altura)\b", CUT_IN_TWO),
        (r"\bmedias? lunas?\b|\ba media (?:noche|manana|tarde)\b", IDLE),
        (r"\bmil hojas\b(?! de\b)", IDLE),
        (r"\btemperatura de cuarto\b", IDLE),
        (r"\bcada uno\b", IDLE),
        (r"\b(?:de )?uno (?:a|en|por|tras) uno\b|\buno a la vez\b|\buno (?:tras|sobre|encima de) otro\b", IDLE),
        (r"\buna (?=de (?:las|ellas|estas|esas)\b)", ONE),
        (r"\bel doble (?=(?:de|del)\b)(?!de su\b|del? (?:volumen|tamano)\b)", TWO),
    ),
    articles="un una", definite="el la los las lo", amounts="hora horita minuto litro kilo kilogramo libra",
    adjectives="otra otro buena buen larga",
    measures="hora horas h minuto minutos min dia dias semana semanas mes meses ano anos taza tazas cucharada "
             "cucharadas cucharadita cucharaditas vaso vasos litro litros l dl cl ml kilo kilos kg gramos g libra "
             "libras cm centimetro centimetros",
    conjunctions="y", halves="medio media", ranges="o u a", into="en",
    pieces="partes trozos pedazos gajos", evenly="",
    function_words="de del al en con por para y durante hasta sin sobre el la los las que si antes despues luego cada "
                   "aproximadamente longitudinalmente horizontalmente",
    nouns="limon lima naranja cebolla cebolleta zanahoria patata papa pimiento tomate berenjena calabacin calabaza "
          "pepino aguacate manzana pera platano huevo diente sobre lata manojo rebanada rama hoja puerro chorizo",
    prepared="picada picado cortada cortado pelada pelado rallada rallado troceada troceado",
    vague="poco poquito par",
)

_NL_AMOUNT = (
    r"(?:[\d\u00bc-\u00be\u2150-\u215e]|\b(?:een|één|paar|enkele|per|"
    + "|".join(sorted({*_NL.fractions, *(w for w, n in _NL.cardinals.items() if n <= 100)}, key=len, reverse=True))
    + r")\b)"
    # any word between ("2 flinke ons"), but not one that makes "ons" us ("een van ons")
    r"(?:\s+(?!(?:van|voor|bij|met|en|of|is|zijn|door|als|volgens?|volg|onder|tussen)\b)[^\W\d_]+)?"
)

_EXACT_NL = _exact(
    cardinals={
        "één": 1,  # the check keeps this one word's accents, which part it from the article
        "beide": 2, "beiden": 2, "allebei": 2, "tweetal": 2, "drietal": 3, "viertal": 4, "vijftal": 5, "zestal": 6,
        "zevental": 7, "weerszijden": 2, "driedubbele": 3, "vijfkruiden": 5, "vijfkruidenpoeder": 5,
        **{_NL_ONES[n] + "maal": n for n in range(2, 13)},
        # "in zessen": into two, three and four are cuts (``splits``, ``rewrites``)
        "vijven": 5, "zessen": 6, "zevenen": 7, "achten": 8, "negenen": 9, "tienen": 10, "twaalven": 12,
    },
    fractions={
        **_parts({2: "halfgaar halfgare halfje halfjes halveliter halfliter", 4: "kwartliter",
                  5: "vijfde vijfden", 6: "zesde zesden", 7: "zevende zevenden",
                  9: "negende negenden", 10: "tiende tienden"}),
        "vierde": 1 / 4, "vierden": 1 / 4, "driekwartliter": 3 / 4, "eneenhalf": 3 / 2, "eneenhalve": 3 / 2,
    },
    ordinals=_ranked({3: "derde", 4: "vierde", 5: "vijfde", 6: "zesde", 7: "zevende", 8: "achtste", 9: "negende",
                      10: "tiende"}),
    part_nouns="deel", of_words="van",
    splits={**{w: 2 for w in "halveer halveert halveren halverend gehalveerd gehalveerde halfvol".split()},
            "tweeen": 2, "drieen": 3},
    cutters=r"(?:door|open|fijn|af)?(?:snijd?|snijdt|snijden|gesneden)|(?:ver)?deelt?|verdelen|verdeeld|"
            r"breekt?|breken|gebroken|vouwt?|vouwen|gevouwen|hakt?|hakken|scheurt?|scheuren|gescheurd",
    clause_ends="die dat welke waar wanneer als dan daarna vervolgens zodra terwijl",
    cut_ends="en dan de het overlangs overdwars",
    plurals="vijfde vijfden zesde zesden zevende zevenden negende negenden tiende tienden vierde vierden",
    groups={"tiental": 10, "dozijn": 12, "vijftiental": 15, "twintigtal": 20, "dertigtal": 30, "veertigtal": 40,
            "vijftigtal": 50, "honderdtal": 100},
    percent=(),
    half_takes_article=True,
    rewrites=_rules(
        # An ons is 100 g, and a translation writes "ounce". "Bij ons" is "with us".
        (rf"{_NL_AMOUNT}\s*ons\b|\bonsjes?\b", DOUBT),
        # "zeven" is also to sift: only straight after what is sifted, and never before what seven could count.
        (r"\b(\w*(?:bloem|meel|suiker|poeder)|cacao|maizena|zout|kaneel|soda|mengsel|te|samen|kom|er(?:over|"
         r"boven|door|bij)) zeven"
         rf"(?!\s*,\s*(?:\d|(?:{'|'.join(_NL_ONES[2:] + _NL_TENS[2:])})\b))"
         r"(?=\s*(?:[^\w\s-]|$)|\s+(?:en|boven|door|samen|in|met|op)\b)", r"\1 ; "),
        # To observe: "neem de tijd in acht". "In acht" alone cuts in eight.
        (r"\bin acht (?=nemen\b|genomen\b|te nemen\b)", IDLE),
        (r"\b(neemt?|houdt?|hou)((?: (?!en\b|\w*snij|\w*sned|verde)[^\W\d_]+){1,5}) in acht" + _END, r"\1\2 ; "),
        # "Een minuut of tien" is about ten minutes. "Een uur of twee" may be one or two.
        (r"\been (?:uur|uurtje|minuut|minuutje|dag|week) of (?!\w+ (?:kwartier|minuut|minuten|min)\b)"
         rf"(?=[13-9]|2\d|(?:{'|'.join(_NL_ONES[3:] + _NL_TENS[2:])})\b)",
         IDLE),
        (r"\b(?:in )?(?:een|één) keer\b", IDLE),  # once, or in one go
        (r"\been (?=(?:derde|vierde|vijfde|achtste) (?:kop|kopje|theelepel|eetlepel|tl|el|liter|kilo)\b)", ONE),
        (r"\bverdubbel (?=de hoeveelhe(?:id|den)\b)", TWO),
        (r"\b(vult?|vullen|gevuld)\b([^.;]*?) (?:voor|tot) de helft\b", r"\1\2" + CUT_IN_TWO),
        (r"\b(?:voor|tot) de helft (?=(?:vullen|gevuld|vol)\b)", CUT_IN_TWO),
        # A manner, not a count.
        (r"\b(?:een|één) voor (?:een|één)\b", IDLE),
        (r"\b(aan|op|van|naar) (?:een|één) (?=(?:kant|zijde|uiteinde)\b)", r"\1 ; "),
        (r"\been (?=van (?:de|die|deze|hen|mijn|je|jouw|onze)\b)", ONE),
        (r"\bhalf[ -]om[ -]half\b", IDLE),  # mixed mince
        (r"\bhalf vuur\b|\bhalve maan(?:tjes?)?\b", IDLE),  # medium heat; a shape
        (r"\bin vieren\b", CUT_IN_FOUR),
        (r"\bdoormidden\b|\bmiddendoor\b|\bhalverwege\b", CUT_IN_TWO),
        (r"\bmidden\b", MIDDLE),
        (r"\bde dubbele (?=hoeveelheid\b)|\bhet dubbele (?=van\b)", TWO),
    ),
    articles="een", definite="de het", amounts="uur uurtje minuut liter kilo kilogram pond",
    adjectives="goed klein extra heel ruim dik krap vol",
    measures="uur uren u minuut minuten min dag dagen week weken maand maanden jaar jaren kop kopje kopjes koppen "
             "eetlepel eetlepels el theelepel theelepels tl glas glazen liter l dl cl ml kilo kilogram kg gram g pond "
             "cm centimeter",
    conjunctions="en", halves="half halve", ranges="of tot a", into="in",
    pieces="stukken stukjes delen parten partjes", evenly="gelijke even grote",
    function_words="en van voor naar met bij op in aan de het dat die na dan tot door om uit over per ongeveer "
                   "overlangs overdwars laten rusten koken bakken",
    nouns="", prepared="", vague="paar beetje weinig",
)

#: What the numbers check reads beside ``NUMBER_WORDS``, by language code. No other reader reads it.
EXACT_WORDS: Mapping[str, ExactWords] = MappingProxyType({
    "en": _EXACT_EN, "fr": _EXACT_FR, "de": _EXACT_DE, "it": _EXACT_IT, "es": _EXACT_ES,
    "nl": _EXACT_NL,
})
