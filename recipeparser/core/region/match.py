"""The prefilter: the ingredient lines whose words hold a name from the food table.

Only these lines go on to the model, with the concepts each may be. Name regions are ignored here: they
decide what is written for a cook, not what is recognised, and ``recognise_only`` names are matched too.
"""
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

from recipeparser.core.region.table import FoodTable, fold_name
from recipeparser.models import StructuredIngredient


@dataclass(frozen=True)
class Candidate:
    """A line that names a food in the table, and the concepts it may be.

    ``line_index`` is the line's own ``line_index``, or its position in the lines given where it has none.
    ``matched_text`` is the words that matched, folded, joined with ", " where there is more than one.
    """

    line_index: int
    concept_ids: tuple[str, ...]
    matched_text: str


@dataclass(frozen=True)
class _Match:
    words: str
    concept_ids: tuple[str, ...]


def fold(text: str, language: str) -> str:
    """``text`` as it is matched: lower case, no accents, straight apostrophes, single spaces.

    Every language folds alike today.
    """
    return fold_name(text)


def candidates(
    lines: Sequence[StructuredIngredient],
    language: str,
    table: FoodTable,
    original_lines: Sequence[str] | None = None,
    original_language: str | None = None,
) -> list[Candidate]:
    """The lines holding a name of ``table``, each once, in the order given.

    ``original_lines`` are a translated recipe's own lines, by line index; each is matched in
    ``original_language`` and joined with what its English line matched.
    """
    if original_lines is not None and original_language is None:
        raise ValueError("original_lines need their original_language")
    names = _names(table, language)
    original_names = _names(table, original_language) if original_language is not None else {}
    found: list[Candidate] = []
    for position, line in enumerate(lines):
        if line.kind != "ingredient":
            continue
        index = position if line.line_index is None else line.line_index
        matches = _matches(line.name, language, names) + _matches(line.fallback_string, language, names)
        if original_lines is not None and original_language is not None and index < len(original_lines):
            matches += _matches(original_lines[index], original_language, original_names)
        if not matches:
            continue
        concept_ids = {concept_id for match in matches for concept_id in match.concept_ids}
        found.append(
            Candidate(
                line_index=index,
                concept_ids=tuple(concept_id for concept_id in table.concepts if concept_id in concept_ids),
                matched_text=", ".join(dict.fromkeys(match.words for match in matches)),
            )
        )
    return found


def _names(table: FoodTable, language: str) -> dict[str, tuple[str, ...]]:
    """Each folded name of ``language``, with every concept that bears it."""
    index: dict[str, list[str]] = {}
    for concept in table.concepts.values():
        for name in concept.names.get(language, ()):
            index.setdefault(fold(name.text, language), []).append(concept.id)
    return {name: tuple(concept_ids) for name, concept_ids in index.items()}


# Keyed on the names themselves, so two tables that call themselves the same version never share a pattern.
@lru_cache(maxsize=32)
def _pattern(names: tuple[str, ...], language: str) -> re.Pattern[str]:
    """One regex for a language's names; it finds the longest name starting at each word.

    English names also match with a trailing "s" or "es"; other languages list their forms.
    """
    alternatives = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    plural = "(?:es|s)?" if language == "en" else ""
    # A lookahead consumes nothing, so a name starting inside another one is still seen.
    return re.compile(rf"(?<!\w)(?=(?P<name>{alternatives})(?P<plural>{plural})(?!\w))")


def _matches(text: str, language: str, names: dict[str, tuple[str, ...]]) -> list[_Match]:
    """The names in ``text``, leaving out any that lies inside a longer one."""
    if not names:
        return []
    found = list(_pattern(tuple(names), language).finditer(fold(text, language)))
    spans = [(match.start(), match.end("plural")) for match in found]
    return [
        _Match(words=match["name"] + match["plural"], concept_ids=names[match["name"]])
        for match, (start, end) in zip(found, spans)
        if not any(other <= start and end <= stop and stop - other > end - start for other, stop in spans)
    ]
