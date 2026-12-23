"""The families' conversions: what a line of one product becomes as another, with a note for the cook.

Each is filed with the engine (``convert.register``) under its family's ``conversion`` key. Each returns the
line renamed to ``ConversionInput.target_name``, or refuses, and the engine keeps the line with the refusal's
note, which gives the ratio. A family's own figure is read only through ``confirmed_figure``; where that gives
nothing, the conversion refuses. An amount these cannot read is never guessed, and no unit's size is held
here (``config/architecture/ARCHITECTURE.md``, *No unit sizes*): a spoon becomes grams only through a food's
own figure, and a tablespoon, a cup or a kilogram is refused rather than counted in teaspoons or grams.

A line whose amount changes is written anew, ``fallback_string`` included: the old amount next to the new
product's name would be the wrong dose.

Every ``Converted`` also carries a ``general_note``: the same advice as a ratio, or so much for each 100 g, with
no figure worked out from the line. The engine shows it where the source country allows no amount to change.
"""
import math

from recipeparser.core.region.convert import ConversionInput, Converted, Refusal, confirmed_figure, register
from recipeparser.core.region.lines import cleared_facts, find_words, line_density, renamed, restated, scaled
from recipeparser.core.region.table import Concept, CountryEntry, Figure, fold_name
from recipeparser.core.unit_kinds import kind as unit_kind
from recipeparser.exceptions import FoodTableError, RegionConversionError
from recipeparser.models import StructuredIngredient

_TEASPOONS = frozenset({"tsp", "tsps", "teaspoon", "teaspoons"})
_GRAMS = frozenset({"g", "gm", "gms", "gram", "grams"})
# The words a count of gelatine leaves may carry in its unit ("4 sheets"); no unit at all is a count too.
_LEAVES = frozenset({"leaf", "leaves", "sheet", "sheets", "blatt"})
# The last word of a name that writes one leaf ("gelatine leaf"), not many.
_ONE_LEAF = frozenset({"leaf", "sheet", "blatt"})


def _figures(value: float) -> str:
    """``value`` to three significant figures, with no trailing zeros: 12.5, 0.08, 57.5."""
    if value == 0:
        return "0"
    return f"{round(value, 2 - math.floor(math.log10(abs(value)))):g}"


def _word(unit: str | None) -> str:
    return (unit or "").strip().lower().rstrip(".")


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def _ratio(factor: float, target: str, source: str) -> str:
    """How much of ``target`` to use for ``source``, for a factor of ``factor``, as the cook is told it."""
    if factor >= 1:
        return f"Use about {_figures(factor)} times as much {target} as {source}"
    return f"Use about 1 part {target} for every {_figures(1 / factor)} parts {source}"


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


def _renamed(given: ConversionInput, name: str | None = None, *, clear: bool = False) -> StructuredIngredient | None:
    """The line with its amount kept and its food renamed to ``name`` (else the target's); ``None`` for no change.

    The source's words are found in the text by the source concept's names in every language and by the
    line's own name, longest first; a text that holds none of them is written anew from the line's figures.
    Another product's facts, or any where ``clear`` is set, are worked out again.
    """
    line = given.line
    name = name or _target(given)
    languages = list(given.source_concept.names) or ["en"]
    words = [(entry.text, language) for language, names in given.source_concept.names.items() for entry in names]
    words += [(line.name, language) for language in languages if line.name.strip()]
    for text, language in sorted(words, key=lambda pair: -len(pair[0])):
        if find_words(line.fallback_string, [text], language):
            new_line = renamed(line, text, name, language)
            break
    else:
        new_line = line.model_copy(update={"name": name, "fallback_string": _text(line, name)})
    if clear or given.target_concept.id != given.source_concept.id:
        new_line = cleared_facts(new_line)
    return None if new_line == line else new_line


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
    said = f"{_ratio(factor, target, source)}: {target} holds {there[1]}, {source} {here[1]}."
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
    salt = general_salt = ""
    if here[0] > most >= there[0]:
        salt = (f" {_capital(target)} is the whole salt dose: reduce the recipe's other salt by about {change}, "
                "the amount this adds. That line is not changed here.")
        general_salt = (f" {_capital(target)} is the whole salt dose: reduce the recipe's other salt by the salt it "
                        "adds.")
    elif there[0] > most >= here[0]:
        salt = (f" {_capital(source)} was the recipe's salt as well as its cure: add about {change} of plain "
                "salt. No line is added for it.")
        general_salt = f" {_capital(source)} was the recipe's salt as well as its cure: add plain salt for it."
    return Converted(new_line=new_line, added_line=None, note=f"{said}{spoon}{salt}",
                     general_note=f"{said}{general_salt}")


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
    return Converted(new_line=_renamed(given), added_line=None, note=note, general_note=note)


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
    """``count`` leaves as said: "1 leaf", "2.5 leaves"."""
    said = _figures(count) if count != int(count) or count < 1 else f"{count:g}"
    return f"{said} {'leaf' if said == '1' else 'leaves'}"


