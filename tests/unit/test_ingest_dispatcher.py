import asyncio
import os

import pytest

from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.ingest_liveness import INTERRUPTED_MESSAGE
from recipeparser.adapters.job_records import JobRecords
from recipeparser.core import quota_wait
from recipeparser.usage import UsageContext

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")


class _Stop(asyncio.Event):
    def __init__(self):
        super().__init__()
        self.waits = 0

    async def wait(self):
        self.waits += 1
        # The first wait is the idle poll of an empty queue: end the loop there, not after 10 s.
        self.set()
        await super().wait()


def _jobs(sb, runs, rows=None):
    jobs = IngestJobs(
        service_client=lambda: sb,
        ai_gate=lambda: None,
        job_rows=rows if rows is not None else JobRecords(lambda: sb, lambda: False),
        picture_source=lambda: None,
        food_check_for=lambda _client: None,
    )

    async def _run(*args, **kwargs):
        runs.append(args[0])
        jobs._stop.set()

    jobs.run = _run
    return jobs


class _Q:
    def __init__(self, answers):
        self.answers = answers
        self._update = False

    def select(self, *_a):
        return self

    def update(self, _payload):
        self._update = True
        return self

    def eq(self, *_a):
        return self

    def order(self, *_a):
        return self

    def limit(self, *_a):
        return self

    def execute(self):
        data = [] if self._update else self.answers.pop(0)
        return type("R", (), {"data": data})()


class _Sb:
    def __init__(self, answers):
        self.answers = answers

    def table(self, _name):
        return _Q(self.answers)


def test_serve_runs_the_claimed_row_and_releases_the_slot(monkeypatch):
    row = {"id": "older", "user_id": "u", "status": "pending", "kind": "ingest",
           "params": {"url": "https://example.com/a"}}
    monkeypatch.setattr(
        "recipeparser.adapters.ingest_jobs.claim_pending",
        lambda sb, kind, extra=None: row if kind == "ingest" else None,
    )
    ran = []
    jobs = _jobs(_Sb([[{"id": "older"}], []]), ran)
    jobs._stop = _Stop()
    asyncio.run(jobs.serve(jobs._stop))
    assert ran == ["older"]
    assert not heavy_slot.locked()


def test_a_missing_file_is_interrupted_and_run_is_not_called(tmp_path, monkeypatch):
    gone = (tmp_path / "gone.pdf").as_posix()
    row = {"id": "file-1", "user_id": "u", "status": "pending", "kind": "ingest",
           "params": {"path": gone, "filename": "gone.pdf", "reader": "pdf"}}
    finalized = {}

    class _Rows:
        def finalize(self, job_id, payload):
            finalized["id"] = job_id
            finalized.update(payload)

    monkeypatch.setattr(
        "recipeparser.adapters.ingest_jobs.claim_pending",
        lambda sb, kind, extra=None: row,
    )
    ran = []
    jobs = _jobs(_Sb([[{"id": "file-1"}], []]), ran, rows=_Rows())
    jobs._stop = _Stop()
    asyncio.run(jobs.serve(jobs._stop))
    assert ran == []
    assert finalized["id"] == "file-1"
    assert finalized["status"] == "error"
    assert finalized["error_message"] == INTERRUPTED_MESSAGE
    assert not heavy_slot.locked()


def test_run_clears_the_installed_policy_when_the_read_raises(monkeypatch):
    installed = []
    monkeypatch.setattr(quota_wait, "install", lambda policy: installed.append(policy))
    jobs = IngestJobs(
        service_client=lambda: None,
        ai_gate=lambda: None,
        job_rows=JobRecords(lambda: None, lambda: False),
        picture_source=lambda: None,
        food_check_for=lambda _client: None,
    )

    async def _read(_base_language):
        raise RuntimeError("stop")

    from recipeparser.core.fsm import PipelineController

    try:
        asyncio.run(jobs.run("job-1", "u", PipelineController(), _read, "https://example.com/a", "Job"))
    except RuntimeError:
        pass
    policy = installed[0]
    assert policy._wait_when() is True
    from recipeparser import usage
    token = usage.ai_context.set(UsageContext("u", "import", "job-1"))
    try:
        assert policy._wait_when() is True
    finally:
        usage.ai_context.reset(token)
    token = usage.ai_context.set(UsageContext("u", "regen", None))
    try:
        assert policy._wait_when() is False
    finally:
        usage.ai_context.reset(token)
    assert installed[-1] is None

