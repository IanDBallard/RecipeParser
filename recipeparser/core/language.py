"""A chunk's language, and the convention its figures are read under (foreign-language recipes D1, D3).

Detection runs on each chunk's source text before EXTRACT, so an archive (one chunk per recipe) is
detected recipe by recipe and a book chunk holding several recipes takes one language. A language the
source states wins over detection. After EXTRACT each recipe's own words are read once more
(``recipe_language``): they settle a chunk nobody could, and correct a page whose stated language is
its frame's. When the detector cannot decide, the language is ``und``: never a
guess. An ``und`` chunk's figures are read under the job's base language, with no region.

The detector is py3langid (the builder's choice, D3): local, deterministic, no model call. Its language
codes are ISO 639-1.
"""
from __future__ import annotations

import re
import threading
from typing import FrozenSet, Literal, NamedTuple, Optional, Tuple

from babel import Locale, localedata
from py3langid.langid import MODEL_FILE, LanguageIdentifier

from recipeparser.core.convention import UNKNOWN, Convention
from recipeparser.core.models import Chunk
from recipeparser.core.recipe_words import language_by_words, words_of
from recipeparser.core.stated_sizes import states_size_of

#: The language of a text the detector cannot decide (BCP 47's "undetermined").
UNDETERMINED = "und"

# Below either bound the detector's answer is a guess: "2 eggs" comes back Hungarian at 0.15, and
# a short English instruction ("Mix the flour and sugar together") English at only 0.73.
_MIN_PROBABILITY = 0.90
_MIN_LETTERS = 20
# What a recipe's own words must reach to stand against the language its page states or its chunk was read as.
_SURE_PROBABILITY = 0.99
_SURE_LETTERS = 60

# The country each measuring system names (D1). EU and Imperial name no one country.
_UOM_REGIONS = {"US": "US", "UK": "GB", "AU": "AU"}

# CLDR's territory names hold the 249 ISO 3166-1 countries and more: groups (EU, UN, EZ), the exceptional
# reservations (AC, CP, DG, EA, IC, TA), a pseudo-region (XA, XB), "unknown" (ZZ, QO), and two places ISO assigns
# no code (Kosovo XK, Sark CQ). A region the cook is shown must be a country, so those are left out.
_NOT_ISO_3166_1 = frozenset({"AC", "CP", "CQ", "DG", "EA", "EU", "EZ", "IC", "QO", "TA", "UN", "XA", "XB", "XK", "ZZ"})

#: The ISO 3166-1 alpha-2 codes (country regions), from CLDR's own territory list rather than a list kept here.
ISO_REGIONS: FrozenSet[str] = frozenset(
    code for code in Locale("en").territories if len(code) == 2 and code.isalpha() and code not in _NOT_ISO_3166_1
)

# A tag's "UK" is the one widely written region ISO 3166-1 reserves rather than assigns; its country is GB.
_REGION_ALIASES = {"UK": "GB"}

_TWO_LETTERS = re.compile(r"[a-z]{2}")
_SCRIPT = re.compile(r"[a-z]{4}")

_lock = threading.Lock()
_identifier: Optional[LanguageIdentifier] = None


class ChunkLanguage(NamedTuple):
    """A chunk's language (ISO 639-1, or ``und``) and the region its source states with it."""

    language: str
    region: Optional[str]


def _detector() -> LanguageIdentifier:
    """The detector, loaded once (the model is some 4 MB) for every worker thread."""
    global _identifier
    with _lock:
        if _identifier is None:
            _identifier = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
        return _identifier


def is_readable_language(code: str) -> bool:
    """Whether ``code`` is a two-letter (ISO 639-1) language CLDR knows, so its figures can be read (core.convention).

    py3langid also answers codes that are not ISO 639-1 (``zxx``, ``yue``, ``gom`` …) and one CLDR lacks
    (``tl``); a page may state any two letters (``zz``). None of those has a convention to read under.
    """
    return bool(_TWO_LETTERS.fullmatch(code)) and localedata.exists(code)


def detect_language(text: str, *, sure: bool = False) -> str:
    """The ISO 639-1 language of ``text``, or ``und`` when it is too short, the detector is unsure, or its
    answer is not a language ``is_readable_language`` accepts. ``sure`` asks for more text and near certainty.

    The answer is filtered after classifying rather than the identifier restricted with ``set_languages``:
    restricting renormalises the probability over the remaining classes, so a text in an excluded language
    could pass the threshold as its nearest readable neighbour.
    """
    if sum(ch.isalpha() for ch in text) < (_SURE_LETTERS if sure else _MIN_LETTERS):
        return UNDETERMINED
    code, probability = _detector().classify(text)
    if float(probability) < (_SURE_PROBABILITY if sure else _MIN_PROBABILITY) or not is_readable_language(str(code)):
        return UNDETERMINED
    return str(code)


