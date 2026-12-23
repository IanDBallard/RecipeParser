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

    ``line_index`` is the line's position in the lines given, from 0; not the line's own ``line_index``,
    which may be missing.
    ``matched_text`` is the words that matched, folded, joined with ", " where there is more than one.
    ``line_text`` is the line as written: its ``fallback_string``, or its ``name`` where that is empty.
    """

    line_index: int
    concept_ids: tuple[str, ...]
    matched_text: str
    line_text: str


@dataclass(frozen=True)
class _Match:
    name: str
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

    ``original_lines`` are a translated recipe's own lines; a line's is the one at its own ``line_index``,
    matched in ``original_language`` and joined with what the English line matched. A line without a
    ``line_index`` has none.
    """
    if original_lines is not None and original_language is None:
        raise ValueError("original_lines need their original_language")
    names = _names(table, language)
    originals = original_lines or ()
    original_names = _names(table, original_language) if original_language is not None else {}
    found: list[Candidate] = []
    for position, line in enumerate(lines):
        if line.kind != "ingredient":
            continue
        matches = _line_matches(line, language, names)
        own = line.line_index
        if original_language is not None and own is not None and own < len(originals):
            matches += _matches(originals[own], original_language, original_names)
        if not matches:
            continue
        concept_ids = {concept_id for match in matches for concept_id in match.concept_ids}
        found.append(
            Candidate(
                line_index=position,
                concept_ids=tuple(concept_id for concept_id in table.concepts if concept_id in concept_ids),
                matched_text=", ".join(dict.fromkeys(match.words for match in matches)),
                line_text=line.fallback_string or line.name,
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


def _line_matches(line: StructuredIngredient, language: str, names: dict[str, tuple[str, ...]]) -> list[_Match]:
    """The names in a line's ``name`` and ``fallback_string``.

    The fallback is the whole line, so what stands on its own there stays. ``name`` is taken from it, so a
    name matched there is left out where the fallback holds it inside a longer one.
    """
    whole = _matches(line.fallback_string, language, names)
    core = _matches(line.name, language, names)
    return [match for match in core if not any(_holds(other.name, match.name) for other in whole)] + whole


def _holds(longer: str, shorter: str) -> bool:
    """Whether ``shorter`` is some of the words of ``longer``."""
    return longer != shorter and re.search(rf"(?<!\w){re.escape(shorter)}(?!\w)", longer) is not None


def _matches(text: str, language: str, names: dict[str, tuple[str, ...]]) -> list[_Match]:
    """The names in ``text``, leaving out any that lies inside a longer one."""
    if not names:
        return []
    found = list(_pattern(tuple(names), language).finditer(fold(text, language)))
    spans = [(match.start(), match.end("plural")) for match in found]
    return [
        _Match(name=match["name"], words=match["name"] + match["plural"], concept_ids=names[match["name"]])
        for match, (start, end) in zip(found, spans)
        if not any(other <= start and end <= stop and stop - other > end - start for other, stop in spans)
    ]
