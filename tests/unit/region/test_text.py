"""A result applied to ``ingredient_lines``, and the record kept of it."""
import pytest

from recipeparser.core.region.convert import Adjustment
from recipeparser.core.region.text import TextMismatch, adjusted_lines, changes_text, region_record, written
from recipeparser.models import StructuredIngredient

LINES = ["For the sauce:", "300 ml double cream", "1 pinch salt", "200 g caster sugar"]


def _line(text: str, line_index: int | None) -> StructuredIngredient:
    return StructuredIngredient(id="ing_01", kind="ingredient", name="x", fallback_string=text, line_index=line_index)


def _adjustment(
    index: int | None,
    was: str,
    new: str | None = None,
    added: str | None = None,
) -> Adjustment:
    return Adjustment(
        line_index=0,
        concept_id="cay:double-cream",
        source_country="GB",
        target_country="US",
        kind="rename" if new or added else "keep_note",
        was=_line(was, index),
        new_line=None if new is None else _line(new, index),
        added_line=None if added is None else _line(added, None),
        note="A note.",
        table_version="t1",
    )


def test_a_rename_replaces_its_line() -> None:
    lines = list(LINES)
    result = adjusted_lines(lines, [_adjustment(1, LINES[1], new="300 ml heavy cream")])
    assert result == ["For the sauce:", "300 ml heavy cream", "1 pinch salt", "200 g caster sugar"]
    assert lines == LINES


def test_an_added_line_follows_its_line() -> None:
    result = adjusted_lines(LINES, [_adjustment(1, LINES[1], added="1 tbsp butter")])
    assert result == ["For the sauce:", "300 ml double cream", "1 tbsp butter", "1 pinch salt", "200 g caster sugar"]


def test_two_changes_apply_last_first() -> None:
    adjustments = [
        _adjustment(3, LINES[3], new="200 g superfine sugar"),
        _adjustment(1, LINES[1], new="240 ml heavy cream", added="1 tbsp butter"),
    ]
    assert adjusted_lines(LINES, adjustments) == [
        "For the sauce:", "240 ml heavy cream", "1 tbsp butter", "1 pinch salt", "200 g superfine sugar",
    ]


def test_notes_only_change_no_text() -> None:
    notes = [_adjustment(1, LINES[1])]
    assert not changes_text(notes)
    assert adjusted_lines(LINES, notes) is None


def test_a_note_over_text_that_differs_is_a_mismatch() -> None:
    with pytest.raises(TextMismatch):
        adjusted_lines(LINES, [_adjustment(1, "300 ml single cream")])


@pytest.mark.parametrize("index", [len(LINES), -1])
def test_a_note_past_the_end_is_a_mismatch(index: int) -> None:
    with pytest.raises(TextMismatch):
        adjusted_lines(LINES, [_adjustment(index, LINES[-1])])


def test_a_note_beside_a_change_on_its_line_is_fine() -> None:
    adjustments = [_adjustment(1, LINES[1]), _adjustment(1, LINES[1], new="300 ml heavy cream")]
    assert adjusted_lines(LINES, adjustments) == [LINES[0], "300 ml heavy cream", LINES[2], LINES[3]]


def test_an_entry_without_a_text_position_is_left_out() -> None:
    unplaced = _adjustment(None, LINES[1], new="300 ml heavy cream")
    assert changes_text([unplaced])
    assert written([unplaced]) == ()
    assert adjusted_lines(LINES, [unplaced]) is None
    assert region_record("US", "GB", "t1", [unplaced])["lines"] == []


def test_text_that_differs_from_the_line_is_a_mismatch() -> None:
    adjustments = [
        _adjustment(3, LINES[3], new="200 g superfine sugar"),
        _adjustment(1, "300 ml single cream", new="300 ml light cream"),
    ]
    with pytest.raises(TextMismatch):
        adjusted_lines(LINES, adjustments)


@pytest.mark.parametrize("index", [len(LINES), -1])
def test_a_position_past_the_end_is_a_mismatch(index: int) -> None:
    with pytest.raises(TextMismatch):
        adjusted_lines(LINES, [_adjustment(index, LINES[-1], new="200 g superfine sugar")])


def test_two_changes_on_one_line_are_a_mismatch() -> None:
    adjustments = [
        _adjustment(1, LINES[1], new="300 ml heavy cream"),
        _adjustment(1, LINES[1], added="1 tbsp butter"),
    ]
    with pytest.raises(TextMismatch):
        adjusted_lines(LINES, adjustments)


def test_the_record_holds_four_keys_in_line_order() -> None:
    later = _adjustment(3, LINES[3], new="200 g superfine sugar")
    note = _adjustment(1, LINES[1])
    record = region_record("US", "GB", "t1", [later, _adjustment(None, "x"), note])
    assert record == {
        "country": "US",
        "source_country": "GB",
        "table_version": "t1",
        "lines": [note.model_dump(mode="json"), later.model_dump(mode="json")],
    }
