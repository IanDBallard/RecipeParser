import pytest

from recipeparser.adapters.job_records import JobRecords


class _Insert:
    def __init__(self):
        self.payload = None

    def insert(self, payload):
        self.payload = payload
        return self

    def execute(self):
        return None


def test_create_inserts_a_pending_ingest_with_params():
    table = _Insert()

    class _Sb:
        def table(self, name):
            assert name == "ingestion_jobs"
            return table

    rows = JobRecords(lambda: _Sb(), lambda: False)
    rows.create("job-1", "user-1", source_hint="https://example.com/a", params={"url": "https://example.com/a"})
    assert table.payload["status"] == "pending"
    assert table.payload["kind"] == "ingest"
    assert table.payload["stage"] == "IDLE"
    assert table.payload["params"] == {"url": "https://example.com/a"}
    assert table.payload["source_hint"] == "https://example.com/a"


def test_create_raises_when_the_insert_fails():
    class _Boom:
        def insert(self, _payload):
            return self

        def execute(self):
            raise RuntimeError("schema")

    class _Sb:
        def table(self, _name):
            return _Boom()

    rows = JobRecords(lambda: _Sb(), lambda: False)
    with pytest.raises(RuntimeError, match="schema"):
        rows.create("job-1", "user-1")
