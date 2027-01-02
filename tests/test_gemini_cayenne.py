"""Tests for Cayenne-specific Gemini functions (embeddings, refinement)."""
from unittest.mock import MagicMock

import pytest

from recipeparser.config import GEMINI_MODEL
from recipeparser.gemini import build_refine_prompt, get_embeddings, refine_recipe_for_cayenne
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection


def test_get_embeddings_success():
    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_values = [0.1] * 1536
    mock_response.embeddings = [MagicMock(values=mock_values)]
    mock_client.models.embed_content.return_value = mock_response

    result = get_embeddings("test text", mock_client)

    assert result == mock_values
    call_kwargs = mock_client.models.embed_content.call_args.kwargs
    assert call_kwargs["model"] == "models/gemini-embedding-001"
    assert call_kwargs["contents"] == "test text"
    assert call_kwargs["config"].output_dimensionality == 1536


def test_get_embeddings_failure_raises():
    """get_embeddings raises on API failure — callers (the endpoint) handle the 500."""
    mock_client = MagicMock()
    mock_client.models.embed_content.side_effect = Exception("API Error")

    with pytest.raises(Exception, match="API Error"):
        get_embeddings("test text", mock_client)

def test_refine_recipe_for_cayenne_success():
    mock_client = MagicMock()
    expected_refined = CayenneRefinement(
        title="Refined Cake",
        base_servings=4,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient",
                amount=1.0,
                unit="cup",
                name="flour",
                fallback_string="1 cup flour",
            )
        ],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text="Use {{ing_01|flour}}."),
        ],
    )

    mock_response = MagicMock()
    # refine uses response_json_schema; we parse response.text manually
    mock_response.text = expected_refined.model_dump_json()
    mock_client.models.generate_content.return_value = mock_response

    raw_recipe = MagicMock()
    raw_recipe.__str__.return_value = "Raw Recipe Text"

    result = refine_recipe_for_cayenne(raw_recipe, mock_client)

    assert result is not None
    assert result.title == expected_refined.title
    assert result.base_servings == expected_refined.base_servings
    args, kwargs = mock_client.models.generate_content.call_args
    assert kwargs["model"] == GEMINI_MODEL
    assert "response_json_schema" in kwargs["config"]
    assert "additionalProperties" not in str(kwargs["config"]["response_json_schema"])
    assert "Raw Recipe Text" in kwargs["contents"]

def test_refine_recipe_for_cayenne_api_failure_propagates_with_its_type():
    # The pipeline's second pass reads the error's type (a 503 is worth another
    # try); a None in its place became a generic ValueError in refine().
    class _ApiDown(Exception):
        pass

    mock_client = MagicMock()
    mock_client.models.generate_content.side_effect = _ApiDown("Refinement failed")
    with pytest.raises(_ApiDown, match="Refinement failed"):
        refine_recipe_for_cayenne("raw text", mock_client)


def test_refine_recipe_for_cayenne_empty_reply_returns_none():
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(text="  ")
    assert refine_recipe_for_cayenne("raw text", mock_client) is None


def test_refine_recipe_for_cayenne_unparseable_reply_names_the_recipe():
    from recipeparser.models import RecipeExtraction as _Raw

    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = MagicMock(text="{not json")
    raw = _Raw(name="Scones", ingredients=["flour"], directions=["Bake."])
    with pytest.raises(ValueError, match="'Scones' could not be parsed") as excinfo:
        refine_recipe_for_cayenne(raw, mock_client)
    assert excinfo.value.__cause__ is not None


