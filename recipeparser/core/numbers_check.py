"""
recipeparser/core/numbers_check.py — the numbers check of a translation, and the languages translated (D3).

Column by column, every value the translation writes must be one the original writes, and every value the
original writes must appear in the translation, as often; figures and number words count on both sides, each side read
under its own convention. The check refuses and never repairs. It reads exactly, one value per number written,
apart from ``unmatched_numbers``' reader, which over-counts on purpose. Pure: no I/O.

A line is read from left to right as words, figures and marks. A phrase that holds a number's word but writes no
number ("a fuego medio") is set aside first; a compound that is one value ("due e mezzo", "half a dozen", "tagliare
in quattro") is read as that value. A phrase two readings fit refuses its column: a refusal is visible, a changed
amount is not. tests/unit/numbers_corpus.py is the corpus it is tuned against.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple, Union

from recipeparser.core.convention import Convention, separators
from recipeparser.core.number_words import (
    CUT_IN_FOUR,
    CUT_IN_TWO,
    DOUBT,
    EXACT_WORDS,
    IDLE,
    MIDDLE,
    NUMBER_WORDS,
    ONE,
    TWO,
    ExactWords,
)
from recipeparser.core.numbers import exact_figures, writes_decimal_comma, writes_non_group_comma

#: The languages a recipe is translated from and to: one configuration list (Claude's call; the owner can change it).
TRANSLATABLE: tuple[str, ...] = ("en", "fr", "de", "it", "es", "nl")

#: The column whose items each open with their amount.
_INGREDIENT_LINES = "ingredient_lines"

# Whole words, letters in any script; a hyphen parts words, so "vingt-cinq" and "vingt cinq" read alike.
_WORD = re.compile(r"[^\W\d_]+")
# The horizontal spaces (Unicode Zs): the only whitespace that joins words, or figures, into one number.
_SPACES = "\u0020\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000"
_LINE_BREAK = re.compile(rf"[^\S{_SPACES}]+")
_HYPHENS = re.compile("[\u2010\u2011]")
_APOSTROPHES = re.compile("[\u2018\u2019]")
# A word, a run of spaces, a hyphen between two letters, which joins as a space does ("quatre-vingt-dix"), or a mark.
_TOKEN = re.compile(r"(?P<word>[^\W\d_]+)|(?P<joins>\s+|(?<=[^\W\d_])-(?=[^\W\d_]))|(?P<mark>.)")
# A word and the word after it, of four letters or more: a name such as "tres leches", "demi-glace".
_TWO_WORDS = re.compile(r"\b([^\W\d_]+)[ -](?=([^\W\d_]{4,})\b)")
#: Stands in a line's tokens for a number written in figures.
_FIGURE = "#"
#: A value as the check counts it: an amount, or a cut into N, the Nth place or the middle, which only their like
#: match. "Cut in
#: two" never stands for "use half", nor "the third egg" for "a third of the egg".
Value = Union[float, Tuple[str, int]]
#: The marks a rewrite leaves (number_words), each one token: the figure it writes, or the value it reads as.
_MARKED_FIGURES = {ONE.strip(): 1.0, TWO.strip(): 2.0}
_MARKED: Dict[str, Optional[Value]] = {
    DOUBT.strip(): None, MIDDLE.strip(): ("mid", 1), CUT_IN_TWO.strip(): ("cut", 2), CUT_IN_FOUR.strip(): ("cut", 4),
}
#: The private use area, where the marks are: a recipe's own such characters (icons) stand as IDLE before any rewrite.
_PRIVATE = re.compile("[\ue000-\uf8ff]")
_HALF, _QUARTER, _THREE_QUARTERS = 1 / 2, 1 / 4, 3 / 4
#: Units too small to be halved in words: "200 g e mezza cipolla" is 200 and a half, never 200.5.
_NEVER_HALVED = frozenset("g gram grams gramm gramme grammes grammi gramos ml cl".split())


def translatable(language: str) -> bool:
    """Whether a recipe in ``language`` can be translated: the language is listed and its number words are read."""
    return language in TRANSLATABLE and language in NUMBER_WORDS


#: The Dutch one, however its accents are written: without them it is the article "een".
_EEN = re.compile(r"\b(?:éé|ée|eé)n\b")


def _fold(text: str) -> str:
    """
    ``text`` as the check reads it: lower case, no accents, "ß" as "ss", one hyphen and one apostrophe. One word
    keeps its accents, the Dutch "één", which only they part from the article.
    """
    parts = _EEN.split(unicodedata.normalize("NFC", text.lower()))
    bare = "één".join(
        "".join(c for c in unicodedata.normalize("NFD", part) if not unicodedata.combining(c)) for part in parts
    )
    return _APOSTROPHES.sub("'", _HYPHENS.sub("-", bare.replace("ß", "ss")))


def _phrase(text: str) -> str:
    return " ".join(_WORD.findall(_fold(text)))


@dataclass(frozen=True)
class _Lexicon:
    """A language's number words as the check reads them, each phrase folded, its words joined by one space."""

    language: str
    cardinals: Mapping[str, float]
    fractions: Mapping[str, float]
    parts: FrozenSet[str]  #: the fractions a one or a conjunction may lead, never "halved" or an ordinal
    plurals: FrozenSet[str]  #: the fractions a number leads: "three quarters" is one value
    longest: int  #: the most words a phrase holds
    exact: ExactWords

    def reads(self, word: str) -> bool:
        """Whether ``word`` alone is a number word."""
        return word in self.cardinals or word in self.fractions

    def phrase_at(self, words: Sequence[str], i: int) -> Optional[Tuple[str, int]]:
        """The longest phrase that starts at ``words[i]``, and where it ends; else None."""
        for size in range(min(self.longest, len(words) - i), 0, -1):
            phrase = " ".join(words[i:i + size])
            if self.reads(phrase):
                return phrase, i + size
        return None


