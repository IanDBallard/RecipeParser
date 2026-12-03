# Adversarial design review — full detail

Spec: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md` @ `e9365675702564fd89d6799c7c6f8cdc988352e9`
Kinds: defect, feature
Outcome: **BLOCKED**
Claims: 37 · Reviewers: 4 · Converged: 0

## Blocking reasons

- load-bearing claim C24 (mandate) is UNPROVEN: Module size (config/architecture/ARCHITECTURE.md:62-65) records recipeparser/adapters/api.py at 1307 lines and forbids growth. The spec puts the dispatcher in adapters/ingest_worker.py and the lock in a new module so workers do not import api.py, but it never names the ratchet or shows a line budget. Lifespan still starts the dispatcher from api.py, and _run_ingestion_job still lives there, so non-growth is not established.
- [hardening] The dispatcher is specified as an asyncio task that blocking-acquires a threading.Lock, but Gemini run_once already runs in worker threads via asyncio.to_thread; a blocking acquire on the event loop stalls HTTP, liveness, and share/maintenance while a worker holds the slot. (recipeparser/adapters/regen_worker.py:249)

## Absorptions

- PARTIAL_OVERLAP: 'ingest dispatcher' shares responsibility 'claim a pending ingestion_jobs row via compare-and-swap on id+status=pending' with recipeparser/adapters/recat_worker.py:217 — Extract one claim helper parameterized by kind (select pending oldest created_at, CAS pending to running on id+status). RecatWorker, ShareWorker, and the ingest dispatcher all call it. Recat's stale-running+cursor reclaim, ShareWorker's cancelled-IDLE wind-down, and ingest's heavy_slot plus params.path check stay in each worker.
- SUBSUMED: 'params payload' shares responsibility "persist a queued job's run inputs on ingestion_jobs.params" with recipeparser/adapters/jobs_api.py:191 — Write ingest url/text/path into the existing params jsonb. Recategorise already stores category_ids (and later cursor) there; share_accept stores share_id. Do not add a sibling payload column or table.
- PARTIAL_OVERLAP: 'QuotaWait on server' shares responsibility "keep a claimed job's JobSignal alive and cancellable during a long sleep" with recipeparser/core/job_signal.py:135 — Inject QuotaWait.sleep as a loop of job_signal.sleep(~30s). job_signal.sleep already touches and wakes on cancel; a hours-long single wait would stall liveness because it only touches at start and end. Do not add a second wait primitive that reimplements Event.wait plus touch.
- PARTIAL_OVERLAP: 'QuotaWait on server' shares responsibility 'identify the currently claimed ingest job from worker threads for on_pause/on_resume row writes' with recipeparser/usage.py:42 — Read usage.ai_context.job_id (action==import) inside the callbacks. _run_ingestion_job already enters usage.attributed(user_id, import, job_id) with job_signal.active. Do not add a third ContextVar. Recat also sets a job_id; gate writes on action==import if quota_wait fields are ingest-only.
- IDENTICAL: 'GET-from-row' shares responsibility "read the caller's ingestion_jobs row by id and user_id (404 never 403)" with recipeparser/adapters/jobs_api.py:70 — GET calls _owned_job_row (widen the select if status/kind is not enough). Do not add a second owner-scoped select. Overlay paused/pausing/cancelling from the local controller after the row read.

## refuter

### Claim verdicts

#### C1 — SURVIVED
- evidence: `recipeparser/adapters/api.py:999-1067 and :1124-1158; recipeparser/adapters/job_records.py:54-57`
- reasoning: POST /jobs and POST /jobs/file call _register_job (writes _active_jobs) then JobRecords.create then asyncio.create_task(_run_ingestion_job). Create inserts status=running. There is no pending row and no ingest claim CAS (unlike RecatWorker._claim).

#### C2 — SURVIVED
- evidence: `recipeparser/adapters/job_records.py:54-82`
- reasoning: The insert dict sets status=running and source_hint and does not name kind or params. The except logs at ERROR and returns; it does not re-raise.

#### C3 — SURVIVED
- evidence: `recipeparser/gemini.py:409-413; recipeparser/adapters/cli.py:237-238; tests/unit/test_daily_quota.py:151-159`
- reasoning: Production quota_wait.install is only in the CLI. gemini._with_backoff raises DailyQuotaExhaustedError when daily_quota_retry_after is set and quota_wait.current() is None. api.py lifespan never installs a policy.

#### C4 — SURVIVED
- evidence: `recipeparser/gemini.py:392-394; recipeparser/adapters/cli.py:237-238; tests/unit/test_daily_quota.py:7-10; recipeparser/core/quota_wait.py:11-12`
- reasoning: Independent of the spec citation, gemini, the CLI, and the daily-quota tests all state the server never installs QuotaWait so a hours-long sleep is not used there. quota_wait.py names Cayenne F-426 for that choice.

#### C5 — SURVIVED
- evidence: `recipeparser/adapters/ingest_liveness.py:102-118; tests/unit/test_ingest_liveness.py:73-76`
- reasoning: reap_stale_ingests updates kind=ingest rows with status in pending or running and updated_at older than LEASE_MINUTES, writing INTERRUPTED_MESSAGE.

#### C6 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:40-62 and :217-228; recipeparser/adapters/api.py:941-943; tests/test_api.py:712-714; recipeparser/adapters/jobs_api.py:179-196`
- reasoning: GET /jobs/{id} uses only _owned_controller on the in-process active_jobs dict and 404s when the id is missing. Finished ingest is popped from that dict; recategorize pending jobs exist only as rows and are never registered.

