"""recipeparser/io/readers/page_video.py — finds a page's video in its own markup.

The one its recipe data names (video links design R1), else its only YouTube or Vimeo player (R2).
The markup is a stranger's, so nothing here raises on any value. Imports nothing from ``url.py``,
which imports this.
"""
from __future__ import annotations

import logging
import re
from html.parser import HTMLParser
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from recipeparser.core.video import StatedVideo, canonical_video, unescaped, video_title
from recipeparser.exceptions import RecipeParserError

log = logging.getLogger(__name__)

_ADDRESS_FIELDS = ("contentUrl", "embedUrl", "url")
# An object with a word in none of these names no video.
_NAMING_FIELDS = (*_ADDRESS_FIELDS, "name", "@id")
_FRAME_ADDRESSES = ("src", "data-src", "data-lazy-src")
_FRAME = re.compile(r"<iframe", re.IGNORECASE)
# The part of a video's one form that says which video it is: no start time, no hash.
_WHICH_VIDEO = re.compile(r"https://vimeo\.com/[0-9]+|https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}")
# Titles a player gives itself, which name no video.
_STOCK_TITLES = frozenset({"youtube video player", "youtube video", "vimeo video player", "vimeo-player"})

_Index = Dict[str, Dict[str, Optional[str]]]


def _read(address: str) -> Optional[str]:
    """``address`` as a video's one form; one starting ``//`` is read as ``https:``."""
    address = address.strip()
    return canonical_video("https:" + address if address.startswith("//") else address)


class NodesById:
    """What the objects of each ``@id`` of a document state, the first to state a field winning.

    Read and indexed once, on the first lookup, so a file of many recipes reads its nodes once and a
    document that names no ``@id`` is never read. Only the four fields a video needs are held, each as it
    is used, so a long one that many entries name is worked through once: a crafted file costs the sum
    of its parts, never their product.
    """

    def __init__(self, nodes: Iterable[Mapping[str, Any]]) -> None:
        self._nodes = nodes
        self._read = False
        self._index: Optional[_Index] = None

    def stated(self, reference: str) -> Mapping[str, Optional[str]]:
        """Each field ``reference`` states: an address field as the video it names, ``name`` as a title;
        None for one that is neither."""
        if self._index is None:
            if self._read:  # it failed: building again would cost as much, over nodes already used up
                raise RecipeParserError("The document's objects could not be indexed by @id.")
            self._read = True
            self._index = _index(self._nodes)
        return self._index.get(reference, {})


def _index(nodes: Iterable[Mapping[str, Any]]) -> _Index:
    index: _Index = {}
    for node in nodes:
        reference = node.get("@id")
        if not isinstance(reference, str):
            continue
        fields = index.setdefault(reference, {})
        for key in (*_ADDRESS_FIELDS, "name"):
            value = node.get(key)
            if value and key not in fields:
                fields[key] = video_title(value) if key == "name" else _address(value)
    return index


def _address(stated: Any) -> Optional[str]:
    """The YouTube or Vimeo video an address field names, or None."""
    text = unescaped(stated) if isinstance(stated, str) else None
    return _read(text) if text is not None else None


def _is_stated(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def named_video(recipe: Mapping[str, Any], by_id: NodesById) -> Optional[StatedVideo]:
    """The video a schema.org Recipe names (R1), or None when it names none.

    ``by_id`` holds the objects of the Recipe's document, read only to follow an ``@id``. Of a list, the
    first entry that is a YouTube or Vimeo video is taken, else its first object or address.
    """
    value = recipe.get("video")
    first: Optional[StatedVideo] = None
    for item in value if isinstance(value, list) else [value]:
        video = _entry(item, by_id)
        if video is None:
            continue
        if video.address is not None:
            return video
        first = first or video
    return first


def _entry(item: Any, by_id: NodesById) -> Optional[StatedVideo]:
    """One entry of ``video``, its address None when it has no YouTube or Vimeo one; None for an entry
    that names no video. What the entry states wins; the objects of its ``@id`` give what it leaves out."""
    if isinstance(item, str):
        return StatedVideo(_address(item)) if _is_stated(item) else None
    # An object of blank fields is a template's empty slot: counted, the page's own player is never read.
    if not isinstance(item, Mapping) or not any(_is_stated(item.get(key)) for key in _NAMING_FIELDS):
        return None
    reference = item.get("@id")
    elsewhere = by_id.stated(reference) if isinstance(reference, str) else {}
    address = None
    for key in _ADDRESS_FIELDS:
        own = item.get(key)
        address = _address(own) if own else elsewhere.get(key)
        if address is not None:
            break
    name = item.get("name")
    return StatedVideo(address, video_title(name) if name else elsewhere.get("name"))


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
