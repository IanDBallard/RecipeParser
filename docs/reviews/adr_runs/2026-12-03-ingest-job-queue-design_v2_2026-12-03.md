# Adversarial design review — full detail

Spec: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md` @ `f568713e53117a34ba38d45dbcb1bcc8492af2f8`
Kinds: defect, feature
Outcome: **BLOCKED**
Claims: 60 · Reviewers: 4 · Converged: 0

## Blocking reasons

- load-bearing claim C16 (compensation) is REFUTED: The task closure does hold body.url, body.text, and tmp_path (ingest_api.py:136-167 and 233-275). Text and the temp path are not columns the insert fills. A URL submit passes source_hint=body.url, and job_records.py:63 writes that column, so the row does persist the URL. The row can also express a structured payload: params jsonb default {} is documented at docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:461, and recategorise already writes params at jobs_api.py:191. Today's ingest insert leaves params unset; it does not leave the URL unstored, and the row is not unable to express the runnable input.
- load-bearing claim C49 (mandate) is REFUTED: The claim locates the GET contract in ARCHITECTURE.md section 12 and the README job table. README.md:285 does say GET, pause, and resume are over the in-memory registry, and the design changes get_job_status to read _owned_job_row (recipeparser/adapters/jobs_api.py:70-90, recipeparser/adapters/jobs_api.py:217-228). Section 12 does not say that. It starts at ARCHITECTURE.md:684 and describes the observer writing ingestion_jobs for PowerSync; it never mentions GET or the registry. The sentence that binds GET is section 10 at ARCHITECTURE.md:648-651: GET answers from the in-memory registry, and a finished job is 404. The spec's mandate table assigns the doc change to section 12, so it does not amend the paragraph that states the contract.
- mandate claim C49 is REFUTED: The claim locates the GET contract in ARCHITECTURE.md section 12 and the README job table. README.md:285 does say GET, pause, and resume are over the in-memory registry, and the design changes get_job_status to read _owned_job_row (recipeparser/adapters/jobs_api.py:70-90, recipeparser/adapters/jobs_api.py:217-228). Section 12 does not say that. It starts at ARCHITECTURE.md:684 and describes the observer writing ingestion_jobs for PowerSync; it never mentions GET or the registry. The sentence that binds GET is section 10 at ARCHITECTURE.md:648-651: GET answers from the in-memory registry, and a finished job is 404. The spec's mandate table assigns the doc change to section 12, so it does not amend the paragraph that states the contract.

## Absorptions

- SUBSUMED: 'pending claim helper used by the ingest dispatcher' shares responsibility 'claim the oldest pending ingestion_jobs row by compare-and-swap on id and status=pending' with recipeparser/adapters/recat_worker.py:217 — One helper(kind, extra update columns) does the pending select (oldest created_at, limit 1) and the CAS to running. Recat passes stage=CATEGORIZING (recat_worker.py:237); Share passes no stage (share_worker.py:165-169). Recat stale-running, Share cancelled-IDLE, and the ingest path check stay outside the helper.
- SUBSUMED: 'API lifespan QuotaWait install' shares responsibility 'sleep until a used-up daily Gemini quota resets, then retry the call' with recipeparser/core/quota_wait.py:34 — Install the existing QuotaWait. Add on_resume next to on_pause and invoke it from succeeded() (quota_wait.py:93). Pass sleep as a loop of job_signal.sleep. Do not add a second waiter class.
- PARTIAL_OVERLAP: 'API lifespan QuotaWait install' shares responsibility 'a daily-quota 429 sleeps on the thread that is inside the shared worker round' with recipeparser/adapters/regen_worker.py:249 — Keep a single QuotaWait, but run the hours-long wait only for action==import, on the ingest dispatcher that already sits outside run_workers. Gate policy.wait (gemini.py:411) with the same action==import check as the row writes. Regen, recat, facts, and embed keep today's raise: release the claim and end the poll (regen_worker.py:151, recat_worker.py:190, facts_worker.py:106, embed_worker.py:92) so the serial round can reach share and maintenance.
- SUBSUMED: 'server QuotaWait sleep callback' shares responsibility 'sleep that touches the job and wakes on cancel' with recipeparser/core/job_signal.py:135 — The injected sleep loops job_signal.sleep(~30s). JobSignal.wait already touches and Event.waits (job_signal.py:85-96). Do not add a second wait that reimplements that.
- IDENTICAL: 'on_pause and on_resume job-id lookup' shares responsibility 'carry the current job id onto Gemini worker threads' with recipeparser/usage.py:42 — Read usage.ai_context when action==import. IngestJobs.run already sets it (ingest_jobs.py:310). Do not add a third ContextVar.
- SUBSUMED: 'GET /jobs/{id} row read' shares responsibility "select the caller's ingestion_jobs row by id and user_id, 404 never 403" with recipeparser/adapters/jobs_api.py:70 — get_job_status calls _owned_job_row and widens that select. Do not add a second owner-scoped select. After the row read, overlay paused, pausing, or cancelling from the local controller.
- PARTIAL_OVERLAP: 'JobRecords.create as the ingest queue insert' shares responsibility 'insert an ingestion_jobs row at status=pending and fail the HTTP request when the insert fails' with recipeparser/adapters/jobs_api.py:179 — One enqueue(kind, params, source_hint) inserts status=pending, stage=IDLE and raises. Ingest submit and POST /jobs/recategorize both call it; each endpoint maps the raise to 503 (jobs_api.py:197-205). Category checks, upload rules, and the one-of url/text/path rule stay at the endpoints. accept_recipe_share stays the share queue.
- SUBSUMED: 'ingest params on the queued row' shares responsibility "persist a queued job's inputs on ingestion_jobs.params" with recipeparser/adapters/jobs_api.py:191 — Write url, text, or path into the existing params jsonb. Recategorise already stores category_ids there; share_accept stores share_id. Do not add a payload column or table.
- PARTIAL_OVERLAP: 'dispatcher missing-file failure' shares responsibility 'end an ingest row with INTERRUPTED_MESSAGE' with recipeparser/adapters/ingest_liveness.py:102 — One mark_interrupted(job_id) writes status=error, stage=ERROR, and INTERRUPTED_MESSAGE. reap_stale_ingests calls it for each abandoned running id; the dispatcher calls it for the one pending row whose params.path is gone, then claims the next row. The lease filter and the path check stay at the callers.
- BOUNDARY_CUT: 'pending ingest left for the dispatcher' shares responsibility 'treat a non-terminal ingest row as a dead process' with recipeparser/adapters/ingest_liveness.py:114 — reap_stale_ingests matches status=running only. Pending ingest is the queue and gets no heartbeat. Abandoned running ingest still ends as INTERRUPTED_MESSAGE. The dispatcher does not select running rows.

## refuter

### Claim verdicts

#### C1 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:250`
- reasoning: POST /jobs calls ingest.register at line 126, job_rows.create at 189, then asyncio.create_task(ingest.run) at 190. POST /jobs/file does the same at 250, 280, and 281. Neither path selects or compare-and-swaps a pending row. tests/test_api.py:649 treats that create_task as the background start.

#### C2 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:189`
- reasoning: JobRecords.create inserts status running and source_hint. The dict at job_records.py:54-67 names neither kind nor params. The handler at 69-82 logs and does not re-raise, matching the docstring at 45-46. Both submit paths call create and then create_task with no try around the insert.

#### C3 — SURVIVED
- evidence: `recipeparser/gemini.py:411`
- reasoning: quota_wait.install is called from recipeparser/adapters/cli.py:238 and cleared at 248. The API lifespan starts workers and liveness and does not call install. When daily_quota_retry_after returns a value and quota_wait.current() is None, _with_backoff raises DailyQuotaExhaustedError at gemini.py:411-413.

#### C4 — SURVIVED
- evidence: `recipeparser/core/pipeline.py:427`
- reasoning: quota_wait.py:11-12 says nothing installs a QuotaWait on the server because a job that sleeps for hours looks hung to the liveness check, so the quota stops the job at once. The install docstring at quota_wait.py:106 says the CLI sets one and the server never does. pipeline.py:427-428 and cli.py:237 say the same.

