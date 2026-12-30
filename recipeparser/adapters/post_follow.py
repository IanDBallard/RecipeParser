"""
recipeparser/adapters/post_follow.py — a social post's link followed, when the post holds no complete recipe.

``follow_post`` is given a page as it was read and returns the page whose recipe goes on: the one the
post links to, when that page holds the post's dish, else the post itself. The rules are those of
docs/superpowers/specs/2026-12-29-social-post-links-design.md. What a link is, and which recipe is the
post's dish, is decided in ``core/post_links.py`` and ``core/post_recipe.py``; every fetch and AI call is here.

A recipe's source cannot be changed once it is imported, so when unsure nothing is followed.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
from dataclasses import replace
from typing import Any, Callable, List, Optional, Sequence, Union

from recipeparser import config
from recipeparser.adapters.page_fetch import ReadPage, read_page
from recipeparser.core import job_signal
from recipeparser.core.chunk_recipes import ChunkRecipes, chunk_recipes
from recipeparser.core.language import chunk_language
from recipeparser.core.models import Chunk, SourceMeta
from recipeparser.core.post_links import (
    AuthorText,
    Platform,
    PostLink,
    author_text,
    choose,
    is_members_only,
    pin_text,
    platform_of,
    post_links,
    settled,
)
from recipeparser.core.post_recipe import best_match, is_complete
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.video import StatedVideo, canonical_video, video_title
from recipeparser.exceptions import (
    DailyQuotaExhaustedError,
    JobCancelledError,
    LinkFailure,
    PostLinkError,
    SiteRefusedError,
    UrlFetchError,
)
from recipeparser.io.readers.guarded_fetch import final_address
from recipeparser.io.readers.url import PageMeta, fetch_page_html, page_meta_from_html

logger = logging.getLogger(__name__)

#: Records (True) or clears (False) a host in the shared refusal record.
NoteRefusal = Callable[[str, bool], None]


async def follow_post(
    post: ReadPage, *, client: Any, base_language: str, note_refusal: NoteRefusal
) -> ReadPage:
    """The page whose recipe goes on: the linked one with its result carried, else the post.

    The post carries its own result when it was extracted here, so the pipeline does not ask again.
    Raises PostLinkError when the chosen link gave nothing and the post kept no recipe either; a
    cancel and a spent quota get out as they are.
    """
    address = post.chunk.source_url or ""
    platform = platform_of(address)
    if platform is None:
        return post
    author = await _author_text(platform, post, address, base_language)
    if author is None:
        return post
    found = post_links(author.text)
    if not found.links:
        return post

    own: Optional[ChunkRecipes] = None
    if platform != "pinterest":  # a pin's text held no recipe in the trial, so its link is tried first
        own = await _extract(post, client, base_language)
        if own is None:
            return post  # the pipeline asks again, and has a second pass of its own
        if any(is_complete(recipe) for recipe in own.recipes):
            return _carrying(post, own)

    ends = await asyncio.to_thread(_ends, [link.address for link in found.links], base_language)
    job_signal.checkpoint()
    chosen = choose(settled(found, ends), author.title)
    if chosen is None:
        logger.info("Post %s: none of its %d link(s) was chosen.", address, len(found.links))
        return post if own is None else _carrying(post, own)

    linked = await _linked_recipe(chosen, author, client, base_language, note_refusal)
    if isinstance(linked, ReadPage):
        logger.info("Post %s: its recipe is taken from %s.", address, chosen.address)
        return _with_video_of(address, author.title, linked) if platform == "youtube" else linked

    if platform == "pinterest":
        own = await _extract(post, client, base_language)
    if own is not None and own.recipes:
        logger.warning(
            "Post %s: its link %s gave nothing (%s); its own recipe stands.", address, chosen.address, linked
        )
        return _carrying(post, own)
    logger.warning(
        "Post %s: no recipe, and its link %s gave nothing (%s). Dropped from the post: %s.",
        address, chosen.address, linked, (own.skipped if own is not None else None) or "none",
    )
    job_signal.checkpoint()  # a cancelled job ends as cancelled, not with the link's sentence
    raise PostLinkError(chosen.address, linked)


async def _author_text(
    platform: Platform, post: ReadPage, address: str, base_language: str
) -> Optional[AuthorText]:
    """The author's own text (rule 2), or None, logged, when its place was not found."""
    if platform == "pinterest":
        # Not ``post.meta``: a pin states both past the first million characters, where that reading stops.
        try:
            facts = await asyncio.to_thread(_page_facts, address, base_language)
        except (UrlFetchError, ValueError) as exc:  # ValueError: a page whose markup the parser refuses
            logger.warning("Post %s: the pinterest page was not read (%r); its link is not followed.", address, exc)
            return None
        author = pin_text(facts.og_title, facts.pin_source)
    else:
        author = author_text(platform, post.raw)
    if author is None:
        logger.warning(
            "Post %s: the author's text was not found in the %s page; no link is followed.", address, platform
        )
    return author


