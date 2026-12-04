import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("DISABLE_AUTH", "1")

import recipeparser.adapters.api as api


class _InsertQuery:
    def __init__(self, store):
        self.store = store
        self.payload = None

    def insert(self, payload):
        self.payload = payload
        return self

    def execute(self):
        self.store.appended = self.payload
        return type("R", (), {"data": [self.payload]})()


class _InsertSb:
    def __init__(self):
        self.appended = None

    def table(self, name):
        assert name == "ingestion_jobs"
        return _InsertQuery(self)


@pytest.fixture
def client(monkeypatch):
    api._active_jobs.clear()
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    monkeypatch.setattr(api._ai_gate, "check", lambda *_args, **_kwargs: None)
    with TestClient(api.app) as test_client:
        yield test_client
    api._active_jobs.clear()


def test_url_submit_inserts_pending_params_and_does_not_register(client, monkeypatch):
    sb = _InsertSb()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: sb)
    response = client.post("/jobs", json={"url": "https://example.com/r"})
    assert response.status_code == 202
    assert sb.appended["status"] == "pending"
    assert sb.appended["kind"] == "ingest"
    assert sb.appended["params"] == {"url": "https://example.com/r"}
    assert api._active_jobs == {}


class _Boom:
    def insert(self, _payload):
        return self

    def execute(self):
        raise RuntimeError("down")


class _DownSb:
    def table(self, _name):
        return _Boom()


def test_a_failed_insert_is_503(client, monkeypatch):
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: _DownSb())
    response = client.post("/jobs", json={"url": "https://example.com/r"})
    assert response.status_code == 503
    assert api._active_jobs == {}


def test_a_failed_file_insert_is_503_and_deletes_the_upload(client, monkeypatch, tmp_path):
    from recipeparser.adapters import ingest_api
    monkeypatch.setattr(ingest_api.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: _DownSb())
    response = client.post("/jobs/file", files={"file": ("book.pdf", b"%PDF-1.4", "application/pdf")})
    assert response.status_code == 503
    assert list(tmp_path.iterdir()) == []
    assert api._active_jobs == {}



def test_a_paprikarecipes_submit_stores_the_deferred_gate_flag(client, monkeypatch, tmp_path):
    from recipeparser.adapters import ingest_api
    monkeypatch.setattr(ingest_api.tempfile, "tempdir", str(tmp_path))
    sb = _InsertSb()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: sb)
    response = client.post("/jobs/file", files={"file": ("lib.paprikarecipes", b"x", "application/octet-stream")})
    assert response.status_code == 202
    params = sb.appended["params"]
    assert params["gate_after_read"] is True
    assert set(params) == {"path", "filename", "reader", "gate_after_read"}


def test_a_gated_file_submit_stores_no_flag(client, monkeypatch, tmp_path):
    from recipeparser.adapters import ingest_api
    monkeypatch.setattr(ingest_api.tempfile, "tempdir", str(tmp_path))
    sb = _InsertSb()
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: sb)
    response = client.post("/jobs/file", files={"file": ("book.pdf", b"x", "application/pdf")})
    assert response.status_code == 202
    assert set(sb.appended["params"]) == {"path", "filename", "reader"}