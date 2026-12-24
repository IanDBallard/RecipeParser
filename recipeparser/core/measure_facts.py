"""
recipeparser/core/measure_facts.py — a line's second measure and its facts: every rule and check on a fact.

A fact is what relates weight, volume and count for a line's food: grams per millilitre on a weight
or volume line, grams of one on a counted line (Cayenne's measure facts design, 2026-11-29). The
second measure is the writer's, as the line writes it. A bad fact is dropped, never repaired: a
missing figure is safe and a wrong one is not. Pure: no I/O.

The second measure, ``also_measure``, is the words reader's (``measure_words``) alone, for a new line, a
regenerated one and a restored one. A line read again is settled against the second measure it held
(``settle_against_held``), and ``settle_line`` says what that settling did to it.
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Sequence, Tuple, cast

from pydantic import ValidationError

from recipeparser import config
from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention, close_amount
from recipeparser.core.count_tokens import measure_num, measure_value
from recipeparser.core.fat_tokens import unit_key
from recipeparser.core.measure_words import (
    _LEADING,
    _LEADING_ANY_CASE,
    _ONE,
    _RUN,
    _WORD_FIGURE,
    Settled,
    _tolerance,
    _too_long,
    _unit_words,
    normalise_food,
    read_second_measure,
)
from recipeparser.core.unit_kinds import IRREGULAR_PLURALS, kind, singular
from recipeparser.exceptions import MeasureFactsError
from recipeparser.models import (
    MEASURE_FIELDS,
    EachOrTotal,
    StructuredIngredient,
    measure_each,
    measure_number,
    measure_text,
)

log = logging.getLogger(__name__)

_EACH = ("each", "total", "unknown")
_FIGURE = r"(?:\d[\d.,/⁄]*(?:\s*[¼-¾⅐-⅞])?|[¼-¾⅐-⅞])"
#: A stored line's food once it was asked about and no food was named: it is settled, and a reader has none.
_NO_FOOD = ""
#: The writer's second measure, kept or lost as one.
_ALSO = ("also_amount", "also_unit", "also_each")
#: A run of figures with spaces between them, as ``_ONE`` reads one: "1 1/2", "1 14"; a lead may hold two, a range.
_RUN_OF_FIGURES = re.compile(rf"{_RUN}(?:\s+{_RUN})*")
#: A whole number or a decimal, and no fraction: in a run after its first figure, a size ("1 14 oz can").
_WHOLE_OR_DECIMAL = re.compile(r"\d[\d.,]*")
#: A figure at the end of what ``_LEADING`` took.
_LAST_FIGURE = re.compile(rf"(?:{_FIGURE}|{_WORD_FIGURE})\s*$")
#: What joins a figure to the word after it, so that it is not the line's amount: "10-ounce", "7-grain", "100%".
_JOINS = re.compile(r"%|[-‐‑–—][^\W\d_]")
#: "10-ounce ", a size when its word is a unit of measure.
_JOINED_SIZE = re.compile(rf"{_ONE}[-‐‑–—](?P<unit>[^\W\d_]+)\.?\s+(?=\S)")


@dataclass(frozen=True)
class LineFacts:
    """What the AI's answer for one line holds once checked; a field is None when nobody has said."""

    food: Optional[str]
    form: Optional[str]
    g_per_ml: Optional[float]
    g_each: Optional[float]
    also_each: Optional[EachOrTotal]


def line_kind(unit: Optional[str]) -> Optional[Literal["volume", "weight"]]:
    """What a unit measures; None is a counted line."""
    return kind(unit)


def is_counted(unit: Optional[str], amount: Optional[float]) -> bool:
    """Whether a line counts its food: a unit that measures nothing (or none) and an amount above 0."""
    return line_kind(unit) is None and amount is not None and amount > 0


def _words(text: str) -> list[str]:
    return [singular(w) for w in re.findall(r"\w+", text)]


def _of_the_line(raw: object, line: str) -> Optional[str]:
    """``raw`` normalised, when every word of it is a word of ``line``, singular or plural."""
    said = measure_text(raw)
    if said is None or _too_long(said, line):
        return None
    text = normalise_food(said)
    words = _words(text)
    return text if words and set(words) <= set(_words(normalise_food(line))) else None