@lru_cache(maxsize=None)
def _lexicon(language: str) -> _Lexicon:
    lang, exact = NUMBER_WORDS[language], EXACT_WORDS[language]
    # English spells its compounds ("twenty-five") only among its counts; every other entry's counts are cardinals.
    cardinals = {
        _phrase(w): float(n) for table in (lang.counts, lang.cardinals, exact.cardinals) for w, n in table.items()
        if w not in exact.groups
    }
    fractions = {_phrase(w): f for table in (lang.fractions, exact.fractions) for w, f in table.items()}
    # Not "halves": two halves are the two parts of one thing, which every other language writes as 2 and a half.
    plurals = frozenset(w for w in map(_phrase, lang.plural_fractions | exact.plural_fractions) if fractions[w] < 0.5)
    parts = frozenset(map(_phrase, lang.fractions)) | {w for w in fractions if w.endswith("viertelstunde")}
    longest = max(len(p.split()) for p in [*cardinals, *fractions])
    return _Lexicon(language, cardinals, fractions, parts, plurals, longest, exact)


@dataclass
class _Reading:
    """What a line writes: its values; whether a phrase of it reads two ways; and the lone "one" it may open with."""

    values: List[Value] = field(default_factory=list)
    doubtful: bool = False
    opens_with_article: bool = False
    opens_with_one: bool = False


@dataclass(frozen=True)
class _Tail:
    """The part that a conjunction joins to a whole number before it: "e mezzo", "and a quarter", "y 1/2"."""

    value: float
    end: int
    word: str  #: the word that writes the half, "" where another part or a figure does
    in_figures: bool


