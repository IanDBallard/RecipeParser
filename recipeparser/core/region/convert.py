"""The conversion engine: what one recognised line becomes for a cook in another country.

``convert_line`` compares the source country's table entry with the target country's and works out the rule
each time; no rule is stored per pair of countries, and none is chained through a third. Changing an amount
is the work of the family's conversion, registered here by name (``register``) and found through the family's
``conversion`` key. An unconfirmed cell never changes an amount, and a source country read from the text alone
allows only ``rename``, ``rename_note`` and ``keep_note``.
"""
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

from recipeparser.core.region.lines import renamed
from recipeparser.core.region.source import SourceCountry
from recipeparser.core.region.table import Concept, CountryEntry, Family, FamilyFigure, Figure, FoodTable, fold_name
from recipeparser.exceptions import FoodTableError, RegionConversionError
from recipeparser.models import StructuredIngredient

Kind = Literal["rename", "rename_note", "adjust", "convert", "keep_note"]
KINDS: tuple[str, ...] = get_args(Kind)


class Adjustment(BaseModel):
    """One line the step changed, added to or annotated; ``was`` is the whole line as it came, to restore it."""

    model_config = ConfigDict(frozen=True)

    line_index: int
    concept_id: str
    source_country: str
    target_country: str
    kind: Kind
    was: StructuredIngredient
    new_line: StructuredIngredient | None
    added_line: StructuredIngredient | None
    note: str | None
    table_version: str


@dataclass(frozen=True)
class Converted:
    """A conversion's answer: the line it becomes, any line it adds, and the note for the cook."""

    new_line: StructuredIngredient | None
    added_line: StructuredIngredient | None
    note: str | None


@dataclass(frozen=True)
class Refusal:
    """A conversion that will not change the amount; ``note`` tells the cook what to do, with the ratio."""

    note: str


@dataclass(frozen=True)
class ConversionInput:
    """What a family's conversion is given.

    ``target_name`` is the target concept's name for the cook's language and country, and the conversion
    returns its ``new_line`` already renamed to it. Where it is ``None`` the engine keeps the line with the
    conversion's note and uses no line the conversion returns. ``family`` is confirmed; a figure of its own
    is read through ``confirmed_figure``, and the conversion refuses where that gives ``None``.
    """

    line: StructuredIngredient
    source_concept: Concept
    target_concept: Concept
    source_entry: CountryEntry
    target_entry: CountryEntry
    family: Family
    uom_system: str
    target_name: str | None


ConversionFn = Callable[[ConversionInput], Converted | Refusal]
CONVERSION_FUNCTIONS: dict[str, ConversionFn] = {}


def register(name: str) -> Callable[[ConversionFn], ConversionFn]:
    """File a conversion under ``name``, the value of a family's ``conversion`` key; a name is filed once."""

    def filed(function: ConversionFn) -> ConversionFn:
        if name in CONVERSION_FUNCTIONS:
            raise RegionConversionError(f"the conversion {name} is registered twice")
        CONVERSION_FUNCTIONS[name] = function
        return function

    return filed


def confirmed_figure(family: Family, key: str) -> FamilyFigure | None:
    """The family's figure ``key`` where the owner has confirmed it; ``None`` where it is missing or not."""
    figure = family.figures.get(key)
    return figure if figure is not None and figure.status == "confirmed" else None


def target_name(concept: Concept, language: str, country: str) -> str | None:
    """The concept's name for a cook in ``country`` writing ``language``.

    The first name, not only recognised, whose regions include the country; else the first with no regions.
    """
    names = [name for name in concept.names.get(language, ()) if not name.recognise_only]
    for name in names:
        if country in name.regions:
            return name.text
    return next((name.text for name in names if not name.regions), None)


def _written_name(line: StructuredIngredient, concepts: Iterable[Concept]) -> str:
    """The longest of the concepts' names the line holds, in any language; the line's ``name`` if none."""
    texts = (fold_name(line.name), fold_name(line.fallback_string))
    names = sorted({name.text for concept in concepts for names in concept.names.values() for name in names},
                   key=len, reverse=True)
    for name in names:
        pattern = re.compile(rf"(?<!\w){re.escape(fold_name(name))}")
        if any(pattern.search(text) for text in texts):
            return name
    return line.name


def _midpoint(figure: Figure) -> float:
    value = figure.value
    return (value[0] + value[1]) / 2 if isinstance(value, tuple) else value


def _within(family: Family, source: CountryEntry, target: CountryEntry, shared: Iterable[str]) -> bool:
    """Whether every shared figure differs by no more than the family's tolerance for it.

    A figure with no tolerance, or in another unit, counts as beyond.
    """
    for key in shared:
        tolerance = family.tolerance.get(key)
        here, there = source.figures[key], target.figures[key]
        if tolerance is None or here.unit != there.unit or abs(_midpoint(here) - _midpoint(there)) > tolerance:
            return False
    return True


