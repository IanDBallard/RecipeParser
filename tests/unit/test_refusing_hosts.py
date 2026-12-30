"""The refusal record, its use by the import job, and source_url on POST /jobs. Fake client only."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any, List, Optional, Tuple
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import recipeparser.adapters.api as api
from recipeparser.adapters import ingest_jobs, page_fetch, refusing_hosts
from recipeparser.core.fsm import PipelineController
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_loss import LostPicture
from recipeparser.exceptions import JobCancelledError, SiteRefusedError
from recipeparser.io.readers.url import PageMeta
from tests.queued_ingest import QueuedIngests

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")

_QUEUED = QueuedIngests()

NOW = datetime(2026, 11, 14, tzinfo=timezone.utc)


class FakeTable:
    def __init__(self, rows: List[dict]):
        self.rows, self.calls = rows, []
        self._cutoff = None
        self._hosts = None

    def upsert(self, row):
        self.calls.append(("upsert", row))
        return self

    def delete(self):
        self.calls.append(("delete",))
        return self

    def eq(self, col, val):
        self.calls.append(("eq", col, val))
        return self

    def select(self, _cols):
        return self

    def in_(self, _col, hosts):
        self._hosts = hosts
        return self

    def gte(self, _col, cutoff):
        self._cutoff = cutoff
        return self

    def execute(self):
        out = MagicMock()
        out.data = [
            r
            for r in self.rows
            if (self._hosts is None or r["host"] in self._hosts) and r["last_refused_at"] >= self._cutoff
        ]
        return out


class FakeSb:
    def __init__(self, rows=()):
        self.t = FakeTable(list(rows))

    def table(self, name):
        assert name == "refusing_hosts"
        return self.t


def test_blocked_hosts_window():
    sb = FakeSb([
        {"host": "a.com", "last_refused_at": (NOW - timedelta(days=29)).isoformat()},
        {"host": "b.com", "last_refused_at": (NOW - timedelta(days=31)).isoformat()},
    ])
    assert refusing_hosts.blocked_hosts(sb, ["https://www.a.com/x", "b.com"], NOW) == {"a.com"}


def test_blocked_now_lists_hosts_within_blocked_days():
    sb = FakeSb([
        {"host": "a.com", "last_refused_at": (NOW - timedelta(days=29)).isoformat()},
        {"host": "b.com", "last_refused_at": (NOW - timedelta(days=31)).isoformat()},
    ])
    assert refusing_hosts.blocked_now(sb, NOW) == {"a.com"}


def test_record_and_clear_normalise_the_host():
    sb = FakeSb()
    refusing_hosts.record_refusal(sb, "WWW.NYTimes.com")
    refusing_hosts.clear_refusal(sb, "https://www.food52.com/x")
    assert sb.t.calls[0][1]["host"] == "nytimes.com"
    assert ("eq", "host", "food52.com") in sb.t.calls


def test_an_empty_host_is_not_recorded(monkeypatch):
    sb = FakeSb()
    refusing_hosts.record_refusal(sb, "")
    refusing_hosts.record_refusal(sb, "  ")
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: sb)
    api._ingest.note_refusal("", True)
    assert sb.t.calls == []


def test_record_refusal_swallows_errors():
    sb = MagicMock()
    sb.table.side_effect = RuntimeError("db down")
    refusing_hosts.record_refusal(sb, "nytimes.com")
    refusing_hosts.clear_refusal(sb, "nytimes.com")


def _run(
    monkeypatch, read, url_host, recipes: int = 1, payloads: Optional[List[dict]] = None,
    pictures_lost: Optional[List[LostPicture]] = None, note_refusal=None,
    then_raise: Optional[BaseException] = None,
) -> List[Tuple[str, bool]]:
    notes: List[Tuple[str, bool]] = []
    kept: List[dict] = payloads if payloads is not None else []
    monkeypatch.setattr(
        api._ingest, "note_refusal", note_refusal or (lambda host, refused: notes.append((host, refused))),
    )
    monkeypatch.setattr(api._job_rows, "finalize", lambda jid, payload: kept.append(payload))
    monkeypatch.setattr(api._job_rows, "update_total_chunks", lambda *a, **k: None)
    monkeypatch.setattr(api._job_rows, "progress_writer", lambda jid: (lambda pct: None))
    monkeypatch.setattr(ingest_jobs, "create_restore_categories", lambda *a, **k: {})
    monkeypatch.setattr(api._ai_gate, "allowance", lambda uid: None)
    monkeypatch.setattr(api.usage, "attributed", lambda *a, **k: nullcontext())
    monkeypatch.setattr(api._ai_gate, "consume_recipe", lambda uid: True)
    monkeypatch.setattr(ingest_jobs, "write_recipe_to_supabase", lambda *a, **k: "rid")

    def _pipeline_run(chunks, on_result, **_kwargs):
        for _ in range(recipes):
            on_result(MagicMock(title="Soup", source_key=None))
        if then_raise is not None:
            raise then_raise

    with patch.object(ingest_jobs, "RecipePipeline") as pipeline, \
            patch.object(ingest_jobs, "SupabaseCategorySource") as cat, \
            patch.object(ingest_jobs, "SupabaseImageStore"):
        pipeline.return_value.run.side_effect = _pipeline_run
        cat.return_value.load_category_ids.return_value = {}
        asyncio.run(api._ingest.run(
            "j", "u", PipelineController(), read, None, "Job", url_host=url_host, pictures_lost=pictures_lost,
        ))
    return notes


def _spy_on_picture_lost(monkeypatch) -> List[LostPicture]:
    reported: List[LostPicture] = []
    monkeypatch.setattr(ingest_jobs.JobSink, "on_picture_lost", lambda self, loss: reported.append(loss))
    return reported


_READ_LOSS = LostPicture(None, "not_stored", "the picture could not be stored: down")


def test_a_url_read_loss_reaches_the_sink_once_even_when_the_success_finalize_is_followed_by_an_error(monkeypatch):
    """F-1081 G4: note_refusal raising after the success finalize sends the job down the error
    path, whose finalize must not carry the read's loss a second time."""
    reported = _spy_on_picture_lost(monkeypatch)
    payloads: List[dict] = []

    def _boom(host, refused):
        raise RuntimeError("refusal record down")

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads,
         pictures_lost=[_READ_LOSS], note_refusal=_boom)
    assert [p["status"] for p in payloads] == ["done", "error"]
    assert reported == [_READ_LOSS]


