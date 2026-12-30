"""An import job reads its owner's base language once, and fetches and parses under it (foreign-language recipes D3)."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List
from unittest.mock import MagicMock, create_autospec

import httpx
import pytest

from recipeparser.adapters import ingest_jobs, page_fetch
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.page_fetch import NotDownloaded
from recipeparser.core.models import Chunk, InputType
from recipeparser.exceptions import JobCancelledError
from recipeparser.io.readers.url import PageMeta

PAGE = "https://example.de/brot"
LANGUAGE_UNREAD = "Your language setting could not be read. Try again later."


class _Profiles:
    """A service client that answers only the ``profiles`` read, and counts it."""

    def __init__(self, answer: Any) -> None:
        self.answer, self.reads = answer, []

    def table(self, name: str) -> Any:
        assert name == "profiles"
        query = MagicMock()

        def _eq(column: str, value: str) -> Any:
            self.reads.append((column, value))
            return query

        query.select.return_value = query
        query.eq.side_effect = _eq
        query.limit.return_value = query
        if isinstance(self.answer, Exception):
            query.execute.side_effect = self.answer
        else:
            query.execute.return_value.data = self.answer
        return query


class _Rows:
    def __init__(self) -> None:
        self.finalized: List[Dict[str, Any]] = []

    def stage_callback(self, _job_id: str) -> Any:
        return lambda *_a: None

    def progress_writer(self, _job_id: str) -> Any:
        return lambda *_a: None

    def update_total_chunks(self, *_a: Any) -> None:
        pass

    def finalize(self, _job_id: str, payload: Dict[str, Any]) -> None:
        self.finalized.append(payload)


@pytest.fixture
def pipeline(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The pipeline and everything round it that would need a database, replaced; its ``run`` calls are kept."""
    monkeypatch.setattr(ingest_jobs, "create_restore_categories", lambda _user, _chunks: {})
    monkeypatch.setattr(ingest_jobs, "SupabaseCategorySource", MagicMock())
    monkeypatch.setattr(ingest_jobs, "SupabaseImageStore", MagicMock())
    made = create_autospec(ingest_jobs.RecipePipeline)
    monkeypatch.setattr(ingest_jobs, "RecipePipeline", made)
    return made


def _jobs(sb: Any, rows: _Rows) -> IngestJobs:
    gate = MagicMock()
    gate.allowance.return_value = None
    return IngestJobs(
        service_client=lambda: sb, ai_gate=lambda: gate, job_rows=rows,  # type: ignore[arg-type]
        picture_source=lambda: None, food_check_for=lambda _client: MagicMock(), model_client=MagicMock,
    )


def _run(jobs: IngestJobs, params: Dict[str, Any]) -> None:
    asyncio.run(jobs.run_claimed({"id": "job-1", "user_id": "cook-1", "params": params}))


def test_an_import_hands_the_pipeline_the_judge_client_and_the_sink_the_role_rows(
    monkeypatch: pytest.MonkeyPatch, pipeline: MagicMock,
) -> None:
    decisions, role_ids = object(), {"role.dish": "d", "role.component": "c"}
    ingest_jobs.SupabaseCategorySource.return_value.load_role_ids.return_value = role_ids
    sink = create_autospec(ingest_jobs.JobSink)
    for count in ("recipe_count", "skipped_count", "refused_link_count", "pictures_lost_count"):
        setattr(sink.return_value, count, 0)
    sink.return_value.imported_ids = []
    sink.return_value.finalize_payload.return_value = {}
    monkeypatch.setattr(ingest_jobs, "JobSink", sink)
    jobs = _jobs(_Profiles([{"base_language": "en"}]), _Rows())
    jobs._decisions_client = lambda: decisions
    _run(jobs, {"text": "Flour. " * 200})
    assert pipeline.call_args.kwargs["decisions_client"] is decisions
    assert sink.call_args.kwargs["role_ids"] == role_ids


@pytest.mark.parametrize("key,built", [("", False), ("k", True)], ids=["no key", "key"])
def test_the_api_builds_a_judge_client_only_with_a_google_key(
    monkeypatch: pytest.MonkeyPatch, key: str, built: bool,
) -> None:
    from recipeparser.adapters import api
    from recipeparser.decisions import DecisionsClient

    monkeypatch.setenv("GOOGLE_API_KEY", key)
    assert isinstance(api._ingest._decisions_client(), DecisionsClient) is built


