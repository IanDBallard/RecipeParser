"""
Tests for JsonLdReader (schema.org Recipe JSON-LD files).

The fixtures in tests/fixtures/json_ld/ are synthetic: small hand-written files made
from the schema.org vocabulary, not real exports. Cases that need a malformed or
unusual file write it into tmp_path.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from recipeparser.core.models import InputType
from recipeparser.exceptions import JsonLdExtractionError, UnreadableInputError
from recipeparser.io.readers.json_ld import JsonLdReader
from recipeparser.io.readers.url import json_ld_recipes

FIXTURES = Path(__file__).parent.parent.parent / "fixtures" / "json_ld"


def _write(tmp_path: Path, data: Any, name: str = "r.json") -> str:
    path = tmp_path / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def _recipe(name: str = "Dish", **extra: Any) -> dict:
    return {
        "@type": "Recipe",
        "name": name,
        "recipeIngredient": ["1 thing"],
        "recipeInstructions": "Do it.",
        **extra,
    }


def test_single_object() -> None:
    chunks = JsonLdReader().read(str(FIXTURES / "synthetic-single.json"))
    assert len(chunks) == 1
    c = chunks[0]
    assert c.input_type == InputType.JSON_LD
    assert c.text.startswith("# Test Pancakes")
    assert c.label == "Test Pancakes"
    assert c.source_url == "https://example.com/pancakes"
    assert c.skip_reason is None
    assert c.meta is not None
    assert c.meta.prep_time == "10 min"
    assert c.meta.cook_time == "20 min"
    assert c.meta.total_time == "1 hr 30 min"


def test_array_two_recipes() -> None:
    chunks = JsonLdReader().read(str(FIXTURES / "synthetic-array.json"))
    assert [c.label for c in chunks] == ["First Soup", "Second Salad"]


def test_graph() -> None:
    chunks = JsonLdReader().read(str(FIXTURES / "synthetic-graph.jsonld"))
    assert [c.label for c in chunks] == ["Graph Toast"]


def test_sections_and_steps() -> None:
    (chunk,) = JsonLdReader().read(str(FIXTURES / "synthetic-sections.json"))
    assert "Cake:" in chunk.text.splitlines()
    assert "Icing:" in chunk.text.splitlines()
    assert "1. Mix the flour and sugar." in chunk.text


def test_each_recipe_node_once(tmp_path: Path) -> None:
    # A Recipe nested in another Recipe's node is its own chunk, and neither is read twice.
    path = _write(tmp_path, {"@graph": [_recipe("Outer", hasPart=_recipe("Inner")), {"@type": "WebPage"}]})
    assert [c.label for c in JsonLdReader().read(path)] == ["Outer", "Inner"]


def test_skipped_node(tmp_path: Path) -> None:
    path = _write(tmp_path, [{"@type": "Recipe", "name": "Bare"}, _recipe("Whole")])
    chunks = JsonLdReader().read(path)
    assert chunks[0].skip_reason == "Bare: has no recipe text"
    assert chunks[0].text == ""
    assert chunks[1].skip_reason is None


def test_partial_node_is_read(tmp_path: Path) -> None:
    path = _write(tmp_path, {"@type": "Recipe", "name": "Half", "recipeIngredient": ["1 egg"]})
    (chunk,) = JsonLdReader().read(path)
    assert chunk.skip_reason is None
    assert "1 egg" in chunk.text


def test_only_skipped_raises(tmp_path: Path) -> None:
    path = _write(tmp_path, {"@type": "Recipe", "name": "Bare"})
    with pytest.raises(JsonLdExtractionError, match="contains no recipes."):
        JsonLdReader().read(path)


def test_plain_json_without_a_recipe(tmp_path: Path) -> None:
    path = _write(tmp_path, {"title": "x"})
    with pytest.raises(JsonLdExtractionError, match="holds no schema.org recipe."):
        JsonLdReader().read(path)


def test_invalid_json(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(JsonLdExtractionError, match="is not readable JSON."):
        JsonLdReader().read(str(path))


def test_not_utf8(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_bytes(b"\xff\xfe\x00{}")
    with pytest.raises(JsonLdExtractionError, match="is not readable JSON."):
        JsonLdReader().read(str(path))


def test_bom_is_read(tmp_path: Path) -> None:
    path = tmp_path / "bom.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(_recipe("Bommed")).encode("utf-8"))
    assert [c.label for c in JsonLdReader().read(str(path))] == ["Bommed"]


def test_over_the_ceiling(tmp_path: Path) -> None:
    path = _write(tmp_path, _recipe())
    with patch("recipeparser.io.readers.json_ld._MAX_BYTES", 10):
        with pytest.raises(JsonLdExtractionError, match="is larger than"):
            JsonLdReader().read(path)


def test_yield_number_and_plain_times(tmp_path: Path) -> None:
    path = _write(tmp_path, _recipe("Num", recipeYield=6, prepTime="15 minutes", cookTime=30))
    (chunk,) = JsonLdReader().read(path)
    assert "Yield: 6" in chunk.text
    assert chunk.meta is not None
    assert chunk.meta.prep_time == "15 minutes"
    assert chunk.meta.cook_time == "30"
    assert chunk.meta.total_time is None


def test_legacy_ingredients_key_is_read(tmp_path: Path) -> None:
    node = {"@type": "Recipe", "name": "Old", "ingredients": ["2 eggs"]}
    (chunk,) = JsonLdReader().read(_write(tmp_path, node))
    assert chunk.skip_reason is None
    assert "- 2 eggs" in chunk.text


def test_instructions_as_list_of_strings(tmp_path: Path) -> None:
    path = _write(tmp_path, _recipe("Steps", recipeInstructions=["Chop.", "Fry."]))
    (chunk,) = JsonLdReader().read(path)
    assert "1. Chop." in chunk.text
    assert "2. Fry." in chunk.text


def test_nested_past_the_parser_is_unreadable(tmp_path: Path) -> None:
    path = tmp_path / "deep.json"
    path.write_text("[" * 5000 + "]" * 5000, encoding="utf-8")
    with pytest.raises(JsonLdExtractionError, match="is not readable JSON."):
        JsonLdReader().read(str(path))


def test_nested_past_the_walk_is_unreadable(tmp_path: Path) -> None:
    # Parses (json.loads copes at this depth) but the recursive walk runs out of stack.
    depth = 995
    path = tmp_path / "deep.json"
    path.write_text('{"a":' * depth + "1" + "}" * depth, encoding="utf-8")
    json.loads(path.read_text(encoding="utf-8"))  # the nesting is valid JSON
    walked: list[bool] = []

    def spy(document: Any) -> Any:
        walked.append(True)  # the parse succeeded: the reader got as far as the walk
        return json_ld_recipes(document)

    with patch("recipeparser.io.readers.json_ld.json_ld_recipes", spy):
        with pytest.raises(JsonLdExtractionError, match="is not readable JSON."):
            JsonLdReader().read(str(path))
    assert walked


def test_non_http_url_is_no_source(tmp_path: Path) -> None:
    path = _write(tmp_path, _recipe("Local", url="file:///tmp/x"))
    (chunk,) = JsonLdReader().read(path)
    assert chunk.source_url is None


def test_untitled(tmp_path: Path) -> None:
    node = _recipe()
    del node["name"]
    (chunk,) = JsonLdReader().read(_write(tmp_path, node))
    assert chunk.label == "Untitled recipe"


def test_input_type_is_plain_text() -> None:
    assert InputType.JSON_LD.plain_text


def test_error_is_unreadable_input() -> None:
    assert issubclass(JsonLdExtractionError, UnreadableInputError)
