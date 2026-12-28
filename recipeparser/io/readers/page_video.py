"""recipeparser/io/readers/page_video.py — finds a page's video in its own markup.

The one its recipe data names (video links design R1), else its only YouTube or Vimeo player (R2).
The markup is a stranger's, so nothing here raises on any value. Imports nothing from ``url.py``,
which imports this.
"""
from __future__ import annotations

import logging
import re
from html.parser import HTMLParser
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from recipeparser.core.video import StatedVideo, canonical_video, unescaped, video_title

log = logging.getLogger(__name__)

_ADDRESS_FIELDS = ("contentUrl", "embedUrl", "url")
_FRAME_ADDRESSES = ("src", "data-src", "data-lazy-src")
_FRAME = re.compile(r"<iframe", re.IGNORECASE)
# The part of a video's one form that says which video it is: no start time, no hash.
_WHICH_VIDEO = re.compile(r"https://vimeo\.com/[0-9]+|https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}")
# Titles a player gives itself, which name no video.
_STOCK_TITLES = frozenset({"youtube video player", "youtube video", "vimeo video player", "vimeo-player"})

_Entry = Tuple[Optional[str], Mapping[str, Any]]
_Index = Dict[str, Dict[str, Any]]


def _read(address: str) -> Optional[str]:
    """``address`` as a video's one form; one starting ``//`` is read as ``https:``."""
    address = address.strip()
    return canonical_video("https:" + address if address.startswith("//") else address)


def named_video(recipe: Mapping[str, Any], nodes: Iterable[Mapping[str, Any]]) -> Optional[StatedVideo]:
    """The video a schema.org Recipe names (R1), or None when it names none.

    ``nodes`` are every object of the Recipe's document, read only to follow an ``@id``. Of a list, the
    first entry that is a YouTube or Vimeo video is taken, else its first object or address.
    """
    value = recipe.get("video")
    index: Optional[_Index] = None

    def by_id() -> _Index:
        nonlocal index
        if index is None:
            index = _index(nodes)
        return index

    first: Optional[_Entry] = None
    for item in value if isinstance(value, list) else [value]:
        entry = _entry(item, by_id)
        if entry is None:
            continue
        first = first or entry
        if entry[0] is not None:
            first = entry
            break
    if first is None:
        return None
    address, fields = first
    return StatedVideo(address, video_title(fields.get("name")))


def _index(nodes: Iterable[Mapping[str, Any]]) -> _Index:
    """What the objects of each ``@id`` state, the first to state a field winning.

    Built once and holding only the fields read, so a page of many entries and many objects costs their
    sum, not their product.
    """
    index: _Index = {}
    for node in nodes:
        reference = node.get("@id")
        if not isinstance(reference, str):
            continue
        fields = index.setdefault(reference, {})
        for key in (*_ADDRESS_FIELDS, "name"):
            value = node.get(key)
            if value and key not in fields:
                fields[key] = value
    return index


def _entry(item: Any, by_id: Callable[[], _Index]) -> Optional[_Entry]:
    """One entry of ``video`` as its YouTube or Vimeo address (None when it has none) and its fields."""
    if isinstance(item, str):
        if not item.strip():
            return None
        text = unescaped(item)
        return (_read(text) if text is not None else None), {}
    if not isinstance(item, Mapping):
        return None
    fields = dict(item)
    reference = item.get("@id")
    if isinstance(reference, str):
        for key, value in by_id().get(reference, {}).items():
            if not fields.get(key):
                fields[key] = value
    for key in _ADDRESS_FIELDS:
        stated = fields.get(key)
        text = unescaped(stated) if isinstance(stated, str) else None
        address = _read(text) if text is not None else None
        if address is not None:
            return address, fields
    return None, fields


class _Frames(HTMLParser):
    """The attributes of a page's <iframe> tags, their entities decoded."""

    def __init__(self) -> None:
        super().__init__()
        self.frames: List[Dict[str, Optional[str]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "iframe":
            self.frames.append(dict(reversed(attrs)))


def _has_hash(address: str, which: str) -> bool:
    return address.startswith(which + "/")


def embedded_video(html: str) -> Optional[StatedVideo]:
    """The page's only YouTube or Vimeo player (R2); None when it has none or several different ones."""
    if not _FRAME.search(html):
        return None
    reader = _Frames()
    try:
        reader.feed(html)  # never closed: a tag the text cuts short is left out
    except ValueError:  # a numbered entity of more digits than Python turns into a number
        log.info("Video: the page's players cannot be read")
        return None
    videos: Dict[str, StatedVideo] = {}
    for frame in reader.frames:
        for name in _FRAME_ADDRESSES:
            address = _read(frame.get(name) or "")
            if address is None:
                continue
            title = video_title(frame.get("title"))
            if title is not None and title.casefold() in _STOCK_TITLES:
                title = None
            which = _WHICH_VIDEO.match(address)
            key = which.group() if which else address
            kept = videos.get(key)
            if kept is None:
                videos[key] = StatedVideo(address, title)
            elif _has_hash(address, key) and not _has_hash(kept.address or "", key):
                # An unlisted video's link does not open without its hash.
                videos[key] = StatedVideo(address, kept.title or title)
    return next(iter(videos.values())) if len(videos) == 1 else None
