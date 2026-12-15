"""Cayenne's help guide, fetched and held for POST /assist/ask.

``GET HELP_CORPUS_URL`` returns the guide as JSON (see ``parse_corpus`` for the shape). One
``HelpCorpus`` per process fetches it at the first question and then at most every 300 s, with a
3 s timeout, and no sooner than 30 s after a failed attempt. A copy is served until it is 24 hours
old (counted from the last successful fetch); after that ``get()`` gives ``None``. A failed refresh
is logged with its reason and the held copy's age, never with the body.

One fetch at a time: ``get()`` holds a lock while it fetches, so concurrent handlers wait for the
one fetch (at most 3 s) instead of each making their own.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Literal, cast

import httpx

from recipeparser.exceptions import CorpusShapeError

logger = logging.getLogger(__name__)

REFRESH_AFTER_SECS = 300.0
RETRY_AFTER_FAILURE_SECS = 30.0
SERVE_UNTIL_SECS = 24 * 3600.0
FETCH_TIMEOUT_SECS = 3.0

_KINDS = ("guide", "trouble")


@dataclass(frozen=True)
class Section:
    id: str
    kind: Literal["guide", "trouble"]
    title: str
    text: str


@dataclass(frozen=True)
class Corpus:
    version: str
    sections: tuple[Section, ...]
    screens: frozenset[str]
    os: frozenset[str]
    browsers: frozenset[str]

    @property
    def trouble_ids(self) -> frozenset[str]:
        return frozenset(s.id for s in self.sections if s.kind == "trouble")


def _string(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise CorpusShapeError(f"{what} is not a string")
    return value


def _strings(data: dict, key: str) -> frozenset[str]:
    value = data.get(key)
    if not isinstance(value, list):
        raise CorpusShapeError(f"{key} is missing or not a list")
    return frozenset(_string(item, f"{key} entry") for item in value)


def _section(raw: object, index: int) -> Section:
    if not isinstance(raw, dict):
        raise CorpusShapeError(f"sections[{index}] is not an object")
    for key in ("id", "kind", "title", "text"):
        if key not in raw:
            raise CorpusShapeError(f"sections[{index}] has no {key}")
    section_id = _string(raw["id"], f"sections[{index}] id")
    if not section_id:
        raise CorpusShapeError(f"sections[{index}] id is empty")
    kind = raw["kind"]
    if kind not in _KINDS:
        raise CorpusShapeError(f"sections[{index}] kind is not one of guide, trouble")
    title = _string(raw["title"], f"sections[{index}] title")
    if not title.strip():
        raise CorpusShapeError(f"sections[{index}] title is empty")
    text = _string(raw["text"], f"sections[{index}] text")
    if not text.strip():
        raise CorpusShapeError(f"sections[{index}] text is empty")
    return Section(section_id, cast(Literal["guide", "trouble"], kind), title, text)


def parse_corpus(data: object) -> Corpus:
    """The guide from its parsed JSON, or ``CorpusShapeError`` naming what is wrong."""
    if not isinstance(data, dict):
        raise CorpusShapeError("guide is not an object")
    version = data.get("version")
    if not isinstance(version, str) or not version:
        raise CorpusShapeError("version is missing or not a string")
    raw_sections = data.get("sections")
    if not isinstance(raw_sections, list):
        raise CorpusShapeError("sections is missing or not a list")
    if not raw_sections:
        raise CorpusShapeError("sections is empty")
    sections = tuple(_section(raw, i) for i, raw in enumerate(raw_sections))
    seen: set[str] = set()
    for section in sections:
        if section.id in seen:
            raise CorpusShapeError(f"duplicate section id {section.id!r}")
        seen.add(section.id)
    return Corpus(version, sections, _strings(data, "screens"), _strings(data, "os"), _strings(data, "browsers"))


class HelpCorpus:
    def __init__(
        self,
        url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._url = url
        self._clock = clock
        self._client = httpx.Client(timeout=FETCH_TIMEOUT_SECS, transport=transport)
        self._lock = threading.Lock()
        self._corpus: Corpus | None = None
        self._fetched_at = 0.0
        self._failed_at: float | None = None

    def get(self) -> Corpus | None:
        """The held guide, refreshed when due; ``None`` when there is none or it is 24 hours old."""
        with self._lock:
            now = self._clock()
            if self._due(now):
                self._refresh(now)
            if self._corpus is not None and now - self._fetched_at < SERVE_UNTIL_SECS:
                return self._corpus
            return None

    def _due(self, now: float) -> bool:
        if self._failed_at is not None and now - self._failed_at < RETRY_AFTER_FAILURE_SECS:
            return False
        return self._corpus is None or now - self._fetched_at >= REFRESH_AFTER_SECS

    def _refresh(self, now: float) -> None:
        try:
            corpus = self._fetch()
        except (httpx.HTTPError, ValueError, CorpusShapeError) as exc:
            self._failed_at = now
            logger.error("help_corpus refresh failed reason='%s' age=%s", _reason(exc), self._age(now))
            return
        self._corpus, self._fetched_at, self._failed_at = corpus, now, None

    def _fetch(self) -> Corpus:
        response = self._client.get(self._url)
        if response.status_code != 200:
            raise _Status(response.status_code)
        try:
            data = response.json()
        except ValueError:
            raise _NotJson() from None
        return parse_corpus(data)

    def _age(self, now: float) -> str:
        return "none" if self._corpus is None else str(int(now - self._fetched_at))


class _Status(ValueError):
    """The guide's host answered with a status other than 200."""

    def __init__(self, status: int) -> None:
        super().__init__(f"status {status}")


class _NotJson(ValueError):
    """The guide's body was not JSON."""

    def __init__(self) -> None:
        super().__init__("not json")


def _reason(exc: Exception) -> str:
    """What to log for a failed refresh: never the body, and an exception's text only where it is ours."""
    if isinstance(exc, (_Status, _NotJson, CorpusShapeError)):
        return str(exc)
    return type(exc).__name__