class _Capture:
    def __init__(self):
        self.updates = []
        self.matched = []

    def table(self, _name):
        return self

    def update(self, payload):
        self.updates.append(payload)
        return self

    def eq(self, *args):
        self.matched.append(args)
        return self

    def execute(self):
        return type("R", (), {"data": []})()


def test_the_wait_is_written_and_cleared_without_touching_status_stage_or_progress():
    sb = _Capture()
    rows = JobRecords(lambda: sb, lambda: False)
    rows.write_quota_wait("job-1", 3600.0)
    rows.clear_quota_wait("job-1")
    wait, clear = sb.updates
    assert wait["error_message"] == "Waiting for the daily AI quota. It resets in about 1 h."
    assert wait["error_reason"] == {"code": "quota_wait", "retry_after_secs": 3600}
    assert clear["error_message"] is None and clear["error_reason"] is None
    for payload in (wait, clear):
        assert set(payload) == {"error_message", "error_reason", "updated_at"}
    # Only a running row: a late write must not land on a row that has already finished.
    assert sb.matched == [("id", "job-1"), ("status", "running"), ("id", "job-1"), ("status", "running")]


def test_the_installed_policy_writes_the_wait_only_for_the_import_that_met_the_quota(monkeypatch):
    installed = []
    monkeypatch.setattr(quota_wait, "install", lambda policy: installed.append(policy))
    written = []

    class _Rows:
        def write_quota_wait(self, job_id, delay):
            written.append(("wait", job_id, delay))

        def clear_quota_wait(self, job_id):
            written.append(("clear", job_id))

    jobs = IngestJobs(
        service_client=lambda: None, ai_gate=lambda: None, job_rows=_Rows(),
        picture_source=lambda: None, food_check_for=lambda _client: None,
    )
    jobs._install_quota_wait("job-1")
    policy = installed[0]
    from recipeparser import usage
    token = usage.ai_context.set(UsageContext("u", "import", "job-1"))
    try:
        policy._on_pause(90.0)
        policy._on_resume()
    finally:
        usage.ai_context.reset(token)
    token = usage.ai_context.set(UsageContext("u", "regen", None))
    try:
        policy._on_pause(90.0)
        policy._on_resume()
    finally:
        usage.ai_context.reset(token)
    assert written == [("wait", "job-1", 90.0), ("clear", "job-1")]

def test_a_blocked_live_write_skips_the_quota_wait_writes_before_building_a_client(caplog):
    built = []

    def _client():
        built.append(1)
        raise AssertionError("the client must not be built")

    rows = JobRecords(_client, lambda: True)
    with caplog.at_level("WARNING"):
        rows.write_quota_wait("job-9", 60.0)
        rows.clear_quota_wait("job-9")
    assert built == []
    assert sum("job-9" in r.getMessage() for r in caplog.records) == 2

def test_a_probe_that_raises_once_does_not_end_serve(monkeypatch):
    slept = []

    async def _sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("recipeparser.adapters.ingest_jobs.asyncio.sleep", _sleep)

    class _FlakySb:
        def __init__(self):
            self.probes = 0

        def table(self, _name):
            self.probes += 1
            if self.probes == 1:
                raise RuntimeError("database down")
            return _Q([[]])

    sb = _FlakySb()
    jobs = _jobs(sb, [])
    jobs._stop = _Stop()
    asyncio.run(jobs.serve(jobs._stop))
    assert sb.probes == 2
    assert slept == [10]
    assert not heavy_slot.locked()


def test_a_claim_that_raises_releases_the_slot_before_the_backoff(monkeypatch):
    held_while_sleeping = []

    async def _sleep(_seconds):
        held_while_sleeping.append(heavy_slot.locked())

    monkeypatch.setattr("recipeparser.adapters.ingest_jobs.asyncio.sleep", _sleep)
    calls = []

    def _claim(sb, kind, extra=None):
        calls.append(kind)
        if len(calls) == 1:
            raise RuntimeError("database down")
        return None

    monkeypatch.setattr("recipeparser.adapters.ingest_jobs.claim_pending", _claim)
    jobs = _jobs(_Sb([[{"id": "a"}], []]), [])
    jobs._stop = _Stop()
    asyncio.run(jobs.serve(jobs._stop))
    assert held_while_sleeping == [False]
    assert not heavy_slot.locked()