def _weigh(count: float) -> str:
    """The verb for ``count`` of something that weighs: "0.5 cup weighs", "1 cup weighs", "2 cups weigh"."""
    return "weighs" if count <= 1 else "weigh"


def _singular(concept: Concept, name: str) -> str | None:
    """The concept's name for one leaf ("gelatine leaf") beside ``name``; ``None`` where it has none.

    The singular is a name of the concept in the same language and regions as ``name``, not only recognised,
    whose last word is a single leaf.
    """
    for names in concept.names.values():
        chosen = next((entry for entry in names if entry.text == name), None)
        if chosen is None:
            continue
        for entry in names:
            words = fold_name(entry.text).split()
            if not entry.recognise_only and entry.regions == chosen.regions and words and words[-1] in _ONE_LEAF:
                return entry.text
    return None


def _says_leaves(name: str) -> bool:
    """Whether ``name`` already says it is leaves ("gelatine leaves"), so "leaves of" it would say it twice."""
    words = fold_name(name).split()
    return bool(words) and words[-1] in _LEAVES


def _leaf_name(given: ConversionInput, count: float) -> str:
    """The target's name for ``count`` leaves: for one, its singular name where it has one."""
    name = _target(given)
    return (_singular(given.target_concept, name) or name) if count == 1 else name


def _a_leaf_of(concept: Concept, name: str) -> str:
    """One leaf of ``name``: "a leaf of Blattgelatine", "a gelatine leaf", never "a leaf of gelatine leaves"."""
    if not _says_leaves(name):
        return f"a leaf of {name}"
    single = _singular(concept, name)
    return f"a {single}" if single else f"one of the {name}"


def _count_of(given: ConversionInput, count: float) -> str:
    """``count`` leaves of the target: "2 leaves of Blattgelatine", "2 gelatine leaves", "1 gelatine leaf".

    One of a name that says "leaves" and has no singular is "one of the …", as in ``_a_leaf_of``.
    """
    target = _target(given)
    if not _says_leaves(target):
        return f"{_leaves(count)} of {target}"
    if count == 1 and _singular(given.target_concept, target) is None:
        return f"one of the {target}"
    return f"{count:g} {_leaf_name(given, count)}"


