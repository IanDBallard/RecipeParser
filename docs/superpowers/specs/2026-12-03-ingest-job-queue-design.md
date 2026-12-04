# Ingest job queue and quota deferral — design

Date: 2026-12-03
Status: Implemented — v4 (revised 2026-12-03), merged in [#230](https://github.com/IanDBallard/RecipeParser/pull/230) (`2b39d53`, 2026-12-04)

**Adversarial review:** v4 — 2026-12-03, verification pass over the v3 full run (BLOCKED; all blocking findings precision-class, absorbed and re-measured), user-approved (repo @ c124365fbbd801b110109445dd933336e314c826)
Scope: RecipeParser API (`adapters/ingest_api.py`, `adapters/ingest_jobs.py`,
`adapters/jobs_api.py`, `adapters/job_records.py`, `core/quota_wait.py`,
`core/job_signal.py`). Cayenne schema unchanged. `cy:supabase/migrations/013_recipe_edit_columns.sql`
lines 54-56 add the columns this design writes:

```sql
alter table ingestion_jobs
    add column kind   text  not null default 'ingest',
    add column params jsonb not null default '{}'::jsonb;
```

One Cayenne UI follow-up, no migration in this repository.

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
| D2 | Run cap | One process-wide `threading.Lock` (`heavy_slot`): ingest (the whole claimed job, including quota wait), regen, recategorise, facts, embed. Share-copy and maintenance do not take the slot. The ingest dispatcher acquires it with `await asyncio.to_thread(heavy_slot.acquire)`, never by calling `acquire()` on the event loop. Gemini workers call `acquire(False)` inside `run_once` (already on a worker thread). |
| D3 | Restart | Claim `pending` whose payload is still runnable (URL/text, or a file whose temp path exists). Do **not** reclaim stale `running` ingest (no cursor; a re-run would duplicate recipes). Liveness still interrupts abandoned `running` ingest. The ingest claim copies only RecatWorker's pending select + CAS on `id` and `status=pending`; it does not copy the stale-running select. |
| D4 | Daily quota | `IngestJobs.run` installs `QuotaWait` and clears it in `finally` (the CLI's per-run install, not a process-lifetime one). `wait` sleeps only when `wait_when()` is true: context unset, or `action == "import"`. Any other action raises `DailyQuotaExhaustedError` without sleeping. `gemini.py` is not edited. Status stays `running`. After 24 hours with no success, `DailyQuotaExhaustedError` as today. |
| D5 | Cook-visible wait | Queued = `pending` (same as recategorise). Quota wait = `running` plus `error_message` and `error_reason.code=quota_wait`. No new status, no new stage. |
| D6 | Control | GET reads the caller's row through `_owned_job_row`. Cancel of `pending` is a row write (claim CAS then fails). Pause/resume only once claimed. |
| D7 | Durability this spec does not add | No Supabase Storage for uploads. File bytes stay on this VM's temp path in `params`. Idempotency stays in-process. |

## 3. Submit

`POST /jobs` and `POST /jobs/file` live in `adapters/ingest_api.py`. They keep
auth, the AI gate, idempotency, reader selection, and the upload size rules.
They **do not** call `asyncio.create_task(ingest.run)` and **do not** call
`ingest.register` before a claim.

The upload is still copied to a temp file before the insert (readers take a
path). Then `JobRecords.create` inserts. A failed insert **raises**; the
endpoint maps it to HTTP 503 by copying the recategorise handler at
`jobs_api.py:197-205`. The `except` line is:

```python
except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: logged and raised as a 503  # fail-loud.quota-cancel-ok: a database insert raises neither
```

and the handler logs, then `raise HTTPException(...) from exc`. Quota and
cancel propagate (`config/architecture/ARCHITECTURE.md` lines 92-94):
"Re-raising as another type (`raise X from exc`) does not count: the caller's
`except JobCancelledError` would no longer match." The copy is legal because
it carries the same `fail-loud.quota-cancel-ok` reason: a database insert
raises neither error. Lines 98-100: "A handler around code that cannot raise
either error carries its reason: `# fail-loud.quota-cancel-ok: <reason>`."
Copying that handler into `ingest_api.py` adds its first broad handler: the
file is absent from `fail_loud_ratchet.json`. Fail-loud ratchet lines 57-58:
"A change that adds a broad handler on purpose raises that file's count in
the baseline itself, so the rise is visible in review." Removing
`JobRecords.create`'s swallow (`job_records.py:69`, baseline 5 at
`fail_loud_ratchet.json`) lowers that file's count; regenerate its baseline
in the same change. A 202 with no row is forbidden: the row is the queue.

If the insert fails after the temp file was created, delete the file. When no
Supabase client is configured, `create` still skips the insert (tests /
desktop), as today.

Insert sets `kind='ingest'` explicitly, `status='pending'`, `stage='IDLE'`,
and `params` (the existing `ingestion_jobs.params` jsonb; recategorise already
stores `category_ids` there, share-accept stores `share_id`):

| Submit | `params` |
|---|----------|
| URL | `{"url": "<https address>"}` |
| Pasted text | `{"text": "..."}`, optional `source_url` |
| File | `{"path": "<posix temp path>", "filename": "...", "reader": "pdf\|epub\|image\|paprika\|mela"}` |

File `path` is `Path(tmp_path).as_posix()` before JSON (POSIX paths: JSON
serialization uses forward slashes). `source_hint` is unchanged (URL,
filename). Exactly one of `url`, `text`, or `path` is present. Claim and
wait-field writes use `utc_timestamp()` (one clock).

Today `JobRecords.create` writes `source_hint` and `status=running` and does
not write `params` (`job_records.py:54-67`). `POST /jobs` passes
`source_hint=body.url or None` (`ingest_api.py:189`), so a URL is already on
the row and pasted text is not. The temp path lives only in the request
closure. `params` already stores recategorise `category_ids`
(`jobs_api.py:191`). The column is the one `cy:supabase/migrations/013_recipe_edit_columns.sql`
lines 54-56 add: `params jsonb not null default '{}'::jsonb`. This insert writes the runnable `url`, `text`, or `path`
there so the dispatcher rebuilds the read from the row. `source_hint` stays
the display hint.

## 4. Dispatcher and heavy slot

Lifespan in `api.py` starts a **separate asyncio task** from `run_workers`,
the same way it already starts ingest liveness (`api.py:195-197`). An ingest
can hold the slot for hours (cookbook plus quota wait); `run_workers` also
drives share-copy and maintenance, which must keep ticking. The extra
`create_task` is the only lifespan growth in `api.py`.

`heavy_slot` is a `threading.Lock` in a new small adapter module, imported by
`IngestJobs` and the four Gemini workers, so those workers do not import
`ingest_jobs.py` or `api.py` (the `jobs_api` / `job_records` pattern).

`run_workers` awaits each `Worker.run_once` through `asyncio.to_thread`
(`regen_worker.py:249`). A blocking `Lock.acquire()` on that event loop would
stall HTTP, liveness, and share/maintenance for the whole ingest, including
quota wait. The dispatcher therefore acquires off the loop:

`await asyncio.to_thread(heavy_slot.acquire)`

Release is `heavy_slot.release()` in a `finally` (non-blocking). Gemini
workers keep `heavy_slot.acquire(False)` around each `run_once`; if the lock
is taken they return 0 (idle). They never block on the lock.

**Claim helper.** RecatWorker and ShareWorker each copy the same pending CAS
(`recat_worker.py:217-238`, `share_worker.py:146-169`): select `kind` +
`status=pending`, oldest `created_at`, limit 1, then update `status=running`
matching `id` and `status=pending`. Extract that pending branch into one
helper parameterized by `kind` and optional extra update columns. RecatWorker,
ShareWorker, and the ingest dispatcher all call it. Recat's same update also
sets `stage=CATEGORIZING` (`recat_worker.py:237`); Share leaves `stage` as
queued IDLE (`share_worker.py:165-169`). Pass those extras in; do not hide
Recat's stage write inside a status-only helper. Recat's stale-running+cursor
reclaim, ShareWorker's cancelled-IDLE wind-down, and ingest's `heavy_slot`
plus `params.path` check stay in each worker.

**Dispatcher loop** (`IngestJobs`, not a new `ingest_worker.py`: that module
already owns `run`)

1. Poll for a `kind=ingest` row with `status=pending`, oldest `created_at`.
2. If none, `await asyncio.sleep` (same order of seconds as other workers'
   idle poll). Do not hold the lock.
3. `await asyncio.to_thread(heavy_slot.acquire)`.
4. Call the claim helper (`kind=ingest`). If the CAS loses (cancel won) or
   nothing is pending, release the lock and go to 1.
5. If `params.path` is set and the file is missing: finalize that row `error`
   with `INTERRUPTED_MESSAGE`, release the lock, go to 1. Other pending rows
   are untouched.
6. `ingest.register`, then `ingest.run` (build the read from `params`, then
   today's pipeline). `run` already enters `usage.attributed(user_id,
   "import", job_id)` (`ingest_jobs.py:310-311`).
7. Unregister, release the lock, go to 1.

Status stays `pending` until step 4 succeeds, so Cayenne does not show
`running` while the dispatcher is still waiting for a regen batch.

One dispatcher in this spec; CAS is still required so a later replica cannot
double-claim.

## 5. Quota wait

`IngestJobs.run` installs `QuotaWait` for the claimed run and clears it with
`quota_wait.install(None)` in a `finally`, including cancel and error, before
the dispatcher releases `heavy_slot`. That is the CLI's shape (`cli.py:238`
installs, `cli.py:248` clears in `finally`): one run, not the process
lifetime. `install` stores one process-wide policy (`quota_wait.py:105-113`).
A lifetime install would put the hours-long sleep on whatever Gemini caller
is inside `run_workers`' `asyncio.to_thread` (`regen_worker.py:249`), and
share and maintenance would stop ticking. Regen already releases its claim
and ends the poll on `DailyQuotaExhaustedError` (`regen_worker.py:151`).

`gemini.py` is recorded at 1948 lines and is not edited. `_with_backoff`
already calls `policy.wait` when a policy is installed and raises
`DailyQuotaExhaustedError` when `current()` is None (`gemini.py:411-414`).

`QuotaWait.__init__` already takes injectable `sleep` (`quota_wait.py:44`).
It gains `wait_when: Callable[[], bool] | None`. `None` means always wait:
the CLI sets no `usage.ai_context` (it never calls `usage.attributed`) and
leaves `wait_when` unset. The API passes a `wait_when` that reads
`usage.ai_context` (`usage.py:42`) and returns true only when that context
is unset or `action == "import"`. Any other action raises
`DailyQuotaExhaustedError` at once: no `on_pause`, no sleep. Picture,
search, and classify set their own actions, so they do not sleep on the
policy an ingest run has installed. On the server, `sleep` is a loop of
`job_signal.sleep(config.QUOTA_WAIT_CHUNK_SECS)` with that constant set to
30 (`job_signal.py:135-141`). Tuneable timeouts live in `config.py`
(`GEMINI.md`, Development Conventions, Configuration). `JobSignal.wait`
already touches before and after and raises `JobCancelledError` on cancel
(`job_signal.py:85-96`). A single `time.sleep` of hours would trip the
10-minute stall check and would delay cancel until the quota reset. Do not
add a second wait primitive.

`QuotaWait` stays I/O-free (`core/`; layer imports: core never imports
adapters). `wait_when`, `on_pause`, and `on_resume` are callables the API
passes in; `quota_wait.py` does not import `usage` or adapters. The
callbacks write the **currently claimed** ingest row. Job id comes from
`usage.ai_context` when `action == "import"` (`usage.py:42`,
`ingest_jobs.py:310`). Do not add a third ContextVar. Recat also sets a
`job_id`; the wait-field writes run only for `action == "import"`, which
`wait_when` already requires before `on_pause`. A failed write is logged
and must not abort the wait (same as the CLI's `on_pause` handler at
`quota_wait.py:85-88`). Do not add a new broad `except` in `quota_wait.py`
(its fail-loud baseline stays 1). The module docstring (`quota_wait.py:11-12`)
and `install`'s docstring (`quota_wait.py:106`) currently say the server
never installs a policy; both are updated to the per-run install.

`QuotaWait` grows an `on_resume` callback analogous to `on_pause`.
`succeeded()` (`quota_wait.py:93-99`) invokes it after clearing episode
state. The CLI may pass `on_resume=None`.

`on_pause(delay)`:

- `error_message`: `"Waiting for the daily AI quota. It resets in about {duration}."`
  (`_duration` from `exceptions.py`, same helper as the stop sentence).
- `error_reason`: `{"code": "quota_wait", "retry_after_secs": <int>}`.
- `status`, `stage`, `progress_pct` unchanged.

`on_resume()`: **clear** `error_message` and `error_reason`. Gemini already
calls `policy.succeeded()` after a successful call.

Cancel during wait: `job_signal.sleep` raises `JobCancelledError`; the
existing cancel path (row `cancelled` + signal) still wins.

Give-up: after `GIVE_UP_SECS` (24 h) with no success, `DailyQuotaExhaustedError`.
That job ends `error` with the existing used-up sentence. Other rows stay
`pending`. The next claim waits again if the quota is still spent.

The heavy slot stays held for the wait.

## 6. Liveness

`reap_stale_ingests` matches `kind=ingest` and `status=running` only. **Pending
ingest is not a dead process**; it is the queue. It needs no heartbeat.

A claimed job stays in the process registries. Quota-wait chunks keep
`JobSignal` active, so the stall check does not fire. Paused jobs remain
`signal is None` in the liveness view (unchanged).

Abandoned `running` ingest (process gone, lease expired) still ends with
`INTERRUPTED_MESSAGE`. That row is never claimed again.

On boot, the dispatcher claims leftover **pending** rows (D3). It does not
look for leftover `running` ingest.

## 7. Control endpoints

### GET `/jobs/{id}`

`get_job_status` calls `_owned_job_row` (`jobs_api.py:70-90`): select the
caller's `ingestion_jobs` row by `id` and `user_id` (404, never 403). Widen
the select if `status` is not enough. Do not add a second owner-scoped
select.

`JobStatusResponse.status` is the **table** value: `pending`, `running`,
`done`, `error`, `cancelled`. If this process holds a controller and it is
`paused`, `pausing`, or `cancelling`, overlay that FSM value after the row
read so pause is still visible on GET.

A queued job must not 404. PowerSync remains the app's live path; GET must
match the row the app already syncs.

The GET-from-registry contract this replaces is `ARCHITECTURE.md` lines
648-651: "`GET /jobs/{job_id}` answers from the in-memory registry of running
jobs (`JobStatusResponse`): `status` is the pipeline controller's state, and
a job that has finished, or is not the caller's, is a 404." `README.md` line
285: "`GET /jobs/{job_id}`, `POST /jobs/{job_id}/pause`, `POST
/jobs/{job_id}/resume` | Over the in-memory job registry; Cayenne calls none
of them." `ARCHITECTURE.md` line 645 is the §10 diagram's
`GET /jobs/{job_id}  →  { job_id, status }`, not that contract. `GEMINI.md`
line 140 is the heading `### API Flow (fire-and-forget)`. Line 144 is that
diagram's `BackgroundTask`. Line 145 is
`GET /jobs/{job_id}  →  { status, stage, progress_pct, recipe_count, error }`
and does not name the registry or a 404.

Pause still goes through `PipelineController.request_pause` /
`transition` (`fsm.py:213`). The endpoint does not assign
`controller.status`.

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

## 8. Modules and mandates

Module size (`config/architecture/ARCHITECTURE.md` § Module size): a module
recorded in `config/architecture/module_size_ratchet.json` may not grow; no
other module under `recipeparser/` may cross 1,000 lines. After 9.55.11 the
recorded modules are `gemini.py` and `core/measure_facts.py`. These counts
are the ratchet's `line_count` (byte newlines):

| Module | Lines now | This change |
|---|---|---|
| `adapters/api.py` | 600 | Lifespan starts the dispatcher task (the liveness pattern). Stays under 1,000. |
| `adapters/ingest_api.py` | 289 | Submit writes pending+params; drops `create_task` / `register`. Stays under 1,000. |
| `adapters/ingest_jobs.py` | 429 | Dispatcher loop, claim, lock, and the run-scoped `QuotaWait` install/clear. Stays under 1,000. No new `ingest_worker.py`. |
| `adapters/jobs_api.py` | 311 | GET via `_owned_job_row`. Stays under 1,000. |
| `core/quota_wait.py` | 113 | `on_resume` and `wait_when`; `succeeded()` calls `on_resume`. Stays under 1,000. `gemini.py` is not edited. |

| Piece | Where |
|---|---|
| `heavy_slot` | New small adapter module, imported by the dispatcher and the four Gemini workers |
| Pending claim helper | New small adapter function, parameterized by `kind`; Recat, Share, and ingest call it |
| Dispatcher | `IngestJobs` in `adapters/ingest_jobs.py`, started from API lifespan. Class cohesion says a class that mixes orchestration and I/O should be split; this loop only claims and calls `run`, which already lives on `IngestJobs`. No second module. |
| Row insert | `JobRecords.create`: `pending`, `kind=ingest`, `params`; raise on failure. The swallow at `job_records.py:69` goes away and that file's fail-loud baseline falls. The 503 handler added on `ingest_api.py` copies `jobs_api.py:197`: `except Exception` logs and raises `HTTPException` from the insert error, with `fail-loud.bare-except-ok` and `fail-loud.quota-cancel-ok` (a database insert raises neither). `config/architecture/ARCHITECTURE.md` lines 92-94 say re-raising as another type does not count; lines 98-100 require that marker when the code cannot raise either error. The new handler raises `ingest_api.py`'s fail-loud baseline. |
| `QuotaWait` on a claimed ingest | `IngestJobs.run` installs and clears in `finally`. `wait_when` is true only for an unset context or `action == "import"`. `sleep` loops `job_signal.sleep(QUOTA_WAIT_CHUNK_SECS)`. `on_pause` / `on_resume` write and clear the wait fields. No I/O in `core/quota_wait.py`. |
| Liveness | `reap_stale_ingests`: drop `pending` from the status filter |
| Control | `jobs_api.py`: GET from `_owned_job_row`; pause 409 if not claimed |
| Adapter contracts | POST fire-and-forget: `ARCHITECTURE.md` §10 line 636 (`BackgroundTask`) and line 645 (`GET /jobs/{job_id}  →  { job_id, status }`, the diagram shape). `GEMINI.md` line 140 is the heading `### API Flow (fire-and-forget)`; line 144 is that diagram's `BackgroundTask`. GET-from-registry: `ARCHITECTURE.md` §10 lines 648-651 ("answers from the in-memory registry of running jobs"; a finished job is 404) and `README.md` line 285 ("Over the in-memory job registry") only. `GEMINI.md` line 145 states `{ status, stage, progress_pct, recipe_count, error }` and does not name the registry or a 404. |
| Ingestion job status | `ARCHITECTURE.md` §12 starts at line 684 and describes the PowerSync observer. It does not mention GET. No GET edit there. |

`RecipePipeline` and the readers do not change. Gemini's daily-quota branch
already defers to `quota_wait.current()` and is not edited.

## 9. Tests

- Submit writes `kind=ingest`, `pending`, `params` with posix `path`; 202;
  pipeline is not started; `register` is not called. Insert failure is 503;
  temp file is deleted.
- A second job stays `pending` until the first finalizes or is cancelled.
  FIFO is `created_at`.
- Dispatcher acquires `heavy_slot` via `asyncio.to_thread` and holds it for
  the whole run including quota wait; regen/recat/facts/embed skip that poll;
  share/maintenance still tick (their `run_once` still runs).
- Quota, ingest only: the run installs `QuotaWait` and clears it in `finally`;
  wait sentence and `error_reason.code=quota_wait`; `job_signal.sleep` of
  `QUOTA_WAIT_CHUNK_SECS`; success clears both fields via `on_resume`; cancel
  during wait ends `cancelled`; 24 h give-up still `error` with the used-up
  sentence. A daily-quota 429 in regen, recat, facts, embed, picture, search,
  or classify raises `DailyQuotaExhaustedError` and does not sleep, including
  while an ingest policy is installed. The CLI, with `wait_when` left `None`,
  still waits.
- Reaper does not end `pending` ingest. Stale `running` ingest is interrupted
  and never re-run. Ingest claim does not select stale `running`.
- Restart: pending URL/text is claimed; pending file whose path is gone gets
  `INTERRUPTED_MESSAGE` and the queue continues.
- GET a `pending` job from `_owned_job_row`. Cancel pending does not run the
  pipeline and deletes the temp file.
- Pause on `pending` is 409.

Existing "the server never waits for the quota" ingest tests are reversed:
with the policy installed for that run, the ingest job waits. Tests that a
regen, recat, facts, or embed poll raises `DailyQuotaExhaustedError` stay.

Census for the fire-and-forget start this design removes (re-run before the
deletion task):

```
rg -n "create_task" recipeparser/adapters/ingest_api.py
```

Known sites today: `ingest_api.py:190` and `ingest_api.py:281`. Expect zero
after submit no longer starts the pipeline.

Census for ingest reclaim of stale `running` (must stay zero):

```
rg -n "kind.?=.?ingest" recipeparser/adapters -g "*claim*"
rg -n "stale_running" recipeparser/adapters/ingest_jobs.py
```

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
