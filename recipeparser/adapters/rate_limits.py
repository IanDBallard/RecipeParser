"""The in-process rate windows behind the AI gate: embeds per minute; the other kinds per hour and day.

Each window is a deque of the times a user spent a slot, held in this process only: a
restart clears them, and two API processes would each keep their own. The database-backed
pause, allowance and recipe cap stay in ``ai_gate.AiGate``, whose ``check()`` asks this
limiter after them.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable, Deque, Dict, Literal, Mapping, Optional, Tuple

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


LimitKind = Literal["search", "find", "help", "page_pictures", "page_picture", "translate", "full_recipe", "region"]

# Per hour, per day. One row per kind of work; each kind keeps its own windows.
WINDOWS: Dict[LimitKind, Tuple[int, int]] = {
    "search": (10, 30),
    "find": (30, 100),
    "help": (20, 60),
    "page_pictures": (30, 100),
    "page_picture": (60, 200),
    "translate": (10, 30),
    "full_recipe": (10, 30),
    "region": (10, 30),
}


class RateLimiter:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        embed_per_minute: int = 60,
        windows: Optional[Mapping[LimitKind, Tuple[int, int]]] = None,
    ) -> None:
        self._clock = clock
        self._embed_per_minute = embed_per_minute
        self._windows: Mapping[LimitKind, Tuple[int, int]] = windows if windows is not None else WINDOWS
        self._lock = threading.Lock()
        self._embeds: Dict[str, Deque[float]] = defaultdict(deque)
        self._hour: Dict[LimitKind, Dict[str, Deque[float]]] = {k: defaultdict(deque) for k in self._windows}
        self._day: Dict[LimitKind, Dict[str, Deque[float]]] = {k: defaultdict(deque) for k in self._windows}

    def slot(self, kind: LimitKind, user_id: str) -> float:
        """Spend a slot in the kind's two windows and return 0, or spend nothing and return the wait in seconds."""
        per_hour, per_day = self._windows[kind]
        now = self._clock()
        with self._lock:
            hour, day = self._hour[kind][user_id], self._day[kind][user_id]
            wait = _window_wait(hour, day, per_hour, per_day, now)
            if wait > 0:
                return wait
            hour.append(now)
            day.append(now)
            return 0.0

    def search_retry_after(self, user_id: str) -> float:
        """Seconds until a search slot frees for this user, 0 when one is free."""
        per_hour, per_day = self._windows["search"]
        with self._lock:
            return _window_wait(
                self._hour["search"][user_id], self._day["search"][user_id], per_hour, per_day, self._clock()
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
