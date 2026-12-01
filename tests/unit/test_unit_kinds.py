"""The one leaf for unit kinds and singular words (Cayenne's measure facts design, slice 2)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from recipeparser.core.fat_tokens import _UNIT_ALIASES
from recipeparser.core.unit_kinds import METRIC_UNITS, VOLUME_WORDS, WEIGHT_WORDS, count_word, kind, singular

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


def test_the_fixture_holds_every_unit_word_by_kind() -> None:
    assert VOLUME_WORDS <= VOLUME
    assert WEIGHT_WORDS <= WEIGHT
    assert METRIC_UNITS <= VOLUME | WEIGHT
    assert not VOLUME & WEIGHT
    for alias, unit in _UNIT_ALIASES.items():
        assert {alias, unit} <= VOLUME or {alias, unit} <= WEIGHT, (alias, unit)


def test_recipeparsers_own_words_are_in_the_fixture_with_a_reason() -> None:
    own = UNIT_KINDS["recipeparser_only"]
    assert set(own) == {"breakfast cupful", "c", "tbl", "gr"}
    assert set(own) <= VOLUME | WEIGHT
    assert all(reason.strip() and "\n" not in reason for reason in own.values())


def test_the_leaf_imports_no_other_recipeparser_module() -> None:
    script = (
        "import sys, recipeparser.core; before = set(sys.modules)\n"
        "import recipeparser.core.unit_kinds\n"
        "print(sorted(m for m in set(sys.modules) - before if m.startswith('recipeparser')))"
    )
    out = subprocess.run([sys.executable, "-c", script], cwd=_REPO, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "['recipeparser.core.unit_kinds']"