def test_a_claimed_row_with_the_gate_flag_runs_with_gate_after_read(monkeypatch):
    row = {"id": "p1", "user_id": "u", "status": "pending", "kind": "ingest",
           "params": {"url": "https://example.com/a", "gate_after_read": True}}
    plain = {"id": "p2", "user_id": "u", "status": "pending", "kind": "ingest",
             "params": {"url": "https://example.com/b"}}
    claims = [row, plain]
    monkeypatch.setattr(
        "recipeparser.adapters.ingest_jobs.claim_pending",
        lambda sb, kind, extra=None: claims.pop(0),
    )
    seen = {}
    jobs = _jobs(_Sb([[{"id": "p1"}], [{"id": "p2"}], []]), [])

    async def _run(job_id, *args, **kwargs):
        seen[job_id] = kwargs["gate_after_read"]

    jobs.run = _run
    jobs._stop = _Stop()
    asyncio.run(jobs.serve(jobs._stop))
    assert seen == {"p1": True, "p2": False}

class _Finalized:
    def __init__(self):
        self.payloads = []

    def finalize(self, job_id, payload):
        self.payloads.append((job_id, payload))

    def stage_callback(self, job_id):
        return lambda _stage: None


def test_a_read_that_cannot_be_built_ends_the_row_and_registers_nothing(tmp_path):
    upload = tmp_path / "book.pdf"
    upload.write_bytes(b"%PDF")
    rows = _Finalized()
    ran = []
    jobs = _jobs(None, ran, rows=rows)
    # No "reader" in params: building the read raises.
    row = {"id": "job-1", "user_id": "u", "params": {"path": upload.as_posix(), "filename": "book.pdf"}}
    asyncio.run(jobs.run_claimed(row))
    assert ran == []
    ((job_id, payload),) = rows.payloads
    assert job_id == "job-1"
    assert payload["status"] == "error"
    assert payload["error_message"] == "book.pdf: 'reader'"
    assert payload["error_reason"] is None
    assert jobs.active_jobs == {} and jobs.job_signals == {}


def test_the_read_is_built_before_register_and_a_failed_register_leaks_nothing():
    rows = _Finalized()
    ran = []
    jobs = _jobs(None, ran, rows=rows)
    order = []
    build_read = jobs.build_read

    def _build_read(params, pictures):
        order.append("build_read")
        return build_read(params, pictures)

    def _register(job_id, user_id):
        order.append("register")
        jobs.job_signals[job_id] = object()
        raise RuntimeError("no room")

    jobs.build_read = _build_read
    jobs.register = _register
    asyncio.run(jobs.run_claimed({"id": "job-1", "user_id": "u", "params": {"url": "https://example.com/a"}}))
    assert order == ["build_read", "register"]
    assert ran == []
    ((_job_id, payload),) = rows.payloads
    assert payload["status"] == "error"
    assert payload["error_message"] == "https://example.com/a: no room"
    assert jobs.active_jobs == {} and jobs.job_signals == {}


def test_the_readers_unlink_of_an_upload_already_gone_does_not_raise(tmp_path, monkeypatch):
    """A cancel may delete a pending upload; the read's own unlink must not raise over it."""
    upload = tmp_path / "book.pdf"
    upload.write_bytes(b"%PDF")

    class _Reader:
        def __init__(self, client=None):
            pass

        def read(self, path):
            os.unlink(path)  # gone before the read's own clean-up
            return []

    monkeypatch.setattr("recipeparser.io.formats.PdfReader", _Reader)
    jobs = IngestJobs(
        service_client=lambda: None, ai_gate=lambda: None, job_rows=_Finalized(),
        picture_source=lambda: None, food_check_for=lambda _client: None, model_client=lambda: "client",
    )
    read = jobs.build_read({"path": upload.as_posix(), "filename": "book.pdf", "reader": "pdf"}, [])
    assert asyncio.run(read("en")) == ("client", [])
    assert not upload.exists()


