"""The conversion engine: what one recognised line becomes for a cook in another country.

``convert_line`` compares the source country's table entry with the target country's and works out the rule
each time; no rule is stored per pair of countries, and none is chained through a third. Changing an amount
is the work of the family's conversion, registered here by name (``register``) and found through the family's
``conversion`` key. An unconfirmed cell never changes an amount, and a source country read from the text alone
allows only ``rename``, ``rename_note`` and ``keep_note``.
"""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict

from recipeparser.core.measure_facts import same_amounts
from recipeparser.core.region.lines import cleared_facts, find_words, renamed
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
    """A conversion's answer: the line it becomes, any line it adds, and the note for the cook.

    ``new_line`` is ``None`` where the line stays as it is and only the note is added. ``general_note`` is the
    same advice with no figure worked out from the line (a ratio, or so much for each 100 g): it is the note
    where the source country does not allow an amount to change, so the note never suggests one.
    """

    new_line: StructuredIngredient | None
    added_line: StructuredIngredient | None
    note: str | None
    general_note: str


@dataclass(frozen=True)
class Refusal:
    """A conversion that will not change the amount; ``note`` tells the cook what to do, with the ratio."""

    note: str


@dataclass(frozen=True)
class ConversionInput:
    """What a family's conversion is given.

    ``target_name`` is the target concept's name for the cook's language and country, and the conversion
    returns its ``new_line`` already renamed to it. Where it is ``None`` the conversion still answers, and the
    engine keeps the line with the note of a ``Converted`` or a ``Refusal`` alike, using no line it returns.
    ``family`` is confirmed; a figure of its own is read through ``confirmed_figure``, and the conversion refuses
    where that gives ``None``. ``name_of`` gives another concept's name for the same cook, by its id, for a line
    the conversion adds; ``None`` where the cook's country has no confirmed cell that sells it, or it has no name
    for the cook.
    """

    line: StructuredIngredient
    source_concept: Concept
    target_concept: Concept
    source_entry: CountryEntry
    target_entry: CountryEntry
    family: Family
    uom_system: str
    target_name: str | None
    name_of: Callable[[str], str | None] = field(default=lambda concept_id: None, kw_only=True)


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


def _source_words(
    line: StructuredIngredient, concepts: Iterable[Concept], language: str, matched_text: str | None
) -> str | None:
    """The concepts' name in ``language`` that the line's ``fallback_string`` holds; ``None`` if it holds none.

    The names the prefilter matched (``matched_text``, folded, joined with ", ") are tried first, then the rest,
    longest first.
    """
    matched = {fold_name(word) for word in (matched_text or "").split(", ") if word}
    names = {name.text for concept in concepts for name in concept.names.get(language, ())}

    def matched_first(name: str) -> tuple[bool, int]:
        folded = fold_name(name)
        was_matched = any(word in (folded, folded + "s", folded + "es") for word in matched)
        return (not was_matched, -len(name))

    return find_words(line.fallback_string, sorted(names, key=matched_first), language)


def _midpoint(figure: Figure) -> float:
    value = figure.value
    return (value[0] + value[1]) / 2 if isinstance(value, tuple) else value


def _same(source: CountryEntry, target: CountryEntry, shared: Iterable[str]) -> bool:
    """Whether every shared figure is the same in both entries: then no tolerance is needed."""
    return all(source.figures[key].unit == target.figures[key].unit
               and source.figures[key].value == target.figures[key].value for key in shared)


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


