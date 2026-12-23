"""New ingredient lines from old ones: renamed, scaled, or with their measure facts cleared.

Every function returns a new ``StructuredIngredient``; the line given is never changed. ``scaled`` and
``cleared_facts`` touch a line's measure facts, so they live in ``measure_facts``, the facts' one owner
(``config/architecture/ARCHITECTURE.md``, *Measure facts*), and are offered here for the region step.
"""
import re

from recipeparser.core.measure_facts import cleared_facts, scaled
from recipeparser.models import StructuredIngredient

__all__ = ["cleared_facts", "renamed", "scaled"]


def _in_case_of(old: str, new: str) -> str:
    """``new``, capitalised where ``old`` was."""
    return new[:1].upper() + new[1:] if old[:1].isupper() else new


def _replaced(text: str, old_text: str, new_text: str) -> tuple[str, int]:
    """``text`` with each ``old_text`` that starts a word replaced, in the case style it had; and how many."""
    pattern = re.compile(rf"(?<!\w){re.escape(old_text)}", re.IGNORECASE)
    return pattern.subn(lambda match: _in_case_of(match.group(0), new_text), text)


def renamed(line: StructuredIngredient, old_text: str, new_text: str) -> StructuredIngredient:
    """``line`` with ``old_text`` written ``new_text`` in ``name`` and ``fallback_string``.

    The match ignores case and need not end a word, so "scallions" becomes "spring onions"; a capitalised
    match gives a capitalised name. A ``name`` that does not hold ``old_text`` becomes ``new_text`` whole.
    """
    name, found = _replaced(line.name, old_text, new_text)
    if not found:
        name = _in_case_of(line.name, new_text)
    fallback, _ = _replaced(line.fallback_string, old_text, new_text)
    return line.model_copy(update={"name": name, "fallback_string": fallback})
