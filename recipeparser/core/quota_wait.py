"""Waiting out a used-up daily Gemini quota (#161).

Gemini's free tier allows 500 requests a day per model; a cookbook of a few hundred
chunks needs more than one day's. When the quota is spent, ``gemini._with_backoff``
hands the call to the installed ``QuotaWait``, which sleeps until Gemini says the
quota resets (plus a minute), or 30 minutes when it gives no time, and lets the call
try again. One pause is shared by every thread that meets the quota while it lasts.
After 24 hours of waiting without a success it gives up with
``DailyQuotaExhaustedError``; a success starts the next day's 24 hours afresh.

The server does install a policy, for one claimed ingest run, and clears it in
``finally``. A process-lifetime install is still wrong: a job that sleeps for hours
looks hung to the liveness check (Cayenne F-426).
"""
from __future__ import annotations

import datetime
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, Optional

from recipeparser.exceptions import DailyQuotaExhaustedError, _duration

log = logging.getLogger(__name__)

#: Added to Gemini's own delay, so the retry lands after the reset rather than on it.
MARGIN_SECS = 60.0
#: How often to try when Gemini gives no delay, or the quota is still spent after one.
FALLBACK_SECS = 30 * 60.0
#: How long one stretch of waiting may last before the run gives up.
GIVE_UP_SECS = 24 * 3600.0


# A 429 is the daily quota (not the per-minute one) when its QuotaFailure names a per-day
# quota, or when Gemini asks for longer than this before a retry (#161).
_DAILY_RETRY_SECS = 15 * 60.0
# "Please retry in 17081.5s" or, as Gemini writes it for hours, "Please retry in 4h44m41.229156774s".
_RETRY_IN = re.compile(
    r"retry in (?:(?P<h>[0-9]+)h)?(?:(?P<m>[0-9]+)m)?(?:(?P<s>[0-9]+(?:\.[0-9]+)?)s)?",
    re.IGNORECASE,
)


def _retry_delay_secs(error: Dict[str, Any], message: str) -> Optional[float]:
    """Gemini's suggested delay: RetryInfo's ``retryDelay`` ("17040s"), else "Please retry in 17040.5s"."""
    for detail in error.get("details") or []:
        if isinstance(detail, dict) and str(detail.get("@type", "")).endswith("RetryInfo"):
            delay = str(detail.get("retryDelay", "")).strip()
            if delay.endswith("s"):
                try:
                    return float(delay[:-1])
                except ValueError:
                    pass
    found = _RETRY_IN.search(message or "")
    if not found or not any(found.group(g) for g in ("h", "m", "s")):
        return None
    return int(found.group("h") or 0) * 3600 + int(found.group("m") or 0) * 60 + float(found.group("s") or 0)


def daily_reset_secs(error: Dict[str, Any], message: str) -> Optional[float]:
    """Seconds until the daily quota in a 429's ``error`` body resets; 0.0 when daily with no delay given; None
    when it is not the daily quota."""
    delay = _retry_delay_secs(error, message)
    per_day = any(
        "perday" in str(violation.get("quotaId", "")).lower()
        for detail in error.get("details") or []
        if isinstance(detail, dict)
        for violation in detail.get("violations") or []
        if isinstance(violation, dict)
    )
    if per_day or (delay is not None and delay > _DAILY_RETRY_SECS):
        return delay or 0.0
    return None


class QuotaWait:
    """Wait out a used-up daily quota, and try the call again."""

    def __init__(
        self,
        *,
        give_up_after: float = GIVE_UP_SECS,
        fallback: float = FALLBACK_SECS,
        margin: float = MARGIN_SECS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        on_pause: Optional[Callable[[float], None]] = None,
        wait_when: Optional[Callable[[], bool]] = None,
        on_resume: Optional[Callable[[], None]] = None,
    ) -> None:
        self._give_up_after = give_up_after
        self._fallback = fallback
        self._margin = margin
        self._clock = clock
        self._sleep = sleep
        self._on_pause = on_pause
        self._wait_when = wait_when
        self._on_resume = on_resume
        self._lock = threading.Lock()
        self._resume_at: Optional[float] = None
        self._episode_started: Optional[float] = None
        self.pauses = 0  # times a new pause began, for the log and the tests

    def wait(self, retry_after: Optional[float]) -> None:
        """Sleep until the quota should have reset; raise once 24 hours have gone by.

        ``retry_after`` is Gemini's delay in seconds; 0 or None means it gave none.
        A thread that arrives while a pause is under way joins it. When ``wait_when``
        is None the wait always sleeps. A false ``wait_when()`` raises before any
        pause or sleep.
        """
        if self._wait_when is not None and not self._wait_when():
            raise DailyQuotaExhaustedError(retry_after or None)
        with self._lock:
            now = self._clock()
            if self._resume_at is not None and now < self._resume_at:
                until = self._resume_at  # someone else's pause: join it
            else:
                if self._episode_started is None:
                    self._episode_started = now
                spent = now - self._episode_started
                if spent >= self._give_up_after:
                    raise DailyQuotaExhaustedError(retry_after or None, gave_up_after_secs=spent)
                delay = (retry_after + self._margin) if retry_after else self._fallback
                delay = min(delay, self._give_up_after - spent)
                until = self._resume_at = now + delay
                self.pauses += 1
                wall = datetime.datetime.now().astimezone() + datetime.timedelta(seconds=delay)
                log.warning(
                    "Gemini's daily request quota is used up. Waiting until %s (%s), then trying again. "
                    "Press Ctrl-C to stop and save the recipes made so far.",
                    wall.strftime("%Y-%m-%d %H:%M %z"), _duration(delay),
                )
                if self._on_pause is not None:
                    try:
                        self._on_pause(delay)
                    except Exception:  # a progress message must never stop the wait
                        log.exception("QuotaWait: on_pause callback failed.")
        remaining = until - self._clock()
        if remaining > 0:
            self._sleep(remaining)

    def succeeded(self) -> None:
        """A call went through: the quota is back, and the next wait starts its own 24 hours.

        The episode check and the read of ``on_resume`` happen under the lock. Only the
        caller that found an episode set captures the callback, then calls it outside
        the lock. A caller that finds the episode already clear does not call it. The
        callback must not raise.
        """
        with self._lock:
            if self._episode_started is None:
                return
            self._episode_started = None
            self._resume_at = None
            resume = self._on_resume
        if resume is not None:
            resume()


_installed: Optional[QuotaWait] = None


def install(policy: Optional[QuotaWait]) -> None:
    """Set (or, with None, remove) the process's policy.

    The CLI sets one for its run. The server sets one for one claimed ingest run and
    clears it in ``finally``. A process-lifetime install is still wrong.
    """
    global _installed
    _installed = policy


def current() -> Optional[QuotaWait]:
    """The installed policy, or None: then a used-up daily quota raises at once."""
    return _installed
