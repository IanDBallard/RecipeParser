"""recipeparser/core/video.py — the rules for a recipe's one video.

One form per video, its title as plain text, and what may be stored (video links design R3, R4, R9).
Every input is a page's or a file's own text, so nothing here raises on any string.

Pure: no I/O, no imports from recipeparser.io or recipeparser.adapters.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from typing import Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

from recipeparser.core.db_text import storable_text

log = logging.getLogger(__name__)

# The database's own checks on recipes.video_url and recipes.video_title.
_MAX_ADDRESS = 2000
_MAX_TITLE = 200
_HTTP = re.compile(r"https?://", re.IGNORECASE)

_HOSTS = frozenset({"youtube.com", "youtube-nocookie.com", "youtu.be", "vimeo.com", "player.vimeo.com"})
_HOST_PREFIX = re.compile(r"^(?:www|m|music)\.")
_YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")
# Eleven characters, like an id, but a playlist's player and a channel's live player.
_NOT_AN_ID = frozenset({"videoseries", "live_stream"})
_YOUTUBE_PATHS = frozenset({"embed", "shorts", "live"})
_VIMEO_ID = re.compile(r"[0-9]+")
_VIMEO_HASH = re.compile(r"[0-9a-f]+")
# Nine digits at most: an absurd start would make the address too long, and lose the video with it.
_SECONDS = re.compile(r"([0-9]{1,9})s?")
# A tag only: "Stew < 30 minutes" is text.
_TAG = re.compile(r"<[A-Za-z/!][^<>]*>")


@dataclass(frozen=True)
class StatedVideo:
    """The video a source states. ``address`` None means the recipe's own page plays it (R1)."""

    address: Optional[str]
    title: Optional[str] = None


def unescaped(text: str) -> Optional[str]:
    """``text`` with its HTML entities decoded, or None when one cannot be read.

    ``html.unescape`` raises on a numbered entity of more digits than Python turns into a number.
    """
    try:
        return html.unescape(text)
    except ValueError:
        log.info("Video: an HTML entity that cannot be read")
        return None


def canonical_video(url: str) -> Optional[str]:
    """The one form of a YouTube or Vimeo video's address (R3); None when it is not one such video."""
    try:
        parts = urlsplit(url.strip())
        host = _HOST_PREFIX.sub("", parts.hostname or "", count=1)
    except ValueError:
        log.info("Video: an address that cannot be parsed")
        return None
    if parts.scheme not in ("http", "https") or host not in _HOSTS:
        return None
    path = [segment for segment in parts.path.split("/") if segment]
    query = dict(parse_qsl(parts.query))
    start = _start(query, dict(parse_qsl(parts.fragment)))
    if host in ("vimeo.com", "player.vimeo.com"):
        return _vimeo(host, path, query, start)
    return _youtube(host, path, query, start)


def _start(*places: dict[str, str]) -> Optional[str]:
    """The seconds a video starts at, from ``t`` or ``start``, when one is a number of seconds."""
    for place in places:
        for name in ("t", "start"):
            stated = _SECONDS.fullmatch(place.get(name, ""))
            if stated:
                return stated.group(1)
    return None


def _youtube(host: str, path: list[str], query: dict[str, str], start: Optional[str]) -> Optional[str]:
    if host == "youtu.be":
        video = path[0] if len(path) == 1 else ""
    elif path == ["watch"]:
        video = query.get("v", "")
    else:
        video = path[1] if len(path) == 2 and path[0] in _YOUTUBE_PATHS else ""
    if video in _NOT_AN_ID or not _YOUTUBE_ID.fullmatch(video):
        return None
    return f"https://www.youtube.com/watch?v={video}" + (f"&t={start}" if start else "")


def _vimeo(host: str, path: list[str], query: dict[str, str], start: Optional[str]) -> Optional[str]:
    """``vimeo.com/{id}``, an unlisted video's hash kept: without it the video does not open."""
    if host == "player.vimeo.com":
        if len(path) != 2 or path[0] != "video":
            return None
        video, secret = path[1], query.get("h", "")
    elif len(path) in (1, 2):
        video, secret = path[0], path[1] if len(path) == 2 else ""
        stated = query.get("h", "")
        if not secret and _VIMEO_HASH.fullmatch(stated):
            secret = stated
    else:
        return None
    if not _VIMEO_ID.fullmatch(video) or (secret and not _VIMEO_HASH.fullmatch(secret)):
        return None
    address = f"https://vimeo.com/{video}" + (f"/{secret}" if secret else "")
    return address + (f"#t={start}s" if start else "")


def video_title(raw: object) -> Optional[str]:
    """A video's title as plain text, white space collapsed, cut at 200 characters (R4); None when empty."""
    if not isinstance(raw, str):
        return None
    text = unescaped(raw)
    if text is None:
        return None
    plain = " ".join(_TAG.sub(" ", text).split())
    return plain[:_MAX_TITLE].rstrip() or None


def settled_video(stated: Optional[StatedVideo], page: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """The address and title to store (R9): ``page`` for a video the page itself plays, and nothing the
    database would refuse, since one refused value fails the whole recipe."""
    if stated is None:
        return None, None
    address = storable_text(stated.address if stated.address is not None else page)
    if address is None or not _is_storable_address(address):
        log.info("Video: not kept, it has no address the database takes")
        return None, None
    title = storable_text(stated.title)
    if title is not None and (not title.strip() or len(title) > _MAX_TITLE):
        log.info("Video: title not kept, it is blank or too long")
        title = None
    return address, title


def _is_storable_address(address: str) -> bool:
    """An http(s) address of at most 2,000 characters that names a host. White space inside it is left:
    the app accepts such an address, and a restore must not lose it."""
    if len(address) > _MAX_ADDRESS or not _HTTP.match(address):
        return False
    try:
        parts = urlsplit(address)
        parts.port  # raises on a port that is not a number
    except ValueError:
        return False
    return bool((parts.hostname or "").strip())
