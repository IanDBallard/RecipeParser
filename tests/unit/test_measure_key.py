"""The word a count is keyed by, and the archive reader's read of a can (Cayenne's measure facts design)."""

from __future__ import annotations

import pytest

from recipeparser.core import measure_facts
from recipeparser.core.measure_facts import key_singular
from recipeparser.core.unit_kinds import singular
from recipeparser.models import StructuredIngredient

# ---------------------------------------------------------------------------
# key_singular
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("many", "one"),
    [
        ("halves", "half"),
        ("loaves", "loaf"),
        ("radishes", "radish"),
        ("boxes", "box"),
        ("dashes", "dash"),
        ("peaches", "peach"),
        ("sandwiches", "sandwich"),
        ("glasses", "glass"),
        ("leaves", "leaf"),
        ("bunches", "bunch"),
        ("berries", "berry"),
        ("potatoes", "potato"),
        ("cloves", "clove"),
        ("pies", "pie"),
        ("ties", "tie"),
        ("slices", "slice"),
        ("Boxes.", "box"),
        ("Halves.", "half"),
    ],
)
def test_a_plural_and_its_singular_are_one_word(many: str, one: str) -> None:
    assert key_singular(many) == key_singular(one) == one


@pytest.mark.parametrize("word", ["", ".", "egg", "eggs", "cookies", "couscous", "Oz.", "oes", "olives", "cherries"])
def test_any_other_word_is_singulars(word: str) -> None:
    assert key_singular(word) == singular(word)


def test_live_parsings_singular_is_not_moved() -> None:
    assert [singular(w) for w in ("halves", "loaves", "boxes", "glass")] == ["halve", "loave", "boxe", "glas"]


def test_the_can_reads_its_bracketed_size_each() -> None:
    line = StructuredIngredient(
        id="i", kind="ingredient", name="n", fallback_string="1 can (14.5 oz) tomatoes", amount=1, unit="can"
    )
    reader, reread = measure_facts.read_archive_line(line.model_dump())
    assert [reader[n] for n in measure_facts._ALSO] == [14.5, "oz", "each"] and reread is False
