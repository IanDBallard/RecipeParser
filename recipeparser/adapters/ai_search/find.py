"""The find rules: the Brave queries for Add Recipe's search turn, and what becomes a row (pure).

What becomes a row is decided in three steps: ``shortlist`` drops what can never be one, the caller
has the pages ``to_check`` names read (``recipe_pages.check_pages``), and ``settle`` picks the rows."""

from __future__ import annotations

import html
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from recipeparser.adapters.ai_search.look import (
    MAX_NOTE_CHARS,
    MAX_TITLE_CHARS,
    RawCandidate,
    _clip,
    _emittable,
    _plain,
    normalise_url,
    site_of,
    url_host,
)
from recipeparser.adapters.ai_search.recipe_pages import PageVerdict
from recipeparser.adapters.ai_search.roundups import is_roundup_title
from recipeparser.adapters.brave import BraveResult, fit_sites, links_query

SITES_MAX = 3
WEB_MAX = 5
CHECKS_MAX = SITES_MAX + WEB_MAX  # pages fetched for one search
VIDEO_SOCIAL_HOSTS: frozenset[str] = frozenset(
    {"youtube.com", "tiktok.com", "instagram.com", "pinterest.com", "facebook.com", "x.com", "reddit.com"}
)

_ENDS_WITH_RECIPE = re.compile(r"recipes?$", re.IGNORECASE)
_SEPARATORS = (" | ", " - ", " \u2013 ")
_AMP = re.compile(r"^([^?#]*?)/amp/?([?#].*)?$", re.DOTALL)


def recipe_suffix(query: str) -> str:
    """The word "recipe", or nothing when the question already ends in "recipe" or "recipes"."""
    return "" if _ENDS_WITH_RECIPE.search(query.strip()) else "recipe"


def recipe_question(query: str) -> str:
    """The question, asking for one recipe: a closing "recipes" loses its "s" ("recipes" finds lists)."""
    query = query.strip()
    return query[:-1] if _ENDS_WITH_RECIPE.search(query) and query[-1] in "sS" else query


def web_query(query: str) -> str:
    """The question ending in "recipe": added, or cut from a closing "recipes"."""
    suffix = recipe_suffix(query)
    question = recipe_question(query)
    return f"{question} {suffix}" if suffix else question


def sites_query(query: str, hosts: Sequence[str]) -> str | None:
    """The web query restricted to the hosts that fit; None when none fit or there are none."""
    question = web_query(query)
    fitted = fit_sites(question, hosts)
    return links_query(question, fitted) if fitted else None


def _clean(text: str) -> str:
    return html.unescape(_plain(text))


def row_title(result: BraveResult) -> str:
    """The recipe block's title, else the page title less a suffix that names the site."""
    if recipe_title := _clean(result.recipe_title):
        return _clip(recipe_title, MAX_TITLE_CHARS)
    title = _clean(result.title)
    cut = max(((title.rfind(sep), sep) for sep in _SEPARATORS), key=lambda found: found[0])
    index, sep = cut
    if index > 0:
        head, suffix = title[:index].strip(), title[index + len(sep) :].strip().lower()
        host = url_host(result.url)
        names = [_clean(result.profile_name).lower(), _clean(result.recipe_publisher).lower()]
        if head and suffix and (suffix in (host, f"www.{host}") or any(suffix in name for name in names)):
            title = head
    return _clip(title, MAX_TITLE_CHARS)


def row_note(result: BraveResult) -> str:
    """The recipe block's description, else the result's, plain and clipped."""
    return _clip(_clean(result.recipe_description) or _clean(result.description), MAX_NOTE_CHARS)


def site_names(results: Iterable[BraveResult]) -> dict[str, str]:
    """Host -> Brave's name for the site, cleaned like a title; the first non-blank name on each host wins."""
    names: dict[str, str] = {}
    for result in results:
        if name := _clean(result.profile_name).strip():
            names.setdefault(url_host(result.url), name)
    return names


def strip_amp(url: str) -> str:
    """The address without one trailing ``/amp`` or ``/amp/`` path segment; query and fragment stay."""
    match = _AMP.match(url)
    if match is None or "://" not in match.group(1):
        return url
    return match.group(1) + (match.group(2) or "")


def _on_video_social(url: str) -> bool:
    return site_of(url_host(url), VIDEO_SOCIAL_HOSTS) is not None


@dataclass(frozen=True)
class Pick:
    """A result that may become a row."""

    row: RawCandidate
    key: str  # its normalised address
    marked: bool  # Brave's recipe block came with it


@dataclass(frozen=True)
class Shortlist:
    picks: list[Pick]
    roundups: int  # dropped by the title rule


def _is_roundup(result: BraveResult) -> bool:
    return is_roundup_title(_clean(result.title)) or is_roundup_title(_clean(result.recipe_title))


def shortlist(
    results: Iterable[BraveResult],
    *,
    hosts: set[str] | None,
    exclude: set[str],
    limit: int,
    recipes_first: bool = False,
    spoken_for: Collection[str] = frozenset(),
) -> Shortlist:
    """Brave's results that may become rows, in its order (marked ones first when asked).

    It ends once ``limit`` of them are marked as recipes, since no later one can then be needed.
    ``exclude`` and ``spoken_for`` hold normalised addresses: the first are dropped, the second (what
    the other group may show) do not count towards ``limit``."""
    stripped = [(strip_amp(r.url), r) for r in results]
    if recipes_first:
        stripped.sort(key=lambda pair: not pair[1].has_recipe)
    picks: list[Pick] = []
    taken: set[str] = set()
    marked = roundups = 0
    for url, result in stripped:
        if marked == limit:
            break
        if not _emittable(url, hosts) or _on_video_social(url):
            continue
        key = normalise_url(url)  # url came through _emittable, which parsed it
        title = row_title(result)
        if key in exclude or key in taken or not title:
            continue
        taken.add(key)
        if _is_roundup(result):
            roundups += 1
            continue
        picks.append(
            Pick(
                row=RawCandidate(gap=0, url=url, title=title, note=row_note(result)), key=key, marked=result.has_recipe
            )
        )
        if result.has_recipe and key not in spoken_for:
            marked += 1
    return Shortlist(picks=picks, roundups=roundups)


def to_check(sites: Sequence[Pick], web: Sequence[Pick]) -> list[Pick]:
    """The pages to fetch before answering: those Brave did not mark, each once, at most ``CHECKS_MAX``:
    up to ``SITES_MAX`` from the cook's sites, and the web has the rest."""
    first = [p for p in sites if not p.marked][:SITES_MAX]
    held = {p.key for p in first}
    return first + [p for p in web if not p.marked and p.key not in held][: CHECKS_MAX - len(first)]


def settle(
    picks: Iterable[Pick], verdicts: Mapping[str, PageVerdict], *, seen: set[str], limit: int
) -> list[RawCandidate]:
    """Up to ``limit`` rows: pages known to hold a recipe in their order, then those not read.

    A page read and found to declare none is dropped. ``seen`` holds the normalised addresses already
    shown; each kept address is added to it."""
    known: list[Pick] = []
    unread: list[Pick] = []
    for pick in picks:
        if pick.key in seen:
            continue
        verdict = "recipe" if pick.marked else verdicts.get(pick.key, "unread")
        if verdict == "recipe":
            known.append(pick)
        elif verdict == "unread":
            unread.append(pick)
    kept = [*known, *unread][:limit]
    seen.update(pick.key for pick in kept)
    return [pick.row for pick in kept]
