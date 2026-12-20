"""
url.py — Reader for web URLs via the r.jina.ai proxy, with a direct fallback.

Fetches the Markdown-rendered content of a URL using the Jina AI reader
service (``https://r.jina.ai/<url>``), which strips navigation, ads, and
boilerplate and returns clean article text suitable for recipe extraction.

When Jina refuses or fails (an HTTP error, a timeout, a blank page, a
bot-protection challenge), the page is fetched directly with a browser
user-agent and read from its schema.org Recipe JSON-LD, or failing that from
its visible text. Jina answers 451 for whole domains it will not read —
seriouseats.com, 2026-10-02 — and those sites serve the page itself to an
ordinary GET.

A page that comes back very short (``SHORT_PAGE_CHARS``) is read again after a
pause, past Jina's stored copy, then directly, and the longest reading is kept
(Cayenne F-914).

With ``PAGE_FETCH_PROXY`` set, the direct fetch (never Jina's) goes through that
HTTP proxy: in production the owner's Raspberry Pi, so the page is fetched from
a home connection rather than the VM's Google Cloud address, which Dotdash
Meredith answers with 402. A proxy that cannot be reached is skipped.

This reader is intentionally thin — all AI work happens downstream in the
pipeline stages.

Usage::

    reader = UrlReader()
    chunks = reader.read("https://www.seriouseats.com/some-recipe")
    # → [Chunk(text="...", input_type=InputType.URL, source_url="https://...",
    #          citation=Citation("web", "seriouseats.com", "seriouseats.com", None))]
"""

from __future__ import annotations

import functools
import html as html_mod
import http.cookiejar
import io
import ipaddress
import json
import logging
import os
import re
import socket
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests  # type: ignore[import-untyped]
import urllib3
from bs4 import BeautifulSoup  # type: ignore[import-untyped]

from recipeparser.core.citation import host_of, web_citation
from recipeparser.core.models import Chunk, InputType
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._recipe_text import iso_duration_words
from recipeparser.io.readers.fetch_watchdog import Watchdog, WatchedAdapter

log = logging.getLogger(__name__)

_JINA_PREFIX = "https://r.jina.ai/"
# Jina answers an address it read lately from its stored copy; this asks it to read the page anew.
_JINA_FRESH_HEADERS = {"x-no-cache": "true"}
_REQUEST_TIMEOUT = 30  # seconds
_MAX_REDIRECTS = 5
# Statuses that mean "this site will not serve an automated reader": 402 is
# pay-per-crawl (seriouseats.com answered it to the server, 2026-10-02, while
# serving a browser), 451 is what Jina answers for a domain it will not read.
_REFUSING_STATUSES = frozenset({401, 402, 403, 451})
PASTE_INSTEAD = "Open it in your browser, copy the recipe and paste its text in place of the link."
_MAX_HTML_CHARS = 3_000_000
# The most of a page's body fetch_page_html and fetch_page_meta read; past it page_get raises "is larger than 10 MB.".
MAX_PAGE_BYTES = 10_000_000
# A page read shorter than this is doubted: Jina answered 376 characters for a recipe page that
# gave 7,729 moments later (umamigirl.com, 2026-11-29; Cayenne F-914). A real recipe this short
# costs one more read, and its text stands.
SHORT_PAGE_CHARS = 600
SHORT_PAGE_PAUSE = 3.0  # seconds before the second read
_SHORT_PAGE_LOG_CHARS = 400