#### C5 — SURVIVED
- evidence: `tests/unit/test_ingest_liveness.py:76`
- reasoning: reap_stale_ingests at ingest_liveness.py:102-118 updates kind=ingest rows whose status is pending or running and whose updated_at is older than LEASE_MINUTES, writing INTERRUPTED_MESSAGE. The test asserts that status list, the kind filter, the cutoff, and the message.

#### C6 — SURVIVED
- evidence: `tests/test_api.py:713`
- reasoning: get_job_status at jobs_api.py:227 uses _owned_controller. That helper 404s at jobs_api.py:56-60 when the id is missing from active_jobs and does not read the row. _owned_job_row is used by cancel at 277, not by GET. register is the only insert into the dict (ingest_jobs.py:222) and run removes the id at 428, so a finished ingest and a queued recategorise row are both absent. The docstring at jobs_api.py:224-225 says a completed job 404s. The test expects 404 for an id that was never registered.

#### C7 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:399`
- reasoning: _claim selects the oldest kind=recategorize status=pending row (created_at ascending, limit 1) and compare-and-swaps it to running at recat_worker.py:217-238, setting stage CATEGORIZING. If none are pending it loads _stale_running_jobs, which selects kind=recategorize, status=running, and updated_at older than the lease (lines 399-405), and swaps those the same way.

#### C8 — SURVIVED
- evidence: `docs/superpowers/plans/2026-09-13-recategorise-endpoint.md:26`
- reasoning: That plan says Cayenne migration 013 gives kind text not null default ingest and params jsonb not null default {}, so an ingest insert that names neither column keeps working. The same DDL is at docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:459-461. The live insert at job_records.py:54-67 still names neither column. The live database was not queried.

#### C9 — SURVIVED
- evidence: `recipeparser/core/pipeline.py:344`
- reasoning: pipeline.py:48 sets MAX_CONCURRENT_API_CALLS to 4. RecipePipeline defaults concurrency to that constant at line 129, stores it as self._cap at 166, and uses it as ThreadPoolExecutor max_workers at 344. IngestJobs constructs the pipeline at ingest_jobs.py:351 without passing concurrency.

#### C10 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238`
- reasoning: QuotaWait.__init__ at quota_wait.py:37-46 accepts sleep and on_pause and stores no resume callback. succeeded at 93-99 only clears episode state. A search for on_resume under recipeparser found none. The CLI passes on_pause only.

#### C11 — SURVIVED
- evidence: `recipeparser/adapters/idempotency.py:54`
- reasoning: IdempotencyCache stores keys in an in-process OrderedDict behind a threading.Lock. The docstring at lines 9-10 says a restart forgets the keys. The module does not write the keys to a database. POST /jobs uses that cache at ingest_api.py:122.

#### C12 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:233`
- reasoning: POST /jobs/file copies the upload into tempfile.NamedTemporaryFile with delete=False and keeps tmp_path before register, create, and create_task (lines 233-235, then 250 and 281). That handler does not put the upload in Supabase Storage. upload_image_to_storage at line 156 is the URL endpoint page picture.

#### C13 — SURVIVED
- evidence: `tests/unit/test_ingestion_endpoints.py:253`
- reasoning: IngestJobs.run passes consume=gate.consume_recipe and on_cap=controller.request_cancel at ingest_jobs.py:328-329. JobSink.on_result calls _on_cap when consume returns false (job_sink.py:102-104). request_cancel from RUNNING moves to CANCELLING (fsm.py:84 and 228-238), and the pipeline stops on that state (pipeline.py:373-378). The endpoint test asserts that wiring, and test_job_sink.py:411 shows a refused consume invokes on_cap.

#### C14 — SURVIVED
- evidence: `recipeparser/adapters/api.py:179`
- reasoning: Both submits create_task the pipeline at once, and recipeparser has no Semaphore or heavy_slot. Each pipeline then runs up to 4 chunk workers. With REGEN_WORKER_ENABLED, the same lifespan starts regen, recat, embed, and facts in this process at api.py:155-179, plus liveness at 195-197. A daily-quota error is re-raised by pipeline.run at pipeline.py:473-478 and finalized as error by IngestJobs. A dead process leaves running ingest rows for reap_stale_ingests to mark with INTERRUPTED_MESSAGE (ingest_liveness.py:3-6 and 102-118).

#### C15 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238`
- reasoning: The CLI installs QuotaWait for the run and clears it at cli.py:237-248. The API never installs one, so current() is None and _with_backoff raises DailyQuotaExhaustedError instead of waiting (gemini.py:411-413). pipeline.run re-raises it at pipeline.py:473-478, and IngestJobs.run finalizes the row as error at ingest_jobs.py:405-426. tests/unit/test_ingest_cancel.py:672-673 records that the server does not wait.

#### C16 — REFUTED
- evidence: `recipeparser/adapters/ingest_api.py:189`
- reasoning: The task closure does hold body.url, body.text, and tmp_path (ingest_api.py:136-167 and 233-275). Text and the temp path are not columns the insert fills. A URL submit passes source_hint=body.url, and job_records.py:63 writes that column, so the row does persist the URL. The row can also express a structured payload: params jsonb default {} is documented at docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:461, and recategorise already writes params at jobs_api.py:191. Today's ingest insert leaves params unset; it does not leave the URL unstored, and the row is not unable to express the runnable input.

#### C17 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:46`
- reasoning: The only ingest.register and asyncio.create_task(ingest.run) call sites are ingest_api.py:126, 190, 250, and 281. The design says submit will not call create_task(ingest.run) and will not call ingest.register before a claim. No other module starts the pipeline.

#### C18 — SURVIVED
- evidence: `tests/unit/test_ingest_liveness.py:75`
- reasoning: The current filter is pending or running at ingest_liveness.py:114, and the test asserts that list, including pending. tick calls reap_stale_ingests at ingest_liveness.py:147. The design at spec line 176 keeps kind=ingest and status=running only, and lines 177-178 say a pending ingest is the queue rather than a dead process.

#### C39 — SURVIVED
- evidence: `recipeparser/adapters/api.py:166`
- reasoning: run_workers awaits asyncio.to_thread(w.run_once) at regen_worker.py:249 on the API event loop. That loop also serves HTTP, the liveness task at api.py:195-197, and this same round, which includes ShareWorker and MaintenanceWorker at api.py:166-167. A blocking Lock.acquire on that loop would keep it from accepting work and from reaching those later workers. No such lock is in the tree.

#### C40 — SURVIVED
- evidence: `recipeparser/usage.py:154`
- reasoning: IngestJobs.run enters usage.attributed(user_id, import, job_id) at ingest_jobs.py:310-311. attributed at usage.py:154-162 sets ai_context from that action, and import is an Action value at usage.py:22.

#### C41 — SURVIVED
- evidence: `config/architecture/detectors/module_size.py:32`
- reasoning: line_count counts byte newlines and still counts a final line with no newline (module_size.py:32-36). These files end in a newline, so the counts are api.py 600, ingest_api.py 289, ingest_jobs.py 429, jobs_api.py 311, and quota_wait.py 113. The ratchet modules map records only recipeparser/gemini.py at 1948 and recipeparser/core/measure_facts.py at 1115, matching those files. CHANGELOG.md:16 records api.py at 600 after 9.55.11. tests/unit/test_module_size_detector.py:23-24 checks the counter.

#### C42 — SURVIVED
- evidence: `recipeparser/adapters/api.py:155`
- reasoning: git ls-files for ingest_worker printed nothing, and a glob found no file. api.py:155-178 starts Regen, Recat, Share, Maintenance, Embed, and Facts and does not import an ingest worker. No recipeparser module mentions ingest_worker.

#### C43 — SURVIVED
- evidence: `ARCHITECTURE.md:813`
- reasoning: Recat's pending update sets stage CATEGORIZING at recat_worker.py:237. Share's claim update sets only status and updated_at at share_worker.py:167-170, and the comment at 165-166 says stage stays queued IDLE. ARCHITECTURE.md:813 says a share job's stage stays IDLE until it ends. tests/unit/test_share_worker.py:49 starts that row at stage IDLE.

#### C61 — SURVIVED
- evidence: `start_server.py:106`
- reasoning: start_server.py:106-113 launches one uvicorn process with no workers flag. Dockerfile:17 is the same single uvicorn command. docker-compose.yml has one ingestion-api service and no replica count. .github/workflows/deploy.yml:132 deploys service api to one VM. idempotency.py:9 and recat_worker.py:183-184 describe one container and a single API process. This repo configures no second replica.

