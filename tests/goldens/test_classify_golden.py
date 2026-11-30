"""The classify golden set (shopping design, *Testing*): naming consistency
with known_foods, the *Evidence* cases, and count estimates within a tolerance.

Recorded replies replay from tests/goldens/gemini/shopping-classify/. The
owner approved the paid recording 2026-10-02, re-record after any prompt
change with:  pytest tests/goldens/test_classify_golden.py --record-gemini
(a real GOOGLE_API_KEY in the shell; the suite's default dummy key refuses).

Tolerances, not equalities, for counts: the model estimates; the device sums
and rounds. A naming assertion is exact — naming drift is the defect D4 moved
classification to Generate to avoid.
"""
from __future__ import annotations

import pytest

from recipeparser.shopping import AISLES, ClassifyIngredient, classify_ingredients
from tests.goldens.golden_client import MissingRecordingError

FIXTURE = "shopping-classify"


def ing(key: str, text: str, name: str, amount=None, unit=None) -> ClassifyIngredient:
    return ClassifyIngredient(key=key, text=text, name=name, amount=amount, unit=unit)


def by_key(items):
    return {i.key: i for i in items}


def test_garlic_two_writings_one_food(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "4 garlic cloves", "garlic cloves", 4.0),
        ing("b", "2 cloves garlic, minced", "garlic", 2.0),
    ], []))
    assert items["a"].food == items["b"].food
    assert "garlic" in items["a"].food
    assert items["a"].count_unit == "head" and 0.2 <= items["a"].count <= 0.7
    assert items["b"].count_unit == "head" and 0.1 <= items["b"].count <= 0.5


def test_onion_whole_and_chopped_one_food(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 onion, sliced", "onion", 1.0),
        ing("b", "1 cup chopped onion", "onion", 1.0, "cup"),
    ], []))
    assert items["a"].food == "onion"
    assert items["b"].food == "onion"
    assert items["a"].count is not None and 0.5 <= items["a"].count <= 2.0
    assert items["b"].count is not None and 0.25 <= items["b"].count <= 2.0
    assert items["a"].count_unit == items["b"].count_unit


def test_butter_is_bought_by_weight(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 cup butter", "butter", 1.0, "cup"),
        ing("b", "3 tbsp butter", "butter", 3.0, "tbsp"),
    ], []))
    assert items["a"].food == "butter" == items["b"].food
    assert items["a"].count is None and items["b"].count is None


def test_salt_to_taste_is_pantry(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "salt to taste", "salt"),
    ], []))
    assert items["a"].food == "salt"
    assert items["a"].pantry is True
    assert items["a"].aisle == "spices"


def test_eggs_singular_and_counted(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "2 eggs", "eggs", 2.0),
        ing("b", "1 egg, beaten", "egg", 1.0),
        ing("c", "2 free-range eggs", "free-range eggs", 2.0),
    ], []))
    assert items["a"].food == "egg" == items["b"].food == items["c"].food
    assert items["a"].count is not None and 1.5 <= items["a"].count <= 2.5
    assert items["b"].count is not None and 0.5 <= items["b"].count <= 1.5


def test_a_synonym_is_the_known_food_or_the_lines_own_word(golden_client):
    """Batch 94 (the owner, 2026-11-29): the second call is not offered a doubtful food, so the known
    "spring onion" may come back as the line's word. Cayenne's FOOD_ALIASES joins the two."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "3 scallions, sliced", "scallions", 3.0),
    ], ["spring onion", "flour"]))
    assert items["a"].food in ("spring onion", "scallion")


def test_a_variety_that_changes_the_buy_stays(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 red onion", "red onion", 1.0),
        ing("b", "1 diced onion", "diced onion", 1.0),
    ], []))
    assert items["a"].food == "red onion"
    assert items["b"].food == "onion"


def test_functionally_distinct_products_never_collapse(golden_client):
    """A near-twin on KNOWN FOODS must not swallow a chemically or functionally
    different product (the owner's guardrail, 2026-10-03): leavening and canned
    milks are the classic collapses. Finishing salt was the third until F-891:
    batch 87 folds flaky sea salt into salt (owner-approved 2026-11-27), so its
    case is judged by test_grade_and_origin_words_fold_into_the_base_food. The
    ingredient stays in the request so the recording's key does not move."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 tsp baking powder", "baking powder", 1.0, "tsp"),
        ing("b", "1 cup evaporated milk", "evaporated milk", 1.0, "cup"),
        ing("c", "flaky sea salt, to finish", "flaky sea salt"),
    ], ["baking soda", "sweetened condensed milk", "salt"]))
    assert items["a"].food == "baking powder"
    assert items["b"].food == "evaporated milk"
    assert "c" in items


