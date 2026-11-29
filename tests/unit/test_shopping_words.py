"""The word rules behind a doubtful food (Cayenne batch 94, F-911)."""
from __future__ import annotations

import pytest

from recipeparser.shopping_words import own_words, same_food, shares_a_word


@pytest.mark.parametrize("food, text", [
    ("clove", "20 to 30 cloves"),
    ("bay leaf", "2 fresh (or dried) bay leaves"),
    ("tomato", "4 plum tomatoes, halved"),
    ("olive", "12 olives"),
    ("cherry", "200 g cherries"),
    ("minced beef", "1 lb / 500g beef mince / ground beef"),
    ("cornflour", "2 tsp corn flour"),
    ("corn flour", "2 tsp cornflour"),
    ("ragu bolognese", "warm ragù bolognese"),
    ("creme fraiche", "200ml crème fraîche"),
    ("lasagna sheet", "dry lasagna noodles"),
])
def test_a_shared_word(food, text):
    assert shares_a_word(food, text) is True


@pytest.mark.parametrize("food, text", [
    ("allspice", "20 to 30 cloves"),
    ("orange", "6 clementines, halved"),
    ("other", "1 scant cup mayonnaise"),
    ("chicken broth", "5 cups (1/4 liter) beef stock"),
    ("egg", "1 eggplant"),
    ("flat-leaf parsley", "Sour cream, yoghurt, grated cheese, coriander./cilantro"),
    ("ground allspice", "1/2 tsp ground mace"),
    ("parmesan", "3 ounces Parmigiano-Reggiano cheese"),
])
def test_no_shared_word(food, text):
    assert shares_a_word(food, text) is False


def test_any_of_the_texts_will_do():
    assert shares_a_word("butter", "knob of the best", "unsalted butter") is True


@pytest.mark.parametrize("name, own", [
    ("clementines, halved through the equator then deseeded", "clementines"),
    ("star anise (or 1/8 teaspoon star anise powder)", "star anise"),
    ("Sour cream, yoghurt, grated cheese", "sour cream"),
    ("(optional) salt", "(optional) salt"),
    ("  ", ""),
])
def test_own_words(name, own):
    assert own_words(name) == own


def test_same_food_folds_plurals_and_case():
    assert same_food("Cloves", "clove")
    assert same_food("bay leaves", "bay leaf")
    assert same_food("crème fraîche", "creme fraiche")
    assert not same_food("clove", "allspice")
    assert not same_food("chicken broth", "chicken")
