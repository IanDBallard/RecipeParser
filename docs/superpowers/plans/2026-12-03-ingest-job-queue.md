# Ingest job queue Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Merged:** [#230](https://github.com/IanDBallard/RecipeParser/pull/230), squash `2b39d53`, 2026-12-04; deployed to the Cayenne VM the same night. Tasks 1–9 all shipped; every step is ticked. It went out without a version of its own: 9.56.0 (#231) is the first release that carries it (CHANGELOG.md).

**Goal:** Accept every well-formed ingest, keep it as a `pending` `ingestion_jobs` row, run one heavy Gemini job at a time, and wait out a daily quota inside that running ingest instead of ending it.

**Architecture:** Submit inserts `kind=ingest`, `status=pending`, and `params`, then returns 202. A lifespan task on `IngestJobs` claims the oldest pending row, holds `heavy_slot` for the whole run, and calls the existing `IngestJobs.run`. `QuotaWait` is installed only for that run. Regen, recategorise, facts, and embed take the same lock with `acquire(False)` and skip the poll when it is held. Share-copy and maintenance do not.

**Tech Stack:** Python 3, FastAPI, asyncio, `threading.Lock`, Supabase `ingestion_jobs`, pytest.

**Spec:** `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md` (v4, implemented in #230).

## Global Constraints

- `gemini.py` is not edited. It is recorded at 1948 lines and may not grow.
- `core/measure_facts.py` is the other recorded module and is not edited.
- No module under `recipeparser/` may cross 1,000 lines. `adapters/api.py` grows only by the dispatcher `create_task`.
- No new `recipeparser/adapters/ingest_worker.py`. The dispatcher is a method on `IngestJobs`.
- No new `ingestion_jobs.status` or `stage`. No migration in this repository.
- `core/quota_wait.py` does not import `adapters` or `usage`. Its fail-loud baseline stays 1: do not add a broad `except`.
- Claim and wait-field writes use `utc_timestamp()`.
- File `params.path` is `Path(tmp_path).as_posix()`.
- The ingest 503 handler is one `except Exception` in `ingest_api.py`, copied from `jobs_api.py:197`, with both markers: `fail-loud.bare-except-ok: logged and raised as a 503` and `fail-loud.quota-cancel-ok: a database insert raises neither`.
- Removing `JobRecords.create`'s swallow lowers `recipeparser/adapters/job_records.py` in `config/architecture/fail_loud_ratchet.json` (today 5). Adding the 503 handler adds `ingest_api.py` to that baseline in the same change.
- Do not reclaim a stale `running` ingest. `rg -n "stale_running" recipeparser/adapters/ingest_jobs.py` stays empty.
- Share-copy and maintenance do not acquire `heavy_slot`.
- `QUOTA_WAIT_CHUNK_SECS` is 30, in `recipeparser/config.py`.

---

### Task 1: QuotaWait waits only when asked

**Files:**
- Modify: `recipeparser/core/quota_wait.py`
- Modify: `recipeparser/config.py` (after `BACKOFF_MAX_SECS`)
- Test: `tests/unit/test_daily_quota.py`

**Interfaces:**
- Consumes: existing `QuotaWait.wait`, `succeeded`, `install`.
- Produces: `QuotaWait.__init__(..., wait_when: Callable[[], bool] | None = None, on_resume: Callable[[], None] | None = None)`. `wait_when is None` always sleeps. A false `wait_when()` raises `DailyQuotaExhaustedError` before `on_pause` and before `sleep`. `succeeded()` calls `on_resume` after clearing the episode. `config.QUOTA_WAIT_CHUNK_SECS = 30`.

- [x] **Step 1: Write the failing tests**

Append to `tests/unit/test_daily_quota.py`:

```python
def test_wait_when_false_raises_without_sleeping_or_pausing():
    from recipeparser.exceptions import DailyQuotaExhaustedError

    slept = []
    paused = []
    policy = QuotaWait(
        sleep=lambda seconds: slept.append(seconds),
        on_pause=lambda delay: paused.append(delay),
        wait_when=lambda: False,
    )
    try:
        policy.wait(30.0)
    except DailyQuotaExhaustedError:
        pass
    else:
        raise AssertionError("a non-import caller must not wait")
    assert slept == []
    assert paused == []


def test_wait_when_none_still_sleeps():
    slept = []
    policy = QuotaWait(clock=lambda: 0.0, sleep=lambda seconds: slept.append(seconds))
    policy.wait(None)
    assert slept == [30 * 60.0]


def test_succeeded_calls_on_resume_after_the_episode_clears():
    resumed = []
    policy = QuotaWait(clock=lambda: 0.0, sleep=lambda _seconds: None, on_resume=lambda: resumed.append("cleared"))
    policy.wait(1.0)
    assert policy._episode_started is not None
    policy.succeeded()
    assert policy._episode_started is None
    assert resumed == ["cleared"]
```

- [x] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_daily_quota.py::test_wait_when_false_raises_without_sleeping_or_pausing tests/unit/test_daily_quota.py::test_wait_when_none_still_sleeps tests/unit/test_daily_quota.py::test_succeeded_calls_on_resume_after_the_episode_clears -v`

Expected: FAIL, `TypeError` on unexpected keyword `wait_when` / `on_resume`.

- [x] **Step 3: Implement**

In `recipeparser/config.py`, after `BACKOFF_MAX_SECS`:

```python
# One slice of a daily-quota wait. job_signal.sleep of this length keeps the
# stall lease alive and lets a cancel land without sleeping until the reset.
QUOTA_WAIT_CHUNK_SECS: int = 30
```

In `QuotaWait.__init__`, add the two parameters and store them:

```python
        wait_when: Optional[Callable[[], bool]] = None,
        on_resume: Optional[Callable[[], None]] = None,
    ) -> None:
        ...
        self._wait_when = wait_when
        self._on_resume = on_resume
