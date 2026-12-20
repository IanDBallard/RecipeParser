"""How a written figure is read under a text's convention (its language and region).

Decimal mark and digit grouping come from CLDR (Babel) for ``language_region``, else for the
language alone. A comma or point followed by one or two digits that end the figure is a decimal
everywhere. Only a separator followed by exactly three digits depends on the convention. A space
or an apostrophe only ever groups, and only where the convention's group symbol is one. Under
English ``1 500`` stays two figures.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from babel.core import UnknownLocaleError
from babel.numbers import get_decimal_symbol, get_group_symbol

# The first entry of the supported base-language list. A later PR replaces it with the job
# owner's profiles.base_language.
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


def separators(conv: Convention) -> tuple[str, str]:
    """The decimal and group symbols of ``conv``. An unknown language raises ValueError."""
    if conv.language is None:
        raise ValueError("a convention with no language has no separators")
    keys = [f"{conv.language}_{conv.region}"] if conv.region else []
    keys.append(conv.language)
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
        if comma_seen and conv.region is None:
            return "decimal"
        if conv.language is None:
            return "ambiguous" if len(lead) <= 3 else "decimal"
        dec, grp = separators(conv)
        if sep == grp and len(lead) <= 3:
            return "group"
        return "decimal"
    if len(run) != 3 or len(lead) > 3 or conv.language is None:
        return "split"
    _, grp = separators(conv)
    return "group" if sep in _group_chars(grp) else "split"


def figure_values(token: str, conv: Convention, decimal_comma_seen: bool = False) -> tuple[float, ...]:
    """The value of each figure in ``token`` under ``conv``.

    One value per figure. When ``conv.language`` is None and a figure holds a three-digit group
    after a comma or point, that figure gives both readings, the group first. When the region is
    unknown and the text writes a decimal comma elsewhere (``decimal_comma_seen``), a three-digit
    group after a comma or point is read as a decimal.
    """
    parts = _SPLIT.split(token)
    if not parts[0] or not all(_ALL_DIGITS.fullmatch(p) for p in parts[::2]) or len(parts) % 2 == 0:
        raise ValueError(f"not a figure: {token!r}")
    values: list[float] = []
    ints = [parts[0]]
    frac: str | None = None
    alt: float | None = None

    def flush() -> None:
        values.append(float("".join(ints) + (f".{frac}" if frac is not None else "")))
        if alt is not None:
            values.append(alt)

    for sep, run in zip(parts[1::2], parts[2::2]):
        kind = "split" if frac is not None else _classify(sep, run, ints[0], conv, decimal_comma_seen)
        if kind == "group":
            ints.append(run)
        elif kind == "ambiguous":
            # Read as a group; the decimal reading is the alternative when the figure ends here.
            ints.append(run)
            alt = float(f"{ints[0]}.{run}") if len(ints) == 2 else None
        elif kind == "decimal":
            frac = run
        else:
            flush()
            ints, frac, alt = [run], None, None
    flush()
    return tuple(values)