def test_a_url_read_loss_is_not_reported_when_no_recipe_was_written(monkeypatch):
    reported = _spy_on_picture_lost(monkeypatch)

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=0, pictures_lost=[_READ_LOSS])
    assert reported == []


def test_the_completion_log_counts_a_url_read_loss(monkeypatch, caplog):
    """F-1081: the log line is written after the hand-over, so a lost page picture is counted."""
    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    with caplog.at_level("INFO", logger=ingest_jobs.logger.name):
        _run(monkeypatch, read, "food52.com", recipes=1, pictures_lost=[_READ_LOSS])
    assert any("completed" in r.getMessage() and "1 picture(s) lost" in r.getMessage() for r in caplog.records)


def test_a_cancel_after_a_write_hands_the_url_loss_over_once_and_cancels_with_it(monkeypatch):
    reported = _spy_on_picture_lost(monkeypatch)
    payloads: List[dict] = []

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads,
         pictures_lost=[_READ_LOSS], then_raise=JobCancelledError("stop"))
    assert reported == [_READ_LOSS]
    assert [p["status"] for p in payloads] == ["cancelled"]


def test_a_cancelled_payload_carries_pictures_lost(monkeypatch):
    payloads: List[dict] = []

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads,
         pictures_lost=[_READ_LOSS], then_raise=JobCancelledError("stop"))
    assert payloads[0]["pictures_lost"] == {"count": 1, "items": [{"label": None, "code": "not_stored"}]}


