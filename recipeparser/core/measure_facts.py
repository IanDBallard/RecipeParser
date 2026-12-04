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
from typing import Any, Callable, Iterator, Literal, Mapping, Optional, Sequence, Tuple, Union, cast

from pydantic import ValidationError

from recipeparser import config
from recipeparser.core.count_tokens import MEASURE_NUM, measure_value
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
from recipeparser.core.unit_kinds import IRREGULAR_PLURALS, SIZE_WORDS, count_word, kind, singular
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


def _own_text(line: str, unit: Optional[str]) -> str:
    """
    The line without its leading figures, sizes and unit, normalised; the whole line when that leaves nothing.

    A figure joined to the next word is not cut from it: "10-ounce" goes whole, as a size, and "7-grain" and
    "100%" stay whole, as part of the name (Cayenne Fix Roadmap F-936).
    """
    whole = normalise_food(line)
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


def check_facts(line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object]) -> LineFacts:
    """
    ``raw``, the AI's answer for ``line``, holding only what the line can carry. A line too long for its
    words to be read, or with none, has no food and no form.
    """
    measures = line_kind(unit)
    has_amount = amount is not None and amount > 0
    counted = is_counted(unit, amount)
    each = raw.get("also_each")
    return LineFacts(
        food=None if _too_long(line, unit) else _of_the_line(raw.get("food"), line) or _own_text(line, unit) or None,
        form=_of_the_line(raw.get("form"), line),
        g_per_ml=_figure(raw.get("g_per_ml"), config.MEASURE_G_PER_ML) if measures is not None and has_amount else None,
        g_each=_figure(raw.get("g_each"), config.MEASURE_G_EACH) if counted else None,
        also_each=cast(EachOrTotal, each) if counted and each in _EACH else None,
    )


# ---------------------------------------------------------------------------
# The writer's second measure, for also_* alone: the words reader's (``measure_words``)
# ---------------------------------------------------------------------------

# "…, plus 100g extra for the coriander cream": a second figure the line adds to its first (F-685).
_PLUS_EXTRA_RE = re.compile(
    rf"\bplus\s+(?:an?\s+)?(?:extra\s+|additional\s+|another\s+|further\s+)?(?P<num>{MEASURE_NUM})"
    r"(?:\s*(?P<unit>[a-zA-Z]+\.?))?",
    re.IGNORECASE,
)
_COUNT_EXTRA_WORDS = {"to", "for", "more", "extra", "additional", "as", "if", "in", "on"}
_LEADING_NUM_RE = re.compile(rf"^\s*(?P<num>{MEASURE_NUM})")


def added_amount(line: str, unit: Optional[str]) -> Optional[Tuple[str, "re.Match[str]"]]:
    """
    The figure a line opens with, and the second one it adds to that in the same unit (group ``num``), for a line
    whose amount REFINE sums: "60g coconut cream, plus 100g extra", "2 lemons, plus 1 to serve".
    """
    lead = _LEADING_NUM_RE.match(line)
    extra = _PLUS_EXTRA_RE.search(line, lead.end()) if lead else None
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


def also_measure(line: str, unit: Optional[str], amount: Optional[float]) -> Optional[Tuple[float, str, Settled]]:
    """
    The writer's second measure on a line, from its words alone (``measure_words.read_second_measure``): its amount,
    its unit, and on a count line whether it is each item's or the total, None where the words do not settle it.
    """
    return read_second_measure(line, unit, amount)


# ---------------------------------------------------------------------------
# An answer applied to a line
# ---------------------------------------------------------------------------


def facts_of(line: str, unit: Optional[str], amount: Optional[float], raw: Mapping[str, object]) -> LineFacts:
    """
    ``check_facts`` for an answer about to be stored, with what it drops logged. A ``raw`` that does not name
    the food leaves it null, which ``fill_dicts`` settles as none; the fallback to the line's own text is for an
    answer that named one.
    """
    checked = check_facts(line, unit, amount, raw)
    for name in ("form", "g_per_ml", "g_each"):
        if raw.get(name) is not None and getattr(checked, name) is None:
            log.info("measure_facts: dropped %s, which its line cannot hold.", name)  # never its words
    return checked if "food" in raw else replace(checked, food=None)


