"""
Supabase-backed category source for the API adapter.

Fetches the authenticated user's multipolar taxonomy from the Supabase
``categories`` table and returns both:

  1. ``load_axes()``  — axis_name → [tag, ...] dict for LLM prompt injection
  2. ``load_category_ids()`` — category_name → UUID dict for junction table writes

The ``categories`` table schema (from .clinerules):

    create table categories (
        id          uuid primary key default uuid_generate_v4(),
        user_id     uuid references auth.users not null,
        name        text not null,
        parent_id   uuid references categories(id),  -- nullable, supports nesting
        created_at  timestamp with time zone default timezone('utc'::text, now())
    );

Axis mapping strategy (mirrors the 4-layer faceted model):
  - Rows with ``parent_id IS NULL`` → axis names (Level 1)
  - Their direct children → tags under that axis (Level 2)
  - Deeper nesting (Level 3-4) is flattened into the nearest Level-2 axis

This source uses the SUPABASE_SERVICE_ROLE_KEY to bypass RLS so it can read
any user's categories.  It must NEVER be called from the mobile client.

Required env vars (read from environment at call time — not at import):
  SUPABASE_URL              — e.g. https://<ref>.supabase.co
  SUPABASE_SERVICE_ROLE_KEY — service-role key (never the anon key)
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Set

import httpx

from recipeparser.core.ports import CategorySource
from recipeparser.core.roles import ROLE_KEYS
from recipeparser.core.taxonomy import (
    axes_from_rows,
    component_excluded_axes,
    ids_by_key,
    parents_from_rows,
    subtree_ids,
    without_app_owned,
)
from recipeparser.exceptions import CategoryLoadError

log = logging.getLogger(__name__)

# The sentence the job row shows the cook; the cause is in the log.
_LOAD_FAILED = "Your categories could not be loaded, so nothing was imported. Try again in a moment."


class SupabaseCategorySource(CategorySource):
    """
    Loads taxonomy axes and category UUIDs from Supabase.

    Args:
        supabase_url: Base URL of the Supabase project (e.g.
                      ``https://<ref>.supabase.co``).  Falls back to the
                      ``SUPABASE_URL`` env var if not provided.
        service_key:  Service-role key.  Falls back to the
                      ``SUPABASE_SERVICE_ROLE_KEY`` env var if not provided.
    """

    def __init__(
        self,
        supabase_url: Optional[str] = None,
        service_key: Optional[str] = None,
    ) -> None:
        self._url = (supabase_url or os.getenv("SUPABASE_URL") or "").rstrip("/")
        self._key = service_key or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

    # ------------------------------------------------------------------
    # CategorySource interface
    # ------------------------------------------------------------------

    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        """
        Fetch the user's category tree from Supabase and return it as a
        multipolar axis dict.

        Returns {} if:
        - Supabase credentials are not configured (local or test mode)
        - The user has no categories defined

        Raises CategoryLoadError when the request fails or answers with
        something other than a list of rows: an import that cannot know the
        user's categories must not write every recipe untagged as a success.
        """
        rows = self._fetch_categories(user_id)
        if not rows:
            return {}

        axes = self._build_axes(without_app_owned(rows))
        log.info(
            "SupabaseCategorySource: loaded %d axes for user %s.",
            len(axes),
            user_id,
        )
        return axes

    def load_parents(self, user_id: str = "") -> Dict[str, str]:
        """
        ``{tag name: parent tag name}`` for the user's nested tags
        (``core.taxonomy.parents_from_rows``).  Raises CategoryLoadError when
        the fetch fails, as ``load_axes`` does.
        """
        return parents_from_rows(without_app_owned(self._fetch_categories(user_id)))

    def load_component_skip(self, user_id: str = "") -> Set[str]:
        """
        The axis names a component is never filed under, read by key so a renamed
        Meal or Course is still found.  Raises CategoryLoadError as ``load_axes`` does.
        """
        return component_excluded_axes(self._fetch_categories(user_id))

    def load_role_ids(self, user_id: str = "") -> Dict[str, str]:
        """
        ``{key: id}`` for the two Role rows, found by key so a renamed row is still
        linked.  Raises CategoryLoadError as ``load_axes`` does.
        """
        ids = ids_by_key(self._fetch_categories(user_id))
        return {key: ids[key] for key in ROLE_KEYS.values() if key in ids}

    def load_category_ids(self, user_id: str = "") -> Dict[str, str]:
        """
        Return a flat mapping of category_name → UUID for all of the user's
        categories.  Used by the Supabase writer to populate the
        ``recipe_categories`` junction table.

        Returns {} if credentials are missing or the user has no categories;
        raises CategoryLoadError when the request fails.
        """
        rows = self._fetch_categories(user_id)
        if not rows:
            return {}

        # Role is never an AI axis: its rows are not offered, so they are not resolvable.
        role = subtree_ids("role", rows)
        rows = [r for r in rows if r.get("id") not in role]

        # Build name → id map. A duplicate name raises rather than last-write-wins
        # (D6, 2026-09-13): this map is how the writer turns a model's tag name back
        # into a category id, so two categories sharing a name means every recipe
        # tagged with it lands under whichever row was read last — a misfiling with
        # no error and no trace. The unique (user_id, name) index makes duplicates
        # unrepresentable today, which is exactly why this is cheap to assert now,
        # before anyone scopes names per axis and makes it possible.
        name_to_id: Dict[str, str] = {}
        for row in rows:
            name = row.get("name", "").strip()
            cat_id = row.get("id", "")
            if not (name and cat_id):
                continue
            if name in name_to_id and name_to_id[name] != cat_id:
                raise ValueError(
                    "Two categories are named {!r} ({} and {}) for user {}: a tag name "
                    "must identify one category.".format(name, name_to_id[name], cat_id, user_id)
                )
            name_to_id[name] = cat_id

        log.debug(
            "SupabaseCategorySource: %d category name→id mappings for user %s.",
            len(name_to_id),
            user_id,
        )
        return name_to_id

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _fetch_categories(self, user_id: str) -> List[Dict[str, Any]]:
        """
        Query Supabase for all category rows belonging to ``user_id``.

        Returns a list of row dicts; [] when credentials are not configured
        (local or test mode) or the user has none. Raises CategoryLoadError
        when the request fails or its answer is not a list of rows.
        """
        if not self._url or not self._key:
            log.warning(
                "SupabaseCategorySource: SUPABASE_URL or SUPABASE_SERVICE_ROLE_KEY "
                "not configured — returning empty axes."
            )
            return []

        endpoint = f"{self._url}/rest/v1/categories"
        headers = {
            "Authorization": f"Bearer {self._key}",
            "apikey": self._key,
        }
        params = {
            "user_id": f"eq.{user_id}",
            "select": "id,name,parent_id,key",
            "order": "name.asc",
        }

        try:
            resp = httpx.get(endpoint, headers=headers, params=params, timeout=10.0)
            resp.raise_for_status()
            rows: Any = resp.json()
        except httpx.HTTPStatusError as exc:
            log.error(
                "SupabaseCategorySource: HTTP %s fetching categories for user %s: %s",
                exc.response.status_code,
                user_id,
                exc.response.text[:200],
            )
            raise CategoryLoadError(_LOAD_FAILED) from exc
        except (httpx.HTTPError, ValueError) as exc:
            # A transport failure (timeout, refused connection) or a body that is not JSON.
            log.error(
                "SupabaseCategorySource: could not fetch categories for user %s: %s",
                user_id,
                exc,
            )
            raise CategoryLoadError(_LOAD_FAILED) from exc

        if not isinstance(rows, list):
            log.error(
                "SupabaseCategorySource: unexpected response shape for user %s: %r",
                user_id,
                str(rows)[:200],
            )
            raise CategoryLoadError(_LOAD_FAILED)

        log.debug(
            "SupabaseCategorySource: fetched %d category rows for user %s.",
            len(rows),
            user_id,
        )
        return rows

    def _build_axes(self, rows: List[Dict[str, Any]]) -> Dict[str, List[str]]:
        """
        Convert a flat list of category rows into a multipolar axis dict.

        Mapping:
        - parent_id IS NULL → axis (Level 1)
        - every descendant of an axis, at any depth → a tag of that axis
        - axes with no children become a single-tag axis (axis name == tag name),
          preserving the Zero-Tag Mandate semantics while still letting the LLM
          match against them

        The walk itself lives in ``core.taxonomy`` (2026-09-13, stage 7C) because
        the bulk-recategorise worker has to describe the same taxonomy the same
        way, and it did not: it read a node's immediate parent, so a level-3 tag
        was offered under a different axis at ingest and at recategorise. This is
        a delegation, not a behaviour change.
        """
        return axes_from_rows(rows)
