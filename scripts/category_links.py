"""
scripts/category_links.py -- what the operator scripts that file recipes share: the service-role
client, paged reads, and the two writes to ``recipe_categories``.
"""
from __future__ import annotations

import os
import uuid
from typing import Any, Callable, Dict, List

PAGE = 500


def paged(query: Callable[[], Any], order: str = "id") -> List[Dict[str, Any]]:
    """Every row of a query, a page at a time: PostgREST caps one answer.

    ``query`` builds the query afresh for each page. ``order`` must be a column that keeps the
    pages from overlapping.
    """
    out: List[Dict[str, Any]] = []
    offset = 0
    while True:
        page = query().order(order).range(offset, offset + PAGE - 1).execute().data or []
        out.extend(page)
        if len(page) < PAGE:
            return out
        offset += PAGE


def supabase_client() -> Any:
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must both be set.")
    from supabase import create_client  # noqa: PLC0415
    return create_client(url, key)


def add_link(sb: Any, user_id: str, recipe_id: str, category_id: str) -> None:
    """File a recipe under a category. A link already there is left as it is. Raises on failure."""
    sb.table("recipe_categories").upsert(
        [{"id": str(uuid.uuid4()), "recipe_id": recipe_id, "category_id": category_id, "user_id": user_id}],
        on_conflict="recipe_id,category_id", ignore_duplicates=True,
    ).execute()


def drop_link(sb: Any, user_id: str, recipe_id: str, category_id: str) -> None:
    """Take a recipe out of a category. A link already gone is not an error. Raises on failure.

    Filtered on the user too: the service-role client is not held back by row security.
    """
    (sb.table("recipe_categories").delete()
     .eq("recipe_id", recipe_id).eq("category_id", category_id).eq("user_id", user_id).execute())
