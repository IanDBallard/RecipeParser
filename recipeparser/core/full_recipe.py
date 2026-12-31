"""
recipeparser/core/full_recipe.py — the rules a full recipe must pass before a cook sees it (recipe
variations design, section 6, C1 to C4).

A variation is a recipe written as changes to another one, its original. The model combines the two and
names, for every line it returns, the lines it was made from. ``check_draft`` holds that answer to the two
recipes and gives the draft the app reads. A line nothing used (C1) and a figure neither recipe gives (C2)
become checks for the cook; an answer whose sources cannot be followed (C3, C4), or that has no ingredients or
no steps where a recipe has some, raises ``FullRecipeUnusable``.

C1 is stricter than its words in the design: an ingredient that only a step names is a check too, because the
cook would not find it in the list. C2 is stricter too: an ingredient that names no source is a check whatever its
figures, because nothing says where it came from. A step may also give an amount of the full recipe's own
ingredient list, unless that line is a check itself: "melt the 3/4 Tb butter" names only steps. That line is read by
the convention that made it hold: "1,500 g" gives a step 1500 or 1.5, and both only where it holds as either.
A section header ("For the sauce") stands among the ingredients and is held to the same rules: a guess from its words
could take a lost ingredient for a header and hide it.

Pure: no I/O, no imports from recipeparser.io or recipeparser.adapters. An error says where the fault is and
never quotes the answer, because its text may be a recipe's.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field

from recipeparser.core.convention import Convention
from recipeparser.core.numbers import close_fractions, exact_figures, unmatched_numbers, writes_decimal_comma
from recipeparser.exceptions import RecipeParserError

_MAX_GAPS = 5
# Between two texts of a recipe: with white space alone, the "4" of the servings and a next line's "250 g"
# would be read as one figure where a space groups digits (4 250, under French).
_BETWEEN_TEXTS = "\n|\n"
# A factor that is worked out: "2", "1.5", ".5", "1/3". Not a power: "1e999999999" would never end.
_FACTOR = re.compile(r"\d{1,9}(?:/\d{1,9}|\.\d{0,20})?|\.\d{1,20}")

Part = Literal["ingredient", "step"]


class FullRecipeUnusable(RecipeParserError):
    """The model's full recipe cannot be read, lacks a part, or cannot be followed to the two recipes."""


@dataclass(frozen=True)
class SourceRecipe:
    """
    One of the two recipes, as the model is shown it. Its figures are read exactly, so a ``conv`` that names no
    language raises ValueError.
    """

    title: str
    ingredients: list[str]
    steps: list[str]
    notes: str
    servings: str
    prep_time: str
    cook_time: str
    conv: Convention

    def __post_init__(self) -> None:
        if self.conv.language is None:
            raise ValueError("a recipe to combine needs a language to read its figures under")


class RawLine(BaseModel):
    """A line of the model's answer: the ids it was made from, and what its amounts were multiplied by."""

    text: str
    from_: list[str] = Field(alias="from")
    mark: Literal["same", "added", "changed"]
    factor: str
    was: str


class RawLeftOut(BaseModel):
    """A line, by its id, that the full recipe does not use."""

    id: str
    reason: str


class RawDraft(BaseModel):
    """The model's answer as it came."""

    ingredients: list[RawLine]
    steps: list[RawLine]
    left_out: list[RawLeftOut]
    gaps: list[str]
    servings: str
    prep_time: str
    cook_time: str


def numbered(recipe: SourceRecipe, letter: Literal["O", "V"]) -> dict[str, str]:
    """The lines of ``recipe`` by id, ingredients first: "OI1", "OS1". A blank line gets no id."""
    return {
        f"{letter}{kind}{i}": text
        for kind, texts in (("I", recipe.ingredients), ("S", recipe.steps))
        for i, text in enumerate(texts, start=1)
        if text.strip()
    }


@dataclass(frozen=True)
class _Source:
    """A line of one of the two recipes, and where it stands."""

    recipe: Literal["original", "variation"]
    part: Part
    text: str