def _keeps_amounts(was: StructuredIngredient, result: Converted) -> bool:
    """Whether a conversion left the amounts and units alone (or the line as it is) and added no line."""
    return result.added_line is None and (result.new_line is None or same_amounts(was, result.new_line))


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
    # The language the line is written in: its words are found, and replaced, in this language.
    line_language: str
    uom_system: str
    table: FoodTable
    line_index: int
    # The source's words in the line's fallback, or None where it does not hold them.
    written: str | None

    def with_family_note(self, note: str | None) -> str | None:
        """``note`` ending with the family's for a guarded concept, so it is never shown bare; else as it is."""
        family_note = self.family().note if self.concept.guard else None
        if family_note and (note is None or family_note not in note):
            return f"{note} {family_note}" if note else family_note
        return note

    def adjustment(self, kind: Kind, note: str | None, new_line: StructuredIngredient | None = None,
                   added_line: StructuredIngredient | None = None) -> Adjustment:
        """The adjustment for the line; a guarded concept's note always carries its family's."""
        note = self.with_family_note(note)
        return Adjustment(
            line_index=self.line_index,
            concept_id=self.concept.id,
            source_country=self.source_country,
            target_country=self.target_country,
            kind=kind,
            was=self.line.model_copy(deep=True),
            new_line=new_line,
            added_line=added_line,
            note=note,
            table_version=self.table.version,
        )

    def changed(self, kind: Kind, note: str | None, name: str, new_line: StructuredIngredient | None = None,
                added_line: StructuredIngredient | None = None) -> Adjustment:
        """The adjustment for a line that changes; kept where the line is written in another language than the cook's.

        A line in another language is never rewritten in part: it is kept with where the food is sold, as
        ``name`` (with the amount to use, where the conversion changed it), then ``note`` (the conversion's
        advice, in words).
        """
        if self.line_language != self.target_language and (new_line is not None or added_line is not None):
            sold = f"Sold in {self.target_country} as {name}."
            if new_line is not None and new_line.amount is not None and not same_amounts(self.line, new_line):
                unit = f" {new_line.unit}" if new_line.unit else ""
                sold = f"Sold in {self.target_country} as {name}: use {new_line.amount:g}{unit}."
            return self.kept(f"{sold} {note}" if note else sold)
        return self.adjustment(kind, note, new_line=new_line, added_line=added_line)

    def kept(self, note: str | None) -> Adjustment:
        """Kept with ``note`` (and, for a guarded concept, its family's)."""
        return self.adjustment("keep_note", note)

    def unchecked(self, countries: Iterable[str], *entries: CountryEntry | None) -> Adjustment:
        """Kept, saying first which countries' cells are not checked, then the first of the entries' notes."""
        note = next((entry.note for entry in entries if entry is not None and entry.note), None)
        unchecked = f"Not checked for {' and '.join(dict.fromkeys(countries))} yet."
        return self.kept(f"{unchecked} {note}" if note else unchecked)

    def says(self, name: str) -> bool:
        """Whether the line already calls the food ``name``: its own words, or the source country's name in the
        line's language."""
        said = self.written or target_name(self.concept, self.line_language, self.source_country)
        return said is not None and fold_name(said) == fold_name(name)

    def not_found(self, name: str) -> Adjustment:
        """Kept, not half-renamed: the line's text does not hold the source's words."""
        return self.kept(f"Sold in {self.target_country} as {name}.")

    def name_of(self, concept_id: str) -> str | None:
        """Another concept's name for the cook, for a line a conversion adds; a concept the table lacks is a fault.

        ``None`` unless the cook's country has a confirmed cell that sells it: an added line is never a product
        the table has not checked there.
        """
        concept = self.table.concept(concept_id)
        entry = concept.countries.get(self.target_country)
        if entry is None or entry.status != "confirmed" or not entry.sold:
            return None
        return target_name(concept, self.target_language, self.target_country)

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
        given = ConversionInput(self.line, self.concept, to, self.source_entry, to_entry, family, self.uom_system, name,
                                name_of=self.name_of)
        result = function(given)
        if isinstance(result, Refusal):
            return self.kept(result.note)
        if not self.source.allows_amounts:
            return self.renamed_only(name, to, result)
        if name is None:
            return self.kept(result.note)
        # A result that keeps the amounts and adds nothing is a rename, whatever the rule that led to it.
        shown: Kind = "rename_note" if _keeps_amounts(self.line, result) else kind
        return self.changed(shown, result.note, name, new_line=result.new_line, added_line=result.added_line)

    def renamed_only(self, name: str | None, to: Concept, result: Converted) -> Adjustment:
        """A country read from the text alone: a rename only, where the conversion is nothing more.

        Its note is the conversion's ``general_note``: no amount worked out from the line is ever said.
        """
        note = result.general_note
        if name is None or self.concept.guard or not _keeps_amounts(self.line, result):
            return self.kept(note)
        if self.says(name):
            return self.adjustment("rename_note", note)
        if self.written is None:
            return self.not_found(name)
        new_line = renamed(self.line, self.written, name, self.line_language)
        if to.id != self.concept.id:
            new_line = cleared_facts(new_line)
        return self.changed("rename_note", note, name, new_line=new_line)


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
    matched_text: str | None = None,
    line_language: str | None = None,
) -> Adjustment | None:
    """What ``line``, naming ``concept_id``, becomes for a cook in ``target_country``; ``None`` for no change.

    ``line_index`` is the line's position among the recipe's lines; ``matched_text`` is the words the
    prefilter matched in it (``Candidate.matched_text``), where it has them. ``line_language`` is the language
    the line is written in, where it is not ``target_language``: the source's words are found in it.
    """
    if source.country is None:
        return None
    named = table.concept(concept_id)
    first = named.countries.get(source.country)
    if first is None:
        return None
    written_in = line_language or target_language
    if not first.sold and first.use is not None and named.guard:
        return _not_sold_at_source(line, named, source, source.country, first, target_country, target_language,
                                   written_in, uom_system, table, line_index, matched_text)
    # The source country's own product: a cook there writing a name it does not sell means what it does. Only for
    # a concept that is not guarded: a guarded one is a product of another strength, never a same-amount synonym.
    concept = table.concept(first.use) if not first.sold and first.use is not None else named
    source_entry = concept.countries.get(source.country)
    if source_entry is None:
        return None
    target_entry = concept.countries.get(target_country)
    if target_entry is None:
        return None
    written = _source_words(line, (named, concept), written_in, matched_text)
    case = _Case(line, concept, source, source.country, source_entry, target_country, target_language, written_in,
                 uom_system, table, line_index, written)
    cells = ((source.country, first), (source.country, source_entry), (target_country, target_entry))
    unchecked = [country for country, entry in cells if entry.status != "confirmed"]
    if unchecked:
        return case.unchecked(unchecked, target_entry)
    if target_entry.sold:
        return _sold(case, target_entry)
    if target_entry.use is None:
        return case.kept(target_entry.note)
    use = table.concept(target_entry.use)
    use_entry = use.countries.get(target_country)
    if use_entry is None or use_entry.status != "confirmed" or not use_entry.sold:
        # No second hop: what the target sells instead must be sold there and checked.
        return case.unchecked((target_country,), target_entry, use_entry)
    return case.converted("convert", use, use_entry)


