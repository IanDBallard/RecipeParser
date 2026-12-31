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

A TikTok post is only ever read directly, for its own caption (``tiktok.py``): Jina
gives the captions of the videos around it instead. An Instagram login page is read once
more past Jina's stored copy, and is never taken for the post.

With ``PAGE_FETCH_PROXY`` set, the direct fetch (never Jina's) goes through that
HTTP proxy: in production the owner's Raspberry Pi, so the page is fetched from
a home connection rather than the VM's Google Cloud address, which Dotdash
Meredith answers with 402. A proxy that cannot be reached is skipped.

A page read directly states its language where it gives one (its Recipe's schema.org
``inLanguage``, else its ``<html lang>``), and the chunk carries it (foreign-language
recipes D1). Jina's markdown carries no language, so a page read through Jina states
none and the pipeline detects it. The direct fetch asks for the page in the job's base
language, as the cook's own browser would (D3).

This reader is intentionally thin — all AI work happens downstream in the
pipeline stages.

Usage::

    reader = UrlReader(base_language)
    chunks = reader.read("https://www.seriouseats.com/some-recipe")
    # → [Chunk(text="...", input_type=InputType.URL, source_url="https://...",
    #          citation=Citation("web", "seriouseats.com", "seriouseats.com", None))]
"""

from __future__ import annotations

import html as html_mod
import json
import logging
import re
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import requests  # type: ignore[import-untyped]
from bs4 import BeautifulSoup  # type: ignore[import-untyped]

from recipeparser.core.citation import host_of, web_citation
from recipeparser.core.language import parse_language_tag
from recipeparser.core.models import Chunk, InputType, StatedIngredients
from recipeparser.core.sites import site_of
from recipeparser.core.video import StatedVideo
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._recipe_text import iso_duration_words, readable_lines
from recipeparser.io.readers.guarded_fetch import page_get
from recipeparser.io.readers.page_video import NodesById, embedded_video, named_video
from recipeparser.io.readers.tiktok import is_tiktok, post_text

log = logging.getLogger(__name__)

_JINA_PREFIX = "https://r.jina.ai/"
# Jina answers an address it read lately from its stored copy; this asks it to read the page anew.
_JINA_FRESH_HEADERS = {"x-no-cache": "true"}
_REQUEST_TIMEOUT = 30  # seconds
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
# The first line Jina gives Instagram's login page, which Instagram sometimes answers in place of a post.
_INSTAGRAM_LOGIN_LINE = "Title: Login • Instagram"


def is_short_page(text: str) -> bool:
    """True when a page's text is too short to be trusted as the whole page (Cayenne F-914)."""
    return len(text.strip()) < SHORT_PAGE_CHARS


def _is_instagram_login(source: str, text: str) -> bool:
    """True when ``source`` is on Instagram and Jina's ``text`` is its login page rather than the post."""
    return text.partition("\n")[0].rstrip() == _INSTAGRAM_LOGIN_LINE and bool(
        site_of(host_of(source), ("instagram.com",))
    )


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
    # The language and region the page states for itself (stated_language_of_html); None for none.
    stated_language: Optional[str] = None
    stated_region: Optional[str] = None
    # The page's one video (video links design R1, R2), and the name of the Recipe the facts above are
    # from, which says whose video it is on a page of several recipes (R7).
    video: Optional[StatedVideo] = None
    recipe_name: Optional[str] = None
    # A Pinterest pin's title, and the address of the page it was saved from (social post links, rule 2).
    og_title: Optional[str] = None
    pin_source: Optional[str] = None
    # The whole recipes it states in JSON-LD, as text, for a page whose text came without its method.
    stated_recipe: Optional[str] = None
    # The same recipes' ingredient lines, for a page whose text came without some of them.
    stated_ingredients: Tuple[StatedIngredients, ...] = ()
    # Its visible text, for a page that states no whole recipe. Set by the fetch, not by page_meta_from_html.
    visible_text: Optional[str] = None


class _Read(NamedTuple):
    """One reading of a page: its text, and the language and region it states (None through Jina)."""

    text: str
    stated_language: Optional[str] = None
    stated_region: Optional[str] = None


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


# The titles bot walls give themselves; matched only with Jina's refusal status, so a recipe so named is still read.
_JINA_WALL_TITLE_RE = re.compile(
    r"Title:\s*(?:Just a moment|Attention Required|Access denied|Access blocked"
    r"|Access to this page has been denied|Security Verification)",
    re.IGNORECASE,
)
_JINA_TARGET_STATUS_RE = re.compile(r"^Warning: Target URL returned error (\d{3})\b", re.MULTILINE)


def jina_target_refusal(text: str) -> Optional[int]:
    """The refusing status (401, 402, 403, 451) the site answered Jina with, from Jina's header, else None.

    Jina renders whatever the site sends and notes a failing status in a ``Warning:`` line before
    ``Markdown Content:``; only that header is searched, never the page's own text.
    """
    header = text.split("Markdown Content:", 1)[0]
    match = _JINA_TARGET_STATUS_RE.search(header)
    if match is None:
        return None
    status = int(match.group(1))
    return status if status in _REFUSING_STATUSES else None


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


def iter_json_ld_nodes(value: Any) -> Iterator[Dict[str, Any]]:
    """Every dict in a JSON-LD document: top-level lists, ``@graph`` and nesting alike."""
    if isinstance(value, dict):
        yield value
        for child in value.values():
            if isinstance(child, (dict, list)):
                yield from iter_json_ld_nodes(child)
    elif isinstance(value, list):
        for item in value:
            yield from iter_json_ld_nodes(item)


def _is_recipe_node(node: Dict[str, Any]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.split("/")[-1].lower() == "recipe" for k in kinds)


def json_ld_recipes(data: Any) -> Iterator[Dict[str, Any]]:
    """Every schema.org Recipe node in a parsed JSON-LD document, in document order.

    A node reachable twice (a WebPage's ``mainEntity`` that is also in ``@graph``) is yielded once.
    """
    seen: set[int] = set()
    for node in iter_json_ld_nodes(data):
        if id(node) not in seen and _is_recipe_node(node):
            seen.add(id(node))
            yield node


def json_ld_script_documents(html: str) -> Iterator[Any]:
    """The parsed document of every JSON-LD script in a page or fragment, in order.

    A script that is not valid JSON is skipped, not raised: some sites ship one
    broken block beside the good one.
    """
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = script.string or script.get_text() or ""
        try:
            yield json.loads(raw, strict=False)
        except ValueError:
            continue


def _json_ld_recipes(html: str) -> Iterator[Dict[str, Any]]:
    """Every schema.org Recipe a page declares in its JSON-LD scripts, in order."""
    for data in json_ld_script_documents(html):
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


_IMAGE_KEYS = ("og:image", "og:image:secure_url", "og:image:url", "twitter:image", "twitter:image:src")
_DESCRIPTION_KEYS = ("description", "og:description", "twitter:description")
_PIN_SOURCE_KEYS = ("pinterestapp:source", "og:see_also")


class _HeadReader(HTMLParser):
    """What a page's <meta> tags and its <html lang> say.

    A parser, not patterns: over a page of unclosed tags a pattern's time grows with the square of the
    page, and it holds the interpreter while it runs.
    """

    def __init__(self) -> None:
        super().__init__()
        self.metas: Dict[str, str] = {}
        self.lang: Optional[str] = None

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag == "html" and self.lang is None:
            stated = dict(reversed(attrs))
            self.lang = stated.get("lang") or stated.get("xml:lang")
        elif tag == "meta":
            stated = dict(reversed(attrs))
            key = (stated.get("property") or stated.get("name") or "").lower()
            content = (stated.get("content") or "").strip()
            if key and content:
                self.metas.setdefault(key, content)


def _read_head(html: str) -> _HeadReader:
    reader = _HeadReader()
    reader.feed(html)  # never closed: a tag the text cuts short is left out
    return reader


def _meta_tags(html: str) -> Dict[str, str]:
    """property/name → content for every <meta> tag, first occurrence winning."""
    return _read_head(html).metas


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
    What a page states for itself: the picture and description of its <meta> tags, its JSON-LD Recipe's
    pictures, times and name, its language and its video, and a pin's title and source address.

    The scraper's markdown carries neither reliably — on 2026-09-12 an NYT page
    came back with no og:image line and, as its only image, the Edamam
    "Powered by" logo, while the page's own head named the real photograph.
    An image or a pin's source that is not an absolute http(s) URL naming a host is treated as none.
    """
    tags = _meta_tags(html)
    image = next((tags[k] for k in _IMAGE_KEYS if k in tags), None)
    if image is not None and not is_absolute_http(image):
        image = None
    description = next((tags[k] for k in _DESCRIPTION_KEYS if k in tags), None)
    pin_source = next((tags[k] for k in _PIN_SOURCE_KEYS if k in tags), None)
    if pin_source is not None and not is_absolute_http(pin_source):
        pin_source = None
    recipes = _page_recipes(html)
    recipe = next(iter(recipes), None)
    prep, cook, total = json_ld_times(recipe)
    language, region = stated_language_of_html(html, recipe)
    stated_recipe, stated_ingredients = _stated_recipes(recipes)
    return PageMeta(
        image_url=image, description=description, images=_json_ld_images(recipe),
        prep_time=prep, cook_time=cook, total_time=total,
        stated_language=language, stated_region=region,
        video=_page_video(html, recipe), recipe_name=_page_recipe_name(recipe),
        og_title=tags.get("og:title"), pin_source=pin_source, stated_recipe=stated_recipe,
        stated_ingredients=stated_ingredients,
    )


def json_ld_language(recipe: Optional[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    """The language and region a schema.org node's ``inLanguage`` states: a BCP 47 tag, or a Language
    object's ``alternateName`` (its code); the first of a list. (None, None) when it states none."""
    value = recipe.get("inLanguage") if recipe else None
    if isinstance(value, list):
        value = value[0] if value else None
    if isinstance(value, dict):
        value = value.get("alternateName")
    return parse_language_tag(value)


def stated_language_of_html(
    html: str, recipe: Optional[Dict[str, Any]] = None
) -> Tuple[Optional[str], Optional[str]]:
    """The language and region a page states: its Recipe's ``inLanguage`` (``recipe``, the page's JSON-LD
    Recipe when given), else the document's own ``<html lang>``. (None, None) when it states neither."""
    stated = json_ld_language(recipe)
    if stated[0] is not None:
        return stated
    return parse_language_tag(_read_head(html).lang)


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


def _page_recipes(html: str) -> List[Dict[str, Any]]:
    """The page's JSON-LD Recipes in order, read once for all it states; those before one that cannot be read."""
    recipes: List[Dict[str, Any]] = []
    if "ld+json" not in html.lower():
        return recipes
    try:
        for recipe in _json_ld_recipes(html):
            recipes.append(recipe)
    except Exception:  # fail-loud.bare-except-ok: page markup never fails the job; logged  # noqa: BLE001
        log.warning("Could not read all of the page's JSON-LD: %d recipe(s) read.", len(recipes), exc_info=True)
    return recipes


def _page_recipe(html: str) -> Optional[Dict[str, Any]]:
    """The first JSON-LD Recipe the page states, or None."""
    return next(iter(_page_recipes(html)), None)


def _stated_recipes(recipes: List[Dict[str, Any]]) -> Tuple[Optional[str], Tuple[StatedIngredients, ...]]:
    """The whole ones of a page's Recipes, each once: as text, and the ingredient lines of each. None and none for
    one that cannot be read, or when the first is not whole: the page's video, times and pictures are that one's,
    and would go on another dish."""
    whole: Dict[Tuple[str, ...], str] = {}
    try:
        for recipe in filter(is_whole_recipe, recipes):
            stated = (recipe_name(recipe), *_recipe_ingredients(recipe))
            if stated not in whole:
                whole[stated] = recipe_json_ld_to_text(recipe)
        if not any(name == recipe_name(recipes[0]) for name, *_ in whole):
            return None, ()
    except ValueError:  # an entity that cannot be decoded
        log.warning("Could not read the page's stated recipe.", exc_info=True)
        return None, ()
    lists = tuple(StatedIngredients(name, readable_lines(lines)) for name, *lines in whole)
    return "\n\n".join(whole.values()), lists


def _page_video(html: str, recipe: Optional[Dict[str, Any]]) -> Optional[StatedVideo]:
    """The video ``recipe`` names, else the page's only player (video links design R1, R2); guarded on its
    own, so a fault in it costs the page's pictures, description and times nothing (R5)."""
    try:
        # Every script's objects, since an ``@id`` may point into another; parsed only if one is followed.
        nodes = (node for document in json_ld_script_documents(html) for node in iter_json_ld_nodes(document))
        named = None if recipe is None else named_video(recipe, NodesById(nodes))
        return embedded_video(html) if named is None else named
    except Exception:  # fail-loud.bare-except-ok: a video never fails the job; logged  # noqa: BLE001  # fail-loud.quota-cancel-ok: reads markup, raises neither
        log.warning("Could not read the page's video — offering none.", exc_info=True)
        return None


def _page_recipe_name(recipe: Optional[Dict[str, Any]]) -> Optional[str]:
    """The Recipe's cleaned name; None without one, or for one holding an entity that cannot be decoded."""
    if recipe is None:
        return None
    try:
        return recipe_name(recipe) or None
    except ValueError:
        log.info("Could not read the name of the page's Recipe.")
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
        base_language: The job's base language (ISO 639-1): the direct fetch asks for the page in it.
        timeout: HTTP request timeout in seconds (default: 30).
    """

    def __init__(self, base_language: str, timeout: int = _REQUEST_TIMEOUT) -> None:
        self.base_language = base_language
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
            - ``stated_language``, ``stated_region``: what the page states, when it was read directly

        Raises:
            UrlFetchError: a TikTok post did not show its caption; Instagram
                answered with its login page and the second read of the post
                gave that page again or failed; or Jina
                failed — a non-2xx status, a timeout, any other network failure,
                a page with no text, or a bot-protection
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

        if is_tiktok(source):
            return [self._chunk(source, self._read_tiktok(source))]
        try:
            read = _Read(self._read_via_jina(source))
            # A login page is left to the check below: the short-page step may read directly, and that
            # text has no title to tell a login page by.
            if is_short_page(read.text) and not _is_instagram_login(source, read.text):
                read = self._read_short_page_again(source, read)
        except UrlFetchError as jina_error:
            # Best effort: whatever goes wrong in the fallback — a refusal, or a bug in
            # parsing some site's HTML — the job reports a sentence, never a traceback's.
            try:
                read = self._read_directly(source)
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
                source, jina_error, len(read.text),
            )
        # After the fallback above, so that this error reaches the job instead of a direct read.
        if _is_instagram_login(source, read.text):
            read = self._read_past_instagram_login(source)

        return [self._chunk(source, read)]

    @staticmethod
    def _chunk(source: str, read: _Read) -> Chunk:
        """What was read of ``source``, as the pipeline takes it."""
        return Chunk(
            text=read.text,
            input_type=InputType.URL,
            source_url=source,
            citation=web_citation(source),
            stated_language=read.stated_language,
            stated_region=read.stated_region,
        )

    def _read_tiktok(self, source: str) -> _Read:
        """A TikTok post's own caption, or a UrlFetchError asking for it to be pasted.

        Never a ``SiteRefusedError`` for a page without one: a deleted post has none either, and that
        error records the whole site as refusing. No language is stated: the page's is its menus'.
        """
        from recipeparser.exceptions import UrlFetchError

        text = post_text(fetch_page_html(source, self.timeout, base_language=self.base_language))
        if text is None:
            raise UrlFetchError(
                "did not show its caption. Open it in TikTok, copy the caption and paste it in place of the link."
            )
        log.info("UrlReader: read a caption of %d chars from %s", len(text), source)
        return _Read(text)

    def _read_past_instagram_login(self, source: str) -> _Read:
        """The post read past Jina's stored copy, or a UrlFetchError asking for its caption to be pasted.

        Never a ``SiteRefusedError``, whatever stopped the read: that records all of Instagram as refusing.
        """
        from recipeparser.exceptions import UrlFetchError

        log.warning("UrlReader: Instagram answered with its login page for %s, reading it again.", source)
        failure: Optional[UrlFetchError] = None
        try:
            text = self._read_via_jina(source, fresh=True)
            if not _is_instagram_login(source, text):
                return _Read(text)
        except UrlFetchError as exc:
            log.warning("UrlReader: reading %s past its login page failed: %s", source, exc)
            failure = exc
        raise UrlFetchError(
            "answered with its login page. Open the post in Instagram, copy the caption and paste it "
            "in place of the link."
        ) from failure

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
        refused = jina_target_refusal(text)
        if refused is not None and (is_short_page(text) or _JINA_WALL_TITLE_RE.match(text)):
            # A page the site answered Jina with a refusal status is the site's wall, not an article,
            # when it is short (ah.nl's Akamai "Access blocked", 2026-12-22) or titled as a wall at any
            # length (iambaker.net's Cloudflare "Just a moment...", 1,577 chars, no Ray ID): the job names the site.
            raise SiteRefusedError(f"refuses automated readers (HTTP {refused}). {PASTE_INSTEAD}", host=host_of(source))
        log.info("UrlReader: received %d chars for %s", len(text), source)
        return text

    def _read_short_page_again(self, source: str, first: _Read) -> _Read:
        """The longest of ``first``, a fresh Jina read and the direct fetch, stopping at a full page.

        A fresh read that is Instagram's login page is returned as it is, for ``read`` to deal with: a direct
        read has no title to tell a login page by.
        The second read skips Jina's stored copy, which would be the same short page.
        A failed read is logged and ``first`` stands, since Jina did return it; a cancel or a spent
        quota passes through. The job decides what a short page with no recipe means.
        """
        from recipeparser.exceptions import UrlFetchError

        log.warning(
            "UrlReader: only %d chars for %s, reading it again. They start: %.*r",
            len(first.text), source, _SHORT_PAGE_LOG_CHARS, first.text,
        )
        time.sleep(SHORT_PAGE_PAUSE)
        best = first
        def fresh_jina(url: str) -> _Read:
            return _Read(self._read_via_jina(url, fresh=True))

        for read in (fresh_jina, self._read_directly):
            try:
                again = read(source)
                if _is_instagram_login(source, again.text):
                    return again
                best = max(best, again, key=lambda r: len(r.text))
            except (UrlFetchError, requests.RequestException, ValueError) as exc:
                log.warning("UrlReader: reading %s again failed: %r", source, exc)
            if not is_short_page(best.text):
                break
        return best

    def _read_directly(self, source: str) -> _Read:
        """The page fetched with a browser user-agent, read from its Recipe JSON-LD or visible text,
        with the language it states."""
        from recipeparser.exceptions import UrlFetchError

        html = fetch_page_html(source, self.timeout, base_language=self.base_language)
        text = page_text_from_html(html)
        if not text.strip():
            raise UrlFetchError("contains no readable text.")
        return _Read(text, *stated_language_of_html(html, _page_recipe(html)))


def fetch_page_html(source: str, timeout: float, *, base_language: str, total: Optional[float] = None) -> str:
    """The page's HTML, fetched directly with a browser user-agent, or the error saying why not.

    The URL reader's direct fetch, shared with the recipe check of the look and the find (Cayenne F-866),
    built on ``page_get``: ``timeout`` bounds the connect and each read, ``total`` the whole read
    (``page_get``'s default, three read timeouts, when None).
    The page is asked for in ``base_language``, that of the cook it is fetched for.

    Raises ``UrlFetchError`` (an unsafe address, a network failure or timeout, too many redirects,
    a body over 10 MB, an error status, not a web page) or ``SiteRefusedError`` (a refusing status or a bot-protection
    challenge).
    """
    from recipeparser.exceptions import SiteRefusedError, UrlFetchError

    response = page_get(source, timeout=timeout, max_bytes=MAX_PAGE_BYTES, total=total, base_language=base_language)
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
