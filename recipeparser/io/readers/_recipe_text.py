"""
_recipe_text.py — the chunk text and citation a library reader builds for one recipe.

PaprikaReader (legacy entries) and MelaReader both hand the extractor the same
layout, so the two importers cannot drift apart: the title, any facts the source
states ("Servings: 4"), the ingredients, then the directions.
"""
from __future__ import annotations

import re
from typing import Optional, Sequence, Tuple

from recipeparser.core.citation import Citation, classify_source, web_citation


UNTITLED = "Untitled recipe"


def is_web_link(text: str) -> bool:
    """True for text that starts with an http:// or https:// scheme, whatever its case."""
    return text.lower().startswith(("http://", "https://"))


def entry_directions(ingredients: str, directions: str, notes: str) -> Optional[str]:
    """The directions text a library entry hands the extractor, or None when it has no recipe text.

    A notes-only entry (the whole recipe typed into Notes) sends the notes as its directions;
    an entry with ingredients but no steps sends empty directions and is not skipped.
    """
    if not (ingredients or directions or notes):
        return None
    return directions if (ingredients or directions) else notes


def recipe_text(
    title: str,
    ingredients: str,
    directions: str,
    facts: Sequence[Tuple[str, str]] = (),
) -> str:
    """The text the extractor reads: title, the non-empty facts one per line, ingredients, directions."""
    lines = [f"{label}: {value}" for label, value in facts if value]
    block = "\n".join(lines) + "\n\n" if lines else ""
    return f"{title}\n\n{block}Ingredients:\n{ingredients}\n\nDirections:\n{directions}"


def source_citation(source: Optional[str], url: Optional[str]) -> Citation:
    """A stated source first, else the web page the recipe came from, else no citation."""
    if source:
        return classify_source(source).citation
    if url and url.lower().startswith("http"):
        return web_citation(url)
    return classify_source(None).citation


_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<d>\d+(?:\.\d+)?)D)?(?:T(?:(?P<h>\d+(?:\.\d+)?)H)?(?:(?P<m>\d+(?:\.\d+)?)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$",
    re.IGNORECASE,
)


def iso_duration_words(value: object) -> str:
    """An ISO-8601 duration ("PT1H30M") as words ("1 hr 30 min"); a zero one is empty; other text as given."""
    text = value.strip() if isinstance(value, str) else ""
    m = _ISO_DURATION_RE.match(text)
    if not text or not m or not any(m.groupdict().values()):
        return text
    total_min = (
        float(m["d"] or 0) * 1440 + float(m["h"] or 0) * 60 + float(m["m"] or 0) + float(m["s"] or 0) / 60
    )
    if total_min <= 0:
        return ""
    hours, minutes = divmod(round(total_min), 60)
    parts = ([f"{hours} hr"] if hours else []) + ([f"{minutes} min"] if minutes else [])
    return " ".join(parts) or "1 min"