def test_an_error_after_a_write_hands_the_url_loss_over_once_and_the_payload_carries_it(monkeypatch):
    reported = _spy_on_picture_lost(monkeypatch)
    payloads: List[dict] = []

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads,
         pictures_lost=[_READ_LOSS], then_raise=RuntimeError("pipeline broke"))
    assert reported == [_READ_LOSS]
    assert [p["status"] for p in payloads] == ["error"]


def test_an_error_payload_carries_pictures_lost(monkeypatch):
    payloads: List[dict] = []

    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads,
         pictures_lost=[_READ_LOSS], then_raise=RuntimeError("pipeline broke"))
    assert payloads[0]["pictures_lost"] == {"count": 1, "items": [{"label": None, "code": "not_stored"}]}


def test_a_raising_on_picture_lost_cannot_report_the_same_loss_twice():
    sink = MagicMock(recipe_count=1)
    sink.on_picture_lost.side_effect = RuntimeError("sink down")
    losses = [_READ_LOSS, _READ_LOSS]
    with pytest.raises(RuntimeError):
        ingest_jobs.hand_over_url_losses(sink, losses)
    assert losses == []
    ingest_jobs.hand_over_url_losses(sink, losses)
    assert sink.on_picture_lost.call_count == 1


def test_hand_over_url_losses_reports_only_after_a_write_and_empties_the_list_either_way():
    sink = MagicMock(recipe_count=0)
    losses = [_READ_LOSS]
    ingest_jobs.hand_over_url_losses(sink, losses)
    sink.on_picture_lost.assert_not_called()
    assert losses == []

    sink = MagicMock(recipe_count=1)
    losses = [_READ_LOSS]
    ingest_jobs.hand_over_url_losses(sink, losses)
    ingest_jobs.hand_over_url_losses(sink, losses)
    sink.on_picture_lost.assert_called_once_with(_READ_LOSS)
    assert losses == []


def test_refusal_recorded_on_site_refused(monkeypatch):
    async def read(_base_language):
        raise SiteRefusedError("refused", host="nytimes.com")

    assert _run(monkeypatch, read, "nytimes.com") == [("nytimes.com", True)]


def test_refusal_cleared_on_url_success(monkeypatch):
    async def read(_base_language):
        return MagicMock(), []

    assert _run(monkeypatch, read, "food52.com") == [("food52.com", False)]


def _chunk(text: str) -> Chunk:
    return Chunk(text=text, input_type=InputType.URL, source_url="https://food52.com/x")


def test_a_recipe_clears_the_address_given_and_its_own_source(monkeypatch):
    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    assert _run(monkeypatch, read, "instagram.com") == [("instagram.com", False), ("food52.com", False)]


def test_a_share_google_link_is_read_and_credited_as_the_page_it_points_to(monkeypatch):
    page = "https://food52.com/stew"
    read_urls: List[str] = []

    def fetched(url: str) -> List[Chunk]:
        read_urls.append(url)
        return [_chunk("Stew. " * 200)]

    async def meta(url: str, *, base_language: str) -> PageMeta:
        read_urls.append(url)
        return PageMeta(None, None)

    monkeypatch.setattr(api._ingest, "_model_client", lambda: MagicMock())
    monkeypatch.setattr(page_fetch, "UrlReader", lambda _base_language: MagicMock(read=fetched))
    monkeypatch.setattr(page_fetch, "fetch_page_meta", meta)
    monkeypatch.setattr(ingest_jobs, "resolve_share_link", lambda url, *, base_language: page)
    _client, [chunk] = asyncio.run(api._ingest.build_read({"url": "https://share.google/abc"}, [])("de"))
    assert read_urls == [page, page]
    assert chunk.source_url == page
    assert chunk.citation.title == "food52.com"


def test_a_url_job_that_found_nothing_does_not_clear(monkeypatch):
    """Cayenne F-914: a page with no recipe in it says nothing about the host serving us."""
    async def read(_base_language):
        return MagicMock(), [_chunk("A page about kitchens. " * 60)]

    payloads: List[dict] = []
    assert _run(monkeypatch, read, "food52.com", recipes=0, payloads=payloads) == []
    assert payloads[-1]["status"] == "done"


