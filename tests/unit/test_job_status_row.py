"""GET, pause, resume and cancel answer from the caller's ingestion_jobs row.

A pending ingest is only a row: this process has no controller for it. No live writes; every
Supabase client here is a fake.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

import pytest

os.environ.setdefault("DISABLE_AUTH", "1")
os.environ.setdefault("TEST_USER_ID", "00000000-0000-4000-8000-000000000001")

from recipeparser.core.fsm import PipelineController  # noqa: E402

OWNER = os.environ["TEST_USER_ID"]


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, fake):
        self.fake, self.ops = fake, []

    def __getattr__(self, name):
        def _op(*args, **kwargs):
            self.ops.append((name, args, kwargs))
            return self
        return _op

    def execute(self):
        self.fake.queries.append(self)
        if any(op[0] == "select" for op in self.ops):
            return _Result(self.fake.rows)
        if any(op[0] == "update" for op in self.ops):
            return _Result(self.fake.updated)
        return _Result([])


class FakeSupabase:
    def __init__(self, rows: List[Dict[str, Any]], updated: List[Dict[str, Any]] | None = None):
        self.rows = rows
        # What a guarded update returns: the rows it changed. One by default; [] means it matched none.
        self.updated = [{"id": r["id"]} for r in rows] if updated is None else updated
        self.queries: List[_Query] = []

    def table(self, _name):
        return _Query(self)

    def updates(self) -> List[_Query]:
        return [q for q in self.queries if any(op[0] == "update" for op in q.ops)]


@pytest.fixture
def api_client():
    from fastapi.testclient import TestClient

    import recipeparser.adapters.api as api

    api._active_jobs.clear()
    api._job_signals.clear()
    with TestClient(api.app) as client:
        yield api, client
    api._active_jobs.clear()
    api._job_signals.clear()


def _row(status: str, **extra: Any) -> Dict[str, Any]:
    return {"id": "job-1", "status": status, "kind": "ingest", "user_id": OWNER, **extra}


def test_get_pending_reads_the_callers_row(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row("pending")]))

    response = client.get("/jobs/job-1")

    assert response.status_code == 200
    assert response.json() == {"job_id": "job-1", "status": "pending"}


def test_get_a_job_that_is_not_the_callers_is_404(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([]))
    api._active_jobs["job-1"] = ("someone-else", PipelineController())

    assert client.get("/jobs/job-1").status_code == 404


@pytest.mark.parametrize("state", ["running", "done", "error", "cancelled"])
def test_get_returns_the_rows_status(api_client, monkeypatch, state):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row(state)]))

    assert client.get("/jobs/job-1").json()["status"] == state


def test_get_overlays_a_local_pause(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row("running")]))
    controller = PipelineController()
    controller.transition("start")
    controller.transition("pause")
    controller.transition("paused")
    api._active_jobs["job-1"] = (OWNER, controller)

    response = client.get("/jobs/job-1")

    assert response.status_code == 200
    assert response.json()["status"] == "paused"


def test_get_does_not_overlay_a_plain_running_controller(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row("running")]))
    controller = PipelineController()
    controller.transition("start")
    api._active_jobs["job-1"] = (OWNER, controller)

    assert client.get("/jobs/job-1").json()["status"] == "running"


def test_pause_of_a_pending_row_is_409(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row("pending")]))

    assert "job-1" not in api._active_jobs
    assert client.post("/jobs/job-1/pause").status_code == 409


def test_resume_of_a_row_with_no_controller_is_409(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([_row("running")]))

    assert client.post("/jobs/job-1/resume").status_code == 409


def test_pause_of_a_job_that_is_not_there_is_404(api_client, monkeypatch):
    api, client = api_client
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: FakeSupabase([]))

    assert client.post("/jobs/job-1/pause").status_code == 404
    assert client.post("/jobs/job-1/resume").status_code == 404


def test_cancel_pending_deletes_the_temp_file(api_client, monkeypatch, tmp_path):
    api, client = api_client
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    fake = FakeSupabase([_row("pending", params={"path": path.as_posix()})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)
    ran: List[Any] = []
    monkeypatch.setattr(api._ingest, "run", lambda *a, **k: ran.append(a))

    response = client.post("/jobs/job-1/cancel")

    assert response.status_code == 200
    assert response.json() == {"job_id": "job-1", "status": "cancelled"}
    assert not path.exists()
    assert ran == [], "a pending ingest is not run to cancel it"
    (update,) = fake.updates()
    assert next(op[1][0] for op in update.ops if op[0] == "update")["status"] == "cancelled"


def test_cancel_pending_ingest_writes_stage_done(api_client, monkeypatch):
    """A never-claimed row has no worker to finalize it, so the cancel's write is its last: stage DONE."""
    api, client = api_client
    fake = FakeSupabase([_row("pending")])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    assert client.post("/jobs/job-1/cancel").status_code == 200

    (update,) = fake.updates()
    payload = next(op[1][0] for op in update.ops if op[0] == "update")
    assert {k: payload[k] for k in ("status", "stage")} == {"status": "cancelled", "stage": "DONE"}
    assert "updated_at" in payload
    assert ("eq", ("status", "pending"), {}) in update.ops