def _own_text(line: str, unit: Optional[str], amount: Optional[float], conv: Convention) -> str:
    """
    The line without its leading figures, sizes and unit, normalised; the whole line when that leaves nothing.
    An ``amount`` written with ``conv``'s digit groups goes whole (Swiss "1'500 g Mehl" leaves "mehl").

    A figure joined to the next word is not cut from it: "10-ounce" goes whole, as a size, and "7-grain" and
    "100%" stay whole, as part of the name (Cayenne Fix Roadmap F-936).
    """
    whole = close_amount(normalise_food(line), amount, conv)
    rest = whole
    if lead := _LEADING.match(whole):
        rest = whole[lead.end():]
        if _JOINS.match(rest) and (last := _LAST_FIGURE.search(lead[0])):
            rest = whole[last.start():]
    if (size := _JOINED_SIZE.match(rest)) and kind(size["unit"]):
        rest = rest[size.end():]
    if unit:
        heads = normalise_food(unit).replace(".", "").split(" ")
        one = singular(heads.pop())
        # A plural that is not the singular and an ending ("leaves") is spelt out.
        last = "|".join(re.escape(w) for w in (one, *(p for p, s in IRREGULAR_PLURALS.items() if s == one)))
        name = r"\.?\s*".join([*(re.escape(h) for h in heads), f"(?:{last})"])
        rest = re.sub(rf"^{name}(?:e?s)?\.?(?![^\W\d_])\s*(?:of\b\s*)?", "", rest, count=1)
    return rest.strip() or whole


def _figure(raw: object, bounds: tuple[float, float]) -> Optional[float]:
    """``raw`` to four figures, when a number in ``bounds``; NaN, infinity and one too big for a float are not."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not bounds[0] <= raw <= bounds[1]:
        return None
    return float(f"{raw:.4g}")


def check_facts(
    line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object], conv: Convention
) -> LineFacts:
    """
    ``raw``, the AI's answer for ``line``, holding only what the line can carry. A line too long for its
    words to be read, or with none, has no food and no form.
    """
    measures = line_kind(unit)
    has_amount = amount is not None and amount > 0
    counted = is_counted(unit, amount)
    each = raw.get("also_each")
    return LineFacts(
        food=None
        if _too_long(line, unit)
        else _of_the_line(raw.get("food"), line) or _own_text(line, unit, amount, conv) or None,
        form=_of_the_line(raw.get("form"), line),
        g_per_ml=_figure(raw.get("g_per_ml"), config.MEASURE_G_PER_ML) if measures is not None and has_amount else None,
        g_each=_figure(raw.get("g_each"), config.MEASURE_G_EACH) if counted else None,
        also_each=cast(EachOrTotal, each) if counted and each in _EACH else None,
    )


# ---------------------------------------------------------------------------
# The writer's second measure, for also_* alone: the words reader's (``measure_words``)
# ---------------------------------------------------------------------------

@lru_cache(maxsize=None)
def _plus_extra_re(conv: Convention) -> "re.Pattern[str]":
    """"…, plus 100g extra for the coriander cream": a second figure the line adds to its first (F-685)."""
    return re.compile(
        rf"\bplus\s+(?:an?\s+)?(?:extra\s+|additional\s+|another\s+|further\s+)?(?P<num>{measure_num(conv)})"
        r"(?:\s*(?P<unit>[a-zA-Z]+\.?))?",
        re.IGNORECASE,
    )


_COUNT_EXTRA_WORDS = {"to", "for", "more", "extra", "additional", "as", "if", "in", "on"}


@lru_cache(maxsize=None)
def _leading_num_re(conv: Convention) -> "re.Pattern[str]":
    return re.compile(rf"^\s*(?P<num>{measure_num(conv)})")


def added_amount(line: str, unit: Optional[str], conv: Convention) -> Optional[Tuple[str, "re.Match[str]"]]:
    """
    The figure a line opens with, and the second one it adds to that in the same unit (group ``num``), for a line
    whose amount REFINE sums: "60g coconut cream, plus 100g extra", "2 lemons, plus 1 to serve". Both figures are
    read under ``conv``, so the lead and the extra are read alike.
    """
    lead = _leading_num_re(conv).match(line)
    extra = _plus_extra_re(conv).search(line, lead.end()) if lead else None
    if lead is None or extra is None:
        return None
    written = extra.group("unit")
    if unit is None:
        # A count's extra is a bare number: "plus 1 to serve", never "plus 1 yolk" of 2 eggs.
        if written is not None and written.lower().rstrip(".") not in _COUNT_EXTRA_WORDS:
            return None
    elif written is None or unit_key(written) != unit_key(unit):
        return None
    return lead.group("num"), extra


def also_measure(
    line: str, unit: Optional[str], amount: Optional[float], conv: Convention
) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure on a line, from its words alone (``measure_words.read_second_measure``): its amount,
    its unit, and on a count line whether it is each item's or the total, None where the words do not settle it.
    """
    return read_second_measure(line, unit, amount, conv)