def test_a_tin_and_the_aisles(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 x 400g tin chopped tomatoes", "chopped tomatoes", 1.0, "tin"),
        ing("b", "500g plain flour", "plain flour", 500.0, "g"),
        ing("c", "200ml crème fraîche", "crème fraîche", 200.0, "ml"),
    ], []))
    assert items["a"].aisle == "tins_jars"
    assert items["a"].count is not None and 0.5 <= items["a"].count <= 1.5
    assert items["b"].aisle == "dry_goods" and items["b"].count is None
    assert items["c"].aisle == "dairy_eggs"
    assert items["c"].food == "crème fraîche"


def test_a_leftover_and_a_component_are_made(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "2 cups leftover roast turkey, shredded", "leftover roast turkey", 2.0, "cup"),
        ing("b", "1 cup chocolate ganache", "chocolate ganache", 1.0, "cup"),
        ing("c", "200g butter", "butter", 200.0, "g"),
    ], []))
    assert items["a"].made is True
    assert items["b"].made is True
    assert items["c"].made is False
    assert items["a"].food and items["a"].aisle


def test_a_generic_known_food_is_not_answered_for_a_specific_one(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "150g cheddar, grated", "cheddar", 150.0, "g"),
        ing("b", "500g bread flour", "bread flour", 500.0, "g"),
    ], ["cheese", "flour"]))
    assert items["a"].food == "cheddar"
    assert items["b"].food == "bread flour"


def test_a_bought_food_cooked_or_prepared_is_not_made(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "2 cups cooked rice", "cooked rice", 2.0, "cup"),
        ing("b", "500 ml chicken stock (homemade or shop-bought)", "chicken stock", 500.0, "ml"),
        ing("c", "50 g melted butter", "melted butter", 50.0, "g"),
    ], []))
    assert items["a"].made is False
    assert items["b"].made is False
    assert items["c"].made is False


def _classify_or_skip(client, ingredients, known):
    """F-891's sets are new work units: until a run with a real key records
    them (``--record-gemini-missing``, two paid calls) they skip, as the
    tagging set did (9.x precedent in CHANGELOG)."""
    try:
        return by_key(classify_ingredients(client, ingredients, known))
    except MissingRecordingError:
        pytest.skip(
            "F-891's classify golden is not recorded yet. Record it with "
            "`pytest tests/goldens/test_classify_golden.py --record-gemini-missing -n0` "
            "and a real GOOGLE_API_KEY."
        )


def test_grade_and_origin_words_fold_into_the_base_food(golden_client):
    """F-891: a word that only names a grade, grain, origin or brand of one
    base food is dropped, for variants Cayenne's table does not list too."""
    items = _classify_or_skip(golden_client(FIXTURE), [
        ing("a", "1 tsp kosher salt", "kosher salt", 1.0, "tsp"),
        ing("b", "Maldon salt, to finish", "Maldon salt"),
        ing("c", "flaky sea salt, to finish", "flaky sea salt"),
        ing("d", "1 tsp Diamond Crystal kosher salt", "Diamond Crystal kosher salt", 1.0, "tsp"),
        ing("e", "200 g granulated sugar", "granulated sugar", 200.0, "g"),
        ing("f", "freshly ground black pepper", "freshly ground black pepper"),
        ing("g", "1/2 tsp fine sea salt", "fine sea salt", 0.5, "tsp"),
    ], [])
    for key in "abcdg":
        assert items[key].food == "salt", key
    assert items["e"].food == "sugar"
    assert items["f"].food == "black pepper"


