"""recipeparser/adapters/rate_limits.py - the in-process windows, apart from the gate's database reads."""

from __future__ import annotations

from recipeparser.adapters.rate_limits import RateLimiter


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_embed_window_slides_per_minute() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock, embed_per_minute=2)
    assert limits.embed_slot("u1") and limits.embed_slot("u1")
    assert not limits.embed_slot("u1")
    assert limits.embed_slot("u2")
    clock.t = 60.0
    assert limits.embed_slot("u1")


def test_search_and_find_windows_are_apart() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock, search_per_hour=1, find_per_hour=1)
    assert limits.search_slot("u1") == 0
    assert limits.search_slot("u1") == 3600.0
    assert limits.find_slot("u1") == 0
    clock.t = 600.0
    assert limits.search_retry_after("u1") == 3000.0


def test_refusal_spends_nothing() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock, search_per_hour=1)
    limits.search_slot("u1")
    clock.t = 1800.0
    assert limits.search_slot("u1") == 1800.0
    clock.t = 3600.0
    assert limits.search_slot("u1") == 0