```

At the start of `wait`, before the `with self._lock` block:

```python
        if self._wait_when is not None and not self._wait_when():
            raise DailyQuotaExhaustedError(retry_after or None)
```

At the end of the `with self._lock` block in `succeeded`, after clearing `_episode_started` and `_resume_at`:

```python
            resume = self._on_resume
        if resume is not None:
            resume()
```

`resume` is read under the lock and called outside it. Do not wrap it in `except Exception`. The adapter callback must not raise.

Replace the module docstring's last paragraph and `install`'s docstring. The server does install a policy, for one claimed ingest run, and clears it in `finally`. A process-lifetime install is still wrong.

- [x] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_daily_quota.py -v`

Expected: PASS, including the three new tests and the existing CLI wait tests.

- [x] **Step 5: Commit**

```bash
git add recipeparser/core/quota_wait.py recipeparser/config.py tests/unit/test_daily_quota.py
git commit -m "feat: let QuotaWait refuse a wait for any action but import"
```

---

### Task 2: One heavy-job lock

**Files:**
- Create: `recipeparser/adapters/heavy_slot.py`
- Modify: `recipeparser/adapters/regen_worker.py` (`run_once`)
- Modify: `recipeparser/adapters/recat_worker.py` (`run_once`)
- Modify: `recipeparser/adapters/facts_worker.py` (`run_once`)
- Modify: `recipeparser/adapters/embed_worker.py` (`run_once`)
- Test: `tests/unit/test_heavy_slot.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: `recipeparser.adapters.heavy_slot.heavy_slot`, a `threading.Lock`, and `run_holding_slot(body, idle)`. Regen, recat, facts, and embed `run_once` call that helper and return `idle` when the slot is held. The helper is the only copy of the acquire / try / release block. Share and maintenance are unchanged.

- [x] **Step 1: Write the failing test**

Create `tests/unit/test_heavy_slot.py`:

```python
from recipeparser.adapters.embed_worker import EmbedWorker
from recipeparser.adapters.facts_worker import FactsWorker
from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.recat_worker import RecatWorker
from recipeparser.adapters.regen_worker import RegenWorker


def _held(call):
    heavy_slot.acquire()
    try:
        return call()
    finally:
        heavy_slot.release()


def test_gemini_workers_skip_the_poll_when_the_slot_is_held():
    assert _held(lambda: RegenWorker(object(), object()).run_once()) == 0
    assert _held(lambda: RecatWorker(object(), object()).run_once()) == 0
    assert _held(lambda: FactsWorker(object(), object()).run_once()) is False
    assert _held(lambda: EmbedWorker(object(), object()).run_once()) == 0
```

- [x] **Step 2: Run the test to verify it fails**

Run: `pytest tests/unit/test_heavy_slot.py -v`

Expected: FAIL. `object()` has no `rpc` / `table`, so `run_once` raises instead of returning the idle value.

- [x] **Step 3: Implement**

`recipeparser/adapters/heavy_slot.py`:

```python
"""One heavy Gemini job at a time in this process.

Ingest holds this for the whole claimed run, including a quota wait. Regen,
recategorise, facts, and embed skip their poll when they cannot take it.
Share-copy and maintenance do not use it: they must keep ticking.
"""
from __future__ import annotations

