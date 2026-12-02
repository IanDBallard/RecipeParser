"""The in-process rate windows behind the AI gate: embeds per minute, searches and finds per hour and per day.

Each window is a deque of the times a user spent a slot, held in this process only: a
restart clears them, and two API processes would each keep their own. The database-backed
pause, allowance and recipe cap stay in ``ai_gate.AiGate``, whose ``check()`` asks this
limiter after them.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable, Deque, Dict

_MINUTE = 60.0
_HOUR = 3600.0
_DAY = 86400.0


def _window_wait(hour: Deque[float], day: Deque[float], per_hour: int, per_day: int, now: float) -> float:
    """Seconds until an hour window and a day window both have room (0 when free). Caller holds the lock."""
    while hour and now - hour[0] >= _HOUR:
        hour.popleft()
    while day and now - day[0] >= _DAY:
        day.popleft()
    wait = 0.0
    if len(hour) >= per_hour:
        wait = max(wait, hour[0] + _HOUR - now)
    if len(day) >= per_day:
        wait = max(wait, day[0] + _DAY - now)
    return wait


class RateLimiter:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        embed_per_minute: int = 60,
        search_per_hour: int = 10,
        search_per_day: int = 30,
        find_per_hour: int = 30,
        find_per_day: int = 100,
    ) -> None:
        self._clock = clock
        self._embed_per_minute = embed_per_minute
        self._search_per_hour = search_per_hour
        self._search_per_day = search_per_day
        self._find_per_hour = find_per_hour
        self._find_per_day = find_per_day
        self._lock = threading.Lock()
        self._embeds: Dict[str, Deque[float]] = defaultdict(deque)
        self._search_hour: Dict[str, Deque[float]] = defaultdict(deque)
        self._search_day: Dict[str, Deque[float]] = defaultdict(deque)
        self._find_hour: Dict[str, Deque[float]] = defaultdict(deque)
        self._find_day: Dict[str, Deque[float]] = defaultdict(deque)

    def _window_slot(
        self,
        hours: Dict[str, Deque[float]],
        days: Dict[str, Deque[float]],
        user_id: str,
        per_hour: int,
        per_day: int,
    ) -> float:
        """Spend a slot in the user's two windows and return 0, or spend nothing and return the wait in seconds."""
        now = self._clock()
        with self._lock:
            hour, day = hours[user_id], days[user_id]
            wait = _window_wait(hour, day, per_hour, per_day, now)
            if wait > 0:
                return wait
            hour.append(now)
            day.append(now)
            return 0.0

    def search_slot(self, user_id: str) -> float:
        """Spend a search slot and return 0, or spend nothing and return the wait in seconds."""
        return self._window_slot(
            self._search_hour, self._search_day, user_id, self._search_per_hour, self._search_per_day
        )

    def find_slot(self, user_id: str) -> float:
        """Spend a find slot (its own windows, apart from search) and return 0, or the wait in seconds."""
        return self._window_slot(self._find_hour, self._find_day, user_id, self._find_per_hour, self._find_per_day)

    def search_retry_after(self, user_id: str) -> float:
        """Seconds until a search slot frees for this user, 0 when one is free."""
        with self._lock:
            return _window_wait(
                self._search_hour[user_id],
                self._search_day[user_id],
                self._search_per_hour,
                self._search_per_day,
                self._clock(),
            )

    def embed_slot(self, user_id: str) -> bool:
        """Spend an embed slot and return true, or spend nothing and return false at the per-minute limit."""
        now = self._clock()
        with self._lock:
            window = self._embeds[user_id]
            while window and now - window[0] >= _MINUTE:
                window.popleft()
            if len(window) >= self._embed_per_minute:
                return False
            window.append(now)
            return True