def test_cancel_running_ingest_writes_no_stage(api_client, monkeypatch):
    """A running row is finalized by its worker, which owns the stage."""
    api, client = api_client
    fake = FakeSupabase([_row("running")])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    assert client.post("/jobs/job-1/cancel").status_code == 200

    (update,) = fake.updates()
    payload = next(op[1][0] for op in update.ops if op[0] == "update")
    assert "stage" not in payload


def test_cancel_running_ingest_leaves_the_file_in_place(api_client, monkeypatch, tmp_path):
    """A running job may still be reading the upload."""
    api, client = api_client
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    fake = FakeSupabase([_row("running", params={"path": path.as_posix()})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    response = client.post("/jobs/job-1/cancel")

    assert response.status_code == 200
    assert len(fake.updates()) == 1
    assert path.exists()


def test_cancel_that_matched_no_row_leaves_the_file_in_place(api_client, monkeypatch, tmp_path):
    """The guarded update lost the race (the job ended meanwhile): the file is not this cancel's to delete."""
    api, client = api_client
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    fake = FakeSupabase([_row("pending", params={"path": path.as_posix()})], updated=[])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    client.post("/jobs/job-1/cancel")

    assert path.exists()


class _ClaimedMeanwhile(FakeSupabase):
    """Read as pending, then claimed before the cancel's update: the pending-only update matches
    nothing, and the update that follows matches the now-running row."""

    def __init__(self, rows: List[Dict[str, Any]]):
        super().__init__(rows)
        self.answers: List[List[Dict[str, Any]]] = [[], [{"id": r["id"]} for r in rows]]

    def table(self, _name):
        fake = self

        class _Q(_Query):
            def execute(self):
                if any(op[0] == "update" for op in self.ops):
                    self.fake.queries.append(self)
                    return _Result(fake.answers.pop(0))
                return super().execute()

        return _Q(self)


def test_cancel_of_a_row_claimed_meanwhile_cancels_it_and_leaves_the_file(api_client, monkeypatch, tmp_path):
    api, client = api_client
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    fake = _ClaimedMeanwhile([_row("pending", params={"path": path.as_posix()})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    response = client.post("/jobs/job-1/cancel")

    assert response.status_code == 200
    first, second = fake.updates()
    assert ("eq", ("status", "pending"), {}) in first.ops
    assert ("in_", ("status", ["pending", "running"]), {}) in second.ops
    assert path.exists(), "the running job may still be reading it"


def test_cancel_pending_with_a_missing_file_still_cancels(api_client, monkeypatch, tmp_path):
    api, client = api_client
    gone = tmp_path / "already-gone.pdf"
    fake = FakeSupabase([_row("pending", params={"path": gone.as_posix()})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    response = client.post("/jobs/job-1/cancel")

    assert response.status_code == 200
    assert len(fake.updates()) == 1


def test_cancel_pending_without_a_path_deletes_nothing(api_client, monkeypatch):
    api, client = api_client
    fake = FakeSupabase([_row("pending", params={"url": "https://example.com/r"})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    assert client.post("/jobs/job-1/cancel").status_code == 200


def test_cancel_a_finished_job_leaves_its_file_alone(api_client, monkeypatch, tmp_path):
    api, client = api_client
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    fake = FakeSupabase([_row("done", params={"path": path.as_posix()})])
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: fake)

    assert client.post("/jobs/job-1/cancel").status_code == 409
    assert path.exists()