def _sources(recipe: SourceRecipe, name: Literal["original", "variation"]) -> dict[str, _Source]:
    letter: Literal["O", "V"] = "O" if name == "original" else "V"
    return {
        id_: _Source(name, "ingredient" if id_[1] == "I" else "step", text)
        for id_, text in numbered(recipe, letter).items()
    }


@dataclass(frozen=True)
class _Reading:
    """Everything one recipe writes, read under its own convention."""

    text: str
    conv: Convention

    def writes(self, token: str, value: float) -> bool:
        """
        Whether the recipe writes ``value``, which another convention read in ``token``. It is asked for as a
        fraction, the one form that every convention reads alike. A figure too long to be a number is not written.
        """
        if not math.isfinite(value):
            return False
        asked = token if "/" in token else "{}/{}".format(*Fraction(str(value)).as_integer_ratio())
        return not unmatched_numbers(self.text, [asked], self.conv)

    def figures(self, text: str, near: str = "") -> list[float]:
        """
        The figures of ``text``, a mixed number as its whole alone and a fraction typeset "1 / 2" as a half.
        ``near`` is any text read together with it.
        """
        comma_seen = writes_decimal_comma(f"{self.text}{_BETWEEN_TEXTS}{near}")
        found = exact_figures(close_fractions(text), self.conv, comma_seen)[1]
        return [value for _, _, values in found for value in values]


def _reading(recipe: SourceRecipe) -> _Reading:
    texts = [
        recipe.title, recipe.servings, recipe.prep_time, recipe.cook_time,
        *recipe.ingredients, *recipe.steps, recipe.notes,
    ]
    return _Reading(_BETWEEN_TEXTS.join(texts), recipe.conv)


def read_factor(written: str) -> float | None:
    """The factor of a line's sum: 1 where none is written, None where what is written cannot be read."""
    written = written.strip()
    if not written:
        return 1.0
    if not _FACTOR.fullmatch(written):
        return None
    try:
        return float(Fraction(written))
    except ZeroDivisionError:
        return None


def _among(value: float, values: Sequence[float]) -> bool:
    return any(math.isclose(value, v) for v in values)


@dataclass(frozen=True)
class _Listed:
    """An ingredient line of the draft that holds, and a reading that made it hold: a step may repeat its figures."""

    text: str
    reading: _Reading

    def figures(self) -> list[float]:
        return self.reading.figures(self.text, near=self.text)

    def repeats(self, token: str) -> bool:
        """Whether ``token``, read as this line is read, gives figures of this line."""
        own = self.figures()
        return all(_among(value, own) for value in self.reading.figures(token, near=self.text))


def _held_by(
    text: str, original: _Reading, variation: _Reading, sums: Sequence[float] = (), listed: Sequence[_Listed] = (),
) -> list[_Reading]:
    """
    C2: the readings of the two recipes under which every figure of ``text`` is written by either recipe, is one
    of ``sums`` or is one of the ``listed`` lines'. None is a failure. The conventions are asked one after the other
    and never mixed: where they split a figure differently, what one finds missing says nothing about the other's
    figures. Only a figure repeated from a listed line may be read as that line is.
    """
    given = [*sums, *(value for line in listed for value in line.figures())]
    return [
        own
        for own, other in ((original, variation), (variation, original))
        if all(
            all(other.writes(token, value) or _among(value, given) for value in own.figures(token, near=text))
            or any(line.repeats(token) for line in listed)
            for token in unmatched_numbers(own.text, [text], own.conv)
        )
    ]


