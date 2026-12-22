"""
recipeparser/core/citation.py — where a recipe came from, as four columns.

Provenance is written as structured citation fields at insert time, derived
deterministically wherever a deterministic source exists (design 2026-09-11).
The four facts are the whole citation: the free-text `source` column is no
longer written (Cayenne F-1109, source integrity design 2026-12-20). This module
is the one place the derivation lives: readers call the constructors and
`source_citation`, and `assemble()` calls `resolve_citation`.

It also holds the one cleaning rule for a recipe's link, `clean_source_url`,
which `assemble()` applies to every address it writes.

Pure: no I/O, no imports from recipeparser.io or recipeparser.adapters.
`normalise_key` and `host_of` are mirrored in the Cayenne client
(`cayenne-web/src/lib/domain/citation.ts`), and `clean_source_url` in
`cayenne-web/src/lib/domain/sourceUrl.ts`; tests/fixtures/citation_keys.json and
tests/fixtures/source_url_cleaning.json are the contracts both must satisfy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple, Optional
from urllib.parse import urlparse

KINDS = ("book", "web", "periodical", "person", "unknown")
AUTO_IMPORT_STRINGS = ("EPUB Auto-Import", "PDF Auto-Import")

_BOOK_SEPARATOR = " \u2014 "  # " — ", what the book readers wrote between title and author
_SCHEME_AND_WWW = re.compile(r"^(https?://)?(www\.)?", re.I)
_HTTP = re.compile(r"^https?://", re.I)
_QUOTES = re.compile("[\u2018\u2019\u201c\u201d'\"`]")
_SEPARATORS = re.compile("[\\s\\-\u2013\u2014_.,:;/]+")
_DOMAIN = re.compile(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+$", re.I)
_DOMAIN_THEN_TEXT = re.compile(r"^(?P<host>(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+)\s+(?P<rest>\S.*)$", re.I)
_PORT = re.compile(r":\d*$")
# Tracking parameters, matched by lower-cased name; `utm_` is matched by prefix. Nothing else is removed.
_TRACKING_PARAMS = frozenset(
    {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igsh", "igshid", "sfnsn", "jplx", "_ga", "si"}
)


@dataclass(frozen=True)
class Citation:
    kind: str
    key: Optional[str]
    title: Optional[str]
    author: Optional[str]

    def display(self) -> Optional[str]:
        """The citation as one line, for an export's free-text source field: 'Title — Author', or the title."""
        if self.title and self.author:
            return f"{self.title}{_BOOK_SEPARATOR}{self.author}"
        return self.title


def paprika_source(title: Optional[str], author: Optional[str]) -> str:
    """
    Paprika's one free-text `source` field, from a recipe's citation title and author: 'Title — Author',
    the title, or '' (Cayenne F-1109). Both archive writers use it, so a Paprika and a Cayenne export agree.
    """
    return Citation("unknown", None, title, author).display() or ""


def _clean(value: Optional[str]) -> Optional[str]:
    stripped = (value or "").strip()
    return stripped or None