def test_a_word_that_makes_another_purchase_stays(golden_client):
    """F-891's other half, and the foods a word-level rule would wrongly fold:
    same-aisle purchases, grade words that name another food, and origins that
    name a style sold apart."""
    items = _classify_or_skip(golden_client(FIXTURE), [
        ing("a", "1 tsp celery salt", "celery salt", 1.0, "tsp"),
        ing("b", "2 tsp smoked paprika", "smoked paprika", 2.0, "tsp"),
        ing("c", "100 g caster sugar", "caster sugar", 100.0, "g"),
        ing("d", "2 sea bass fillets", "sea bass fillets", 2.0),
        ing("e", "320 g ready-rolled flaky pastry", "flaky pastry", 320.0, "g"),
        ing("f", "1 tsp granulated garlic", "granulated garlic", 1.0, "tsp"),
        ing("g", "1 tbsp Dijon mustard", "Dijon mustard", 1.0, "tbsp"),
        ing("h", "200 g Greek yogurt", "Greek yogurt", 200.0, "g"),
        ing("i", "1/2 tsp ground white pepper", "ground white pepper", 0.5, "tsp"),
    ], ["salt", "paprika", "sugar", "pastry", "garlic", "mustard", "yogurt"])
    assert items["a"].food.lower() == "celery salt"
    assert items["b"].food.lower() == "smoked paprika"
    assert items["c"].food.lower() == "caster sugar"
    assert items["d"].food.lower() == "sea bass"
    assert items["e"].food.lower() == "flaky pastry"
    assert items["f"].food.lower() == "granulated garlic"
    assert items["g"].food.lower() == "dijon mustard"
    assert items["h"].food.lower() == "greek yogurt"
    assert items["i"].food.lower() == "white pepper"


# Batch 90 (Cayenne F-882, F-883): grams estimates, herbs in bunches, whole
# produce counted. All classify goldens re-recorded with this prompt (owner
# approved 2026-11-28).


def test_holiday_gruyere_has_grams(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing(
            "a",
            "2 cups gruyere or Colby cheese, shred yourself (or cheddar, Monterey Jack, "
            "OR 1 cup / 100g shredded parmesan) (Note 4)",
            "gruyere", 2.0, "cup",
        ),
    ], []))
    assert items["a"].grams is not None and 120 <= items["a"].grams <= 260
    assert items["a"].count is None and items["a"].count_unit is None


def test_shallot_measured_by_cup_is_counted(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "½ cup diced shallot", "shallot", 0.5, "cup"),
    ], []))
    assert items["a"].count is not None and 1 <= items["a"].count <= 3
    assert "shallot" in (items["a"].count_unit or "")
    assert items["a"].grams is not None


def test_herbs_counted_in_bunches(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "2 tbsp chopped parsley", "parsley", 2.0, "tbsp"),
        ing("b", "4 sprigs thyme", "thyme", 4.0, "sprig"),
        ing("c", "1 bunch coriander", "coriander", 1.0, "bunch"),
    ], []))
    for key in "abc":
        assert items[key].count_unit == "bunch", key
        assert items[key].count is not None and 0.05 <= items[key].count <= 1.5, key
        assert items[key].grams is not None, key


def test_liquid_and_tin_and_eggs_have_no_grams(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 cup milk", "milk", 1.0, "cup"),
        ing("b", "1 tin tomatoes", "tomatoes", 1.0, "tin"),
        ing("c", "3 large eggs", "eggs", 3.0),
    ], []))
    for key in "abc":
        assert items[key].grams is None, key


def test_unmeasured_garnish_has_no_grams(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "parsley, to garnish", "parsley"),
    ], []))
    assert items["a"].grams is None


def test_dried_herb_is_not_a_bunch(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 tsp dried oregano", "dried oregano", 1.0, "tsp"),
    ], []))
    assert items["a"].count is None and items["a"].count_unit is None
    assert items["a"].grams is None or 0.3 <= items["a"].grams <= 5


def test_counted_meat_has_count_and_grams(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "4 boneless chicken breasts (about 800 g)", "boneless chicken breasts", 4.0),
    ], []))
    assert items["a"].count is not None and 3.5 <= items["a"].count <= 4.5
    assert items["a"].grams is not None and 600 <= items["a"].grams <= 1000


def test_meat_by_weight_has_grams_and_no_count(golden_client):
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "2 kg chicken thighs", "chicken thighs", 2.0, "kg"),
        ing("b", "500 g mince", "mince", 500.0, "g"),
    ], []))
    assert items["a"].count is None
    assert items["a"].grams is not None and 1500 <= items["a"].grams <= 2500
    assert items["b"].count is None
    assert items["b"].grams is not None and 400 <= items["b"].grams <= 600


# Batch 94 (Cayenne F-911 to F-913), from the 2026-11-29 holiday retest. The prompt names some of
# these foods as examples; the rest are held out, so a pass is the rule's and not the example's.


