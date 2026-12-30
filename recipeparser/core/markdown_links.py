"""markdown_links.py — Markdown links and images, found in one pass.

``\\[([^\\]]*)\\]\\(…\\)`` scans to the end of the text from every ``[``, so a page of brackets costs the
square of its length and holds the interpreter for hours. Here each ``](`` is found first and its
label looked for behind it, so no character is read more than a few times.
"""
from __future__ import annotations

import re
from typing import Callable, Iterator, NamedTuple, Pattern


class Link(NamedTuple):
    start: int
    end: int
    label: str
    target: str


_TO_FIRST_PAREN = re.compile(r"([^)]*)\)")
#: A target whose address may hold balanced round brackets ("soup_(easy)"); any other ends at the first ")".
BALANCED_TARGET: Pattern[str] = re.compile(
    r"([^()\s]*+(?:\([^()\s]*+\)[^()\s]*+)*+(?:\s[^()]*+)?+(?=\))|[^)]*+)\)"
)


def links(text: str, opener: str = "[", target: Pattern[str] = _TO_FIRST_PAREN, min_label: int = 0) -> Iterator[Link]:
    """Each ``[label](target)`` in order; ``opener`` ``"!["`` finds images.

    A label holds no ``]`` and starts at the first ``opener`` it can. ``target`` matches from just past
    the ``(`` to the closing ``)``, its first group the target.
    """
    last_paren = text.rfind(")") + 1  # nothing past it can close, so an unclosed run is never scanned
    pos = 0
    while (close := text.find("](", pos, last_paren)) != -1:
        floor = text.rfind("]", pos, close) + 1 or pos
        start = text.find(opener, floor, close)
        match = None
        if start != -1 and close - start - len(opener) >= min_label:
            match = target.match(text, close + 2, last_paren)
        if match is None:
            pos = close + 1
            continue
        yield Link(start, match.end(), text[start + len(opener):close], match.group(1))
        pos = match.end()


def replace_links(text: str, replace: Callable[[Link], str], **find: object) -> str:
    """``text`` with each of its ``links`` replaced by ``replace(link)``."""
    out = []
    pos = 0
    for link in links(text, **find):  # type: ignore[arg-type]
        out += [text[pos:link.start], replace(link)]
        pos = link.end
    return "".join(out) + text[pos:]
