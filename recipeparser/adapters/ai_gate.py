"""The AI gate (AI caps spec §2): the kill switch, the recipe cap and the search rate limit.

The kill switch and the recipe cap read state from Postgres through the service role
(plan A's tables); the rate windows are in-process, in ``rate_limits.RateLimiter``, which
``check()`` asks after them.
A process with no database configured (local runs and tests) allows everything
and says so once, at WARNING. When the database is configured, a missing
allowance row fails closed, as paused. Refusals are 429 and 503, never 403:
the client reads a 403 as "sign in again" (spec D10).
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from fastapi import HTTPException, status

from recipeparser.adapters.rate_limits import LimitKind, RateLimiter

log = logging.getLogger(__name__)

PAUSED_DETAIL = "Cayenne's AI features are paused for now. Everything else still works."
CAP_DETAIL = "You've used all {cap} of your beta recipe imports."
EMBED_RATE_DETAIL = "Searching too quickly. Try again in a moment."
SEARCH_RATE_DETAIL = "You can search more deeply again in {when}."
FIND_RATE_DETAIL = "You can search again in {when}."
HELP_RATE_DETAIL = "You can ask Help again in {when}."
PAGE_PICTURES_RATE_DETAIL = "You can look at the page's pictures again in {when}."
TRANSLATE_RATE_DETAIL = "You can translate again in {when}."
FULL_RECIPE_RATE_DETAIL = "You can write a full recipe again in {when}."
REGION_RATE_DETAIL = "You can adjust a recipe for your country again in {when}."

LIMIT_DETAIL: dict[LimitKind, str] = {
    "search": SEARCH_RATE_DETAIL,
    "find": FIND_RATE_DETAIL,
    "help": HELP_RATE_DETAIL,
    "page_pictures": PAGE_PICTURES_RATE_DETAIL,
    "page_picture": PAGE_PICTURES_RATE_DETAIL,
    "translate": TRANSLATE_RATE_DETAIL,
    "full_recipe": FULL_RECIPE_RATE_DETAIL,
    "region": REGION_RATE_DETAIL,
}

_HOUR = 3600.0


def search_when(seconds: float) -> str:
    """The wait in the cook's words: a minute, N minutes (rounded up), or N hours from 90 minutes."""
    if seconds < 60:
        return "a minute"
    if seconds < 90 * 60:
        return f"{math.ceil(seconds / 60)} minutes"
    return f"{math.ceil(seconds / _HOUR)} hours"


@dataclass(frozen=True)
class Allowance:
    recipe_cap: int
    exempt: bool
    left: Optional[int]  #: recipes left, never below 0; None when exempt (Cayenne's allowance_left, the one rule)


class NoAllowanceError(RuntimeError):
    """An account has no ai_allowance row, so whether AI may work for it is not known."""