def test_refine_prompt_states_liquid_or_solid_and_asks_for_no_conversion():
    # Measure facts step 5: the CONVERSION rule went with the old pair; the STATE rule stays and is asked
    # before the writer's first measure.
    raw = RecipeExtraction(
        name="Cake", photo_filename="cake.jpg", servings="4", prep_time="5 mins", cook_time="30 mins",
        ingredients=["1 cup milk", "2 cups flour"], directions=["Mix."],
    )
    prompt = build_refine_prompt(raw, None)
    assert 0 < prompt.index("STATE:") < prompt.index("DUAL MEASURES:")
    assert '"liquid"' in prompt and '"solid"' in prompt
    assert "CONVERSION:" not in prompt
    assert "compute the conversion" not in prompt
    assert not {"converted_amount", "converted_unit", "is_ai_converted"} & set(prompt.replace('"', " ").split())


def test_refine_prompt_carries_the_host_and_no_reader_context():
    raw = RecipeExtraction(name="Cake", ingredients=["1 cup milk"], directions=["Mix."])
    prompt = build_refine_prompt(raw, "taste.com.au")
    assert "SOURCE HOST: taste.com.au" in prompt
    assert prompt.index("SOURCE HOST:") < prompt.index("RAW RECIPE:")
    assert "UOM System" not in prompt and "Measure Preference" not in prompt
    assert "DUAL MEASURES:" in prompt and "SOURCE SYSTEM:" in prompt
    assert "SOURCE HOST: none" in build_refine_prompt(raw, None)


def test_the_refinement_keeps_the_detection_and_carries_no_tags(monkeypatch):
    # REFINE no longer tags (Cayenne Fix Roadmap F-246): a reply that still names some is
    # cleared, and the rest of it, the detection included, survives the clearing.
    expected = CayenneRefinement(
        title="Cake", base_servings=4,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient", amount=1.0, unit="cup", name="milk",
                fallback_string="1 cup (250 ml) milk",
            )
        ],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Use {{ing_01|milk}}.")],
        source_uom_system_detected="AU", source_uom_system_evidence="1 cup (250 ml)",
        grid_categories={"Cuisine": ["Italian"]},
    )
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text=expected.model_dump_json())
    result = refine_recipe_for_cayenne("raw", client)
    assert (result.source_uom_system_detected, result.source_uom_system_evidence) == ("AU", "1 cup (250 ml)")
    assert result.grid_categories == {}


def test_structured_ingredient_carries_an_optional_state():
    ing = StructuredIngredient(
        id="ing_01", kind="ingredient", name="milk", fallback_string="1 cup milk", state="liquid"
    )
    assert ing.state == "liquid"
    assert StructuredIngredient(
        id="ing_02", kind="ingredient", name="flour", fallback_string="2 cups flour"
    ).state is None
    with pytest.raises(ValueError):
        StructuredIngredient(id="ing_03", kind="ingredient", name="x", fallback_string="x", state="wet")


def test_refine_prompt_names_the_imperial_evidence_and_states_no_sizes():
    """Imperial measures D5: the pre-metric British measures are evidence of Imperial, the dessertspoon
    excepted. Their sizes went with the CONVERSION rule (measure facts step 5): Cayenne's units.ts holds them."""
    raw = RecipeExtraction(name="Syllabub", ingredients=["1 gill cream"], directions=["Whip."])
    prompt = build_refine_prompt(raw, None)
    assert "gill = 142 ml" not in prompt and "dram = 1/16 oz" not in prompt
    assert (
        '"breakfast cup", "teacup" or "stone" as a measure, '
        'or "gill" when nothing points to the US, is Imperial'
    ) in prompt
    assert '"dessertspoon" alone is not evidence' in prompt
    assert prompt.index("SOURCE SYSTEM:") < prompt.index("RAW RECIPE:")


def test_refine_schema_requires_kind():
    from recipeparser.gemini import refine_json_schema
    schema = refine_json_schema()
    ingredient = schema["$defs"]["StructuredIngredient"]
    assert "kind" in ingredient["required"]
    assert ingredient["properties"]["kind"]["enum"] == ["ingredient", "heading"]


def test_refine_prompt_gives_every_line_an_entry():
    from recipeparser.gemini import build_refine_prompt
    prompt = build_refine_prompt("RAW", None)
    assert "gets no entry" not in prompt
    assert '"kind": "heading"' in prompt
    assert "Every line of the ingredients list gets exactly one entry" in prompt


