"""One heavy Gemini job at a time in this process.

Ingest holds this for the whole claimed run, including a quota wait. Regen,
recategorise, facts, embed, and delivery skip their poll when they cannot take it.
Share-copy and maintenance do not use it: they must keep ticking.
"""
from __future__ import annotations

import threading
from typing import Callable, TypeVar

T = TypeVar("T")

heavy_slot = threading.Lock()


def run_holding_slot(body: Callable[[], T], idle: T) -> T:
    """Run body while this process holds the heavy slot. Return idle if it is taken."""
    if not heavy_slot.acquire(False):
        return idle
    try:
        return body()
    finally:
        heavy_slot.release()
