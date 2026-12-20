"""
recipeparser/core/number_words.py — the number words of recipe text, one table keyed by language (D3).

A language's entry holds every word its readers read as a number: the cardinals and fractions the numbers check
counts in a source, the tens and plural fractions that build a compound from them, and the counts from one to
ninety-nine that ``count_tokens`` wraps (Cayenne's domain/countWords.ts spells the same). Pure: no I/O.
"""
from __future__ import annotations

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

#: Every language whose number words are read, by its language code.
NUMBER_WORDS: Mapping[str, LanguageWords] = MappingProxyType({"en": _EN, "fr": _FR, "de": _DE, "it": _IT, "es": _ES})