class _Line:
    """One line of a text, as folded words, figures and marks, read under one language."""

    def __init__(self, text: str, conv: Convention, comma_seen: bool, lexicon: _Lexicon) -> None:
        self._lexicon = lexicon
        self._exact = lexicon.exact
        text = _PRIVATE.sub(IDLE, text)  # a scraped icon still parts the figures beside it, as a space would not
        for pattern, replacement in self._exact.rewrites:
            text = pattern.sub(replacement, text)
        text, figures = exact_figures(text, conv, comma_seen)
        self._tokens: List[str] = []
        self._figures: Dict[int, List[float]] = {}
        at = 0
        for start, end, values in figures:
            self._add_words(text, at, start)
            self._figures[len(self._tokens)] = values
            self._tokens.append(_FIGURE)
            at = end
        self._add_words(text, at, len(text))
        for k, token in enumerate(self._tokens):  # read only now, so that no figure beside it joined it
            if token in _MARKED_FIGURES:
                self._tokens[k], self._figures[k] = _FIGURE, [_MARKED_FIGURES[token]]

    def _add_words(self, text: str, start: int, end: int) -> None:
        for match in _TOKEN.finditer(text, start, end):
            if match.lastgroup != "joins":
                self._tokens.append(match.group(0))

    # ── what stands at a token ───────────────────────────────────────────

    def _at(self, i: int) -> str:
        return self._tokens[i] if 0 <= i < len(self._tokens) else ""

    def _is_word(self, i: int) -> bool:
        return self._at(i).isalpha()

    def _ends(self, i: int) -> bool:
        """Whether the phrase ends before token ``i``: at the end of the line, a mark or a figure."""
        return not self._is_word(i)

    def _cardinal(self, i: int) -> Optional[Tuple[float, int]]:
        """
        The whole number the words from ``i`` spell, and where it ends; None where they start with no cardinal.
        A cardinal before a plural fraction is their product ("tre quarti" 3/4); a number before the word for a
        hundred or a thousand, smaller than it, is their product ("deux cents" 200, "dos mil" 2000); and a round
        hundred or thousand takes the smaller number that follows as its sum ("trois cent cinquante" 350, "two
        hundred and fifty" 250, "cent un" 101).
        """
        lexicon = self._lexicon
        found = lexicon.phrase_at(self._tokens, i)
        if found is None or found[0] not in lexicon.cardinals:
            return None
        phrase, i = found
        value = lexicon.cardinals[phrase]
        if self._at(i) in lexicon.plurals:
            return value * lexicon.fractions[self._at(i)], i + 1
        value, i = self._times_hundred(value, i)
        if value >= 100 and value % 100 == 0:
            joined = lexicon.language == "en" and self._at(i) == "and"
            rest = self._cardinal(i + 1 if joined else i)
            if rest is None and lexicon.language in ("fr", "es") and self._at(i) in self._exact.articles:
                # "cent un" is 101 only where nothing, a unit or a plural follows: "à cent un bon moment" is 100
                # and "a"; "cent un dalmatiens" is 101.
                following = self._at(i + 1)
                if not (self._ends(i + 1) or following in self._exact.measures or following.endswith(("s", "x"))):
                    return None
                rest = (1.0, i + 1)
            limit = 1000 if value % 1000 == 0 and not joined else 100
            if rest is not None and rest[0] == int(rest[0]) and rest[0] < limit:
                value, i = value + rest[0], rest[1]
        return value, i

    def _times_hundred(self, value: float, i: int) -> Tuple[float, int]:
        """``value`` times each word for a hundred or a thousand that follows it from ``i`` ("2 thousand")."""
        while (times := self._lexicon.cardinals.get(self._at(i), 0.0)) in (100, 1000) and value < times:
            value, i = value * times, i + 1
        return value, i

    def _whole(self, i: int) -> Optional[Tuple[float, int]]:
        """
        The number written at ``i`` in figures or as a cardinal, and where it ends: with the plural fraction or the
        group it counts ("3 quarters", "two dozen"), and with its percent sign, spelled "pour cent".
        """
        lexicon, exact = self._lexicon, self._exact
        if i in self._figures:
            values = self._figures[i]
            if len(values) != 1:
                return None
            value, i = self._times_hundred(values[0], i + 1)
        else:
            cardinal = self._cardinal(i)
            if cardinal is None:
                return None
            value, i = cardinal
        following = self._at(i)
        if math.isfinite(value) and value >= 1 and value == int(value) and following in lexicon.plurals:
            value, i = value * lexicon.fractions[following], i + 1
        elif value == 1 and (following in lexicon.parts or following in exact.ordinals):
            part = lexicon.fractions.get(following) or 1 / exact.ordinals[following]
            if following.startswith("een") or part < 1 and not math.isclose(1 / part, round(1 / part)):
                value, i = value + part, i + 1  # "1 eenderde", "1 dreiviertel": the part has its own number
            elif part < 1:  # "one half", "1 third"
                value, i = part, i + 1
        value, i = self._times_group(value, i)
        percent = (self._at(i), self._at(i + 1)) in exact.percent
        if percent and (self._ends(i + 2) or self._at(i + 2) in exact.function_words):  # not "2 pour cent grammes"
            i += 2
        return value, i

    def _times_group(self, value: float, i: int) -> Tuple[float, int]:
        """``value`` times the group word at ``i``, an article between them or not ("half a dozen", "due dozzine")."""
        j = i + 1 if self._at(i) in self._exact.articles else i
        group = self._exact.groups.get(self._at(j))
        return (value, i) if group is None else (value * group, j + 1)

    def _fraction(self, i: int) -> Optional[Tuple[float, int]]:
        """The part or the group a word at ``i`` writes alone ("half", "una dozzina"), and where it ends."""
        if self._at(i) in self._exact.groups:
            return float(self._exact.groups[self._at(i)]), i + 1
        found = self._lexicon.phrase_at(self._tokens, i)
        if found is None or found[0] not in self._lexicon.fractions:
            return None
        return self._times_group(self._lexicon.fractions[found[0]], found[1])

    def _writes_number(self, i: int) -> bool:
        return self._at(i) == _FIGURE or self._cardinal(i) is not None or self._fraction(i) is not None

    def _counted_unit(self, i: int) -> Optional[int]:
        """Where "un'ora", "a good hour" at ``i`` ends: an article that counts a unit is one. Else None."""
        exact = self._exact
        if self._at(i) in ("another", "otra", "otro"):  # with no article
            return i + 2 if self._at(i + 1) in exact.amounts else None
        if self._at(i) not in exact.articles:
            return None
        j = i + 2 if self._at(i + 1) in exact.adjectives else i + 1
        return j + 1 if self._at(j) in exact.amounts else None

    # ── a whole and its part ─────────────────────────────────────────────

    def _tail(self, i: int) -> Optional[_Tail]:
        """The part a conjunction at ``i`` joins ("e mezzo", "and a half", "et quart", "y tres cuartos"), else None."""
        exact = self._exact
        if self._at(i) not in exact.conjunctions:
            return None
        article = self._at(i + 1) in exact.articles
        j = i + 2 if article else i + 1
        word = self._at(j)
        if word in exact.halves or (word == "einhalb" and not article):
            if word != "einhalb" and article != exact.half_takes_article:
                return None
            tail = _Tail(_HALF, j + 1, word, in_figures=False)
        elif j in self._figures:
            values = self._figures[j]
            if article or len(values) != 1 or not 0 < values[0] < 1:
                return None
            tail = _Tail(values[0], j + 1, "", in_figures=True)
        else:
            part = self._cardinal(j) or (self._fraction(j) if word in self._lexicon.parts else None)
            if part is None or not (part[0] in (_QUARTER, _THREE_QUARTERS) or article and part[0] == 1 / 3):
                return None
            tail = _Tail(part[0], part[1], "", in_figures=False)
        return tail

    def _belongs(self, before: int, tail: _Tail, counted: bool) -> Optional[bool]:
        """
        Whether ``tail`` belongs to the noun at ``before``, the token before its conjunction ("taza y media", "2 ore
        e mezza"), or opens the next food ("una cebolla y medio pimiento"); None where both read. ``counted`` says a
        number stands before the noun: then either misreading differs from a faithful translation.
        """
        exact, after = self._exact, self._at(tail.end)
        if self._times_group(1.0, tail.end)[1] != tail.end:
            return False  # "due uova e mezza dozzina": the half counts the group that follows
        unit = self._at(before) in exact.measures and self._at(before) not in _NEVER_HALVED
        ends, spoken = self._ends(tail.end), after in exact.function_words
        article = any(self._at(before - k) in exact.articles for k in (1, 2))
        if after in exact.measures | exact.nouns and tail.word not in ("demi", "demie"):
            return False  # "un uovo e mezza tazza di latte"
        if tail.in_figures and self._lexicon.language == "en":
            return False if counted else None
        if self._lexicon.language in ("de", "nl"):
            return ends or (unit and spoken)
        if unit:
            return True
        if not tail.word:  # a quarter, or a part in figures: "e un quarto di verza" opens the next food
            if ends:
                return True if counted or article else False
            return None if spoken and tail.in_figures and article and not counted else False
        if self._lexicon.language == "fr":
            return True  # "demi" before its noun takes a hyphen, and is rewritten
        if ends or after in exact.prepared:
            return True
        if spoken:
            return None if after == "of" else True
        if counted or not article:
            return False
        # "una cebolla y media morada" is an onion and a half; "una cebolla y medio pimiento" agrees with the next.
        noun = self._at(before)
        agrees = self._lexicon.language == "en" or noun[-1] not in "ao" or noun[-1] == tail.word[-1]
        return None if agrees else False

    def _with_tail(self, value: float, end: int, unit: Optional[int] = None) -> Tuple[float, int]:
        """
        ``value``, a whole number that ends at ``end``, with the part joined to it, straight after it ("two and a
        half", "zwei einhalb") or after what it counts ("due tazze e mezza"). ``unit`` is the token of a unit the
        value already took ("un'ora").
        """
        if not math.isfinite(value) or value < 1 or value != int(value):  # "3/0" is a doubt (``read``), never whole
            return value, end
        if self._at(end) == "einhalb":
            return value + _HALF, end + 1
        if self._at(end) == "ein" and self._at(end + 1) == "halb":
            return value + _HALF, end + 2
        tail = self._tail(end)
        if tail is not None:
            belongs = True if unit is None else self._belongs(unit, tail, counted=True)
            return (value + tail.value, tail.end) if belongs else (value, end)
        for i in (end, end + 1):
            if unit is not None or not self._is_word(i) or self._writes_number(i) \
                    or self._at(i) in self._exact.function_words | self._exact.conjunctions | self._exact.ranges:
                break
            tail = self._tail(i + 1)
            if tail is not None:
                return (value + tail.value, tail.end) if self._belongs(i, tail, counted=True) else (value, end)
        return value, end

    def _with_group_tail(self, value: float, end: int, reading: _Reading) -> Optional[Tuple[float, int]]:
        """
        ``value``, a number of groups that ends at ``end``, with the part of a group joined to it: "docena y media" is
        18, never 12 and a half. None where no part of the group follows; doubtful where it may be the next food's.
        """
        group, tail = self._exact.groups.get(self._at(end - 1)), self._tail(end)
        if group is None or tail is None:
            return None
        after, language = self._at(tail.end), self._lexicon.language
        joined = value + group * tail.value, tail.end
        if self._ends(tail.end) or language in ("en", "fr"):
            return joined
        if language in ("de", "nl") or after in self._exact.measures | self._exact.nouns:
            return None
        reading.doubtful = reading.doubtful or after not in self._exact.function_words
        return joined

    # ── a cut ────────────────────────────────────────────────────────────

    def _cut(self, i: int) -> Optional[Tuple[Value, int]]:
        """
        A cut into two, three or four at ``i``, after "in": ("cut", N), which only another cut matches ("en deux",
        "in half", "halbieren"). Into plain parts or their name ("in vier Teile", "into quarters"); or after a verb
        that cuts, with nothing after the number but a conjunction, an article or how it is cut ("tagliate in due e",
        "coupez en deux les"). "In 4 l", "in 2 delle teglie", "unite la farina in tre" keep their number.
        """
        exact = self._exact
        if self._at(i - 1) not in exact.into:
            return None
        plural = self._lexicon.fractions.get(self._at(i)) if self._at(i) in self._lexicon.plurals | {"halves"} else None
        if plural is not None and round(1 / plural) in (2, 3, 4):
            return ("cut", round(1 / plural)), i + 1
        if i in self._figures:
            values, end = self._figures[i], i + 1
            value = values[0] if len(values) == 1 else 0.0
        else:
            found = self._lexicon.phrase_at(self._tokens, i)
            if found is None:
                return None
            value, end = self._lexicon.cardinals.get(found[0], 0.0), found[1]
        if value not in (2, 3, 4) or self._tail(end) is not None:
            return None
        cut: Value = ("cut", int(value))
        noun = end
        while self._at(noun) in exact.evenly:
            noun += 1
        if self._at(noun) in exact.pieces:
            return cut, noun + 1
        part = self._lexicon.fractions.get(self._at(noun))
        if part is not None:  # "into two halves", "in quattro quarti", never "in tre quarti d'ora"
            return (cut, noun + 1) if math.isclose(part, 1 / value) else None
        if noun != end or not self._cuts_near(i):
            return None
        after = self._at(end)
        if after in exact.cut_ends or (after == "l" and self._at(end + 1) == "'"):
            return cut, end
        return (cut, end) if self._ends(end) and after not in ("-", "/", _FIGURE) and after not in _MARKED else None

    def _cuts_near(self, i: int) -> bool:
        """
        Whether a verb that cuts stands in the clause of token ``i``, between the marks, conjunctions or relative
        words around it: "tagliatela in due", "in zwei teilen", never "tagliate le patate e servitele in due" or
        "corta el pan que sirves en dos".
        """
        ends = self._exact.conjunctions | self._exact.clause_ends
        for step in (-1, 1):
            k = i + step
            while self._at(k) not in ends and (
                    self._is_word(k) or k in self._figures or self._at(k) == "'"):
                if self._exact.cutters.fullmatch(self._at(k)):
                    return True
                k += step
        return False

    def _ordinal(self, i: int, reading: _Reading) -> Optional[Tuple[Value, int]]:
        """
        An ordinal at ``i``: a part before "parte" or "of" ("la terza parte", "a third of"), or after "a" at the end
        of a phrase ("aggiungetene un terzo"); a place, ("ord", N), which only another place matches, after "the"
        and before a noun ("the third layer"). After "a" and before a noun it may be either, and refuses.
        """
        exact = self._exact
        word, following = self._at(i), self._at(i + 1)
        rank = exact.ordinals.get(word)
        if rank is None:
            return None
        if following in exact.part_nouns:
            return 1 / rank, i + 2
        before = self._at(i - 1)
        if following in exact.of_words:
            # "the third of the eggs" may be the third egg
            reading.doubtful = reading.doubtful or before in exact.definite
            return 1 / rank, i + 1
        if before in exact.articles:
            if self._ends(i + 1) or following in exact.function_words:  # "aggiungete un terzo."
                # French and German write the part another way ("un tiers", "ein Drittel"): "un troisième" is one more
                reading.doubtful = reading.doubtful or self._lexicon.language in ("fr", "de")
                return 1 / rank, i + 1
            reading.doubtful = True  # "a third cup", "un terzo bicchiere"
            return ("ord", rank), i + 1
        if word in self._lexicon.fractions and not (before in exact.definite and self._is_word(i + 1)):
            return None  # "quarto", "fourth": the part, as the shared table reads it ("tre etti e un quarto")
        return ("ord", rank), i + 1

    # ── the line ─────────────────────────────────────────────────────────

    def read(self) -> _Reading:
        """Every number the line writes, one value each."""
        reading = _Reading()
        opening = next((i for i in range(len(self._tokens)) if self._is_word(i) or i in self._figures), -1)
        i = 0
        while i < len(self._tokens):
            values, end = self._next(i, reading)
            if i == opening:
                self._open(i, values, end, reading)
            reading.values += values
            i = end
        # "3/0", and a figure too long for a float: neither is a value the other side can be held to.
        unreadable = any(isinstance(v, float) and not math.isfinite(v) for v in reading.values)
        reading.doubtful = reading.doubtful or unreadable
        return reading

    def _open(self, i: int, values: List[Value], end: int, reading: _Reading) -> None:
        """Notes whether the line opens with a lone one: "1 egg", "one egg", or the article of "un uovo"."""
        reading.opens_with_one = values == [1.0] and end == i + 1
        reading.opens_with_article = (
            not values and self._at(i) in self._exact.articles and not self._writes_number(i + 1)
            and not {self._at(i + 1), self._at(i + 2)} & self._exact.vague
        )

    def _next(self, i: int, reading: _Reading) -> Tuple[List[Value], int]:
        """The values written at token ``i``, none where it is a plain word or a mark, and where reading goes on."""
        exact = self._exact
        if len(self._figures.get(i, (0.0,))) != 1:
            return list(self._figures[i]), i + 1
        token = self._at(i)
        if token in _MARKED:
            marked = _MARKED[token]
            reading.doubtful = reading.doubtful or marked is None
            return ([] if marked is None else [marked]), i + 1
        if token in exact.splits:
            return [("cut", exact.splits[token])], i + 1
        cut = self._cut(i) or self._ordinal(i, reading)
        if cut is not None:
            return [cut[0]], cut[1]
        whole = self._whole(i)
        if whole is not None:
            value, end = self._with_group_tail(*whole, reading) or self._with_tail(*whole)
            value, end = self._times_group(value, end)  # "two and a half dozen"
            return [value], self._past_unit(value, end)
        part = self._fraction(i)
        if part is not None:
            part = self._with_group_tail(*part, reading) or part
            return [part[0]], self._past_unit(*part)
        counted = self._counted_unit(i)
        if counted is not None:
            value, end = self._with_tail(1.0, counted, counted - 1)
            return [value], end
        if self._at(i) in exact.articles:
            if self._at(i + 1) in exact.ranges and self._whole(i + 2) is not None:  # "uno o due"
                return [1.0], i + 1
            tail = self._tail(i + 1)
            if tail is not None:  # "uno e mezzo", "un et demi"
                return [1.0 + tail.value], tail.end
            return [], i + 1
        if self._is_word(i) and self._at(i) not in exact.function_words | exact.conjunctions:
            tail = self._tail(i + 1)
            if tail is not None:  # "taza y media", "a cup and a half": the one is not written
                belongs = self._belongs(i, tail, counted=False)
                reading.doubtful = reading.doubtful or belongs is None
                if belongs:
                    return [1.0 + tail.value], tail.end
        return [], i + 1

    def _past_unit(self, value: float, end: int) -> int:
        """``end``, past "an hour" of "half an hour" and "of a litre" of "1/4 of a litre": the unit a part is of."""
        if value >= 1:
            return end
        if self._at(end) == "d" and self._at(end + 1) == "'":
            unit = self._counted_unit(end + 2)
        else:
            unit = self._counted_unit(end + 1 if self._at(end) in ("of", "di", "de", "van") else end)
        return end if unit is None else unit


