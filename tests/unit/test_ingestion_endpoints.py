"""Both endpoints must hand the pipeline a sink (spec 4.3, 4.4). No live writes."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import recipeparser.adapters.api as api
from recipeparser.adapters import ingest_api, ingest_jobs

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")


def test_finalize_takes_a_payload(monkeypatch):
    """The sink builds the row; finalize only sends it."""
    sent = {}

    class _Table:
        def update(self, payload):
            sent.update(payload)
            return self

        def eq(self, *_a):
            return self

        def in_(self, *_a):
            return self

        def execute(self):
            return None

    client = MagicMock()
    client.table.return_value = _Table()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: client)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)

    api._job_rows.finalize("job-1", {"status": "done", "recipe_count": 3, "skipped_count": 0})

    assert sent["status"] == "done"
    assert sent["recipe_count"] == 3


def test_the_pipeline_is_not_given_a_batch_writer():
    """Regression: a batch `writer.write(results)` call after the run is what
    made nothing get written until the whole job finished.

    This used to also grep the source for "on_result=" / "on_skip=" /
    "on_progress=" as a stand-in for proving those callbacks are live, but a
    source-text grep is true even for `on_result=None` — exactly the
    regression it claimed to guard. `tests/test_api.py`'s
    `_assert_pipeline_run_wired_to_a_live_sink` (which reaches for
    `on_result.__self__`) and `test_the_patched_write_receives_the_recipe_end_to_end`
    (which proves a real recipe reaches the patched write) carry that coverage
    instead. The absence check below is kept — a source grep is a reasonable
    way to check for the absence of something.
    """
    import inspect

    # Both endpoints are defined inside ingest_api.build_router.
    source = inspect.getsource(ingest_api.build_router)
    assert "writer.write(results)" not in source


def test_a_broken_progress_writer_does_not_kill_the_job(monkeypatch):
    """RecipePipeline.run's on_progress re-raises, so a missed percentage must
    stay a lagging bar, not a dead import — building the Supabase client
    (which can itself raise) has to happen inside the try, not before it.
    """
    def _boom():
        raise RuntimeError("supabase client construction failed")

    monkeypatch.setattr(api, "_get_supabase_service_client", _boom)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)

    write_progress = api._job_rows.progress_writer("job-1")
    write_progress(42)  # must not raise


def test_progress_skips_a_finished_row(monkeypatch):
    """A late percentage must never land on a row that has already finished."""
    calls = []

    class _Table:
        def update(self, payload):
            calls.append(("update", payload))
            return self

        def eq(self, *a):
            calls.append(("eq", a))
            return self

        def in_(self, *a):
            calls.append(("in_", a))
            return self

        def execute(self):
            return None

    client = MagicMock()
    client.table.return_value = _Table()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: client)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)

    api._job_rows.progress_writer("job-1")(42)

    assert ("in_", ("status", ["pending", "running"])) in calls


def test_total_chunks_is_written_to_the_job_row(monkeypatch):
    """The row is inserted before the source is read, so the count arrives as
    an UPDATE once the reader has returned."""
    sent = {}
    matched = {}

    class _Table:
        def update(self, payload):
            sent.update(payload)
            return self

        def eq(self, column, value):
            matched[column] = value
            return self

        def execute(self):
            return None

    client = MagicMock()
    client.table.return_value = _Table()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: client)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)

    api._job_rows.update_total_chunks("job-1", 827)

    assert sent["total_chunks"] == 827
    assert matched["id"] == "job-1"


def test_a_failed_total_chunks_write_does_not_raise(monkeypatch):
    """Third deliberate exception to fail-loud: a missing denominator is a
    notice that omits "of 827", not a job whose state is unknowable. Building
    the client is inside the try because create_client can itself raise -- and
    because a deploy that ran before Cayenne migration 011 must cost one number,
    not the import.
    """
    def _boom():
        raise RuntimeError("supabase client construction failed")

    monkeypatch.setattr(api, "_get_supabase_service_client", _boom)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)

    api._job_rows.update_total_chunks("job-1", 5)  # must not raise


def test_total_chunks_is_not_written_during_a_test_run(monkeypatch):
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: True)
    called = []
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: called.append(1))

    api._job_rows.update_total_chunks("job-1", 5)

    assert called == []


def _capturing_client(sent: dict):
    class _Table:
        def update(self, payload):
            sent.update(payload)
            return self

        def eq(self, *_a):
            return self

        def in_(self, *_a):
            return self

        def execute(self):
            return None

    client = MagicMock()
    client.table.return_value = _Table()
    return client


def test_total_chunks_update_carries_the_source_hint_when_known(monkeypatch):
    sent = {}
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: _capturing_client(sent))
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    api._job_rows.update_total_chunks("job-1", 12, source_hint="the best of jane grigson")
    assert sent["total_chunks"] == 12
    assert sent["source_hint"] == "the best of jane grigson"


def test_total_chunks_update_leaves_the_hint_alone_when_unknown(monkeypatch):
    sent = {}
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: _capturing_client(sent))
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    api._job_rows.update_total_chunks("job-1", 1)
    assert sent["total_chunks"] == 1
    assert "source_hint" not in sent


def test_source_key_of_answers_the_one_key_a_batch_carries():
    """A book's chunks all carry the book; an uncited chunk (a photo pulled out
    of the same archive) does not add a second key. But a book key is not
    itself written before extraction (ruling amended again) — only a web
    citation's key is (see the next test)."""
    from recipeparser.core.citation import book_citation
    from recipeparser.core.models import Chunk, InputType

    book = book_citation("Italian Food", "Elizabeth David")
    chunks = [
        Chunk(text="a", input_type=InputType.EPUB, citation=book),
        Chunk(text="b", input_type=InputType.EPUB, citation=book),
        Chunk(text="d", input_type=InputType.IMAGE),
    ]
    assert ingest_jobs.source_key_of(chunks) is None          # a book key waits for finalize
    assert ingest_jobs.source_key_of([Chunk(text="d", input_type=InputType.IMAGE)]) is None
    assert ingest_jobs.source_key_of([]) is None