_DOMAIN_PATH = re.compile(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+/\S*$", re.I)


def _site_name(value: Optional[str]) -> Optional[str]:
    """A stated site name, or None when it is an address rather than a name (Cayenne F-878)."""
    name = _clean(value)
    if name is None or _HTTP.match(name) or _DOMAIN.match(name) or _DOMAIN_PATH.match(name):
        return None
    return name


def normalise_key(value: str) -> str:
    """The key two source strings share when a cook would call them one source. Never shown."""
    v = value.strip().lower()
    v = _SCHEME_AND_WWW.sub("", v, count=1)
    v = _QUOTES.sub("", v)
    return _SEPARATORS.sub(" ", v).strip()


def host_of(url_or_host: str) -> str:
    """
    The one host rule (shared with Cayenne by tests/fixtures/citation_keys.json): lower case, no
    userinfo, no port, no leading www. A bare domain, with or without a path, passes through the same way.
    """
    v = url_or_host.strip()
    if _HTTP.match(v):
        host = _ascii_host(urlparse(v).hostname or "")
    else:
        authority = v.split("/", 1)[0]
        host = _PORT.sub("", authority[authority.rfind("@") + 1:])
    return host.lower().removeprefix("www.")


def _ascii_host(host: str) -> str:
    """
    An international host name in its ASCII form ('bücher.de' -> 'xn--bcher-kva.de'). It matches Cayenne's
    `hostOf` (the WHATWG URL parser) for the cases in tests/fixtures/citation_keys.json; Python's IDNA 2003
    codec differs from UTS #46 for some names ('ß', 'ς', a zero-width joiner), which the fixture does not
    hold. A name the IDNA codec refuses is kept as given: Cayenne's `hostOf` takes such an address's host
    by hand, unencoded, when `new URL` refuses it.
    """
    if host.isascii():
        return host
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


def clean_source_url(url: Optional[str]) -> Optional[str]:
    """
    The one cleaning rule for a recipe's link (shared with Cayenne by tests/fixtures/source_url_cleaning.json).

    None unless the text starts with http:// or https://, so a stored link always opens a page; otherwise the
    address without its fragment, its tracking parameters and its empty parameters, the rest kept in order. String
    splitting only, so scheme, host case, path and a trailing slash stay as given.
    """
    v = (url or "").strip()
    if not _HTTP.match(v):
        return None
    no_fragment = v.split("#", 1)[0]
    base, has_query, query = no_fragment.partition("?")
    if not has_query:
        return no_fragment
    kept = [pair for pair in query.split("&") if pair and not _is_tracking(pair.split("=", 1)[0].lower())]
    return f"{base}?{'&'.join(kept)}" if kept else base


def _is_tracking(name: str) -> bool:
    return name.startswith("utm_") or name in _TRACKING_PARAMS


def book_citation(title: Optional[str], author: Optional[str]) -> Citation:
    """A book the reader knows by its metadata; without a title it is an unknown source, with no key."""
    clean_title = _clean(title)
    if clean_title is None:
        return Citation("unknown", None, None, None)
    return Citation("book", normalise_key(clean_title), clean_title, _clean(author))


def web_citation(url_or_host: str, site_name: Optional[str] = None, byline: Optional[str] = None) -> Citation:
    """A page: the key is the host; the title is the site's stated name, else the host."""
    host = host_of(url_or_host)
    return Citation("web", host, _clean(site_name) or host, _clean(byline))


class Classified(NamedTuple):
    rule: int
    citation: Citation


def classify_source(text: Optional[str], byline: Optional[str] = None) -> Classified:
    """
    The design's ordered rules over a free-text source string; first match wins.
    The rule number is returned so a caller can say which rule read the string.
    """
    value = _clean(text)
    author = _clean(byline)
    if value is None:
        return Classified(1, Citation("unknown", None, None, author))
    if _BOOK_SEPARATOR in value:
        title, book_author = (part.strip() for part in value.split(_BOOK_SEPARATOR, 1))
        return Classified(2, book_citation(title, book_author or author))
    if value in AUTO_IMPORT_STRINGS:
        return Classified(3, Citation("unknown", None, None, None))
    if _DOMAIN.match(value) or _HTTP.match(value):
        return Classified(4, web_citation(value, byline=author))
    domain_then_text = _DOMAIN_THEN_TEXT.match(value)
    if domain_then_text:
        return Classified(5, web_citation(domain_then_text.group("host"), byline=domain_then_text.group("rest")))
    if value.lower() == "gemini":
        # The model named itself. A prompt defect, fixed alongside; the value is not a source.
        return Classified(6, Citation("unknown", None, None, None))
    return Classified(7, Citation("person", normalise_key(value), value, author))


def source_citation(source: Optional[str], url: Optional[str]) -> Citation:
    """A stated source first, else the web page the recipe came from, else no citation."""
    if source:
        return classify_source(source).citation
    if url and _HTTP.match(url):
        return web_citation(url)
    return classify_source(None).citation


def resolve_citation(known: Optional[Citation], stated_source: Optional[str], byline: Optional[str]) -> Citation:
    """
    The reader's knowledge beats the model's reading; the model fills only what the reader could not.

    A book with metadata, and an unknown book, are settled by the reader. A page keeps its host as
    the key and takes the site's stated name and the byline from the model; a stated "name" that is a
    URL or a bare host is not one, and the page keeps its own title (Cayenne F-878). With nothing known, the
    model's stated source is classified by the ordered rules of `classify_source`.
    """
    if known is None:
        return classify_source(stated_source, byline).citation
    if known.kind == "web":
        return Citation("web", known.key, _site_name(stated_source) or known.title, known.author or _clean(byline))
    return known
