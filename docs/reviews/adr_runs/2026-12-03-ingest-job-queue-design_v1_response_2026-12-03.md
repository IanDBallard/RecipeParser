# ADR response — ingest job queue spec v1

- Spec: `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md`
- Reviewed commit: `e9365675702564fd89d6799c7c6f8cdc988352e9`
- Run record: `docs/reviews/adr_runs/2026-12-03-ingest-job-queue-design_v1_2026-12-03.md`
- Declared revision class: **mechanism**

Ledger blocking-by-lens on the v1 row is hardening=1 (unanchored). C24 UNPROVEN is a load-bearing mandate, not in that count. Hardening plus the lock change make this a full re-run, not a verification pass.

## Blocking reasons

### C24 — load-bearing mandate UNPROVEN (module size)

**Resolution:** revised. After 9.55.11, `api.py` is 600 lines and is not in `module_size_ratchet.json` (only `gemini.py` and `core/measure_facts.py` are). The spec names the mandate, quotes the 1,000-line cap, puts the dispatcher on `IngestJobs` (`ingest_jobs.py`, 429 lines) rather than a new `ingest_worker.py`, and limits `api.py` lifespan growth to one `create_task` (the liveness pattern). Submit stays in `ingest_api.py` (289 lines).

Command that would falsify: a listed module already over 1,000, or `api.py` still recorded at 1307.

```
python -c "from pathlib import Path
def line_count(data):
    if not data: return 0
    return data.count(b'\n') + (0 if data.endswith(b'\n') else 1)
root = Path('.')
for p in ['recipeparser/adapters/api.py','recipeparser/adapters/ingest_api.py','recipeparser/adapters/ingest_jobs.py','recipeparser/adapters/jobs_api.py','recipeparser/core/quota_wait.py']:
    print(p, line_count((root/p).read_bytes()))
print(Path('config/architecture/module_size_ratchet.json').read_text())"
```

```
recipeparser/adapters/api.py 600
recipeparser/adapters/ingest_api.py 289
recipeparser/adapters/ingest_jobs.py 429
recipeparser/adapters/jobs_api.py 311
recipeparser/core/quota_wait.py 113
{
  "modules": {
    "recipeparser/core/measure_facts.py": 1115,
    "recipeparser/gemini.py": 1948
  }
}
```

### [hardening] dispatcher blocking-acquires a threading.Lock on the asyncio task

**Resolution:** revised. D2 and the dispatcher loop acquire with `await asyncio.to_thread(heavy_slot.acquire)`. Gemini `run_once` already runs in `asyncio.to_thread` (`regen_worker.py:249`); workers keep `acquire(False)` on that thread. The event loop is not blocked for the ingest or the quota wait.

Command that would falsify: the spec still tells the dispatcher to blocking-acquire on the event loop, or `run_workers` no longer uses `to_thread`.

```
rg -n "to_thread\(heavy_slot.acquire\)" docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md
rg -n "Acquire \`heavy_slot\` \*\*blocking\*\*" docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md
rg -n "asyncio.to_thread\(w.run_once\)" recipeparser/adapters/regen_worker.py
```

```
35:| D2 | ... The ingest dispatcher acquires it with `await asyncio.to_thread(heavy_slot.acquire)`, never by calling `acquire()` on the event loop. ...
89:`await asyncio.to_thread(heavy_slot.acquire)`
110:3. `await asyncio.to_thread(heavy_slot.acquire)`.
249:                did_work = bool(await asyncio.to_thread(w.run_once))
```

Second command: no hits.

## Absorptions folded

- Pending CAS helper shared by Recat, Share, ingest; helper takes optional extra update columns so Recat still sets `stage=CATEGORIZING` on the same CAS (`recat_worker.py:237`). Ingest does not copy stale-running reclaim.
- `params` jsonb; file path via `Path.as_posix()`.
- Quota wait sleep is `job_signal.sleep`; `on_resume` on `QuotaWait.succeeded()`.
- Job id from `usage.ai_context` when `action == "import"`.
- GET calls `_owned_job_row`.
- `JobRecords.create` raises; submit maps to 503.
- `ARCHITECTURE.md` §10/§12 and `README.md` job table listed as change surfaces.

## Sentence-type sweep

Swept the whole revised spec (changed and carried text).

| Type | Hits | Disposition |
|---|---|---|
| T1 population without recipe | Fire-and-forget start; ingest stale-running reclaim | Census recipes in §9, validated on `ingest_api.py:190` and `:281`; `stale_running` is zero in `ingest_jobs.py` |
| T2 aggregate as a claim | Module line counts | Per-module table in §8; counts from the ratchet `line_count`, command above |
| T3 universal quantifier | "exactly one of url/text/path"; workers never block on the lock | Payload invariant; `acquire(False)` is the recipe |
| T4 tool behavior without pin | Line counts | In-tree detector `config/architecture/detectors/module_size.py` `line_count`; output pasted under C24 |
| T5 named hook without receipt | `request_pause`, `_owned_job_row`, `ai_context`, `job_signal.sleep`, `QuotaWait.succeeded`, `usage.attributed` | file:line in the spec body |
| T6 mandate without quote | Module size, layer imports, POSIX paths, one clock, fail loud, quota/cancel, state machines | Mandate named next to the design sentence; recategorise 503 cited at `jobs_api.py:197-205` |
| T7 completeness from known-site recipe | Submit start census | Recipe recorded; known sites listed; not claimed complete beyond that recipe |

Stands without conversion: D3 "do not reclaim stale running ingest" is a design prohibition, backed by the `stale_running` census that must stay zero in `ingest_jobs.py`.

## Mechanical stop (gate step 2b)

```
python -c "from pathlib import Path
p = Path('docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md')
b = p.read_bytes(); print('tab', b'\t' in b)
text = p.read_text(encoding='utf-8')
for n in ['TODO','TBD','FIXME','???','BLOCKED','refuter','Adversarial']:
    print(n, text.find(n))"
```

```
tab False
TODO -1
TBD -1
FIXME -1
??? -1
BLOCKED -1
refuter -1
Adversarial -1
```

No slice/phase tags. Citations retargeted to `ingest_api.py` / `ingest_jobs.py` after 9.55.11.