# ---------------------------------------------------------------------------
# An answer applied to a line
# ---------------------------------------------------------------------------


def facts_of(
    line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object], conv: Convention
) -> LineFacts:
    """
    ``check_facts`` for an answer about to be stored, with what it drops logged. A ``raw`` that does not name
    the food leaves it null, which ``fill_dicts`` settles as none; the fallback to the line's own text is for an
    answer that named one.
    """
    checked = check_facts(line, unit, amount, raw, conv)
    for name in ("form", "g_per_ml", "g_each"):
        if raw.get(name) is not None and getattr(checked, name) is None:
            log.info("measure_facts: dropped %s, which its line cannot hold.", name)  # never its words
    return checked if "food" in raw else replace(checked, food=None)


def _second_measure(line: StructuredIngredient, conv: Convention) -> dict[str, object]:
    """Every one of these fields for a line no answer is at hand for: its writer's second measure, and null facts."""
    fields: dict[str, object] = dict.fromkeys(MEASURE_FIELDS)
    if line.kind != "heading":
        also = also_measure(line.fallback_string, line.unit, line.amount, conv)
        if also is not None:
            fields.update(also_amount=also[0], also_unit=also[1], also_each=also[2])
    return fields


def work_out(line: StructuredIngredient, conv: Convention) -> None:
    """
    All of these fields on a line REFINE has just parsed, in place, once its amount is final: the
    second measure the line's own words give, and no fact. REFINE asks for none, so one its reply
    carries is dropped, the second measure's each-or-total with it. The words are read under ``conv``.
    """
    for name, value in _second_measure(line, conv).items():
        setattr(line, name, value)


def _summed_amount(line: StructuredIngredient, conv: Convention) -> Optional[float]:
    """
    What REFINE makes of the amount of a line it sums, None for any other line. The stored amount is the figure the
    line opens with, from before REFINE summed any, or that and what the line adds.
    """
    added = added_amount(line.fallback_string, line.unit, conv)
    if added is None or line.amount is None or not line.amount > 0:
        return None
    try:
        lead, more = measure_value(added[0], conv), measure_value(added[1].group("num"), conv)
    except ZeroDivisionError:
        return None
    if lead is None or more is None:
        return None
    both = round(lead + more, 6)
    return both if any(abs(line.amount - amount) <= 1e-6 for amount in (lead, both)) else None


def _settled_second_measure(line: StructuredIngredient, conv: Convention) -> dict[str, object]:
    """
    ``_second_measure`` as REFINE leaves a new line's: where it sums the amount, read with the sum, and only each
    item's kept (``settle_measures``).
    """
    both = _summed_amount(line, conv)
    if both is None:
        return _second_measure(line, conv)
    fields = _second_measure(line.model_copy(update={"amount": both}), conv)
    return fields if fields["also_each"] == "each" else {}


def _askable(line: StructuredIngredient) -> bool:
    if line.kind != "ingredient" or line.amount is None:
        return False
    # A line no answer can give a food (``check_facts``). Its spaces count here: the model is sent them.
    longest = max(len(line.fallback_string), len(line.unit or ""))
    return bool(line.fallback_string.strip()) and longest <= config.MEASURE_LINE_CHARS


def _is_due(line: StructuredIngredient) -> bool:
    return line.measure_food is None and _askable(line)


