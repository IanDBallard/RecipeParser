"""recipeparser/adapters/ndjson.py - a worker thread's lines as an NDJSON response."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Callable

import pytest

from recipeparser.adapters import ndjson

WAITING = {"type": "waiting"}
Emit = Callable[[dict[str, Any] | None], None]


def _collect(target: Callable[..., None], **kwargs: Any) -> list[dict[str, Any]]:
    async def run() -> list[dict[str, Any]]:
        return [json.loads(raw) async for raw in ndjson.stream(target, "test-ndjson", None, **kwargs)]

    return asyncio.run(run())


def test_a_line_is_one_json_object_in_utf8() -> None:
    assert ndjson.MEDIA_TYPE == "application/x-ndjson"
    assert ndjson.line({"text": "crème\nbrûlée"}) == '{"text": "crème\\nbrûlée"}\n'.encode()


def test_an_error_names_its_code_and_detail() -> None:
    assert ndjson.error("timeout", "Too long.") == {"type": "error", "code": "timeout", "detail": "Too long."}


def test_the_workers_lines_arrive_in_order_with_its_arguments() -> None:
    def work(*, word: str, cancel: threading.Event, emit: Emit) -> None:
        emit({"n": 1, "word": word, "cancelled": cancel.is_set()})
        emit({"n": 2})
        emit(None)
        emit({"n": 3})  # after the end: never sent

    assert _collect(work, word="soup") == [{"n": 1, "word": "soup", "cancelled": False}, {"n": 2}]


def _silent_until(release: threading.Event) -> Callable[..., None]:
    """A worker that says nothing until ``release``, then sends one line and ends."""

    def work(*, cancel: threading.Event, emit: Emit) -> None:
        release.wait(5)
        emit({"type": "done"})
        emit(None)

    return work


def test_the_idle_line_is_sent_while_the_worker_is_silent() -> None:
    release = threading.Event()

    async def run() -> list[dict[str, Any]]:
        lines = []
        async for raw in ndjson.stream(_silent_until(release), "test-ndjson", None, idle=(0.01, WAITING)):
            lines.append(json.loads(raw))
            if len(lines) == 3:
                release.set()
        return lines

    lines = asyncio.run(asyncio.wait_for(run(), 5))
    assert lines[:3] == [WAITING] * 3  # again for each silence, not once
    assert lines[-1] == {"type": "done"}  # and the worker's own line is not lost to a wait that ran out


def test_no_idle_line_is_sent_without_one() -> None:
    release = threading.Event()

    async def run() -> list[dict[str, Any]]:
        asyncio.get_running_loop().call_later(0.1, release.set)
        return [json.loads(raw) async for raw in ndjson.stream(_silent_until(release), "test-ndjson", None)]

    assert asyncio.run(run()) == [{"type": "done"}]


@pytest.mark.parametrize("idle", [None, (0.01, WAITING)])
def test_closing_the_stream_sets_cancel(idle: tuple[float, dict[str, Any]] | None) -> None:
    cancel = threading.Event()
    seen_by_worker = threading.Event()

    def work(*, cancel: threading.Event, emit: Emit) -> None:
        emit({"n": 1})
        if cancel.wait(5):
            seen_by_worker.set()
        emit(None)

    async def run() -> None:
        stream = ndjson.stream(work, "test-ndjson", cancel, idle=idle)
        assert json.loads(await anext(stream)) == {"n": 1}
        assert not cancel.is_set()
        await stream.aclose()  # type: ignore[attr-defined]  # an async generator
        assert cancel.is_set()
        assert await asyncio.to_thread(seen_by_worker.wait, 5)

    asyncio.run(run())