#### C62 — SURVIVED
- evidence: `docs/superpowers/plans/2026-09-13-recategorise-endpoint.md:27`
- reasoning: Current writers already use pending and IDLE (jobs_api.py:185-186), running and IDLE (job_records.py:57-58), done and error (recat_worker.py:441-445), and cancelled (jobs_api.py:283-293). The 2026-09-13 plan says cancelled has been storable since the cancelled-status migration. Stage IDLE is in the DDL at ARCHITECTURE.md:696.

#### C63 — SURVIVED
- evidence: `recipeparser/adapters/ingest_liveness.py:7`
- reasoning: ingest_jobs.py has no cursor write. Recat stores params.cursor and reclaims a stale running job from it (recat_worker.py:280 and 399-405). Ingest liveness says an ingest cannot be resumed because its state died with the process, and the reaper ends a stale running ingest as error instead of reclaiming it. api.py:110 contrasts that with recategorise, which resumes from the cursor.

### Unanchored findings


### Looked for but did not find

- Semaphore or heavy_slot under recipeparser
- quota_wait.install outside recipeparser/adapters/cli.py and tests
- on_resume on QuotaWait
- asyncio.create_task(ingest.run) outside recipeparser/adapters/ingest_api.py
- recipeparser/adapters/ingest_worker.py in git ls-files and glob
- a cursor write in recipeparser/adapters/ingest_jobs.py
- uvicorn --workers or a compose replica count in Dockerfile, docker-compose.yml, start_server.py, and .github/workflows/deploy.yml

## compliance

### Claim verdicts

#### C20 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:184`
- reasoning: Layer imports say recipeparser/core/ never imports recipeparser/io/ or recipeparser/adapters/ (also GEMINI.md:152). quota_wait.py imports only the stdlib and recipeparser.exceptions (recipeparser/core/quota_wait.py:16-22). The design keeps QuotaWait I/O-free and puts the job-row writes in callbacks the API installs, so core/ still does not import adapters.

#### C21 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:202`
- reasoning: Fail loud (config/architecture/ARCHITECTURE.md:37) says a failure must not disappear. jobs_api.py:197-205 logs a failed ingestion_jobs insert and raises HTTP 503. JobRecords.create today does the opposite: it logs and does not re-raise (recipeparser/adapters/job_records.py:45-46, recipeparser/adapters/job_records.py:69). The design changes that insert to raise and maps it to 503, which matches the recategorise contract and is not a swallow.

#### C22 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:91`
- reasoning: Quota and cancel propagate (config/architecture/ARCHITECTURE.md:77-80) requires JobCancelledError to pass through handlers that would catch it. job_signal.sleep (recipeparser/core/job_signal.py:135-141) calls JobSignal.wait, which raises JobCancelledError (recipeparser/core/job_signal.py:85-96). QuotaWait calls that sleep at line 91, outside the existing except Exception that wraps only on_pause (recipeparser/core/quota_wait.py:84-88). The design uses that sleep loop and forbids a new broad except around it, so cancel during the wait still propagates.

#### C23 — SURVIVED
- evidence: `recipeparser/core/fsm.py:215`
- reasoning: State machines (config/architecture/ARCHITECTURE.md:225-228) say a pipeline run's status changes only through PipelineController.transition() or transition_or_raise(), and no other code assigns status directly. request_pause (recipeparser/core/fsm.py:213) calls transition('pause') at line 215. The pause endpoint already uses request_pause (recipeparser/adapters/jobs_api.py:238) and does not assign controller.status. The design keeps that path and says the endpoint does not assign controller.status.

#### C24 — SURVIVED
- evidence: `config/architecture/module_size_ratchet.json:3`
- reasoning: Module size (config/architecture/ARCHITECTURE.md:62-65) says a module recorded in the ratchet may not grow and no other module under recipeparser/ may cross 1,000. The baseline records only recipeparser/core/measure_facts.py (1115) and recipeparser/gemini.py (1948). The design does not edit those: Gemini already calls policy.wait (recipeparser/gemini.py:411-414). The modules it does grow are far under the cap (adapters/api.py 600, adapters/ingest_api.py 289, adapters/ingest_jobs.py 429, adapters/jobs_api.py 311, core/quota_wait.py 113; the workers that take the lock are 120-458). The dispatcher is added to IngestJobs, not a new ingest_worker.py, and api.py only gains a lifespan create_task beside the liveness task (recipeparser/adapters/api.py:195-197).

#### C45 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:175`
- reasoning: POSIX paths say a path persisted to YAML or JSON uses Path.as_posix(), not str(path). The design's file params.path is Path(tmp_path).as_posix() before the params JSON object is stored.

#### C46 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:215`
- reasoning: One clock says every stored timestamp is written with utc_timestamp (recipeparser/core/clock.py:18). The design says claim writes and wait-field writes use utc_timestamp(). Existing claim helpers already do, via _now() (recipeparser/adapters/recat_worker.py:49-50, recipeparser/adapters/share_worker.py:57-58).

#### C47 — SURVIVED
- evidence: `config/architecture/fail_loud_ratchet.json:32`
- reasoning: The fail-loud ratchet (config/architecture/ARCHITECTURE.md:45-47) refuses a file whose broad-except count rises. quota_wait.py is recorded at 1, the on_pause handler at recipeparser/core/quota_wait.py:87. succeeded() (recipeparser/core/quota_wait.py:93-99) has no except. The design adds on_resume as a call from succeeded() and explicitly forbids a new broad except in that file, so the recorded count stays 1.

#### C48 — SURVIVED
- evidence: `ARCHITECTURE.md:636`
- reasoning: Adapter contracts section 10 draw POST /jobs as a BackgroundTask that starts the pipeline (ARCHITECTURE.md:633-643); line 636 is the BackgroundTask branch. Submit today starts that work with asyncio.create_task (recipeparser/adapters/ingest_api.py:190, recipeparser/adapters/ingest_api.py:281). The design removes both calls and says this diagram is updated so submit no longer starts the pipeline; the run starts only after the dispatcher claims the row.

#### C49 — REFUTED
- evidence: `ARCHITECTURE.md:648`
- reasoning: The claim locates the GET contract in ARCHITECTURE.md section 12 and the README job table. README.md:285 does say GET, pause, and resume are over the in-memory registry, and the design changes get_job_status to read _owned_job_row (recipeparser/adapters/jobs_api.py:70-90, recipeparser/adapters/jobs_api.py:217-228). Section 12 does not say that. It starts at ARCHITECTURE.md:684 and describes the observer writing ingestion_jobs for PowerSync; it never mentions GET or the registry. The sentence that binds GET is section 10 at ARCHITECTURE.md:648-651: GET answers from the in-memory registry, and a finished job is 404. The spec's mandate table assigns the doc change to section 12, so it does not amend the paragraph that states the contract.

### Unanchored findings


### Looked for but did not find

- Fail loud: the insert is specified to raise, and a failed wait-field write stays inside the existing on_pause handler at recipeparser/core/quota_wait.py:85-88 — cleared
- Quota and cancel propagate: cancel during the wait is JobCancelledError from job_signal.sleep, and that sleep sits outside the on_pause handler — spec states it
- State machines: pause stays on request_pause / transition and the endpoint does not assign controller.status — spec states it
- No shims: submit drops create_task rather than keeping a second start path — not introduced
- Measure facts: the facts worker only gains a non-blocking slot acquire; measure_facts.py and the fact fields are unchanged — not touched
- Build artifacts: no dist/ or build/ output — not touched
- Model SDK owners: the new lock module does not import google.genai or anthropic — not touched
- Cross-repository rules: the Cayenne follow-up cites no path, so the cy: prefix rule is not triggered — not touched
- Post-merge: no branch, deploy, or tracking change — not touched
- Provider interface: the design does not cite the unbuilt LLMProvider convention — not applied

### Unstated mandates