def test_unknown_stored_tag_fails_the_job_loudly(tmp_path):
    """A tag no kind names is a failed job, not a Paprika read; the upload is still removed."""
    from unittest.mock import patch

    upload = tmp_path / "x.bin"
    upload.write_bytes(b"data")
    rows = _Finalized()
    jobs = IngestJobs(
        service_client=lambda: None, ai_gate=lambda: None, job_rows=rows,
        picture_source=lambda: None, food_check_for=lambda _client: None, model_client=lambda: "client",
    )
    params = {"path": upload.as_posix(), "filename": "x.bin", "reader": "zip"}
    with patch("recipeparser.io.formats.PaprikaReader") as paprika:
        asyncio.run(jobs.run_claimed({"id": "job-1", "user_id": "u", "params": params}))
    paprika.assert_not_called()
    assert not upload.exists()
    ((_job_id, payload),) = rows.payloads
    assert payload["status"] == "error"
    assert "No reader is registered for 'zip'" in payload["error_message"]


def test_the_pending_probe_runs_off_the_event_loop_thread():
    import threading

    seen = {}

    class _ThreadSb:
        def table(self, _name):
            seen["probe"] = threading.get_ident()
            return _Q([[]])

    async def _go():
        seen["loop"] = threading.get_ident()
        jobs = _jobs(_ThreadSb(), [])
        jobs._stop = _Stop()
        await jobs.serve(jobs._stop)

    asyncio.run(_go())
    assert seen["probe"] != seen["loop"]


# ── the finder of suggested links, after the run ──────────────────────────────────────


class _Finder:
    def __init__(self, look=lambda: None):
        self.asked, self._look = [], look

    def run(self, user_id, job_id, recipe_ids):
        self.asked.append((user_id, job_id, recipe_ids))
        self._look()


def _serve_one(monkeypatch, tmp_path, written, finder):
    """``serve`` with one queued upload whose run writes ``written``; the upload's path."""
    upload = tmp_path / "book.pdf"
    upload.write_bytes(b"%PDF")
    row = {"id": "job-1", "user_id": "u",
           "params": {"path": upload.as_posix(), "filename": "book.pdf", "reader": "pdf"}}
    monkeypatch.setattr("recipeparser.adapters.ingest_jobs.claim_pending", lambda sb, kind, extra=None: row)
    jobs = IngestJobs(
        service_client=lambda: _Sb([[{"id": "job-1"}]]), ai_gate=lambda: None, job_rows=_Finalized(),
        picture_source=lambda: None, food_check_for=lambda _client: None, model_client=lambda: "client",
        import_finder=finder,
    )
    stop = asyncio.Event()

    async def _run(*_args, **_kwargs):
        stop.set()
        return written

    jobs.run = _run
    asyncio.run(jobs.serve(stop))
    return upload


def test_the_finder_runs_with_the_upload_gone_and_the_slot_still_held(monkeypatch, tmp_path):
    seen = []
    upload = tmp_path / "book.pdf"
    finder = _Finder(lambda: seen.append((upload.exists(), heavy_slot.locked())))
    _serve_one(monkeypatch, tmp_path, ["r1", "r2"], lambda: finder)
    assert finder.asked == [("u", "job-1", ["r1", "r2"])]
    assert seen == [(False, True)]
    assert not heavy_slot.locked()


def test_an_import_that_wrote_no_recipe_asks_no_finder(monkeypatch, tmp_path):
    finder = _Finder()
    _serve_one(monkeypatch, tmp_path, [], lambda: finder)
    assert finder.asked == []


def test_with_the_finder_switched_off_the_import_just_ends(monkeypatch, tmp_path):
    assert not _serve_one(monkeypatch, tmp_path, ["r1"], lambda: None).exists()
    assert not heavy_slot.locked()


def test_import_jobs_have_no_finder_by_default():
    assert _jobs(None, [])._import_finder() is None


def test_the_finder_runs_off_the_event_loop_thread(monkeypatch, tmp_path):
    import threading

    seen = []
    _serve_one(monkeypatch, tmp_path, ["r1"], lambda: _Finder(lambda: seen.append(threading.get_ident())))
    assert seen and seen[0] != threading.get_ident()


def test_a_finder_that_fails_releases_the_slot_and_does_not_end_serve(monkeypatch, tmp_path):
    slept = []

    async def _sleep(seconds):
        slept.append((seconds, heavy_slot.locked()))

    monkeypatch.setattr("recipeparser.adapters.ingest_jobs.asyncio.sleep", _sleep)

    def _fail():
        raise KeyError("unforeseen")

    _serve_one(monkeypatch, tmp_path, ["r1"], lambda: _Finder(_fail))
    assert slept == [(10, False)]