def _not_sold_at_source(
    line: StructuredIngredient,
    named: Concept,
    source: SourceCountry,
    source_country: str,
    first: CountryEntry,
    target_country: str,
    target_language: str,
    written_in: str,
    uom_system: str,
    table: FoodTable,
    line_index: int,
    matched_text: str | None,
) -> Adjustment:
    """A guarded line naming a product its source country does not sell: kept as written, with a note.

    Reading it as the product the source country sells instead would change its strength with no conversion
    (a German recipe's "Prague Powder #1" read as Nitritpökelsalz), so no amount and no name changes.
    """
    written = _source_words(line, (named,), written_in, matched_text)
    case = _Case(line, named, source, source_country, first, target_country, target_language, written_in,
                 uom_system, table, line_index, written)
    if first.status != "confirmed":
        return case.unchecked((source_country,))
    return case.kept(f"{written or named.label}: not sold in {source_country}; kept as written.")


def _sold(case: _Case, target_entry: CountryEntry) -> Adjustment | None:
    """The target sells the same product: adjust it beyond the family's tolerance, else rename it.

    The family's status is read only where the figures differ and its tolerance is needed.
    """
    shared = [key for key in case.source_entry.figures if key in target_entry.figures]
    if shared and not _same(case.source_entry, target_entry, shared):
        family = case.family()
        if family.status != "confirmed":
            return case.kept(f"The {family.name} figures are not checked yet.")
        if not _within(family, case.source_entry, target_entry, shared):
            return case.converted("adjust", case.concept, target_entry)
    name = target_name(case.concept, case.target_language, case.target_country)
    # A guarded concept is always shown with a note: its entry's, else its family's.
    note = target_entry.note or (case.family().note if case.concept.guard else None)
    if name is None or case.says(name):
        # Unchanged, it is shown only with a note something backs: its entry's own, or its family's where a cell
        # has a figure. With no figure on either side the family's note ("they differ") would rest on nothing.
        backed = target_entry.note is not None or bool(case.source_entry.figures or target_entry.figures)
        return case.adjustment("rename_note", note) if case.concept.guard and backed else None
    if case.written is None:
        return case.not_found(name)
    new_line = renamed(case.line, case.written, name, case.line_language)
    kind: Kind = "rename_note" if note else "rename"
    return case.changed(kind, note, name, new_line=new_line)