#### C7 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:217-248 and :399-406; tests/unit/test_recat_worker.py:356-371 and :593-605`
- reasoning: _claim selects the oldest pending kind=recategorize row and CAS-updates it to running. If none, it reclaims a stale running recategorize row (updated_at past the lease) with a second CAS on id, status, and updated_at.

#### C8 — SURVIVED
- evidence: `docs/superpowers/plans/2026-09-13-recategorise-endpoint.md:26; docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:421-422 and :459-461; recipeparser/adapters/job_records.py:54-67`
- reasoning: This repo documents Cayenne migration 013 as kind default ingest and params jsonb default {}. The current ingest insert still names neither column, so the documented default path still holds here without a live database.

#### C9 — SURVIVED
- evidence: `recipeparser/core/pipeline.py:48 and :129; recipeparser/adapters/api.py:865-874`
- reasoning: MAX_CONCURRENT_API_CALLS is 4 and RecipePipeline.__init__ defaults concurrency to it. The API constructs RecipePipeline without passing concurrency, so that default applies.

#### C10 — SURVIVED
- evidence: `tests/unit/test_daily_quota.py:69; recipeparser/adapters/cli.py:238; recipeparser/core/quota_wait.py:37-52 and :93-99`
- reasoning: QuotaWait is constructed with an injectable sleep in tests and with on_pause in the CLI. __init__ has no on_resume; succeeded() only clears episode state and invokes no resume callback.

#### C11 — SURVIVED
- evidence: `recipeparser/adapters/idempotency.py:8-11 and :50-55; tests/unit/test_idempotency.py:12-31`
- reasoning: IdempotencyCache stores keys in an in-process OrderedDict behind a thread lock. No external store is used; a restart clears the map.

#### C12 — SURVIVED
- evidence: `recipeparser/adapters/api.py:1104-1151`
- reasoning: POST /jobs/file copies the upload to tempfile.NamedTemporaryFile before create_task. The job reads that local path and unlinks it. This path does not put the uploaded file in Supabase Storage.

#### C13 — SURVIVED
- evidence: `recipeparser/adapters/api.py:842-843; recipeparser/adapters/job_sink.py:97-105; recipeparser/core/pipeline.py:373-374; tests/unit/test_job_sink.py:411-421; tests/unit/test_ingestion_endpoints.py:245-250; docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:217`
- reasoning: The ingest job wires consume_recipe and on_cap=controller.request_cancel. A refused consume sets cap_reached, calls on_cap, and the pipeline loop stops on cancel. The spec lists this abort as out of scope.

#### C14 — SURVIVED
- evidence: `recipeparser/adapters/api.py:203-227, :1063, and :1155; recipeparser/adapters/ingest_liveness.py:1-21 and :102-118`
- reasoning: Each ingest is create_task'd in the same API process that starts RegenWorker, RecatWorker, FactsWorker, and EmbedWorker. No current ingest run cap or heavy_slot exists. Overlap is unconstrained; liveness then ends stale running ingest rows with INTERRUPTED_MESSAGE.

#### C15 — SURVIVED
- evidence: `recipeparser/gemini.py:409-414; recipeparser/adapters/cli.py:237-238; tests/unit/test_daily_quota.py:151-159`
- reasoning: With no installed policy, _with_backoff raises DailyQuotaExhaustedError on a daily-quota 429. The CLI installs QuotaWait and waits. That missing API install is the branch that ends the ingest instead of waiting.

#### C16 — SURVIVED
- evidence: `recipeparser/adapters/job_records.py:34-67; recipeparser/adapters/api.py:1002-1067 and :1107-1158`
- reasoning: create persists source_hint only (no url, text, or path). The runnable payload is closed over by _read: body.url/text for POST /jobs, tmp_path for POST /jobs/file. The row cannot be claimed and rerun from stored params today.

#### C17 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:41-43; recipeparser/adapters/api.py:999-1067 and :1124-1158`
- reasoning: The spec says submit will not asyncio.create_task the pipeline and will not register _active_jobs before a claim. The current endpoints do both; that is the fire-and-forget start being removed.

#### C18 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:135-136; recipeparser/adapters/ingest_liveness.py:113-114; tests/unit/test_ingest_liveness.py:75-76`
- reasoning: The spec narrows reap_stale_ingests to status=running only so pending ingest is not treated as a dead process. The current filter is pending or running.

### Unanchored findings


### Looked for but did not find