- ## Class cohesion — the dispatcher loop is added to IngestJobs, which already runs the pipeline (recipeparser/adapters/ingest_jobs.py:282); config/architecture/ARCHITECTURE.md:231-233 says a class that mixes orchestration and I/O should be split, and the spec never names that section
- ## Fail-loud ratchet — the 503 mapping copies the broad except at recipeparser/adapters/jobs_api.py:197 into ingest_api.py, which has no broad except and is absent from fail_loud_ratchet.json, while job_records.py:69 (baseline count 5, fail_loud_ratchet.json:16) is the handler that must stop swallowing; the spec only forbids a new handler in quota_wait.py and never says to move the baseline
- GEMINI.md Development Conventions (Configuration) — GEMINI.md:154 puts tuneable timeouts in recipeparser/config.py; the design's ~30s job_signal.sleep slice is a new timeout and is not placed there

## sweeper

### Claim verdicts

#### C25 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:217 recipeparser/adapters/share_worker.py:146 recipeparser/adapters/regen_worker.py:81`
- reasoning: RecatWorker._claim selects ingestion_jobs kind+status=pending, oldest created_at, limit 1, then updates status=running matching id and status=pending, and also sets stage=CATEGORIZING (recat_worker.py:217-238). ShareWorker copies that pending select and the same id+status CAS, and leaves stage alone (share_worker.py:146-171). Regen, facts, and embed claim recipe rows through RPCs (claim_stale_recipes at regen_worker.py:81, claim_due_facts at facts_worker.py:86), not ingestion_jobs. No asyncio.Queue or ingest_worker.py holds jobs. One helper parameterized by kind and extra update columns subsumes the pending branch; it is not a new queue table.

#### C26 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:34 recipeparser/gemini.py:411 recipeparser/adapters/cli.py:238`
- reasoning: QuotaWait is the only waiter class. gemini._with_backoff already calls quota_wait.current() and policy.wait, or raises DailyQuotaExhaustedError when none is installed (gemini.py:411-414). The CLI is the only install today (cli.py:238). __init__ already takes sleep and on_pause (quota_wait.py:44-45); succeeded() only clears episode state (quota_wait.py:93-99). A server install of this class, plus on_resume called from succeeded(), does not add a second waiter.

#### C27 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:70 recipeparser/adapters/jobs_api.py:227 recipeparser/adapters/jobs_api.py:277`
- reasoning: The only select of ingestion_jobs by id and user_id is _owned_job_row (jobs_api.py:83-84). Cancel already reads through it (jobs_api.py:277). get_job_status still uses only _owned_controller and 404s when the id is absent from the registry (jobs_api.py:227-228). GET should call _owned_job_row and widen that select. No second owner-scoped select exists to extend.

#### C28 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:190 recipeparser/adapters/ingest_api.py:281 recipeparser/adapters/jobs_api.py:185`
- reasoning: Searched by behaviour: create_task, BackgroundTasks/add_task (none under recipeparser), ingest.run, and RecipePipeline construction. The only create_task(ingest.run) sites are submit_job and submit_file_job, each after register and JobRecords.create, which inserts status=running (job_records.py:57). Other create_task calls start run_workers (api.py:179) and liveness (api.py:195), not the ingest pipeline. POST /jobs/recategorize inserts status=pending (jobs_api.py:185) and does not start a pipeline. Share-accept queues through the accept_recipe_share RPC (shares_api.py:230). CLI pipeline.run is not an ingestion_jobs start.

#### C50 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:135 recipeparser/core/job_signal.py:85 recipeparser/core/quota_wait.py:91`
- reasoning: job_signal.sleep is the module wait: inside a job it calls JobSignal.wait, which touches, Event.wait, touches, and raises JobCancelledError (job_signal.py:85-96 and 135-141). QuotaWait does not implement that; it calls the injected sleep once with the full remaining delay (quota_wait.py:44, 89-91). Gemini's short backoff already calls job_signal.sleep (gemini.py:441). A server sleep that loops job_signal.sleep(~30s) reuses that primitive. GlobalRateLimiter.wait_then_record_start uses time.sleep for a 60s RPM window (rate_limiter.py:89), which is not a job-lifetime wait.

#### C51 — SURVIVED
- evidence: `recipeparser/usage.py:42 recipeparser/adapters/ingest_jobs.py:310 recipeparser/core/job_signal.py:99`
- reasoning: The only ContextVars under recipeparser are usage.ai_context (usage.py:42), whose UsageContext carries job_id, and job_signal._current (job_signal.py:99), which carries the signal, not an id. IngestJobs.run already enters usage.attributed(user_id, import, job_id) around the read and the pipeline (ingest_jobs.py:310-311), and that block is what Gemini worker threads inherit. Recat sets the same context with action recat and a job_id (recat_worker.py:188). Gating row writes on action==import uses this context; a third ContextVar is not present and is not required.

#### C52 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:399 recipeparser/adapters/share_worker.py:178 recipeparser/adapters/ingest_jobs.py:270`
- reasoning: Searched stale_running and the stale-running select (kind + status=running + updated_at cutoff) across recipeparser. Hits are RecatWorker._stale_running_jobs (recat_worker.py:399, called at 228) and ShareWorker._stale_running_jobs (share_worker.py:178, called at 154), plus tests. ingest_jobs.py has zero matches; IngestJobs.run (ingest_jobs.py:270) registers, reads, and finalizes, and never selects a running ingest to reclaim.

#### C53 — SURVIVED
- evidence: `recipeparser/adapters/api.py:195 recipeparser/adapters/ingest_jobs.py:270 recipeparser/adapters/regen_worker.py:249`
- reasoning: IngestJobs already owns run (ingest_jobs.py:270). There is no ingest_worker.py. Lifespan already starts liveness as its own asyncio task beside run_workers (api.py:195-197), and run_workers awaits each Worker.run_once serially through asyncio.to_thread (regen_worker.py:247-249). A dispatcher method on IngestJobs, started as another lifespan task in that liveness shape, matches the existing split and does not enter the serial round.

### Unanchored findings

- **important**: Installing one process QuotaWait makes every Gemini caller sleep inside _with_backoff, so a daily-quota 429 in regen, recat, facts, or embed blocks run_workers for hours and share and maintenance stop ticking.
  - evidence: `recipeparser/gemini.py:411 recipeparser/adapters/regen_worker.py:249 recipeparser/adapters/facts_worker.py:106`

### Looked for but did not find

- second job queue (asyncio.Queue, queue.Queue, ingest_worker.py): gui log queue and search NDJSON only; no ingest_worker.py
- second owner-scoped ingestion_jobs select by id and user_id: only jobs_api.py:83
- third ContextVar carrying a job id: only ai_context and job_signal
- second QuotaWait class or Event.wait-plus-touch outside JobSignal.wait
- BackgroundTasks or create_task(ingest.run) outside ingest_api.py:190 and :281
- stale_running or status=running reclaim inside ingest_jobs.py
- callers of temp_file_from_upload (utils.py:225): definition only

### Relationships

- SUBSUMED: `pending claim helper used by the ingest dispatcher` — responsibility `claim the oldest pending ingestion_jobs row by compare-and-swap on id and status=pending` — existing `recipeparser/adapters/recat_worker.py:217`
  - resolution: One helper(kind, extra update columns) does the pending select (oldest created_at, limit 1) and the CAS to running. Recat passes stage=CATEGORIZING (recat_worker.py:237); Share passes no stage (share_worker.py:165-169). Recat stale-running, Share cancelled-IDLE, and the ingest path check stay outside the helper.
- SUBSUMED: `API lifespan QuotaWait install` — responsibility `sleep until a used-up daily Gemini quota resets, then retry the call` — existing `recipeparser/core/quota_wait.py:34`
  - resolution: Install the existing QuotaWait. Add on_resume next to on_pause and invoke it from succeeded() (quota_wait.py:93). Pass sleep as a loop of job_signal.sleep. Do not add a second waiter class.
- PARTIAL_OVERLAP: `API lifespan QuotaWait install` — responsibility `a daily-quota 429 sleeps on the thread that is inside the shared worker round` — existing `recipeparser/adapters/regen_worker.py:249`
  - resolution: Keep a single QuotaWait, but run the hours-long wait only for action==import, on the ingest dispatcher that already sits outside run_workers. Gate policy.wait (gemini.py:411) with the same action==import check as the row writes. Regen, recat, facts, and embed keep today's raise: release the claim and end the poll (regen_worker.py:151, recat_worker.py:190, facts_worker.py:106, embed_worker.py:92) so the serial round can reach share and maintenance.
