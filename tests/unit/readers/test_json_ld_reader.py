"""
Tests for JsonLdReader (schema.org Recipe JSON-LD files).

The fixtures in tests/fixtures/json_ld/ are synthetic: small hand-written files made
from the schema.org vocabulary, not real exports. Cases that need a malformed or
unusual file write it into tmp_path.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from recipeparser.core.models import InputType
from recipeparser.core.video import StatedVideo
from recipeparser.exceptions import JsonLdExtractionError, UnreadableInputError
from recipeparser.io.readers.json_ld import JsonLdReader
from recipeparser.io.readers.url import iter_json_ld_nodes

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


def _script(data: Any) -> str:
    return f'<script type="application/ld+json">\n{json.dumps(data)}\n</script>'


def test_script_wrapped_file_is_read(tmp_path: Path) -> None:
    """JSON-LD copied from a page's source with its <script> tag still on (owner ruling 2026-12-20)."""
    path = tmp_path / "copied.json"
    path.write_text("\n  " + _script([{"@context": {"schema": "http://schema.org/"}}, _recipe("Wrapped")]) + "\n",
                    encoding="utf-8")
    chunks = JsonLdReader().read(str(path))
    assert [c.label for c in chunks] == ["Wrapped"]
    assert chunks[0].input_type is InputType.JSON_LD
    assert "1 thing" in chunks[0].text


def test_script_wrapped_fixture() -> None:
    """A vocabulary object beside the Recipe, an object among the ingredients, steps as one string,
    and an upper-case type attribute with whitespace around the tag."""
    [chunk] = JsonLdReader().read(str(FIXTURES / "synthetic-script-wrapped.json"))
    assert chunk.label == "Synthetic Courgette Loaf"
    assert (chunk.meta.prep_time, chunk.meta.cook_time) == ("20 min", "50 min")
    assert "- 200 g self-raising flour" in chunk.text
    assert "RecipeIngredientGroup" not in chunk.text
    assert "Bake in a loaf tin" in chunk.text


def test_every_script_block_is_read_and_a_broken_one_skipped(tmp_path: Path) -> None:
    path = tmp_path / "copied.jsonld"
    path.write_text(_script(_recipe("One")) + '\n<script type="application/ld+json">{broken</script>\n'
                    + _script({"@graph": [_recipe("Two")]}), encoding="utf-8")
    assert [c.label for c in JsonLdReader().read(str(path))] == ["One", "Two"]


@pytest.mark.parametrize("text", ['<script type="application/ld+json">{broken</script>',
                                  "<html><body><p>Pie</p></body></html>",
                                  '<script type="text/javascript">var r = {"@type": "Recipe"};</script>'])
def test_markup_without_a_readable_json_ld_script_is_not_readable(tmp_path: Path, text: str) -> None:
    path = tmp_path / "copied.json"
    path.write_text(text, encoding="utf-8")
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
    # A file can parse yet be too deep for the recursive walk; how deep depends on the stack, so the
    # walk's RecursionError is raised directly rather than by a depth that only fails under pytest.
    path = _write(tmp_path, _recipe("Deep"))

    def too_deep(document: Any) -> Any:
        raise RecursionError("maximum recursion depth exceeded")

    with patch("recipeparser.io.readers.json_ld.json_ld_recipes", too_deep):
        with pytest.raises(JsonLdExtractionError, match="is not readable JSON."):
            JsonLdReader().read(path)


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


def test_a_bare_file_video_is_the_recipes_own_page(tmp_path: Path) -> None:
    video = {"contentUrl": "https://cdn.test/stew.mp4", "name": "Stew &amp; dumplings"}
    path = _write(tmp_path, _recipe("Beef &amp; Stew", url="https://a.test/stew", video=video))
    (chunk,) = JsonLdReader().read(path)
    assert chunk.meta is not None
    assert chunk.meta.video == StatedVideo(None, "Stew & dumplings")
    assert chunk.meta.recipe_name == "Beef & Stew"


def test_a_videos_id_is_followed_into_the_graph(tmp_path: Path) -> None:
    video = {"@type": "VideoObject", "@id": "#v", "embedUrl": "https://www.youtube.com/embed/TZaWrYq2IAI"}
    path = _write(tmp_path, {"@graph": [_recipe(video={"@id": "#v"}), video]})
    (chunk,) = JsonLdReader().read(path)
    assert chunk.meta is not None
    assert chunk.meta.video == StatedVideo("https://www.youtube.com/watch?v=TZaWrYq2IAI")


@pytest.mark.parametrize("fault", [RuntimeError("boom"), RecursionError("too deep")], ids=["any", "too deep"])
def test_a_video_that_cannot_be_read_costs_only_the_video(
    tmp_path: Path, fault: Exception, caplog: pytest.LogCaptureFixture,
) -> None:
    path = _write(tmp_path, _recipe("Stew", prepTime="PT5M", video="https://youtu.be/TZaWrYq2IAI"))
    with patch("recipeparser.io.readers.json_ld.named_video", side_effect=fault), caplog.at_level(logging.WARNING):
        (chunk,) = JsonLdReader().read(path)
    (warned,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warned.exc_info is not None and warned.exc_info[1] is fault
    assert chunk.skip_reason is None
    assert chunk.meta is not None
    assert (chunk.meta.video, chunk.meta.prep_time) == (None, "5 min")


def _videos_in_the_graph(tmp_path: Path) -> str:
    video = {"@id": "#v", "embedUrl": "https://www.youtube.com/embed/TZaWrYq2IAI"}
    recipes = [_recipe(name, video={"@id": "#v"}) for name in ("One", "Two", "Three")]
    return _write(tmp_path, {"@graph": [*recipes, video]})


@pytest.mark.parametrize("fails", [False, True], ids=["read", "cannot be indexed"])
def test_a_files_videos_are_indexed_once(tmp_path: Path, fails: bool, caplog: pytest.LogCaptureFixture) -> None:
    reads = []

    def nodes(document: Any) -> Any:
        def read() -> Any:
            reads.append(1)
            if fails:
                raise RecursionError("too deep")
            yield from iter_json_ld_nodes(document)

        return read()

    path = _videos_in_the_graph(tmp_path)
    with patch("recipeparser.io.readers.json_ld.iter_json_ld_nodes", nodes), caplog.at_level(logging.WARNING):
        chunks = JsonLdReader().read(path)
    assert [c.label for c in chunks] == ["One", "Two", "Three"]
    want = None if fails else StatedVideo("https://www.youtube.com/watch?v=TZaWrYq2IAI")
    assert [c.meta.video for c in chunks if c.meta is not None] == [want] * 3
    assert len(reads) == 1
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == (3 if fails else 0)
