"""The JSON-LD recipe walk reads a parsed document, not only a page's HTML."""
from recipeparser.io.readers.url import is_whole_recipe, json_ld_recipes


def test_single_object():
    doc = {"@type": "Recipe", "name": "A"}
    assert list(json_ld_recipes(doc)) == [doc]


def test_array():
    a = {"@type": "Recipe", "name": "A"}
    b = {"@type": "Recipe", "name": "B"}
    assert list(json_ld_recipes([a, {"@type": "Person"}, b])) == [a, b]


def test_graph_with_webpage_main_entity():
    recipe = {"@type": "Recipe", "name": "A"}
    doc = {
        "@graph": [
            {"@type": "WebPage", "mainEntity": recipe},
            recipe,
        ]
    }
    found = list(json_ld_recipes(doc))
    assert len(found) == 1
    assert found[0] is recipe


def test_type_list_and_iri():
    both = {"@type": ["Recipe", "NewsArticle"], "name": "A"}
    iri = {"@type": "http://schema.org/Recipe", "name": "B"}
    assert list(json_ld_recipes([both, iri])) == [both, iri]


def test_is_whole_recipe():
    steps = [{"@type": "HowToStep", "text": "Stir."}]
    assert is_whole_recipe({"recipeIngredient": ["1 egg"], "recipeInstructions": steps})
    assert is_whole_recipe({"ingredients": ["1 egg"], "recipeInstructions": "Stir."})
    assert not is_whole_recipe({"recipeIngredient": ["1 egg"]})