def _page_facts(address: str, base_language: str) -> PageMeta:
    return page_meta_from_html(fetch_page_html(address, config.POST_LINK_TIMEOUT_S, base_language=base_language))


# --- Rule 4: where the links end ---


def _ends(addresses: Sequence[str], base_language: str) -> List[Optional[str]]:
    """The address each one ends at, all followed at the same time; None for one that never got there.

    One still being followed when the time is up is abandoned to its own timeout on its worker thread.
    """
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(addresses), thread_name_prefix="post-links")
    try:
        futures = [
            executor.submit(
                final_address, address, base_language=base_language,
                timeout=config.POST_LINK_TIMEOUT_S, total=config.POST_LINKS_TOTAL_S,
            )
            for address in addresses
        ]
        concurrent.futures.wait(futures, timeout=config.POST_LINKS_TOTAL_S)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return [_end(address, future) for address, future in zip(addresses, futures, strict=True)]


def _end(address: str, future: concurrent.futures.Future[str]) -> Optional[str]:
    if not future.done() or future.cancelled():
        logger.warning("Post link %s did not answer in time.", address)
        return None
    error = future.exception()
    if error is None:
        return future.result()
    if isinstance(error, UrlFetchError):
        logger.warning("Post link %s %s", address, error)
    else:  # not a fetch failure, so a bug: the traceback is logged
        logger.error("Post link %s could not be followed: %s", address, type(error).__name__, exc_info=error)
    return None


# --- Rules 5 to 8: the linked page's recipe ---


async def _linked_recipe(
    link: PostLink, author: AuthorText, client: Any, base_language: str, note_refusal: NoteRefusal
) -> Union[ReadPage, LinkFailure]:
    """The page at ``link`` carrying its one recipe of the post's dish, or why there is none, logged."""
    if not link.reached:
        return "unread"  # ``_end`` logged why; an address that did not answer is never a recipe's source
    job_signal.checkpoint()
    try:
        page = await read_page(link.address, base_language=base_language)
    except UrlFetchError as exc:
        logger.warning("Post link %s %s", link.address, exc)
        if isinstance(exc, SiteRefusedError):
            await asyncio.to_thread(note_refusal, exc.host, True)
        return "unread"
    if not page.chunk.text.strip():
        logger.warning("Post link %s holds no text.", link.address)
        return "no_recipe"
    result = await _extract(page, client, base_language)
    if result is None:
        return "ai_failed"
    taken = best_match(result.recipes, f"{author.title}\n{author.text}")
    left = [recipe.name for recipe in result.recipes if recipe is not taken]
    if left or result.skipped:
        logger.info("Post link %s: recipes not taken: %s; dropped: %s.", link.address, left, result.skipped)
    if taken is None:
        return "members_only" if is_members_only(page.raw) else "no_recipe"
    # The true count of recipes stays, since it decides whose video the page's is.
    return _carrying(page, ChunkRecipes([taken], [], result.found))


async def _extract(page: ReadPage, client: Any, base_language: str) -> Optional[ChunkRecipes]:
    """The recipes in the page's text, or None, logged, when the AI failed. A cancel and a spent quota get out."""
    job_signal.checkpoint()
    try:
        return await asyncio.to_thread(_recipes_of, page.chunk, client, base_language)
    except (JobCancelledError, DailyQuotaExhaustedError):
        raise
    except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: the post or its link's sentence stands, logged
        logger.exception("The recipes of %s could not be taken.", page.chunk.source_url)
    job_signal.checkpoint()  # a cancel may have been reported as the AI's failure
    return None


def _recipes_of(chunk: Chunk, client: Any, base_language: str) -> ChunkRecipes:
    return chunk_recipes(chunk, chunk_language(chunk), base_language, client=client, limiter=GlobalRateLimiter())


def _carrying(page: ReadPage, result: ChunkRecipes) -> ReadPage:
    return replace(page, chunk=replace(page.chunk, carried=result))


def _with_video_of(post_address: str, title: str, page: ReadPage) -> ReadPage:
    """``page`` with the YouTube post's own video, under the taken recipe's name, unless it states a video itself."""
    meta = page.chunk.meta or SourceMeta()
    video = canonical_video(post_address)
    carried = page.chunk.carried
    if meta.video is not None or video is None or carried is None:
        return page
    meta = replace(meta, video=StatedVideo(video, video_title(title)), recipe_name=carried.recipes[0].name)
    return replace(page, chunk=replace(page.chunk, meta=meta))