PAGE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)
_PAGE_HEADERS = {
    "User-Agent": PAGE_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
#: The page fetch's headers, for the URL import's page-meta GET (adapters/api.py), which goes the same way.
PAGE_HEADERS = _PAGE_HEADERS

# An HTTP proxy the page fetches (never Jina's) leave through, e.g. "http://100.70.123.60:8888".
# On the production VM it is the owner's Raspberry Pi on the tailnet, so a page is fetched
# from a home connection: from the VM's Google Cloud address Dotdash Meredith's sites answer
# 402 (pay-per-crawl) to every request (2026-11-15). Unset or blank: no proxy.
PAGE_FETCH_PROXY_ENV = "PAGE_FETCH_PROXY"
_PROXY_CONNECT_TIMEOUT = 10  # seconds: an unreachable proxy is given up on quickly, then skipped


def is_short_page(text: str) -> bool:
    """True when a page's text is too short to be trusted as the whole page (Cayenne F-914)."""
    return len(text.strip()) < SHORT_PAGE_CHARS


def page_fetch_proxy() -> Optional[str]:
    """The proxy URL page fetches use, or None."""
    value = os.environ.get(PAGE_FETCH_PROXY_ENV, "").strip()
    return value or None


def is_cloudflare_challenge(headers: Any) -> bool:
    """True when Cloudflare says it answered with a challenge, whatever the page is titled.

    Dotdash Meredith's challenge page is titled "Simple Page", which the title check
    (``looks_like_html_challenge``) never knew (2026-11-15).
    """
    try:
        value = headers.get("cf-mitigated") or ""
    except AttributeError:
        return False
    return isinstance(value, str) and value.strip().lower() == "challenge"


def _is_private_address(addr: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """True for any address that is not a public unicast one.

    ``is_global`` catches what ``is_private`` does not: the shared address space 100.64.0.0/10
    (CGNAT, and the tailnet the page proxy sits on) is neither private nor global (Cayenne F-1080).
    """
    return (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
    )


def is_unsafe_fetch_target(url: str) -> bool:
    """True when ``url`` must not be GET-ed server-side.

    A recipe URL is user-submitted and fetched server-side, so it is exactly
    the shape of an SSRF vector: refuse anything that is not a plain http(s)
    request to a public host, before the GET. No DNS resolution is performed
    here — a hostname that only resolves to a private address is not caught,
    but a bare IP literal (the common probe, e.g. the cloud metadata address)
    and the obvious hostnames are. ``_resolves_to_public`` adds the DNS check
    for the reader's direct fetch, whose whole body becomes recipe text.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return True
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return _is_private_address(addr)


def _resolves_to_public(host: str) -> bool:
    """True when every address ``host`` resolves to is public; False if it does not resolve.

    Checked before each hop of the direct fetch. requests resolves the name
    again when it connects, so a rebinding DNS server can still win that race;
    this stops the plain case of a public-looking name pointed at 10.x or
    169.254.169.254.
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    addrs = {str(info[4][0]) for info in infos}
    try:
        return bool(addrs) and not any(_is_private_address(ipaddress.ip_address(a.split("%")[0])) for a in addrs)
    except ValueError:
        return False


@dataclass(frozen=True)
class PageMeta:
    """What a page says about itself in its <head>: the hero image and the description.

    ``images`` are the pictures its JSON-LD Recipe declares, in its own order: the candidates
    after ``image_url`` when the food check refuses it (Cayenne F-209).
    """

    image_url: Optional[str]
    description: Optional[str]
    images: Tuple[str, ...] = ()
    # The times its JSON-LD Recipe states, as words ("1 hr 35 min"); None for one it leaves out.
    # The source's own statement, so the model cannot drop them (Cayenne F-877).
    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    total_time: Optional[str] = None


_CHALLENGE_TITLE_RE = re.compile(r"^Title:\s*Just a moment", re.IGNORECASE)
_PERIMETERX_TITLE_RE = re.compile(r"^Title:\s*Access to this page has been denied", re.IGNORECASE)


def looks_like_bot_challenge(text: str) -> bool:
    """True for a Jina-rendered bot-protection interstitial, not real content.

    Two walls, each a title plus the support line it always prints, since a
    recipe page combining both by coincidence is vanishingly unlikely:

    - Cloudflare-style JS challenges (and clones, e.g. BigScoots' "Security
      Verification") title themselves "Just a moment..." and print a Ray ID.
    - PerimeterX (HUMAN) walls title themselves "Access to this page has been
      denied." and print a Reference ID (thekitchn.com, 2026-11-08: the wall
      came back as a 200 and the job said "no recipes found").
    """
    head = text[:200]
    if _CHALLENGE_TITLE_RE.match(head):
        return "Ray ID" in text
    if _PERIMETERX_TITLE_RE.match(head):
        return "Reference ID" in text
    return False


_HTML_CHALLENGE_TITLE_RE = re.compile(
    r"<title[^>]*>\s*(?:Just a moment|Attention Required|Access denied|Access to this page has been denied"
    r"|Security Verification)",
    re.IGNORECASE,
)


def looks_like_html_challenge(html: str) -> bool:
    """True for a bot-protection interstitial fetched directly, before Jina's rendering.

    The title, or the vendor's own challenge script: Cloudflare's under
    /cdn-cgi/challenge-platform/, PerimeterX's from captcha.px-cdn.net.
    """
    head = html[:20_000]
    return (
        bool(_HTML_CHALLENGE_TITLE_RE.search(head))
        or "/cdn-cgi/challenge-platform/" in head
        or "captcha.px-cdn.net" in head
    )


def _iter_json_ld_nodes(value: Any) -> Iterator[Dict[str, Any]]:
    """Every dict in a JSON-LD document: top-level lists, ``@graph`` and nesting alike."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from _iter_json_ld_nodes(child)
    elif isinstance(value, list):
        for item in value:
            yield from _iter_json_ld_nodes(item)


def _is_recipe_node(node: Dict[str, Any]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.split("/")[-1].lower() == "recipe" for k in kinds)


def json_ld_recipes(data: Any) -> Iterator[Dict[str, Any]]:
    """Every schema.org Recipe node in a parsed JSON-LD document, in document order.

    A node reachable twice (a WebPage's ``mainEntity`` that is also in ``@graph``) is yielded once.
    """
    seen: set[int] = set()
    for node in _iter_json_ld_nodes(data):
        if id(node) not in seen and _is_recipe_node(node):
            seen.add(id(node))
            yield node


def _json_ld_recipes(html: str) -> Iterator[Dict[str, Any]]:
    """Every schema.org Recipe a page declares in its JSON-LD scripts, in order.

    A script that is not valid JSON is skipped, not raised: some sites ship one
    broken block beside the good one.
    """
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw, strict=False)
        except ValueError:
            continue
        yield from json_ld_recipes(data)


def find_json_ld_recipe(html: str) -> Optional[Dict[str, Any]]:
    """The first schema.org Recipe a page declares in a JSON-LD script, or None."""
    return next(_json_ld_recipes(html), None)


def _clean(value: Any) -> str:
    """A JSON-LD string as plain text: entities decoded, stray tags dropped, whitespace collapsed."""
    if value is None:
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    if not isinstance(value, str):
        return ""
    text = html_mod.unescape(value)
    if "<" in text:
        text = BeautifulSoup(text, "html.parser").get_text(" ")
    return re.sub(r"\s+", " ", text).strip()


def _strings(value: Any) -> List[str]:
    """A JSON-LD value that may be one string or a list of them, as a list of clean strings."""
    items = value if isinstance(value, list) else [value]
    return [c for c in (_clean(v.get("name") if isinstance(v, dict) else v) for v in items) if c]


def _duration(value: Any) -> str:
    """An ISO-8601 duration ("PT1H30M") as words ("1 hr 30 min"); anything else as given."""
    return iso_duration_words(_clean(value))


def _instruction_lines(value: Any) -> List[str]:
    """recipeInstructions in any of its shapes: a string, strings, HowToSteps, HowToSections."""
    if isinstance(value, str):
        return [line for line in (_clean(p) for p in re.split(r"\n+", html_mod.unescape(value))) if line]
    if isinstance(value, dict):
        if "itemListElement" in value:
            heading = _clean(value.get("name"))
            steps = _instruction_lines(value["itemListElement"])
            return ([f"{heading}:"] if heading else []) + steps
        text = _clean(value.get("text") or value.get("name"))
        return [text] if text else []
    if isinstance(value, list):
        lines: List[str] = []
        for item in value:
            lines.extend(_instruction_lines(item))
        return lines
    return []


def recipe_name(recipe: Dict[str, Any]) -> str:
    """The cleaned ``name`` of a schema.org Recipe node, else its ``headline``, else ""."""
    return _clean(recipe.get("name") or recipe.get("headline"))


def _recipe_ingredients(recipe: Dict[str, Any]) -> List[str]:
    return _strings(recipe.get("recipeIngredient") or recipe.get("ingredients"))


def _recipe_steps(recipe: Dict[str, Any]) -> List[str]:
    return _instruction_lines(recipe.get("recipeInstructions"))


def has_recipe_text(recipe: Dict[str, Any]) -> bool:
    """Whether a schema.org Recipe node carries at least one ingredient or one instruction line.

    A name alone is not a recipe.
    """
    return bool(_recipe_ingredients(recipe) or _recipe_steps(recipe))


def is_whole_recipe(recipe: Dict[str, Any]) -> bool:
    """Whether a schema.org Recipe node carries at least one ingredient and one instruction line."""
    return bool(_recipe_ingredients(recipe) and _recipe_steps(recipe))


def declares_whole_recipe(html: str) -> bool:
    """Whether any schema.org Recipe the page declares carries both an ingredient and a step.

    A site's collection page may declare a Recipe too: BBC Good Food's "Leftover rice recipes" names
    itself as its one ingredient and gives no steps (2026-12-14)."""
    return any(is_whole_recipe(recipe) for recipe in _json_ld_recipes(html))


def recipe_json_ld_to_text(recipe: Dict[str, Any]) -> str:
    """A schema.org Recipe as plain text laid out like a recipe page, for the extract stage."""
    out: List[str] = []
    name = recipe_name(recipe)
    if name:
        out += [f"# {name}", ""]
    description = _clean(recipe.get("description"))
    if description:
        out += [description, ""]
    facts = [
        ("Yield", ", ".join(_strings(recipe.get("recipeYield")))),
        ("Prep time", _duration(recipe.get("prepTime"))),
        ("Cook time", _duration(recipe.get("cookTime"))),
        ("Total time", _duration(recipe.get("totalTime"))),
    ]
    fact_lines = [f"{label}: {value}" for label, value in facts if value]
    if fact_lines:
        out += fact_lines + [""]
    ingredients = _recipe_ingredients(recipe)
    if ingredients:
        out += ["Ingredients", ""] + [f"- {i}" for i in ingredients] + [""]
    steps = _recipe_steps(recipe)
    if steps:
        out += ["Directions", ""]
        n = 0
        for step in steps:
            if step.endswith(":"):
                out.append(step)
            else:
                n += 1
                out.append(f"{n}. {step}")
        out.append("")
    return "\n".join(out).strip()


_NON_CONTENT_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe", "nav", "header", "footer", "aside", "form",
)


def page_text_from_html(html: str) -> str:
    """The text a reader would get from a page: its Recipe JSON-LD, else its visible article text."""
    recipe = find_json_ld_recipe(html)
    if recipe is not None:
        text = recipe_json_ld_to_text(recipe)
        if text:
            return text
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_NON_CONTENT_TAGS):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    return str(root.get_text("\n", strip=True))


_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_IMAGE_KEYS = ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src")
_DESCRIPTION_KEYS = ("description", "og:description", "twitter:description")


def _meta_tags(html: str) -> Dict[str, str]:
    """property/name → content for every <meta> tag, first occurrence winning."""
    found: Dict[str, str] = {}
    for tag in _META_TAG_RE.findall(html):
        attrs = {}
        for m in _ATTR_RE.finditer(tag):
            attrs[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        content = html_mod.unescape(attrs.get("content") or "").strip()
        if key and content and key not in found:
            found[key] = content
    return found


def _has_space_or_control(text: str) -> bool:
    """True when ``text`` holds whitespace or a control character, which ``urlparse`` and ``urljoin`` strip silently."""
    return any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in text)


def is_absolute_http(url: str) -> bool:
    """
    True for an http(s) address that parses and names a host. A prefix test let "http://[bad/…"
    (which ``urlparse`` refuses) and "https://" through (Fix Roadmap F-110).

    An address holding whitespace or a control character is refused: ``urlparse`` strips a newline
    or a tab, so "https://a.test/b\nc.jpg" would pass, and the picture chooser's size fold cannot
    read it (Cayenne picture ways in, fix round 1).
    """
    if _has_space_or_control(url):
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.hostname)


def page_meta_from_html(html: str) -> PageMeta:
    """
    The hero image and description a page declares in its own <meta> tags.

    The scraper's markdown carries neither reliably — on 2026-09-12 an NYT page
    came back with no og:image line and, as its only image, the Edamam
    "Powered by" logo, while the page's own head named the real photograph.
    An image that is not an absolute http(s) URL naming a host is treated as none.
    """
    tags = _meta_tags(html)
    image = next((tags[k] for k in _IMAGE_KEYS if k in tags), None)
    if image is not None and not is_absolute_http(image):
        image = None
    description = next((tags[k] for k in _DESCRIPTION_KEYS if k in tags), None)
    recipe = _page_recipe(html)
    prep, cook, total = json_ld_times(recipe)
    return PageMeta(
        image_url=image, description=description, images=_json_ld_images(recipe),
        prep_time=prep, cook_time=cook, total_time=total,
    )


def _srcset_largest(srcset: str) -> Optional[str]:
    """The ``srcset`` candidate with the largest ``w`` descriptor; the first of equals, None when empty.

    A candidate is an address (a run without whitespace, which may hold commas) and its descriptors up to
    the next comma, as the HTML standard parses it. A candidate without a ``w`` descriptor ranks as 0.
    """
    best: Optional[str] = None
    best_w = -1
    pos, end = 0, len(srcset)
    while pos < end:
        while pos < end and (srcset[pos].isspace() or srcset[pos] == ","):
            pos += 1
        start = pos
        while pos < end and not srcset[pos].isspace():
            pos += 1
        address, descriptor = srcset[start:pos], ""
        if address.endswith(","):
            address = address.rstrip(",")
        else:
            start = pos
            while pos < end and srcset[pos] != ",":
                pos += 1
            descriptor = srcset[start:pos].strip()
        width = re.fullmatch(r"(\d+)w", descriptor)
        w = int(width.group(1)) if width else 0
        if address and w > best_w:
            best, best_w = address, w
    return best


def page_img_sources(html: str, base: str) -> List[Tuple[str, str]]:
    """Each ``<img>``'s absolute address and its alt, in document order (Cayenne picture ways in, 2).

    The address is the largest-``w`` entry of ``srcset`` or ``data-srcset``, else ``data-src``, else
    ``data-lazy-src``, else ``src``: a lazy-loading page puts a placeholder in ``src``. It is resolved
    against the page's ``<base href>`` when it has one, else against ``base``, so relative and
    protocol-relative addresses count. Only http(s) addresses that ``is_absolute_http`` accepts are
    kept: ``data:``, ``about:``, ``javascript:``, ``blob:`` and the like are dropped, as are tags with no
    address.
    """
    soup = BeautifulSoup(html, "html.parser")
    base_tag = soup.find("base", href=True)
    if base_tag is not None:
        href = str(base_tag["href"]).strip()
        try:
            base = urljoin(base, href)
        except ValueError:
            log.info("page_img_sources: <base href> %r does not parse; resolving against %s.", href, base)
    found: List[Tuple[str, str]] = []
    for img in soup.find_all("img"):
        address: Optional[str] = None
        for attr in ("srcset", "data-srcset"):
            value = img.get(attr)
            if isinstance(value, str) and value.strip():
                address = _srcset_largest(value)
                if address:
                    break
        if not address:
            for attr in ("data-src", "data-lazy-src", "src"):
                value = img.get(attr)
                if isinstance(value, str) and value.strip():
                    address = value.strip()
                    break
        # Checked before urljoin too, which strips a newline or a tab and so would hide one.
        if not address or _has_space_or_control(address):
            continue
        try:
            resolved = urljoin(base, address)
        except ValueError:  # an address that does not parse ("http://[bad") is no picture, as in is_absolute_http
            continue
        if not is_absolute_http(resolved):
            continue
        alt = img.get("alt")
        found.append((resolved, alt if isinstance(alt, str) else ""))
    return found


def _page_recipe(html: str) -> Optional[Dict[str, Any]]:
    """The page's JSON-LD Recipe, read once for its pictures and its times; None without one or unparseable."""
    if "ld+json" not in html.lower():
        return None
    try:
        return find_json_ld_recipe(html)
    except Exception:  # fail-loud.bare-except-ok: page markup never fails the job; logged  # noqa: BLE001
        log.warning("Could not read the page's JSON-LD for its pictures and times — offering none.", exc_info=True)
        return None


def json_ld_times(recipe: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """The prep, cook and total times a JSON-LD Recipe states, as words; None for each it leaves out.

    On 2026-11-26 The Best Yorkshire Pudding came in with prep 5 min and no cook: the times reached the
    model only as text, and it dropped two (Cayenne F-877).
    """
    if recipe is None:
        return None, None, None
    prep, cook, total = (_duration(recipe.get(k)) or None for k in ("prepTime", "cookTime", "totalTime"))
    return prep, cook, total


def _json_ld_images(recipe: Optional[Dict[str, Any]]) -> Tuple[str, ...]:
    """The absolute http(s) pictures a JSON-LD Recipe declares, in order, each once.

    ``image`` is a URL, an ImageObject (``url`` or ``contentUrl``), or a list of either.
    A page without a Recipe, or one whose JSON-LD will not parse, declares none.
    """
    if recipe is None:
        return ()
    value = recipe.get("image")
    found: List[str] = []
    for item in value if isinstance(value, list) else [value]:
        url = item.get("url") or item.get("contentUrl") if isinstance(item, dict) else item
        if isinstance(url, str):
            url = html_mod.unescape(url).strip()
            if is_absolute_http(url) and url not in found:
                found.append(url)
    return tuple(found)


_BADGE_WORDS = frozenset(
    {"logo", "badge", "icon", "sprite", "powered", "pixel", "spacer", "placeholder"}
)


def looks_like_badge(url: str, alt: str = "") -> bool:
    """
    True for an image that is a site's furniture rather than a photograph.

    Judged from the URL's path (with a Next.js ``/_next/image?url=…`` wrapper
    unwrapped) and the alt text: a whole badge-word token in either, an SVG,
    or anything the wrapper serves from ``/assets/``. Badge words are matched
    as whole tokens after splitting on non-alphanumerics, so "iconic-lasagna"
    and "silicone-mold-cookies" are not mistaken for site furniture the way a
    plain substring match would. ``parse_qs`` already percent-decodes the
    wrapper's ``url=`` value; unquoting the whole URL before parsing it (as
    opposed to just the path) would let an inner URL's own encoded
    ``?``/``&``/``=`` characters split into the wrong query parameters.

    An address that does not parse ("http://[bad/…", which ``urlparse``
    refuses with ValueError) is not a photograph either: True, never a raise.
    Both callers in the URL ingest run outside any guard, so a malformed
    og:image or markdown image failed the whole job (Fix Roadmap F-013).
    """
    try:
        parsed = urlparse(url)
    except ValueError:
        return True
    inner = parse_qs(parsed.query).get("url", [""])[0].lower()
    path = unquote(parsed.path).lower()
    if path.endswith(".svg") or inner.endswith(".svg"):
        return True
    if inner.startswith("/assets/") or "/assets/" in inner:
        return True
    haystack = " ".join((path, inner, alt.lower()))
    tokens = set(re.split(r"[^a-z0-9]+", haystack))
    return bool(tokens & _BADGE_WORDS)


class UrlReader(RecipeReader):
    """
    Fetches a URL via the r.jina.ai proxy and returns a single Chunk.

    The Jina reader converts the target page to clean Markdown, removing
    navigation, ads, and other non-content elements. When Jina fails, the page
    is fetched directly (``_read_directly``). The resulting text is returned as
    a single Chunk with ``InputType.URL``.

    Args:
        timeout: HTTP request timeout in seconds (default: 30).
    """

    def __init__(self, timeout: int = _REQUEST_TIMEOUT) -> None:
        self.timeout = timeout

    def read(self, source: str) -> List[Chunk]:
        """
        Fetch ``source`` via r.jina.ai, or directly when Jina fails, and return a single-element list.

        Args:
            source: The target URL to fetch (e.g. ``https://example.com/recipe``).

        Returns:
            A list containing exactly one Chunk with:
            - ``text``: The Markdown content returned by r.jina.ai, or the
              page's own Recipe JSON-LD (else visible text) from the direct fetch.
            - ``input_type``: ``InputType.URL``
            - ``source_url``: The original (non-proxied) URL.
            - ``citation``: a ``web_citation`` of the URL (host-derived key and title)

        Raises:
            UrlFetchError: Jina failed — a non-2xx status, a timeout, any other
                network failure, a page with no text, or a bot-protection
                challenge page (Jina itself got challenged and rendered that
                instead of the article) — and the direct fetch failed too. When
                the site itself refused the direct fetch (``SiteRefusedError``),
                the message says so and suggests pasting the recipe's text, since
                Jina's own status (a 451, say) names Jina's policy, not the
                site's. Any other direct failure is logged and the message is
                Jina's failure, as before the fallback existed. The message is a
                predicate about the URL: the caller prefixes the URL itself.
        """
        from recipeparser.exceptions import SiteRefusedError, UrlFetchError

        try:
            text = self._read_via_jina(source)
            if is_short_page(text):
                text = self._read_short_page_again(source, text)
        except UrlFetchError as jina_error:
            # Best effort: whatever goes wrong in the fallback — a refusal, or a bug in
            # parsing some site's HTML — the job reports a sentence, never a traceback's.
            try:
                text = self._read_directly(source)
            except SiteRefusedError as refusal:
                log.warning(
                    "UrlReader: %s refused both Jina (%s) and the direct fetch (%s)", source, jina_error, refusal
                )
                raise refusal from jina_error
            except Exception as direct_error:
                log.warning("UrlReader: direct fetch of %s failed too: %r", source, direct_error)
                raise jina_error from jina_error.__cause__
            log.warning(
                "UrlReader: Jina failed for %s (%s) — read %d chars from the page directly.",
                source, jina_error, len(text),
            )

        return [
            Chunk(
                text=text,
                input_type=InputType.URL,
                source_url=source,
                citation=web_citation(source),
            )
        ]

    def _read_via_jina(self, source: str, *, fresh: bool = False) -> str:
        """The page as Jina renders it, or a UrlFetchError saying why not; ``fresh`` skips its stored copy."""
        from recipeparser.exceptions import SiteRefusedError, UrlFetchError

        jina_url = f"{_JINA_PREFIX}{source}"
        log.info("UrlReader: fetching %s via %s", source, jina_url)

        try:
            if fresh:
                response = requests.get(jina_url, headers=_JINA_FRESH_HEADERS, timeout=self.timeout)
            else:
                response = requests.get(jina_url, timeout=self.timeout)
            response.raise_for_status()
        except requests.HTTPError as exc:
            status = getattr(exc.response, "status_code", "?")
            # Jina's body names its reason (a 451 for a domain it will not read); the status alone does not.
            reason = getattr(exc.response, "text", "")
            if not isinstance(reason, str):
                reason = ""
            log.warning("UrlReader: Jina answered HTTP %s for %s: %.500s", status, source, reason)
            raise UrlFetchError(f"could not be fetched (HTTP {status}).") from exc
        except requests.Timeout as exc:
            raise UrlFetchError("did not respond in time.") from exc
        except requests.RequestException as exc:
            raise UrlFetchError(f"could not be fetched: {exc}") from exc

        text = response.text
        if not text.strip():
            raise UrlFetchError("contains no readable text.")
        if looks_like_bot_challenge(text):
            # The site's bot protection challenged Jina: a refusal of automated readers, so the
            # job names the site and what to do, as the direct fetch's refusal does (F-480).
            raise SiteRefusedError(
                f"is blocked by the site's bot-protection challenge page. {PASTE_INSTEAD}", host=host_of(source)
            )
        log.info("UrlReader: received %d chars for %s", len(text), source)
        return text

    def _read_short_page_again(self, source: str, first: str) -> str:
        """The longest of ``first``, a fresh Jina read and the direct fetch, stopping at a full page.

        The second read skips Jina's stored copy, which would be the same short page.
        A failed read is logged and ``first`` stands, since Jina did return it; a cancel or a spent
        quota passes through. The job decides what a short page with no recipe means.
        """
        from recipeparser.exceptions import UrlFetchError

        log.warning(
            "UrlReader: only %d chars for %s, reading it again. They start: %.*r",
            len(first), source, _SHORT_PAGE_LOG_CHARS, first,
        )
        time.sleep(SHORT_PAGE_PAUSE)
        best = first
        for read in (functools.partial(self._read_via_jina, fresh=True), self._read_directly):
            try:
                best = max(best, read(source), key=len)
            except (UrlFetchError, requests.RequestException, ValueError) as exc:
                log.warning("UrlReader: reading %s again failed: %r", source, exc)
            if not is_short_page(best):
                break
        return best

    def _read_directly(self, source: str) -> str:
        """The page fetched with a browser user-agent, read from its Recipe JSON-LD or visible text."""
        from recipeparser.exceptions import UrlFetchError

        text = page_text_from_html(fetch_page_html(source, self.timeout))
        if not text.strip():
            raise UrlFetchError("contains no readable text.")
        return text


def _is_google(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("share.google", "google.com") or host.endswith(".google.com")


def resolve_share_link(url: str, timeout: float = _REQUEST_TIMEOUT) -> str:
    """The page a share.google link points to; any other link, or one that leads nowhere usable, as given.

    Android's Google app shares a page as ``https://share.google/<code>``. Jina reads the page
    through it, but the recipe would then name share.google as its source. Google's own redirects
    are followed by hand, each hop checked as the direct fetch's are; the page itself is not fetched.
    """
    if (urlparse(url).hostname or "").lower() != "share.google":
        return url
    target = url
    try:
        for _ in range(_MAX_REDIRECTS):
            if is_unsafe_fetch_target(target):
                break
            if not _is_google(target):
                return target
            if not _resolves_to_public(urlparse(target).hostname or ""):
                break
            response = requests.get(target, headers=_PAGE_HEADERS, timeout=timeout, allow_redirects=False)
            location = response.headers.get("location")
            if not location:
                break
            target = urljoin(target, location)
    except (requests.RequestException, ValueError) as exc:
        log.warning("UrlReader: following %s failed: %r", url, exc)
    log.warning("UrlReader: %s led to no page (last: %s) — keeping the share link.", url, target)
    return url


def page_get(
    url: str, *, timeout: float, max_bytes: Optional[int] = None, total: Optional[float] = None
) -> requests.Response:
    """One guarded GET of a page, with its body read; the one place a page is fetched (Cayenne F-1080).

    ``timeout`` bounds the connect and each read. ``total`` bounds the whole call, wall clock (three
    read timeouts when None): the proxied attempt, the direct fallback, every redirect hop, the
    headers and the body. It is checked before each hop and between reads of the body, and at the
    deadline a watchdog shuts every socket the call has opened, so a reply sent a byte at a time,
    headers or body, ends the call then with "did not respond in time."; a connection that finishes
    connecting after the deadline is shut as it does. The only wait it cannot cut short is a name
    lookup or a TCP connect already in progress at the deadline (``getaddrinfo`` cannot be interrupted,
    and a socket being connected has nothing yet to shut); the connect timeout caps each, and the call
    ends as soon as it does. With ``PAGE_FETCH_PROXY`` set the GET goes through that proxy; a
    proxy that cannot be reached (or cannot open the tunnel) is skipped and the page is fetched
    without it, so the proxy being down is never worse than no proxy.

    Redirects are followed by hand, at most ``_MAX_REDIRECTS``, so every hop passes the private-address
    checks the first does. The body is streamed; with ``max_bytes`` a body past it is refused. The
    response is returned whatever its status, its content read and its connection closed: checking
    the status, the content type and the body is the caller's job.

    Raises ``UrlFetchError`` (not a public web address, a timeout or the budget spent, a network
    failure, a body past ``max_bytes``, too many redirects).
    """
    watch = Watchdog(3 * timeout if total is None else total)
    try:
        with requests.Session() as session:
            # No cookie is kept or sent: a cookie one hop sets is not sent to the next, nor to the
            # direct fallback, as when every hop was its own requests.get.
            session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
            adapter = WatchedAdapter(watch)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            proxy = page_fetch_proxy()
            if proxy:
                try:
                    return _page_get(session, url, proxy, timeout, max_bytes, watch)
                except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
                    log.warning("UrlReader: page proxy %s failed (%r) — fetching %s without it.", proxy, exc, url)
            return _page_get(session, url, None, timeout, max_bytes, watch)
    finally:
        watch.stop()


def _page_get(
    session: requests.Session,
    url: str,
    proxy: Optional[str],
    timeout_s: float,
    max_bytes: Optional[int],
    watch: Watchdog,
) -> requests.Response:
    """``page_get``'s hop loop on ``session``, through ``proxy`` when one is given, by ``watch``'s deadline.

    With a proxy, a ProxyError or a connect timeout propagates for ``page_get`` to retry without it,
    unless the budget is spent.
    """
    from recipeparser.exceptions import UrlFetchError

    proxies = {"http": proxy, "https": proxy} if proxy else None
    timeout: Any = (min(_PROXY_CONNECT_TIMEOUT, timeout_s), timeout_s) if proxy else timeout_s
    for _ in range(_MAX_REDIRECTS + 1):
        watch.check()
        try:
            # A hop's address that does not parse ("http://[bad/x") is not a public web address either.
            public = not is_unsafe_fetch_target(url) and _resolves_to_public(urlparse(url).hostname or "")
        except ValueError:
            public = False
        if not public:
            raise UrlFetchError("is not a public web address.")
        response = None
        try:
            response = session.get(
                url, headers=_PAGE_HEADERS, timeout=timeout, allow_redirects=False, proxies=proxies, stream=True
            )
            location = response.headers.get("location") if response.status_code in (301, 302, 303, 307, 308) else None
            if location:
                try:
                    url = urljoin(url, location)
                except ValueError as exc:
                    raise UrlFetchError("is not a public web address.") from exc
                continue
            _read_body(response, max_bytes, watch)
            return response
        except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
            watch.check()  # a socket the watchdog shut: the budget is spent, not the proxy down
            if proxy:
                raise
            if isinstance(exc, requests.Timeout):
                raise UrlFetchError("did not respond in time.") from exc
            raise UrlFetchError(f"could not be fetched: {exc}") from exc
        except requests.Timeout as exc:
            raise UrlFetchError("did not respond in time.") from exc
        except requests.RequestException as exc:
            watch.check()
            raise UrlFetchError(f"could not be fetched: {exc}") from exc
        finally:
            if response is not None:
                response.close()
    raise UrlFetchError("redirected too many times.")


_BODY_READ_BYTES = 65536


def _read_body(response: requests.Response, max_bytes: Optional[int], watch: Watchdog) -> None:
    """Read the streamed body into ``response`` by ``watch``'s deadline, refused past ``max_bytes``.

    Each read takes what has arrived (``read1``), at most one read timeout, so a body fed a byte at a
    time cannot hold the call past its budget, as a read that waits to fill its chunk would. The body
    is read as sent and its content-encoding undone afterwards, in memory: urllib3's decoder keeps
    reading while what arrives decodes to nothing, which would let a crafted body do the same.
    """
    from recipeparser.exceptions import UrlFetchError

    sent = bytearray()
    try:
        while True:
            watch.check()
            chunk = response.raw.read1(_BODY_READ_BYTES, decode_content=False)
            if not chunk:
                break
            sent.extend(chunk)
            if max_bytes is not None and len(sent) > max_bytes:
                raise UrlFetchError(f"is larger than {max_bytes // 1_000_000} MB.")
        watch.check()  # a socket the watchdog shut may end a body with no length as if it were whole
        body = _decoded(bytes(sent), response.headers.get("content-encoding"), max_bytes)
    except urllib3.exceptions.ReadTimeoutError as exc:
        raise UrlFetchError("did not respond in time.") from exc
    except urllib3.exceptions.HTTPError as exc:
        watch.check()
        raise UrlFetchError(f"could not be fetched: {exc}") from exc
    response._content = body  # the stream is spent; what was read is the content
    response._content_consumed = True


def _decoded(sent: bytes, encoding: Optional[str], max_bytes: Optional[int]) -> bytes:
    """``sent`` with its content-encoding undone by urllib3's decoders, refused once past ``max_bytes``."""
    from recipeparser.exceptions import UrlFetchError

    if not encoding or encoding.strip().lower() == "identity":
        return sent
    stream = urllib3.HTTPResponse(
        io.BytesIO(sent), headers={"content-encoding": encoding}, preload_content=False, decode_content=True
    )
    body = bytearray()
    while chunk := stream.read(_BODY_READ_BYTES):
        body.extend(chunk)
        if max_bytes is not None and len(body) > max_bytes:
            raise UrlFetchError(f"is larger than {max_bytes // 1_000_000} MB.")
    return bytes(body)


def fetch_page_html(source: str, timeout: float, *, total: Optional[float] = None) -> str:
    """The page's HTML, fetched directly with a browser user-agent, or the error saying why not.

    The URL reader's direct fetch, shared with the recipe check of the look and the find (Cayenne F-866),
    built on ``page_get``: ``timeout`` bounds the connect and each read, ``total`` the whole read
    (``page_get``'s default, three read timeouts, when None).

    Raises ``UrlFetchError`` (an unsafe address, a network failure or timeout, too many redirects,
    a body over 10 MB, an error status, not a web page) or ``SiteRefusedError`` (a refusing status or a bot-protection
    challenge).
    """
    from recipeparser.exceptions import SiteRefusedError, UrlFetchError

    response = page_get(source, timeout=timeout, max_bytes=MAX_PAGE_BYTES, total=total)
    url = response.url
    if is_cloudflare_challenge(response.headers):
        raise SiteRefusedError(
            f"is blocked by the site's bot-protection challenge page. {PASTE_INSTEAD}", host=host_of(url)
        )
    if response.status_code in _REFUSING_STATUSES:
        raise SiteRefusedError(
            f"refuses automated readers (HTTP {response.status_code}). {PASTE_INSTEAD}", host=host_of(url)
        )
    if not 200 <= response.status_code < 300:
        raise UrlFetchError(f"could not be fetched (HTTP {response.status_code}).")
    content_type = response.headers.get("content-type") or ""
    if not isinstance(content_type, str) or "html" not in content_type.lower():
        raise UrlFetchError("is not a web page.")
    html = response.text[:_MAX_HTML_CHARS]
    if looks_like_html_challenge(html):
        raise SiteRefusedError(
            f"is blocked by the site's bot-protection challenge page. {PASTE_INSTEAD}", host=host_of(url)
        )
    return str(html)
