"""
recipeparser/adapters/page_fetch.py — what a URL import fetches: a page read into a chunk, and its picture.

``read_page`` reads a page's text and its head into one chunk for the pipeline. Beside it are the
page's own <meta> tags (its hero image, description and JSON-LD times), the pictures a
URL import may store and the fetch, food check and store of one of them, and the markdown's
text for the pipeline. Kept out of api.py (architecture compliance roadmap, Phase 3c).

The page GET and the picture download use ``requests`` (``page_get``): through the page proxy, Dotdash
Meredith's sites answered the other client 403 and requests 200 (Cayenne F-687; ``fetch_page_meta``).
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, replace
from typing import Iterator, List, Optional, Sequence, Tuple, Union

from bs4.exceptions import ParserRejectedMarkup

from recipeparser.core.citation import web_citation
from recipeparser.core.markdown_links import links, replace_links
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.core.picture_check import (
    MAX_PICTURE_PIXELS,
    AskFood,
    PictureDecodeError,
    check_picture,
    picture_header,
)
from recipeparser.core.picture_loss import PictureLossCode, code_for_status
from recipeparser.core.post_links import platform_of
from recipeparser.core.video import StatedVideo, canonical_video, video_title
from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers import _pictures
from recipeparser.io.readers.guarded_fetch import page_get
from recipeparser.io.readers.page_text import visible_text
from recipeparser.io.readers.url import (
    MAX_PAGE_BYTES,
    PageMeta,
    UrlReader,
    is_short_page,
    looks_like_badge,
    page_meta_from_html,
)
from recipeparser.io.writers.image_store import SupabaseImageStore

logger = logging.getLogger(__name__)


_WEB_TARGET = re.compile(r"https?://\S+")


def _markdown_images(md: str) -> Iterator[Tuple[str, str]]:
    """The address and alt text of each Markdown image with a web address, in order."""
    for link in links(md, "!["):
        if _WEB_TARGET.fullmatch(link.target):
            yield link.target, link.label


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
    for url, alt in _markdown_images(md):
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
    text = replace_links(text, lambda _: "", opener="![")
    # Convert links to their display text
    text = replace_links(text, lambda link: link.label, min_label=1)
    # Remove heading markers
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r"\*{1,2}|_{1,2}", "", text)
    return text.strip()


class PictureFetchError(Exception):
    """A picture that could not be had: ``reason`` completes "the picture ..." ("could not be downloaded: 403").

    ``code`` is the typed cause the job row carries (Cayenne F-1081), set where the cause is known.
    """

    def __init__(self, reason: str, code: PictureLossCode) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code


@dataclass(frozen=True)
class Stored:
    """The picture is stored, at this public URL."""

    url: str


@dataclass(frozen=True)
class Refused:
    """The food check refused the picture; ``reason`` is the verdict's."""

    reason: str

    @property
    def code(self) -> PictureLossCode:
        """The food check's refusal is always ``not_food`` (Cayenne F-1081)."""
        return "not_food"


@dataclass(frozen=True)
class NotDownloaded:
    """The picture could not be downloaded, or is not a picture; ``reason`` is the fetch's, ``code`` its typed cause."""

    reason: str
    code: PictureLossCode


PictureOutcome = Union[Stored, Refused, NotDownloaded]


def _fetch_picture_sync(
    image_url: str, timeout: float, total: Optional[float], base_language: str
) -> Tuple[bytes, str]:
    try:
        response = page_get(
            image_url, base_language=base_language, timeout=timeout, max_bytes=_pictures.MAX_PICTURE_BYTES, total=total
        )
    except UrlFetchError as exc:
        # The code comes from the error's kind, never from its message text (Cayenne F-1081).
        code: PictureLossCode = exc.kind if exc.kind in ("timed_out", "too_large") else "other"
        raise PictureFetchError(str(exc).rstrip("."), code) from exc
    if response.status_code >= 400:
        raise PictureFetchError(
            f"could not be downloaded: {response.status_code}", code_for_status(response.status_code)
        )
    data = response.content
    try:
        width, height = picture_header(data)
    except PictureDecodeError as exc:
        raise PictureFetchError(f"is {exc.reason}", "not_a_picture") from exc
    if width * height > MAX_PICTURE_PIXELS:
        raise PictureFetchError("is too large", "too_large")
    content_type = response.headers.get("content-type", "image/jpeg").split(";")[0].strip()
    return data, content_type


async def fetch_picture(
    image_url: str, *, base_language: str, timeout: float = 30, total: Optional[float] = None
) -> Tuple[bytes, str]:
    """The picture at *image_url* and its content type, downloaded the way the page was read, in the
    cook's ``base_language``.

    ``timeout`` is ``page_get``'s, per connect and per read: the import keeps 30 s, the editor's
    previews ask for less. ``total`` is ``page_get``'s wall-clock budget for the whole download: the
    import keeps its default (three read timeouts), the editor's endpoints pass their deadlines.

    Through ``page_get`` (every hop checked, the page proxy, the body capped), then its header is read:
    bytes Pillow cannot identify, or a picture over MAX_PICTURE_PIXELS (the store decodes it in full),
    are refused. Raises PictureFetchError with the reason ("could not be downloaded: 403", "is larger
    than 15 MB", "is not a public web address", "is not a picture", "is too large").
    """
    return await asyncio.to_thread(_fetch_picture_sync, image_url, timeout, total, base_language)


