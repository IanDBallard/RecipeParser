"""An answer sent as NDJSON, one JSON object to a line, from a worker thread.

A request that takes seconds runs its work in a thread and streams what the work emits. The work
ends with ``emit(None)`` and stops early once ``cancel`` is set, which happens when the cook leaves.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import AsyncIterator, Callable
from typing import Any

MEDIA_TYPE = "application/x-ndjson"


def line(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def error(code: str, detail: str) -> dict[str, Any]:
    return {"type": "error", "code": code, "detail": detail}


async def stream(
    target: Callable[..., None],
    name: str,
    cancel: threading.Event | None,
    *,
    idle: tuple[float, dict[str, Any]] | None = None,
    **kwargs: Any,
) -> AsyncIterator[bytes]:
    """Run ``target(**kwargs, cancel=, emit=)`` in a worker thread and yield what it emits as NDJSON.

    The worker ends with ``emit(None)``. Leaving early (the cook went away) sets ``cancel``.
    ``idle`` is (seconds, line): the line is sent each time the worker has been silent for that
    long, so that a closed connection is noticed while nothing else is being written.
    """
    cancel = cancel if cancel is not None else threading.Event()
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    def emit(item: dict[str, Any] | None) -> None:
        try:
            loop.call_soon_threadsafe(lines.put_nowait, item)
        except RuntimeError:  # the loop has closed: the response is long gone
            pass

    async def next_line() -> dict[str, Any] | None:
        if idle is None:
            return await lines.get()
        seconds, waiting = idle
        try:
            return await asyncio.wait_for(lines.get(), seconds)
        except TimeoutError:
            return waiting

    worker = threading.Thread(target=target, name=name, daemon=True, kwargs={**kwargs, "cancel": cancel, "emit": emit})
    worker.start()
    try:
        while (item := await next_line()) is not None:
            yield line(item)
    finally:
        cancel.set()