def check_draft(raw: RawDraft, original: SourceRecipe, variation: SourceRecipe) -> dict[str, Any]:
    """
    The draft the app reads, from the model's answer and the two recipes it was made from
    (``tests/fixtures/full_recipe_draft.json``). Raises ``FullRecipeUnusable`` where C3 or C4 fails, and for an
    answer with no ingredients, or no steps, while either recipe has one.
    """
    sources = {**_sources(original, "original"), **_sources(variation, "variation")}
    readings = {"original": _reading(original), "variation": _reading(variation)}
    answered: tuple[tuple[Part, list[RawLine]], ...] = (("ingredient", raw.ingredients), ("step", raw.steps))
    for part, lines in answered:
        if not lines and any(s.part == part for s in sources.values()):
            raise FullRecipeUnusable(f"the answer has no {part} and a recipe has one")
    used: set[str] = set()
    amounts: list[str] = []
    held: list[_Listed] = []  # the draft's ingredient lines, by each reading that made them hold
    listed: list[_Listed] = []  # those of them a step may repeat, once every ingredient line is read

    # The servings and the times are given no ``listed``: they are not amounts of an ingredient.
    def check_amount(text: str, sums: Sequence[float] = (), listed: Sequence[_Listed] = ()) -> list[_Reading]:
        held_by = _held_by(text, readings["original"], readings["variation"], sums, listed)
        if not held_by:
            amounts.append(text)
        return held_by

    def source(id_: str, where: str) -> _Source:
        if id_ not in sources:
            raise FullRecipeUnusable(f"{where} names a source line that does not exist")
        return sources[id_]

    def checked_line(line: RawLine, part: Part, number: int) -> dict[str, str]:
        where = f"{part} {number}"
        named = {id_: source(id_, where) for id_ in line.from_}
        same = line.mark == "same"
        # C1: an ingredient that a step alone names is not used. Nor is a step of the original that a "same"
        # ingredient names: that line is the ingredient's own text, so the step's words are not in it.
        used.update(
            id_ for id_, s in named.items()
            if s.part == part or (part == "ingredient" and not (same and s.recipe == "original"))
        )
        originals = [s for s in named.values() if s.recipe == "original"]
        read = read_factor(line.factor)
        factor = 1.0 if read is None else read  # the figures of a sum that cannot be followed are then a check
        if same:
            # Lines of the other part may be named beside it: an import can put a book's method among its ingredients.
            copied = [s.text for s in originals if s.part == part]
            if len(copied) != 1:
                raise FullRecipeUnusable(f"{where} is marked same and does not name one {part} of the original")
            if factor != 1:
                amounts.append(copied[0])  # the answer says both "as it was" and "multiplied"
            if part == "ingredient":
                held.append(_Listed(copied[0], readings["original"]))
            return {"text": copied[0], "mark": "same", "was": ""}
        if not line.text.strip():
            raise FullRecipeUnusable(f"{where} is marked {line.mark} and has no text")
        if part == "ingredient" and not named:
            amounts.append(line.text)
        else:
            sums = [v * factor for s in named.values() for v in readings[s.recipe].figures(s.text)]
            held_by = check_amount(line.text, sums, listed)
            if part == "ingredient":
                held.extend(_Listed(line.text, reading) for reading in held_by)
        # Added and changed are told apart by what the line was, not by the model's mark: one that replaces a line of
        # the original is changed, so the cook sees what went. A new step that names an ingredient replaces nothing.
        # A multiplied line was all that it multiplies, the variation's lines too: the cook sees the sum's start.
        replaced = [s.text for s in (originals if factor == 1 else named.values()) if s.part == part]
        was = line.was if line.was.strip() else ("; " if part == "ingredient" else " ").join(replaced)
        return {"text": line.text, "mark": "changed" if was else "added", "was": was}

    ingredients = [checked_line(line, "ingredient", n) for n, line in enumerate(raw.ingredients, start=1)]
    # Told apart by its words: a line written as a doubted one is adds no figure either, which can only add a doubt.
    listed.extend(line for line in held if line.text not in amounts)
    steps = [checked_line(line, "step", n) for n, line in enumerate(raw.steps, start=1)]
    left_out = []
    for n, item in enumerate(raw.left_out, start=1):
        line = source(item.id, f"left out {n}")
        used.add(item.id)
        left_out.append({"recipe": line.recipe, "part": line.part, "text": line.text, "reason": item.reason})
    for text in (raw.servings, raw.prep_time, raw.cook_time):
        check_amount(text)
    return {
        "ingredients": ingredients,
        "steps": steps,
        "left_out": left_out,
        "gaps": [gap for gap in raw.gaps if gap.strip()][:_MAX_GAPS],
        "checks": [
            *({"kind": "not_used", "text": s.text} for id_, s in sources.items() if id_ not in used),
            *({"kind": "amount", "text": text} for text in amounts),
        ],
        "servings": raw.servings,
        "prep_time": raw.prep_time,
        "cook_time": raw.cook_time,
    }