- SUBSUMED: `server QuotaWait sleep callback` — responsibility `sleep that touches the job and wakes on cancel` — existing `recipeparser/core/job_signal.py:135`
  - resolution: The injected sleep loops job_signal.sleep(~30s). JobSignal.wait already touches and Event.waits (job_signal.py:85-96). Do not add a second wait that reimplements that.
- IDENTICAL: `on_pause and on_resume job-id lookup` — responsibility `carry the current job id onto Gemini worker threads` — existing `recipeparser/usage.py:42`
  - resolution: Read usage.ai_context when action==import. IngestJobs.run already sets it (ingest_jobs.py:310). Do not add a third ContextVar.
- SUBSUMED: `GET /jobs/{id} row read` — responsibility `select the caller's ingestion_jobs row by id and user_id, 404 never 403` — existing `recipeparser/adapters/jobs_api.py:70`
  - resolution: get_job_status calls _owned_job_row and widens that select. Do not add a second owner-scoped select. After the row read, overlay paused, pausing, or cancelling from the local controller.
- PARTIAL_OVERLAP: `JobRecords.create as the ingest queue insert` — responsibility `insert an ingestion_jobs row at status=pending and fail the HTTP request when the insert fails` — existing `recipeparser/adapters/jobs_api.py:179`
  - resolution: One enqueue(kind, params, source_hint) inserts status=pending, stage=IDLE and raises. Ingest submit and POST /jobs/recategorize both call it; each endpoint maps the raise to 503 (jobs_api.py:197-205). Category checks, upload rules, and the one-of url/text/path rule stay at the endpoints. accept_recipe_share stays the share queue.
- SUBSUMED: `ingest params on the queued row` — responsibility `persist a queued job's inputs on ingestion_jobs.params` — existing `recipeparser/adapters/jobs_api.py:191`
  - resolution: Write url, text, or path into the existing params jsonb. Recategorise already stores category_ids there; share_accept stores share_id. Do not add a payload column or table.
- PARTIAL_OVERLAP: `dispatcher missing-file failure` — responsibility `end an ingest row with INTERRUPTED_MESSAGE` — existing `recipeparser/adapters/ingest_liveness.py:102`
  - resolution: One mark_interrupted(job_id) writes status=error, stage=ERROR, and INTERRUPTED_MESSAGE. reap_stale_ingests calls it for each abandoned running id; the dispatcher calls it for the one pending row whose params.path is gone, then claims the next row. The lease filter and the path check stay at the callers.
- ADJACENT: `on_pause quota_wait error_reason` — responsibility `assign ingestion_jobs.error_reason for the cook` — existing `recipeparser/adapters/ingest_jobs.py:73`
  - resolution: Leave both writers. job_error_reason stays the terminal site_blocked code attached at finalize (ingest_jobs.py:421). The wait callback writes and later clears code=quota_wait while status and stage stay unchanged.
  - non-merge: job_error_reason runs only on the terminal error path and the value stays on a finished row. quota_wait is not an exception, must not change status, and on_resume clears both fields after a successful call. Putting it through job_error_reason would either end the job or wipe a real site_blocked reason.
- BOUNDARY_CUT: `pending ingest left for the dispatcher` — responsibility `treat a non-terminal ingest row as a dead process` — existing `recipeparser/adapters/ingest_liveness.py:114`
  - resolution: reap_stale_ingests matches status=running only. Pending ingest is the queue and gets no heartbeat. Abandoned running ingest still ends as INTERRUPTED_MESSAGE. The dispatcher does not select running rows.
- ADJACENT: `ingest pending-only claim` — responsibility `reclaim a stale running ingestion_jobs row and continue it` — existing `recipeparser/adapters/recat_worker.py:399`
  - resolution: Do not add a third stale-running reclaim. Recat and Share keep theirs. Ingest running rows stay with the liveness reaper.
  - non-merge: Recat resumes from params.cursor (recat_worker.py:280-317). Share-accept copy is safe to retry (share_worker.py:178). An ingest has no cursor; claiming a running row again would run the pipeline twice and duplicate recipes. Liveness already ends an abandoned running ingest and that row is never claimed again.
- ADJACENT: `heavy_slot` — responsibility `limit how much Gemini work one process runs at once` — existing `recipeparser/core/rate_limiter.py:69`
  - resolution: Keep both. heavy_slot is one process-wide lock around a heavy job. GlobalRateLimiter stays the per-minute window inside a job that holds the slot.
  - non-merge: The limiter sleeps until a call ages out of a 60-second window (rate_limiter.py:89) and still allows many heavy jobs together, which is the OOM. The slot is exclusion across ingest, regen, recat, facts, and embed. The slot decides whether a poll starts; the limiter spaces calls after it has started.
- ADJACENT: `heavy_slot.acquire(False) skip` — responsibility `return from a poll without doing Gemini work` — existing `recipeparser/adapters/recat_worker.py:181`
  - resolution: Keep the AI-pause return and the slot skip as two predicates. Workers try the slot before run_once and return 0 when it is taken.
  - non-merge: Recat returns 0 after the claim, for one paused user, and keeps the job held (recat_worker.py:181-186). The slot is process-wide and is checked so a busy ingest does not start another heavy poll. A paused user must not block every other job, and a taken slot must not be reported as that user's pause.
- ADJACENT: `ingest dispatcher loop` — responsibility `poll for work and run it off the event loop` — existing `recipeparser/adapters/regen_worker.py:218`
  - resolution: Start the dispatcher as its own lifespan task, same shape as liveness (api.py:195), on IngestJobs. Do not add ingest_worker.py and do not append it to the run_workers list.
  - non-merge: run_workers awaits every run_once in one serial round (regen_worker.py:247-249), and that round also drives share-copy and maintenance. A claimed ingest holds its turn for the whole cookbook plus a quota wait, so placing it in that round would stop those polls. The separate task still claims through the shared pending helper.

### Two-owner counts

- insert a pending ingestion_jobs row and raise on failure: 2
- assign ingestion_jobs.error_reason: 2
- end an ingest row with INTERRUPTED_MESSAGE: 2
- reclaim a stale running ingestion_jobs row: 2

### Document conflicts

- `ARCHITECTURE.md:636` (contradicts): POST /jobs  →  202 { job_id } └─ BackgroundTask: reader.read then engine.extract then INSERT recipes
- `ARCHITECTURE.md:648` (contradicts): GET /jobs/{job_id} answers from the in-memory registry of running jobs (JobStatusResponse): status is the pipeline controller's state, and a job that has finished, or is not the caller's, is a 404.
- `README.md:285` (contradicts): GET /jobs/{job_id}, POST /jobs/{job_id}/pause, POST /jobs/{job_id}/resume | Over the in-memory job registry; Cayenne calls none of them.
- `GEMINI.md:140` (contradicts): API Flow (fire-and-forget): POST /jobs → 202 { job_id } └─ BackgroundTask: read → extract → upload images → INSERT recipes → DONE

## hardening

### Claim verdicts

#### C29 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:190 starts ingest immediately, and recipeparser/adapters/api.py:179 runs RegenWorker.run_once (recipeparser/adapters/regen_worker.py:77), RecatWorker.run_once (recipeparser/adapters/recat_worker.py:159), EmbedWorker.run_once (recipeparser/adapters/embed_worker.py:51), and FactsWorker.run_once (recipeparser/adapters/facts_worker.py:82) on a separate task via recipeparser/adapters/regen_worker.py:249 asyncio.to_thread.`
- reasoning: Overlap is two heavy Gemini workloads in one process: submit's create_task plus the four worker polls. A process-wide lock those entry points share is the single owner of heavy execution (rung 2). acquire(False) then return idle refuses that poll; it does not repair a row. Dropping a second submit would not stop regen/recat/facts/embed, and the spec rejects dropping submits. to_thread is already how run_once leaves the event loop, so the dispatcher can block in Lock.acquire the same way.

#### C30 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:281 and recipeparser/adapters/ingest_api.py:190 call asyncio.create_task(ingest.run) immediately after recipeparser/adapters/job_records.py:57 inserts status=running.`
- reasoning: The producer of two in-flight ingests is submit, at both POST /jobs and POST /jobs/file. The design removes those create_task calls and inserts status=pending, so only the dispatcher starts a claimed job. That hardens the producer (single starter) rather than reconciling two running pipelines after the fact.

