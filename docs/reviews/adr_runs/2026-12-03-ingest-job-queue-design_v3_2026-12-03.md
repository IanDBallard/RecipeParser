# Adversarial design review — full detail

Spec: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md` @ `158c93752a91c879bc2b275399b117abda87b19f`
Kinds: defect, feature
Outcome: **BLOCKED**
Claims: 58 · Reviewers: 4 · Converged: 0

## Blocking reasons

- load-bearing claim C49 (mandate) is REFUTED: ARCHITECTURE.md:648-651 is the GET-from-registry contract: GET answers from the in-memory registry and a finished job is 404. README.md:285 says GET, pause, and resume are over that registry. GEMINI.md:140 is the heading "API Flow (fire-and-forget)", not that contract. The GET line in that diagram is GEMINI.md:145, and it gives a response shape without the registry or the 404. Section 12 does start at ARCHITECTURE.md:684, describes the PowerSync observer, and does not mention GET (the file's only GET lines are 645 and 648), so the spec's refusal of a GET edit there matches the text. The claim still calls GEMINI.md:140 part of the GET-from-registry contract.
- mandate claim C49 is REFUTED: ARCHITECTURE.md:648-651 is the GET-from-registry contract: GET answers from the in-memory registry and a finished job is 404. README.md:285 says GET, pause, and resume are over that registry. GEMINI.md:140 is the heading "API Flow (fire-and-forget)", not that contract. The GET line in that diagram is GEMINI.md:145, and it gives a response shape without the registry or the 404. Section 12 does start at ARCHITECTURE.md:684, describes the PowerSync observer, and does not mention GET (the file's only GET lines are 645 and 648), so the spec's refusal of a GET edit there matches the text. The claim still calls GEMINI.md:140 part of the GET-from-registry contract.

## Absorptions

- SUBSUMED: 'pending claim helper parameterized by kind and extra update columns' shares responsibility 'select the oldest pending ingestion_jobs row of one kind and compare-and-swap it to running' with recipeparser/adapters/recat_worker.py:220 — Generalize the pending branch, do not add a third copy. One helper takes kind and the extra update columns. Recat's pending select and its stage=CATEGORIZING update (recat_worker.py:237), Share's pending select and status-only update (share_worker.py:149 and :167), and the ingest claim all call it. Recat's stale-running fallback (recat_worker.py:224-229) and Share's cancelled-IDLE select (share_worker.py:157-163) stay in the workers.
- PARTIAL_OVERLAP: 'JobRecords.create insert of kind=ingest, status=pending, params' shares responsibility 'insert an ingestion_jobs row as pending with kind and params so a worker can claim it' with recipeparser/adapters/jobs_api.py:179 — Shared responsibility: persist a claimable pending ingestion_jobs row (kind, params, status pending, stage IDLE, timestamps). Recategorise already does this inline (jobs_api.py:179-196). After this design JobRecords.create does it again for ingest, and accept_recipe_share still queues a share_accept row inside its RPC (shares_api.py:230). Common abstraction: one Python queue_job(kind, user_id, params, source_hint) that writes those shared columns. Recat keeps the category ownership checks, then calls it. Ingest keeps the temp file and calls it. The share RPC does not move: the row is created in the same transaction that sets the share to accepting (share_worker.py:199).
- PARTIAL_OVERLAP: 'ingest submit handler that maps a failed insert to HTTP 503' shares responsibility 'turn a failed ingestion_jobs insert into HTTP 503 and log it' with recipeparser/adapters/jobs_api.py:197 — Shared responsibility: a queue insert that raises becomes a logged HTTP 503. That handler already exists for recategorise (jobs_api.py:197-205). Copying it into ingest_api adds a second broad handler. Common abstraction: one helper that logs and raises HTTP 503. Both endpoints call it. Ingest's deletion of the temp file stays outside the helper, before the raise. The fail-loud baseline still moves if the helper's except lives in a file that did not have one.
- IDENTICAL: 'IngestJobs.run QuotaWait install and install(None) in finally' shares responsibility 'install the process quota policy for one run and clear it afterwards' with recipeparser/adapters/cli.py:238 — Call the existing quota_wait.install at the start of the claimed run and quota_wait.install(None) in that run's finally, as the CLI does at cli.py:248. Do not add a second installer and do not install from the lifespan.
- SUBSUMED: 'QuotaWait.wait_when predicate' shares responsibility 'decide whether this caller sleeps out a used-up daily quota or raises' with recipeparser/core/quota_wait.py:58 — Add the optional predicate to the existing QuotaWait.wait. None keeps today's always-sleep, which is the CLI. Do not add a second waiter class. The raise for a set action other than import happens at the top of wait, before on_pause and before sleep.
- SUBSUMED: 'server quota sleep as a loop of job_signal.sleep chunks' shares responsibility 'sleep until the quota should have reset, waking for cancel and recording activity' with recipeparser/core/job_signal.py:135 — Pass a loop of the existing job_signal.sleep(QUOTA_WAIT_CHUNK_SECS) as QuotaWait's existing sleep callable (quota_wait.py:44 and :91). Do not add a sleep or wait function beside job_signal.sleep.
- PARTIAL_OVERLAP: 'dispatcher finalizes a pending file whose path is missing with INTERRUPTED_MESSAGE' shares responsibility 'end an ingest row that cannot continue with the interrupted sentence' with recipeparser/adapters/ingest_liveness.py:110 — Shared responsibility: write status error, stage ERROR, and INTERRUPTED_MESSAGE. reap_stale_ingests already builds that payload (ingest_liveness.py:107-114). The dispatcher will write the same sentence for one claimed row whose file is gone. Common abstraction: one interrupted payload builder both call. The reaper keeps its set filter (kind ingest, status running, updated_at older than the lease). The dispatcher keeps the single-row missing-path check. The sentence and the status and stage fields collapse into the builder.
- SUBSUMED: "GET /jobs/{id} reads the caller's row" shares responsibility "select the caller's ingestion_jobs row by id and user_id, 404 never 403" with recipeparser/adapters/jobs_api.py:70 — get_job_status calls the existing _owned_job_row and widens that select if status is not enough. Do not add a second owner-scoped select. After the row read, overlay paused, pausing, or cancelling from the local controller when this process holds one.
- PARTIAL_OVERLAP: 'non-import daily-quota 429 raises inside QuotaWait.wait' shares responsibility 'a daily-quota 429 raises DailyQuotaExhaustedError and does not sleep' with recipeparser/gemini.py:412 — Shared responsibility: refuse to sleep on a used-up daily quota. gemini._with_backoff already raises when quota_wait.current() is None (gemini.py:412-413). wait_when adds the same outcome inside QuotaWait.wait when a policy is installed and the action is set and is not import. Common abstraction: the sleep-or-raise decision lives in QuotaWait.wait. The None branch stays the case where no run has installed a policy, because gemini.py is not edited. What collapses into wait_when is the per-action decision. What stays in gemini is only the no-policy raise. Do not add a second policy object or a per-worker waiter.
- SUBSUMED: 'QuotaWait.on_resume' shares responsibility 'tell the caller that a quota pause has ended' with recipeparser/core/quota_wait.py:45 — Add on_resume beside the existing on_pause parameter and call it from succeeded() after clearing episode state. The CLI passes None. Do not add a second callback channel.

## refuter

### Claim verdicts

#### C1 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:126 registers, recipeparser/adapters/ingest_api.py:189 creates, and recipeparser/adapters/ingest_api.py:281 schedules the file job; recipeparser/adapters/ingest_api.py:190 is the URL create_task.`
- reasoning: POST /jobs calls ingest.register, then JobRecords.create, then asyncio.create_task(ingest.run). POST /jobs/file does the same at lines 250, 280, and 281. Neither path inserts status pending or CAS-claims a row.

#### C2 — SURVIVED
- evidence: `recipeparser/adapters/job_records.py:57 sets status running; recipeparser/adapters/job_records.py:69 logs the insert exception and does not raise. The docstring at recipeparser/adapters/job_records.py:45 says the same.`
- reasoning: The insert dict at lines 54-67 has status running and source_hint and omits kind and params. A failed insert is logged in the except and is not re-raised.

#### C5 — SURVIVED
- evidence: `recipeparser/adapters/ingest_liveness.py:114 filters pending and running; recipeparser/adapters/ingest_liveness.py:110 writes INTERRUPTED_MESSAGE. LEASE_MINUTES is recipeparser/adapters/ingest_liveness.py:42.`
- reasoning: reap_stale_ingests updates kind=ingest rows whose status is pending or running and whose updated_at is older than LEASE_MINUTES, and it sets error_message to INTERRUPTED_MESSAGE.