import threading
from typing import Callable, TypeVar

T = TypeVar("T")

heavy_slot = threading.Lock()


def run_holding_slot(body: Callable[[], T], idle: T) -> T:
    """Run body while this process holds the heavy slot. Return idle if it is taken."""
    if not heavy_slot.acquire(False):
        return idle
    try:
        return body()
    finally:
        heavy_slot.release()
```

Rename each of the four current `run_once` bodies to `_run_once_body`. The new `run_once` is only the helper call. Facts passes `False`; the other three pass `0`:

```python
    def run_once(self) -> int:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, 0)
```

```python
    def run_once(self) -> bool:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, False)
```

Do not edit `ShareWorker.run_once` or `MaintenanceWorker.run_once`.

- [x] **Step 4: Run the test to verify it passes**

Run: `pytest tests/unit/test_heavy_slot.py tests/unit/test_regen_worker.py tests/unit/test_recat_worker.py -v`

Expected: PASS. Existing worker tests still reach the body because the slot is free.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/heavy_slot.py recipeparser/adapters/regen_worker.py recipeparser/adapters/recat_worker.py recipeparser/adapters/facts_worker.py recipeparser/adapters/embed_worker.py tests/unit/test_heavy_slot.py
git commit -m "feat: skip a heavy Gemini poll while another heavy job holds the slot"
```

---

### Task 3: One pending-claim helper

**Files:**
- Create: `recipeparser/adapters/job_claim.py`
- Modify: `recipeparser/adapters/recat_worker.py` (`_claim`)
- Modify: `recipeparser/adapters/share_worker.py` (`_claim`)
- Test: `tests/unit/test_job_claim.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: `claim_pending(sb, kind: str, extra: dict | None = None) -> dict | None`. Selects the oldest `status=pending` row of `kind`, compare-and-swaps it to `running`, and merges `extra` into the update. Returns the row only when the update matched. Does not select stale `running`.

- [x] **Step 1: Write the failing test**

Create `tests/unit/test_job_claim.py` using the same `FakeSupabase` pattern as `tests/unit/test_ingest_liveness.py` if that fake records `eq` / `update` / `order`. If it does not record `order`, assert on the helper with a two-call stub:

```python
from recipeparser.adapters.job_claim import claim_pending


class _Chain:
    def __init__(self, data):
        self.data = data
        self.ops = []

    def select(self, *_a, **_k):
        return self

    def update(self, payload):
        self.ops.append(("update", payload))
        return self

    def eq(self, key, value):
        self.ops.append(("eq", key, value))
        return self

    def order(self, key):
        self.ops.append(("order", key))
        return self

    def limit(self, n):
        self.ops.append(("limit", n))
        return self

    def execute(self):
        return self


class _Sb:
    def __init__(self, select_data, update_data):
        self._calls = [
            _Chain(select_data),
            _Chain(update_data),
        ]

    def table(self, _name):
        return self._calls.pop(0)


def test_claim_pending_sets_running_and_the_extra_columns():
    row = {"id": "j1", "status": "pending", "kind": "recategorize"}
    sb = _Sb([row], [row])
    claimed = claim_pending(sb, "recategorize", {"stage": "CATEGORIZING"})
    assert claimed == row


def test_claim_pending_returns_none_when_the_update_matches_nothing():
    row = {"id": "j1", "status": "pending"}
    sb = _Sb([row], [])
    assert claim_pending(sb, "ingest") is None


def test_claim_pending_returns_none_when_nothing_is_pending():
    sb = _Sb([], [])
    assert claim_pending(sb, "ingest") is None
```

- [x] **Step 2: Run the test to verify it fails**

Run: `pytest tests/unit/test_job_claim.py -v`

Expected: FAIL with `ModuleNotFoundError: recipeparser.adapters.job_claim`.

- [x] **Step 3: Implement**

`recipeparser/adapters/job_claim.py`:

```python
"""Compare-and-swap the oldest pending ingestion_jobs row of one kind.

Stale running rows stay in the worker that already knows how to reclaim them.
Ingest does not reclaim a running row: it has no cursor.
"""
from __future__ import annotations

from typing import Any, Optional

from recipeparser.core.clock import utc_timestamp