@register("gelatine")
def gelatine(given: ConversionInput) -> Converted | Refusal:
    """Leaves to powder and back by a leaf's weight, to the half leaf; leaves to leaves keep their count.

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
        unchecked = from_leaf and per_source is None
        leaf = _a_leaf_of(given.source_concept if unchecked else given.target_concept, source if unchecked else target)
        return Refusal(f"The weight of {leaf} is not checked, so the line is kept as written: weigh the "
                       f"gelatine and use the same weight of {target}.")
    if line.kind == "heading":
        return Refusal(f"Use {target} for {source}.")
    amount = line.amount if line.amount is not None and line.amount > 0 else None
    weighed = amount is not None and unit_kind(line.unit) == "weight"
    counted = amount is not None and (line.unit is None or _word(line.unit) in _LEAVES)
    if weighed and (from_leaf or not to_leaf):
        same = f"Use the same weight of {target}."
        return Converted(new_line=_renamed(given), added_line=None, note=same, general_note=same)
    if amount is not None and counted and per_source is not None:
        if per_target is not None:
            # Leaf to leaf keeps the count: a leaf of any grade is made to set about the same liquid.
            note = (f"Use the same {_leaves(amount)}: a leaf weighs about {_figures(per_target)} g here against "
                    f"{_figures(per_source)} g in the recipe.")
            # The local leaf weighs differently: its facts are worked out again.
            general = (f"Use the same number of leaves: a leaf weighs about {_figures(per_target)} g here against "
                       f"{_figures(per_source)} g in the recipe.")
            return Converted(new_line=_renamed(given, _leaf_name(given, amount), clear=True), added_line=None,
                             note=note, general_note=general)
        new_line = _written_anew(scaled(restated(line, amount, "g"), per_source), target)
        note = (f"{_leaves(amount)} at {_figures(per_source)} g each {_weigh(amount)} "
                f"{_figures(amount * per_source)} g: "
                f"use that weight of {target}.")
        general = (f"A leaf weighs about {_figures(per_source)} g: use {_figures(per_source)} g of {target} for each "
                   "leaf.")
        return Converted(new_line=new_line, added_line=None, note=note, general_note=general)
    if amount is not None and weighed and per_source is None and per_target is not None \
            and _word(line.unit) in _GRAMS:
        leaves = amount / per_target
        new_line = _written_anew(restated(line, _half_leaves(leaves), None), _leaf_name(given, _half_leaves(leaves)))
        note = (f"{_figures(amount)} g of {source} is about {_leaves(leaves)} at {_figures(per_target)} g "
                f"each, so {_count_of(given, _half_leaves(leaves))}.")
        general = (f"{_capital(_a_leaf_of(given.target_concept, target))} weighs about {_figures(per_target)} g: "
                   "use 1 leaf for each "
                   f"{_figures(per_target)} g.")
        return Converted(new_line=new_line, added_line=None, note=note, general_note=general)
    per = per_source if per_source is not None else per_target
    if per is None:
        # Powder to powder: no leaf to weigh, and the engine calls this only where the figures differ.
        same = f"Use the same weight of {target}."
        return Converted(new_line=_renamed(given), added_line=None, note=same, general_note=same)
    return Refusal(f"Leaves weigh about {_figures(per)} g each: weigh the gelatine, and use 1 leaf for each "
                   f"{_figures(per)} g, or {_figures(per)} g of powder for each leaf.")


# Flour -------------------------------------------------------------------------------------------------------

# A flour that carries a raising agent lists its strength among its properties.
_RAISING = "co2_pct"
# The concept a raising flour's added line is: its name is the cook's.
_BAKING_POWDER = "cay:baking-powder"
_CUPS = frozenset({"cup", "cups", "c"})
_MILLILITRES = frozenset({"ml", "mls", "millilitre", "millilitres", "milliliter", "milliliters"})
# The measuring systems an added line is written in spoons, and those it is written in grams.
_SPOON_SYSTEMS = frozenset({"US", "UK", "AU", "Imperial"})
_GRAM_SYSTEMS = frozenset({"EU"})


def _family_value(given: ConversionInput, key: str, unit: str) -> float | None:
    """The family's figure ``key`` where it is confirmed; ``None`` where it is missing or not."""
    figure = confirmed_figure(given.family, key)
    return None if figure is None else _value(figure, key, unit, given.family.name)


def _salt_pct(entry: CountryEntry, owner: str) -> float:
    figure = entry.figures.get("salt_pct")
    return 0.0 if figure is None else _value(figure, "salt_pct", "pct", owner)


def _quarter(value: float) -> float:
    """``value`` to the nearest quarter, halves rounded up, and never less than a quarter."""
    return max(0.25, math.floor(value * 4 + 0.5) / 4)


def _whole(value: float) -> float:
    """``value`` to the nearest whole, halves rounded up, and never less than 1."""
    return max(1.0, math.floor(value + 0.5))


def _flour_grams(given: ConversionInput, amount: float) -> tuple[float, str] | str:
    """The flour line's weight in grams and how it was found, or why it cannot be found.

    Grams are read as they are; cups by the family's ``flour_cup_g``; millilitres by the line's own density.
    No other unit is weighed: no unit's size is held here.
    """
    word = _word(given.line.unit)
    if word in _GRAMS:
        return amount, ""
    if word in _CUPS:
        per_cup = _family_value(given, "flour_cup_g", "g/cup")
        if per_cup is None:
            return "The weight of a cup of flour is not checked: weigh the flour to convert it."
        grams = amount * per_cup
        return grams, f" ({_figures(amount)} {given.line.unit} of flour {_weigh(amount)} about " \
                      f"{_figures(grams)} g at {_figures(per_cup)} g a cup)"
    if word in _MILLILITRES:
        density = line_density(given.line)
        if density is None:
            return "The weight of this flour is not known: weigh it to convert it."
        grams = amount * density
        return grams, f" ({_figures(amount)} ml of flour {_weigh(amount)} about {_figures(grams)} g at " \
                      f"{_figures(density)} g a millilitre)"
    return f"An amount in {given.line.unit or 'no unit'} is not converted: weigh the flour in grams to convert it."