def due(lines: Sequence[StructuredIngredient]) -> bool:
    """
    Whether a line still waits for an answer: an ingredient with an amount and no measure_food, whose words
    can be asked about. One with none, or too long to send, is settled as it is and never asked.
    """
    return any(map(_is_due, lines))


def due_dicts(lines: Sequence[Mapping[str, object]]) -> dict[int, StructuredIngredient]:
    """
    The stored lines that still wait for an answer, by their place in ``lines``. A stored line the model
    refuses is a defect and raises its ``ValidationError``, whose message holds the line's text.
    """
    read = [StructuredIngredient.model_validate(line) for line in lines]
    return {i: line for i, line in enumerate(read) if _is_due(line)}


def fill_dict(line: Mapping[str, object], facts: LineFacts) -> dict[str, object]:
    """
    A stored line with ``facts`` in its null fields; every other key is as read. No second measure is added:
    code settled that before the line was stored. An answer says each or total only of a stored one, whole,
    that does not say it.
    """
    out = dict(line)
    new: dict[str, object] = {
        "measure_food": facts.food,
        "measure_form": facts.form,
        "g_per_ml": facts.g_per_ml,
        "g_each": facts.g_each,
    }
    if line.get("also_amount") is not None and line.get("also_unit") is not None:
        new["also_each"] = facts.also_each
    out.update({name: value for name, value in new.items() if value is not None and line.get(name) is None})
    return out


def _drop_refused(stored: Mapping[str, object], read: StructuredIngredient, filled: dict[str, object]) -> None:
    """A fact of ``filled`` that ``dump_lines`` would refuse, in place: its field is left as ``stored`` has it."""
    new = {name: filled[name] for name in MEASURE_FIELDS if filled.get(name) is not stored.get(name)}
    for names, _ in _refusals(read.model_copy(update=new)):
        for name in names:
            if name in stored:
                filled[name] = stored[name]
            else:
                filled.pop(name, None)


def held_state(line: StructuredIngredient, said: object) -> Optional[Literal["solid", "liquid"]]:
    """
    The state ``said`` gives a line: only a weight or volume line with an amount and no state of its own takes
    one, and only "solid" or "liquid". A counted line never gains a state, nor does one that has it.
    """
    if line.state is not None or line.amount is None or line_kind(line.unit) is None:
        return None
    return said if said == "solid" or said == "liquid" else None


def fill_dicts(
    lines: Sequence[Mapping[str, object]], answers: Mapping[int, Mapping[str, object]], conv: Convention
) -> list[dict[str, object]]:
    """
    Stored lines with ``answers`` (by a line's place) in the null fields of the lines that are due; every
    other line and key is as read. A fact ``dump_lines`` would refuse is dropped: its field is left as read.
    A line whose answer names no food, or is empty, is settled with none and never due again.
    The state its answer gives is written into a due weight or volume line with none.
    """
    out = [dict(line) for line in lines]
    for i, line in due_dicts(lines).items():
        if i not in answers:
            continue
        facts = facts_of(line.fallback_string, line.unit, line.amount, answers[i], conv)
        filled = fill_dict(lines[i], facts)
        _drop_refused(lines[i], line, filled)
        state = held_state(line, answers[i].get("state"))
        if state is not None:
            filled["state"] = state
        if filled.get("measure_food") is None:
            filled["measure_food"] = _NO_FOOD
        out[i] = filled
    return out


def _as_number(raw: object) -> Optional[float]:
    """A number as the model reads it; one read from JSON as a ``Decimal`` is a number too."""
    if isinstance(raw, Decimal):
        return measure_number(float(raw)) if raw.is_finite() else None
    return measure_number(raw)


def _figures_meet(a: float, b: float) -> bool:
    """Whether two figures are one, within the last decimal place either states (``_tolerance``)."""
    return abs(a - b) <= max(_tolerance(a), _tolerance(b))


