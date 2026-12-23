"""The families' conversions: what a line of one product becomes as another, with a note for the cook.

Each is filed with the engine (``convert.register``) under its family's ``conversion`` key. Each returns the
line renamed to ``ConversionInput.target_name``, or refuses, and the engine keeps the line with the refusal's
note, which gives the ratio. A family's own figure is read only through ``confirmed_figure``; where that gives
nothing, the conversion refuses. An amount these cannot read is never guessed, and no unit's size is held
here (``config/architecture/ARCHITECTURE.md``, *No unit sizes*): a spoon becomes grams only through a food's
own figure, and a tablespoon, a cup or a kilogram is refused rather than counted in teaspoons or grams.

A line whose amount changes is written anew, ``fallback_string`` included: the old amount next to the new
product's name would be the wrong dose.
"""
import math

from recipeparser.core.region.convert import ConversionInput, Converted, Refusal, confirmed_figure, register
from recipeparser.core.region.lines import cleared_facts, find_words, renamed, restated, scaled
from recipeparser.core.region.table import CountryEntry, Figure
from recipeparser.core.unit_kinds import kind as unit_kind
from recipeparser.exceptions import FoodTableError
from recipeparser.models import StructuredIngredient

_TEASPOONS = frozenset({"tsp", "tsps", "teaspoon", "teaspoons"})
_GRAMS = frozenset({"g", "gm", "gms", "gram", "grams"})
# The words a count of gelatine leaves may carry in its unit ("4 sheets"); no unit at all is a count too.
_LEAVES = frozenset({"leaf", "leaves", "sheet", "sheets", "blatt"})


def _figures(value: float) -> str:
    """``value`` to three significant figures, with no trailing zeros: 12.5, 0.08, 57.5."""
    if value == 0:
        return "0"
    return f"{round(value, 2 - math.floor(math.log10(abs(value)))):g}"


def _word(unit: str | None) -> str:
    return (unit or "").strip().lower().rstrip(".")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _value(figure: Figure, key: str, unit: str, owner: str) -> float:
    """A figure's value, the midpoint of a range; a figure in another unit is a fault in the table."""
    if figure.unit != unit:
        raise FoodTableError(f"{owner}: figure {key} is in {figure.unit}, where the conversion reads {unit}")
    value = figure.value
    return (value[0] + value[1]) / 2 if isinstance(value, tuple) else value


def _target(given: ConversionInput) -> str:
    return given.target_name or given.target_concept.label


def _source(given: ConversionInput) -> str:
    return given.line.name.strip() or given.source_concept.label


def _text(line: StructuredIngredient, name: str) -> str:
    """The line's text written from its amount, unit and ``name``: "62.5 g Nitritpökelsalz"."""
    parts = [f"{line.amount:g}"] if line.amount is not None else []
    if line.unit:
        parts.append(line.unit)
    return " ".join([*parts, name])


def _written_anew(line: StructuredIngredient, name: str) -> StructuredIngredient:
    """``line``, whose amount or unit changed, named ``name`` and with its text written from its figures."""
    return line.model_copy(update={"name": name, "fallback_string": _text(line, name)})


def _renamed(given: ConversionInput) -> StructuredIngredient:
    """The line with its amount kept and its food renamed; another product's facts are worked out again.

    The source's words are found in the text by the source concept's names in every language and by the
    line's own name, longest first; a text that holds none of them is written anew from the line's figures.
    """
    line = given.line
    name = _target(given)
    languages = list(given.source_concept.names) or ["en"]
    words = [(entry.text, language) for language, names in given.source_concept.names.items() for entry in names]
    words += [(line.name, language) for language in languages if line.name.strip()]
    for text, language in sorted(words, key=lambda pair: -len(pair[0])):
        if find_words(line.fallback_string, [text], language):
            new_line = renamed(line, text, name, language)
            break
    else:
        new_line = line.model_copy(update={"name": name, "fallback_string": _text(line, name)})
    return new_line if given.target_concept.id == given.source_concept.id else cleared_facts(new_line)


# Curing salt -------------------------------------------------------------------------------------------------