def _added_amount(given: ConversionInput, grams: float, key: str) -> tuple[float, str] | None:
    """``grams`` of a powder as the cook measures it: teaspoons by the family's ``key``, or grams."""
    if given.uom_system in _GRAM_SYSTEMS:
        return _whole(grams), "g"
    per_tsp = _family_value(given, key, "g/tsp")
    return None if per_tsp is None else (_quarter(grams / per_tsp), "tsp")


@register("wheat_flour")
def wheat_flour(given: ConversionInput) -> Converted | Refusal:
    """A raising flour to a plain one: the flour renamed, its amount kept, and baking powder added.

    The baking powder is the family's ``baking_powder_per_100g_g`` of the flour's weight, in the cook's teaspoons
    (``baking_powder_tsp_g``, to the quarter) or grams (to the gram). Where the source holds salt (US self-rising),
    the note says how much to add; no line is added for it. Between raising flours whose salt differs by no more
    than the family's tolerance the line is renamed only. No amount, a heading, or an amount that cannot be
    weighed is refused with the figure per 100 g.
    """
    if given.uom_system not in _SPOON_SYSTEMS | _GRAM_SYSTEMS:
        raise RegionConversionError(f"the flour conversion writes no line in the measuring system {given.uom_system}")
    line, target, source = given.line, _target(given), _source(given)
    here_raising = _RAISING in given.source_concept.properties
    there_raising = _RAISING in given.target_concept.properties
    salt_here = _salt_pct(given.source_entry, given.source_concept.id)
    salt_there = _salt_pct(given.target_entry, given.target_concept.id)
    note = given.target_entry.note or given.family.note
    if here_raising == there_raising:
        if abs(salt_here - salt_there) <= given.family.tolerance.get("salt_pct", 0):
            return Converted(new_line=_renamed(given), added_line=None, note=note, general_note=note)
        return Refusal(f"{_capital(source)} holds about {_figures(salt_here)} % salt and {target} about "
                       f"{_figures(salt_there)} %: use {target} and change the recipe's salt by the difference.")
    if there_raising:
        return Refusal(f"{_capital(target)} holds a raising agent and {source} none, so the line is kept as written.")
    per_100g = _family_value(given, "baking_powder_per_100g_g", "g/100g")
    if per_100g is None:
        return Refusal(f"How much baking powder makes {target} into {source} is not checked, so the line is kept "
                       "as written.")
    what = "baking powder and salt" if salt_here > 0 else "baking powder"
    figures = f"about {_figures(per_100g)} g baking powder"
    if salt_here > 0:
        figures += f" and {_figures(salt_here)} g salt"
    general = f"{_capital(source)} is {target} with {what}: {figures} for each 100 g of flour."
    rule = f"Use {target} with about {_figures(per_100g)} g baking powder for each 100 g of flour"
    if salt_here > 0:
        rule += f", and {_figures(salt_here)} g salt: {source} holds about {_figures(salt_here)} % salt"
    rule += "."
    amount = line.amount
    if line.kind == "heading" or amount is None or amount <= 0:
        return Refusal(f"{rule} The line gives no amount, so it is kept as written.")
    weighed = _flour_grams(given, amount)
    if isinstance(weighed, str):
        return Refusal(f"{rule} {weighed}")
    grams, how = weighed
    powder_name = given.name_of(_BAKING_POWDER)
    if powder_name is None:
        return Refusal(f"{rule} Baking powder is not checked as sold here, or has no name here, so the line is "
                       "kept as written.")
    powder = _added_amount(given, grams * per_100g / 100, "baking_powder_tsp_g")
    salt = _added_amount(given, grams * salt_here / 100, "salt_tsp_g") if salt_here > 0 else None
    if powder is None or (salt_here > 0 and salt is None):
        return Refusal(f"{rule} The weight of a teaspoon of baking powder or salt is not checked, so the line is "
                       "kept as written.")
    added_text = f"{powder[0]:g} {powder[1]} {powder_name}"
    added = StructuredIngredient(id=f"{line.id}_rgn", kind="ingredient", name=powder_name, amount=powder[0],
                                 unit=powder[1], fallback_string=added_text, line_index=line.line_index)
    said = (f"{_capital(source)} is {target} with baking powder{' and salt' if salt else ''}: use "
            f"{_text(line, target)}{how} and add {added_text}, about {_figures(per_100g)} g for each 100 g of flour.")
    if salt is not None:
        said += (f" Also add about {salt[0]:g} {salt[1]} salt: {source} holds about {_figures(salt_here)} % salt. "
                 "No line is added for it.")
    return Converted(new_line=_renamed(given), added_line=added, note=said, general_note=general)