def test_source_key_of_is_none_for_a_batch_with_two_sources():
    from recipeparser.core.citation import book_citation, web_citation
    from recipeparser.core.models import Chunk, InputType

    chunks = [
        Chunk(text="a", input_type=InputType.EPUB, citation=book_citation("Italian Food", "Elizabeth David")),
        Chunk(text="c", input_type=InputType.URL, citation=web_citation("https://x.test/r")),
    ]
    assert ingest_jobs.source_key_of(chunks) is None


def test_source_key_of_answers_a_web_citations_key():
    """The one case the read-time hint is written for: a single web citation."""
    from recipeparser.core.citation import web_citation
    from recipeparser.core.models import Chunk, InputType

    chunks = [
        Chunk(text="a", input_type=InputType.URL, citation=web_citation("https://cooking.nytimes.com/r")),
    ]
    assert ingest_jobs.source_key_of(chunks) == "cooking.nytimes.com"


def test_source_key_of_is_none_for_two_different_hosts():
    from recipeparser.core.citation import web_citation
    from recipeparser.core.models import Chunk, InputType

    chunks = [
        Chunk(text="a", input_type=InputType.URL, citation=web_citation("https://cooking.nytimes.com/r")),
        Chunk(text="b", input_type=InputType.URL, citation=web_citation("https://seriouseats.com/r")),
    ]
    assert ingest_jobs.source_key_of(chunks) is None


def _drive_job(monkeypatch, allowance):
    """Run api._ingest.run once with the pipeline patched; return (sink, controller, finalized)."""
    import asyncio
    from contextlib import nullcontext
    from unittest.mock import AsyncMock, patch

    from recipeparser.core.fsm import PipelineController

    finalized = []
    monkeypatch.setattr(api._ai_gate, "allowance", allowance)
    monkeypatch.setattr(api._job_rows, "finalize", lambda jid, payload: finalized.append(payload))
    monkeypatch.setattr(api._job_rows, "update_total_chunks", lambda *a, **k: None)
    monkeypatch.setattr(api._job_rows, "progress_writer", lambda jid: (lambda pct: None))
    monkeypatch.setattr(api.usage, "attributed", lambda *a, **k: nullcontext())
    controller = PipelineController()
    with patch.object(ingest_jobs, "RecipePipeline") as pipeline_cls, \
         patch.object(ingest_jobs, "SupabaseCategorySource") as cat_src, \
         patch.object(ingest_jobs, "SupabaseImageStore"):
        cat_src.return_value.load_category_ids.return_value = {}

        async def _read(_base_language):
            return MagicMock(), []

        asyncio.run(api._ingest.run("job-1", "user-1", controller, _read, None, "Job"))
    sink = pipeline_cls.return_value.run.call_args.kwargs["on_result"].__self__
    return sink, controller, finalized