def settle_against_held(read: StructuredIngredient, held: Mapping[str, object], conv: Convention) -> dict[str, object]:
    """
    The second measure of ``read``, a line read again, settled against the one it held (``held``'s ``also_*``):
    exactly ``also_amount``, ``also_unit`` and ``also_each``.

    The figure and unit are the words' (``_settled_second_measure``). Where the words settle each or total, that
    is returned. Where they leave it open and the figure is the one held, within ``_tolerance`` and the same unit
    word once normalised, the held each or total is kept. Otherwise each or total is open. An unchanged figure
    and unit are the held objects, so nothing that did not move is rewritten. The same figure in another unit is
    a change.

    A held figure is read through ``_as_number``, a held unit through ``measure_text`` and a held each or total
    through ``measure_each``: one that is unreadable is nothing held. Never raises; ``held`` is not changed.
    """
    words = _settled_second_measure(read, conv)
    amount, unit, each = (words.get(name) for name in _ALSO)
    if amount is None or unit is None:
        return dict.fromkeys(_ALSO)
    figure, held_unit = _as_number(held.get("also_amount")), measure_text(held.get("also_unit"))
    if (
        figure is not None
        and held_unit is not None
        and _figures_meet(cast(float, amount), figure)
        and _unit_words(held_unit) == _unit_words(cast(str, unit))
    ):
        # A held Decimal is a number the model would refuse, so its figure is written as read.
        same = held["also_amount"] if measure_number(held["also_amount"]) is not None else figure
        kept = held.get("also_each") if measure_each(held.get("also_each")) is not None else None
        said = kept if each in (None, kept) else each
        return {"also_amount": same, "also_unit": held["also_unit"], "also_each": said}
    return {"also_amount": amount, "also_unit": unit, "also_each": each}


Outcome = Literal["unchanged", "gained", "figure or unit changed", "each or total changed", "cleared"]


@dataclass(frozen=True)
class SettledLine:
    """A line's second measure as ``settle_against_held`` settles it (``fields``), and what that did to it."""

    fields: dict[str, object]
    outcome: Outcome


def settle_line(read: StructuredIngredient, held: Mapping[str, object], conv: Convention) -> SettledLine:
    """
    ``read`` settled against ``held`` (``settle_against_held``), with the outcome, decided by value. "gained" is a
    second measure where none was held, "cleared" none where one was held, "figure or unit changed" a held one
    whose figure (beyond ``_tolerance``) or unit word moved, and "each or total changed" the same figure and unit
    with another each or total. Anything else, a line with none either side included, is "unchanged".
    """
    fields = settle_against_held(read, held, conv)
    held_any = any(held.get(name) is not None for name in _ALSO)
    new, old = _as_number(fields["also_amount"]), _as_number(held.get("also_amount"))
    old_unit = measure_text(held.get("also_unit"))
    outcome: Outcome
    if new is None:
        outcome = "cleared" if held_any else "unchanged"
    elif old is None or old_unit is None:
        outcome = "gained"
    elif not _figures_meet(new, old) or _unit_words(old_unit) != _unit_words(cast(str, fields["also_unit"])):
        outcome = "figure or unit changed"
    elif fields["also_each"] != held.get("also_each"):
        outcome = "each or total changed"
    else:
        outcome = "unchanged"
    return SettledLine(fields, outcome)


# ---------------------------------------------------------------------------
# What a regeneration keeps
# ---------------------------------------------------------------------------


