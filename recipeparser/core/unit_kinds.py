"""
recipeparser/core/unit_kinds.py — what a unit word measures, and a word's singular.

A leaf: REFINE, the count tokens and the measure facts read it, and it imports no other module of
recipeparser. ``tests/fixtures/unit_kinds.json`` holds every unit word here and in
``fat_tokens._UNIT_ALIASES`` by kind. Pure: no I/O.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, Optional

#: What an AI conversion may be written in (D3): grams and millilitres have one size everywhere.
METRIC_UNITS = frozenset({"g", "gram", "grams", "ml", "millilitre", "millilitres", "milliliter", "milliliters"})

# Which kind each unit word measures. The words are Cayenne's registry spellings (units.ts ids and
# aliases); a unit not listed ("pinch", "st", "limes") has no kind, so it is a count.
VOLUME_WORDS = frozenset({
    "tsps", "tbsps", "floz", "fl. oz", "fl.oz", "pts", "qts", "gals", "mls",
    "centiliter", "centiliters", "centilitre", "centilitres", "deciliter", "deciliters", "decilitre",
    "decilitres", "fluid drachm", "fluid drachms", "fl drams", "fl dr", "fl. dr", "dessertspoonful",
    "dessertspoonfuls", "dessert spoon", "dessert spoons", "dssp", "dstspn", "teacupfuls", "tea cup",
    "tea cups", "breakfast cupful", "breakfastcup", "breakfastcupful", "breakfastcupfuls",
    "tsp", "teaspoon", "teaspoons", "tbsp", "tablespoon", "tablespoons", "tbs", "cup", "cups",
    # Cookbook shorthand ("2 Tb butter", "1 c sugar"); a bare t is not here: folded, it is either spoon.
    "tb", "c",
    "fl oz", "fluid ounce", "fluid ounces", "pint", "pints", "pt", "quart", "quarts", "qt",
    "gallon", "gallons", "gal", "ml", "millilitre", "millilitres", "milliliter", "milliliters",
    "cl", "dl", "l", "litre", "litres", "liter", "liters", "gill", "gills", "teacup", "teacups",
    "teacupful", "breakfast cup", "breakfast cups", "dessertspoon", "dessertspoons", "dsp",
    "fl dram", "fluid dram", "fluid drams",
})
WEIGHT_WORDS = frozenset({
    "gm", "gms", "kilo", "kilos", "kgs", "ozs", "dr",
    "g", "gram", "grams", "kg", "kilogram", "kilograms", "oz", "ounce", "ounces", "lb", "lbs",
    "pound", "pounds", "stone", "stones", "dram", "drams", "drachm", "drachms",
})

#: A size in the unit slot ("2 large onions"): the line counts the food itself.
SIZE_WORDS = frozenset({"large", "medium", "small", "extra-large", "extra large", "jumbo", "whole", "big"})

#: The plurals ``singular``'s rules get wrong.
IRREGULAR_PLURALS = {"leaves": "leaf", "bunches": "bunch"}


def kind(unit: Optional[str]) -> Optional[Literal["volume", "weight"]]:
    """What a unit measures; None is a counted line."""
    word = re.sub(r"\.$", "", re.sub(r"\s+", " ", (unit or "").strip().lower()))
    if word in VOLUME_WORDS:
        return "volume"
    if word in WEIGHT_WORDS:
        return "weight"
    return None


def singular(word: str) -> str:
    """One word in lower case and the singular, as near as it needs to be to match its plural."""
    w = word.lower().rstrip(".")
    if w in IRREGULAR_PLURALS:
        return IRREGULAR_PLURALS[w]
    if w.endswith("ies"):
        return w[:-3] + "y"
    if w.endswith("oes"):
        return w[:-2]
    return w[:-1] if w.endswith("s") else w


def _last_singular(text: str) -> str:
    """``text`` in lower case, single-spaced, NFC, with its last word singular."""
    *head, last = unicodedata.normalize("NFC", text.lower()).split() or [""]
    return " ".join([*head, singular(last)])


def count_word(unit: Optional[str], food: str) -> str:
    """
    What a counted line counts, when not the food itself: its unit, singular and lower case. Empty for
    no unit, a size word, or a unit that is the whole of ``food`` ("3 bananas"). A unit that is only
    one word of the name is kept: a clove of "garlic cloves" is not a bare count.
    """
    word = _last_singular(unit or "")
    return "" if word in SIZE_WORDS or word == _last_singular(food) else word
