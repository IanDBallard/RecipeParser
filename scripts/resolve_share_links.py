"""
scripts/resolve_share_links.py — replace each stored share.google link with the page it points to
(Cayenne F-1109, source integrity design D6). Run once, just before the Cayenne migration that makes
``source_url`` unchangeable.

    # dry run (the default) -- resolves the links, prints what it would write and writes nothing
    python scripts/resolve_share_links.py

    # the real thing
    python scripts/resolve_share_links.py --apply

Reads SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY from the environment. Each link is resolved with
``resolve_share_link`` in its owner's base language and cleaned by ``clean_source_url``. A row whose
``source_title`` is ``share.google`` also gets the page's host as its title. A row is written only while
it still holds what was read. A link that does not resolve keeps its address and is listed with why.
``source_key`` is not written: the migration recomputes every key. The output names rows by id and
pages by host, never a title or a full address.

Links are resolved one at a time with a short pause between them.
"""
from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Protocol, Sequence, Tuple

import httpx
from postgrest.exceptions import APIError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from recipeparser.adapters.profiles import read_base_language  # noqa: E402
from recipeparser.core.citation import clean_source_url, host_of  # noqa: E402
from recipeparser.io.readers import guarded_fetch  # noqa: E402
from recipeparser.io.readers.guarded_fetch import resolve_share_link  # noqa: E402

PAGE = 500
PAUSE_SECONDS = 0.5
SHARE_HOST = "share.google"
# Google's own pages under any country's domain (errors, consent, sign-in, redirectors), which
# resolve_share_link can hand back: it only follows share.google and google.com.
_GOOGLES_OWN = re.compile(r"(^|\.)(share\.google|google\.[a-z]{2,3}(\.[a-z]{2})?|consent\.youtube\.com)$")


class Resolver(Protocol):
    def __call__(self, url: str, *, base_language: str) -> str: ...


class ResolveFailed(OSError):
    """A resolution that failed; its message names the cause and holds no address."""


@dataclass(frozen=True)
class ShareLinkChange:
    recipe_id: str
    old_url: str
    new_url: Optional[str]  # None: unresolved, and ``reason`` says why
    new_title: Optional[str] = None  # None: the title stays
    reason: Optional[str] = None


def _change(row: Dict[str, Any], resolve: Resolver) -> ShareLinkChange:
    rid, old = str(row["id"]), str(row["source_url"])
    try:
        target = resolve(old, base_language=row["base_language"])
    except ResolveFailed as exc:
        return ShareLinkChange(rid, old, None, reason=str(exc))
    except (OSError, ValueError) as exc:  # requests' errors are OSErrors; their messages hold addresses
        return ShareLinkChange(rid, old, None, reason=type(exc).__name__)
    if target == old:
        return ShareLinkChange(rid, old, None, reason="the link led to no page")
    new = clean_source_url(target)
    if new is None:
        return ShareLinkChange(rid, old, None, reason="it led to an address that is not http(s)")
    host = host_of(new)
    if _GOOGLES_OWN.search(host):
        return ShareLinkChange(rid, old, None, reason=f"it led to Google's own page ({host})")
    title = host if row.get("source_title") == SHARE_HOST else None
    return ShareLinkChange(rid, old, new, new_title=title)


def plan_share_links(rows: Sequence[Dict[str, Any]], resolve: Resolver) -> List[ShareLinkChange]:
    """What to write for each row, writing nothing. A row carries its owner's ``base_language``."""
    return [_change(row, resolve) for row in rows]


class _FailureNames(logging.Handler):
    """Keeps the type of the last exception a log record carried, and prints nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.last: Optional[str] = None

    def emit(self, record: logging.LogRecord) -> None:
        for arg in record.args if isinstance(record.args, tuple) else ():
            if isinstance(arg, BaseException):
                self.last = type(arg).__name__


@contextmanager
def _quiet_fetch_log() -> Iterator[_FailureNames]:
    """resolve_share_link logs whole addresses and swallows its errors: hold its log back, keep the error's name."""
    logger, names = guarded_fetch.log, _FailureNames()
    propagate = logger.propagate
    logger.addHandler(names)
    logger.propagate = False
    try:
        yield names
    finally:
        logger.removeHandler(names)
        logger.propagate = propagate


def _resolve_politely(url: str, *, base_language: str) -> str:
    time.sleep(PAUSE_SECONDS)
    with _quiet_fetch_log() as failure:
        target = resolve_share_link(url, base_language=base_language)
    if target == url and failure.last:
        raise ResolveFailed(failure.last)
    return target


def _client() -> Any:
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set.")
    from supabase import create_client  # noqa: PLC0415

    return create_client(url, key)


def _share_link_rows(sb: Any) -> List[Dict[str, Any]]:
    """Every recipe whose link is on share.google, each with its owner's base language."""
    rows: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = (sb.table("recipes").select("id,user_id,source_url,source_title")
                .ilike("source_url", f"%{SHARE_HOST}%").order("id")
                .range(offset, offset + PAGE - 1).execute().data or [])
        if not page:
            break
        rows.extend(page)
        offset += len(page)
    rows = [r for r in rows if host_of(r["source_url"]) == SHARE_HOST]  # not a link that only mentions it
    languages = {user: read_base_language(sb, user) for user in {r["user_id"] for r in rows}}
    return [{**r, "base_language": languages[r["user_id"]]} for r in rows]


def _write(sb: Any, change: ShareLinkChange) -> bool:
    """False when the row no longer holds what was read, so nothing was written."""
    patch = {"source_url": change.new_url}
    if change.new_title:
        patch["source_title"] = change.new_title
    query = sb.table("recipes").update(patch).eq("id", change.recipe_id).eq("source_url", change.old_url)
    if change.new_title:
        query = query.eq("source_title", SHARE_HOST)
    return bool(query.execute().data)


def _apply(sb: Any, changes: Sequence[ShareLinkChange]) -> Tuple[int, List[str], List[str]]:
    """(rows written, ids changed meanwhile, 'id (why)' of each failed write)."""
    written = 0
    moved: List[str] = []
    failed: List[str] = []
    for change in changes:
        try:
            if _write(sb, change):
                written += 1
            else:
                moved.append(change.recipe_id)
        except APIError as exc:
            failed.append(f"{change.recipe_id} ({exc.code})")
        except httpx.HTTPError as exc:
            failed.append(f"{change.recipe_id} ({type(exc).__name__})")
    return written, moved, failed


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Resolve the stored share.google links.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Write nothing (the default).")
    mode.add_argument("--apply", action="store_true", help="Actually write.")
    args = ap.parse_args(argv)
    sb = _client()

    rows = _share_link_rows(sb)
    print(f"{len(rows)} recipe(s) with a {SHARE_HOST} link; resolving them one at a time")
    changes = plan_share_links(rows, _resolve_politely)
    resolved = [c for c in changes if c.new_url]
    unresolved = [c for c in changes if not c.new_url]
    for c in resolved:
        print(f"  {c.recipe_id} -> {host_of(c.new_url or '')}" + (" (and its title)" if c.new_title else ""))
    print(f"{len(resolved)} resolved, {len(unresolved)} unresolved")
    for c in unresolved:
        print(f"  unresolved: {c.recipe_id} -- {c.reason}")

    if not args.apply:
        print(f"would write {len(resolved)}")
        print("DRY RUN -- nothing was written. Re-run with --apply to write.")
        return 0

    written, moved, failed = _apply(sb, resolved)
    for rid in moved:
        print(f"  changed meanwhile: {rid}")
    for line in failed:
        print(f"  failed: {line}")
    print(f"wrote {written}, {len(moved)} changed meanwhile, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