#### C6 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:227 calls _owned_controller; recipeparser/adapters/jobs_api.py:56 404s when active_jobs has no entry. Cancel's row read is the separate helper at recipeparser/adapters/jobs_api.py:70.`
- reasoning: GET /jobs/{id} answers only from the in-process registry. An id that is not registered, including one that exists only as a database row, misses the dict and returns 404. This handler does not read ingestion_jobs.

#### C7 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:220 selects the oldest pending kind=recategorize row; recipeparser/adapters/recat_worker.py:404 selects stale running recategorize rows; the CAS update is recipeparser/adapters/recat_worker.py:237.`
- reasoning: RecatWorker._claim orders pending kind=recategorize rows by created_at, limit 1, then compare-and-swaps status to running. If none are pending, it reclaims one stale running recategorize row through the same CAS, also matching updated_at.

#### C8 — SURVIVED
- evidence: `Cayenne supabase/migrations/013_recipe_edit_columns.sql:54 through :56 match docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:12 exactly.`
- reasoning: Opened the sibling Cayenne migration. Lines 54-56 are alter table ingestion_jobs, add column kind text not null default ingest, and add column params jsonb not null default {}. A line-by-line comparison with the spec quote was equal, including spacing.

#### C10 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:44 accepts sleep and recipeparser/core/quota_wait.py:45 accepts on_pause. succeeded at recipeparser/core/quota_wait.py:93 takes no resume callback. recipeparser/adapters/cli.py:238 passes only on_pause.`
- reasoning: QuotaWait.__init__ takes an injectable sleep and on_pause. The module has no on_resume parameter and no wait_when. The only production constructor call passes on_pause alone.

#### C11 — SURVIVED
- evidence: `recipeparser/adapters/idempotency.py:9 says in process memory; recipeparser/adapters/idempotency.py:54 stores keys in an OrderedDict. The process instance is created at recipeparser/adapters/api.py:448.`
- reasoning: IdempotencyCache keeps (user, key) entries in an in-memory OrderedDict guarded by a lock. The module has no database, file, or storage write.

#### C12 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:233 copies the upload into a NamedTemporaryFile. The module's only storage upload is recipeparser/adapters/ingest_api.py:156, on the URL submit.`
- reasoning: POST /jobs/file spools the upload to a local temp path and later unlinks it inside the read closure. That handler never calls upload_image_to_storage or any Supabase Storage API.

#### C14 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:281 starts a second ingest the same way as recipeparser/adapters/ingest_api.py:190. recipeparser/adapters/api.py:179 runs regen, recat, embed, and facts in that process. recipeparser/core/pipeline.py:344 caps threads inside one pipeline only.`
- reasoning: Every accepted ingest is create_task'd immediately, with no in-flight limit. The four Gemini workers are asyncio tasks in the same API process. The only concurrency number is per RecipePipeline thread pool, so an ingest task overlaps those workers and another ingest.

#### C15 — SURVIVED
- evidence: `recipeparser/gemini.py:413 raises DailyQuotaExhaustedError when quota_wait.current() is None. recipeparser/gemini.py:362 identifies the daily 429. recipeparser/adapters/cli.py:238 installs QuotaWait, whose wait sleeps at recipeparser/core/quota_wait.py:91.`
- reasoning: The only production quota_wait.install calls are the CLI install and its finally clear. With no policy installed, a daily-quota 429 becomes DailyQuotaExhaustedError. The CLI installs QuotaWait, and wait sleeps until the reset or the 24-hour give-up.

#### C16 — SURVIVED
- evidence: `recipeparser/adapters/job_records.py:63 writes source_hint and line 57 writes status running, with no params key. recipeparser/adapters/ingest_api.py:189 passes body.url or None. The temp path is closed over at recipeparser/adapters/ingest_api.py:266 and is not passed to create at recipeparser/adapters/ingest_api.py:280.`
- reasoning: create persists source_hint and status running and does not write params. A URL submit therefore stores the URL, while a text-only submit stores None and leaves the text off the row. The file submit stores the filename, and the temp path remains only in the request closure.

#### C17 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:53 removes both calls from submit. docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:144 runs register and run only after the claim. The current calls are recipeparser/adapters/ingest_api.py:190 and recipeparser/adapters/ingest_api.py:281.`
- reasoning: The design says POST /jobs and POST /jobs/file do not call asyncio.create_task(ingest.run) and do not call ingest.register before a claim. Register and run move to the dispatcher after the claim. Those are the two current submit sites.

#### C18 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:227 keeps only status running, and line 301 drops pending from the filter. The live filter includes pending at recipeparser/adapters/ingest_liveness.py:114.`
- reasoning: The design changes reap_stale_ingests to kind=ingest and status=running only, and it states that a pending ingest is the queue rather than a dead process. That removes pending from the filter that today reaps it.

#### C39 — SURVIVED
- evidence: `recipeparser/adapters/regen_worker.py:247 walks workers one at a time and recipeparser/adapters/regen_worker.py:249 awaits asyncio.to_thread(w.run_once). recipeparser/adapters/api.py:179 schedules that coroutine on the API loop.`
- reasoning: run_workers awaits each Worker.run_once through asyncio.to_thread before starting the next worker. A blocking Lock.acquire on that event loop would stop the loop from reaching the next await, so the rest of the round would not start.

#### C40 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:310 enters usage.attributed(user_id, import, job_id) inside IngestJobs.run at recipeparser/adapters/ingest_jobs.py:270. recipeparser/adapters/ingest_api.py:190 is what schedules that run.`
- reasoning: IngestJobs.run wraps the job body in usage.attributed with user_id, action import, and job_id. That is the entry the submit tasks reach.

#### C42 — SURVIVED
- evidence: `git ls-files at 158c937 listed no recipeparser/adapters/ingest_worker.py. The adapters package listing includes recipeparser/adapters/ingest_jobs.py:270, which defines IngestJobs.run, and no ingest_worker module.`
- reasoning: recipeparser/adapters/ingest_worker.py is not in the tree at the reviewed commit. run lives on IngestJobs.

#### C43 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:237 sets stage CATEGORIZING on the pending CAS. recipeparser/adapters/share_worker.py:169 updates status and updated_at only, and recipeparser/adapters/share_worker.py:165 leaves stage IDLE.`
- reasoning: Recat's claim update, used for the pending compare-and-swap, sets stage to CATEGORIZING. Share's pending claim update does not set stage.

#### C70 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238 installs QuotaWait and recipeparser/adapters/cli.py:248 clears it with quota_wait.install(None) in a finally. A search of that file found no usage.attributed call.`
- reasoning: cli.py installs QuotaWait for the run and removes it in a finally. It never calls usage.attributed, and it does not import usage.

#### C72 — SURVIVED
- evidence: `recipeparser/adapters/regen_worker.py:151 catches DailyQuotaExhaustedError, recipeparser/adapters/regen_worker.py:155 calls _release_claim, and recipeparser/adapters/regen_worker.py:156 re-raises. The release helper is recipeparser/adapters/regen_worker.py:161.`
- reasoning: On DailyQuotaExhaustedError, regen calls _release_claim and then re-raises. The same handler also covers JobCancelledError. _release_claim itself skips the clear once the lease margin has passed, and still returns to the re-raise.

#### C74 — SURVIVED
- evidence: `recipeparser/usage.py:22 names the actions. Call sites are recipeparser/adapters/regen_worker.py:102, recipeparser/adapters/recat_worker.py:188, recipeparser/adapters/facts_worker.py:103, recipeparser/adapters/embed_worker.py:68, recipeparser/adapters/recipe_images_api.py:315, recipeparser/adapters/api.py:389, recipeparser/adapters/shopping_api.py:122, and the only import call at recipeparser/adapters/ingest_jobs.py:310.`
- reasoning: regen, recat, facts, embed, picture, search, and classify each enter usage.attributed with their own action. Under recipeparser, the only call whose action is import is IngestJobs.run.

### Unanchored findings


### Looked for but did not find

- a process-wide lock, semaphore, or heavy_slot around ingest create_task in recipeparser/
- a second recipeparser usage.attributed call whose action is import
- quota_wait.install under recipeparser/adapters anywhere other than cli.py
- on_resume or wait_when in recipeparser/core/quota_wait.py
- a Supabase Storage upload on the POST /jobs/file path in recipeparser/adapters/ingest_api.py
- recipeparser/adapters/ingest_worker.py in git ls-files at 158c937

## compliance

### Claim verdicts