def claim_pending(sb: Any, kind: str, extra: Optional[dict] = None) -> Optional[dict]:
    jobs = (
        sb.table("ingestion_jobs").select("*")
        .eq("kind", kind).eq("status", "pending")
        .order("created_at").limit(1).execute().data or []
    )
    if not jobs:
        return None
    job = jobs[0]
    fields = {"status": "running", "updated_at": utc_timestamp()}
    if extra:
        fields.update(extra)
    claimed = (
        sb.table("ingestion_jobs").update(fields)
        .eq("id", job["id"]).eq("status", "pending")
        .execute().data
    )
    return job if claimed else None
```

`RecatWorker._claim` calls `claim_pending(self._sb, "recategorize", {"stage": "CATEGORIZING"})` first. When that returns a row, return it. When it returns None, keep the existing `_stale_running_jobs` select and the `updated_at` match on that reclaim. Do not pass the stale row through `claim_pending`.

`ShareWorker._claim` calls `claim_pending(self._sb, "share_accept")` with no extra. On None, keep the stale-running select and the cancelled-IDLE select.

- [x] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_job_claim.py tests/unit/test_recat_worker.py tests/unit/test_share_worker.py -v`

Expected: PASS. Recat's pending update still sets `stage=CATEGORIZING`. Share's pending update still does not.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/job_claim.py recipeparser/adapters/recat_worker.py recipeparser/adapters/share_worker.py tests/unit/test_job_claim.py
git commit -m "feat: claim a pending ingestion job through one compare-and-swap"
```

---

### Task 4: The ingest row is the queue

**Files:**
- Modify: `recipeparser/adapters/job_records.py` (`create`)
- Modify: `config/architecture/fail_loud_ratchet.json`
- Test: `tests/unit/test_job_records_create.py`

**Interfaces:**
- Consumes: nothing.
- Produces: `JobRecords.create(job_id, user_id, source_hint=None, *, params: dict | None = None)`. The insert sets `kind="ingest"`, `status="pending"`, `stage="IDLE"`, and `params` (`{}` when `params` is None). A Supabase error propagates. `sb is None` still returns without inserting.

- [x] **Step 1: Write the failing test**

Create `tests/unit/test_job_records_create.py`:

```python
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
```

- [x] **Step 2: Run the test to verify it fails**

Run: `pytest tests/unit/test_job_records_create.py -v`

Expected: FAIL. The insert status is `running`, `kind` and `params` are absent, and the insert error is swallowed.

- [x] **Step 3: Implement**

Change `create` so the insert dict includes `"kind": "ingest"`, `"status": "pending"`, and `"params": params or {}`. Delete the `try` / `except` around `execute()`. Update the docstring: a failed insert is raised, because the row is the queue. Keep the `sb is None` early return.

Regenerate the fail-loud baseline from the repo root:

```bash
python -c "import json,acf.detectors.fail_loud_ratchet as r,pathlib;print(json.dumps({'files':r.scan_tree(pathlib.Path('.'),roots=['recipeparser','scripts'])},indent=2,sort_keys=True))" > config/architecture/fail_loud_ratchet.json
```

`recipeparser/adapters/job_records.py` must be 4, one below the previous 5. `ingest_api.py` must still be absent.

- [x] **Step 4: Run the test to verify it passes**

Run: `pytest tests/unit/test_job_records_create.py tests/unit/test_ingestion_endpoints.py -v`

Expected: PASS. Fix any existing test that asserted `status == "running"` on create or that a failed create returns.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/job_records.py config/architecture/fail_loud_ratchet.json tests/unit/test_job_records_create.py
git commit -m "feat: insert an ingest as pending and raise when the row cannot be written"
```

---

### Task 5: Submit queues the row and does not start the pipeline

**Files:**
- Modify: `recipeparser/adapters/ingest_api.py` (`submit` and `submit_file_job`)
- Modify: `config/architecture/fail_loud_ratchet.json`
- Test: `tests/unit/test_ingest_submit_queue.py`

**Interfaces:**
- Consumes: `JobRecords.create(..., params=)`.
- Produces: both submits return 202 after the insert. Neither calls `ingest.register` or `asyncio.create_task`. URL params are `{"url": body.url}`. Text params are `{"text": body.text}` plus `source_url` when set. File params are `{"path": Path(tmp_path).as_posix(), "filename": filename, "reader": reader_tag}`. `source_hint` stays `body.url or None` or the filename. Insert failure is HTTP 503 and deletes the temp file when one was created.

- [x] **Step 1: Write the failing test**

Create `tests/unit/test_ingest_submit_queue.py`. `tests/unit/test_ingest_cancel.py` already builds `TestClient(api.app)` under `DISABLE_AUTH`. Use that same client. Record inserts:

```python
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


def test_a_failed_insert_is_503(client, monkeypatch):
    class _Boom:
        def insert(self, _payload):
            return self

        def execute(self):
            raise RuntimeError("down")

    class _Sb:
        def table(self, _name):
            return _Boom()

    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: _Sb())
    response = client.post("/jobs", json={"url": "https://example.com/r"})
    assert response.status_code == 503
    assert api._active_jobs == {}
```

Before editing, record the census:

```bash
rg -n "create_task" recipeparser/adapters/ingest_api.py
```

Expected today: lines 190 and 281.

- [x] **Step 2: Run the test to verify it fails**

Run: `pytest tests/unit/test_ingest_submit_queue.py -v`

Expected: FAIL. The insert status is `running` or `params` is missing, and `run` was scheduled.

- [x] **Step 3: Implement**

Delete `ingest.register` and `asyncio.create_task(ingest.run(...))` from both endpoints. Keep auth, the AI gate, idempotency, reader selection, the size check, and the temp-file copy.

One helper inside `build_router`:

```python
        def _queue(job_id: str, user_id: str, source_hint: str | None, params: dict, tmp_path: str | None = None) -> None:
            try:
                job_rows.create(job_id, user_id, source_hint=source_hint, params=params)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and raised as a 503  # fail-loud.quota-cancel-ok: a database insert raises neither
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        logger.exception("Job %s: could not delete the upload after a failed insert.", job_id)
                logger.exception("Could not queue ingest job for user %s.", user_id)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Could not queue the job.",
                ) from exc
```

URL call: `_queue(job_id, user_id, body.url or None, {"url": body.url} if body.url else {"text": body.text, **({"source_url": body.source_url} if body.source_url else {})})`.

File call: `_queue(job_id, user_id, filename or None, {"path": Path(tmp_path).as_posix(), "filename": filename, "reader": reader_tag}, tmp_path)`.

Leave the `_read` closures in place for Task 6 to move. They must no longer be passed to `create_task`. After this task they are unused; Task 6 deletes them from the endpoints by moving them.

Regenerate `fail_loud_ratchet.json` again. `ingest_api.py` is now present at 1. `job_records.py` stays 4.

Re-run the census. Expected: no hits.

```bash
rg -n "create_task" recipeparser/adapters/ingest_api.py
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_ingest_submit_queue.py tests/unit/test_ingestion_endpoints.py tests/unit/test_job_endpoint_auth.py -v`

Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/ingest_api.py config/architecture/fail_loud_ratchet.json tests/unit/test_ingest_submit_queue.py
git commit -m "feat: queue an ingest on insert and answer 503 when the row cannot be written"
```

---

### Task 6: The dispatcher runs one claimed ingest

**Files:**
- Modify: `recipeparser/adapters/ingest_jobs.py` (`serve` loop, `build_read`, install/clear in `run`)
- Modify: `recipeparser/adapters/ingest_api.py` (delete the now-unused `_read` closures; the read lives on `IngestJobs`)
- Modify: `recipeparser/adapters/api.py` (lifespan, next to the liveness `create_task`)
- Test: `tests/unit/test_ingest_dispatcher.py`

**Interfaces:**
- Consumes: `claim_pending`, `heavy_slot`, `JobRecords.create` params, `QuotaWait`.
- Produces: `IngestJobs.serve(stop: asyncio.Event) -> None`, started with `asyncio.create_task` beside liveness. `IngestJobs.build_read(params, pictures_lost) -> Callable` is the old URL/text/file `_read`, reading those fields from `params`. `run` installs `QuotaWait` after `usage.attributed` is entered and calls `quota_wait.install(None)` in a `finally` that runs before `serve` releases `heavy_slot`.

- [x] **Step 1: Write the failing tests**

Create `tests/unit/test_ingest_dispatcher.py`:

```python
import asyncio

from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.ingest_liveness import INTERRUPTED_MESSAGE
from recipeparser.adapters.job_records import JobRecords
from recipeparser.core import quota_wait
from recipeparser.usage import UsageContext


class _Stop(asyncio.Event):
    def __init__(self):
        super().__init__()
        self.waits = 0

    async def wait(self):
        self.waits += 1
        if self.waits > 1:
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

    async def _read():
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
```

Add module-level imports in `ingest_jobs.py`: `Path` from `pathlib`, `claim_pending`, `heavy_slot`, `INTERRUPTED_MESSAGE`, and `_duration` from `recipeparser.exceptions`. The tests patch `recipeparser.adapters.ingest_jobs.claim_pending`.

- [x] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_ingest_dispatcher.py -v`