def _nitrite(entry: CountryEntry, owner: str) -> tuple[float, str] | None:
    """The entry's nitrite content, a range's midpoint, and how the note states it; ``None`` where it has none."""
    figure = entry.figures.get("nitrite_pct")
    if figure is None:
        return None
    value = _value(figure, "nitrite_pct", "pct", owner)
    if value <= 0:
        raise FoodTableError(f"{owner}: a curing salt's nitrite_pct must be above 0, not {value}")
    if isinstance(figure.value, tuple):
        low, high = figure.value
        midpoint = f"its midpoint, {_figures(value)} %, is used"
        return value, f"{_figures(low)}–{_figures(high)} % nitrite (a legal range; {midpoint})"
    return value, f"{_figures(value)} % nitrite"


@register("curing_salt")
def curing_salt(given: ConversionInput) -> Converted | Refusal:
    """Scale by the ratio of nitrite contents; say how the recipe's other salt changes where the dose differs.

    A US cure (Prague Powder #1) is dosed apart from the recipe's salt; an EU nitrite curing salt is the whole
    salt dose. Going from one to the other, the note says how much to take from or add to the recipe's other
    salt, and no line is added or changed for it. A weighed amount keeps its unit; teaspoons become grams by the
    family's ``cure_g_per_tsp``; anything else, no amount, or a heading is refused with the ratio.
    """
    line, target, source = given.line, _target(given), _source(given)
    here = _nitrite(given.source_entry, given.source_concept.id)
    there = _nitrite(given.target_entry, given.target_concept.id)
    if here is None or there is None:
        missing = source if here is None else target
        return Refusal(f"The nitrite content of {missing} is not in the table, so how much {target} to use for "
                       f"{source} cannot be worked out: follow the dose on the {target} packet.")
    factor = here[0] / there[0]
    if factor >= 1:
        ratio = f"Use about {_figures(factor)} times as much {target} as {source}"
    else:
        ratio = f"Use about 1 part {target} for every {_figures(1 / factor)} parts {source}"
    said = f"{ratio}: {target} holds {there[1]}, {source} {here[1]}."
    amount = line.amount
    if line.kind == "heading" or amount is None or amount <= 0:
        return Refusal(f"{said} The line gives no amount, so it is kept as written.")
    spoon = ""
    if unit_kind(line.unit) == "weight":
        weighed, before = line, amount
    elif _word(line.unit) in _TEASPOONS:
        per_tsp = confirmed_figure(given.family, "cure_g_per_tsp")
        if per_tsp is None:
            return Refusal(f"{said} The weight of a teaspoon of curing salt is not checked: weigh it to convert it.")
        grams = _value(per_tsp, "cure_g_per_tsp", "g/tsp", given.family.name)
        before = amount * grams
        weighed = restated(line, before, "g")
        spoon = f" The {_figures(amount)} {line.unit} is weighed at {_figures(grams)} g a teaspoon."
    else:
        return Refusal(f"{said} An amount in {line.unit or 'no unit'} is not converted: weigh it to convert it.")
    whole = confirmed_figure(given.family, "whole_salt_max_nitrite_pct")
    if whole is None:
        return Refusal(f"{said} Whether either is used as the recipe's whole salt is not checked, so the amount "
                       "is kept.")
    most = _value(whole, "whole_salt_max_nitrite_pct", "pct", given.family.name)
    new_line = _written_anew(scaled(weighed, factor), target)
    change = f"{_figures(abs(before * factor - before))} {new_line.unit}"
    salt = ""
    if here[0] > most >= there[0]:
        salt = (f" {_capital(target)} is the whole salt dose: reduce the recipe's other salt by about {change}, "
                "the amount this adds. That line is not changed here.")
    elif there[0] > most >= here[0]:
        salt = (f" {_capital(source)} was the recipe's salt as well as its cure: add about {change} of plain "
                "salt. No line is added for it.")
    return Converted(new_line=new_line, added_line=None, note=f"{said}{spoon}{salt}")


# Cream -------------------------------------------------------------------------------------------------------


@register("cream")
def cream(given: ConversionInput) -> Converted | Refusal:
    """Rename, never changing the amount, with a note on whipping and boiling: the target's own, else its fat."""
    target, source = _target(given), _source(given)
    if given.line.kind == "heading":
        return Refusal(f"Use {target} for {source}.")
    note = given.target_entry.note
    if not note:
        here = given.source_entry.figures.get("fat_pct")
        there = given.target_entry.figures.get("fat_pct")
        check = "check how it whips, and whether it boils without splitting."
        if here is not None and there is not None:
            fat_here = _value(here, "fat_pct", "pct", given.source_concept.id)
            fat_there = _value(there, "fat_pct", "pct", given.target_concept.id)
            note = (f"{_capital(target)} has about {_figures(fat_there)} % fat against {_figures(fat_here)} % in "
                    f"{source}: {check}")
        else:
            note = f"{_capital(target)} is used for {source}: {check}"
    return Converted(new_line=_renamed(given), added_line=None, note=note)


