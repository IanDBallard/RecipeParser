"""
recipeparser/adapters/maintenance_worker.py — the timed sweeps (Cayenne's recipe-sharing
design, Part 4; household design, Part 3).

Pending shares past expires_at become expired every fifteen minutes, and shares resolved more
than thirty days ago are deleted once a day; household invites ride the same two timers, and declined invite requests are purged on the daily one. Each
sweep is one database function. A poll does no work of its own between due times, so it never
keeps run_workers from sleeping.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

log = logging.getLogger(__name__)

EXPIRE_EVERY_SECONDS = 15 * 60
PURGE_EVERY_SECONDS = 24 * 60 * 60


class MaintenanceWorker:
    # A sweep is a timer, not a backlog: the loop keeps its pause between polls.
    keeps_loop_busy = False

    def __init__(self, supabase: Any, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._sb = supabase
        self._clock = clock
        self._next_expire: Optional[float] = None
        self._next_purge: Optional[float] = None

    def run_once(self) -> int:
        """Run each sweep that is due. Returns 0: a sweep must not keep run_workers from sleeping."""
        now = self._clock()
        if self._next_expire is None or now >= self._next_expire:
            self._next_expire = now + EXPIRE_EVERY_SECONDS
            self._call("expire_recipe_shares")
            self._call("expire_household_invites")
        if self._next_purge is None or now >= self._next_purge:
            self._next_purge = now + PURGE_EVERY_SECONDS
            self._call("purge_recipe_shares")
            self._call("purge_household_invites")
            self._call("purge_invite_requests")
        return 0

    def _call(self, fn: str) -> None:
        """Best effort: a failure waits for the next due time rather than retrying every poll,
        which would fill the log for as long as the database is away."""
        try:
            n = self._sb.rpc(fn, {}).execute().data
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a sweep is best-effort, logged, and runs again at its next due time  # fail-loud.quota-cancel-ok: a database call raises neither
            log.error("%s failed: %s", fn, exc)
            return
        if n:
            log.info("%s: %s row(s).", fn, n)