#### C20 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:184; GEMINI.md:152; recipeparser/core/quota_wait.py:44`
- reasoning: Layer imports says recipeparser/core/ must never import recipeparser/io/ or recipeparser/adapters/ (config/architecture/ARCHITECTURE.md:184-186; the same sentence is GEMINI.md:152). quota_wait.py imports only the stdlib and recipeparser.exceptions (lines 16-22). sleep and on_pause are already injected callables (quota_wait.py:44-45). The design adds wait_when and on_resume the same way and does not import adapters or usage, so QuotaWait stays in core/ without an adapter import.

#### C21 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:37; recipeparser/adapters/jobs_api.py:202; recipeparser/adapters/job_records.py:69`
- reasoning: Fail loud says failures must not disappear and an except Exception must not swallow the error (config/architecture/ARCHITECTURE.md:37-39). jobs_api.py:197-205 is that recategorise insert: it logs and raises HTTPException 503 (jobs_api.py:202-204), and the comment at 198-200 says the insert is raised. The ingest create it replaces logs and does not re-raise (job_records.py:69-82). Copying the 503 raise matches the contract and is not a log-and-swallow.

#### C22 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:56; recipeparser/core/job_signal.py:141; recipeparser/core/quota_wait.py:87`
- reasoning: job_signal.sleep (job_signal.py:135-141) calls signal.wait, and raise_if_cancelled raises JobCancelledError (job_signal.py:51-56). Quota and cancel propagate says a cancel ends the job as cancelled (config/architecture/ARCHITECTURE.md:77-78). The only broad except in quota_wait.py wraps on_pause at line 87; the sleep at line 91 is outside it. The design adds no second broad except there, and the file's recorded count is 1 (config/architecture/fail_loud_ratchet.json:32).

#### C23 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:225; recipeparser/core/fsm.py:215; recipeparser/adapters/jobs_api.py:238`
- reasoning: State machines says a run's status changes only through PipelineController.transition or transition_or_raise, and no other code assigns status (config/architecture/ARCHITECTURE.md:225-227). request_pause at fsm.py:213 calls transition("pause") at fsm.py:215; the assignment is inside transition (fsm.py:191). The pause endpoint calls request_pause and only reads controller.status.value (jobs_api.py:238-239). The design keeps that path and does not assign controller.status.

#### C24 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:64; config/architecture/module_size_ratchet.json:3; recipeparser/gemini.py:1948; recipeparser/adapters/ingest_jobs.py:430`
- reasoning: Module size says a module recorded in module_size_ratchet.json may not grow, and no other module may cross 1,000 lines (config/architecture/ARCHITECTURE.md:62-65). The ratchet's only records are recipeparser/core/measure_facts.py at 1115 and recipeparser/gemini.py at 1948. gemini.py ends at line 1948 and the design does not edit it. The dispatcher is placed on IngestJobs; ingest_jobs.py ends at 430, api.py at 600, ingest_api.py at 290, jobs_api.py at 312, and quota_wait.py at 113.

#### C45 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:175`
- reasoning: POSIX paths says a path persisted to YAML or JSON uses Path.as_posix(), and str(path) is not passed into a serialization payload (config/architecture/ARCHITECTURE.md:175-176). The design writes the file param with Path(tmp_path).as_posix() before JSON, which is that rule.

#### C46 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:216; recipeparser/core/clock.py:18; recipeparser/adapters/recat_worker.py:50`
- reasoning: One clock says a stored timestamp is written with recipeparser/core/clock.py's utc_timestamp (config/architecture/ARCHITECTURE.md:215-216). utc_timestamp is defined at clock.py:18. The pending claim the design copies already writes updated_at through _now, which returns utc_timestamp() (recat_worker.py:49-50 and recat_worker.py:237). The design uses that function for claim and wait-field writes.

#### C47 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:57; config/architecture/fail_loud_ratchet.json:16; recipeparser/adapters/job_records.py:69; recipeparser/adapters/ingest_api.py:220`
- reasoning: The fail-loud ratchet sentence is: "A change that adds a broad handler on purpose raises that file's count in the baseline itself, so the rise is visible in review" (config/architecture/ARCHITECTURE.md:57-58). quota_wait.py has one broad except (quota_wait.py:87) and is recorded at 1 (fail_loud_ratchet.json:32); the design keeps that count. job_records.py is recorded at 5 (fail_loud_ratchet.json:16) and the create swallow is the except at job_records.py:69, so removing it makes that baseline fall. ingest_api.py is absent from the ratchet (the keys jump from household_api.py to ingest_jobs.py) and its handlers are ImageStoreError (ingest_api.py:157) and ValueError (ingest_api.py:220), so the copied except Exception is its first broad handler and the quoted sentence requires that file's baseline to rise.

#### C48 — SURVIVED
- evidence: `ARCHITECTURE.md:636; recipeparser/adapters/ingest_api.py:190`
- reasoning: Section 10's fire-and-forget diagram is ARCHITECTURE.md:633-646, and line 636 is the BackgroundTask arm under POST /jobs. Submit currently starts that work with asyncio.create_task (ingest_api.py:190 and ingest_api.py:281). The design stops the endpoint from starting the pipeline, so that diagram is a change surface.