#### C31 — SURVIVED
- evidence: `recipeparser/gemini.py:412 raises DailyQuotaExhaustedError when recipeparser/core/quota_wait.py:111 current() is None, and recipeparser/gemini.py:414 calls policy.wait otherwise. recipeparser/core/quota_wait.py:44 already takes an injectable sleep.`
- reasoning: The abort is produced at the daily-quota branch when no policy is installed. Installing QuotaWait changes that same branch to wait, and give-up still raises from QuotaWait.wait. The spec does not add a pass over rows already finalized error. Chunked job_signal.sleep is a callable passed as the existing sleep argument, not a second waiter.

#### C60 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:235 updates status=running matching the id and the status just read; recipeparser/adapters/share_worker.py:167 does the same without stage. Stale-running selects stay at recipeparser/adapters/recat_worker.py:228 and recipeparser/adapters/share_worker.py:154; cancelled IDLE is recipeparser/adapters/share_worker.py:159.`
- reasoning: The pending CAS is copied in two workers. A helper parameterized by kind and extra update columns is one write path for that branch (rung 2). Recat's stage=CATEGORIZING is an extra column on that update, not a reason to keep a third copy. Stale reclaim, share wind-down, and the ingest path check are different predicates and stay outside the helper. The helper does not repair a double-claimed row; the CAS refuses the loser.

#### C32 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:218 selects kind=recategorize and status=pending, recipeparser/adapters/recat_worker.py:223 leaves prior_status pending when that select hits, and recipeparser/adapters/recat_worker.py:247 returns the row only when the update matched.`
- reasoning: The pending branch is a compare-and-swap: update status to running only while the row is still the status that was read. When the pending select found the row, that status is pending. The same method also reclaims stale running; the pending match is still there to extract.

#### C33 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:105 defines install, recipeparser/core/quota_wait.py:111 defines current, recipeparser/core/quota_wait.py:91 calls self._sleep once with the full remaining delay, and recipeparser/adapters/cli.py:238 already constructs QuotaWait(on_pause=...).`
- reasoning: sleep and on_pause are constructor arguments today. A server wrapper that loops job_signal.sleep can be passed as sleep because wait() delegates the whole delay to that one callable. No second waiter class is required.

#### C34 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:85 JobSignal.wait touches before and after the wait and calls raise_if_cancelled, which raises JobCancelledError at recipeparser/core/job_signal.py:56. recipeparser/adapters/ingest_liveness.py:129 stalls a job whose idle_seconds reach STALL_MINUTES (recipeparser/adapters/ingest_liveness.py:46, 10).`
- reasoning: job_signal.sleep at lines 135-141 calls wait when a signal is current, so each short chunk both refreshes liveness and raises JobCancelledError on cancel. One sleep of hours would still trip the 10-minute stall, because wait touches only at the ends; the design's ~30s loop is what makes this hook sufficient, and the hook accepts that loop.

#### C35 — SURVIVED
- evidence: `recipeparser/adapters/api.py:179 creates the run_workers task, and recipeparser/adapters/api.py:195 creates a separate liveness task in the same lifespan; recipeparser/adapters/api.py:207 stops both.`
- reasoning: Lifespan already starts a background task that is not run_workers. A dispatcher task has that precedent and is stopped by the same shutdown list.

#### C36 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:182 writes kind, recipeparser/adapters/jobs_api.py:185 writes status=pending, and recipeparser/adapters/jobs_api.py:191 writes params. recipeparser/adapters/job_records.py:54 is the ingest insert, which does not name those keys today. docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:421 documents kind and params jsonb as existing columns.`
- reasoning: Recategorise already inserts the columns the ingest queue needs. JobRecords.create builds a plain insert dict and can add the same keys. Its current swallow-on-failure is a contract the spec changes to raise; the method is the hook for that change.

#### C37 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:185 writes pending, recipeparser/adapters/job_records.py:57 writes running, recipeparser/adapters/jobs_api.py:291 writes cancelled, recipeparser/adapters/job_sink.py:239 writes done, and recipeparser/adapters/ingest_jobs.py:419 writes error. docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md:401 records the CHECK as pending, running, done, and error; docs/superpowers/plans/2026-09-13-recategorise-endpoint.md:27 records cancelled as added to that check.`
- reasoning: All five statuses are already stored. Pause stays an in-memory FSM overlay. The spec introduces no new ingestion_jobs.status value.

#### C38 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:81 returns {code, host} and recipeparser/adapters/ingest_jobs.py:423 puts it on the finalize payload as error_reason. CHANGELOG.md:955 documents ingestion_jobs.error_reason as that JSON object.`
- reasoning: Finalize already writes a structured error_reason object on the job row. A running-row quota_wait object uses that same column. No in-repo DDL spells the type jsonb; the live write is a JSON object with a code field, which is the hook the quota_wait object needs. It does not go through job_error_reason, whose return type is only dict[str, str].

#### C54 — SURVIVED
- evidence: `recipeparser/adapters/regen_worker.py:249 awaits asyncio.to_thread(w.run_once), and recipeparser/adapters/ingest_api.py:234 already uses asyncio.to_thread for blocking file copy off the loop.`
- reasoning: to_thread is how this process runs a blocking callable off the event loop. Lock.acquire is the same shape as run_once: a blocking call the dispatcher can pass to to_thread, then release on the loop thread.

#### C55 — SURVIVED
- evidence: `recipeparser/usage.py:42 declares ai_context, recipeparser/usage.py:161 sets it inside attributed with job_id, recipeparser/adapters/ingest_jobs.py:310 enters attributed(user_id, import, job_id) around the run, and recipeparser/core/pipeline.py:361 copies that context onto each chunk worker.`
- reasoning: The import job id is already in the ContextVar Gemini runs under. on_pause and on_resume, called from QuotaWait.wait on that worker, can read it. Recat also sets a job_id (recipeparser/adapters/recat_worker.py:188) but with action recat, so gating the row write on action==import matches the live bindings.

#### C56 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:83 selects ingestion_jobs by id and user_id. recipeparser/adapters/jobs_api.py:277 reads that row, and recipeparser/adapters/jobs_api.py:279 raises 404 when it is missing. recipeparser/adapters/jobs_api.py:266 states never 403.`
- reasoning: The owner-scoped select exists and returns None rather than 403. Cancel already maps that None to 404. GET can call the same function and widen the select; it does not need a second owner check.

#### C57 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:237 sets stage=CATEGORIZING in the claim update. recipeparser/adapters/share_worker.py:165 says stage stays queued IDLE, and recipeparser/adapters/share_worker.py:169 updates only status and updated_at.`
- reasoning: The two pending CAS updates differ by that optional column. A helper with extra update columns has both live shapes: Recat passes stage, Share passes none.

#### C58 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:93 succeeded() returns immediately when no episode is open and otherwise clears _episode_started and _resume_at only. recipeparser/gemini.py:449 calls succeeded() after a call that had waited.`
- reasoning: There is no on_resume parameter or call today. succeeded() is the method that already runs when the quota episode ends, and it is the hook a resume callback hangs on. The CLI can pass None.

### Unanchored findings


### Looked for but did not find

- requeue of pending ingest rows: reap_stale_ingests matches pending at recipeparser/adapters/ingest_liveness.py:114 and is the producer of a false interrupt; the design drops pending from that filter instead of adding a recovery pass
- stale-running ingest reclaim: not added; Recat's stale select stays at recipeparser/adapters/recat_worker.py:224 and the spec refuses copying it
- a second waiter class: not added; QuotaWait.sleep at recipeparser/core/quota_wait.py:44 is the existing hook
- a pass that reopens status=error quota jobs: not added; recipeparser/gemini.py:412 waits before the job is finalized when a policy is installed
- a new ingestion_jobs status for queued or quota-wait: not added; pending, running, cancelled, done, and error are already written

### Mechanism traces