# Raising agent -----------------------------------------------------------------------------------------------


def _co2(entry: CountryEntry, owner: str) -> float | None:
    figure = entry.figures.get("co2_pct")
    if figure is None:
        return None
    value = _value(figure, "co2_pct", "pct", owner)
    if value <= 0:
        raise FoodTableError(f"{owner}: a raising agent's co2_pct must be above 0, not {value}")
    return value


@register("raising_agent")
def raising_agent(given: ConversionInput) -> Converted | Refusal:
    """Scale by the ratio of the powders' strengths, source ``co2_pct`` over target's, in the line's own unit.

    The same powder is measured alike by weight or by spoon, so a weighed or measured amount keeps its unit; a
    count (a sachet), no amount, or a heading is refused with the ratio.
    """
    line, target, source = given.line, _target(given), _source(given)
    here = _co2(given.source_entry, given.source_concept.id)
    there = _co2(given.target_entry, given.target_concept.id)
    if here is None or there is None:
        missing = source if here is None else target
        return Refusal(f"The strength of {missing} is not in the table, so how much {target} to use for {source} "
                       f"cannot be worked out: follow the {target} packet.")
    factor = here / there
    said = (f"{_ratio(factor, target, source)}: {target} here gives about {_figures(there)} % CO2, against "
            f"{_figures(here)} % CO2 in the recipe's.")
    amount = line.amount
    if line.kind == "heading" or amount is None or amount <= 0:
        return Refusal(f"{said} The line gives no amount, so it is kept as written.")
    if unit_kind(line.unit) not in ("weight", "volume"):
        return Refusal(f"{said} An amount in {line.unit or 'no unit'} is not converted: measure it to convert it.")
    return Converted(new_line=_written_anew(scaled(line, factor), target), added_line=None, note=said,
                     general_note=said)


# Yeast -------------------------------------------------------------------------------------------------------

# How each kind of yeast is used, told to the cook who is to use it.
_YEAST_METHODS = {
    "cay:yeast-fresh": "Crumble fresh yeast into some of the recipe's warm liquid and let it start before mixing.",
    "cay:yeast-active-dry": "Proof active dry yeast in some of the recipe's warm water for 5 to 10 minutes before "
                            "adding it.",
    "cay:yeast-instant": "Mix instant yeast straight into the flour: it needs no proofing.",
}


@register("yeast")
def yeast(given: ConversionInput) -> Converted | Refusal:
    """Fresh, active dry and instant yeast by the family's figures, by weight, with a note on method.

    Each figure, filed under its concept's id, is the weight of that yeast that does the work of 1 g of fresh
    yeast. A weighed amount keeps its unit; a spoon, a count (a cube, a packet), no amount, or a heading is
    refused with the ratio.
    """
    line, target, source = given.line, _target(given), _source(given)
    method = _YEAST_METHODS.get(given.target_concept.id)
    if method is None:
        raise FoodTableError(f"{given.target_concept.id}: the yeast conversion has no method for it")
    here = _family_value(given, given.source_concept.id, "ratio")
    there = _family_value(given, given.target_concept.id, "ratio")
    if here is None or there is None or here <= 0 or there <= 0:
        return Refusal(f"How much {target} does the work of {source} is not checked, so the line is kept as written.")
    factor = there / here
    said = f"{_ratio(factor, target, source)}, by weight. {method}"
    amount = line.amount
    if line.kind == "heading" or amount is None or amount <= 0:
        return Refusal(f"{said} The line gives no amount, so it is kept as written.")
    if unit_kind(line.unit) != "weight":
        return Refusal(f"{said} An amount in {line.unit or 'no unit'} is not converted: weigh it to convert it.")
    return Converted(new_line=_written_anew(scaled(line, factor), target), added_line=None, note=said,
                     general_note=said)
