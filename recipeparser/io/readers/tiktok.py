"""
recipeparser/io/readers/tiktok.py — a TikTok post's own caption, from the page TikTok serves.

Jina's rendering of a post leaves the caption out and lists the captions of the videos TikTok suggests
around it, so an import came back with other people's recipes (2026-12-29). The page itself carries the
post as JSON in one script tag. Pure: no I/O.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from bs4 import BeautifulSoup  # type: ignore[import-untyped]

from recipeparser.core.citation import host_of
from recipeparser.core.sites import site_of

_HOST = "tiktok.com"
_DATA_ID = "__UNIVERSAL_DATA_FOR_REHYDRATION__"
_POST_PATH = ("__DEFAULT_SCOPE__", "webapp.video-detail", "itemInfo", "itemStruct")


def is_tiktok(url: str) -> bool:
    """Whether ``url`` is on TikTok, its short share links (vm.tiktok.com) included."""
    return site_of(host_of(url), (_HOST,)) is not None


def post_text(html: str) -> Optional[str]:
    """The caption of the post a TikTok page is about, under its author's name; None where the page has none."""
    script = BeautifulSoup(html, "html.parser").find("script", id=_DATA_ID)
    if script is None:
        return None
    try:
        post: Any = json.loads(script.get_text())
    except ValueError:
        return None
    for key in _POST_PATH:
        post = _member(post, key)
    caption = _member(post, "desc")
    if not isinstance(caption, str) or not caption.strip():
        return None
    author = _member(_member(post, "author"), "nickname")
    by = f"By {author.strip()}\n\n" if isinstance(author, str) and author.strip() else ""
    return f"{by}{caption.strip()}"


def _member(value: Any, key: str) -> Any:
    """``value[key]`` where ``value`` is an object that has it, else None."""
    return value.get(key) if isinstance(value, dict) else None