async def upload_image_to_storage(
    image_url: str, recipe_id: str, ask_food: Optional[AskFood] = None, *, base_language: str
) -> PictureOutcome:
    """Download *image_url*, check it is food, and store it; say which of three happened.

    A thin wrapper over the same ImageStore the pipeline uses: this path exists
    for URL submissions, which arrive with an address rather than bytes. With
    ``ask_food`` the picture is shown to the model first and one that is not food
    is ``Refused`` (Cayenne F-209); a check that cannot run stores it, as before. A picture
    that cannot be had is ``NotDownloaded``. A storage failure raises ImageStoreError
    (ImageStore port), so the caller can report the lost picture on the job; it is still a recipe
    without a picture, not a failed job.
    """
    try:
        data, content_type = await fetch_picture(image_url, base_language=base_language)
    except PictureFetchError as exc:
        logger.info("Could not get %s for recipe %s: %s.", image_url, recipe_id, exc.reason)
        return NotDownloaded(exc.reason, exc.code)
    if ask_food is not None:
        verdict = await asyncio.to_thread(check_picture, data, content_type, ask_food)
        if not verdict.keep:
            logger.info("Food check refused %s for recipe %s: %s.", image_url, recipe_id, verdict.reason)
            return Refused(verdict.reason)
    return Stored(await asyncio.to_thread(SupabaseImageStore().put, data, recipe_id, content_type))


def url_source_meta(page_meta: PageMeta) -> Optional[SourceMeta]:
    """What a page states for itself: its meta description, its JSON-LD times (Cayenne F-877) and its video;
    None when nothing."""
    meta = SourceMeta(
        description=page_meta.description,
        prep_time=page_meta.prep_time,
        cook_time=page_meta.cook_time,
        total_time=page_meta.total_time,
        video=page_meta.video,
        recipe_name=page_meta.recipe_name,
    )
    if not any((meta.description, meta.prep_time, meta.cook_time, meta.total_time, meta.video)):
        return None
    return meta


_PICTURE_SIZE = re.compile(
    r"^(?P<stem>.*?)(?P<scaled>-scaled)?(?P<size>-(?P<w>\d+)x(?P<h>\d+))?(?P<tail>\.[A-Za-z0-9]+(?:[?#].*)?)?$"
)


def _picture_fold(url: str) -> Tuple[str, Tuple[int, int]]:
    """The key one picture's sizes share, and this address's rank among them.

    The key is the address with a trailing ``-WxH`` and then ``-scaled`` removed before the extension.
    The rank orders what is offered: ``-scaled`` (WordPress's full-size copy) over the bare address
    (the original) over any ``-WxH`` (the larger area first).
    """
    m = _PICTURE_SIZE.match(url)
    if m is None:  # the pattern matches any string; fail loud if that ever stops being true
        raise ValueError(f"picture address does not parse: {url!r}")
    key = m["stem"] + (m["tail"] or "")
    if m["scaled"] and not m["size"]:
        return key, (2, 0)
    if m["size"]:
        return key, (0, int(m["w"]) * int(m["h"]))
    return key, (1, 0)


def page_pictures(
    page_meta: PageMeta,
    markdown: str,
    extra: Sequence[Tuple[str, str]] = (),
    *,
    limit: int,
) -> List[str]:
    """The pictures a page may offer, in the order they are tried (Cayenne F-209, F-1080).

    The page's own og/twitter image first, then the pictures its JSON-LD Recipe declares, then the
    markdown's (its meta-line hero, then its images with their alt text), then ``extra`` as
    ``(url, alt)`` pairs. Badges and logos, by address or alt, are dropped. Sizes of one picture are
    folded into one: the largest offered (``-scaled``, else the bare address, else the largest ``-WxH``),
    at the position where the picture first appeared. At most ``limit``.
    """
    found: List[str] = []
    ranks: dict[str, Tuple[int, int]] = {}
    slot: dict[str, int] = {}

    def _add(url: Optional[str], alt: str = "") -> None:
        if not url or looks_like_badge(url, alt):
            return
        key, rank = _picture_fold(url)
        if key not in slot:
            slot[key] = len(found)
            ranks[key] = rank
            found.append(url)
        elif rank > ranks[key]:
            ranks[key] = rank
            found[slot[key]] = url

    _add(page_meta.image_url)
    for url in page_meta.images:
        _add(url)
    _add(extract_image_url_from_markdown(markdown))
    for url, alt in _markdown_images(markdown):
        _add(url, alt)
    for url, alt in extra:
        _add(url, alt)
    return found[:limit]