def _iso_region(subtag: str) -> Optional[str]:
    """The country a two-letter region subtag names (``uk`` gives ``GB``); None for a non-ISO code (``xx``)."""
    code = _REGION_ALIASES.get(subtag.upper(), subtag.upper())
    return code if code in ISO_REGIONS else None


def parse_language_tag(tag: object) -> Tuple[Optional[str], Optional[str]]:
    """The ISO 639-1 language and ISO 3166-1 region a BCP 47 tag states: ``de-CH`` gives ``("de", "CH")``.

    The region is the subtag after the language, or after a script subtag (``zh-Hant-TW``), when it is an
    ISO 3166-1 country (``en-UK`` gives ``GB``); a numeric region (``es-419``), an unassigned code
    (``en-XX``, ``en-EU``) and an extension (``en-u-ca-gregory``) name no country, so they give none.
    A tag whose language is not one ``is_readable_language`` accepts (``gsw``, ``x-klingon``,
    ``zz``), or anything that is not a string, states nothing: detection decides.
    """
    if not isinstance(tag, str):
        return None, None
    parts = tag.strip().replace("_", "-").lower().split("-")
    if not is_readable_language(parts[0]):
        return None, None
    rest = parts[1:]
    if rest and _SCRIPT.fullmatch(rest[0]):
        rest = rest[1:]
    region = _iso_region(rest[0]) if rest and _TWO_LETTERS.fullmatch(rest[0]) else None
    return parts[0], region


def chunk_language(chunk: Chunk) -> ChunkLanguage:
    """The language the chunk's source states, with its region; else the one detected on its text, with none.

    A stated language with no convention to read under (``is_readable_language``) states nothing.
    """
    if chunk.stated_language and is_readable_language(chunk.stated_language):
        return ChunkLanguage(chunk.stated_language, chunk.stated_region)
    return ChunkLanguage(detect_language(chunk.text), None)


def recipe_language(said: ChunkLanguage, chunk: Chunk, recipe_text: str, base_language: str) -> ChunkLanguage:
    """
    One recipe's language, from its chunk's (``said``) and its own words as EXTRACT copied them.

    - Words that are near certainly another language win over a detected language, and over a stated one that says
      only what the page's frame is in: the base language, which every page is asked for in, or English, which a
      template states by default. Any other stated language stands. The region goes with the language it was of.
    - An ``und`` chunk takes what the recipe's words decide, page furniture and labels left out; where they are too
      few for the detector, the recipe words themselves (``language_by_words``).
    """
    own = detect_language(recipe_text, sure=True)
    stated = chunk.stated_language is not None and is_readable_language(chunk.stated_language)
    if own not in (UNDETERMINED, said.language) and (not stated or said.language in ("en", base_language)):
        return ChunkLanguage(own, None)
    if said.language != UNDETERMINED:
        return said
    own = detect_language(recipe_text)
    return ChunkLanguage(own if own != UNDETERMINED else language_by_words(recipe_text) or UNDETERMINED, None)


#: Fewer different words of four letters or more than this say too little about a copy.
_MIN_COPIED_WORDS = 8


def is_translated(source_text: str, copied_text: str) -> bool:
    """
    Whether ``copied_text``, which should be ``source_text``'s own words, is a translation of them: under half of its
    words of four letters or more stand in the source, and it is in another language than the source. A copy that
    only rephrases stays in the source's language, and one recipe of a bilingual page has its words in the source.
    """
    words = {w for w in words_of(copied_text) if len(w) >= 4}
    if len(words) < _MIN_COPIED_WORDS or 2 * len(words & words_of(source_text)) >= len(words):
        return False
    copied = detect_language(copied_text)
    return copied != UNDETERMINED and copied != detect_language(source_text)


def reading_convention(said: ChunkLanguage, base_language: str) -> Convention:
    """The convention a chunk's figures are read under: its language and region; ``und`` reads as the base."""
    if said.language == UNDETERMINED:
        return Convention(base_language, None)
    return Convention(said.language, said.region)


