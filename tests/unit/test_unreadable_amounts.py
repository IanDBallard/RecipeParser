"""An amount the source writes as a symbol that is no number: a fraction font's, in a PDF (#354, #355)."""
import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.unreadable_amounts import UnreadableAmounts

_EN = Convention("en", None)
_PAGE = (
    "Stuffed Pastries\n¥ c. all-purpose flour\nø tsp. salt\n1 tsp. sugar\n1¥ c. milk\n¥ medium onion\n"
    "¥–1 c. water\n∏ tsp.\ncayenne pepper (optional)\n"
)


def _unread(line, source=_PAGE):
    return UnreadableAmounts(source, _EN).in_line(line)


@pytest.mark.parametrize("line, token", [
    ("1/2 c. all-purpose flour", "1/2"),
    ("1/4 tsp. salt", "1/4"),
    ("1 1/2 c. milk", "1 1/2"),
    ("1/2 medium onion", "1/2"),                        # no unit: the symbol is known from "¥ c."
    ("1/2–1 c. water", "1/2"),
    ("1/8 tsp. cayenne pepper (optional)", "1/8"),      # the source's line breaks after the unit
    ("1 c. milk", "1"),                                 # the half was lost
])
def test_an_amount_the_source_writes_as_a_symbol_is_unread(line, token):
    assert _unread(line) == [token]


def test_a_symbol_the_model_copied_is_unread():
    assert _unread("¥ c. all-purpose flour") == ["¥"]


@pytest.mark.parametrize("line", ["1 tsp. sugar", "1/2 c. cream", "salt to taste"])
def test_an_amount_the_source_writes_in_figures_or_not_at_all_is_not(line):
    assert _unread(line) == []


def test_an_amount_written_in_figures_beside_a_like_line_is_not():
    assert _unread("1 tsp. salt", "ø tsp. salt\nDough\n1 tsp. salt\n") == []


@pytest.mark.parametrize("source", [
    "½ cup sugar",                     # a fraction any reader knows
    "• cup sugar", "☐ cup sugar",      # a bullet, a box to tick
    "une cuillère à cup sugar",        # a word of one letter
    "Jell-O ® cup sugar", "180° cup sugar",
    "Rødgrød cup sugar",               # a letter in a word
    "The set costs ¥ 500 and a cup sugar",
])
def test_an_ordinary_character_is_no_unreadable_amount(source):
    assert _unread("1/3 cup sugar", source) == []
