"""The one leaf for unit kinds and singular words (Cayenne's measure facts design, slice 2)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from recipeparser.core.fat_tokens import _UNIT_ALIASES
from recipeparser.core.unit_kinds import VOLUME_WORDS, WEIGHT_WORDS, count_word, kind, singular

_REPO = Path(__file__).resolve().parents[2]
UNIT_KINDS = json.loads((_REPO / "tests" / "fixtures" / "unit_kinds.json").read_text(encoding="utf-8"))
VOLUME, WEIGHT = set(UNIT_KINDS["volume"]), set(UNIT_KINDS["weight"])


@pytest.mark.parametrize(
    ("word", "one"),
    [
        ("leaves", "leaf"),
        ("Leaves.", "leaf"),
        ("leaf", "leaf"),
        ("bunches", "bunch"),
        ("bunch", "bunch"),
        ("potatoes", "potato"),
        ("cherries", "cherry"),
        ("bananas", "banana"),
        ("cloves", "clove"),
        # The words of test_count_tokens.py that end in s or a full stop, as _singular answered them
        # before the move.
        ("eggs", "egg"),
        ("cups", "cup"),
        ("oz.", "oz"),
        ("tomatoes", "tomato"),
        ("slices", "slice"),
        ("pieces", "piece"),
        ("wedges", "wedge"),
        ("bars", "bar"),
        ("tablespoons", "tablespoon"),
        ("brownies", "browny"),
        ("halves", "halve"),
        ("loaves", "loave"),
    ],
)
def test_singular(word: str, one: str) -> None:
    assert singular(word) == one


@pytest.mark.parametrize(
    ("unit", "food", "word"),
    [
        (None, "onions", ""),
        ("", "onions", ""),
        ("  ", "onions", ""),
        ("large", "onions", ""),
        ("Extra-Large", "eggs", ""),
        ("bananas", "bananas", ""),
        ("Banana", "bananas", ""),
        ("bay leaves", "bay leaf", ""),
        ("cloves", "garlic", "clove"),
        ("cloves", "garlic cloves", "clove"),
        ("Cloves.", "garlic", "clove"),
        ("bananas", "bananas ripe", "banana"),
        ("leaves", "basil", "leaf"),
        ("bunches", "parsley", "bunch"),
        ("bay  leaves", "bay", "bay leaf"),
    ],
)
def test_count_word(unit: str | None, food: str, word: str) -> None:
    assert count_word(unit, food) == word


@pytest.mark.parametrize(
    ("unit", "measures"),
    [
        ("cup", "volume"),
        ("Tbsp.", "volume"),
        ("fl.  oz.", "volume"),
        # The cookbook spellings of tablespoon and cup: 2,755 stored lines wrote "2 Tb butter".
        ("Tb", "volume"),
        ("TB", "volume"),
        ("tb.", "volume"),
        ("Tb.", "volume"),
        ("C", "volume"),
        ("c.", "volume"),
        # A bare t is a teaspoon only while its case is kept; folded, it could be either spoon.
        ("t", None),
        ("T", None),
        ("g", "weight"),
        ("Pounds", "weight"),
        ("clove", None),
        ("st", None),
        ("", None),
        (None, None),
    ],
)
def test_kind(unit: str | None, measures: str | None) -> None:
    assert kind(unit) == measures


def test_no_list_says_what_an_ai_conversion_may_be_written_in() -> None:
    """METRIC_UNITS served only REFINE's check of the old pair's AI conversion (measure facts step 5)."""
    with pytest.raises(ImportError):
        from recipeparser.core.unit_kinds import METRIC_UNITS  # noqa: F401


def test_the_fixture_holds_every_unit_word_by_kind() -> None:
    assert VOLUME_WORDS <= VOLUME
    assert WEIGHT_WORDS <= WEIGHT
    assert not VOLUME & WEIGHT
    for alias, unit in _UNIT_ALIASES.items():
        assert {alias, unit} <= VOLUME or {alias, unit} <= WEIGHT, (alias, unit)


@pytest.mark.parametrize("unit", ["Tb", "TB", "tb.", "tbl", "Tbsp."])
def test_tb_is_a_tablespoon_when_a_mention_is_matched_to_its_line(unit: str) -> None:
    assert _UNIT_ALIASES.get(unit.lower().rstrip("."), unit.lower().rstrip(".")) == "tbsp"


@pytest.mark.parametrize("unit", ["c", "C", "c."])
def test_c_is_a_cup_when_a_mention_is_matched_to_its_line(unit: str) -> None:
    assert _UNIT_ALIASES.get(unit.lower().rstrip(".")) == "cup"


def test_every_word_the_fixture_lists_is_one_cayenne_knows() -> None:
    """Cayenne's units.ts is to know tbl (tablespoon), gr (gram) and breakfast cupful; none is RecipeParser's alone."""
    assert UNIT_KINDS["recipeparser_only"] == {}
    assert {"tbl", "breakfast cupful"} <= VOLUME
    assert "gr" in WEIGHT


def test_the_leaf_imports_no_other_recipeparser_module() -> None:
    script = (
        "import sys, recipeparser.core; before = set(sys.modules)\n"
        "import recipeparser.core.unit_kinds\n"
        "print(sorted(m for m in set(sys.modules) - before if m.startswith('recipeparser')))"
    )
    out = subprocess.run([sys.executable, "-c", script], cwd=_REPO, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "['recipeparser.core.unit_kinds']"
