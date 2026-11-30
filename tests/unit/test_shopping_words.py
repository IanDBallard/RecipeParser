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


# From the branch's review: letters beyond a-z, and apostrophes.


@pytest.mark.parametrize("food, text", [
    ("oeuf", "2 \u0153ufs"), ("\u0153uf", "2 oeufs"), ("smor", "50 g sm\u00f8r"), ("weissbrot", "1 Wei\u00dfbrot"),
    ("\u0441\u043e\u043b\u044c", "1 \u0447. \u043b. \u0441\u043e\u043b\u044c"), ("\u76d0", "\u76d0 5\u514b"),
    ("goat's cheese", "100g goats' cheese"), ("goat\u2019s cheese", "100g goat's cheese"),
])
def test_letters_beyond_a_to_z_share_a_word(food, text):
    assert shares_a_word(food, text) is True


@pytest.mark.parametrize("food, text", [
    ("baker's yeast", "Frank's hot sauce"), ("goat\u2019s cheese", "2 tsp baker\u2019s yeast"),
    ("\u0441\u043e\u043b\u044c", "\u0441\u0430\u0445\u0430\u0440 5 \u0433"),
])
def test_letters_beyond_a_to_z_share_no_word(food, text):
    assert shares_a_word(food, text) is False


def test_foods_in_another_script_are_compared_not_assumed_the_same():
    assert not same_food("\u0441\u043e\u043b\u044c", "\u043c\u0443\u043a\u0430")
    assert same_food("\u0421\u043e\u043b\u044c", "\u0441\u043e\u043b\u044c")


def test_two_answers_without_a_word_are_not_the_same_food():
    assert not same_food("12", "%")
