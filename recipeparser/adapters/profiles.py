"""What a cook's profile says to the parser: their base language (foreign-language recipes D3)."""

from __future__ import annotations

from typing import Any

import httpx
from postgrest.exceptions import APIError

from recipeparser.exceptions import ProfileReadError


def read_base_language(sb: Any, user_id: str) -> str:
    """``profiles.base_language`` of ``user_id``, read through the service client ``sb``.

    One database read: a request or a job calls it once and hands the answer on. A read that fails or
    finds nothing raises ``ProfileReadError``, as does no database (``sb`` None): English is never assumed.
    """
    if sb is None:
        raise ProfileReadError()
    try:
        rows = sb.table("profiles").select("base_language").eq("id", user_id).limit(1).execute().data
    except (APIError, httpx.HTTPError) as exc:
        raise ProfileReadError() from exc
    language = rows[0]["base_language"] if rows else None
    if not language:
        raise ProfileReadError()
    return str(language)
