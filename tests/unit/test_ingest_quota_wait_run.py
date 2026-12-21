"""An import that meets the used-up daily quota waits inside its run, and its row ends cleanly.

Every row write is a fake; the clock and the sleep are the test's own where the wait would be long.
"""
from __future__ import annotations

import asyncio
import functools
import threading
from typing import Any, Dict, List

import pytest

import recipeparser.config as config
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.core import job_signal, quota_wait

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")

URL = "https://example.com/a"


class _Rows:
    def __init__(self) -> None:
        self.waits: List[Any] = []
        self.finalized: List[Dict[str, Any]] = []

    def write_quota_wait(self, job_id: str, delay: float) -> None:
        self.waits.append(delay)

    def clear_quota_wait(self, job_id: str) -> None:
        self.waits.append("clear")

    def finalize(self, job_id: str, payload: Dict[str, Any]) -> None:
        self.finalized.append(payload)

    def stage_callback(self, job_id: str) -> Any:
        return lambda _stage: None


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    """The installed wait reads this clock, and a patched ``job_signal.sleep`` moves it."""
    clock = _Clock()
    monkeypatch.setattr(quota_wait, "QuotaWait", functools.partial(quota_wait.QuotaWait, clock=clock))
    return clock


def _jobs(rows: _Rows) -> IngestJobs:
    return IngestJobs(
        service_client=lambda: None, ai_gate=lambda: None, job_rows=rows,  # type: ignore[arg-type]
        picture_source=lambda: None, food_check_for=lambda _client: None,
    )


def _run(jobs: IngestJobs, calls: Any) -> None:
    """Run job-1 with a read that makes ``calls`` (in a worker thread, as a reader does) and then fails."""
    controller = jobs.register("job-1", "u")

    async def _read(_base_language: str) -> Any:
        await asyncio.to_thread(calls)
        raise RuntimeError("boom")

    asyncio.run(jobs.run("job-1", "u", controller, _read, URL, "Job"))


def test_the_wait_sleeps_in_slices_through_job_signal_sleep(monkeypatch, clock):
    slept: List[float] = []

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(job_signal, "sleep", _sleep)
    rows = _Rows()
    # Gemini's 15 s plus the 60 s margin: a 75 s wait.
    _run(_jobs(rows), lambda: quota_wait.current().wait(15.0))
    chunk = float(config.QUOTA_WAIT_CHUNK_SECS)
    assert chunk == 30.0
    assert slept == [chunk, chunk, 15.0]
    assert rows.waits == [75.0]


def test_a_cancel_during_the_wait_ends_the_job_cancelled_without_the_wait_message():
    rows = _Rows()
    jobs = _jobs(rows)

    def _meet_the_quota() -> None:
        signal = job_signal.current()
        assert signal is not None
        threading.Timer(0.05, signal.cancel).start()
        quota_wait.current().wait(None)  # half an hour, unless the cancel cuts it short

    _run(jobs, _meet_the_quota)
    assert rows.waits == [quota_wait.FALLBACK_SECS]
    (payload,) = rows.finalized
    assert payload["status"] == "cancelled"
    assert payload["error_message"] is None
    assert payload["error_reason"] is None
    assert jobs.active_jobs == {} and jobs.job_signals == {}


def test_an_error_after_a_wait_began_ends_the_row_without_the_wait_code(monkeypatch):
    monkeypatch.setattr(job_signal, "sleep", lambda _seconds: None)
    rows = _Rows()
    _run(_jobs(rows), lambda: quota_wait.current().wait(None))
    assert rows.waits == [quota_wait.FALLBACK_SECS]
    (payload,) = rows.finalized
    assert payload["status"] == "error"
    assert payload["error_message"] == f"{URL}: boom"
    assert payload["error_reason"] is None


def test_the_24_hour_give_up_ends_the_job_as_an_error(monkeypatch, clock):
    slept: List[float] = []

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock.now += seconds

    monkeypatch.setattr(job_signal, "sleep", _sleep)

    def _quota_never_returns() -> None:
        policy = quota_wait.current()
        while True:
            policy.wait(None)

    rows = _Rows()
    jobs = _jobs(rows)
    _run(jobs, _quota_never_returns)
    assert sum(slept) == quota_wait.GIVE_UP_SECS
    (payload,) = rows.finalized
    assert payload["status"] == "error"
    assert payload["error_message"] == (
        "Gemini's daily request quota was still used up after waiting 24 h. Try again later."
    )
    assert payload["error_reason"] is None
    assert jobs.active_jobs == {} and jobs.job_signals == {}
