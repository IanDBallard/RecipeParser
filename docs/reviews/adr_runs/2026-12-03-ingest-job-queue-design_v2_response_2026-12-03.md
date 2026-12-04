# Response to adversarial design review v2

Spec: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md`
Reviewed commit: `f568713e53117a34ba38d45dbcb1bcc8492af2f8`
Run record: `docs/reviews/adr_runs/2026-12-03-ingest-job-queue-design_v2_2026-12-03.md`
Revision class: mechanism

Ledger blocking-by-lens (unanchored `blocking` counts only): refuter 0, compliance 0, sweeper 0, hardening 1. Measured re-run cost: 2 runs, median 34328 tokens, p90 44209, max 44209.

The two blocking lines are a compensation claim that overstated what the row cannot store, and a mandate claim that named §12 for a GET contract that lives in §10. The revision also changes the quota-wait mechanism: a process-lifetime `QuotaWait` would sleep inside `run_workers`. That overlap was an absorption, not a blocking line; it is a mechanism change, so this revision is mechanism-class end to end.

Plan-time, recorded and not edited into new helpers: a shared enqueue for the pending insert, and a shared `mark_interrupted` for the missing-file path and the reaper. The pending-claim helper, `params`, `job_signal.sleep`, `usage.ai_context`, and GET via `_owned_job_row` were already in the spec.

## Blocking reasons

### C16 — load-bearing compensation REFUTED

The closure does hold `body.url`, `body.text`, and the temp path. The row already stores a URL: `POST /jobs` passes `source_hint=body.url or None`, and `JobRecords.create` writes `source_hint`. Pasted text and the temp path are not columns that insert fills. `params` jsonb can hold them; today's ingest insert leaves `params` unset. The revised spec says that, and stops saying the row cannot express the runnable input.

```
rg -n "source_hint" recipeparser/adapters/job_records.py
```

```
38:        source_hint: Optional[str] = None,
63:                "source_hint": source_hint,
```

No `params` key in that insert. `rg -n "source_hint=" recipeparser/adapters/ingest_api.py`:

```
189:            job_rows.create(job_id, user_id, source_hint=body.url or None)
280:            job_rows.create(job_id, user_id, source_hint=filename or None)
```

### C49 — load-bearing mandate REFUTED

The GET-from-registry sentence is `ARCHITECTURE.md` §10 at lines 648-651. §12 starts at line 684 and is the PowerSync observer; it does not mention GET. The change-surface table now names §10 lines 636 and 648-651, `README.md` line 285, and `GEMINI.md` line 140, and states that §12 gets no GET edit.

```
rg -n "^## |GET /jobs/\{job_id\}" ARCHITECTURE.md
```

```
615:## 10. Adapter Contracts
645:GET /jobs/{job_id}  →  { job_id, status }
648:`GET /jobs/{job_id}` answers from the in-memory registry of running jobs (`JobStatusResponse`): `status` is the
653:## 11. Image Storage
684:## 12. Ingestion Job Status (Supabase + PowerSync)
```

Quoted trigger (lines 648-651): `GET /jobs/{job_id}` answers from the in-memory registry of running jobs; `status` is the pipeline controller's state, and a job that has finished, or is not the caller's, is a 404.

### mandate claim C49 is REFUTED

Same resolution as the load-bearing C49 line. The second blocking line is the mandate-family restatement of that refutation. The table row that assigned the GET edit to §12 is the sentence that was wrong, and that row now names §10 lines 648-651.

```
rg -n "^## |GET /jobs/\{job_id\}" ARCHITECTURE.md
```

```
615:## 10. Adapter Contracts
648:`GET /jobs/{job_id}` answers from the in-memory registry of running jobs (`JobStatusResponse`): `status` is the
684:## 12. Ingestion Job Status (Supabase + PowerSync)
```

## Quota wait (mechanism change, not a blocking line)

`IngestJobs.run` installs `QuotaWait` and clears it in `finally`, the CLI's per-run shape. `wait_when` defaults to always-wait so the CLI, which never calls `usage.attributed`, still waits. The API's `wait_when` is true only when `usage.ai_context` is unset or `action == "import"`. Any other action raises `DailyQuotaExhaustedError` with no sleep, so regen/recat/facts/embed do not hold `run_workers`, and picture/search/classify do not sleep on the ingest's policy. `gemini.py` stays unedited (recorded at 1948). The chunk length is `config.QUOTA_WAIT_CHUNK_SECS` (30).

```
rg -n "usage.attributed|quota_wait.install" recipeparser/adapters/cli.py
```

```
238:    quota_wait.install(quota_wait.QuotaWait(on_pause=_on_quota_pause))
248:        quota_wait.install(None)
```

`usage.attributed` does not appear in `cli.py`. `config/architecture/module_size_ratchet.json` records `recipeparser/gemini.py` at 1948. `fail_loud_ratchet.json` records `recipeparser/adapters/job_records.py` at 5 and has no `ingest_api.py` entry.

Class cohesion, quoted (`config/architecture/ARCHITECTURE.md` lines 231-233): "Each class holds one responsibility. A class whose methods split into groups that share no instance state, or that mixes orchestration, I/O and policy, should be split." The dispatcher stays on `IngestJobs` because the loop's only job is to claim and call `run`, and `run` already lives there. The loop and `run` share the job registries, so this is not a no-shared-state split.

Configuration, quoted (`GEMINI.md` line 154): "Tuneable constants (timeouts, retry counts, model names) are centralized in `config.py`."

Fail-loud ratchet, quoted (`config/architecture/ARCHITECTURE.md` lines 57-58): "A change that adds a broad handler on purpose raises that file's count in the baseline itself, so the rise is visible in review."

## Sentence-type sweep

Swept the whole revised spec.

| Type | Hits | Disposition |
|---|---|---|
| T1 Population without a recipe | "the four Gemini workers"; fire-and-forget census; stale-running census | The four are named in D2 (regen, recategorise, facts, embed). The two deletions keep recipes in §9 (`rg -n "create_task" recipeparser/adapters/ingest_api.py`; `rg -n "stale_running" recipeparser/adapters/ingest_jobs.py`). |
| T2 Aggregate count as the claim | Module line table | Per-module rows, each a `line_count`, not a total. Stands. |
| T3 Universal quantifier | "Any other action raises"; "Exactly one of url, text, or path"; "no other module under recipeparser/ may cross 1,000 lines" | The action rule is the `wait_when` predicate (unset or `import`), not a searched population. The params rule is the insert contract. The 1,000-line rule is the quoted module-size mandate, with the recorded modules named (`gemini.py`, `core/measure_facts.py`). |
| T4 Prose-only measurement | Line counts 600 / 289 / 429 / 311 / 113 and gemini 1948 | Method named (ratchet `line_count`, byte newlines). 1948 is the ratchet JSON value, re-read this revision. The other five were measured in the previous revision and are not restated as a new measurement. |
| T5 Named hook without a receipt | `wait_when`, `on_resume`, `policy.wait`, `job_signal.sleep`, `_owned_job_row` | `wait_when` and `on_resume` are additions. Existing hooks cited: `quota_wait.py:44` (`sleep`), `gemini.py:411-414` (`policy.wait`), `job_signal.py:135-141`, `jobs_api.py:70-90`. |
| T6 Mandate attribution without the quote | Class cohesion row; fail-loud baseline sentences; Configuration; module size; POSIX paths; one clock | Quotes for class cohesion, configuration, and the fail-loud baseline rule are in this record, next to the inference. Module size, POSIX paths, and one clock name the doctrine section and the design element in §8 and §3. |
| T7 Completeness backed only by a known-site recipe | `create_task` census expects zero after the deletion | Not a refuted population this run. The recipe is in §9 and lists the two known sites (`ingest_api.py:190`, `ingest_api.py:281`). |