def checking_convention(said: ChunkLanguage, base_language: str) -> Convention:
    """
    The convention extract's number check reads a chunk under: ``reading_convention``, except that ``und`` is
    UNKNOWN, so the check takes both readings of a three-digit group (D3). A reader that must settle one amount
    uses ``reading_convention``.
    """
    if said.language == UNDETERMINED:
        return UNKNOWN
    return reading_convention(said, base_language)


def chunk_convention(chunk: Chunk, base_language: str) -> Convention:
    """The convention ``chunk``'s figures are read under (``chunk_language``, then ``reading_convention``)."""
    return reading_convention(chunk_language(chunk), base_language)


def region_from_uom(system: Optional[str]) -> Optional[str]:
    """The country a measuring system names: US, UK (as GB) and AU; EU, Imperial and none name none (D1)."""
    return _UOM_REGIONS.get(system) if system else None


#: The languages of the countries that cook by EU measures, where the source names none (foreign_system).
_EU_LANGUAGES = frozenset({"fr", "de", "it", "es", "nl"})
_REGION_SYSTEMS = {region: system for system, region in _UOM_REGIONS.items()}


def foreign_system(original_language: Optional[str], region: Optional[str]) -> Optional[str]:
    """
    The measuring system of a recipe first written in French, German, Italian, Spanish or Dutch: its country's, else
    EU, whose cup is the metric 250 ml. None for any other language. Without it Cayenne sizes the recipe's cups as US.
    """
    if original_language not in _EU_LANGUAGES:
        return None
    return _REGION_SYSTEMS.get(region or "", "EU")


# Beside a stated size (core.stated_sizes), evidence that names a system whatever the recipe's language: the measures
# by name ("US cups", "Australian standard measures", "cups (US)"), or the source's host.
_SYSTEM_NAME = r"(?:u\.?s\.?a?|american|australian|british|uk|imperial|metric)"
_MEASURE_NAME = r"(?:cups?|measures?|measurements?|spoons?|tablespoons?|teaspoons?|pints?)"
_NAMES_A_SYSTEM = re.compile(
    rf"\b{_SYSTEM_NAME}(?:[- ][a-z]+){{0,2}}[- ]{_MEASURE_NAME}\b"
    rf"|\b{_MEASURE_NAME} \({_SYSTEM_NAME}\)|[a-z]\.[a-z]{{2}}",
    re.IGNORECASE)


def settled_system(
    detected: Optional[str], evidence: Optional[str], original_language: Optional[str], region: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """
    A recipe's ``source_uom_system_detected`` and its evidence, once the language it was first written in is known.
    For a recipe ``foreign_system`` places, REFINE's detection stands only on evidence that names a system
    (a stated size, or ``_NAMES_A_SYSTEM``). An ingredient's name does not: "Zucchini" is
    German and "aubergine" Dutch, and in a
    translation the words are the translator's ("all-purpose flour"). Else the system is ``foreign_system``'s, with
    no evidence to quote. Any other recipe keeps what was detected.
    """
    implied = foreign_system(original_language, region)
    if implied is None:
        return detected, evidence
    said = evidence or ""
    if detected is not None and (states_size_of(detected, said.lower()) or _NAMES_A_SYSTEM.search(said)):
        return detected, evidence
    return implied, None


def source_region(
    stated_region: Optional[str], uom_system: Optional[str]
) -> Tuple[Optional[str], Optional[Literal["stated", "measures"]]]:
    """``source_region`` and ``source_region_from`` (D1) as a pair: the region the source states, else the one its
    measuring system names, with which it was; ``(None, None)`` when neither names one."""
    if stated_region:
        return stated_region, "stated"
    implied = region_from_uom(uom_system)
    return (implied, "measures") if implied else (None, None)


def restored_region(
    region: Optional[str], origin: Optional[str]
) -> Tuple[Optional[str], Optional[Literal["stated", "measures"]]]:
    """An archive's ``source_region`` and ``source_region_from``, as a restore that keeps the archive's language
    writes them (D12). A region that is not an ISO 3166-1 country is dropped, and so is an origin without a region.
    A region with no origin is one the cook set, and stays so. An origin that is neither ``stated`` nor ``measures``
    drops both: the archive does not say where its region came from, so it is not taken for one the cook set."""
    kept = region if region in ISO_REGIONS else None
    if kept is None:
        return None, None
    if origin is None:
        return kept, None
    if origin not in ("stated", "measures"):
        return None, None
    return kept, "stated" if origin == "stated" else "measures"