def _second_measure(line: StructuredIngredient) -> dict[str, object]:
    """Every one of these fields for a line no answer is at hand for: its writer's second measure, and null facts."""
    fields: dict[str, object] = dict.fromkeys(MEASURE_FIELDS)
    if line.kind != "heading":
        also = also_measure(line.fallback_string, line.unit, line.amount)
        if also is not None:
            fields.update(also_amount=also[0], also_unit=also[1], also_each=also[2])
    return fields


def work_out(line: StructuredIngredient) -> None:
    """
    All of these fields on a line REFINE has just parsed, in place, once its amount is final: the
    second measure the line's own words give, and no fact. REFINE asks for none, so one its reply
    carries is dropped, the second measure's each-or-total with it.
    """
    for name, value in _second_measure(line).items():
        setattr(line, name, value)


def _summed_amount(line: StructuredIngredient) -> Optional[float]:
    """
    What REFINE makes of the amount of a line it sums, None for any other line. The stored amount is the figure the
    line opens with, from before REFINE summed any, or that and what the line adds.
    """
    added = added_amount(line.fallback_string, line.unit)
    if added is None or line.amount is None or not line.amount > 0:
        return None
    try:
        lead, more = measure_value(added[0]), measure_value(added[1].group("num"))
    except ZeroDivisionError:
        return None
    both = round(lead + more, 6)
    return both if any(abs(line.amount - amount) <= 1e-6 for amount in (lead, both)) else None


def _settled_second_measure(line: StructuredIngredient) -> dict[str, object]:
    """
    ``_second_measure`` as REFINE leaves a new line's: where it sums the amount, read with the sum, and only each
    item's kept (``settle_measures``).
    """
    both = _summed_amount(line)
    if both is None:
        return _second_measure(line)
    fields = _second_measure(line.model_copy(update={"amount": both}))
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
    lines: Sequence[Mapping[str, object]], answers: Mapping[int, Mapping[str, object]]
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
        facts = facts_of(line.fallback_string, line.unit, line.amount, answers[i])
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


def apply_facts(
    line: Mapping[str, object],
    answer: Optional[Mapping[str, object]],
    *,
    figure: Union[float, Decimal, None],
    keep_own: bool,
) -> dict[str, object]:
    """
    A stored line as the backfill writes it. It gains its writer's second measure where it has none, as a new import
    would store it (``_settled_second_measure``), the food of ``answer`` where it has none or an empty one, with that
    food the answer's form, and the answer's each-or-total beside a second measure that does not say it. A form is
    its food's, so a line that keeps its food takes none.
    ``figure``, its key's, replaces its own; none leaves it as read, and the answer's own figure is not written.
    With ``keep_own``, for a line whose words write a size, the key's is not written and the answer's own fills a
    null.

    An ``answer`` of None is a line nobody has answered: it gains its second measure and nothing else, and stays
    due. An empty one is a line given up, or one the worker answered whose key has a figure.

    A fact the line cannot hold is dropped, as ``fill_dicts`` drops it, and a line that can be asked about and
    ends with no food is settled with none. Every other key, and a figure that does not move, is the object read.
    A heading, a line nobody can ask about (``due``) and one the model refuses gain no fact. Never raises.
    """
    out = dict(line)
    try:
        read = StructuredIngredient.model_validate(out)
    except ValidationError:
        return out
    if all(line.get(name) is None for name in _ALSO):
        out.update({name: value for name, value in settle_line(read, line).fields.items() if value is not None})
    if answer is None or not _askable(read):
        return out
    mine = "g_each" if is_counted(read.unit, read.amount) else "g_per_ml"
    said = answer if keep_own else {**answer, "g_per_ml": None, "g_each": None, mine: _as_number(figure)}
    facts = facts_of(read.fallback_string, read.unit, read.amount, said)
    if facts.food is None or line.get("measure_food") not in (None, _NO_FOOD):
        facts = replace(facts, food=None, form=None)
    words = {"measure_food": facts.food, "measure_form": facts.form}
    out.update({name: word for name, word in words.items() if word is not None and out.get(name) == _NO_FOOD})
    out = fill_dict(out, facts)
    key_figure = None if keep_own else getattr(facts, mine)
    if key_figure is not None and _as_number(line.get(mine)) != key_figure:
        out[mine] = key_figure
    _drop_refused(line, read, out)
    if out.get("measure_food") is None:
        out["measure_food"] = _NO_FOOD
    return out