- quota_wait.install in recipeparser/adapters/api.py lifespan or any API adapter besides cli.py and tests
- on_resume parameter or callback on QuotaWait in recipeparser/core/quota_wait.py
- kind or params keys in the JobRecords.create insert dict at recipeparser/adapters/job_records.py:54-67
- a pending-to-running claim CAS on POST /jobs or POST /jobs/file in recipeparser/adapters/api.py
- recipeparser/adapters/ingest_worker.py (proposed; absent as designed)
- a heavy_slot or other ingest run-cap lock in current recipeparser/adapters/
- tests asserting JobRecords.create payload includes kind or params

## compliance

### Claim verdicts

#### C20 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:22`
- reasoning: Layer imports (config/architecture/ARCHITECTURE.md:184) forbids core importing adapters. QuotaWait today imports only recipeparser.exceptions. The spec keeps wait I/O-free and puts job-row writes on injected on_pause/on_resume callbacks (the existing on_pause slot at quota_wait.py:45), so core still never imports adapters.

#### C21 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:202`
- reasoning: Fail loud (config/architecture/ARCHITECTURE.md:35) forbids a swallowed failure. Recategorise already logs an insert failure and raises HTTP 503 (jobs_api.py:197-205). The spec copies that contract for ingest and forbids a 202 with no row, replacing today's log-and-continue in JobRecords.create (job_records.py:45-46).

#### C22 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:125`
- reasoning: Quota and cancel propagate (config/architecture/ARCHITECTURE.md:75-79) requires JobCancelledError to pass through. checkpoint() raises it (job_signal.py:119-125). The spec puts checkpoint on wait's sleep chunks; QuotaWait's only except Exception wraps on_pause, and _sleep runs after that handler (quota_wait.py:89-91). DailyQuotaExhaustedError already raises from wait() after 24h (quota_wait.py:73).

#### C23 — SURVIVED
- evidence: `recipeparser/core/fsm.py:215`
- reasoning: State machines (config/architecture/ARCHITECTURE.md:225-227) allow PipelineController.status assignment only inside transition(). request_pause() is that path (fsm.py:215). Today's pause endpoint calls it (jobs_api.py:238). The spec only adds 409 when this process holds no controller; it does not assign controller.status.

#### C24 — UNPROVEN
- evidence: `config/architecture/module_size_ratchet.json:3`
- reasoning: Module size (config/architecture/ARCHITECTURE.md:62-65) records recipeparser/adapters/api.py at 1307 lines and forbids growth. The spec puts the dispatcher in adapters/ingest_worker.py and the lock in a new module so workers do not import api.py, but it never names the ratchet or shows a line budget. Lifespan still starts the dispatcher from api.py, and _run_ingestion_job still lives there, so non-growth is not established.

### Unanchored findings

- **important**: File submit persists a VM temp path into JSON params without requiring Path.as_posix(), which POSIX paths mandates for YAML/JSON serialization.
  - evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:58`

### Looked for but did not find

- Measure facts: no also_* fields, prompts, or facts-worker changes
- No shims: no compatibility re-exports or hasattr probes
- Build artifacts: no dist/ or build/ output
- Model SDK owners: no new google.genai or anthropic imports
- Class cohesion: lock is a separate module; QuotaWait stays wait-policy with injected callbacks
- GEMINI.md Provider Interface: doctrine says that convention was never built and must not be cited as a rule

### Unstated mandates

- Fail loud — ingest insert, GET-from-row, and quota-wait row writes; the spec never names the section
- Fail-loud ratchet — swallowing on_resume write failures would add a broad except in quota_wait.py (baseline count 1)
- Module size — api.py is recorded at 1307 lines; the spec never names the ratchet
- Quota and cancel propagate — cancel during wait must pass through; the spec never names the section
- POSIX paths — file submit persists params.path as JSON
- Layer imports — QuotaWait stays in core/; the spec never names the section
- One clock — claim and wait-field writes need utc_timestamp
- State machines — pause still uses the controller; the spec never names the section
- ARCHITECTURE.md §12 Ingestion Job Status — GET-from-row and quota_wait on a running row replace the in-memory GET contract
- ARCHITECTURE.md §10 Adapter Contracts — POST /jobs is no longer a fire-and-forget BackgroundTask at submit
- Cross-repository rules — cites Cayenne migration 013 and a UI follow-up without a cy: path or quoted Cayenne rule

## sweeper

### Claim verdicts

#### C25 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:217 recipeparser/adapters/share_worker.py:146 recipeparser/adapters/job_records.py:57`
- reasoning: The nearest ingestion_jobs queue shape is RecatWorker._claim: select kind+status=pending, order created_at, limit 1, then update status=running matching id and status=pending. ShareWorker copies that same CAS (kind=share_accept). Regen/facts/embed claim recipes via RPCs, not ingestion_jobs, so they are not nearer. No asyncio.Queue (or other in-memory job queue) exists for ingest; JobRecords.create today inserts status=running with no kind/params, which is the fire-immediately path the design will move onto pending+CAS. The design uses that table shape rather than a new queue table. It does copy the CAS into a third module instead of a shared helper (see relationships).