Expected: FAIL with `AttributeError: serve`.

- [x] **Step 3: Implement**

Move the two `_read` bodies onto `IngestJobs.build_read`. URL/text uses `params["url"]` or `params["text"]` and optional `params["source_url"]`. File uses `params["path"]`, `params["filename"]`, and `params["reader"]`, and still unlinks the path in `finally`. Keep the reader calls as they are in `ingest_api.py` today.

`run` gains the install around the existing `with usage.attributed(...)` block. The policy is built inside `run` so `wait_when` closes over `usage.ai_context`:

```python
        import recipeparser.config as config
        from recipeparser.core import quota_wait

        def _wait_when() -> bool:
            ctx = usage.ai_context.get()
            return ctx is None or ctx.action == "import"

        def _chunked_sleep(seconds: float) -> None:
            remaining = seconds
            while remaining > 0:
                chunk = min(remaining, float(config.QUOTA_WAIT_CHUNK_SECS))
                job_signal.sleep(chunk)
                remaining -= chunk

        pictures: list = []

        def _on_pause(delay: float) -> None:
            try:
                ctx = usage.ai_context.get()
                if ctx is None or ctx.action != "import" or not ctx.job_id:
                    return
                self._job_rows.write_quota_wait(ctx.job_id, delay)
            except Exception:
                logger.exception("Job %s: could not record the quota wait.", job_id)

        def _on_resume() -> None:
            try:
                ctx = usage.ai_context.get()
                if ctx is None or ctx.action != "import" or not ctx.job_id:
                    return
                self._job_rows.clear_quota_wait(ctx.job_id)
            except Exception:
                logger.exception("Job %s: could not clear the quota wait.", job_id)

        quota_wait.install(quota_wait.QuotaWait(
            sleep=_chunked_sleep, on_pause=_on_pause, on_resume=_on_resume, wait_when=_wait_when,
        ))
        try:
            ... existing run body ...
        finally:
            quota_wait.install(None)
```

The outer `finally` stays inside the method `finally` that already pops the registries, and it runs before `serve` releases the lock. Do not add a broad `except` in `quota_wait.py`. `_on_pause` and `_on_resume` are broad handlers in `ingest_jobs.py`. Regenerate `fail_loud_ratchet.json` in this task. `quota_wait.py` stays at its current count.

`write_quota_wait` sets `error_message` to `f"Waiting for the daily AI quota. It resets in about {_duration(delay)}."` and `error_reason` to `{"code": "quota_wait", "retry_after_secs": int(delay)}`, and does not change `status`, `stage`, or `progress_pct`. `clear_quota_wait` sets both fields to null. Both use `utc_timestamp()` for `updated_at`.

`serve`:

```python
    async def serve(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            sb = self._service_client()
            if sb is None:
                await asyncio.sleep(10)
                continue
            pending = (
                sb.table("ingestion_jobs").select("id")
                .eq("kind", "ingest").eq("status", "pending")
                .limit(1).execute().data or []
            )
            if not pending:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=10)
                except asyncio.TimeoutError:
                    pass
                continue
            await asyncio.to_thread(heavy_slot.acquire)
            try:
                job = await asyncio.to_thread(claim_pending, sb, "ingest")
                if job is None:
                    continue
                params = dict(job.get("params") or {})
                path = params.get("path")
                if path and not Path(path).is_file():
                    await asyncio.to_thread(
                        self._job_rows.finalize, job["id"],
                        {"status": "error", "stage": "ERROR", "error_message": INTERRUPTED_MESSAGE,
                         "updated_at": utc_timestamp()},
                    )
                    continue
                controller = self.register(job["id"], job["user_id"])
                pictures: list = []
                await self.run(
                    job["id"], job["user_id"], controller,
                    self.build_read(params, pictures),
                    params.get("url") or params.get("filename"),
                    "Job",
                    url_host=host_of(params["url"]) if params.get("url") else None,
                    pictures_lost=pictures,
                )
            finally:
                heavy_slot.release()
```

Do not select `status=running` anywhere in this method.

In `api.py` lifespan, next to the liveness task, when the service client exists:

```python
        dispatcher = asyncio.create_task(_ingest.serve(stop))
```

Include `dispatcher` in the `_stop_background` list. This is the only new `create_task` in `api.py`.