async def fetch_page_meta(url: str, *, base_language: str) -> PageMeta:
    """The page's own <meta> tags — its hero image and its description.

    One GET of the page itself, with a browser user-agent (a bare client is
    served a consent wall or a 403 by the sites that matter), read before the
    scraper's markdown is consulted. Any failure — unreachable, not HTML, a
    timeout — is a page without meta, never a failed job. The GET is
    ``page_get``'s: an address that is not public is refused on every redirect hop, and with
    ``PAGE_FETCH_PROXY`` set it goes through that proxy and is made without it when the proxy
    cannot be reached.

    The GET is made with ``requests``, the client UrlReader's page fetch uses, and with its headers
    (Cayenne Fix Roadmap F-687). Through the page proxy, Dotdash Meredith's sites answered this GET
    403 when the previous client made it and 200 when requests did (2026-11-20, from the production container): the
    import read the page, found no picture to try, and stored the recipe without one.
    """
    try:
        # Inside the try: a malformed address ("http://[::1") raises in page_get's checks, and a
        # malformed or unsafe address is a page without meta, not a failed job.
        return await asyncio.to_thread(_get_page_meta_sync, url, base_language)
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a page without meta, never a failed job, logged  # fail-loud.quota-cancel-ok: an HTTP GET raises neither
        logger.info("Page meta unavailable for %s (%s) — falling back to the scraper's markdown.", url, exc)
        return PageMeta(None, None)


def _get_page_meta_sync(url: str, base_language: str) -> PageMeta:
    resp = page_get(url, base_language=base_language, timeout=15, max_bytes=MAX_PAGE_BYTES)
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "")
    if ctype and "html" not in ctype.lower():
        return PageMeta(None, None)
    # A megabyte holds any head; a player in the body past it is missed (video links design §5).
    html = resp.text[:1_000_000]
    meta = page_meta_from_html(html)
    if meta.stated_recipe is not None or platform_of(url) is not None:  # a post's page shows a browser no recipe
        return meta
    try:
        return replace(meta, visible_text=visible_text(html) or None)
    except (ParserRejectedMarkup, RecursionError, ValueError):  # the page's other facts stand
        logger.warning("The visible text of %s could not be read.", url, exc_info=True)
        return meta


# A longer page is not read again: the cost, and a cut could fall inside the recipe and lose half its method.
_SECOND_TEXT_MAX = 100_000


def _second_text(text: str, meta: PageMeta) -> Optional[str]:
    """The page's own text to read when ``text`` gave no method: the recipe it states, else its visible text.

    None when that is what ``text`` already is, or holds too little for a recipe (a page built by its scripts).
    """
    if meta.stated_recipe is not None:
        return meta.stated_recipe
    visible = meta.visible_text
    if visible is None or is_short_page(visible) or html_to_text(visible) == text:
        return None
    if len(visible) > _SECOND_TEXT_MAX:
        logger.info("The visible text of a page is too long to read again (%d characters).", len(visible))
        return None
    return visible


def _with_own_video(url: str, meta: PageMeta) -> PageMeta:
    """``meta`` with the video at ``url``, when ``url`` is a video: the cook imported it, so it is its recipe's."""
    video = canonical_video(url)
    return meta if video is None else replace(meta, video=StatedVideo(video, video_title(meta.og_title)))


@dataclass(frozen=True)
class ReadPage:
    """A web page as an import reads it."""

    chunk: Chunk  # ready for the pipeline, but for its picture
    raw: str  # the text as the reader returned it, before html_to_text
    meta: PageMeta


async def read_page(url: str, *, base_language: str) -> ReadPage:
    """Read the page at ``url`` into a chunk, asking for it in the cook's ``base_language``.

    Raises UrlFetchError when the page cannot be read, SiteRefusedError when its site refuses.
    """
    # UrlReader is the one place that decides what a fetched URL means: the Jina fetch, its timeout,
    # and every refusal (an HTTP error, a timeout, a blank page, a bot-protection challenge) as a
    # UrlFetchError. The import job kept its own copy until 2026-09-28, and #54's reader fix was dead
    # code there until #55 copied it (RecipeParser#57, Fix Roadmap F-014). The reader is synchronous,
    # so it runs in a thread.
    [fetched] = await asyncio.to_thread(UrlReader(base_language).read, url)
    meta = _with_own_video(url, await fetch_page_meta(url, base_language=base_language))
    text = html_to_text(fetched.text)
    chunk = Chunk(
        text=text,
        input_type=InputType.URL,
        source_url=url,
        citation=web_citation(url),
        # The page's description is the page's own statement, so it rides SourceMeta and beats the
        # model's reading, as a Paprika entry's does.
        meta=url_source_meta(meta),
        # What the page states: its direct read's, else its head's (foreign-language D1).
        stated_language=fetched.stated_language or meta.stated_language,
        stated_region=fetched.stated_region if fetched.stated_language else meta.stated_region,
        second_text=_second_text(text, meta),
        stated_ingredients=meta.stated_ingredients,
    )
    return ReadPage(chunk=chunk, raw=fetched.text, meta=meta)