def test_a_url_job_whose_page_came_back_short_is_an_error(monkeypatch):
    """Cayenne F-914: umamigirl.com's 376 characters were reported as a page with no recipe."""
    async def read(_base_language):
        return MagicMock(), [_chunk("One moment, please.")]

    payloads: List[dict] = []
    assert _run(monkeypatch, read, "food52.com", recipes=0, payloads=payloads) == []
    assert payloads[-1]["status"] == "error"
    assert "came back almost empty" in payloads[-1]["error_message"]
    assert "paste its text" in payloads[-1]["error_message"]


def test_a_short_page_that_gave_a_recipe_is_not_an_error(monkeypatch):
    async def read(_base_language):
        return MagicMock(), [_chunk("Toast: bread, butter. Toast it.")]

    payloads: List[dict] = []
    assert _run(monkeypatch, read, "food52.com", recipes=1, payloads=payloads) == [("food52.com", False)]
    assert payloads[-1]["status"] == "done"


def test_a_short_pasted_text_without_a_recipe_is_not_an_error(monkeypatch):
    async def read(_base_language):
        return MagicMock(), [_chunk("hello")]

    payloads: List[dict] = []
    assert _run(monkeypatch, read, None, recipes=0, payloads=payloads) == []
    assert payloads[-1]["status"] == "done"


def test_text_job_with_source_url_does_not_clear(monkeypatch):
    async def read(_base_language):
        return MagicMock(), [_chunk("Soup " * 200)]

    assert _run(monkeypatch, read, None) == []


def test_note_refusal_skips_without_a_client(monkeypatch):
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: None)
    api._ingest.note_refusal("x.com", True)  # no client, no write, no raise


def test_note_refusal_writes_through_the_fake(monkeypatch):
    sb = FakeSb()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: sb)
    api._ingest.note_refusal("x.com", True)
    api._ingest.note_refusal("y.com", False)
    assert sb.t.calls[0][0] == "upsert" and ("eq", "host", "y.com") in sb.t.calls


@pytest.fixture
def client(monkeypatch):
    api.app.dependency_overrides[api.verify_supabase_jwt] = lambda: {"sub": "u1"}
    api.app.dependency_overrides[api._require_ai_import] = lambda: None
    api._idempotency.reset()
    _QUEUED.rows.clear()
    monkeypatch.setattr(api._job_rows, "create", _QUEUED.create)
    yield TestClient(api.app, raise_server_exceptions=False)
    api.app.dependency_overrides.clear()
    api._active_jobs.clear()
    api._job_signals.clear()


def test_jobs_source_url_sets_chunk(client, monkeypatch):
    captured: List[Any] = []

    async def fake_run(job_id, user_id, controller, read, *a, **k):
        captured.append((await read("en"), k))

    fetched = MagicMock(side_effect=AssertionError("must not fetch"))
    monkeypatch.setattr(page_fetch, "UrlReader", lambda _base_language: MagicMock(read=fetched))
    monkeypatch.setattr(page_fetch, "fetch_page_meta", fetched)
    monkeypatch.setattr(api, "_get_client", lambda: MagicMock())
    monkeypatch.setattr(api._ingest, "run", fake_run)

    resp = client.post("/jobs", json={"text": "Boil.", "source_url": "https://cooking.nytimes.com/r/1"})
    assert resp.status_code == 202
    _QUEUED.run(resp.json()["job_id"])
    (_client, chunks), kwargs = captured[0]
    assert chunks[0].source_url == "https://cooking.nytimes.com/r/1"
    assert chunks[0].citation is not None and chunks[0].citation.key == "cooking.nytimes.com"
    assert kwargs.get("url_host") is None
    fetched.assert_not_called()


@pytest.mark.parametrize("body", [
    {"text": "x", "source_url": "http://a.com/r"},
    {"source_url": "https://a.com/r"},
    {"url": "https://a.com/r", "source_url": "https://a.com/r"},
    {"text": "x", "source_url": "https://a.com/" + "a" * 2000},
])
def test_jobs_source_url_rejected(client, body):
    assert client.post("/jobs", json=body).status_code == 400