- [x] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_ingest_dispatcher.py tests/unit/test_ingest_submit_queue.py tests/unit/test_daily_quota.py -v`

Expected: PASS. `rg -n "stale_running" recipeparser/adapters/ingest_jobs.py` prints nothing.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/ingest_jobs.py recipeparser/adapters/ingest_api.py recipeparser/adapters/api.py tests/unit/test_ingest_dispatcher.py config/architecture/fail_loud_ratchet.json
git commit -m "feat: run one claimed ingest at a time and wait out its daily quota"
```

---

### Task 7: A pending ingest is the queue, not a dead process

**Files:**
- Modify: `recipeparser/adapters/ingest_liveness.py` (`reap_stale_ingests` only)
- Modify: `tests/unit/test_ingest_liveness.py` (the reaper assertion and its comment)
- Test: the same file

**Interfaces:**
- Consumes: nothing from the dispatcher.
- Produces: `reap_stale_ingests` filters `kind=ingest` and `status=running` only.

- [x] **Step 1: Change the existing assertion so it states the new contract**

In `test_reap_stale_ingests_ends_only_ingest_rows_past_the_lease` (the test that currently asserts `["pending", "running"]`):

```python
    assert ("eq", ("status", "running"), {}) in q.ops
    assert ("in_", ("status", ["pending", "running"]), {}) not in q.ops
```

Delete the comment that says a pending row is reaped because the process can die before the first write.

- [x] **Step 2: Run the test to verify it fails**

Run: `pytest tests/unit/test_ingest_liveness.py::test_reap_stale_ingests_ends_only_ingest_rows_past_the_lease -v`

Expected: FAIL. The reaper still uses `.in_("status", ["pending", "running"])`.

- [x] **Step 3: Implement**

In `reap_stale_ingests`, replace `.in_("status", ["pending", "running"])` with `.eq("status", "running")`. Leave the stall update's `pending`/`running` filter alone. Update the module docstring sentence that says the reaper ends pending rows.

- [x] **Step 4: Run the test to verify it passes**

Run: `pytest tests/unit/test_ingest_liveness.py -v`

Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/ingest_liveness.py tests/unit/test_ingest_liveness.py
git commit -m "fix: leave a pending ingest queued when its row is old"
```

---

### Task 8: GET, pause, and cancel follow the row

**Files:**
- Modify: `recipeparser/adapters/jobs_api.py` (`get_job_status`, `pause_job`, `cancel_job`)
- Modify: `recipeparser/adapters/jobs_api.py` (`_owned_job_row` select list, only if `status` is not enough)
- Test: `tests/unit/test_job_status_row.py`

**Interfaces:**
- Consumes: `_owned_job_row` (`jobs_api.py:70-90`). Do not add a second owner-scoped select.
- Produces: GET returns the row's `status` (`pending`, `running`, `done`, `error`, `cancelled`). When this process holds that job's controller and it is `paused`, `pausing`, or `cancelling`, GET returns that FSM value instead. A caller's pending row is 200, not 404. Pause and resume of a row with no local controller are 409. Cancel of a pending ingest still writes `cancelled`, and deletes `params.path` when that key is set.

- [x] **Step 1: Write the failing tests**

```python
def test_get_pending_reads_the_callers_row():
    # _owned_job_row returns {"id": job, "status": "pending", "kind": "ingest", "user_id": sub}
    # GET /jobs/{id} is 200 and status is "pending".


def test_get_overlays_a_local_pause():
    # Row status is "running". This process's controller is PAUSED.
    # GET status is "paused".


def test_pause_of_a_pending_row_is_409():
    # No controller in active_jobs. The row is pending. Response is 409.


def test_cancel_pending_deletes_the_temp_file(tmp_path):
    path = tmp_path / "page.pdf"
    path.write_bytes(b"x")
    # Row params.path is path.as_posix(), status pending.
    # Cancel returns 200. The file is gone. run was not called.
```

Widen `_owned_job_row`'s select only if these tests need `params`. GET needs `status`. Cancel of a file needs `params`. Add `params` to the existing select string `"id,status,kind"` so it becomes `"id,status,kind,params"`. That is the same function, not a new select.

- [x] **Step 2: Run the tests to verify they fail**

Run: `pytest tests/unit/test_job_status_row.py -v`

Expected: FAIL. GET uses `_owned_controller` and 404s when the job is not in the registry.

- [x] **Step 3: Implement**

`get_job_status`:

```python
        sub = user.get("sub", "")
        if blank_subject(sub):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        row = _owned_job_row(get_service_client, job_id, sub)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
        shown = row.get("status") or ""
        entry = active_jobs.get(job_id)
        if entry is not None and entry[0] == sub:
            fsm = entry[1].status.value
            if fsm in ("paused", "pausing", "cancelling"):
                shown = fsm
        return JobStatusResponse(job_id=job_id, status=shown)
