# Ingest job queue and quota deferral — design

Date: 2026-12-03
Status: Draft (brainstormed 2026-12-03; awaiting spec review)
Scope: RecipeParser API (`adapters/`, `core/quota_wait.py`, `core/job_signal.py`). Cayenne schema unchanged (`ingestion_jobs.kind` default `ingest`, `params jsonb` already exist, migration 013). One Cayenne UI follow-up, no migration.

## 1. Problem

The API accepts every ingest with 202 and starts it immediately in the same
process. Two overlapping cookbooks (each a `RecipePipeline` with four Gemini
threads) plus regen/recat/facts/embed share one ~2 GB VM. That overlap has
already OOM-killed the process; liveness then marks in-flight imports
interrupted. Concurrent submits are the failure; dropping them is not allowed.

A second abort is policy, not load: Gemini's daily quota raises
`DailyQuotaExhaustedError` at once on the server (the CLI waits). The job ends
`error` even though later chunks would succeed after the reset, and any jobs
that would have been next are not protected from the same stop.

The goal is **controlled load handling without disruption**: accept every
well-formed job, run one heavy job at a time, buffer the rest in Postgres, and
wait out a daily quota in the running job instead of ending it. A deploy or
crash may still interrupt a job that had already been claimed (`running`).
Resume-after-restart for file uploads is out of scope.

## 2. Decisions

| # | Decision | Chosen |
|---|----------|--------|
| D1 | Queue of record | `ingestion_jobs` rows. Submit inserts `kind=ingest`, `status=pending`, `params`; 202. The pipeline starts only after a claim. |
| D2 | Run cap | One process-wide heavy slot: ingest (the whole claimed job, including quota wait), regen, recategorise, facts, embed. Share-copy and maintenance do not take the slot. |
| D3 | Restart | Claim `pending` whose payload is still runnable (URL/text, or a file whose temp path exists). Do **not** reclaim stale `running` ingest (no cursor; a re-run would duplicate recipes). Liveness still interrupts abandoned `running` ingest. |
| D4 | Daily quota | Install `QuotaWait` on the API (CLI-style). Status stays `running`. After 24 hours with no success, `DailyQuotaExhaustedError` as today. |
| D5 | Cook-visible wait | Queued = `pending` (same as recategorise). Quota wait = `running` plus `error_message` and `error_reason.code=quota_wait`. No new status, no new stage. |
| D6 | Control | GET reads the row. Cancel of `pending` is a row write (claim CAS then fails). Pause/resume only once claimed. |
| D7 | Durability this spec does not add | No Supabase Storage for uploads. File bytes stay on this VM's temp path in `params`. Idempotency stays in-process. |

## 3. Submit

`POST /jobs` and `POST /jobs/file` keep auth, the AI gate, idempotency, reader
selection, and the upload size rules. They **do not** call
`asyncio.create_task(_run_ingestion_job)` and **do not** register
`_active_jobs`.

The upload is still copied to a temp file before the insert (readers take a
path). Then `JobRecords.create` inserts, and a failed insert is **raised as
503** (the recategorise contract). A 202 with no row is forbidden: the row is
the queue. If the insert fails after the temp file was created, delete the
file.

Insert sets `kind='ingest'` explicitly, `status='pending'`, `stage='IDLE'`,
and `params`:

| Submit | `params` |
|---|---|
| URL | `{"url": "<https address>"}` |
| Pasted text | `{"text": "..."}`, optional `source_url` |
| File | `{"path": "<temp path>", "filename": "...", "reader": "pdf\|epub\|image\|paprika\|mela"}` |

`source_hint` is unchanged (URL, filename). Exactly one of `url`, `text`, or
`path` is present.

## 4. Dispatcher and heavy slot

Lifespan starts a **separate asyncio task** from `run_workers`. An ingest can
hold the slot for hours (cookbook plus quota wait); `run_workers` also drives
share-copy and maintenance, which must keep ticking.