def test_a_near_relative_is_not_a_known_food(golden_client):
    """F-911: the ham's whole cloves came back as allspice and its clementines as oranges."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "20 to 30 cloves", "cloves", 20.0),
        ing("b", "6 clementines, halved through the equator then deseeded", "clementines", 6.0),
        ing("c", "3 satsumas, peeled", "satsumas", 3.0),
        ing("d", "1 tsp dried marjoram", "dried marjoram", 1.0, "tsp"),
        ing("e", "1/2 tsp ground mace", "ground mace", 0.5, "tsp"),
        ing("f", "4 makrut lime leaves", "makrut lime leaves", 4.0),
    ], ["allspice", "orange", "oregano", "nutmeg", "lime", "flour"]))
    assert "clove" in items["a"].food and "garlic" not in items["a"].food
    assert items["b"].food == "clementine"
    assert items["c"].food == "satsuma"
    assert "marjoram" in items["d"].food
    assert "mace" in items["e"].food
    assert "leaf" in items["f"].food or "leaves" in items["f"].food


def test_every_food_is_named_and_never_by_its_aisle(golden_client):
    """F-911: mayonnaise and star anise came back as the food "other"."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 scant cup mayonnaise", "mayonnaise", 1.0, "scant cup"),
        ing("b", "1 star anise (or 1/8 teaspoon star anise powder)",
            "star anise (or 1/8 teaspoon star anise powder)", 1.0),
        ing("c", "2 tbsp gochujang", "gochujang", 2.0, "tbsp"),
        ing("d", "1 sheet nori", "nori", 1.0, "sheet"),
    ], ["allspice", "orange"]))
    assert not [i.food for i in items.values() if i.food.strip().lower() in AISLES]
    assert items["a"].food == "mayonnaise"
    assert items["b"].food == "star anise"
    assert items["c"].food == "gochujang"
    assert "nori" in items["d"].food


def test_another_recipe_named_on_the_line_is_not_made(golden_client):
    """F-912: the lasagna's ragù was set aside as made, and nothing on the list made it."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 1/2 quarts (1.5L) warm ragù bolognese (choose either this classic slow-cooked version , "
            "this extra-rich oven-baked version , or this pressure-cooker version )", "ragù bolognese", 1.5, "quarts"),
        ing("b", "1 recipe pie dough (see page 12)", "pie dough", 1.0, "recipe"),
        ing("c", "2 cups Basic Tomato Sauce (recipe here)", "Basic Tomato Sauce", 2.0, "cups"),
        ing("d", "2 cups leftover roast turkey, shredded", "leftover roast turkey", 2.0, "cups"),
        ing("e", "Pan drippings from a roasted turkey", "pan drippings"),
        ing("f", "1 cup chocolate ganache (from step 2)", "chocolate ganache", 1.0, "cup"),
    ], []))
    assert [items[k].made for k in "abc"] == [False, False, False]
    assert [items[k].made for k in "def"] == [True, True, True]


def test_a_spoonful_of_a_solid_has_grams_whatever_else_the_line_says(golden_client):
    """F-913: "1 1/2 tsp sugar(any type)" had no grams, so the sugar read "1 1/4 tsp + 301 g"."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "1 1/2 tsp sugar(any type)", "sugar", 1.5, "tsp"),
        ing("b", "2 tsp cornstarch / cornflour", "cornstarch", 2.0, "tsp"),
        ing("c", "1 tbsp plain flour (or rice flour)", "plain flour", 1.0, "tbsp"),
        ing("d", "1 tbsp vegetable oil (or any neutral oil)", "vegetable oil", 1.0, "tbsp"),
    ], ["sugar", "flour"]))
    assert items["a"].grams is not None and 3 <= items["a"].grams <= 12
    assert items["b"].grams is not None and 3 <= items["b"].grams <= 9
    assert items["c"].grams is not None and 5 <= items["c"].grams <= 14
    assert items["d"].grams is None


def test_a_stock_is_not_renamed(golden_client):
    """F-911, found in the stored labels: beef stock was chicken broth."""
    items = by_key(classify_ingredients(golden_client(FIXTURE), [
        ing("a", "5 cups (1/4 liter) beef stock", "beef stock", 5.0, "cup"),
        ing("b", "2 cups vegetable stock", "vegetable stock", 2.0, "cup"),
    ], ["chicken broth", "milk"]))
    assert "beef" in items["a"].food
    assert "vegetable" in items["b"].food
