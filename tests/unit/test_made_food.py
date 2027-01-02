"""REFINE's third answer, a food made beforehand, is stored as an ingredient (Cayenne bug report 126099c1)."""
import json
from unittest.mock import MagicMock

import pytest

from recipeparser.core.made_food import made_food_as_ingredient
from recipeparser.gemini import build_refine_prompt, refine_json_schema, refine_recipe_for_cayenne
from recipeparser.models import RecipeExtraction, StructuredIngredient


def test_the_model_is_offered_the_third_answer_and_the_stored_shape_keeps_two():
    kind = refine_json_schema()["$defs"]["StructuredIngredient"]["properties"]["kind"]
    assert kind["enum"] == ["ingredient", "made_food", "heading"]
    assert '"made_food" for a food the cook has made beforehand' in kind["description"]
    assert '"kind": "made_food"' in build_refine_prompt("RAW", None)
    assert StructuredIngredient.model_json_schema()["properties"]["kind"]["enum"] == ["ingredient", "heading"]


def test_a_made_food_is_stored_as_an_ingredient():
    line = {"id": "ing_01", "kind": "made_food", "amount": None, "unit": None, "name": "The preceding risotto",
            "fallback_string": "The preceding risotto", "line_index": 0}
    heading = {**line, "id": "ing_02", "kind": "heading", "name": "For the mold", "fallback_string": "For the mold:"}
    reply = {
        "title": "Riz", "base_servings": 4, "structured_ingredients": [line, heading], "tokenized_directions": [],
    }
    client = MagicMock()
    client.models.generate_content.return_value.text = json.dumps(reply)
    refined = refine_recipe_for_cayenne(RecipeExtraction(name="Riz", ingredients=[], directions=[]), client)
    assert [i.kind for i in refined.structured_ingredients] == ["ingredient", "heading"]


@pytest.mark.parametrize("reply", [None, [], {}, {"structured_ingredients": None}, {"structured_ingredients": ["x"]}])
def test_a_reply_of_another_shape_is_left_for_the_model_to_refuse(reply):
    assert made_food_as_ingredient(reply) == reply