#### C26 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238 recipeparser/gemini.py:411 recipeparser/core/quota_wait.py:105`
- reasoning: QuotaWait is the only waiter class. The CLI already installs it for a run; gemini._with_backoff already calls quota_wait.current() and waits when a policy is present, else raises DailyQuotaExhaustedError (the server today). install() is the single process-wide hook. Adding on_resume and a chunked sleep callable extends that class (sleep= is already a constructor argument) rather than introducing a second waiter. Installing it in API lifespan is the CLI pattern on a different process, not a fork of the class.

#### C27 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:70 recipeparser/adapters/jobs_api.py:227 recipeparser/adapters/jobs_api.py:277`
- reasoning: _owned_job_row is the owner-scoped ingestion_jobs select (id+user_id, 404 never 403). Cancel already reads the row through it. GET get_job_status still answers only via _owned_controller on the in-memory registry, so a queued job 404s. That helper is the nearest row-read shape; overlaying paused/pausing/cancelling from a local controller is extra, not a second row reader, provided GET calls _owned_job_row rather than duplicating the select.

#### C28 — SURVIVED
- evidence: `recipeparser/adapters/api.py:1063 recipeparser/adapters/api.py:1155 recipeparser/adapters/jobs_api.py:185 recipeparser/adapters/shares_api.py:230 recipeparser/adapters/job_records.py:57`
- reasoning: Redid the search by behaviour, not names: asyncio.create_task(_run_ingestion_job) in recipeparser/ appears only in submit_job (POST /jobs) and submit_file_job (POST /jobs/file), each after _register_job and JobRecords.create(status=running). The only other ingestion_jobs insert in Python is POST /jobs/recategorize, which writes status=pending and does not start a pipeline. Share-accept queues via accept_recipe_share RPC (202 + job_id) and ShareWorker claims the pending row. CLI RecipePipeline.run is not an ingestion_jobs start path. No other adapter fires the ingest pipeline.

### Unanchored findings

- **important**: The ingest dispatcher copies RecatWorker/ShareWorker pending+CAS instead of becoming a third caller of one claim helper, so three implementations will own the same compare-and-swap.
  - evidence: `recipeparser/adapters/recat_worker.py:217`
- **important**: QuotaWait-on-server proposes a new job-id ContextVar even though usage.attributed already binds job_id around _run_ingestion_job, so on_pause can read the claimed ingest row from the existing context.
  - evidence: `recipeparser/adapters/api.py:824`

### Looked for but did not find

