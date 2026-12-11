"""The shared Decisions helper: question building, reading answers, and where the client lives."""
from __future__ import annotations

import pathlib

import pytest

from recipeparser.decisions import DecisionsAPIError, DecisionsClient, choice_questions, read_choices

CRITERIA = {"a": "Option a", "b": "Option b"}


def test_choice_questions_are_keyed_by_position():
    qs = choice_questions(["first?", "second?"], CRITERIA)
    assert list(qs) == ["q0", "q1"]
    assert qs["q1"] == {"type": "choice", "instructions": "second?", "criteria": CRITERIA}


def test_read_choices_returns_choice_and_confidence_in_order():
    reply = {"answers": {"q0": {"choice": "Dinner", "confidence": 0.91}, "q1": {"choice": "none", "confidence": 1}}}
    assert read_choices(reply, 2) == [("Dinner", 0.91), ("none", 1.0)]
    assert read_choices({"answers": {"q0": {"choice": "Dinner", "confidence": 0.91}}}, 1) == [("Dinner", 0.91)]


@pytest.mark.parametrize("reply", [
    {},
    {"answers": []},
    {"answers": {}},
    {"answers": {"q0": {"choice": "Dinner"}}},
    {"answers": {"q0": {"confidence": 0.9}}},
    {"answers": {"q0": {"choice": "Dinner", "confidence": 0.9}}},  # q1 missing
])
def test_read_choices_raises_on_a_missing_answer(reply):
    with pytest.raises(DecisionsAPIError) as info:
        read_choices(reply, 2)
    assert info.value.code == 0


def test_the_client_class_is_defined_once_and_still_importable_from_shopping_aisles():
    from recipeparser import shopping_aisles

    assert shopping_aisles.DecisionsClient is DecisionsClient
    assert shopping_aisles.DecisionsAPIError is DecisionsAPIError
    root = pathlib.Path(__file__).resolve().parents[2] / "recipeparser"
    definers = [p.name for p in root.rglob("*.py") if "class DecisionsClient" in p.read_text(encoding="utf-8")]
    assert definers == ["decisions.py"]