@lru_cache(maxsize=None)
def _glued_pieces(language: str) -> FrozenSet[str]:
    """The pieces a glued number of ``language`` is made of: its one-word cardinals, large stems and joiners."""
    lang = NUMBER_WORDS[language]
    return frozenset({w for w in lang.cardinals if " " not in w and "-" not in w} | lang.large_stems | lang.joiners)


@lru_cache(maxsize=4096)
def _unread_glued_number(word: str, language: str) -> bool:
    """
    Whether ``word`` is a number glued from ``language``'s pieces, holding a hundred or a thousand stem, that its
    table does not hold ("hundertundfünfzig", "zehntausendzwei"). A word that only holds a stem ("centimètres",
    "milanese", "suficiente") is no number: it must be made of pieces whole.
    """
    lang = NUMBER_WORDS[language]
    if word in _lexicon(language).cardinals or not any(stem in word for stem in lang.large_stems):
        return False
    pieces = _glued_pieces(language)
    made = [True] + [False] * len(word)  # made[k]: word[:k] is made of pieces
    for end in range(1, len(word) + 1):
        made[end] = any(made[start] and word[start:end] in pieces for start in range(end))
    return made[-1]


def _column_texts(column: str, value: Any) -> Sequence[str]:
    """
    A column's texts: a string is one, a list of strings each of its items, and None none (a null column writes no
    values, as "" and [] do). Any other value raises TypeError.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return value
    raise TypeError(f"column {column!r} is neither a string nor a list of strings but a {type(value).__name__}")


class _SideReader:
    """
    The exact reader of one side, under its convention, with its decimal-comma decision made over all its text. A
    translation into a language whose decimal mark is a point must write a point (``wrong_mark``), so a decimal comma
    it writes refuses its column and never decides how the side's groups read: "1,500" is then 1500.
    """

    def __init__(self, texts: Dict[str, Sequence[str]], conv: Convention, *, translation: bool = False) -> None:
        if conv.language is None or conv.language not in NUMBER_WORDS:
            raise ValueError(f"the numbers check reads only a language with number words, not {conv.language!r}")
        self.lexicon = _lexicon(conv.language)
        self._conv = conv
        self._points_only = translation and separators(conv)[0] == "."
        commas = writes_decimal_comma("\n".join(t for column in texts.values() for t in column))
        self._comma_seen = commas and not self._points_only

    def wrong_mark(self, texts: Sequence[str]) -> bool:
        """Whether ``texts``, a translation's column that must write a decimal point, write any comma but a group's."""
        return self._points_only and any(map(writes_non_group_comma, texts))

    def read(self, text: str) -> List[_Reading]:
        """Each line of a folded text."""
        return [
            _Line(line, self._conv, self._comma_seen, self.lexicon).read() for line in _LINE_BREAK.split(text)
        ]

    def unread(self, text: str) -> bool:
        """
        Whether a folded text writes a glued number the table misses: the guard for whatever the table still lacks,
        so a value read on neither side cannot change unseen.
        """
        return any(_unread_glued_number(word, self.lexicon.language) for word in _WORD.findall(text))


def _without_kept_names(
    ours: List[str], theirs: List[str], src: _Lexicon, dst: _Lexicon,
) -> Tuple[List[str], List[str]]:
    """
    ``ours`` and ``theirs``, folded texts of one column, without the names that ``src``, ``ours``' language, spells
    with a number word and ``theirs`` holds as they are ("Pastel de tres leches", "Tres Leches Cake"): the same words
    write the same number, which the other language cannot read. One mention is taken from each side at a time, so
    a name dropped is still counted.
    """
    if src.language == dst.language:
        return ours, theirs
    ours, theirs = list(ours), list(theirs)
    for i, text in enumerate(ours):
        for match in _TWO_WORDS.finditer(text):
            number, named = match.groups()
            if not src.reads(number) or dst.reads(number) or src.reads(named):
                continue
            name = re.compile(rf"\b{number}[ -]{named}\b")
            # A name ends its phrase: "usa tres leches distintas" counts three milks.
            after = re.match(r"\s+([^\W\d_]+)", text[match.end() + len(named):])
            if after and after.group(1) not in src.exact.function_words | src.exact.conjunctions:
                continue
            kept = next((j for j, other in enumerate(theirs) if name.search(other)), None)
            if kept is not None:
                theirs[kept] = name.sub(IDLE, theirs[kept], count=1)
                ours[i] = name.sub(IDLE, ours[i], count=1)
    return ours, theirs


def _without_opening_ones(ours: List[List[_Reading]], theirs: List[List[_Reading]]) -> None:
    """
    Takes the one a line opens with where the same line of the other side opens with an article: "un uovo" and "1
    egg", "one egg" and "un uovo" write the same amount. Only between lines that stand in the same place.
    """
    for our_line, their_line in zip(ours, theirs):
        if not our_line or not their_line:
            continue
        a, b = our_line[0], their_line[0]
        for article, one in ((a, b), (b, a)):
            if article.opens_with_article and one.opens_with_one:
                one.values.remove(1.0)


def _counted(readings: List[List[_Reading]]) -> "Counter[Value]":
    """Every value read, an amount to four places, with how often it is written."""
    values = (v for item in readings for line in item for v in line.values)
    return Counter(v if isinstance(v, tuple) else round(v, 4) for v in values)


def _paired(ours: Any, theirs: Any, our_texts: Sequence[str], their_texts: Sequence[str]) -> Optional[list]:
    """
    The texts of one column to compare, side against side: a list's items one by one, so no value moves between
    them, and a text whole. None where the two cannot be paired: lists of other lengths, or a list against a text
    where each side writes something.
    """
    if isinstance(ours, list) and isinstance(theirs, list):
        return [([a], [b]) for a, b in zip(our_texts, their_texts)] if len(our_texts) == len(their_texts) else None
    if isinstance(ours, list) != isinstance(theirs, list) and all(
        any(text.strip() for text in side) for side in (our_texts, their_texts)
    ):
        return None
    return [(our_texts, their_texts)]


def _differs(
    column: str, our_texts: Sequence[str], their_texts: Sequence[str], our_reader: _SideReader, their: _SideReader,
) -> bool:
    """Whether two texts of ``column`` write other values, or a phrase the check cannot settle."""
    ours, theirs = [_fold(t) for t in our_texts], [_fold(t) for t in their_texts]
    unread = any(map(our_reader.unread, ours)) or any(map(their.unread, theirs))
    ours, theirs = _without_kept_names(ours, theirs, our_reader.lexicon, their.lexicon)
    theirs, ours = _without_kept_names(theirs, ours, their.lexicon, our_reader.lexicon)
    written, translated = [our_reader.read(t) for t in ours], [their.read(t) for t in theirs]
    if column == _INGREDIENT_LINES and len(written) == len(translated):
        _without_opening_ones(written, translated)
    doubtful = any(line.doubtful for item in [*written, *translated] for line in item)
    return unread or doubtful or _counted(written) != _counted(translated)


def read_side(text: Dict[str, Any], conv: Convention) -> List[str]:
    """
    The columns of one side, read alone as ``numbers_refused`` reads them, that hold a phrase the check doubts or a
    number it cannot read ("in mezzo", "un terzo bicchiere", "3/0"): ``numbers_refused`` refuses each of them
    whatever the other side writes. Names only, never text. Raises where ``numbers_refused`` would: TypeError for a
    column of another shape, ValueError for a convention it cannot read under. The worker asks it of an original
    before paying for its translation.
    """
    texts = {k: _column_texts(k, v) for k, v in text.items()}
    reader = _SideReader(texts, conv)
    doubted: List[str] = []
    for column, items in texts.items():
        folded = [_fold(t) for t in items]
        readings = [line for t in folded for line in reader.read(t)]
        if any(map(reader.unread, folded)) or any(line.doubtful for line in readings):
            doubted.append(column)
    return doubted


def numbers_refused(
    original: Dict[str, Any], translation: Dict[str, Any], src: Convention, dst: Convention,
) -> List[str]:
    """
    The source-text columns whose values differ either way between ``original`` (read under ``src``) and
    ``translation`` (read under ``dst``), in the original's order, with those that hold a phrase the check cannot
    settle. A column's values are counted: "2 eggs, 2 yolks" is not the original's "2 uova, 3 tuorli" though every
    value is present on both sides. A list column is compared item by item, so "1 Ei", "2 Eier" is not "2 eggs", "1
    egg"; a text column whole. Each item, and each line of a text, is read alone, so no two join into one number. A
    translation into a language whose decimal mark is a point refuses a column where it writes a decimal comma
    ("1,5 kg"), never a thousands group ("1,500 g"). Columns that differ between the two raise ValueError, as does a
    convention with no language or no number words: the caller hands over the same source-text columns on both sides.
    """
    if set(original) != set(translation):
        raise ValueError(f"the columns differ: {sorted(original)} against {sorted(translation)}")
    ours = {k: _column_texts(k, v) for k, v in original.items()}
    theirs = {k: _column_texts(k, v) for k, v in translation.items()}
    our_reader, their_reader = _SideReader(ours, src), _SideReader(theirs, dst, translation=True)
    refused: List[str] = []
    for column in original:
        pairs = _paired(original[column], translation[column], ours[column], theirs[column])
        if pairs is None or their_reader.wrong_mark(theirs[column]) or any(
            _differs(column, a, b, our_reader, their_reader) for a, b in pairs
        ):
            refused.append(column)
    return refused