- **heavy_slot**
  - invalid state: this process has two or more of ingest.run, RegenWorker.run_once, RecatWorker.run_once, FactsWorker.run_once, and EmbedWorker.run_once executing at once
  - producer: `recipeparser/adapters/regen_worker.py:77`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:35`
- **pending ingest dispatcher**
  - invalid state: two kind=ingest rows are status=running and both have an ingest.run task in flight
  - producer: `recipeparser/adapters/ingest_api.py:190`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:46`
- **QuotaWait on the API**
  - invalid state: an ingestion_jobs row has status=error from DailyQuotaExhaustedError while the daily quota will still reset inside 24 hours
  - producer: `recipeparser/gemini.py:412`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:132`
- **pending claim helper**
  - invalid state: two updates both match the same ingestion_jobs id with status=pending and both set status=running
  - producer: `recipeparser/adapters/recat_worker.py:235`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:95`
- **missing params.path check**
  - invalid state: a kind=ingest status=pending row has params.path set and that path is not a file
  - producer: `recipeparser/adapters/ingest_api.py:233`
  - rung 5 (highest applicable 1); repairs=False
  - hardening rejected because: Resume-after-restart for file uploads is out of scope. No Supabase Storage for uploads. File bytes stay on this VM's temp path in params.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:116`
- **failed-insert temp delete**
  - invalid state: a temp file exists and no ingestion_jobs row stores that path
  - producer: `recipeparser/adapters/ingest_api.py:233`
  - rung 3 (highest applicable 3); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:53`
- **cancel pending temp delete**
  - invalid state: a kind=ingest row is status=cancelled, params.path is set, and that file still exists
  - producer: `recipeparser/adapters/jobs_api.py:290`
  - rung 3 (highest applicable 3); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:216`

## Claims

- **C1** [premise] [load-bearing] (carried): POST /jobs and POST /jobs/file in recipeparser/adapters/ingest_api.py currently call ingest.register, then JobRecords.create, then asyncio.create_task(ingest.run), without a pending claim.
  - spec citation: `ingest_api.py:190`
- **C2** [premise] [load-bearing] (carried): JobRecords.create inserts ingestion_jobs with status=running and does not set kind or params; insert failures are logged and not raised to the caller.
  - spec citation: `adapters/job_records.py`
- **C3** [premise] [load-bearing] (carried): The API process does not call quota_wait.install; gemini._with_backoff raises DailyQuotaExhaustedError when daily_quota_retry_after is set and quota_wait.current() is None.
  - spec citation: `core/quota_wait.py`
- **C4** [premise] [load-bearing] (carried): recipeparser/core/quota_wait.py documents that the server never installs a QuotaWait because a hours-long sleep looks hung to ingest liveness.
  - spec citation: `quota_wait.py`
- **C5** [premise] [load-bearing] (carried): reap_stale_ingests updates kind=ingest rows whose status is pending OR running and whose updated_at is older than LEASE_MINUTES, writing INTERRUPTED_MESSAGE.
  - spec citation: `None`
- **C6** [premise] [load-bearing] (carried): GET /jobs/{id} uses the in-process active_jobs registry (_owned_controller) and returns 404 when the job is not in that dict, including queued or finished jobs that exist only as rows.
  - spec citation: `None`
- **C7** [premise] [load-bearing] (carried): RecatWorker._claim compare-and-swaps the oldest pending kind=recategorize row to running, and also reclaims stale running recategorise jobs.
  - spec citation: `recat_worker.py:217-238`
- **C8** [premise] [load-bearing] (carried): ingestion_jobs.kind defaults to ingest and params is jsonb already (Cayenne migration 013); this repository documents that the existing ingest insert which names neither column still works. Verify that condition still holds in this repo (docs/comments/tests), not by assuming the live database.
  - spec citation: `None`
- **C9** [premise] (carried): RecipePipeline defaults to 4 concurrent Gemini chunk workers (MAX_CONCURRENT_API_CALLS).
  - spec citation: `None`
- **C10** [premise] [load-bearing] (carried): QuotaWait.__init__ already accepts on_pause and an injectable sleep; it has no on_resume callback today.
  - spec citation: `quota_wait.py:44`
- **C11** [premise] [load-bearing] (carried): Deferral: IdempotencyCache is in-process memory; a restart can double-submit. Verify adapters/idempotency.py still holds keys only in process.
  - spec citation: `None`
- **C12** [premise] [load-bearing] (carried): Deferral: file uploads are not stored in Supabase Storage; they are copied to a local temp file before the job runs. Verify POST /jobs/file in ingest_api.py still copies to a local temp path.
  - spec citation: `None`
- **C13** [premise] [load-bearing] (carried): Deferral: the recipe beta cap still stops an ingest run; this spec does not change that path. Verify consume_recipe/on_cap still cancel the run.
  - spec citation: `None`
- **C14** [root_cause] [load-bearing] (carried): Immediate create_task of every ingest in the same process as regen/recat/facts/embed, with no run cap, is what allows multiple pipelines and Gemini workers to overlap until the process dies or Gemini quota is burned; liveness then interrupts running rows.
  - spec citation: `ingest_api.py:190`
- **C15** [root_cause] [load-bearing] (carried): The API's missing QuotaWait install is why a daily-quota 429 ends the ingest job instead of waiting, unlike the CLI which installs QuotaWait.
  - spec citation: `core/quota_wait.py`
- **C16** [compensation] [load-bearing] (carried): The in-process task closure holds the URL, text, or temp path that the ingestion_jobs row does not currently persist (create writes source_hint only), so the row cannot be the queue of record today.
  - spec citation: `adapters/job_records.py`
- **C17** [deletion] [load-bearing] (carried): The design removes fire-and-forget start: submit will no longer asyncio.create_task the pipeline and will no longer register before a claim.
  - spec citation: `ingest_api.py:190`
- **C18** [deletion] [load-bearing] (carried): The design removes pending ingest from reap_stale_ingests status filter so queued rows are not treated as dead processes.
  - spec citation: `None`
- **C39** [premise] [load-bearing] (delta): run_workers awaits each Worker.run_once through asyncio.to_thread (regen_worker.py:249), so a blocking Lock.acquire on that event loop would stall HTTP, liveness, and share/maintenance.
  - spec citation: `regen_worker.py:249`
- **C40** [premise] [load-bearing] (delta): IngestJobs.run already enters usage.attributed(user_id, "import", job_id) at ingest_jobs.py:310-311.
  - spec citation: `ingest_jobs.py:310-311`
- **C41** [premise] (delta): After 9.55.11, adapters/api.py is 600 newline-counted lines, ingest_api.py 289, ingest_jobs.py 429, jobs_api.py 311, quota_wait.py 113; the ratchet records only gemini.py and core/measure_facts.py.
  - spec citation: `config/architecture/module_size_ratchet.json`
- **C42** [premise] [load-bearing] (delta): recipeparser/adapters/ingest_worker.py does not exist in the tree.
  - spec citation: `ingest_worker.py`
- **C43** [premise] [load-bearing] (delta): RecatWorker's pending CAS update also sets stage=CATEGORIZING (recat_worker.py:237); ShareWorker's pending CAS leaves stage as queued IDLE (share_worker.py:165-169).
  - spec citation: `recat_worker.py:237`
- **C61** [premise] [load-bearing] (delta): Out of scope: extra uvicorn workers and a second replica. Verify the current API is documented/configured as one process without a second replica in this repo's deploy/docs.
  - spec citation: `None`
- **C62** [premise] [load-bearing] (delta): Out of scope: a new ingestion_jobs.status or stage value (no Cayenne migration). Verify current status/stage values already include pending, running, done, error, cancelled and IDLE.
  - spec citation: `None`
- **C63** [premise] [load-bearing] (delta): Out of scope: re-running a running ingest after a crash. Verify ingest currently has no cursor on running ingest (unlike recat).
  - spec citation: `None`
- **C20** [mandate] [load-bearing] (carried): QuotaWait remains I/O-free in recipeparser/core/; job-row writes are adapter callbacks, so core/ never imports adapters (layer-imports mandate).
  - spec citation: `core/quota_wait.py`
- **C21** [mandate] [load-bearing] (carried): A failed ingestion_jobs insert is raised as HTTP 503, not logged-and-swallowed — fail-loud.
  - spec citation: `jobs_api.py:197-205`
