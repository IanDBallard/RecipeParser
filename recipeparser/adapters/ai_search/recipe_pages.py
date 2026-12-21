"""The recipe check (Cayenne F-866): a page that declares no recipe is not offered.

The look's prompt asks the agent to skip lists and round-ups, and the links lane keeps whatever
Brave returns, so a look could offer "13 Crowd-Pleasing Christmas Dinner Sides" and the import then
failed with "Nothing there looked like a recipe" (owner's holiday test, 2026-11-26).

Before the look answers, every surviving candidate page, from both lanes, is fetched here (and before
Add Recipe's search answers, the results Brave did not mark as recipes: ``find.to_check``) with the
URL import's own direct fetch (``fetch_page_html``: its browser user-agent, page proxy and
private-address checks) and read with its own JSON-LD reader (``declares_whole_recipe``). A page whose
HTML declares no schema.org Recipe with ingredients and steps is dropped (a collection page may declare
an empty one). A page that cannot be read (a timeout, an error
status, a refusal, a challenge page, or still loading when the check's time is up) is kept: the
import says why when the cook adds it.

The pages are fetched in parallel, each with ``PAGE_TIMEOUT_S`` for the connect and each read, and
the whole check waits at most ``TOTAL_TIMEOUT_S``. A fetch still running then is abandoned to its
own timeout on its worker thread; its page is kept.
"""

from __future__ import annotations

import concurrent.futures
import logging
from collections.abc import Sequence
from typing import Literal, Protocol

from recipeparser.adapters.ai_search.look import RawCandidate
from recipeparser.adapters.ai_search.roundups import is_roundup_title
from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers.url import declares_whole_recipe, fetch_page_html

logger = logging.getLogger(__name__)

PAGE_TIMEOUT_S = 3.0
TOTAL_TIMEOUT_S = 4.0
WORKER_NAME = "search-pages"


class PageFetcher(Protocol):
    """Fetches one page, asked for in the cook's base language: its HTML, or ``UrlFetchError`` when it cannot."""

    def __call__(self, source: str, timeout: float, /, *, base_language: str) -> str: ...


#: What a page turned out to be; "unread" is one that could not be fetched, or not in time.
PageVerdict = Literal["recipe", "none", "unread"]


def _declares_recipe(fetch: PageFetcher, url: str, timeout: float, base_language: str) -> bool:
    return declares_whole_recipe(fetch(url, timeout, base_language=base_language))


def _verdict(future: concurrent.futures.Future[bool]) -> PageVerdict:
    if not future.done() or future.cancelled():
        return "unread"
    error = future.exception()
    if error is None:
        return "recipe" if future.result() else "none"
    if not isinstance(error, UrlFetchError):
        # Not a fetch failure, so a bug: the page counts as an unread one, and the traceback is logged.
        logger.warning("search pages: the recipe check failed: %s", type(error).__name__, exc_info=error)
    return "unread"


def check_pages(
    urls: Sequence[str],
    *,
    base_language: str,
    fetch: PageFetcher = fetch_page_html,
    page_timeout: float = PAGE_TIMEOUT_S,
    total_timeout: float = TOTAL_TIMEOUT_S,
) -> list[PageVerdict]:
    """One verdict per address, in order: it declares a whole schema.org Recipe, declares none, or was not read."""
    if not urls:
        return []
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(urls), thread_name_prefix=WORKER_NAME)
    try:
        futures = [executor.submit(_declares_recipe, fetch, url, page_timeout, base_language) for url in urls]
        concurrent.futures.wait(futures, timeout=total_timeout)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    return [_verdict(future) for future in futures]


def keep_recipe_pages(
    candidates: Sequence[RawCandidate],
    *,
    base_language: str,
    fetch: PageFetcher = fetch_page_html,
    page_timeout: float = PAGE_TIMEOUT_S,
    total_timeout: float = TOTAL_TIMEOUT_S,
) -> list[RawCandidate]:
    """The candidates whose page declares a schema.org Recipe or could not be read, in their order.

    A numbered round-up (``is_roundup_title``) is dropped unfetched: some declare a Recipe."""
    if not candidates:
        return []
    titled = [c for c in candidates if not is_roundup_title(c.title)]
    verdicts = check_pages(
        [c.url for c in titled],
        base_language=base_language,
        fetch=fetch,
        page_timeout=page_timeout,
        total_timeout=total_timeout,
    )
    kept = [c for c, verdict in zip(titled, verdicts) if verdict != "none"]
    logger.info(
        "search look: recipe check of %d pages dropped %d by title and %d without a recipe, kept %d unread",
        len(candidates),
        len(candidates) - len(titled),
        len(titled) - len(kept),
        verdicts.count("unread"),
    )
    return kept