`heavy_slot` is a `threading.Lock`, owned in a small adapter module so
`api.py` is not imported by workers (the `jobs_api` / `job_records` pattern).

**Dispatcher loop**

1. Poll for a `kind=ingest` row with `status=pending`, oldest `created_at`.
2. If none, sleep (same order of seconds as other workers' idle poll).
3. Acquire `heavy_slot` **blocking**.
4. Compare-and-swap `pending` → `running` (recat's claim: update must match
   `id` and `status=pending`). If the CAS loses (cancel won), release the lock
   and go to 1.
5. If `params.path` is set and the file is missing: finalize that row `error`
   with `INTERRUPTED_MESSAGE`, release the lock, go to 1. Other pending rows
   are untouched.
6. Register `_active_jobs` / `_job_signals`, run today's
   `_run_ingestion_job` (read from `params`, then the pipeline).
7. Unregister, release the lock, go to 1.

**Gemini workers** (Regen, Recat, Facts, Embed): `heavy_slot.acquire(False)`
around each `run_once`. If the lock is taken, return 0 (idle). They never
block on the lock, so the dispatcher is next in line when a batch finishes.

Status stays `pending` until step 4 succeeds, so Cayenne does not show
`running` while the dispatcher is still waiting for a regen batch.

One dispatcher in this spec; CAS is still required so a later replica cannot
double-claim.

## 5. Quota wait

Lifespan installs `quota_wait.QuotaWait` (the CLI already does; the server
has been `None` so a hours-long sleep would look dead to liveness).

When `_with_backoff` sees a daily-quota 429, it calls `policy.wait` instead of
raising. `wait`'s `sleep` on the server is **chunked** (~30 s): each chunk
calls `job_signal.touch()` and `job_signal.checkpoint()`. A single
`time.sleep` of hours would trip the 10-minute stall check and would delay
cancel until the quota reset.

`QuotaWait` stays I/O-free (`core/`). The API installs it with two callbacks
that write the **currently claimed** ingest row (job id from a ContextVar the
dispatcher sets around the run). A failed write is logged and must not abort
the wait (same as the CLI's `on_pause`).

`on_pause(delay)`:

- `error_message`: `"Waiting for the daily AI quota. It resets in about {duration}."`
  (`_duration` from `exceptions.py`, same helper as the stop sentence).
- `error_reason`: `{"code": "quota_wait", "retry_after_secs": <int>}`.
- `status`, `stage`, `progress_pct` unchanged.

`on_resume()`: **clear** `error_message` and `error_reason`. Gemini already
calls `policy.succeeded()` after a successful call; `succeeded()` invokes
`on_resume` the way `wait()` invokes `on_pause`. The CLI may pass `on_resume=None`.

Cancel during wait: `checkpoint()` raises `JobCancelledError`; the existing
cancel path (row `cancelled` + signal) still wins.

Give-up: after `GIVE_UP_SECS` (24 h) with no success, `DailyQuotaExhaustedError`.
That job ends `error` with the existing used-up sentence. Other rows stay
`pending`. The next claim waits again if the quota is still spent.

The heavy slot stays held for the wait.

## 6. Liveness

`reap_stale_ingests` matches `kind=ingest` and `status=running` only. **Pending
ingest is not a dead process**; it is the queue. It needs no heartbeat.

A claimed job stays in `_active_jobs`. Quota-wait chunks keep `JobSignal`
active, so the stall check does not fire. Paused jobs remain `signal is None`
in the liveness view (unchanged).

Abandoned `running` ingest (process gone, lease expired) still ends with
`INTERRUPTED_MESSAGE`. That row is never claimed again.

On boot, the dispatcher claims leftover **pending** rows (D3). It does not
look for leftover `running` ingest.

## 7. Control endpoints

### GET `/jobs/{id}`

Read the caller's row (404, never 403). `JobStatusResponse.status` is the
**table** value: `pending`, `running`, `done`, `error`, `cancelled`. If this
process holds a controller and it is `paused`, `pausing`, or `cancelling`,
return that FSM value instead so pause is still visible on GET.

A queued job must not 404. PowerSync remains the app's live path; GET must
match the row the app already syncs.

### Cancel

Unchanged as source of truth: write `status=cancelled` while `pending` or
`running`. Then:

- **Pending ingest:** claim CAS fails. Delete `params.path` if present.
- **Running ingest:** set `JobSignal` (and the controller once it has left
  IDLE), including during a quota-wait chunk.

Terminal rows still 409.

### Pause / resume

409 unless this process holds a controller (the job has been claimed). Pause
on `pending` is 409. Pause is **not** a new database status; the row stays
`running`. Liveness already treats a paused claimed job as not stalled.

## 8. Modules

| Piece | Where |
|---|---|
| `heavy_slot` | New small adapter module, imported by the dispatcher and the four Gemini workers |
| Dispatcher | `adapters/ingest_worker.py` (claim, payload check, run, lock), started from API lifespan |
| Row insert | `JobRecords.create`: `pending`, `kind=ingest`, `params`; raise on failure |
| `QuotaWait` on the server | Lifespan `install`; chunked `sleep`; `on_pause` / `on_resume` write and clear the wait fields (no I/O in `core/quota_wait.py`) |
| Liveness | `reap_stale_ingests`: drop `pending` from the status filter |
| Control | `jobs_api.py`: GET from the row; pause 409 if not claimed |

`RecipePipeline` and the readers do not change. Gemini's daily-quota branch
already defers to `quota_wait.current()`.

## 9. Tests

- Submit writes `kind=ingest`, `pending`, `params`; 202; pipeline is not
  started. Insert failure is 503; temp file is deleted.
- A second job stays `pending` until the first finalizes or is cancelled.
  FIFO is `created_at`.
- Dispatcher holds `heavy_slot` for the whole run including quota wait;
  regen/recat/facts/embed skip that poll; share/maintenance still tick.
- Quota: wait sentence and `error_reason.code=quota_wait`; signal touched
  each sleep chunk; success clears both fields; cancel during wait ends
  `cancelled`; 24 h give-up still `error` with the used-up sentence.
- Reaper does not end `pending` ingest. Stale `running` ingest is interrupted
  and never re-run.
- Restart: pending URL/text is claimed; pending file whose path is gone gets
  `INTERRUPTED_MESSAGE` and the queue continues.
- GET a `pending` job from the row. Cancel pending does not run the pipeline
  and deletes the temp file.
- Pause on `pending` is 409.

Existing "the server never waits for the quota" ingest tests are reversed:
with the policy installed, the job waits.

## 10. Out of scope

- Supabase Storage for uploads; extra uvicorn workers; a second replica.
- A new `ingestion_jobs.status` or `stage` value (no Cayenne migration).
- Changing the recipe-cap abort (still stops the run at the cap).
- Making `IdempotencyCache` or search/embed rate windows cluster-wide.
- Re-running a `running` ingest after a crash.

**Cayenne follow-up (not this PR):** if the app only shows `error_message`
when `status` is `error` or `cancelled`, a quota wait is invisible except as
frozen progress. Teach it `error_reason.code == quota_wait` on a `running`
row. Frozen progress alone must not look like a hang.

## 11. What still aborts (allowed)

| Event | Outcome |
|---|---|
| Cook cancel | `cancelled` |
| Unreadable input, blocked site, missing categories | `error` as today |
| Recipe beta cap | stop as today |
| Hung claimed job (no signal for 10 min) | `STALLED_MESSAGE` |
| Abandoned `running` (process gone) | `INTERRUPTED_MESSAGE` |
| Quota still spent after 24 h | `DailyQuotaExhaustedError` |
| Pending file whose path is gone | `INTERRUPTED_MESSAGE` on that row only |
