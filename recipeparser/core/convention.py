"""How a written figure is read under a text's convention (its language and region).

Decimal mark and digit grouping come from CLDR (Babel) for ``language_region``, else for the
language alone. A comma or point followed by one or two digits that end the figure is a decimal
everywhere. Only a separator followed by exactly three digits depends on the convention. A space
or an apostrophe only ever groups, and only where the convention's group symbol is one. Under
English ``1 500`` stays two figures.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Mapping

from babel.core import UnknownLocaleError
from babel.numbers import get_decimal_symbol, get_group_symbol

from recipeparser.exceptions import ClaimContractError

# The base language where there is no account to ask: the CLI, the desktop app and the archive reader
# (measure_facts._ARCHIVE). Work done for a signed-in cook takes theirs, profiles.base_language
# (adapters/profiles.py), and never falls back to this one.
DEFAULT_BASE_LANGUAGE = "en"

_SPACES = " \u00a0\u202f"
_APOSTROPHES = "'\u2019"
_POINTS = ",."
_SEPARATORS = _POINTS + _APOSTROPHES + _SPACES

# One written figure, with any separator the spec names.
FIGURE = r"\d+(?:[.,'\u2019 \u00a0\u202f]\d+)*"

_SPLIT = re.compile(r"([" + re.escape(_SEPARATORS) + r"])")
_ALL_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class Convention:
    language: str | None
    region: str | None


UNKNOWN = Convention(None, None)


def claimed_convention(row: Mapping[str, Any]) -> Convention:
    """
    The convention a claimed recipes row is read under: the ``language`` and ``region`` that Cayenne's
    claim_stale_recipes and claim_due_facts return. The region may be null. The language never is, an
    undetermined one coming back as the owner's base language, so a row without one raises
    ``ClaimContractError`` rather than being read as English.
    """
    language = row.get("language")
    if not language:
        raise ClaimContractError("the claimed row names no language to read its figures under")
    return Convention(language, row["region"])


def separators(conv: Convention) -> tuple[str, str]:
    """The decimal and group symbols of ``conv``. An unknown language raises ValueError."""
    if conv.language is None:
        raise ValueError("a convention with no language has no separators")
    keys = [f"{conv.language}_{conv.region}"] if conv.region else []
    keys.append(conv.language)  # a region CLDR lacks falls back to the language alone (spec D3)
    for key in keys:
        try:
            return get_decimal_symbol(key), get_group_symbol(key)
        except (UnknownLocaleError, ValueError):
            continue
    raise ValueError(f"unknown language {conv.language!r}")


def _group_chars(group: str) -> str:
    """Every character a convention's group symbol stands for (all spaces, both apostrophes)."""
    if group in _SPACES:
        return _SPACES
    if group in _APOSTROPHES:
        return _APOSTROPHES
    return group


def _classify(sep: str, run: str, lead: str, conv: Convention, comma_seen: bool) -> str:
    """What ``sep`` before ``run`` does to the figure so far: decimal, group, ambiguous or split."""
    if sep in _POINTS:
        if len(run) != 3:
            return "decimal"
        # The text writes a decimal comma its own convention does not: three digits are decimals.
        if comma_seen and conv.region is None and (conv.language is None or separators(conv)[0] != ","):
            return "decimal"
        if conv.language is None:
            return "ambiguous" if len(lead) <= 3 else "decimal"
        _, grp = separators(conv)
        if sep == grp and len(lead) <= 3:
            return "group"
        return "decimal"
    if len(run) != 3 or len(lead) > 3 or conv.language is None:
        return "split"
    _, grp = separators(conv)
    return "group" if sep in _group_chars(grp) else "split"


@lru_cache(maxsize=None)
def figure_pattern(conv: Convention) -> str:
    """
    One written figure as ``conv`` writes it: the comma and the point between digits, and the convention's group
    symbol where that is a space or an apostrophe, only before exactly three digits that end the group ("1 500",
    never the "1 1" of "4 1 1/2"). Under English, or an unknown language, a space parts two figures.
    """
    if conv.language is None:
        return r"\d+(?:[.,]\d+)*"
    group = _group_chars(separators(conv)[1])
    if group not in (_SPACES, _APOSTROPHES):
        return r"\d+(?:[.,]\d+)*"
    return rf"\d+(?:[.,]\d+|[{re.escape(group)}]\d{{3}}(?![\d/]))*"


def figures(token: str, conv: Convention, decimal_comma_seen: bool = False) -> tuple[tuple[float, ...], ...]:
    """Each figure in ``token`` with its readings under ``conv``.

    One entry per figure. An entry holds one value, or two when ``conv.language`` is None and the
    figure ends in a three-digit group after a comma or point (the group reading first, then the
    decimal one). ``decimal_comma_seen`` says the text writes a decimal comma elsewhere; when the
    region is unknown and the convention's own decimal mark is not a comma, a three-digit group
    after a comma or point is then read as a decimal.
    """
    parts = _SPLIT.split(token)
    if not parts[0] or not all(_ALL_DIGITS.fullmatch(p) for p in parts[::2]) or len(parts) % 2 == 0:
        raise ValueError(f"not a figure: {token!r}")
    result: list[tuple[float, ...]] = []
    ints = [parts[0]]
    frac: str | None = None
    alt: float | None = None
    group_sep: str | None = None  # the mark an unknown convention's groups were read with so far

    def flush() -> None:
        value = float("".join(ints) + (f".{frac}" if frac is not None else ""))
        result.append((value,) if alt is None else (value, alt))

    for sep, run in zip(parts[1::2], parts[2::2]):
        kind = "split" if frac is not None else _classify(sep, run, ints[0], conv, decimal_comma_seen)
        if kind == "ambiguous" and group_sep is not None and sep != group_sep:
            kind = "decimal"  # a second, different mark after a group is the decimal mark ("1,500.500")
        if kind == "group":
            ints.append(run)
        elif kind == "ambiguous":
            # Read as a group; the decimal reading is the alternative while the group is last.
            ints.append(run)
            group_sep = sep
            alt = float(f"{ints[0]}.{run}") if len(ints) == 2 else None
        elif kind == "decimal":
            frac = run
            alt = None  # a decimal mark settles the figure
        else:
            flush()
            ints, frac, alt, group_sep = [run], None, None, None
    flush()
    return tuple(result)


def figure_values(token: str, conv: Convention, decimal_comma_seen: bool = False) -> tuple[float, ...]:
    """Every reading of every figure in ``token``, flattened (see ``figures``)."""
    return tuple(v for readings in figures(token, conv, decimal_comma_seen) for v in readings)


def close_amount(text: str, amount: float | None, conv: Convention) -> str:
    """
    ``text`` with the digit groups of the figure that opens it closed up, when that figure is ``amount`` and
    ``conv`` groups with a space or an apostrophe ("1'500 g" with 1500 is "1500 g" under Swiss German), for a
    reader whose own figure has no such separator. A figure that is not the amount is left as written: "1 400 g
    burk" with 1 is one can and its size, which only looks like 1400 under French or Swedish.
    """
    group = _group_chars(separators(conv)[1])
    lead = re.match(rf"\s*(?P<figure>{figure_pattern(conv)})", text)
    if amount is None or lead is None or group not in (_SPACES, _APOSTROPHES):
        return text
    figure = lead["figure"]
    read = figure_values(figure, conv)
    if len(read) != 1 or not math.isclose(read[0], amount):
        return text
    return text[: lead.start("figure")] + re.sub(f"[{re.escape(group)}]", "", figure) + text[lead.end() :]
