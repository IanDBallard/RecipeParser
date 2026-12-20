"""refine() normalises line_index against the raw ingredient list (spec 4.3)."""
import logging
from unittest.mock import MagicMock, patch

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.models import (
    CayenneRefinement,
    RecipeExtraction,
    StructuredIngredient,
    TokenizedDirection,
)

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)


def _raw(n_lines: int) -> RecipeExtraction:
    return RecipeExtraction(
        name="Cake",
        ingredients=[f"{i} cups thing {i}" for i in range(n_lines)],
        directions=["Mix."],
    )


def _ing(id_: str, line_index):
    return StructuredIngredient(
        id=id_, kind="ingredient", amount=1.0, unit="cup", name="thing",
        fallback_string="1 cup thing", line_index=line_index,
    )


def _refinement(indices):
    return CayenneRefinement(
        title="Cake",
        base_servings=4,
        structured_ingredients=[_ing(f"ing_{i:02d}", idx) for i, idx in enumerate(indices, 1)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Mix.")],
    )


def _run(raw, refinement):
    from recipeparser.core.stages.refine import refine
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne", return_value=refinement):
        return refine(raw, client=MagicMock(), conv=_BASE)


def test_line_index_defaults_to_none():
    ing = StructuredIngredient(id="ing_01", kind="ingredient", name="x", fallback_string="x")
    assert ing.line_index is None


def test_valid_indices_pass():
    result = _run(_raw(3), _refinement([0, 1, 2]))
    assert [i.line_index for i in result.structured_ingredients] == [0, 1, 2]


def test_none_indices_pass():
    result = _run(_raw(2), _refinement([None, None]))
    assert len(result.structured_ingredients) == 2


def test_every_line_has_one_entry_including_a_heading():
    # A heading is an entry of its own (ingredient headings D2): three raw lines, three entries.
    result = _run(_raw(3), _refinement([0, 1, 2]))
    assert [i.line_index for i in result.structured_ingredients] == [0, 1, 2]


def test_out_of_range_degrades_to_none(caplog):
    # line_index is Optional by design and spec 4.3 gives the client a fallback
    # for a missing one, so a bad index must not cost the whole recipe: it
    # would propagate to the per-chunk error boundary and drop it at ingest.
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    result = _run(_raw(3), _refinement([0, 5]))
    assert [i.line_index for i in result.structured_ingredients] == [0, None]
    assert "ing_02" in caplog.text and "line_index 5" in caplog.text


def test_negative_degrades_to_none(caplog):
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    result = _run(_raw(3), _refinement([-1]))
    assert [i.line_index for i in result.structured_ingredients] == [None]
    assert "ing_01" in caplog.text and "line_index -1" in caplog.text


def test_duplicate_degrades_only_the_second_claimant(caplog):
    # The first entry to claim a line keeps it; only the duplicate is cleared,
    # so one cosmetic slip does not discard indices that are still correct.
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    result = _run(_raw(3), _refinement([1, 1, 2]))
    assert [i.line_index for i in result.structured_ingredients] == [1, None, 2]
    assert "ing_02" in caplog.text and "already claimed by 'ing_01'" in caplog.text


def test_valid_indices_are_untouched_and_log_nothing(caplog):
    # The degrade path must not fire for a clean result.
    caplog.set_level(logging.WARNING, logger="recipeparser.core.stages.refine")
    result = _run(_raw(4), _refinement([0, 2, None, 3]))
    assert [i.line_index for i in result.structured_ingredients] == [0, 2, None, 3]
    assert caplog.text == ""