```

`pause_job` and `resume_job`: if `active_jobs` has no controller for this caller, raise 409. Do not assign `controller.status`. Keep `request_pause` / `request_resume`.

`cancel_job`, after the cancelled update, when the row's `kind` is `ingest` and `params.path` is set:

```python
                path = (row.get("params") or {}).get("path")
                if path:
                    try:
                        os.unlink(path)
                    except OSError:
                        logger.exception("Job %s: could not delete the upload after cancel.", job_id)
```

A pending ingest has no local controller, so the existing `if local` branch does not run the pipeline. Do not add a `run` call.

- [x] **Step 4: Run the tests to verify they pass**

Run: `pytest tests/unit/test_job_status_row.py tests/unit/test_ingest_cancel.py tests/unit/test_job_endpoint_auth.py -v`

Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add recipeparser/adapters/jobs_api.py tests/unit/test_job_status_row.py
git commit -m "feat: answer job GET from the caller's row"
```

---

### Task 9: The documents match the queue

**Files:**
- Modify: `ARCHITECTURE.md` §10, the POST diagram at line 636 and the GET sentence at lines 648-651. Leave §12, which starts at line 684, unchanged.
- Modify: `README.md` line 285.
- Modify: `GEMINI.md` lines 140-145. Line 140 stays the heading `### API Flow (fire-and-forget)`. Line 144 stops saying the endpoint starts a `BackgroundTask`. Line 145 is a response shape and does not gain a registry or a 404.

**Interfaces:**
- Consumes: the behavior from Tasks 5-8.
- Produces: the three docs describe submit as inserting a pending row, and GET as the caller's row rather than the in-memory registry.

- [x] **Step 1: Write the failing check**

```bash
rg -n "BackgroundTask" ARCHITECTURE.md GEMINI.md
rg -n "in-memory job registry" README.md
rg -n "in-memory registry of running jobs" ARCHITECTURE.md
```

Expected before the edit: hits at `ARCHITECTURE.md:636`, `ARCHITECTURE.md:648`, `README.md:285`, and `GEMINI.md:144`.

- [x] **Step 2: Edit the three documents**

`ARCHITECTURE.md` diagram: the POST arm inserts `kind=ingest`, `status=pending`, `params`, and returns 202. A dispatcher later claims the row and runs the pipeline. Replace the GET sentence at 648-651 with: GET reads the caller's `ingestion_jobs` row; a missing row is 404; a paused controller in this process overlays `paused`, `pausing`, or `cancelling`.

`README.md` line 285 purpose cell: `The caller's ingestion_jobs row. Pause and resume are 409 until this process has claimed the job. Cayenne calls none of them.`

`GEMINI.md` line 144: `dispatcher claims the pending row, then read → extract → upload images → INSERT recipes → DONE`. Leave line 145's response shape as it is.

Do not edit `ARCHITECTURE.md` §12.

- [x] **Step 3: Re-run the check**

```bash
rg -n "in-memory registry of running jobs" ARCHITECTURE.md
rg -n "Over the in-memory job registry" README.md
```

Expected: no hits.

- [x] **Step 4: Commit**

```bash
git add ARCHITECTURE.md README.md GEMINI.md
git commit -m "docs: describe ingest submit as a pending row and GET as that row"
```

---

## Self-review

Spec section coverage:

| Spec | Task |
|---|---|
| §3 submit, params, posix path, 503, no `create_task` | 5 |
| §4 dispatcher, `to_thread` acquire, claim helper, missing file | 2, 3, 6 |
| §5 run-scoped `QuotaWait`, `wait_when`, chunked sleep, give-up | 1, 6 |
| §6 reaper drops `pending` | 7 |
| §7 GET, pause 409, cancel deletes the temp file | 8 |
| §8 module budgets, `gemini.py` untouched, docs | Global Constraints, 9 |
| §9 censuses | 5 (`create_task`), 6 (`stale_running`) |
| §10 out of scope | no task adds storage, a replica, a new status, or a running-ingest resume |

The shared `queue_job` insert, the shared 503 helper with recategorise, and a shared interrupted-payload builder are not in this plan. The spec keeps those as separate copies.