def test_a_url_import_fetches_and_parses_in_its_owners_base_language(
    monkeypatch: pytest.MonkeyPatch, pipeline: MagicMock,
) -> None:
    page = Chunk(text="Mehl. " * 200, input_type=InputType.URL, source_url=PAGE)
    # Autospec: a stand-in refuses a call the real one would refuse.
    reader = create_autospec(page_fetch.UrlReader)
    reader.return_value.read.return_value = [page]
    follow = create_autospec(ingest_jobs.resolve_share_link, return_value=PAGE)
    meta = create_autospec(
        page_fetch.fetch_page_meta, return_value=PageMeta("https://example.de/brot.jpg", None)
    )
    upload = create_autospec(
        ingest_jobs.upload_image_to_storage, return_value=NotDownloaded("is not a picture", "not_a_picture")
    )
    monkeypatch.setattr(page_fetch, "UrlReader", reader)
    monkeypatch.setattr(ingest_jobs, "resolve_share_link", follow)
    monkeypatch.setattr(page_fetch, "fetch_page_meta", meta)
    monkeypatch.setattr(ingest_jobs, "upload_image_to_storage", upload)
    sb, rows = _Profiles([{"base_language": "de"}]), _Rows()
    _run(_jobs(sb, rows), {"url": PAGE})
    reader.assert_called_once_with("de")
    assert [m.call_args.kwargs["base_language"] for m in (follow, meta, upload)] == ["de", "de", "de"]
    assert pipeline.return_value.run.call_args.kwargs["base_language"] == "de"
    assert sb.reads == [("id", "cook-1")]  # once in the whole job


@pytest.mark.parametrize("answer", [[], httpx.ConnectError("down")], ids=["empty", "failed"])
def test_an_import_whose_owners_language_cannot_be_read_fails_and_leaves_no_upload(
    tmp_path: Any, pipeline: MagicMock, answer: Any,
) -> None:
    upload = tmp_path / "buch.pdf"
    upload.write_bytes(b"%PDF")
    rows = _Rows()
    jobs = _jobs(_Profiles(answer), rows)
    _run(jobs, {"path": upload.as_posix(), "filename": "buch.pdf", "reader": "pdf"})
    (payload,) = rows.finalized
    assert (payload["status"], payload["error_message"]) == ("error", LANGUAGE_UNREAD)
    pipeline.return_value.run.assert_not_called()
    assert not upload.exists()
    assert jobs.active_jobs == {} and jobs.job_signals == {}


@pytest.mark.parametrize("ending,status", [
    (None, "done"), (JobCancelledError("stop"), "cancelled"), (RuntimeError("boom"), "error"),
], ids=["done", "cancelled", "error"])
def test_the_variation_finder_is_given_what_was_written_once_the_row_is_finished(
    monkeypatch: pytest.MonkeyPatch, pipeline: MagicMock, ending: Any, status: str,
) -> None:
    monkeypatch.setattr(ingest_jobs, "write_recipe_to_supabase", lambda recipe, *_a, **_k: f"id-{recipe.title}")

    def _write_two_then_end(_chunks: Any, *, on_result: Any, **_kw: Any) -> None:
        for title in ("a", "b"):
            on_result(MagicMock(title=title, source_key=None, roles=None, list_paths=None))
        if ending is not None:
            raise ending

    pipeline.return_value.run.side_effect = _write_two_then_end
    rows, asked = _Rows(), []
    finder = MagicMock()
    finder.run.side_effect = lambda *args: asked.append((args, [p["status"] for p in rows.finalized]))
    jobs = _jobs(_Profiles([{"base_language": "en"}]), rows)
    jobs._variation_finder = lambda: finder
    _run(jobs, {"text": "Flour. " * 200})
    assert asked == [(("cook-1", "job-1", ["id-a", "id-b"]), [status])]


def test_an_import_that_fails_before_its_first_recipe_asks_no_finder(pipeline: MagicMock) -> None:
    finder = MagicMock()
    jobs = _jobs(_Profiles(httpx.ConnectError("down")), _Rows())
    jobs._variation_finder = lambda: finder
    _run(jobs, {"text": "Flour. " * 200})
    finder.run.assert_not_called()