#### C49 — REFUTED
- evidence: `ARCHITECTURE.md:648; README.md:285; GEMINI.md:140; GEMINI.md:145; ARCHITECTURE.md:684`
- reasoning: ARCHITECTURE.md:648-651 is the GET-from-registry contract: GET answers from the in-memory registry and a finished job is 404. README.md:285 says GET, pause, and resume are over that registry. GEMINI.md:140 is the heading "API Flow (fire-and-forget)", not that contract. The GET line in that diagram is GEMINI.md:145, and it gives a response shape without the registry or the 404. Section 12 does start at ARCHITECTURE.md:684, describes the PowerSync observer, and does not mention GET (the file's only GET lines are 645 and 648), so the spec's refusal of a GET edit there matches the text. The claim still calls GEMINI.md:140 part of the GET-from-registry contract.

#### C66 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:237; cy:supabase/migrations/013_recipe_edit_columns.sql:54`
- reasoning: Cross-repository rules says a spec that cites Cayenne uses the cy: prefix and quotes the rule it relies on (config/architecture/ARCHITECTURE.md:237-239). The spec cites cy:supabase/migrations/013_recipe_edit_columns.sql and quotes the alter. Lines 54-56 of that sibling migration are the quoted statement: add column kind text not null default 'ingest', and add column params jsonb not null default '{}'::jsonb.

### Unanchored findings


### Looked for but did not find

- Fail loud: the ingest insert is raised as HTTP 503 rather than swallowed — the section's failure-must-not-disappear rule is what the design applies
- Fail-loud ratchet: named, and the quota_wait, job_records, and ingest_api counts match the baseline file
- Module size: named; recorded modules are only gemini.py and core/measure_facts.py, and the edited modules are under 1,000 lines
- No shims: no compatibility re-export, legacy fallback, or hasattr probe is added; the no-client skip of the insert is the current create path
- Measure facts: gemini.py and core/measure_facts.py are not edited and no fact field is added
- POSIX paths: named; the file param uses Path.as_posix() before JSON
- Build artifacts: the design stages no dist/ or build/ tree
- Layer imports: named; QuotaWait keeps adapter and usage access in injected callables
- Model SDK owners: the new adapter pieces do not import google.genai or anthropic
- One clock: named; claim and wait-field timestamps go through utc_timestamp
- State machines: the spec requires PipelineController.request_pause/transition and forbids assigning controller.status, which is this section, checked at fsm.py:213 and jobs_api.py:238
- Class cohesion: named; the dispatcher stays on IngestJobs rather than a second class
- Cross-repository rules: the spec uses the cy: prefix and quotes the kind/params alter
- Post-merge: no deploy, worktree, changelog, or roadmap-tracking surface
- High-frequency provider interface: doctrine says not to enforce it; the design adds no provider
- GEMINI.md Development Conventions, data models and error hierarchy: recipe models are unchanged, and the new raises are DailyQuotaExhaustedError and JobCancelledError
- ARCHITECTURE.md §4 Externalized FSM: the design does not change the transition table; pause still enters through request_pause
- ARCHITECTURE.md §10 and §12: both are named; §12 was checked for a GET mention and has none

### Unstated mandates

- Quota and cancel propagate — the design adds an except Exception that re-raises the insert failure as HTTPException, and config/architecture/ARCHITECTURE.md:92-94 says re-raising as another type does not let JobCancelledError or DailyQuotaExhaustedError through. The recategorise handler is legal only because jobs_api.py:197 carries fail-loud.quota-cancel-ok. The spec never names this section, including for the quota-wait path that raises both errors.

## sweeper

### Claim verdicts

#### C25 — SURVIVED
- evidence: `recipeparser/adapters/share_worker.py:149 recipeparser/adapters/recat_worker.py:220`
- reasoning: Searched for oldest-pending ingestion_jobs selects and status compare-and-swap (.eq status pending, order created_at, limit 1, then update matching id and status). Only two exist: RecatWorker._claim at recat_worker.py:218-238 and ShareWorker._claim at share_worker.py:147-170. Both select kind plus status=pending, then CAS to running. Recat's update also sets stage=CATEGORIZING (line 237); Share's does not (lines 167-170). Lines 224-229 of the cited range are the stale-running fallback, which stays outside a helper parameterized by kind and extra update columns. No second queue table: regen, facts, and embed claim recipe rows by RPC, and asyncio.Queue is not used for jobs.

#### C26 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:34 recipeparser/gemini.py:414`
- reasoning: Searched for a second daily-quota waiter (QuotaWait, policy.wait, class *Wait). The only class is QuotaWait. wait() always sleeps today (quota_wait.py:58-91). sleep is already an optional constructor argument defaulting to time.sleep (line 44), which is the extension point for a wait_when predicate. None meaning always-wait matches the CLI, which never calls usage.attributed and is the only production installer (cli.py:238). gemini._with_backoff is the only production caller of policy.wait (gemini.py:414). No second waiter class.

#### C27 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:277 recipeparser/adapters/jobs_api.py:83`
- reasoning: Searched ingestion_jobs reads filtered by user_id. The only owner-scoped select is _owned_job_row (jobs_api.py:83-84): id, status, and kind where id and user_id match, returning None rather than 403. Cancel already calls it (jobs_api.py:277) and maps a missing row to 404 (line 279). GET today uses _owned_controller on the in-memory registry (jobs_api.py:227), so widening this select and calling it from get_job_status does not add a second owner-scoped select.

#### C28 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:281 recipeparser/adapters/api.py:179`
- reasoning: Redid the search by behaviour, not by the name create_task in one file. Production asyncio.create_task sites are ingest_api.py:190 (URL/text ingest.run), ingest_api.py:281 (file ingest.run), api.py:179 (run_workers), and api.py:195 (liveness). ensure_future and BackgroundTasks/add_task do not schedule an ingest. ingest.register is only the registry insert beside those two create_task calls (ingest_api.py:126 and :250). RecipePipeline( is inside IngestJobs.run (ingest_jobs.py:351) and the CLI (cli.py:194). The GUI thread (gui.py:783) and the CLI stoppable thread (cli.py:85) run run_cli_pipeline, which writes a local Paprika archive and does not start an ingestion_jobs job. The fire-and-forget API ingest starts are the two create_task(ingest.run) calls in ingest_api.py.

#### C50 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:91 recipeparser/gemini.py:441`
- reasoning: Searched sleep and wait primitives (time.sleep, job_signal.sleep, Event.wait, QuotaWait._sleep). job_signal.sleep (job_signal.py:135-141) is the cancel-aware wait: outside a job it is time.sleep, inside one it is JobSignal.wait, which touches before and after (job_signal.py:85-96). QuotaWait already takes that behaviour as an injected callable and invokes it once for the whole remaining delay (quota_wait.py:44 and :91). Gemini's backoff already calls job_signal.sleep for a short retry (gemini.py:441). A server loop of job_signal.sleep(QUOTA_WAIT_CHUNK_SECS) plugs into the existing sleep argument. No second wait primitive exists or is required.

#### C51 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:310 recipeparser/usage.py:29`
- reasoning: Searched ContextVar( across the package. Two exist: usage.ai_context (usage.py:42), whose UsageContext already has job_id (usage.py:29), and job_signal._current (job_signal.py:99), which carries a JobSignal and no job id. IngestJobs.run sets the import context with that job id (ingest_jobs.py:310). Recat also passes a job id, but with action recat (recat_worker.py:188), so a write gated on action==import does not need another carrier. No third ContextVar.

#### C52 — SURVIVED
- evidence: `recipeparser/adapters/ingest_liveness.py:113 recipeparser/adapters/recat_worker.py:404`
- reasoning: Redid the search by behaviour, not the name stale_running. ingest_jobs.py has no table select and no status=running query; run() is given a job id (ingest_jobs.py:270). stale_running selects exist only for kind=recategorize (recat_worker.py:399-405) and kind=share_accept (share_worker.py:178-183), each then CAS-reclaimed. The only kind=ingest and status running match is reap_stale_ingests (ingest_liveness.py:113-114), which sets the row to error with INTERRUPTED_MESSAGE. That is an interrupt, not a reclaim, and it is not in ingest_jobs.py. No kind=ingest status=running reclaim.

#### C53 — SURVIVED
- evidence: `recipeparser/adapters/api.py:179 recipeparser/adapters/ingest_jobs.py:270`
- reasoning: Lifespan already starts liveness as its own create_task beside run_workers (api.py:195-197 versus api.py:179). The worker list passed to run_workers is Regen, Recat, Share, Maintenance, Embed, and Facts (api.py:155-178); none is an ingest dispatcher. IngestJobs already owns run (ingest_jobs.py:189 and :270). A dispatcher method on that class, started as another lifespan task and included in the existing shutdown list, matches the liveness task and is not inside run_workers. Did not search for a file named ingest_worker.py; it is asserted absent.

#### C81 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:248 recipeparser/core/quota_wait.py:105`
- reasoning: Searched quota_wait.install and QuotaWait(. The only production install is the CLI: install(QuotaWait(...)) at cli.py:238 and install(None) in finally at cli.py:248. install() is the one process-wide setter (quota_wait.py:105-108). The API lifespan does not call it. IngestJobs.run's finally today only drops the in-memory registries (ingest_jobs.py:427). Using the same install and install(None) around that run is the existing per-run pair, not a new installer and not a process-lifetime install.

#### C82 — SURVIVED
- evidence: `recipeparser/gemini.py:412 recipeparser/adapters/regen_worker.py:151`
- reasoning: run_workers awaits every run_once on one thread (regen_worker.py:249), so a sleep inside QuotaWait.wait would hold regen, recat, facts, embed, share, and maintenance. Today, with no policy installed, _with_backoff raises DailyQuotaExhaustedError before wait (gemini.py:412-413). Regen, facts, and embed release the claim and re-raise (regen_worker.py:151, facts_worker.py:106, embed_worker.py:92); recat finishes the job without sleeping (recat_worker.py:190). Those workers set action regen, recat, facts, or embed on the one ai_context. A wait_when check at the start of the existing QuotaWait.wait raises for any action other than import and does not sleep. That is one policy object, not a second waiter. While no policy is installed, the raise remains the gemini None branch, which also does not sleep.

### Unanchored findings


### Looked for but did not find

- a second daily-quota waiter class: searched QuotaWait, policy.wait, and class definitions that sleep on a 429; only recipeparser/core/quota_wait.py:34, called from recipeparser/gemini.py:414
- a third ContextVar for the current job id: searched ContextVar(; only usage.ai_context (recipeparser/usage.py:42) and job_signal._current (recipeparser/core/job_signal.py:99)
- an in-memory or second-table ingest queue: searched asyncio.Queue, queue.Queue, and create table; hits are the GUI log queue and the search NDJSON queue, not ingestion jobs
- a kind=ingest status=running reclaim, including under a name other than stale_running: recat and share reclaim their own kinds; ingest_liveness interrupts running ingest and does not resume it
- a fire-and-forget API ingest start other than create_task(ingest.run): searched BackgroundTasks, add_task, ensure_future, threading.Thread, and RecipePipeline(; CLI and GUI run a local pipeline
- a second owner-scoped ingestion_jobs select: searched eq(user_id) against ingestion_jobs; the only select is _owned_job_row
- a process-lifetime quota_wait.install: searched quota_wait.install; the only production call is the CLI, cleared in finally
- an ingest dispatcher already inside run_workers: the lifespan worker list has no ingest worker; did not search the filename ingest_worker.py because it is asserted absent

### Relationships

- SUBSUMED: `pending claim helper parameterized by kind and extra update columns` — responsibility `select the oldest pending ingestion_jobs row of one kind and compare-and-swap it to running` — existing `recipeparser/adapters/recat_worker.py:220`
  - resolution: Generalize the pending branch, do not add a third copy. One helper takes kind and the extra update columns. Recat's pending select and its stage=CATEGORIZING update (recat_worker.py:237), Share's pending select and status-only update (share_worker.py:149 and :167), and the ingest claim all call it. Recat's stale-running fallback (recat_worker.py:224-229) and Share's cancelled-IDLE select (share_worker.py:157-163) stay in the workers.
- ADJACENT: `heavy_slot threading.Lock` — responsibility `stop two heavy Gemini jobs from running in one process at the same time` — existing `recipeparser/core/rate_limiter.py:29`
  - resolution: Keep the slot as mutual exclusion of a whole job. Do not fold it into GlobalRateLimiter.
  - non-merge: GlobalRateLimiter paces single Gemini calls inside a 60-second window and sleeps until a request slot frees. heavy_slot holds one ingest, regen, recategorise, facts, or embed job, including a quota wait that makes no calls. A per-minute window cannot express that those jobs must not overlap, and share-copy and maintenance are supposed to keep running while the slot is held.
- ADJACENT: `IngestJobs dispatcher poll loop` — responsibility `poll for background work, sleep when idle, and run the work off the event loop` — existing `recipeparser/adapters/regen_worker.py:249`
  - resolution: Leave the dispatcher out of run_workers. Start it as its own lifespan task the way liveness is started at api.py:195, and stop it with the same shutdown list.
  - non-merge: run_workers calls each worker's run_once through one sequential asyncio.to_thread (regen_worker.py:249). An ingest holds that thread for the whole cookbook plus the quota wait, so share-copy and maintenance would stop ticking. Liveness is already a separate task because it must keep running during an import. The dispatcher has the same constraint. Its idle sleep can match the other workers' poll interval without sharing their loop.
- PARTIAL_OVERLAP: `JobRecords.create insert of kind=ingest, status=pending, params` — responsibility `insert an ingestion_jobs row as pending with kind and params so a worker can claim it` — existing `recipeparser/adapters/jobs_api.py:179`
  - resolution: Shared responsibility: persist a claimable pending ingestion_jobs row (kind, params, status pending, stage IDLE, timestamps). Recategorise already does this inline (jobs_api.py:179-196). After this design JobRecords.create does it again for ingest, and accept_recipe_share still queues a share_accept row inside its RPC (shares_api.py:230). Common abstraction: one Python queue_job(kind, user_id, params, source_hint) that writes those shared columns. Recat keeps the category ownership checks, then calls it. Ingest keeps the temp file and calls it. The share RPC does not move: the row is created in the same transaction that sets the share to accepting (share_worker.py:199).
- PARTIAL_OVERLAP: `ingest submit handler that maps a failed insert to HTTP 503` — responsibility `turn a failed ingestion_jobs insert into HTTP 503 and log it` — existing `recipeparser/adapters/jobs_api.py:197`
  - resolution: Shared responsibility: a queue insert that raises becomes a logged HTTP 503. That handler already exists for recategorise (jobs_api.py:197-205). Copying it into ingest_api adds a second broad handler. Common abstraction: one helper that logs and raises HTTP 503. Both endpoints call it. Ingest's deletion of the temp file stays outside the helper, before the raise. The fail-loud baseline still moves if the helper's except lives in a file that did not have one.
- IDENTICAL: `IngestJobs.run QuotaWait install and install(None) in finally` — responsibility `install the process quota policy for one run and clear it afterwards` — existing `recipeparser/adapters/cli.py:238`
  - resolution: Call the existing quota_wait.install at the start of the claimed run and quota_wait.install(None) in that run's finally, as the CLI does at cli.py:248. Do not add a second installer and do not install from the lifespan.
- SUBSUMED: `QuotaWait.wait_when predicate` — responsibility `decide whether this caller sleeps out a used-up daily quota or raises` — existing `recipeparser/core/quota_wait.py:58`
  - resolution: Add the optional predicate to the existing QuotaWait.wait. None keeps today's always-sleep, which is the CLI. Do not add a second waiter class. The raise for a set action other than import happens at the top of wait, before on_pause and before sleep.
- SUBSUMED: `server quota sleep as a loop of job_signal.sleep chunks` — responsibility `sleep until the quota should have reset, waking for cancel and recording activity` — existing `recipeparser/core/job_signal.py:135`
  - resolution: Pass a loop of the existing job_signal.sleep(QUOTA_WAIT_CHUNK_SECS) as QuotaWait's existing sleep callable (quota_wait.py:44 and :91). Do not add a sleep or wait function beside job_signal.sleep.
- ADJACENT: `on_pause and on_resume writes of error_message and error_reason code quota_wait` — responsibility `record why an ingest row is showing an error sentence` — existing `recipeparser/adapters/ingest_jobs.py:73`
  - resolution: Keep the wait-field writes as callbacks the API passes into QuotaWait. Do not route them through job_error_reason.
  - non-merge: job_error_reason classifies a terminal exception into a code for a finished error row, and today only site_blocked has one (ingest_jobs.py:73-83). A quota wait writes a transient sentence onto a row that stays running, then clears both fields after a successful call. There is no DailyQuotaExhaustedError yet, and treating the wait as that error would end the job, which is the outcome this design avoids.
- PARTIAL_OVERLAP: `dispatcher finalizes a pending file whose path is missing with INTERRUPTED_MESSAGE` — responsibility `end an ingest row that cannot continue with the interrupted sentence` — existing `recipeparser/adapters/ingest_liveness.py:110`
  - resolution: Shared responsibility: write status error, stage ERROR, and INTERRUPTED_MESSAGE. reap_stale_ingests already builds that payload (ingest_liveness.py:107-114). The dispatcher will write the same sentence for one claimed row whose file is gone. Common abstraction: one interrupted payload builder both call. The reaper keeps its set filter (kind ingest, status running, updated_at older than the lease). The dispatcher keeps the single-row missing-path check. The sentence and the status and stage fields collapse into the builder.
- SUBSUMED: `GET /jobs/{id} reads the caller's row` — responsibility `select the caller's ingestion_jobs row by id and user_id, 404 never 403` — existing `recipeparser/adapters/jobs_api.py:70`
  - resolution: get_job_status calls the existing _owned_job_row and widens that select if status is not enough. Do not add a second owner-scoped select. After the row read, overlay paused, pausing, or cancelling from the local controller when this process holds one.
- PARTIAL_OVERLAP: `non-import daily-quota 429 raises inside QuotaWait.wait` — responsibility `a daily-quota 429 raises DailyQuotaExhaustedError and does not sleep` — existing `recipeparser/gemini.py:412`
  - resolution: Shared responsibility: refuse to sleep on a used-up daily quota. gemini._with_backoff already raises when quota_wait.current() is None (gemini.py:412-413). wait_when adds the same outcome inside QuotaWait.wait when a policy is installed and the action is set and is not import. Common abstraction: the sleep-or-raise decision lives in QuotaWait.wait. The None branch stays the case where no run has installed a policy, because gemini.py is not edited. What collapses into wait_when is the per-action decision. What stays in gemini is only the no-policy raise. Do not add a second policy object or a per-worker waiter.
- SUBSUMED: `QuotaWait.on_resume` — responsibility `tell the caller that a quota pause has ended` — existing `recipeparser/core/quota_wait.py:45`
  - resolution: Add on_resume beside the existing on_pause parameter and call it from succeeded() after clearing episode state. The CLI passes None. Do not add a second callback channel.
- ADJACENT: `ingestion_jobs pending claim` — responsibility `claim queued work so two workers cannot both take it` — existing `recipeparser/adapters/regen_worker.py:81`
  - resolution: Do not parameterize the ingestion_jobs helper over claim_stale_recipes, claim_due_facts, or claim_stale_embeddings.
  - non-merge: Those RPCs claim recipe rows for a short batch and release the claim when the daily quota is spent (regen_worker.py:81, facts_worker.py:86, embed_worker.py:52). An ingest claim takes one ingestion_jobs row and holds it until the job ends, and a running ingest must not be reclaimed. The stores, the lease, and the resume rules differ.
- ADJACENT: `ingestion_jobs compare-and-swap claim` — responsibility `stop a second start of work the caller already submitted` — existing `recipeparser/adapters/idempotency.py:61`
  - resolution: Keep IdempotencyCache._claim as the HTTP replay guard. Do not use it as the job queue.
  - non-merge: IdempotencyCache claims an in-process key for one user and returns the stored answer or 409 while that request is in flight (idempotency.py:61-75). It dies with the process. The job CAS claims a Postgres row so a later replica cannot double-run it, and a pending row must still be there after a restart.

### Two-owner counts

- insert a pending ingestion_jobs row: 3
- turn a failed queue insert into HTTP 503: 2
- raise on a daily-quota 429 without sleeping: 2
- end an ingest row with INTERRUPTED_MESSAGE: 2
- reclaim a stale running ingestion_jobs row: 2

### Document conflicts

- `ARCHITECTURE.md:636` (contradicts): └─ BackgroundTask:
- `ARCHITECTURE.md:648` (contradicts): GET /jobs/{job_id} answers from the in-memory registry of running jobs (JobStatusResponse): status is the pipeline controller's state, and a job that has finished, or is not the caller's, is a 404.
- `README.md:285` (contradicts): GET /jobs/{job_id}, POST /jobs/{job_id}/pause, POST /jobs/{job_id}/resume | Over the in-memory job registry; Cayenne calls none of them.
- `GEMINI.md:140` (contradicts): ### API Flow (fire-and-forget)
- `GEMINI.md:144` (contradicts): └─ BackgroundTask: read → extract → upload images → INSERT recipes → DONE

## hardening

### Claim verdicts

#### C29 — SURVIVED
- evidence: `recipeparser/adapters/regen_worker.py:249; recipeparser/adapters/ingest_api.py:190; docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:24`
- reasoning: run_workers is async and leaves the loop only at regen_worker.py:249 via asyncio.to_thread(w.run_once), so a blocking Lock.acquire belongs in to_thread and not on the loop. No heavy_slot exists; overlapping ingests are started by create_task at ingest_api.py:190 and :281. The spec rejects dropping those submits, so the lock is the single owner of heavy execution and the Gemini workers take it with acquire(False) and return 0.

#### C30 — SURVIVED
- evidence: `recipeparser/adapters/ingest_api.py:190; recipeparser/adapters/ingest_api.py:281; recipeparser/adapters/ingest_api.py:126`
- reasoning: Both submits start work immediately: register at ingest_api.py:126 and :250, then create_task at :190 and :281. Those create_task calls are the producers of two overlapping ingest pipelines. Inserting status=pending and running one dispatcher removes those calls, so the producer is changed instead of reconciled later.

#### C31 — SURVIVED
- evidence: `recipeparser/adapters/cli.py:238; recipeparser/adapters/cli.py:248; recipeparser/gemini.py:414; recipeparser/usage.py:23; config/architecture/ARCHITECTURE.md:64`
- reasoning: The CLI installs QuotaWait at cli.py:238 and clears it with install(None) in finally at :248, passing no wait predicate. A new wait_when defaulting to None leaves that call always waiting. gemini._with_backoff already calls policy.wait at gemini.py:414 when a policy is installed, and raises at :413 when it is not, so the action gate lives in wait() and gemini.py stays unedited. ARCHITECTURE.md:64 forbids a recorded module from growing. usage.Action at usage.py:23 is the branch set. Regen, recat, facts, and embed each call usage.attributed with their own action before Gemini (regen_worker.py:102, recat_worker.py:188, facts_worker.py:103, embed_worker.py:68), so a false wait_when raises before sleep and does not hold run_workers.

#### C60 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:237; recipeparser/adapters/share_worker.py:169; recipeparser/adapters/recat_worker.py:224`
- reasoning: Both workers select kind plus status=pending, oldest created_at, limit 1, then update status=running matching id and that status. Recat also sets stage=CATEGORIZING at recat_worker.py:237. Share's update at share_worker.py:169 sets status and updated_at only, and :165 says stage stays IDLE. Stale-running is a separate select (recat_worker.py:224, share_worker.py:153) with an updated_at match (:246, :175). Share's cancelled-IDLE read at :157 is not a CAS. A pending-only helper can take kind and extra columns and leave those branches in the workers.

#### C32 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:235; recipeparser/adapters/recat_worker.py:248`
- reasoning: _claim selects status=pending at recat_worker.py:218-221. When that hits, prior_status stays pending and the update at :235 sets status=running only where id and status equal that pending value. :248 returns the row only when the update returned data, so a second racer matches nothing.

#### C33 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:44; recipeparser/core/quota_wait.py:91`
- reasoning: __init__ already takes sleep at quota_wait.py:44 and on_pause at :45 and stores both. wait() computes one remaining delay and calls self._sleep(remaining) once at :91, outside the lock. A callable that loops job_signal.sleep until that full delay elapses matches Callable[[float], None].

#### C34 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:141; recipeparser/core/job_signal.py:91; recipeparser/adapters/ingest_jobs.py:311`
- reasoning: job_signal.sleep calls signal.wait at job_signal.py:141 when a JobSignal is current. With none, it uses time.sleep at :139 and returns. wait() touches, raise_if_cancelled (JobCancelledError at :56), Event.wait, touches, and raises again at :91-96. IngestJobs.run holds job_signal.active for the whole run at ingest_jobs.py:311, and pipeline.py:361 copies that context onto chunk threads, so the quota sleep takes the wait path.

#### C35 — SURVIVED
- evidence: `recipeparser/adapters/api.py:195; recipeparser/adapters/api.py:179`
- reasoning: Lifespan already starts run_workers with create_task at api.py:179 and, as a separate task, ingest liveness at :195-197. Shutdown awaits both at :207. A dispatcher task is that same shape.

#### C36 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:182; recipeparser/adapters/jobs_api.py:185; recipeparser/adapters/jobs_api.py:191; recipeparser/adapters/job_records.py:54`
- reasoning: Recategorise inserts kind at jobs_api.py:182, status=pending at :185, and params at :191. External migration 013 lines 54-56 add kind and params with defaults. JobRecords.create inserts a plain dict into the same table at job_records.py:54-67, so those keys can be added there. It writes status=running today and does not write kind or params; the hook is the dict.

#### C37 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:185; recipeparser/adapters/job_records.py:57; recipeparser/adapters/job_sink.py:239; recipeparser/adapters/ingest_liveness.py:91; recipeparser/adapters/jobs_api.py:291`
- reasoning: pending is written at jobs_api.py:185, running at job_records.py:57 (also recat_worker.py:237 and share_worker.py:169), done at job_sink.py:239, cancelled at job_sink.py:237 and jobs_api.py:291, and error at job_sink.py:235 and ingest_liveness.py:91. The spec adds no status: D5 and the out-of-scope line keep quota wait on status=running.

#### C54 — SURVIVED
- evidence: `recipeparser/adapters/regen_worker.py:249; recipeparser/adapters/regen_worker.py:218`
- reasoning: run_workers is async at regen_worker.py:218 and runs each worker only with await asyncio.to_thread(w.run_once) at :249. Lock.acquire is a blocking callable of the same shape, so the dispatcher can await asyncio.to_thread(heavy_slot.acquire). The pool thread returns once acquire returns; release is a later non-blocking call.

#### C55 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:310; recipeparser/usage.py:161; recipeparser/usage.py:42`
- reasoning: IngestJobs.run wraps the run, including the pipeline to_thread at ingest_jobs.py:362, in usage.attributed(user_id, "import", job_id) at :310-311. attributed stores that job_id on the context it sets at usage.py:161-162. ai_context is the ContextVar at usage.py:42, default None. The CLI never calls attributed, so its context stays unset.

#### C56 — SURVIVED
- evidence: `recipeparser/adapters/jobs_api.py:83; recipeparser/adapters/jobs_api.py:279; recipeparser/adapters/jobs_api.py:58`
- reasoning: _owned_job_row selects ingestion_jobs by id and user_id at jobs_api.py:83-84 and returns the row or None at :90. It does not raise. Cancel maps None to 404 at :279, and _owned_controller raises 404 at :58. The module never raises 403; :45 and :266 state that contract. GET can call this function and raise 404 on None.

#### C57 — SURVIVED
- evidence: `recipeparser/adapters/recat_worker.py:237; recipeparser/adapters/share_worker.py:169`
- reasoning: Recat's claim update sets stage=CATEGORIZING with status and updated_at at recat_worker.py:237. Share's claim update at share_worker.py:169 sets status and updated_at only. Those are the two extra-column shapes: stage passed in, or no stage.

#### C58 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:93; recipeparser/gemini.py:449`
- reasoning: succeeded() returns at quota_wait.py:95-96 when no episode is open, and otherwise clears _episode_started and _resume_at under the lock at :97-99. It calls no resume callback. gemini._with_backoff already calls policy.succeeded() after a successful retry at gemini.py:449, so on_resume added after that clear runs with no gemini.py edit.

#### C65 — SURVIVED
- evidence: `recipeparser/core/quota_wait.py:44; recipeparser/core/quota_wait.py:58; recipeparser/gemini.py:414`
- reasoning: __init__ at quota_wait.py:37-46 already stores optional callables sleep and on_pause. wait() at :58 is the method that sleeps, and the single sleep call is :91, so an optional wait_when checked at the start of wait() has that constructor shape and runs before sleep. gemini.py:414 is policy.wait(retry_after), so the gate inside wait() covers every installed-policy caller without an edit to gemini.py.

### Unanchored findings


### Looked for but did not find

- No process-wide heavy-job lock exists yet. threading.Lock hits are per-object (api.py:508, quota_wait.py:53, fsm.py:116). Overlap producers found: ingest_api.py:190, ingest_api.py:281, and regen_worker.py:249.
- Removing pending from reap_stale_ingests is a withdrawal of the status filter at ingest_liveness.py:114, not an added mechanism.
- Stale-running reclaim stays out of the new helper: recat_worker.py:224 and share_worker.py:153, with the updated_at guard at recat_worker.py:246 and share_worker.py:175.
- No current writer of error_reason.code=quota_wait. The only error_reason writer is site_blocked at ingest_jobs.py:82. on_resume's producer is the existing on_pause hook at quota_wait.py:86.
- verify_connectivity at gemini.py:521 bypasses _with_backoff and has no caller under recipeparser, so it is not a second quota path the wait_when gate misses.
- No second cancel-aware sleep. JobSignal.wait at job_signal.py:85 is the primitive the chunked callable uses.

### Mechanism traces

- **heavy_slot**
  - invalid state: more than one of an ingest pipeline, regen run_once, recategorise run_once, facts run_once, or embed run_once is executing in this process
  - producer: `recipeparser/adapters/regen_worker.py:249`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: Concurrent submits are the failure; dropping them is not allowed.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:42`
- **pending ingest queue**
  - invalid state: more than one ingest pipeline is running in this process
  - producer: `recipeparser/adapters/ingest_api.py:190`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:53`
- **pending claim helper**
  - invalid state: two updates both change the same ingestion_jobs row from status=pending to status=running
  - producer: `recipeparser/adapters/recat_worker.py:235`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:120`
- **QuotaWait**
  - invalid state: kind=ingest and status=error because DailyQuotaExhaustedError was raised before the daily quota reset
  - producer: `recipeparser/gemini.py:413`
  - rung 5 (highest applicable 5); repairs=True
  - hardening rejected because: The job ends error even though later chunks would succeed after the reset
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:157`
- **wait_when**
  - invalid state: a Gemini call whose usage.ai_context.action is set and is not import is inside QuotaWait._sleep
  - producer: `recipeparser/gemini.py:414`
  - rung 3 (highest applicable 3); repairs=False
  - hardening rejected because: gemini.py is recorded at 1948 lines and is not edited
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:174`
- **on_pause**
  - invalid state: kind=ingest and status=running and the run is inside QuotaWait.wait and error_reason is null
  - producer: `recipeparser/core/quota_wait.py:91`
  - rung 2 (highest applicable 1); repairs=False
  - hardening rejected because: No new status, no new stage.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:206`
- **on_resume**
  - invalid state: kind=ingest and status=running and error_reason.code=quota_wait after the quota episode has been cleared
  - producer: `recipeparser/core/quota_wait.py:86`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:202`
- **chunked job_signal.sleep**
  - invalid state: JobSignal.idle_seconds exceeds the stall lease during QuotaWait._sleep, or cancelled is set and that sleep has not returned
  - producer: `recipeparser/core/quota_wait.py:91`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: Do not add a second wait primitive.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:180`
- **missing params.path finalize**
  - invalid state: kind=ingest and status=pending and params.path is set and no file exists at that path
  - producer: `recipeparser/adapters/ingest_api.py:233`
  - rung 3 (highest applicable 1); repairs=False
  - hardening rejected because: No Supabase Storage for uploads. File bytes stay on this VM's temp path in params.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:141`
- **insert-failure temp-file delete**
  - invalid state: a POST /jobs/file temp file exists and no ingestion_jobs row was inserted for that submit
  - producer: `recipeparser/adapters/ingest_api.py:233`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:68`
- **insert fail-loud 503**
  - invalid state: the submit response is 202 and no ingestion_jobs row exists for the returned job_id
  - producer: `recipeparser/adapters/job_records.py:69`
  - rung 3 (highest applicable 3); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:65`
- **GET FSM overlay**
  - invalid state: GET status is running while this process's PipelineController for that job_id is paused, pausing, or cancelling
  - producer: `recipeparser/adapters/jobs_api.py:238`
  - rung 5 (highest applicable 1); repairs=True
  - hardening rejected because: Pause is not a new database status; the row stays running.
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:250`
- **cancel-pending temp-file delete**
  - invalid state: ingestion_jobs.status=cancelled and params.path names a file that still exists
  - producer: `recipeparser/adapters/jobs_api.py:290`
  - rung 2 (highest applicable 2); repairs=False
  - spec citation: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md:266`

## Claims

- **C1** [premise] [load-bearing] (carried): POST /jobs and POST /jobs/file call ingest.register, then JobRecords.create, then asyncio.create_task(ingest.run), with no pending claim.
  - spec citation: `ingest_api.py:190`
- **C2** [premise] [load-bearing] (carried): JobRecords.create inserts status=running and does not set kind or params; insert failures are logged and not raised.
  - spec citation: `adapters/job_records.py`
- **C5** [premise] [load-bearing] (carried): reap_stale_ingests updates kind=ingest rows whose status is pending OR running, older than LEASE_MINUTES, writing INTERRUPTED_MESSAGE.
  - spec citation: `None`
- **C6** [premise] [load-bearing] (carried): GET /jobs/{id} uses _owned_controller on the in-process registry and 404s when the id is absent, including a row that was never registered.
  - spec citation: `None`
- **C7** [premise] [load-bearing] (carried): RecatWorker._claim CAS-claims the oldest pending kind=recategorize row, and also reclaims stale running recategorise jobs.
  - spec citation: `recat_worker.py:217-238`
- **C8** [premise] [load-bearing] (delta): That external file's lines 54-56 are: alter table ingestion_jobs add column kind text not null default 'ingest', add column params jsonb not null default '{}'::jsonb. The spec quotes those lines. Open the external file and compare the quote.
  - spec citation: `cy:supabase/migrations/013_recipe_edit_columns.sql:54-56`
- **C10** [premise] [load-bearing] (carried): QuotaWait.__init__ accepts on_pause and an injectable sleep, and has no on_resume and no wait_when today.
  - spec citation: `quota_wait.py:44`
- **C11** [premise] [load-bearing] (carried): IdempotencyCache holds keys only in process. Verify adapters/idempotency.py.
  - spec citation: `None`
- **C12** [premise] [load-bearing] (carried): POST /jobs/file copies the upload to a local temp file and does not put it in Supabase Storage.
  - spec citation: `None`
- **C14** [root_cause] [load-bearing] (carried): Immediate create_task of every ingest, in the same process as regen/recat/facts/embed and with no run cap, is what lets those pipelines overlap.
  - spec citation: `ingest_api.py:190`
- **C15** [root_cause] [load-bearing] (carried): The API does not install QuotaWait, so a daily-quota 429 raises DailyQuotaExhaustedError. The CLI installs QuotaWait and waits.
  - spec citation: `core/quota_wait.py`
- **C16** [compensation] [load-bearing] (delta): create writes source_hint and status=running and does not write params. POST /jobs passes source_hint=body.url or None, so a URL is already on the row and pasted text is not. The temp path lives only in the file-submit closure.
  - spec citation: `job_records.py:54-67`
- **C17** [deletion] [load-bearing] (carried): The design removes create_task(ingest.run) and register-before-claim from submit.
  - spec citation: `ingest_api.py:190`
- **C18** [deletion] [load-bearing] (carried): The design removes pending from reap_stale_ingests so a queued ingest is not treated as a dead process.
  - spec citation: `None`
- **C39** [premise] [load-bearing] (carried): run_workers awaits each Worker.run_once through asyncio.to_thread, so a blocking Lock.acquire on that event loop would stall the rest of the round.
  - spec citation: `regen_worker.py:249`
- **C40** [premise] [load-bearing] (carried): IngestJobs.run enters usage.attributed(user_id, "import", job_id).
  - spec citation: `ingest_jobs.py:310`
- **C42** [premise] [load-bearing] (carried): recipeparser/adapters/ingest_worker.py is not in the tree.
  - spec citation: `ingest_worker.py`
- **C43** [premise] [load-bearing] (carried): Recat's pending CAS also sets stage=CATEGORIZING. Share's pending CAS does not set stage.
  - spec citation: `recat_worker.py:237`
- **C70** [premise] [load-bearing] (delta): cli.py installs QuotaWait and clears it with quota_wait.install(None) in a finally, and never calls usage.attributed.
  - spec citation: `cli.py:238`
- **C72** [premise] [load-bearing] (delta): On DailyQuotaExhaustedError, regen releases the claim and re-raises.
  - spec citation: `regen_worker.py:151`
- **C74** [premise] [load-bearing] (delta): regen, recat, facts, embed, picture, search, and classify enter usage.attributed with an action other than import. The only attributed import call is IngestJobs.run.
  - spec citation: `usage.py:22`
- **C20** [mandate] [load-bearing] (carried): QuotaWait stays I/O-free in core/. wait_when, on_pause, and on_resume are injected callables, so core/ does not import adapters or usage. Layer imports.
  - spec citation: `core/quota_wait.py`
- **C21** [mandate] [load-bearing] (carried): A failed ingest insert is raised as HTTP 503, matching the recategorise contract, not logged-and-swallowed. Fail loud.
  - spec citation: `jobs_api.py:197-205`
- **C22** [mandate] [load-bearing] (carried): Cancel during quota wait is JobCancelledError from job_signal.sleep, and the design adds no new broad except in quota_wait.py.
  - spec citation: `job_signal.py:135-141`
- **C23** [mandate] [load-bearing] (carried): Pause still goes through PipelineController.request_pause / transition. The endpoint does not assign controller.status.
  - spec citation: `fsm.py:213`
- **C24** [mandate] [load-bearing] (carried): A recorded module may not grow. Recorded modules are gemini.py and core/measure_facts.py. gemini.py is not edited. The dispatcher lands on IngestJobs. Named modules stay under 1,000 lines.
  - spec citation: `config/architecture/module_size_ratchet.json`
- **C45** [mandate] [load-bearing] (carried): File params.path is Path.as_posix() before JSON. POSIX paths.
  - spec citation: `None`
- **C46** [mandate] [load-bearing] (carried): Claim and wait-field writes use utc_timestamp(). One clock.
  - spec citation: `None`
- **C47** [mandate] [load-bearing] (delta): quota_wait.py's fail-loud baseline stays 1. job_records.py's swallow is removed so its baseline falls. Copying the 503 except Exception into ingest_api.py adds that file's first broad handler, and the same change raises its baseline. Quote the fail-loud ratchet sentence that a deliberate new handler raises the file's count in the baseline.
  - spec citation: `quota_wait.py`
- **C48** [mandate] [load-bearing] (carried): ARCHITECTURE.md section 10 line 636 is the POST /jobs BackgroundTask diagram and is a change surface because submit no longer starts the pipeline.
  - spec citation: `ARCHITECTURE.md`
- **C49** [mandate] [load-bearing] (delta): The GET-from-registry contract is ARCHITECTURE.md section 10 lines 648-651, plus README.md line 285 and GEMINI.md line 140. Section 12 starts at line 684, describes the PowerSync observer, and does not mention GET, so the spec gives it no GET edit.
  - spec citation: `ARCHITECTURE.md:648`
- **C66** [mandate] [load-bearing] (delta): Cross-repository rules: a spec that cites Cayenne uses the cy: prefix and quotes the rule. The spec cites cy:supabase/migrations/013_recipe_edit_columns.sql and quotes the alter that adds kind and params.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C25** [shape_fit] [load-bearing] (carried): The ingest queue uses the existing ingestion_jobs pending plus compare-and-swap, extracted into one helper parameterized by kind and extra update columns. Recat, Share, and ingest call it. Not a new queue table.
  - spec citation: `recat_worker.py:217-238`
- **C26** [shape_fit] [load-bearing] (delta): Daily quota still uses QuotaWait. wait_when is a new optional predicate on that class (None means always wait, which is the CLI). It is not a second waiter class.
  - spec citation: `core/quota_wait.py`
- **C27** [shape_fit] [load-bearing] (carried): GET reads the caller's row through the existing _owned_job_row. No second owner-scoped select.
  - spec citation: `jobs_api.py:70-90`
- **C28** [sweep] [load-bearing] (carried): The fire-and-forget ingest starts are create_task(ingest.run) in ingest_api.py. Redo the search by behaviour.
  - spec citation: `ingest_api.py:190`
- **C50** [shape_fit] [load-bearing] (carried): Server sleep is a loop of job_signal.sleep(QUOTA_WAIT_CHUNK_SECS), not a second wait primitive.
  - spec citation: `job_signal.py:135-141`
- **C51** [shape_fit] [load-bearing] (carried): Job id for the wait-field writes comes from usage.ai_context when action==import. No third ContextVar.
  - spec citation: `usage.py:42`
- **C52** [sweep] [load-bearing] (carried): ingest_jobs.py does not select stale running ingest. Redo the search for stale_running and for a kind=ingest status=running reclaim.
  - spec citation: `None`
- **C53** [shape_fit] [load-bearing] (carried): The dispatcher is a method on IngestJobs, started as its own lifespan task like liveness, not a new ingest_worker.py and not inside run_workers.
  - spec citation: `api.py:195-197`
- **C81** [shape_fit] [load-bearing] (delta): IngestJobs.run installs QuotaWait and clears it with install(None) in finally, the same install/clear the CLI already uses. Not a process-lifetime install and not a new installer.
  - spec citation: `cli.py:238`
- **C82** [shape_fit] [load-bearing] (delta): A daily-quota 429 for an action other than import raises inside QuotaWait.wait and does not sleep, so regen/recat/facts/embed do not hold run_workers' asyncio.to_thread. One policy, not a second.
  - spec citation: `regen_worker.py:249`
- **C29** [mechanism_justification] [load-bearing] (carried): heavy_slot is a process-wide threading.Lock. The dispatcher acquires it with await asyncio.to_thread(heavy_slot.acquire), never on the event loop. Gemini workers use acquire(False). Dropping submits was rejected because dropping is not allowed.
  - spec citation: `regen_worker.py:249`
- **C30** [mechanism_justification] [load-bearing] (carried): Submit stops calling create_task and inserts status=pending. One dispatcher runs one claimed ingest. That hardens the producer of overlap.
  - spec citation: `ingest_api.py:190`
- **C31** [mechanism_justification] [load-bearing] (delta): QuotaWait is installed for the claimed ingest run and cleared in finally, like the CLI, not for the process lifetime. wait_when is None for the CLI (always wait). The API's wait_when is true only when usage.ai_context is unset or action==import. Any other action raises DailyQuotaExhaustedError with no sleep, so a non-import caller does not hold run_workers. gemini.py is not edited because it is recorded and may not grow; _with_backoff already calls policy.wait.
  - spec citation: `cli.py:238`
- **C60** [mechanism_justification] [load-bearing] (carried): One pending-claim helper replaces the copied CAS. Recat passes stage=CATEGORIZING. Share passes no stage. Stale-running reclaim stays out of the helper.
  - spec citation: `recat_worker.py:217-238`
- **C32** [implementability] [load-bearing] (carried): RecatWorker._claim already compare-and-swaps pending to running.
  - spec citation: `recat_worker.py:217-238`
- **C33** [implementability] [load-bearing] (carried): QuotaWait.__init__ already takes sleep and on_pause, and wait() calls that sleep once with the whole delay, so a chunked callable can be passed as sleep.
  - spec citation: `quota_wait.py:44`
- **C34** [implementability] [load-bearing] (carried): job_signal.sleep calls JobSignal.wait, which touches and raises JobCancelledError.
  - spec citation: `job_signal.py:135-141`
- **C35** [implementability] [load-bearing] (carried): Lifespan already starts a background task besides run_workers (ingest liveness).
  - spec citation: `api.py:195-197`
- **C36** [implementability] [load-bearing] (delta): Recategorise already inserts kind, status=pending, and params. The external migration adds those columns. JobRecords.create can set the same keys.
  - spec citation: `jobs_api.py:191`
- **C37** [implementability] [load-bearing] (carried): ingestion_jobs.status values pending, running, cancelled, done, and error are already written. This spec adds none.
  - spec citation: `None`
- **C54** [implementability] [load-bearing] (carried): asyncio.to_thread is already how run_once leaves the event loop, so the dispatcher can acquire the lock the same way.
  - spec citation: `regen_worker.py:249`
- **C55** [implementability] [load-bearing] (carried): usage.ai_context and IngestJobs.run's usage.attributed(..., "import", job_id) already bind the job id on the import run.
  - spec citation: `ingest_jobs.py:310`
- **C56** [implementability] [load-bearing] (carried): _owned_job_row selects the caller's ingestion_jobs row by id and user_id and returns 404, never 403.
  - spec citation: `jobs_api.py:70-90`
- **C57** [implementability] [load-bearing] (carried): Recat's claim update sets stage=CATEGORIZING. Share's claim update does not set stage. Those are the two extra-column shapes.
  - spec citation: `recat_worker.py:237`
- **C58** [implementability] [load-bearing] (carried): succeeded() clears the episode and calls no resume callback today. That is the hook for on_resume.
  - spec citation: `quota_wait.py:93-99`
- **C65** [implementability] [load-bearing] (delta): __init__ already stores optional callables (sleep, on_pause) and wait() is the method that sleeps. An optional wait_when checked at the start of wait() has that same constructor shape. Confirm __init__ and wait() so the new parameter has a place to live. gemini.py must not need an edit for the gate, because policy.wait is already the call.
  - spec citation: `quota_wait.py:37-46`