# Gelatine ----------------------------------------------------------------------------------------------------


def _sheet_g(given: ConversionInput, entry: CountryEntry, owner: str) -> float | None:
    """A leaf's weight: the entry's own, else the family's; ``None`` where neither is there and checked."""
    figure = entry.figures.get("sheet_g")
    if figure is not None:
        return _value(figure, "sheet_g", "g", owner)
    family_figure = confirmed_figure(given.family, "sheet_g")
    return None if family_figure is None else _value(family_figure, "sheet_g", "g", given.family.name)


def _half_leaves(leaves: float) -> float:
    """``leaves`` to the nearest half leaf, halves rounded up, and never less than half a leaf."""
    return max(0.5, math.floor(leaves * 2 + 0.5) / 2)


def _leaves(count: float) -> str:
    return f"{count:g} {'leaf' if count == 1 else 'leaves'}"


@register("gelatine")
def gelatine(given: ConversionInput) -> Converted | Refusal:
    """Leaves to powder and back by a leaf's weight, and leaves of one weight to another, to the half leaf.

    A leaf's weight is the leaf entry's ``sheet_g``, else the family's figure. Leaves are counted (no unit, or
    "leaves" or "sheets"); powder becomes leaves only from grams. A weighed line keeps its weight. Anything
    else, or a heading, is refused with the leaf's weight.
    """
    line, target, source = given.line, _target(given), _source(given)
    from_leaf = "sheet_g" in given.source_concept.properties
    to_leaf = "sheet_g" in given.target_concept.properties
    per_source = _sheet_g(given, given.source_entry, given.source_concept.id) if from_leaf else None
    per_target = _sheet_g(given, given.target_entry, given.target_concept.id) if to_leaf else None
    if (from_leaf and per_source is None) or (to_leaf and per_target is None):
        leaf = source if from_leaf and per_source is None else target
        return Refusal(f"The weight of a leaf of {leaf} is not checked, so the line is kept as written: weigh the "
                       f"gelatine and use the same weight of {target}.")
    if line.kind == "heading":
        return Refusal(f"Use {target} for {source}.")
    amount = line.amount if line.amount is not None and line.amount > 0 else None
    weighed = amount is not None and unit_kind(line.unit) == "weight"
    counted = amount is not None and (line.unit is None or _word(line.unit) in _LEAVES)
    if weighed and (from_leaf or not to_leaf):
        return Converted(new_line=_renamed(given), added_line=None, note=f"Use the same weight of {target}.")
    if amount is not None and counted and per_source is not None:
        each = (f"{_figures(amount)} leaves at {_figures(per_source)} g each weigh "
                f"{_figures(amount * per_source)} g")
        if per_target is None:
            new_line = _written_anew(scaled(restated(line, amount, "g"), per_source), target)
            return Converted(new_line=new_line, added_line=None, note=f"{each}: use that weight of {target}.")
        leaves = amount * per_source / per_target
        new_line = _written_anew(restated(line, _half_leaves(leaves), line.unit), target)
        note = (f"{each}: about {_figures(leaves)} leaves at {_figures(per_target)} g each, so "
                f"{_leaves(_half_leaves(leaves))}.")
        return Converted(new_line=new_line, added_line=None, note=note)
    if amount is not None and weighed and per_source is None and per_target is not None \
            and _word(line.unit) in _GRAMS:
        leaves = amount / per_target
        new_line = _written_anew(restated(line, _half_leaves(leaves), None), target)
        note = (f"{_figures(amount)} g of {source} is about {_figures(leaves)} leaves at {_figures(per_target)} g "
                f"each, so {_leaves(_half_leaves(leaves))} of {target}.")
        return Converted(new_line=new_line, added_line=None, note=note)
    per = per_source if per_source is not None else per_target
    if per is None:
        # Powder to powder: no leaf to weigh, and the engine calls this only where the figures differ.
        return Converted(new_line=_renamed(given), added_line=None, note=f"Use the same weight of {target}.")
    return Refusal(f"Leaves weigh about {_figures(per)} g each: weigh the gelatine, and use 1 leaf for each "
                   f"{_figures(per)} g, or {_figures(per)} g of powder for each leaf.")
