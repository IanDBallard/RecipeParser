"""
recipeparser/adapters/page_fetch.py — what a URL import fetches beside the scraper's markdown.

The page's own <meta> tags (its hero image, description and JSON-LD times), the pictures a
URL import may store and the fetch, food check and store of one of them, and the markdown's
text for the pipeline. Kept out of api.py (architecture compliance roadmap, Phase 3c).

The page GET uses ``requests``, not ``httpx``: through the page proxy, Dotdash Meredith's
sites answered httpx 403 and requests 200 (Cayenne F-687; ``fetch_page_meta``).
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import List, Optional, Tuple

import httpx
import requests

from recipeparser.core.models import SourceMeta
from recipeparser.core.picture_check import MAX_PICTURE_CANDIDATES, AskFood, check_picture
from recipeparser.io.readers.url import (
    PAGE_HEADERS,
    PageMeta,
    is_unsafe_fetch_target,
    looks_like_badge,
    page_fetch_proxy,
    page_meta_from_html,
)
from recipeparser.io.writers.image_store import SupabaseImageStore

logger = logging.getLogger(__name__)


def extract_image_url_from_markdown(md: str) -> Optional[str]:
    """Extract the best image URL from Jina-flavoured markdown.

    Priority:
      1. ``og:image: <url>`` meta line
      2. ``twitter:image: <url>`` meta line
      3. The first Markdown image ``![alt](url)`` that is not a badge or a logo
         (``looks_like_badge``): on an NYT page the only markdown image is the
         Edamam "Powered by" logo, and it was the hero for a day.

    A trailing ``))`` is cleaned to a single ``)``.
    """
    # 1 & 2 — og/twitter meta lines
    meta_match = re.search(
        r"(?:og|twitter):image:\s*(https?://\S+)", md
    )
    if meta_match:
        url = meta_match.group(1)
        if url.endswith("))"):
            url = url[:-1]
        return url

    # 3 — first Markdown image tag that is a photograph
    for md_match in re.finditer(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", md):
        alt, url = md_match.group(1), md_match.group(2)
        if not looks_like_badge(url, alt):
            return url

    return None


def html_to_text(markdown: str) -> str:
    """Strip Markdown formatting to produce plain text for the pipeline.

    Removes:
      - Markdown image tags ``![alt](url)``
      - Inline links ``[text](url)`` → ``text``
      - Heading markers ``#``
      - Bold/italic markers ``**`` / ``*`` / ``__`` / ``_``
      - Meta lines (``og:image:``, ``twitter:image:``)
    """
    text = markdown
    # Remove meta lines
    text = re.sub(r"(?:og|twitter):\S+:.*\n?", "", text)
    # Remove image tags entirely
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # Convert links to their display text
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    # Remove heading markers
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r"\*{1,2}|_{1,2}", "", text)
    return text.strip()


async def fetch_picture(image_url: str) -> Optional[Tuple[bytes, str]]:
    """The picture at *image_url* and its content type, or None if it cannot be had (logged)."""
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            response = await http.get(image_url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "image/jpeg").split(";")[0].strip()
            return response.content, content_type
    except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: a picture that cannot be fetched is a recipe without one, logged  # fail-loud.quota-cancel-ok: an HTTP GET raises neither
        logger.exception("Could not fetch %s — continuing without it.", image_url)
        return None


async def upload_image_to_storage(
    image_url: str, recipe_id: str, ask_food: Optional[AskFood] = None
) -> Optional[str]:
    """Download *image_url*, check it is food, and store it, returning the public URL or None.

    A thin wrapper over the same ImageStore the pipeline uses: this path exists
    for URL submissions, which arrive with an address rather than bytes. With
    ``ask_food`` the picture is shown to the model first and one that is not food
    is not stored (Cayenne F-209); a check that cannot run stores it, as before.
    A picture that cannot be fetched, or is not food, is None. A storage failure
    raises ImageStoreError (ImageStore port), so the caller can report the lost
    picture on the job; it is still a recipe without a picture, not a failed job.
    """
    fetched = await fetch_picture(image_url)
    if fetched is None:
        return None
    data, content_type = fetched
    if ask_food is not None:
        verdict = await asyncio.to_thread(check_picture, data, content_type, ask_food)
        if not verdict.keep:
            logger.info("Food check refused %s for recipe %s: %s.", image_url, recipe_id, verdict.reason)
            return None
    return await asyncio.to_thread(SupabaseImageStore().put, data, recipe_id, content_type)


def url_source_meta(page_meta: PageMeta) -> Optional[SourceMeta]:
    """What a page states for itself: its meta description and its JSON-LD times (Cayenne F-877); None when nothing."""
    meta = SourceMeta(
        description=page_meta.description,
        prep_time=page_meta.prep_time,
        cook_time=page_meta.cook_time,
        total_time=page_meta.total_time,
    )
    if not any((meta.description, meta.prep_time, meta.cook_time, meta.total_time)):
        return None
    return meta


def url_picture_candidates(page_meta: PageMeta, markdown: str) -> List[str]:
    """The pictures a URL import may store, in the order they are tried (Cayenne F-209).

    The page's own og/twitter image first, then the pictures its JSON-LD Recipe declares, then
    the scraper's markdown (its meta line, then its first images); badges and logos by their
    address are dropped before any is fetched. Each once, at most MAX_PICTURE_CANDIDATES.
    """
    found: List[str] = []

    def _add(url: Optional[str]) -> None:
        if url and url not in found and not looks_like_badge(url):
            found.append(url)

    _add(page_meta.image_url)
    for url in page_meta.images:
        _add(url)
    _add(extract_image_url_from_markdown(markdown))
    for md_match in re.finditer(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", markdown):
        if not looks_like_badge(md_match.group(2), md_match.group(1)):
            _add(md_match.group(2))
    return found[:MAX_PICTURE_CANDIDATES]


async def fetch_page_meta(url: str) -> PageMeta:
    """The page's own <meta> tags — its hero image and its description.

    One GET of the page itself, with a browser user-agent (a bare client is
    served a consent wall or a 403 by the sites that matter), read before the
    scraper's markdown is consulted. Any failure — unreachable, not HTML, a
    timeout — is a page without meta, never a failed job. A non-http(s)
    scheme, an empty host, or a host that is plainly local or private
    (``is_unsafe_fetch_target``) is refused before the GET, with no DNS
    resolution performed. With ``PAGE_FETCH_PROXY`` set the GET goes through that
    proxy, and is made without it when the proxy cannot be reached.

    The GET is made with ``requests``, the client UrlReader's page fetch uses, and with its headers
    (Cayenne Fix Roadmap F-687). Through the page proxy, Dotdash Meredith's sites answered this GET
    403 when httpx made it and 200 when requests did (2026-11-20, from the production container): the
    import read the page, found no picture to try, and stored the recipe without one.
    """
    try:
        # Inside the try: urlparse raises on a malformed address ("http://[::1"), and a malformed
        # address is a page without meta, not a failed job.
        if is_unsafe_fetch_target(url):
            return PageMeta(None, None)
        proxy = page_fetch_proxy()
        if proxy:
            # Through the page proxy, as UrlReader's direct fetch goes; a proxy that fails is skipped.
            try:
                return await _get_page_meta(url, proxy)
            except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
                logger.warning("Page proxy %s failed for %s (%r) — fetching its meta without it.", proxy, url, exc)
        return await _get_page_meta(url, None)
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a page without meta, never a failed job, logged  # fail-loud.quota-cancel-ok: an HTTP GET raises neither
        logger.info("Page meta unavailable for %s (%s) — falling back to the scraper's markdown.", url, exc)
        return PageMeta(None, None)


async def _get_page_meta(url: str, proxy: Optional[str]) -> PageMeta:
    """fetch_page_meta's GET, through ``proxy`` when one is given; raises on any failure."""
    return await asyncio.to_thread(_get_page_meta_sync, url, proxy)


def _get_page_meta_sync(url: str, proxy: Optional[str]) -> PageMeta:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    resp = requests.get(url, headers=PAGE_HEADERS, timeout=15, proxies=proxies, allow_redirects=True)
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "")
    if ctype and "html" not in ctype.lower():
        return PageMeta(None, None)
    # The head is at the top; a megabyte is more than any head needs.
    return page_meta_from_html(resp.text[:1_000_000])