@dataclass(frozen=True)
class _Case:
    """One line's facts, fixed once the source country's own product is known."""

    line: StructuredIngredient
    concept: Concept
    source: SourceCountry
    source_country: str
    source_entry: CountryEntry
    target_country: str
    target_language: str
    uom_system: str
    table: FoodTable
    line_index: int
    written: str

    def adjustment(self, kind: Kind, note: str | None, new_line: StructuredIngredient | None = None,
                   added_line: StructuredIngredient | None = None) -> Adjustment:
        return Adjustment(
            line_index=self.line_index,
            concept_id=self.concept.id,
            source_country=self.source_country,
            target_country=self.target_country,
            kind=kind,
            was=self.line,
            new_line=new_line,
            added_line=added_line,
            note=note,
            table_version=self.table.version,
        )

    def kept(self, note: str | None) -> Adjustment:
        return self.adjustment("keep_note", note)

    def unchecked(self, *entries: CountryEntry | None) -> Adjustment:
        """Kept with the first of the entries' notes, or a note that the target is not checked."""
        note = next((entry.note for entry in entries if entry is not None and entry.note), None)
        return self.kept(note or f"Not checked for {self.target_country} yet.")

    def renamed_to(self, name: str) -> StructuredIngredient | None:
        """The line renamed to ``name``; ``None`` where it already says it."""
        if fold_name(name) == fold_name(self.written):
            return None
        return renamed(self.line, self.written, name)

    def family(self) -> Family:
        if self.concept.family is None:
            raise FoodTableError(f"{self.concept.id}: converting it needs a family")
        return self.table.families[self.concept.family]

    def converted(self, kind: Literal["adjust", "convert"], to: Concept, to_entry: CountryEntry) -> Adjustment:
        """The family's conversion to ``to``, kept to a rename where the amount may not change."""
        family = self.family()
        if family.status != "confirmed":
            return self.kept(f"The {family.name} conversion is not checked yet.")
        function = CONVERSION_FUNCTIONS.get(family.conversion)
        if function is None:
            raise RegionConversionError(
                f"family {family.name} names the conversion {family.conversion}, which is not registered"
            )
        name = target_name(to, self.target_language, self.target_country)
        given = ConversionInput(self.line, self.concept, to, self.source_entry, to_entry, family, self.uom_system, name)
        result = function(given)
        if isinstance(result, Refusal):
            return self.kept(result.note)
        if name is None:
            return self.kept(result.note)
        if not self.source.allows_amounts:
            return self.adjustment("rename_note", result.note, new_line=self.renamed_to(name))
        return self.adjustment(kind, result.note, new_line=result.new_line, added_line=result.added_line)


def convert_line(
    line: StructuredIngredient,
    concept_id: str,
    source: SourceCountry,
    target_country: str,
    target_language: str,
    uom_system: str,
    table: FoodTable,
    *,
    line_index: int,
) -> Adjustment | None:
    """What ``line``, naming ``concept_id``, becomes for a cook in ``target_country``; ``None`` for no change.

    ``line_index`` is the line's position among the recipe's lines.
    """
    if source.country is None:
        return None
    named = table.concept(concept_id)
    first = named.countries.get(source.country)
    if first is None:
        return None
    # The source country's own product: a cook there writing a name it does not sell means what it does.
    concept = table.concept(first.use) if not first.sold and first.use is not None else named
    source_entry = concept.countries.get(source.country)
    if source_entry is None:
        return None
    target_entry = concept.countries.get(target_country)
    if target_entry is None:
        return None
    written = _written_name(line, (named, concept))
    case = _Case(line, concept, source, source.country, source_entry, target_country, target_language, uom_system,
                 table, line_index, written)
    if any(entry.status != "confirmed" for entry in (first, source_entry, target_entry)):
        return case.unchecked(target_entry)
    if target_entry.sold:
        return _sold(case, target_entry)
    if target_entry.use is None:
        return case.kept(target_entry.note)
    use = table.concept(target_entry.use)
    use_entry = use.countries.get(target_country)
    if use_entry is None or use_entry.status != "confirmed" or not use_entry.sold:
        # No second hop: what the target sells instead must be sold there and checked.
        return case.unchecked(target_entry, use_entry)
    return case.converted("convert", use, use_entry)


def _sold(case: _Case, target_entry: CountryEntry) -> Adjustment | None:
    """The target sells the same product: adjust it beyond the family's tolerance, else rename it."""
    shared = [key for key in case.source_entry.figures if key in target_entry.figures]
    if shared:
        family = case.family()
        if family.status != "confirmed":
            return case.kept(f"The {family.name} figures are not checked yet.")
        if not _within(family, case.source_entry, target_entry, shared):
            return case.converted("adjust", case.concept, target_entry)
    name = target_name(case.concept, case.target_language, case.target_country)
    new_line = case.renamed_to(name) if name is not None else None
    if new_line is None:
        return case.adjustment("rename_note", target_entry.note) if case.concept.guard else None
    kind: Kind = "rename_note" if case.concept.guard or target_entry.note else "rename"
    return case.adjustment(kind, target_entry.note, new_line=new_line)