- second ingest queue table or in-memory job queue (terms: asyncio.Queue, queue.Queue, create table.*job, ingestion_jobs insert sites)
- second daily-quota waiter class besides QuotaWait (terms: QuotaWait, DailyQuotaExhaustedError wait, sleep.*quota, on_pause)
- create_task(_run_ingestion_job) or RecipePipeline construction in adapters other than POST /jobs, POST /jobs/file, and CLI (terms: create_task, _run_ingestion_job, RecipePipeline()
- existing process-wide heavy-job lock or non-blocking acquire around worker run_once (terms: acquire(False), heavy_slot, threading.Lock in workers)
- GET /jobs/{id} already selecting ingestion_jobs for status (terms: get_job_status, _owned_job_row, _owned_controller)

### Relationships

- PARTIAL_OVERLAP: `ingest dispatcher` — responsibility `claim a pending ingestion_jobs row via compare-and-swap on id+status=pending` — existing `recipeparser/adapters/recat_worker.py:217`
  - resolution: Extract one claim helper parameterized by kind (select pending oldest created_at, CAS pending to running on id+status). RecatWorker, ShareWorker, and the ingest dispatcher all call it. Recat's stale-running+cursor reclaim, ShareWorker's cancelled-IDLE wind-down, and ingest's heavy_slot plus params.path check stay in each worker.
- ADJACENT: `ingest dispatcher` — responsibility `run a lifespan-started loop that polls Postgres for work` — existing `recipeparser/adapters/regen_worker.py:218`
  - resolution: Keep the ingest loop as a separate asyncio task; do not add IngestWorker to run_workers' serial round.
  - non-merge: run_workers awaits each Worker.run_once in turn; an ingest that holds the heavy slot for a cookbook plus quota wait would stall share-copy and maintenance. Recat already split work into one batch per poll so it can live in that loop; ingest has no cursor and must not reclaim running, so it cannot.
- ADJACENT: `heavy_slot` — responsibility `serialize Gemini-heavy work inside one API process` — existing `recipeparser/core/rate_limiter.py:29`
  - resolution: Keep heavy_slot as a job-level RAM cap; do not fold it into GlobalRateLimiter.
  - non-merge: GlobalRateLimiter spaces individual Gemini calls against an RPM window. heavy_slot admits one whole ingest/regen/recat/facts/embed job so two RecipePipelines cannot overlap in ~2 GB. Share-copy and maintenance stay off the slot. Different unit (call vs job) and different resource (quota vs RAM).
- SUBSUMED: `params payload` — responsibility `persist a queued job's run inputs on ingestion_jobs.params` — existing `recipeparser/adapters/jobs_api.py:191`
  - resolution: Write ingest url/text/path into the existing params jsonb. Recategorise already stores category_ids (and later cursor) there; share_accept stores share_id. Do not add a sibling payload column or table.
- ADJACENT: `QuotaWait on server` — responsibility `install the process QuotaWait policy for daily-quota 429s` — existing `recipeparser/adapters/cli.py:238`
  - resolution: Call quota_wait.install(QuotaWait(...)) from API lifespan with row-writing callbacks; do not add another waiter class.
  - non-merge: The CLI installs QuotaWait around one pipeline.run and uninstalls in finally, with on_pause printing to stdout. The API install is process-lifetime, must chunk sleep for liveness/cancel, and writes the claimed ingest row. Same class, different process and callbacks.
- PARTIAL_OVERLAP: `QuotaWait on server` — responsibility `keep a claimed job's JobSignal alive and cancellable during a long sleep` — existing `recipeparser/core/job_signal.py:135`
  - resolution: Inject QuotaWait.sleep as a loop of job_signal.sleep(~30s). job_signal.sleep already touches and wakes on cancel; a hours-long single wait would stall liveness because it only touches at start and end. Do not add a second wait primitive that reimplements Event.wait plus touch.
- PARTIAL_OVERLAP: `QuotaWait on server` — responsibility `identify the currently claimed ingest job from worker threads for on_pause/on_resume row writes` — existing `recipeparser/usage.py:42`
  - resolution: Read usage.ai_context.job_id (action==import) inside the callbacks. _run_ingestion_job already enters usage.attributed(user_id, import, job_id) with job_signal.active. Do not add a third ContextVar. Recat also sets a job_id; gate writes on action==import if quota_wait fields are ingest-only.
- IDENTICAL: `GET-from-row` — responsibility `read the caller's ingestion_jobs row by id and user_id (404 never 403)` — existing `recipeparser/adapters/jobs_api.py:70`
  - resolution: GET calls _owned_job_row (widen the select if status/kind is not enough). Do not add a second owner-scoped select. Overlay paused/pausing/cancelling from the local controller after the row read.
- ADJACENT: `QuotaWait on server` — responsibility `write ingestion_jobs.error_reason for the cook` — existing `recipeparser/adapters/api.py:523`
  - resolution: Reuse the error_reason jsonb with code=quota_wait on a still-running row; keep _job_error_reason for terminal site_blocked. No new column.
  - non-merge: site_blocked is a terminal failure on finalize. quota_wait is a wait flag on a running row that on_resume clears. Same column, different codes and lifetimes; D5 forbids a new status for the wait.

### Two-owner counts

- claim pending ingestion_jobs row via compare-and-swap: 3
- bind current job id in a ContextVar around the run: 2
- write ingestion_jobs.error_reason: 2
- poll for work from API lifespan: 2

### Document conflicts

- `ARCHITECTURE.md:648` (contradicts): `GET /jobs/{job_id}` answers from the in-memory registry of running jobs (`JobStatusResponse`): `status` is the pipeline controller's state, and a job that has finished, or is not the caller's, is a 404.
- `README.md:285` (contradicts): `GET /jobs/{job_id}`, `POST /jobs/{job_id}/pause`, `POST /jobs/{job_id}/resume` | Over the in-memory job registry; Cayenne calls none of them.

## hardening

### Claim verdicts

#### C29 — SURVIVED
- evidence: `recipeparser/adapters/api.py:1063`
- reasoning: Submit still starts work immediately (asyncio.create_task(_run_ingestion_job) at api.py:1063 and :1155) while lifespan already drives RegenWorker/RecatWorker/FactsWorker/EmbedWorker (api.py:203-225) whose run_once is polled on the same process (regen_worker.py:77, recat_worker.py:159, facts_worker.py:82, embed_worker.py:51). That is the overlap the lock exists to serialize. Spec L13 rejects dropping submits; the lock is the cross-worker mutex so those four skip (acquire(False), return 0) while one claimed ingest, including quota wait, holds the slot. It is single-owner coordination (rung 2), not a post-hoc repair of a second running ingest.

#### C30 — SURVIVED
- evidence: `recipeparser/adapters/api.py:1062`
- reasoning: The producer of ingest-ingest overlap is submit writing a row then firing the pipeline in-process: JobRecords.create then create_task (api.py:1062-1067, :1154-1159). Recategorise already hardens that producer by inserting pending only and letting a worker claim (jobs_api.py:179-185). Changing ingest create to pending-only plus one dispatcher that CAS-claims is producer hardening plus single owner (rung 2), not a reconciliation pass after two jobs are already running.

#### C31 — SURVIVED
- evidence: `recipeparser/gemini.py:413`
- reasoning: The quota abort is produced at the Gemini chokepoint: quota_wait.current() is None, so _with_backoff raises DailyQuotaExhaustedError (gemini.py:411-413). The server never installs a policy (quota_wait.py:11-12, :106; cli.py:237-238 is the only install). Installing QuotaWait on the API changes that branch to policy.wait instead of adding a later pass over jobs already finalized error. Chunked sleep is a constraint on that wait (liveness), not a new recovery after the job ended.

#### C32 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:235`
- reasoning: RecatWorker._claim updates ingestion_jobs to running matching id and the status just read (lines 235-238); when the select was pending, that is pending→running CAS. Ingest can copy that pending branch. The same method also selects stale running and CASes running→running (224-229), which ingest must not copy (D3).

#### C33 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238`
- reasoning: quota_wait.install and current exist (quota_wait.py:105, :111). QuotaWait.__init__ takes sleep=time.sleep and on_pause=None (quota_wait.py:44-45). wait() calls self._sleep(remaining) once with the full delay (quota_wait.py:91), so a server-supplied sleep can chunk internally without a second waiter class. The CLI already constructs QuotaWait(on_pause=...) and install()s it (cli.py:238).

#### C34 — SURVIVED
- evidence: `recipeparser/gemini.py:403`
- reasoning: JobSignal.touch and module-level touch/checkpoint exist (job_signal.py:71, :119, :128); checkpoint touches then raise_if_cancelled. Gemini _with_backoff already calls job_signal.checkpoint() at the start of each attempt (gemini.py:403), and after a quota wait the loop continues into that checkpoint. Checkpoint is not invoked inside QuotaWait.wait today, so the injectable chunked sleep must call touch/checkpoint itself; the hooks exist.

#### C35 — SURVIVED
- evidence: `recipeparser/adapters/api.py:243`
- reasoning: Lifespan already starts run_workers as one asyncio.create_task (api.py:227) and ingest liveness as a second create_task (api.py:243-245) sharing the same stop Event. A separate ingest dispatcher task has that precedent and the same wiring hook, independent of REGEN_WORKER_ENABLED (liveness already runs when workers are off).

#### C36 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:179`
- reasoning: Recategorise insert already writes kind, status=pending, and params on ingestion_jobs (jobs_api.py:179-191). JobRecords.create is the ingest INSERT (job_records.py:34-67) and today writes status=running with neither kind nor params; those columns are therefore writable and create can be extended to the same set. Its current failure contract still swallows the error (see unanchored finding).

#### C37 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:283`
- reasoning: Cancel already treats pending and running as cancellable and writes cancelled (jobs_api.py:283, :291). Recat inserts pending (jobs_api.py:185), claims running (recat_worker.py:237), and finishes done/error/cancelled (recat_worker.py:332, :328, :203). Ingest finalize uses done/error/cancelled (job_sink.py:235-239). No in-repo CHECK enumerates the five values, but live writers already use exactly those strings; the spec adds none.

#### C38 — SURVIVED
- evidence: `recipeparser/adapters/api.py:937`
- reasoning: Ingest finalize already puts error_reason on the payload when SiteRefusedError is mapped to {code: site_blocked, host} (api.py:523-532, :935-937). CHANGELOG records the column as jsonb via Cayenne migration 20261024130000_ingestion_job_error_reason.sql. A running-row quota_wait object can UPDATE the same column; it would not go through _job_error_reason (terminal exceptions only).

### Unanchored findings

- **blocking**: The dispatcher is specified as an asyncio task that blocking-acquires a threading.Lock, but Gemini run_once already runs in worker threads via asyncio.to_thread; a blocking acquire on the event loop stalls HTTP, liveness, and share/maintenance while a worker holds the slot.
  - evidence: `recipeparser/adapters/regen_worker.py:249`
- **important**: RecatWorker._claim also reclaims stale running rows; copying that method wholesale would reclaim abandoned running ingest, which D3 forbids.
  - evidence: `recipeparser/adapters/recat_worker.py:228`
- **important**: JobRecords.create logs insert failure and does not raise, which is the opposite of the recategorise 503 contract the queue-of-record requires (no 202 without a row).
  - evidence: `recipeparser/adapters/job_records.py:45`
- **important**: QuotaWait.succeeded() only clears episode state; there is no on_resume parameter or call, so the spec's clear of error_message/error_reason on quota resume has no hook until QuotaWait grows one analogous to on_pause.
  - evidence: `recipeparser/core/quota_wait.py:93`

### Looked for but did not find

- QuotaWait on_resume callback anywhere under recipeparser/ (zero matches)
- in-repo ingestion_jobs.status CHECK listing pending/running/cancelled/done/error
- an existing heavy_slot module or ingest dispatcher (adapters/ingest_worker.py is proposed; not hunted)
- a post-finalize quota recovery pass; the abort producer is gemini._with_backoff raising when current() is None

### Mechanism traces

- **heavy_slot**
  - invalid state: this process is executing more than one of {claimed ingest including quota wait, regen, recat, facts, embed} at the same time
  - producer: `recipeparser/adapters/api.py:1063`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: Concurrent submits are the failure; dropping them is not allowed (spec L13). Regen/recat/facts/embed are not folded into the ingest dispatcher because ingest can hold the slot for hours and run_workers must still drive share-copy and maintenance (spec L65-67); those four skip with acquire(False) instead.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:69`
- **dispatcher**
  - invalid state: two kind=ingest jobs have started RecipePipeline in this process, or submit has create_task'd a job that is not yet a claimed running row
  - producer: `recipeparser/adapters/api.py:1063`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: Dropping concurrent submits is not allowed, so submit is changed to insert pending only and a single dispatcher CAS-claims one row at a time rather than 429ing the second POST.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:72`
- **QuotaWait install**
  - invalid state: quota_wait.current() is None on the server, so a daily-quota 429 becomes a job-ending DailyQuotaExhaustedError
  - producer: `recipeparser/gemini.py:413`
  - rung 3 (highest applicable 3); repairs=True
  - hardening rejected because: D4 installs QuotaWait (CLI-style) at the existing current() branch rather than a new pass over jobs already ended error; sleep is chunked because a hours-long sleep would look dead to liveness and would delay cancel.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:99`
- **params payload**
  - invalid state: a pending kind=ingest row has no params.url, params.text, or params.path, so a later claim cannot reconstruct the pipeline input
  - producer: `recipeparser/adapters/job_records.py:54`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: D1: the row is the queue; submit must persist the payload at insert. D7: file bytes stay on this VM's temp path in params (no Storage).
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:52`
- **GET-from-row**
  - invalid state: GET /jobs/{id} 404s for a row that exists (pending, running, done, error, or cancelled) because this process has no controller in _active_jobs
  - producer: `recipeparser/adapters/jobs_api.py:227`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: D6: GET reads the row; a queued job must not 404. Pause overlay still uses the in-process controller when this process holds one.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:152`

## Claims

- **C1** [premise] [load-bearing]: POST /jobs and POST /jobs/file currently register the job in _active_jobs and start _run_ingestion_job via asyncio.create_task immediately after inserting the row, without a pending claim.
  - spec citation: `None`
- **C2** [premise] [load-bearing]: JobRecords.create inserts ingestion_jobs with status=running and does not set kind or params; insert failures are logged and not raised to the caller.
  - spec citation: `None`
- **C3** [premise] [load-bearing]: The API process does not call quota_wait.install; gemini._with_backoff raises DailyQuotaExhaustedError when daily_quota_retry_after is set and quota_wait.current() is None.
  - spec citation: `None`
- **C4** [premise] [load-bearing]: recipeparser/core/quota_wait.py documents that the server never installs a QuotaWait because a hours-long sleep looks hung to ingest liveness (Cayenne F-426).
  - spec citation: `core/quota_wait.py`
- **C5** [premise] [load-bearing]: reap_stale_ingests updates kind=ingest rows whose status is pending OR running and whose updated_at is older than LEASE_MINUTES, writing INTERRUPTED_MESSAGE.
  - spec citation: `None`
- **C6** [premise] [load-bearing]: GET /jobs/{id} uses the in-process active_jobs registry (_owned_controller) and returns 404 when the job is not in that dict, including queued or finished jobs that exist only as rows.
  - spec citation: `None`
- **C7** [premise] [load-bearing]: RecatWorker._claim compare-and-swaps the oldest pending kind=recategorize row to running, and also reclaims stale running recategorise jobs.
  - spec citation: `None`
- **C8** [premise] [load-bearing]: ingestion_jobs.kind defaults to ingest and params is jsonb already (Cayenne migration 013); this repository documents that the existing ingest insert which names neither column still works. Verify that condition still holds in this repo (docs/comments/tests), not by assuming the live database.
  - spec citation: `None`
- **C9** [premise]: RecipePipeline defaults to 4 concurrent Gemini chunk workers (MAX_CONCURRENT_API_CALLS in pipeline.py).
  - spec citation: `None`
- **C10** [premise] [load-bearing]: QuotaWait.__init__ already accepts on_pause and an injectable sleep; it has no on_resume callback today.
  - spec citation: `core/quota_wait.py`
- **C11** [premise] [load-bearing]: Deferral: IdempotencyCache is in-process memory; a restart can double-submit. Verify adapters/idempotency.py still holds keys only in process.
  - spec citation: `None`
- **C12** [premise] [load-bearing]: Deferral: file uploads are not stored in Supabase Storage; they are copied to a local temp file before the job runs.
  - spec citation: `None`
- **C13** [premise] [load-bearing]: Deferral: the recipe beta cap still stops an ingest run; this spec does not change that path. Verify consume_recipe/on_cap still cancel the run.
  - spec citation: `None`
- **C14** [root_cause] [load-bearing]: Immediate create_task of every ingest in the same process as regen/recat/facts/embed, with no run cap, is what allows multiple pipelines and Gemini workers to overlap until the process dies or Gemini quota is burned; liveness then interrupts running rows.
  - spec citation: `None`
- **C15** [root_cause] [load-bearing]: The API's missing QuotaWait install is why a daily-quota 429 ends the ingest job instead of waiting, unlike the CLI which installs QuotaWait.
  - spec citation: `core/quota_wait.py`
- **C16** [compensation] [load-bearing]: The in-process task closure holds the URL, text, or temp path that the ingestion_jobs row does not currently persist (create writes source_hint only), so the row cannot be the queue of record today.
  - spec citation: `None`
- **C17** [deletion] [load-bearing]: The design removes fire-and-forget start: submit will no longer asyncio.create_task the pipeline and will no longer register _active_jobs before a claim.
  - spec citation: `None`
- **C18** [deletion] [load-bearing]: The design removes pending ingest from reap_stale_ingests status filter so queued rows are not treated as dead processes.
  - spec citation: `None`
- **C20** [mandate] [load-bearing]: QuotaWait remains I/O-free in recipeparser/core/; job-row writes are adapter callbacks, so core/ never imports adapters (layer-imports mandate).
  - spec citation: `None`
- **C21** [mandate] [load-bearing]: A failed ingestion_jobs insert is raised as HTTP 503, not logged-and-swallowed — fail-loud.
  - spec citation: `None`
- **C22** [mandate] [load-bearing]: Cancel during quota wait is JobCancelledError via job_signal.checkpoint, not swallowed by a broad except — quota and cancel propagate.
  - spec citation: `None`
- **C23** [mandate] [load-bearing]: Pause still goes through PipelineController.transition / request_pause, not a direct status assignment on the controller — state-machines mandate.
  - spec citation: `None`
- **C24** [mandate] [load-bearing]: New work lands in adapters/ingest_worker.py (and a small lock module) so adapters/api.py does not grow past the module-size ratchet.
  - spec citation: `None`
- **C25** [shape_fit] [load-bearing]: The ingest queue is the same ingestion_jobs pending + compare-and-swap claim shape RecatWorker already uses, not a new queue table or a second in-memory-only queue.
  - spec citation: `None`
- **C26** [shape_fit] [load-bearing]: Daily quota handling extends recipeparser.core.quota_wait.QuotaWait (install in API lifespan) rather than adding a second waiter class.
  - spec citation: `core/quota_wait.py`
- **C27** [shape_fit] [load-bearing]: GET /jobs/{id} will read the caller's ingestion_jobs row the way cancel already reads the row via _owned_job_row, instead of remaining registry-only.
  - spec citation: `None`
- **C28** [sweep] [load-bearing]: The only ingest start path that fires the pipeline immediately is POST /jobs and POST /jobs/file; recategorise and share-accept already queue via ingestion_jobs rows. Redo this search by behaviour (create_task of ingest, insert pending vs running).
  - spec citation: `None`
- **C29** [mechanism_justification] [load-bearing]: A process-wide heavy_slot lock is added so regen/recat/facts/embed skip while a claimed ingest (including quota wait) holds the box. Dropping concurrent submits was rejected because dropping is not allowed.
  - spec citation: `None`
- **C30** [mechanism_justification] [load-bearing]: Pending ingest rows plus a dispatcher are added because the producer of overlap is submit starting work immediately; submit is changed to insert pending only (producer hardened) and a dispatcher runs one claimed job at a time.
  - spec citation: `None`
- **C31** [mechanism_justification] [load-bearing]: Installing QuotaWait on the API with chunked sleep hardens the producer of the quota abort (raising DailyQuotaExhaustedError when no policy is installed), rather than adding a new recovery pass after the job has already ended.
  - spec citation: `core/quota_wait.py`
- **C32** [implementability] [load-bearing]: RecatWorker._claim already implements compare-and-swap of ingestion_jobs pending→running that ingest can copy.
  - spec citation: `None`
- **C33** [implementability] [load-bearing]: quota_wait.install, quota_wait.current, and QuotaWait(sleep=..., on_pause=...) exist today; sleep is injectable so the server can pass a chunked checkpointing sleep without a second waiter class.
  - spec citation: `core/quota_wait.py`
- **C34** [implementability] [load-bearing]: job_signal.touch and job_signal.checkpoint exist and Gemini backoff already calls checkpoint, so quota-wait chunks can keep liveness alive and honour cancel.
  - spec citation: `None`
- **C35** [implementability] [load-bearing]: API lifespan already starts a background asyncio task besides run_workers (ingest liveness), so a separate ingest dispatcher task has a precedent hook.
  - spec citation: `None`
- **C36** [implementability] [load-bearing]: Recategorise insert already writes kind, status=pending, and params on ingestion_jobs; JobRecords.create can be extended to the same columns.
  - spec citation: `None`
- **C37** [implementability] [load-bearing]: ingestion_jobs.status already includes pending, running, cancelled, done, and error (cancel and recat paths use these values); this spec adds no new status.
  - spec citation: `None`
- **C38** [implementability] [load-bearing]: error_reason jsonb is already written on ingest finalize (site_blocked); a running-row quota_wait object can use the same column.
  - spec citation: `None`