- **C22** [mandate] [load-bearing] (delta): Cancel during quota wait is JobCancelledError via job_signal.sleep, not swallowed by a new broad except in quota_wait.py — quota and cancel propagate.
  - spec citation: `job_signal.py:135-141`
- **C23** [mandate] [load-bearing] (carried): Pause still goes through PipelineController.request_pause / transition, not a direct status assignment on the controller — state-machines mandate.
  - spec citation: `fsm.py:213`
- **C24** [mandate] [load-bearing] (delta): Module size: a module recorded in config/architecture/module_size_ratchet.json may not grow; no other module under recipeparser/ may cross 1,000 lines. After 9.55.11 recorded modules are gemini.py and core/measure_facts.py. Dispatcher lands on IngestJobs in adapters/ingest_jobs.py (not a new ingest_worker.py); api.py only adds a lifespan create_task like liveness; named modules stay under 1,000.
  - spec citation: `config/architecture/module_size_ratchet.json`
- **C45** [mandate] [load-bearing] (delta): File params.path is Path(...).as_posix() before JSON — POSIX paths mandate.
  - spec citation: `None`
- **C46** [mandate] [load-bearing] (delta): Claim and wait-field writes use utc_timestamp() — one clock mandate.
  - spec citation: `None`
- **C47** [mandate] [load-bearing] (delta): Do not add a new broad except in quota_wait.py (fail-loud ratchet).
  - spec citation: `quota_wait.py`
- **C48** [mandate] [load-bearing] (delta): Adapter contracts ARCHITECTURE.md section 10 including the POST /jobs BackgroundTask diagram at line 636: submit no longer starts the pipeline.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C49** [mandate] [load-bearing] (delta): ARCHITECTURE.md section 12 and README.md job table: GET reads the row, not only the in-memory registry.
  - spec citation: `README.md`
- **C25** [shape_fit] [load-bearing] (delta): The ingest queue is the same ingestion_jobs pending + compare-and-swap claim shape RecatWorker already uses, extracted into one helper parameterized by kind and optional extra update columns; Recat, Share, and ingest all call it. Not a new queue table.
  - spec citation: `recat_worker.py:217-238`
- **C26** [shape_fit] [load-bearing] (carried): Daily quota handling extends recipeparser.core.quota_wait.QuotaWait (install in API lifespan) rather than adding a second waiter class.
  - spec citation: `core/quota_wait.py`
- **C27** [shape_fit] [load-bearing] (carried): GET /jobs/{id} will read the caller's ingestion_jobs row via _owned_job_row, instead of remaining registry-only. Do not add a second owner-scoped select.
  - spec citation: `jobs_api.py:70-90`
- **C28** [sweep] [load-bearing] (delta): The fire-and-forget ingest start this design removes is asyncio.create_task in recipeparser/adapters/ingest_api.py only; known sites today ingest_api.py:190 and ingest_api.py:281. Redo this search by behaviour (create_task of ingest.run / pipeline start, insert pending vs running), not only by name.
  - spec citation: `ingest_api.py:190`
- **C50** [shape_fit] [load-bearing] (delta): QuotaWait.sleep on the server is a loop of job_signal.sleep(~30s), not a second wait primitive that reimplements Event.wait plus touch.
  - spec citation: `job_signal.py:135-141`
- **C51** [shape_fit] [load-bearing] (delta): Job id for on_pause/on_resume row writes comes from usage.ai_context when action==import (usage.py:42, ingest_jobs.py:310); do not add a third ContextVar.
  - spec citation: `usage.py:42`
- **C52** [sweep] [load-bearing] (delta): rg stale_running in recipeparser/adapters/ingest_jobs.py is zero today and must stay zero (ingest does not copy Recat's stale-running reclaim). Redo the search.
  - spec citation: `None`
- **C53** [shape_fit] [load-bearing] (delta): The ingest dispatcher lives on IngestJobs in adapters/ingest_jobs.py (that module already owns run), started as a separate lifespan task like liveness (api.py:195-197), not a new ingest_worker.py and not inside run_workers' serial round.
  - spec citation: `api.py:195-197`
- **C29** [mechanism_justification] [load-bearing] (delta): A process-wide heavy_slot threading.Lock is added so regen/recat/facts/embed skip (acquire False) while a claimed ingest including quota wait holds the box. Dispatcher acquires via await asyncio.to_thread(heavy_slot.acquire), never acquire() on the event loop. Dropping concurrent submits was rejected because dropping is not allowed.
  - spec citation: `regen_worker.py:249`
- **C30** [mechanism_justification] [load-bearing] (carried): Pending ingest rows plus a dispatcher are added because the producer of overlap is submit starting work immediately; submit is changed to insert pending only (producer hardened) and a dispatcher runs one claimed job at a time.
  - spec citation: `ingest_api.py:190`
- **C31** [mechanism_justification] [load-bearing] (carried): Installing QuotaWait on the API with chunked sleep hardens the producer of the quota abort (raising DailyQuotaExhaustedError when no policy is installed), rather than adding a new recovery pass after the job has already ended.
  - spec citation: `core/quota_wait.py`
- **C60** [mechanism_justification] [load-bearing] (delta): A shared pending-claim helper is added so Recat, Share, and ingest do not each own the same CAS; extras (Recat stage=CATEGORIZING) stay parameterized. Recat stale-running reclaim, Share cancelled-IDLE wind-down, and ingest heavy_slot plus params.path check stay in each worker.
  - spec citation: `recat_worker.py:217-238`
- **C32** [implementability] [load-bearing] (carried): RecatWorker._claim already implements compare-and-swap of ingestion_jobs pending to running that the helper will extract.
  - spec citation: `recat_worker.py:217-238`
- **C33** [implementability] [load-bearing] (carried): quota_wait.install, quota_wait.current, and QuotaWait(sleep=..., on_pause=...) exist today; sleep is injectable so the server can pass a chunked job_signal.sleep without a second waiter class.
  - spec citation: `quota_wait.py:44`
- **C34** [implementability] [load-bearing] (delta): job_signal.sleep exists at job_signal.py:135-141 and JobSignal.wait touches and raises JobCancelledError (job_signal.py:85-96), so quota-wait chunks can keep liveness alive and honour cancel.
  - spec citation: `job_signal.py:135-141`
- **C35** [implementability] [load-bearing] (carried): API lifespan already starts a background asyncio task besides run_workers (ingest liveness at api.py:195-197), so a separate ingest dispatcher task has a precedent hook.
  - spec citation: `api.py:195-197`
- **C36** [implementability] [load-bearing] (carried): Recategorise insert already writes kind, status=pending, and params on ingestion_jobs; JobRecords.create can be extended to the same columns.
  - spec citation: `None`
- **C37** [implementability] [load-bearing] (carried): ingestion_jobs.status already includes pending, running, cancelled, done, and error; this spec adds no new status.
  - spec citation: `None`
- **C38** [implementability] [load-bearing] (carried): error_reason jsonb is already written on ingest finalize; a running-row quota_wait object can use the same column.
  - spec citation: `None`
- **C54** [implementability] [load-bearing] (delta): asyncio.to_thread exists and regen_worker.py:249 already uses it to run Worker.run_once off the event loop, so the dispatcher can acquire the lock the same way.
  - spec citation: `regen_worker.py:249`
- **C55** [implementability] [load-bearing] (delta): usage.ai_context (usage.py:42) and IngestJobs.run's usage.attributed(..., "import", job_id) at ingest_jobs.py:310-311 already bind job_id for on_pause/on_resume to read.
  - spec citation: `ingest_jobs.py:310-311`
- **C56** [implementability] [load-bearing] (delta): jobs_api._owned_job_row at jobs_api.py:70-90 already selects the caller's ingestion_jobs row by id and user_id (404, never 403).
  - spec citation: `jobs_api.py:70-90`
- **C57** [implementability] [load-bearing] (delta): Recat pending CAS extra column stage=CATEGORIZING is at recat_worker.py:237; Share pending CAS at share_worker.py:165-169 does not set stage — the helper's optional extra update columns have these two live shapes.
  - spec citation: `recat_worker.py:237`
- **C58** [implementability] [load-bearing] (delta): QuotaWait.succeeded() at quota_wait.py:93-99 currently clears episode state with no resume callback; that method is the hook on_resume will hang on.
  - spec citation: `quota_wait.py:93-99`