def test_refine_prompt_keeps_a_food_another_recipe_makes_an_ingredient():
    """Cayenne bug report 126099c1: "The preceding risotto" came back as a heading, with no checkbox or link."""
    prompt = build_refine_prompt("RAW", None)
    assert "a food another recipe makes" in prompt
    assert '"The preceding risotto"' in prompt
    assert '"Pie dough" above flour, butter and water is a heading' in prompt
    kind = CayenneRefinement.model_json_schema()["$defs"]["StructuredIngredient"]["properties"]["kind"]
    assert "a food another recipe makes" in kind["description"]


def test_mentions_prompt_marks_headings_unmentionable():
    from recipeparser.gemini import build_mentions_prompt
    from recipeparser.models import StructuredIngredient
    heading = StructuredIngredient(id="ing_01", kind="heading", name="For the sauce", fallback_string="For the sauce:")
    salt = StructuredIngredient(id="ing_02", kind="ingredient", name="salt", fallback_string="1 tsp salt")
    prompt = build_mentions_prompt([heading, salt], ["Add the salt."])
    assert "ing_01: (heading) For the sauce:" in prompt
    assert "A heading line is never a mention" in prompt


def test_refine_prompt_asks_for_tins_baking_and_core_temperatures():
    from recipeparser.core.pans import BAKE_TYPES, HINT_KEYS, PAN_FAMILIES, PAN_SHAPES

    prompt = build_refine_prompt("x", None)
    assert "5. TINS AND BAKING" in prompt
    assert "pan_01" in prompt
    assert ",core" in prompt
    assert "{{pan_01|" in prompt  # the f-string brace doubling renders literal double braces
    assert "{{temp:93C,core|93°C}}" in prompt
    for value in (*BAKE_TYPES, *HINT_KEYS, *PAN_SHAPES, *PAN_FAMILIES):
        assert value in prompt


def test_refine_prompt_asks_for_the_yield_with_every_vocabulary_value():
    from recipeparser.core.yields import MODEL_YIELD_KINDS, PASTRY_TYPES, SIDES, THICKNESSES, TOPS

    prompt = build_refine_prompt("x", None)
    assert '"yield_spec"' in prompt and "component_lines" in prompt and "topping_lines" in prompt
    for value in (*MODEL_YIELD_KINDS, *PASTRY_TYPES, *SIDES, *TOPS, *THICKNESSES):
        assert value in prompt


def _reply_with(yield_spec):
    import json

    return json.dumps({
        "title": "Pie", "base_servings": 4,
        "structured_ingredients": [{"id": "ing_01", "kind": "ingredient", "amount": 1.0, "unit": "cup",
                                    "name": "flour", "fallback_string": "1 cup flour"}],
        "tokenized_directions": [{"step": 1, "kind": "step", "text": "Use {{ing_01|flour}}."}],
        "yield_spec": yield_spec,
    })


@pytest.mark.parametrize("bad", [
    {"container": "x"}, {"kind": 3}, {"container": "shortcrust"}, {"area": [1, 2]},
    {"kind": "area", "area": {"count": "two"}},
    {"kind": "servings", "container": {"component_lines": "ing_01"}},
    "servings", 7, [],
])
def test_a_malformed_yield_spec_never_costs_the_recipe(bad):
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(text=_reply_with(bad))
    result = refine_recipe_for_cayenne("raw", client)
    assert result is not None and result.title == "Pie"


def test_a_good_yield_spec_still_comes_through():
    client = MagicMock()
    client.models.generate_content.return_value = MagicMock(
        text=_reply_with({"kind": "pieces", "pieces": {"count": 8, "weight_g": 90}}))
    result = refine_recipe_for_cayenne("raw", client)
    assert result.yield_spec.kind == "pieces" and result.yield_spec.pieces.count == 8
