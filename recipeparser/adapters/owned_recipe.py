"""A recipe read as its owner's: the check a request makes before it works on the recipe it names.

The refusals are the caller's words, since the cook reads them beside what they asked for.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, status

from recipeparser.adapters.error_log import error_name_and_frames

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OwnedRecipeWords:
    """What one caller says when the recipe cannot be had."""

    not_configured: str  #: 503, the server has no database
    unreachable: str  #: 503, the read failed
    not_found: str  #: 404; ``{recipe_id}`` in it is replaced by the id
    doing: str  #: for the log: "while <doing>"


def owned_recipe(
    get_service_client: Callable[[], Any],
    recipe_id: str,
    user_id: str,
    columns: str = "id",
    *,
    words: OwnedRecipeWords,
) -> tuple[Any, dict[str, Any]]:
    """The service client and the recipe's row (``columns`` of it), having confirmed the caller owns ``recipe_id``.

    404, never 403, for a recipe the caller does not own: a row someone else owns must not be
    distinguishable from one that does not exist, or the table becomes enumerable by id.

    It blocks on the database, so an ``async`` caller runs it in a thread.
    """
    sb = get_service_client()
    if sb is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=words.not_configured)
    try:
        query = sb.table("recipes").select(columns).eq("id", recipe_id).eq("user_id", user_id).limit(1)
        rows = query.execute().data or []
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and answered as a 503, never swallowed  # fail-loud.quota-cancel-ok: a database read raises neither
        # Never the message: the columns read can hold the recipe's text.
        logger.error("Could not read recipe %s while %s: %s", recipe_id, words.doing, error_name_and_frames(exc))
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=words.unreachable) from exc
    if not rows:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=words.not_found.format(recipe_id=recipe_id)
        )
    return sb, rows[0]
