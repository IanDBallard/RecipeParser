"""recipeparser/adapters/rate_limits.py - the in-process windows, apart from the gate's database reads."""

from __future__ import annotations

from recipeparser.adapters.rate_limits import WINDOWS, RateLimiter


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
    limits = RateLimiter(clock=clock, windows={"search": (1, 30), "find": (1, 100)})
    assert limits.slot("search", "u1") == 0
    assert limits.slot("search", "u1") == 3600.0
    assert limits.slot("find", "u1") == 0
    clock.t = 600.0
    assert limits.search_retry_after("u1") == 3000.0


def test_refusal_spends_nothing() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock, windows={"search": (1, 30)})
    limits.slot("search", "u1")
    clock.t = 1800.0
    assert limits.slot("search", "u1") == 1800.0
    clock.t = 3600.0
    assert limits.slot("search", "u1") == 0


def test_the_table_holds_the_three_windows() -> None:
    assert {k: WINDOWS[k] for k in ("search", "find", "help")} == {
        "search": (10, 30),
        "find": (30, 100),
        "help": (20, 60),
    }


def test_page_kinds_have_their_windows() -> None:
    assert WINDOWS["page_pictures"] == (30, 100)
    assert WINDOWS["page_picture"] == (60, 200)
    assert set(WINDOWS) == {"search", "find", "help", "page_pictures", "page_picture", "translate", "full_recipe",
                            "region"}


def test_help_allows_twenty_an_hour_then_waits() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock)
    for _ in range(20):
        assert limits.slot("help", "u1") == 0
    assert limits.slot("help", "u1") == 3600.0
    assert limits.slot("help", "u2") == 0
    assert limits.slot("search", "u1") == 0  # apart from search
    clock.t = 3600.0
    assert limits.slot("help", "u1") == 0


def test_help_day_window_sixty() -> None:
    clock = _Clock()
    limits = RateLimiter(clock=clock)
    for hour in range(3):
        clock.t = hour * 3600.0
        for _ in range(20):
            assert limits.slot("help", "u1") == 0
    clock.t = 3 * 3600.0
    assert limits.slot("help", "u1") == 86400.0 - 3 * 3600.0


def test_translate_windows() -> None:
    assert WINDOWS["translate"] == (10, 30)


def test_full_recipe_windows() -> None:
    assert WINDOWS["full_recipe"] == (10, 30)


def test_region_windows() -> None:
    assert WINDOWS["region"] == (10, 30)