def normalised_text(text: str) -> str:
    """``text`` as it is compared: NFKC, one space for a run of them, trimmed, case-folded."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _without_amount(line: StructuredIngredient, conv: Convention) -> Optional[tuple[str, ...]]:
    """
    The line's words once the amount that leads them is removed, compared: the leading word, where the line has a
    unit, and the last word singular (``key_singular``), as the amount control writes "2 cups" of "1 cup" and "2
    onions" of "1 onion". None where a figure is joined to the word after it ("2 8-inch", "1 14-ounce"), or where a
    figure after the first of a run, at either end of a range, is a whole number or a decimal ("1 14 oz can", "2 to
    3 8 inch"): that is a size, not an amount, and such a line matches on its whole text alone. A fraction after a
    figure ("1 1/2", "1 ½") is the amount's, and so is a digit group of a figure that is ``line.amount``
    (French "1 500 g" with 1500; "1 400 g burk" with 1 is a count and a size).
    """
    text = close_amount(line.fallback_string, line.amount, conv)
    lead = _LEADING_ANY_CASE.match(text)
    rest = text[lead.end() :] if lead else text
    if lead and _JOINS.match(rest):
        return None
    runs = _RUN_OF_FIGURES.finditer(lead[0]) if lead else ()
    if any(_WHOLE_OR_DECIMAL.fullmatch(figure) for run in runs for figure in run[0].split()[1:]):
        return None
    words = normalised_text(rest).split()
    if words and line.unit is not None:
        words[0] = key_singular(words[0])
    if words:
        words[-1] = key_singular(words[-1])
    return tuple(words)


def _carried(
    fresh: StructuredIngredient, stored: Mapping[str, object], read: StructuredIngredient, conv: Convention
) -> StructuredIngredient:
    """
    ``fresh`` with what it keeps of its matched stored line (``stored``, read as ``read``). Its second measure is
    settled against the stored one first (``settle_against_held``), so a stored each or total stands only beside
    the same figure; the facts then fill what is null, and carry no each or total of their own.
    """
    facts = LineFacts(
        food=read.measure_food,
        form=read.measure_form,
        g_per_ml=_as_number(stored.get("g_per_ml")),
        g_each=_as_number(stored.get("g_each")),
        also_each=None,
    )
    own = fresh.model_dump()
    own.update(settle_against_held(fresh, stored, conv))
    filled = fill_dict(own, facts)
    _drop_refused(own, fresh, filled)
    if filled.get("state") is None and read.state is not None:
        filled["state"] = read.state
    return StructuredIngredient.model_validate(filled)


def carry_facts(
    fresh: Sequence[StructuredIngredient], stored: Sequence[Mapping[str, object]], conv: Convention
) -> list[StructuredIngredient]:
    """
    REFINE's fresh lines, each a copy with what it keeps of its matched stored line; neither input is changed.

    Only ingredient lines on both sides take part, and a stored line the model refuses takes none. A fresh line
    matches the first stored line not yet claimed with the same words; those left match on the same words once
    the leading amount is removed, with the same unit, the unit and the words compared singular (the amount
    control writes "2 cups" of "1 cup"). A figure joined to the next word ("2 8-inch tortillas") is a size, not an
    amount, so such a line matches on its whole text alone. Either way the two units must measure the same kind of
    thing: a line REFINE now reads differently is a new line, and is asked again. A stored line is claimed
    once, by the first fresh line that matches it. A matched line takes the stored food, form, density and weight
    of one into the fields it has none of, and the stored state where it has none. Its second measure is never
    carried: it is the new words', settled against the stored one, so the stored each-or-total stands only
    beside the same figure (``settle_against_held``), the words read under ``conv``.
    """
    candidates: list[tuple[Mapping[str, object], StructuredIngredient]] = []
    for row in stored:
        try:
            read = StructuredIngredient.model_validate(row)
        except ValidationError:
            continue
        if read.kind == "ingredient":
            candidates.append((row, read))
    claimed: set[int] = set()

    def first(line: StructuredIngredient, same: Callable[[StructuredIngredient], bool]) -> Optional[int]:
        for n, (_, read) in enumerate(candidates):
            if n not in claimed and line_kind(line.unit) == line_kind(read.unit) and same(read):
                return n
        return None

    matched: dict[int, int] = {}
    ingredients = [i for i, line in enumerate(fresh) if line.kind == "ingredient"]
    for i in ingredients:
        text = normalised_text(fresh[i].fallback_string)
        n = first(fresh[i], lambda read, text=text: normalised_text(read.fallback_string) == text)
        if n is not None:
            claimed.add(n)
            matched[i] = n
    for i in ingredients:
        if i in matched:
            continue
        line = fresh[i]
        words, unit = _without_amount(line, conv), _unit_words(line.unit)
        if words is None:
            continue
        n = first(line, lambda read: _without_amount(read, conv) == words and _unit_words(read.unit) == unit)
        if n is not None:
            claimed.add(n)
            matched[i] = n
    return [
        _carried(line, *candidates[matched[i]], conv) if i in matched else line.model_copy(deep=True)
        for i, line in enumerate(fresh)
    ]


# ---------------------------------------------------------------------------
# What a fact belongs to
# ---------------------------------------------------------------------------

#: Plurals ``singular`` gets wrong that the key folds and live parsing, which reads ``singular``, does not.
_KEY_PLURALS = {"halves": "half", "loaves": "loaf"}


def key_singular(word: str) -> str:
    """
    ``singular`` for a key alone, where two lines of one food must meet: "-ches", "-shes", "-xes" and "-sses"
    lose their "es", so a word in "ss" is its own singular, and "-ies" in a word of four letters or fewer loses
    its "s" ("pies"). A word it folds wrongly ("cookies" is not "cookie", "quiches" not "quiche") makes two keys
    of one food, which the sheet's hand check finds.
    """
    w = word.lower().rstrip(".")
    if w in _KEY_PLURALS:
        return _KEY_PLURALS[w]
    if w.endswith("ss"):
        return w
    if w.endswith("ies") and len(w) <= 4:
        return w[:-1]
    return w[:-2] if w.endswith(("ches", "shes", "xes", "sses")) else singular(w)


def settle_measures(line: StructuredIngredient) -> None:
    """
    What a line keeps of these fields, in place, once REFINE has made it a heading or changed its amount:
    a heading nothing; any other line its facts, and a second measure only when that is each item's.
    """
    if line.kind == "heading":
        lost: Tuple[str, ...] = MEASURE_FIELDS
    elif line.also_each != "each":
        lost = _ALSO
    else:
        return
    for name in lost:
        setattr(line, name, None)


# ---------------------------------------------------------------------------
# An archive's lines: a file format, and one anybody may have edited
# ---------------------------------------------------------------------------


_ARCHIVE = Convention(DEFAULT_BASE_LANGUAGE, None)


def read_archive_line(line: Mapping[str, object]) -> tuple[dict[str, object], bool]:
    """
    An archive's line, a raw dict, with its second measure read from its words, every other key as read; and
    whether a second measure it held changed or its each or total opened. An old file's pair, the writer's and
    the AI's alike, is ignored.

    A line that holds none of these fields, from before them or whose writer wrote them all null, gains the
    second measure its words give, as a new import stores it (``_settled_second_measure``), and every fact null:
    nobody has answered for it, so it stays due. A line that holds any is settled against what it held
    (``settle_against_held``). A line the model refuses is left for it to refuse. Never raises. An archive names
    no language, so its words are read under the base language (``_ARCHIVE``).
    """
    out = dict(line)
    try:
        read = StructuredIngredient.model_validate(out)
    except ValidationError:
        return out, False
    if not any(line.get(name) is not None for name in MEASURE_FIELDS):
        out.update(dict.fromkeys(MEASURE_FIELDS))
        out.update(settle_line(read, line, _ARCHIVE).fields)
        return out, False
    settled = settle_line(read, line, _ARCHIVE)
    out.update(settled.fields)
    held = any(line.get(name) is not None for name in _ALSO)
    return out, held and settled.outcome != "unchanged"


def drop_bad_facts(line: StructuredIngredient, read: Mapping[str, object]) -> None:
    """
    These fields of a line from an archive, in place: one the line cannot hold is null, so ``dump_lines``
    does not refuse it, and is logged by its name alone, as is one that ``read``, the line as the archive has
    it, lost when it was parsed. A food is kept or null, never the line's own text in its place: a line nobody has
    answered for stays due.
    """
    kept: dict[str, object] = dict.fromkeys(MEASURE_FIELDS)
    if line.kind != "heading":
        raw: dict[str, object] = {
            "food": line.measure_food,
            "form": line.measure_form,
            "also_each": line.also_each,
            "g_per_ml": line.g_per_ml,
            "g_each": line.g_each,
        }
        facts = check_facts(line.fallback_string, line.unit, line.amount, raw, _ARCHIVE)
        kept.update(measure_form=facts.form, g_per_ml=facts.g_per_ml, g_each=facts.g_each)
        # The check's answer is the food named, or the fallback for one that failed.
        food = line.measure_food
        if food == _NO_FOOD:
            kept["measure_food"] = food  # asked and settled, wherever it was exported
        elif food and not _too_long(food) and facts.food == normalise_food(food):
            kept["measure_food"] = facts.food
        amount = line.also_amount
        unit = (line.also_unit or "").strip()
        if amount is not None and amount > 0 and math.isfinite(amount) and unit and not _too_long(unit):
            kept.update(also_amount=amount, also_unit=line.also_unit, also_each=facts.also_each)
    for name, value in kept.items():
        if value is None and read.get(name) is not None:
            log.info("measure_facts: dropped an archive's %s.", name)  # never its words
        setattr(line, name, value)


# ---------------------------------------------------------------------------
# The one serialiser
# ---------------------------------------------------------------------------


def _refusals(line: StructuredIngredient) -> Iterator[Tuple[Tuple[str, ...], str]]:
    """Why a line may not be written: the fields that may not be, and the reason."""
    heading, measures = line.kind == "heading", line_kind(line.unit)
    for name, value, (low, high), wrong_kind in (
        ("g_per_ml", line.g_per_ml, config.MEASURE_G_PER_ML, heading or measures is None),
        ("g_each", line.g_each, config.MEASURE_G_EACH, heading or measures is not None),
    ):
        if value is None:
            continue
        if wrong_kind:
            yield (name,), f"{name} on a line of the wrong kind"
        elif not low <= value <= high:  # NaN and infinity too
            yield (name,), f"{name} out of range"
    if line.also_amount is not None:
        if not math.isfinite(line.also_amount):
            yield _ALSO, "also_amount not finite"
        elif not (line.also_unit or "").strip():
            yield _ALSO, "also_amount with no also_unit"


def cleared_facts(line: StructuredIngredient) -> StructuredIngredient:
    """
    ``line`` without ``measure_food``, ``measure_form``, ``g_per_ml`` and ``g_each``, as a new line: a line whose
    unit or product changed (the region step) has them worked out again by the facts worker, which fills only a
    field that is empty.
    """
    return line.model_copy(update={"measure_food": None, "measure_form": None, "g_per_ml": None, "g_each": None})


def restated(line: StructuredIngredient, amount: float, unit: Optional[str]) -> StructuredIngredient:
    """
    ``line`` measured anew as ``amount`` ``unit``, as a new line: its second measure, which measured the
    old amount, and its facts (``cleared_facts``) are dropped.
    """
    return cleared_facts(line).model_copy(
        update={"amount": amount, "unit": unit, "also_amount": None, "also_unit": None, "also_each": None}
    )


def _three_figures(value: Optional[float], factor: float) -> Optional[float]:
    if value is None:
        return None
    product = value * factor
    if product == 0:
        return 0.0
    return round(product, 2 - math.floor(math.log10(abs(product))))


def scaled(line: StructuredIngredient, factor: float) -> StructuredIngredient:
    """
    ``line`` with ``amount`` and ``also_amount`` times ``factor``, each to 3 significant figures, and its
    facts cleared (``cleared_facts``): a scaled product is another product's amount.
    """
    return cleared_facts(line).model_copy(
        update={
            "amount": _three_figures(line.amount, factor),
            "also_amount": _three_figures(line.also_amount, factor),
        }
    )


def same_amounts(a: StructuredIngredient, b: StructuredIngredient) -> bool:
    """Whether two lines write the same amount and unit, and the same second measure."""
    return (a.amount, a.unit, a.also_amount, a.also_unit) == (b.amount, b.unit, b.also_amount, b.also_unit)


def line_density(line: StructuredIngredient) -> Optional[float]:
    """
    The line's own ``g_per_ml``, its food's grams in a millilitre; None where it has none. A caller weighs only a
    line measured in millilitres by it: no unit's size is held here (*No unit sizes*).
    """
    return line.g_per_ml


def dump_lines(lines: Sequence[StructuredIngredient]) -> list[dict[str, Any]]:
    """
    The lines as they are stored, in place of ``model_dump`` by every writer of them. Only refuses: the
    caller has run the checks, so what it refuses is a defect.

    Raises:
        MeasureFactsError: a fact of the wrong kind, not finite or out of range, or an also_amount with
            no also_unit.
    """
    for line in lines:
        for _, reason in _refusals(line):
            raise MeasureFactsError(f"dump_lines(): ingredient '{line.id}': {reason}.")
    return [line.model_dump() for line in lines]