def _figures_meet(a: float, b: float) -> bool:
    """Whether two figures are one, within the last decimal place either states (``_tolerance``)."""
    return abs(a - b) <= max(_tolerance(a), _tolerance(b))


def settle_against_held(read: StructuredIngredient, held: Mapping[str, object]) -> dict[str, object]:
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
    words = _settled_second_measure(read)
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
#: Every outcome of ``settle_line``, in the order a report prints them.
OUTCOMES: Tuple[Outcome, ...] = ("unchanged", "gained", "figure or unit changed", "each or total changed", "cleared")


@dataclass(frozen=True)
class SettledLine:
    """A line's second measure as ``settle_against_held`` settles it (``fields``), and what that did to it."""

    fields: dict[str, object]
    outcome: Outcome


def settle_line(read: StructuredIngredient, held: Mapping[str, object]) -> SettledLine:
    """
    ``read`` settled against ``held`` (``settle_against_held``), with the outcome, decided by value. "gained" is a
    second measure where none was held, "cleared" none where one was held, "figure or unit changed" a held one
    whose figure (beyond ``_tolerance``) or unit word moved, and "each or total changed" the same figure and unit
    with another each or total. Anything else, a line with none either side included, is "unchanged".
    """
    fields = settle_against_held(read, held)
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


def is_asked_again(read: StructuredIngredient, settled: SettledLine) -> bool:
    """
    Whether a stored line is asked about again: a counted line that has its food, can be sent, and whose words
    gave a second measure that is new or moved, with its each or total left open.
    """
    return (
        _askable(read)
        and not _is_due(read)
        and is_counted(read.unit, read.amount)
        and settled.fields["also_amount"] is not None
        and settled.fields["also_each"] is None
        and settled.outcome in ("gained", "figure or unit changed")
    )


WhyNotTaken = Literal["its reply counts something else", "unknown", "it says neither"]


@dataclass(frozen=True)
class TakenEach:
    """The each or total taken from a reply, or None and why not."""

    each: Optional[EachOrTotal]
    why_not: Optional[WhyNotTaken]


def taken_each(
    read: StructuredIngredient,
    food: object,
    form: object,
    answer: Mapping[str, object],
    reply_unit: Optional[str],
    reply_amount: Optional[float],
    *,
    take_unknown: bool,
) -> TakenEach:
    """
    The each or total of a reply's ``answer`` for ``read``, the only thing taken of it. None where its reply counts
    something else than the line does (``key_or_why``, where ``food`` is text), where it says neither, or where it
    says "unknown" and ``take_unknown`` is not set.
    """
    if (
        isinstance(food, str)
        and key_or_why(read, food, form if isinstance(form, str) else None, reply_unit, reply_amount) == "disagrees"
    ):
        return TakenEach(None, "its reply counts something else")
    each = check_facts(read.fallback_string, read.unit, read.amount, answer).also_each
    if each is None:
        return TakenEach(None, "it says neither")
    if each == "unknown" and not take_unknown:
        return TakenEach(None, "unknown")
    return TakenEach(each, None)


# ---------------------------------------------------------------------------
# What a regeneration keeps
# ---------------------------------------------------------------------------