class AiGate:
    def __init__(
        self,
        get_client: Callable[[], Any],
        *,
        clock: Callable[[], float] = time.monotonic,
        embed_per_minute: int = 60,
        paused_ttl: float = 30.0,
    ) -> None:
        self._get_client = get_client
        self._clock = clock
        self._paused_ttl = paused_ttl
        self._paused_at: Optional[float] = None
        self._paused_value = False
        self._lock = threading.Lock()
        self._warned_unconfigured = False
        self.limits = RateLimiter(clock=clock, embed_per_minute=embed_per_minute)

    def _client(self) -> Any:
        sb = self._get_client()
        if sb is None and not self._warned_unconfigured:
            self._warned_unconfigured = True
            log.warning("ai_gate: no database configured — the AI gate allows everything.")
        return sb

    def _read_paused(self) -> bool:
        """ai_settings.paused as it is now. Raises what the read raises."""
        sb = self._client()
        if sb is None:
            return False
        rows = sb.table("ai_settings").select("paused").eq("id", True).limit(1).execute().data or []
        return bool(rows[0]["paused"]) if rows else False

    def paused(self) -> bool:
        """ai_settings.paused, cached for paused_ttl seconds; a read error counts as paused."""
        now = self._clock()
        with self._lock:
            if self._paused_at is not None and now - self._paused_at < self._paused_ttl:
                return self._paused_value
        try:
            value = self._read_paused()
        except Exception:  # noqa: BLE001
            log.exception("ai_gate: could not read ai_settings; treating AI as paused.")
            value = True
        with self._lock:
            self._paused_at, self._paused_value = now, value
        return value

    def allowance(self, user_id: str) -> Optional[Allowance]:
        sb = self._client()
        if sb is None:
            return Allowance(0, True, None)
        rows = (
            sb.table("ai_allowance")
            .select("recipe_cap,exempt,allowance_left")
            .eq("user_id", user_id)
            .limit(1)
            .execute()
            .data
            or []
        )
        if not rows:
            log.error("ai_gate: no ai_allowance row for %s; refusing its AI work.", user_id)
            return None
        r = rows[0]
        left = r["allowance_left"]
        return Allowance(int(r["recipe_cap"]), bool(r["exempt"]), None if left is None else int(left))

    def ai_allowed(self, user_id: str) -> bool:
        """For the background workers: not paused, or the owner is exempt."""
        if not self.paused():
            return True
        try:
            row = self.allowance(user_id)
        except Exception:  # noqa: BLE001
            log.exception("ai_gate: could not read the allowance for %s.", user_id)
            return False
        return row is not None and row.exempt

    def read_ai_allowed(self, user_id: str) -> bool:
        """``ai_allowed`` for a script that lists its failures: read now, not from the cache, and a state that
        cannot be read is raised, not answered as no. Raises NoAllowanceError where the row is needed and missing."""
        if not self._read_paused():
            return True
        row = self.allowance(user_id)
        if row is None:
            raise NoAllowanceError(f"no ai_allowance row for {user_id}")
        return row.exempt

    def check(
        self,
        user_id: str,
        *,
        imports: bool = False,
        embed: bool = False,
        limit: LimitKind | None = None,
        cap_detail: str = CAP_DETAIL,
    ) -> None:
        """Refuse with a worded 503 or 429, or return. ``cap_detail`` is what the recipe cap's refusal says;
        ``{cap}`` in it is replaced by the cap."""
        try:
            row = self.allowance(user_id)
        except Exception:  # noqa: BLE001
            log.exception("ai_gate: could not read the allowance for %s; refusing.", user_id)
            row = None
        if row is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=PAUSED_DETAIL)
        if not row.exempt and self.paused():
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=PAUSED_DETAIL)
        if imports and row.left == 0:
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail=cap_detail.format(cap=row.recipe_cap))
        if embed and not self.limits.embed_slot(user_id):
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail=EMBED_RATE_DETAIL)
        if limit is not None and not row.exempt:
            self.spend(limit, user_id)

    def spend(self, kind: LimitKind, user_id: str) -> None:
        """Spend a slot in the kind's windows, or raise the worded 429 with its Retry-After.

        It reads no allowance and no pause: an exempt cook spends a slot too, because these
        limits guard the fetcher, not the AI budget. ``check()`` calls it for its own kind.
        """
        wait = self.limits.slot(kind, user_id)
        if wait > 0:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                detail=LIMIT_DETAIL[kind].format(when=search_when(wait)),
                headers={"Retry-After": str(max(1, math.ceil(wait)))},
            )

    def consume_recipe(self, user_id: str) -> bool:
        """Spend one recipe of the allowance; false at the cap, and false on any error (fail closed)."""
        try:
            sb = self._client()
            if sb is None:
                return True
            return bool(sb.rpc("consume_recipe_allowance", {"p_user": user_id}).execute().data)
        except Exception:  # noqa: BLE001
            log.exception("ai_gate: consume_recipe_allowance failed for %s; stopping at the cap.", user_id)
            return False
