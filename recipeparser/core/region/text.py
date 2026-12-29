"""The region step's result applied to a recipe's ``ingredient_lines``, and the record kept of it.

An entry's text position is its ``was`` line's ``line_index``, not the entry's own, which counts the structured
lines the step was given (``match``). An entry with no text position changes no text and is left out of the
record, so the record lists only what the text shows.
"""
from collections.abc import Sequence
from typing import Any

from recipeparser.core.region.convert import Adjustment
from recipeparser.exceptions import RecipeParserError


class TextMismatch(RecipeParserError):
    """``ingredient_lines`` is not the text the step read, so no write over it is safe."""


def _position(adjustment: Adjustment) -> int:
    index = adjustment.was.line_index
    assert index is not None, "written() keeps only entries with a text position"
    return index


def _changes(adjustment: Adjustment) -> bool:
    return adjustment.new_line is not None or adjustment.added_line is not None


def written(adjustments: Sequence[Adjustment]) -> tuple[Adjustment, ...]:
    """The entries that have a text position, in the text's order."""
    return tuple(sorted((a for a in adjustments if a.was.line_index is not None), key=_position))


def changes_text(adjustments: Sequence[Adjustment]) -> bool:
    """True where any entry replaces a line or adds one; a note changes no text."""
    return any(_changes(a) for a in adjustments)


def adjusted_lines(lines: Sequence[str], adjustments: Sequence[Adjustment]) -> list[str] | None:
    """A new list of lines with the changes made, or ``None`` where no written entry changes the text.

    Every written entry goes into the record, a note's too, so each is checked before any change is made, and
    also where none changes the text: ``TextMismatch`` where a position is outside the text, the line there is
    not the one the step read, or two changes name one line. A note may share its line with a change.
    """
    entries = written(adjustments)
    seen: set[int] = set()
    for entry in entries:
        index = _position(entry)
        if not 0 <= index < len(lines):
            raise TextMismatch(f"no line {index} in a text of {len(lines)} lines")
        if lines[index] != entry.was.fallback_string:
            raise TextMismatch(f"line {index} is not the line the step read")
        if _changes(entry):
            if index in seen:
                raise TextMismatch(f"two changes on line {index}")
            seen.add(index)
    changes = [a for a in entries if _changes(a)]
    if not changes:
        return None
    result = list(lines)
    # Last first, so an added line does not move a position still to be changed.
    for change in reversed(changes):
        index = _position(change)
        if change.added_line is not None:
            result.insert(index + 1, change.added_line.fallback_string)
        if change.new_line is not None:
            result[index] = change.new_line.fallback_string
    return result


def region_record(
    country: str, source_country: str, table_version: str, adjustments: Sequence[Adjustment]
) -> dict[str, Any]:
    """The value of ``recipe_originals.region_adjustment``."""
    return {
        "country": country,
        "source_country": source_country,
        "table_version": table_version,
        "lines": [a.model_dump(mode="json") for a in written(adjustments)],
    }