def normalised_text(text: str) -> str:
    """``text`` as it is compared: NFKC, one space for a run of them, trimmed, case-folded."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _without_amount(line: StructuredIngredient) -> Optional[tuple[str, ...]]:
    """
    The line's words once the amount that leads them is removed, compared: the leading word, where the line has a
    unit, and the last word singular (``key_singular``), as the amount control writes "2 cups" of "1 cup" and "2
    onions" of "1 onion". None where a figure is joined to the word after it ("2 8-inch", "1 14-ounce"), or where a
    figure after the first of a run, at either end of a range, is a whole number or a decimal ("1 14 oz can", "2 to
    3 8 inch"): that is a size, not an amount, and such a line matches on its whole text alone. A fraction after a
    figure ("1 1/2", "1 ½") is the amount's.
    """
    text = line.fallback_string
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
    fresh: StructuredIngredient, stored: Mapping[str, object], read: StructuredIngredient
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
    own.update(settle_against_held(fresh, stored))
    filled = fill_dict(own, facts)
    _drop_refused(own, fresh, filled)
    if filled.get("state") is None and read.state is not None:
        filled["state"] = read.state
    return StructuredIngredient.model_validate(filled)


def carry_facts(
    fresh: Sequence[StructuredIngredient], stored: Sequence[Mapping[str, object]]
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
    beside the same figure (``settle_against_held``).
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
        words, unit = _without_amount(line), _unit_words(line.unit)
        if words is None:
            continue
        n = first(line, lambda read: _without_amount(read) == words and _unit_words(read.unit) == unit)
        if n is not None:
            claimed.add(n)
            matched[i] = n
    return [
        _carried(line, *candidates[matched[i]]) if i in matched else line.model_copy(deep=True)
        for i, line in enumerate(fresh)
    ]


# ---------------------------------------------------------------------------
# What a fact belongs to
# ---------------------------------------------------------------------------

#: Plurals ``singular`` gets wrong that the key folds and live parsing, which reads ``singular``, does not.
_KEY_PLURALS = {"halves": "half", "loaves": "loaf"}
#: A hyphen between two words is a space to a key: "all-purpose".
_HYPHENS = re.compile(r"[-‐‑]+")
_SIZE_PARTS = frozenset(part for size in SIZE_WORDS for part in _HYPHENS.sub(" ", size).split())
#: What may stand after a food and end it, so that no word after it is what the line counts.
_AFTER_A_FOOD = frozenset({"for", "plus", "to", "with", ",", ";", ":", ".", "–", "—"})
#: A unit that is a number of things: a reply's figure may be of one of them or of them all.
_TALLIES = frozenset({"dozen", "doz", "dz", "pair", "pr", "score"})
#: How far apart two figures of one amount may be: a third stored as 0.33.
_SAME_AMOUNT = 0.02


@dataclass(frozen=True)
class FactKey:
    """What a figure belongs to: a food and its form, and for a weight of one, the word of what is counted."""

    kind: Literal["density", "item"]
    food: str
    form: Optional[str]
    count_word: str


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


def _key_text(text: str) -> str:
    """``normalise_food``'s text with a hyphen as a space."""
    return normalise_food(_HYPHENS.sub(" ", text))


def _key_name(text: str) -> str:
    """A food or a count word as a key holds it: ``_key_text``'s text, its last word ``key_singular``'s."""
    *head, last = _key_text(text).split(" ")
    return " ".join([*head, key_singular(last)]).strip()


def _key_size(unit: str) -> Optional[str]:
    """The size a unit is, when it is one: "large", "large.", "extra-large" as "extra large"."""
    word = _key_text(unit).rstrip(". ")
    return word if word in SIZE_WORDS else None


def _key_form(form: Optional[str], size: Optional[str]) -> Optional[str]:
    """
    A form as a key holds it: the size in the unit slot and the form's own words, sizes first, with no comma or
    hyphen. Neither erases the other, and a size that both give is there once.
    """
    said = [word for word in re.split(r"[\s,;]+", _key_text(form or "")) if word]
    sizes = [word for word in said if word in _SIZE_PARTS]
    of_unit = [word for word in (size or "").split() if word not in sizes]
    return " ".join([*of_unit, *sizes, *(word for word in said if word not in _SIZE_PARTS)]) or None


def _key_count_word(unit: str, food: str) -> str:
    """``count_word``'s answer in the key's own singular, which makes "boxes" of a "box" a bare count too."""
    if _key_size(unit) is not None or not count_word(unit, food):
        return ""
    word = _key_name(unit)
    return "" if word == _key_name(food) else word


def _counts_its_food(line: str, food: str, form: Optional[str]) -> bool:
    """
    Whether a line with no count word counts ``food`` itself, so that "2 cloves garlic" is not two garlics. After
    its leading amount, what it has in brackets aside, every word up to and through the food's must be the food's,
    a size or one of the key's form; and the food ends at the line's end or at one of ``_AFTER_A_FOOD``. Any other
    word, "ripe" and "cloves" alike, may be what is counted, so the answer is no: code cannot tell an adjective
    from a noun. A word of the form may stand there because the key then says it.
    """
    foods = {key_singular(word) for word in re.findall(r"\w+", _key_text(food))}
    forms = {key_singular(word) for word in re.findall(r"\w+", form or "")} | _SIZE_PARTS
    whole = normalise_food(line)
    lead = _LEADING.match(whole)
    rest = re.sub(r"\([^()]*\)", " ", whole[lead.end():] if lead else whole)
    seen = False
    for token in re.findall(r"\w+|[^\w\s]", _HYPHENS.sub(" ", rest)):
        word = key_singular(token)
        if word in foods:
            seen = True
        elif seen and token in _AFTER_A_FOOD:
            return True
        elif re.match(r"\w", token) and word not in forms:
            return False
    return seen


#: Why a line has no key: its own shape gives none, or its reply is of something else than what it counts.
NoKey = Literal["shape", "disagrees"]


def key_or_why(
    line: StructuredIngredient,
    food: str,
    form: Optional[str],
    reply_unit: Optional[str],
    reply_amount: Optional[float] = None,
) -> Union[FactKey, NoKey]:
    """
    The key of the fact ``line`` holds, as ``food`` in ``form``. The food and the count word are normalised as a
    stored food is, a hyphen as a space, the last word of each singular (``key_singular``); the form is
    normalised, a size first (``_key_form``). A key of a truth row is made by this function too, of a line whose
    text is its food, with its count word as the unit, or any measure for a density.

    A counted line's word is its stored unit's, or where that is null the unit its reply gave; a size word is no
    count word but part of the form. A reply's unit that is no text, or amount that is no number, is null.

    With no key, why. "disagrees" is a counted line whose reply counts something else, so that its figure is not this
    line's, whatever its food: its two units are different words or sizes, or the reply's is a measure's, its two
    amounts differ, or its stored unit is null and the reply's is a dozen, a pair or a score. "shape" is a heading, a
    line with no amount or one of no food, and a counted line with no count word whose own words may count something
    else (``_counts_its_food``).
    """
    name = _key_name(food)
    if line.kind == "heading" or line.amount is None or not line.amount > 0:
        return "shape"
    if not is_counted(line.unit, line.amount):
        return FactKey("density", name, _key_form(form, None), "") if name else "shape"
    amount = _as_number(reply_amount)
    if amount is not None and not math.isclose(amount, line.amount, rel_tol=_SAME_AMOUNT):
        return "disagrees"
    said = measure_text(reply_unit)
    if not (line.unit or "").strip() and _TALLIES.intersection(_words(_key_text(said or ""))):
        return "disagrees"
    units = [unit for unit in (line.unit, said) if unit and unit.strip()]
    words = {_key_count_word(unit, food) for unit in units}
    sizes = {size for unit in units if (size := _key_size(unit)) is not None}
    if len(words) > 1 or len(sizes) > 1 or any(line_kind(unit) is not None for unit in units):
        return "disagrees"
    if not name:
        return "shape"
    how = _key_form(form, next(iter(sizes), None))
    word = next(iter(words), "")
    if not word and not _counts_its_food(line.fallback_string, food, form):
        return "shape"
    return FactKey("item", name, how, word)


def fact_key(
    line: StructuredIngredient,
    food: str,
    form: Optional[str],
    reply_unit: Optional[str],
    reply_amount: Optional[float] = None,
) -> Optional[FactKey]:
    """``key_or_why``'s key, None where there is none."""
    key = key_or_why(line, food, form, reply_unit, reply_amount)
    return key if isinstance(key, FactKey) else None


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


def read_archive_line(line: Mapping[str, object]) -> tuple[dict[str, object], bool]:
    """
    An archive's line, a raw dict, with its second measure read from its words, every other key as read; and
    whether a second measure it held changed or its each or total opened. An old file's pair, the writer's and
    the AI's alike, is ignored.

    A line that holds none of these fields, from before them or whose writer wrote them all null, gains the
    second measure its words give, as a new import stores it (``_settled_second_measure``), and every fact null:
    nobody has answered for it, so it stays due. A line that holds any is settled against what it held
    (``settle_against_held``). A line the model refuses is left for it to refuse. Never raises.
    """
    out = dict(line)
    try:
        read = StructuredIngredient.model_validate(out)
    except ValidationError:
        return out, False
    if not any(line.get(name) is not None for name in MEASURE_FIELDS):
        out.update(dict.fromkeys(MEASURE_FIELDS))
        out.update(settle_line(read, line).fields)
        return out, False
    settled = settle_line(read, line)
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
        facts = check_facts(line.fallback_string, line.unit, line.amount, raw)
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