def test_the_sink_is_wired_to_the_ai_gate_and_the_controller(monkeypatch):
    from recipeparser.adapters.ai_gate import Allowance

    sink, controller, finalized = _drive_job(monkeypatch, lambda uid: Allowance(5, False, 3))
    assert sink._consume == api._ai_gate.consume_recipe
    assert sink._on_cap == controller.request_cancel
    assert sink.cap == 5
    assert finalized[0]["status"] == "done"


def test_a_failing_allowance_read_leaves_the_cap_unknown_and_the_job_running(monkeypatch):
    def _boom(uid):
        raise RuntimeError("db down")

    sink, _controller, finalized = _drive_job(monkeypatch, _boom)
    assert sink.cap is None
    assert finalized[0]["status"] == "done"


def _drive_failing_category_job(monkeypatch, name):
    import asyncio
    from contextlib import nullcontext
    from unittest.mock import patch

    from recipeparser.core.fsm import PipelineController
    from recipeparser.exceptions import CategoryLoadError

    finalized = []
    monkeypatch.setattr(api._job_rows, "finalize", lambda jid, payload: finalized.append(payload))
    monkeypatch.setattr(api.usage, "attributed", lambda *a, **k: nullcontext())
    with patch.object(ingest_jobs, "RecipePipeline") as pipeline_cls, \
         patch.object(ingest_jobs, "SupabaseCategorySource") as cat_src, \
         patch.object(ingest_jobs, "SupabaseImageStore"):
        cat_src.return_value.load_category_ids.side_effect = CategoryLoadError(
            "Your categories could not be loaded, so nothing was imported. Try again in a moment."
        )

        async def _read(_base_language):
            return MagicMock(), []

        asyncio.run(api._ingest.run("job-1", "user-1", PipelineController(), _read, name, "Job"))
    return pipeline_cls, finalized


def test_categories_that_cannot_load_end_the_job_as_an_error(monkeypatch):
    """Never an untagged import that finishes as a success (architecture review 2026-11-25)."""
    pipeline_cls, finalized = _drive_failing_category_job(monkeypatch, "Ottolenghi.epub")
    pipeline_cls.return_value.run.assert_not_called()
    assert len(finalized) == 1
    assert finalized[0]["status"] == "error"
    # The sentence stands on its own: it is about the cook's categories, not their file.
    assert finalized[0]["error_message"] == (
        "Your categories could not be loaded, so nothing was imported. Try again in a moment."
    )


class _FlakyTable:
    """An ingestion_jobs table whose update fails the first ``failures`` times."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.attempts = 0
        self.sent: list = []

    def update(self, payload):
        self._payload = payload
        return self

    def eq(self, *_a):
        return self

    def in_(self, *_a):
        return self

    def execute(self):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise RuntimeError("supabase unreachable")
        self.sent.append(self._payload)


def _finalize_against(monkeypatch, table):
    client = MagicMock()
    client.table.return_value = table
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: client)
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    api._job_rows.finalize("job-1", {"status": "done", "recipe_count": 3, "skipped_count": 0})


def test_a_failed_finalize_is_tried_once_more(monkeypatch):
    table = _FlakyTable(failures=1)
    _finalize_against(monkeypatch, table)
    assert table.attempts == 2
    assert table.sent[0]["status"] == "done"


def test_a_finalize_that_fails_twice_is_logged_as_an_error_and_left_to_the_reaper(monkeypatch, caplog):
    import logging

    table = _FlakyTable(failures=5)
    with caplog.at_level(logging.ERROR, logger=api.logger.name):
        _finalize_against(monkeypatch, table)  # must not raise: the liveness reaper ends the row
    assert table.attempts == 2
    assert table.sent == []
    assert any(r.levelno == logging.ERROR and "job-1" in r.getMessage() for r in caplog.records)
