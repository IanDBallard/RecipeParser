"""New ingredient lines from old ones: renamed, scaled, measured anew, or with their measure facts cleared.

Every function returns a new ``StructuredIngredient``; the line given is never changed. ``scaled``,
``restated`` and ``cleared_facts`` touch a line's measure facts, so they live in ``measure_facts``, the facts' one owner
(``config/architecture/ARCHITECTURE.md``, *Measure facts*), and are offered here for the region step.

Words are found as the prefilter finds them (``match``): folded (case, accents, apostrophes), whole words,
with an optional English plural, never inside a longer word.
"""
import re
import unicodedata
from collections.abc import Iterable

from recipeparser.core.measure_facts import cleared_facts, line_density, restated, scaled
from recipeparser.core.region.table import fold_name
from recipeparser.models import StructuredIngredient

__all__ = ["cleared_facts", "find_words", "line_density", "renamed", "restated", "scaled"]


def _folded_with_positions(text: str) -> tuple[str, list[int]]:
    """``text`` folded a character at a time, and for each folded character the original's position."""
    folded: list[str] = []
    positions: list[int] = []
    for position, char in enumerate(text):
        decomposed = unicodedata.normalize("NFKD", char.lower())
        bare = "".join(c for c in decomposed if not unicodedata.combining(c))
        for piece in bare.replace("\u2018", "'").replace("\u2019", "'"):
            folded.append(piece)
            positions.append(position)
    return "".join(folded), positions


def _pattern(name: str, language: str) -> re.Pattern[str]:
    words = r"\s+".join(re.escape(word) for word in fold_name(name).split())
    plural = "(?:es|s)?" if language == "en" else ""
    return re.compile(rf"(?<!\w)(?P<name>{words}){plural}(?!\w)")


def _spans(text: str, name: str, language: str) -> list[tuple[int, int]]:
    """Where ``name`` stands in ``text``, without its plural ending, as positions in ``text`` itself."""
    folded, positions = _folded_with_positions(text)
    return [
        (positions[match.start("name")], positions[match.end("name") - 1] + 1)
        for match in _pattern(name, language).finditer(folded)
    ]


def find_words(text: str, names: Iterable[str], language: str) -> str | None:
    """The first of ``names`` that ``text`` holds as words; ``None`` where it holds none."""
    return next((name for name in names if _spans(text, name, language)), None)


def _in_case_of(old: str, new: str) -> str:
    """``new``, capitalised where ``old`` was."""
    return new[:1].upper() + new[1:] if old[:1].isupper() else new


def _replaced(text: str, old_text: str, new_text: str, language: str) -> tuple[str, int]:
    """``text`` with each ``old_text`` written ``new_text`` in the case style it had, plural kept; and how many."""
    spans = _spans(text, old_text, language)
    for start, end in reversed(spans):
        text = text[:start] + _in_case_of(text[start:end], new_text) + text[end:]
    return text, len(spans)


def renamed(line: StructuredIngredient, old_text: str, new_text: str, language: str = "en") -> StructuredIngredient:
    """``line`` with the words ``old_text`` written ``new_text`` in ``name`` and ``fallback_string``.

    "scallions" becomes "spring onions"; a capitalised match gives a capitalised name. A ``name`` that does
    not hold the words becomes ``new_text`` whole. The caller checks the fallback holds them (``find_words``).
    """
    name, found = _replaced(line.name, old_text, new_text, language)
    if not found:
        name = _in_case_of(line.name, new_text)
    fallback, _ = _replaced(line.fallback_string, old_text, new_text, language)
    return line.model_copy(update={"name": name, "fallback_string": fallback})
