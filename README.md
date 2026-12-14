# RecipeParser

A production-grade tool that extracts recipes from **EPUB or PDF** cookbooks and exports them as a `.paprikarecipes` archive ready to import into [Paprika 3](https://www.paprikaapp.com/).

Available in three forms:
- **Windows GUI installer** — a self-contained `RecipeParser-Setup-3.0.0.exe` that requires no Python installation
- **Python CLI/library** — installable via `pip` for scripting and automation
- **Cayenne Ingestion API** — a FastAPI-powered endpoint for recipe refinement and vector embedding

It uses Google's **Gemini 2.5 Flash** model to understand recipe structure, handle diverse book layouts, assign taxonomy categories, and intelligently match hero photographs — all without brittle regex or hard-coded formatting rules.

---

## Features

- **Extracts all standard recipe fields** — name, ingredients, directions, servings, prep time, cook time, and author notes
- **Embeds hero photographs** — matches cover photos to recipes using image breadcrumbs injected into the text, with a look-ahead injection mechanism for books that place photos on standalone pages before the recipe
- **Automatic categorisation** — assigns 1–3 Paprika taxonomy categories per recipe using the LLM, drawn from a user-configurable `categories.yaml` file
- **Built-in category editor** — a two-panel GUI editor lets you add, rename, reorder, and delete categories without touching YAML by hand
- **Parallel processing** — extraction and categorisation both run concurrently with a configurable concurrency cap, with automatic exponential back-off on rate limits
- **Handles diverse EPUB and PDF structures** — prose recipes, ingredient lists, baker's percentage tables, multi-recipe chapters, and text-only historic cookbooks all work; PDFs are supported with pre-flight checks and page-based extraction
- **TOC-based reconciliation** — extracts table of contents (EPUB nav/NCX or PDF outline) when present, compares it to extracted recipes, and logs any missed or extra recipes; extraction always uses page/document chunking for best results
- **Recipe Refinement (Cayenne)** — converts raw recipes into structured JSON with normalized ingredients, the writer's second measure where a line gives one, and "Fat Token" directions, including 1536-dimension vector embeddings using `gemini-embedding-001`
- **Safe and robust** — per-task timeouts, typed custom exceptions, graceful degradation (a failed segment is skipped, not fatal), and image-less recipes export cleanly without crashing Paprika

---

## Windows Installer (GUI)

### Download and Install

1. Download `RecipeParser-Setup-3.0.0.exe` from the [Releases](https://github.com/IanDBallard/RecipeParser/releases) page (or build it yourself — see [Building the Windows Installer](#building-the-windows-installer) below).
2. Run the installer. During setup you will be prompted to enter your Google Gemini API key (get one free at [aistudio.google.com](https://aistudio.google.com/app/apikey)).
3. The key is written to `%APPDATA%\RecipeParser\.env` and survives upgrades.
4. A **RecipeParser** shortcut appears in the Start Menu (and optionally on the Desktop).

No Python installation required. The installer bundles the complete Python runtime and all dependencies.

### Using the GUI

The application has two tabs:

#### Parse Tab

| Control | Purpose |
|---|---|
| Cookbook (EPUB or PDF) | Browse to an `.epub` or `.pdf` file, or a folder containing one |
| Output Folder | Where the `.paprikarecipes` file will be written (default: `Documents\RecipeParser`) |
| Units | Unit-of-measure preference for dual-measurement books |
| Google API Key | Your Gemini key — click **Save** to persist it to `%APPDATA%\RecipeParser\.env` |
| **Free tier** | Check to limit to 5 requests/min (default on). Uncheck to use the Concurrency setting. |
| **Concurrency** | Max in-flight API calls (1–10, default 1). Enabled when Free tier is unchecked. |
| Parse Recipes | Starts the extraction pipeline; progress streams live to the log panel |
| Open Output Folder | Opens the output folder in Explorer after a successful run |

#### Categories Tab

A two-panel editor for the recipe taxonomy used during AI categorisation:

- **Left panel** — top-level categories. Use ＋ / ✎ / ↑ / ↓ / ✕ to manage them.
- **Right panel** — subcategories of the selected parent. Same controls.
- **Save Changes** — writes edits to `%APPDATA%\RecipeParser\categories.yaml` (user-writable, survives upgrades). Changes take effect on the next parse run.
- **Import YAML / Export YAML** — load a taxonomy from an external file or save your current one as a backup.
- **Sync from Paprika** — reads the live category hierarchy directly from your local Paprika SQLite database and loads it into the editor, replacing the current taxonomy. Useful for keeping RecipeParser in sync with categories you have already created inside Paprika.

### Uninstalling

Use **Windows Settings → Apps → RecipeParser → Uninstall**. Program files are removed; your API key in `%APPDATA%\RecipeParser\` is left intact by default (you are offered the option to delete it).

---

## Python CLI Installation

### Prerequisites

- Python 3.9 or later
- A [Google AI Studio](https://aistudio.google.com/) API key with the Generative Language API enabled (free tier is sufficient)

**Gemini free tier:** The free tier allows **5 requests per minute** per model. Use **`--rpm 5`** (or the GUI’s “Free tier” checkbox) to cap request starts per minute; concurrency is capped at **10**. When **`--rpm`** is set, it is the constraining factor: e.g. `--rpm 10 --concurrency 10` with all 10 calls finishing in 10 seconds will sleep 50 seconds before the next batch.

### Install

Clone the repository and install in editable mode. This registers both the `recipeparser` CLI command and the `recipeparser-gui` GUI launcher globally:

```bash
git clone https://github.com/IanDBallard/RecipeParser.git
cd RecipeParser
pip install -e .
```

### Configure

Create a `.env` file in the project root (or export the variable into your shell environment):

```
GOOGLE_API_KEY=your_api_key_here
```

**Git hooks (contributors):** enable the repository's hooks once per clone (see [.githooks/README.md](.githooks/README.md)):

```bash
git config core.hooksPath .githooks
```

The pre-push hook runs two checks. A pushed release tag (`v*`) must match the version in `pyproject.toml` and `installer.iss`. A pushed branch must pass the architecture-compliance gate (`acf-check-diff`, the mandates in `config/architecture/mandates.yml`). The gate comes from the arch-compliance package. Install it into the same Python that has this project's dependencies:

```bash
pip install "git+https://github.com/IanDBallard/arch-compliance-for-superpowers@v0.6.0"
```

Pull requests run the same gate, and ruff (all of `recipeparser/`, and changed lines elsewhere), in CI (`.github/workflows/arch-compliance.yml`).

---

## CLI Usage

```bash
recipeparser path/to/cookbook.epub
# or
recipeparser path/to/cookbook.pdf
```

The `.paprikarecipes` file is written to `Documents\RecipeParser` by default (or `%APPDATA%\RecipeParser\Exports` if Documents is unavailable). You can pass a path to an `.epub` or `.pdf` file, or a directory containing exactly one `.epub` or one `.pdf` (e.g. a Calibre book folder).

**Options:**

```
usage: recipeparser [-h] [--output DIR]
                    [--sync-categories] [--concurrency N] [--rpm N] [epub]

positional arguments:
  epub                  Path to an .epub or .pdf cookbook, or a directory containing one

options:
  --output DIR          Directory to write the .paprikarecipes file
  --sync-categories     Pull the live category hierarchy from your local Paprika database
                        and save to the user categories file. No EPUB required.
  --concurrency N       Max in-flight API calls (1–10, default 1). When --rpm is set,
                        RPM is the constraining factor.
  --rpm N               Requests per minute limit. When set, no more than N requests
                        start in any 60s window. Omit for no RPM cap.
```

**A free-tier key runs out of requests for the day.** Gemini's free tier allows a fixed number
of requests per model per day (500 at the time of writing), and a large cookbook needs more.
When the day's quota is used up, the CLI waits until Gemini says it resets (or tries every
30 minutes if Gemini gives no time) and carries on by itself, giving up after 24 hours of
waiting. If a run stops early — you press Ctrl-C, `docker stop` it, it gives up, or it
fails — the recipes finished so far are saved to `<book>-partial.paprikarecipes` beside
the normal output.

**Examples:**

```bash
# Standard extraction
recipeparser "The Woks of Life.epub"

# Pass a Calibre folder directly
recipeparser "C:\Calibre Library\Ken Forkish\The Elements of Pizza (621)"

# Write to a specific folder
recipeparser "Ottolenghi Simple.epub" --output ~/Desktop/paprika_imports

# Sync categories from your live Paprika database (no EPUB needed)
recipeparser --sync-categories

# Paid tier: higher concurrency and optional RPM cap
recipeparser "Big Cookbook.epub" --concurrency 10 --rpm 60
```

Then in Paprika 3: **File → Import Recipes** and select the `.paprikarecipes` file.

### Launch the GUI from the command line

```bash
recipeparser-gui
```

---

## Cayenne Ingestion API

The project includes a FastAPI server for high-fidelity recipe extraction and vector search indexing, used by [Project Cayenne](https://github.com/IanDBallard/Cayenne), a SvelteKit progressive web app.

### Starting the Server

```bash
uvicorn recipeparser.adapters.api:app --host 0.0.0.0 --port 8000
```

Or via the launcher, which starts uvicorn detached and exits:

```bash
python start_server.py
```

The launcher runs the verifying configuration — the same one the Cayenne client
expects in production. `GET /health` reports, for example:

```json
{"status":"ok","auth_mode":"verifying","regen_workers":"started","worker_polls":{"RegenWorker":"2026-09-30T19:05:28.123456+00:00","RecatWorker":"2026-09-30T19:05:31.004211+00:00"}}
```

`auth_mode` is `verifying` or `bypassed` (*Auth bypass*, below). `regen_workers` is `disabled` when
`REGEN_WORKER_ENABLED` is unset and `started` when the workers are running; it is fixed at boot.
`worker_polls` maps each running worker to the UTC time its last poll finished, so a stamp that
stops advancing is a stuck worker. Cayenne's deploy requires `"auth_mode":"verifying"` and
`"regen_workers":"started"`.

> **⚠️ Required database migration: Cayenne 013 (`recipe_edit_columns`).** Apply it
> **before** deploying this version. The Supabase writer puts `ingredient_lines`,
> `direction_steps`, `body_rev`, `derived_rev`, `amount_overrides` and the nine
> duration/servings columns into every recipe INSERT, unconditionally and behind
> no feature flag. Against a pre-013 schema PostgREST rejects the insert with
> `PGRST204` and **every ingest fails, for every user, on every path.** This is
> not limited to the background workers — `REGEN_WORKER_ENABLED` does not gate
> the writer, so leaving that flag unset does not protect you. The same holds for
> Cayenne's `20261201010000_measure_facts_queue.sql`: every INSERT writes `facts_due`,
> and every regeneration writes `facts_claimed_at` too.

**Required environment variables:**

| Variable | Description |
|---|---|
| `GOOGLE_API_KEY` | Google AI Studio key for Gemini API calls |
| `SUPABASE_URL` | Your Supabase project URL, e.g. `https://<ref>.supabase.co` — required for image uploads to the `recipe-images` bucket |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase **service-role** key (never the anon key) — required for image uploads. Never ship it in the Cayenne client. |

**Optional environment variables:**

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | unset | The Anthropic key behind `POST /search/ask`. Without it (or without `AI_READER_DATABASE_URL`) the endpoint answers 503. |
| `AI_READER_DATABASE_URL` | unset | A Supavisor pooler DSN that logs in as Cayenne's `ai_reader` role, with its password: where the search agent's SQL runs. |
| `AI_SEARCH_MODEL` | `claude-opus-5-5` | The model behind `POST /search/ask`. |
| `BRAVE_SEARCH_API_KEY` | unset | Brave Search key for a look's plain links and for Add Recipe's search (`POST /search/find`). Without it a look shows no plain links and `POST /search/find` answers 503. |
| `REGEN_WORKER_ENABLED` | `0` | Set to `1` to run the background workers inside the API process: regen, bulk recategorise, sharing, embedding, and the facts worker, which asks for the measure facts (what relates a line's weight, volume and count) of every recipe's lines, new, regenerated, restored or a shared copy still due. With it off no recipe gets them, and each stays queued. Requires `SUPABASE_SERVICE_ROLE_KEY` and Cayenne migration 014 (`regen_rpcs`) on top of the mandatory 013 above — without 014 the `claim_stale_recipes` / `regen_failed` RPCs do not exist and every poll raises. The facts worker's `claim_due_facts` / `facts_failed` RPCs come with `20261201010000_measure_facts_queue.sql`. This flag gates only the workers; migration 013 is required regardless of its value. |
| `PAGE_FETCH_PROXY` | unset | HTTP proxy for recipe-page fetches only (`UrlReader`'s direct fetch and the page-meta GET), e.g. `http://100.70.123.60:8888`, the owner's Pi on the tailnet. Jina, Gemini and Supabase never use it; an unreachable proxy is skipped. See CHANGELOG 9.35.0. |

### Authentication

All API endpoints require a valid Supabase JWT in the `Authorization` header:

```
Authorization: Bearer <supabase_access_token>
```

The server verifies the token against the Supabase JWKS endpoint and uses the decoded `sub` claim as the `user_id` for every write. Requests without a valid token receive HTTP 401.

#### Auth bypass (tests and local development only)

`DISABLE_AUTH=1` together with `TEST_USER_ID=<uuid>` skips verification and attributes every request to `TEST_USER_ID`. It exists for the automated test suite and for local work with no Supabase session.

The bypass is deliberately hard to enable by accident, because a server running it looks healthy while filing every ingested recipe under the wrong subject — where PowerSync will never sync it to the user who submitted it:

| Guard | Behaviour |
|---|---|
| `TEST_USER_ID` missing or not a UUID | App refuses to boot (`AuthConfigurationError`). There is no fallback identity. |
| `APP_ENV` / `ENVIRONMENT` is `production`/`staging` | App refuses to boot. |
| Bypass engaged | `logger.critical` banner at startup; `GET /health` reports `"auth_mode": "bypassed"`. |

To opt in from the launcher — both flags are required, and it binds to loopback unless you pass `--host`:

```bash
python start_server.py --disable-auth --test-user-id <your-supabase-user-uuid>
```

The launcher strips any inherited `DISABLE_AUTH`/`TEST_USER_ID` from its environment first, so a stale shell export or `.env` line cannot silently unauthenticate the server.

Never set `DISABLE_AUTH` in a deployed environment, in `.env`, or in `docker-compose.yml`'s `env_file`.

### Endpoints

The contract — request and response shapes, errors and the job lifecycle — is Cayenne's
[`SpecificationDocumentation/INGESTION_API.md`](https://github.com/IanDBallard/Cayenne/blob/main/SpecificationDocumentation/INGESTION_API.md),
which is the source of truth; `recipeparser/adapters/api.py` implements it. Every endpoint but
`GET /health` takes `Authorization: Bearer <Supabase access token>`.

| Endpoint | Purpose |
|---|---|
| `POST /jobs` | Ingest a URL or pasted text. Answers `202 { job_id }` at once; the recipes reach the app by sync. |
| `POST /jobs/file` | Ingest a PDF, EPUB, `.paprikarecipes` export, Mela `.melarecipes` export or single `.melarecipe`, or a JPEG/PNG photo, the same way. |
| `POST /jobs/recategorize` | Queue a recategorisation of the caller's whole library, run by the recategorise worker. |
| `POST /jobs/{job_id}/cancel` | Stop the caller's job. |
| `GET /jobs/{job_id}`, `POST /jobs/{job_id}/pause`, `POST /jobs/{job_id}/resume` | The caller's ingestion_jobs row. Pause and resume are 409 until this process has claimed the job. Cayenne calls none of them. |
| `POST /recipes/{recipe_id}/image` | Store the picture a cook chose for their recipe. |
| `POST /recipes/{recipe_id}/image/generate` | Ask Gemini for a picture of the recipe as drafted. |
| `DELETE /recipes/{recipe_id}/image` | Remove the recipe's picture. |
| `POST /embed` | `{ text }` → `{ embedding }`, a 1536-float vector from `gemini-embedding-001`, for Cayenne's search. |
| `POST /search/ask` | A deeper Library search: `{ text, today, measuring, history }` (`history`: 0–5 earlier turns of the conversation, oldest first, each `{ question, answer, chosen }`; `previous` and `filters` are still accepted for now and a later release removes them) → an NDJSON stream of `progress` lines, then one `answer` or `error` line. Rate-limited to 10 an hour and 30 a day per user; 503 until `ANTHROPIC_API_KEY` and `AI_READER_DATABASE_URL` are both set. See ARCHITECTURE.md §15. |
| `POST /search/look` | A look for an answer's gaps: `{ question, answer, chosen, measuring, exclude, scope }` (`scope` `"sites"`, the cook's own sites, the default, or `"web"`) → an NDJSON stream of `progress` lines, then one `candidates` line (the agent's checked finds, with up to 3 plain links (empty note) after the finds; a numbered round-up is dropped by its title, and every other page is fetched first, about 4 s at most, and dropped when it declares no schema.org Recipe with ingredients and steps in JSON-LD, while a page that cannot be fetched is kept) or one `error` line. Spends one search slot; 503 as `POST /search/ask`. |
| `POST /search/find` | Add Recipe's search turn, Brave Search alone with no model: `{ query, exclude }` (`query` 1–120 characters once trimmed; `exclude` up to 100 addresses, compared once normalised) → JSON `{ sites, web, sites_asked }`: up to 3 rows on the cook's own sites (results with a recipe block first) and up to 5 from the open web, each `{ url, title, site, note, status }` (`recipe_id` too when `status` is `yours`). A numbered round-up is dropped by its title. Results without a recipe block are fetched (at most 8, about 4 s in all): one that declares no schema.org Recipe with ingredients and steps is dropped, and one that cannot be fetched comes after the rest. Two Brave requests at once, 5 s each; one failing leaves its group empty, all failing is 502. Its own cap of 30 an hour and 100 a day per user, apart from search; 503 without `BRAVE_SEARCH_API_KEY` or `AI_READER_DATABASE_URL`, or while AI is paused. |
| `GET /health` | Liveness and boot state (above). |

Ingestion is never synchronous: there is no `POST /ingest` (removed; recipes are written by the job
and synced to the app, never returned in a response).

---

## Python Library API

```python
from recipeparser import process_epub
from recipeparser.exceptions import RecipeParserError

try:
    output_path = process_epub(
        "path/to/cookbook.epub",
        output_dir="./output",
        units="metric",
    )
    print(f"Exported to: {output_path}")
except RecipeParserError as e:
    print(f"Failed: {e}")
```

---

## How It Works

### 1. EPUB Parsing
The EPUB is opened with `ebooklib`. Each HTML chapter is parsed with BeautifulSoup: `<img>` tags are replaced with plain-text `[IMAGE: filename.jpg]` breadcrumb markers, then the HTML is stripped to plain text. Images smaller than 20 KB (decorative separators, icons) are discarded, and so is any image that does not look like a photograph: under 100 px on an edge, wider than 4:1, blank or nearly uniform, or ink-on-paper line art such as an ornament or a block of text (`io/readers/photo_check.py`); qualifying photos are extracted to a temporary directory, and each chunk carries the bytes of the photos its markers name, so the photo the model picks for a recipe is still there when it is stored or embedded in the export. PDFs follow the same path, one chunk per page.

### 2. Hero-Image Look-Ahead Injection
Some books (e.g. Paul Hollywood's *Pies & Puds*) place the hero photograph on a standalone page immediately before the recipe text. That tiny page contains no recipe content, so it would normally be skipped. The reader (EPUB and PDF alike) detects these "image-only stubs" and prepends the image filename as a `[HERO IMAGE: ...]` marker into the following recipe chunk, giving the LLM a definitive signal.

### 3. Recipe Candidate Filtering
A fast heuristic (`is_recipe_candidate`) checks each chunk for the co-presence of quantity keywords (`cup`, `tbsp`, `gram`, `ml`, `oz`, etc.) and structural keywords (`preheat`, `bake`, `stir`, `method`, `ingredients`, etc.) before any API call is made. Table-of-contents pages, author bios, glossaries, and copyright pages are all rejected without spending any API quota.

### 4. Pre-Normalisation for Complex Tables
Cookbooks that use baker's percentage tables (columnar `INGREDIENT / QUANTITY / BAKER'S %` layouts — common in professional bread books) are detected and sent through a separate Gemini normalisation pass before extraction. The table is converted to a readable `ingredient: quantity — percentage` format that the extraction prompt can handle reliably.

### 5. Parallel Recipe Extraction
All candidate chunks are submitted to a `ThreadPoolExecutor` simultaneously. A `threading.Semaphore` caps the number of in-flight Gemini API calls at any one time (default: 5, matching the free-tier limit). The results are reassembled in original chapter order after all futures complete. Each future has an individual timeout; timed-out or errored segments are logged and skipped without aborting the run.

### 6. Deduplication
Recipes are deduplicated by a case-folded, whitespace-normalised version of their name. The first occurrence (earliest chapter) is kept.

### 7. Parallel Categorisation
Each recipe is sent to Gemini in a parallel categorisation pass (same concurrency model as extraction). The model is given the full hierarchical taxonomy from `categories.yaml` and instructed to return 1–3 leaf category names. Invalid or hallucinated category names are filtered out; recipes with no valid assignment fall back to `EPUB Imports`.

### 8. Paprika Export
Each recipe is serialised as a JSON object matching Paprika 3's import schema, then gzip-compressed and written as a `.paprikarecipe` entry inside a ZIP archive. Hero photographs are base64-encoded and embedded directly. Recipes with no matched photo export cleanly with the photo fields omitted.

The temporary image directory is deleted after a successful export, and preserved for inspection if the export fails.

---

## User Data Locations

All user-writable files live in platform-appropriate directories to avoid permission issues when the app is installed in system-protected locations (e.g. Program Files):

| File | Location (Windows) | Purpose |
|------|--------------------|---------|
| `.env` | `%APPDATA%\RecipeParser\.env` | Google API key (CLI and GUI both read/write here) |
| `categories.yaml` | `%APPDATA%\RecipeParser\categories.yaml` | Recipe taxonomy; on first run, created with a minimal default (EPUB Imports) |
| Output (default) | `%USERPROFILE%\Documents\RecipeParser` | Where `.paprikarecipes` exports are written by default |

For Python CLI development, a `.env` file in the project root is also loaded and can override the app data value.

---

## Customising Categories

The taxonomy used for categorisation is stored in the user data directory (see above). You can edit it via the GUI's **Categories** tab or directly in the file:

```yaml
categories:
  - Soup
  - Mains:
      - Chicken Dishes
      - Beef Dishes
      - Pork Dishes
  - Dessert:
      - Cake
      - Pie
  - EPUB Imports
```

Top-level entries and subcategories are both valid Paprika category names. The `EPUB Imports` entry is the fallback used when the model cannot assign a confident category.

---

## Package Structure

```
recipeparser/
├── __init__.py        Public API — process_epub()
├── __main__.py        CLI entry point (argparse)
├── gui.py             CustomTkinter GUI — parse window + category editor
├── paprika_db.py      Paprika SQLite reader — category sync
├── config.py          All tuneable constants in one place
├── exceptions.py      Typed exception hierarchy
├── models.py          Pydantic schema for structured Gemini output
├── epub.py            EPUB parsing, image extraction, chunking, candidate filtering
├── pdf.py             PDF loading, pre-flight, page-based extraction
├── gemini.py          All Gemini API calls — extraction, normalisation, retry logic
├── categories.py      YAML taxonomy loader and LLM categorisation
├── paths.py           User-writable paths (app data, categories, output)
├── pipeline.py        Orchestration — parallel execution, hero injection, dedup, export
├── export.py          Paprika 3 archive bundler
├── api.py             Shim for adapters/api.py — the FastAPI server (Cayenne Ingestion API)
└── categories.yaml    Default recipe taxonomy

tests/
├── conftest.py
├── test_epub.py
├── test_gemini.py
├── test_export.py
├── test_categories.py
├── test_pipeline.py
├── test_paprika_db.py
├── test_toc.py
└── test_cli.py

recipeparser.spec       PyInstaller build spec
installer.iss           Inno Setup installer script
build_installer.ps1     One-click build pipeline (PowerShell)
```

---

## Build & Release Pipeline

**GitHub Actions is the source of truth for releases.** The workflow builds on a fixed environment (Python 3.11, pinned deps) so the installer is consistent across all contributors, regardless of local Python version. To publish a release, merge a new minor version to `master`: CI tags it and does the rest. A patch is released only when you tag it yourself.

The local `build_installer.ps1` script is for development and testing only. It does not create releases.

---

### Architecture Overview

```
pyproject.toml          ← single source of truth for the version number
installer.iss           ← must have matching AppVersion (CI validates this)
requirements.txt        ← generated lock of pyproject.toml's runtime deps (Docker, CI)
recipeparser.spec       ← PyInstaller bundle configuration
build_installer.ps1     ← local build-only script (dev/testing; no release)
tests/smoke_test_exe.py   ← post-build exe smoke test (run by CI, also runnable locally)
tests/smoke_test_docker.py ← post-build Docker image smoke test (run by CI on tag, also runnable locally)
.github/workflows/
  build-installer.yml   ← GitHub Actions CI/CD pipeline
```

The pipeline has six jobs. The five that build and publish are below; the sixth, `tag`, runs after the tests on a push to `master`, and starts them for a new minor version:

```
Any push / PR
      │
      ▼
┌─────────────────────────────────────────────────────┐
│  Job 1: test  (ubuntu-latest, Python 3.11 + 3.12)  │
│                                                     │
│  • pip install -r requirements.txt + pytest         │
│  • pytest tests/ --cov=recipeparser                 │
│  • Runs on EVERY push and pull request              │
│  • Fast feedback — no Windows runner needed         │
└─────────────────────────────────────────────────────┘
      │  (tag push or workflow_dispatch only)
      ├─────────────────────────────────────────────────┐
      ▼                                                 ▼
┌─────────────────────────────┐  ┌─────────────────────────────────────┐
│  Job 2: build               │  │  Job 3a: smoke-test-docker           │
│  (windows-latest)           │  │  (ubuntu-latest)                     │
│                             │  │                                     │
│  1. Validate versions       │  │  • python tests/smoke_test_docker.py │
│  2. pip install deps        │  │  • Validates Dockerfile builds       │
│  3. pyinstaller + Inno Setup│  │  • Runs in parallel with build       │
│  4. Upload artifacts        │  │                                     │
└─────────────────────────────┘  └─────────────────────────────────────┘
      │                                          │
      │  (only if build succeeds)        │
      ▼                                  │
┌─────────────────────────────────────────────────────┐
│  Job 3b: smoke-test  (windows-latest)               │
│                                                     │
│  Downloads the built bundle artifact and runs       │
│  tests/smoke_test_exe.py against it:                │
│  • Exe exists and is > 20 MB                        │
│  • --help exits 0 and mentions 'epub'               │
│  • --version exits 0 and prints correct version     │
│  • Bad epub path exits non-zero with error message  │
└─────────────────────────────────────────────────────┘
      │  (only if exe smoke test passes)
      │  (release also requires smoke-test-docker to pass)
      ▼
┌─────────────────────────────────────────────────────┐
│  Job 4: release  (ubuntu-latest)                    │
│                                                     │
│  1. Download installer artifact                     │
│  2. Create/update GitHub Release with auto notes    │
│  3. Attach RecipeParser-Setup-{version}.exe         │
└─────────────────────────────────────────────────────┘
```

**Key principle:** the installer is never published unless the exe has been launched and verified to work correctly. A build-introduced regression (missing module, wrong version, broken CLI) will be caught by the smoke test before any user can download it.

---

### Releasing a New Version (Automated — Recommended)

**Step 1 — Bump the version in exactly two files:**

```
pyproject.toml   →  version = "3.0.0"
installer.iss    →  #define AppVersion "3.0.0"
```

> The CI workflow validates these match before building. If they differ it fails immediately with a clear error message.

**Step 2 — Merge to `master`:**

When the tests pass, the `tag` job tags the first version of a new minor series (`3.1.0` after `3.0.x`) and starts its release. Nothing else is needed.

A patch (`3.1.1` after `v3.1.0`) is not tagged. To release one, tag its merge commit on `master`:

```bash
git tag v3.1.1 <commit>
git push origin v3.1.1
```

**Step 3 — GitHub Actions takes over automatically:**

- Builds the PyInstaller bundle on `windows-latest`
- Validates customtkinter assets are present in the bundle
- Compiles the Inno Setup installer
- Creates a GitHub Release named `v3.0.0` with auto-generated release notes
- Attaches `RecipeParser-Setup-3.0.0.exe` to the release

The installer is also saved as a workflow artifact for 30 days — accessible from the Actions tab even if the release step fails.

**Manual trigger (without a new tag):**

Go to **Actions → Build Windows Installer → Run workflow** and enter the existing tag name. Useful for re-running a failed release without re-tagging.

---

### Dependency Management

Dependencies are declared in one place and locked in another:

| File | Purpose | Used by |
|------|---------|---------|
| `pyproject.toml` `[project.dependencies]` | The declared dependencies, with minimum versions. Edit this one. | `pip install recipeparser` |
| `requirements.txt` | Generated lock: the exact version of every package, transitive ones included | Docker image, CI, Windows build |

When adding or updating a dependency:

1. Edit `pyproject.toml`
2. Run `python scripts/ci/lock_requirements.py` (needs `pip install uv`). To take newer versions, name the packages: `--upgrade fastapi starlette`
3. If it's a GUI dependency, verify it's also covered in `recipeparser.spec`

CI fails when the lock does not match `pyproject.toml`, or when `recipeparser/` imports a package that is not declared (`deptry recipeparser`). Versions no longer move on their own at each image build, so security updates need step 2 too.

---

### PyInstaller Bundle (`recipeparser.spec`)

The spec uses **directory mode** (not `--onefile`) for fast launch times. The output is `dist\RecipeParser\` — a folder containing the `.exe` and all dependencies.

**CustomTkinter packaging** is the most fragile part of the bundle. CustomTkinter ships theme JSON files, fonts, and image assets that PyInstaller's static analyser cannot discover automatically. The spec handles this explicitly:

```python
# collect_all captures: datas (themes/fonts), binaries, hiddenimports
_d, _b, _h = collect_all("customtkinter")
datas += _d
ctk_binaries = _b
hiddenimports_ctk = _h

# darkdetect is a hard runtime dependency of customtkinter
# (used for OS light/dark mode detection — must be bundled separately)
_d, _b, _h = collect_all("darkdetect")
datas    += _d
ctk_binaries += _b
hiddenimports_ctk += _h
```

The CI workflow validates the bundle after PyInstaller runs:
- `dist\RecipeParser\customtkinter\` directory must exist
- At least one `.json` theme file must be present inside it
- `darkdetect` must be present in the bundle

If any of these checks fail, the build stops before wasting time on Inno Setup.

**Other packages requiring explicit collection:**

| Package | Why |
|---------|-----|
| `lxml` | Native C extensions; static analysis misses sub-modules |
| `grpc` | Native DLLs not found by static analysis |
| `google.api_core`, `google.protobuf` | Protobuf native extensions |
| `customtkinter` | Theme/font data files + hidden sub-modules |
| `darkdetect` | Runtime dep of customtkinter, not imported directly |

---

### Local Build (Developer — build only, no release)

For quick iteration when testing PyInstaller or Inno Setup changes. The output is suitable for local testing only — **it does not publish a release**.

Prerequisites (one-time setup):

1. **Python from [python.org](https://www.python.org/downloads/)** — must include tcl/tk (checked by default). PlatformIO/embedded Python lacks `tkinter` and will fail the preflight check.
2. **Inno Setup 6** — download from [jrsoftware.org/isdl.php](https://jrsoftware.org/isdl.php), install to the default location.
3. Install Python dependencies:
   ```powershell
   pip install -r requirements.txt
   pip install -e . pyinstaller
   ```

**Run the build:**

```powershell
.\build_installer.ps1
```

The script cleans `dist\`, `build\`, and `output\`, runs PyInstaller, then compiles the installer with Inno Setup. Output: `output\RecipeParser-Setup-{version}.exe`. No release is created — for that, push a version tag and let GitHub Actions run.

---

### Troubleshooting

**`tkinter` not found / `customtkinter` not found**
> You are using a Python that does not include the GUI libraries (e.g. PlatformIO, Conda minimal, or a system Python on some Linux distros). Install Python from [python.org](https://www.python.org/downloads/) and ensure "tcl/tk and IDLE" is checked during installation.

**`No module named customtkinter` in the built `.exe`**
> The `collect_all("customtkinter")` call in `recipeparser.spec` failed to find the package. Ensure `customtkinter` is installed in the same Python environment that runs PyInstaller: `pip install customtkinter==5.2.2`. The CI workflow has an explicit pre-build import check and a post-build asset validation step to catch this.

**`FileNotFoundError` for a theme file when the `.exe` launches**
> CustomTkinter's theme JSON files were not bundled. This means `collect_all("customtkinter")` ran but the package's data files were not found. Check that `customtkinter` is properly installed (not just importable — it must have its `assets/` directory). Run `python -c "import customtkinter; print(customtkinter.__file__)"` and verify the directory contains `assets/`.

**`darkdetect` import error at runtime**
> `darkdetect` is a hidden dependency of `customtkinter` used for OS theme detection. It is now explicitly collected in `recipeparser.spec` via `collect_all("darkdetect")`. If you see this error, ensure you are using the latest `recipeparser.spec`.

**Version mismatch error in CI**
> `pyproject.toml` and `installer.iss` have different version numbers. Update both to the same value before pushing the tag.

**Installer `.exe` not found after Inno Setup**
> The `OutputBaseFilename` in `installer.iss` is `RecipeParser-Setup-{AppVersion}`. If `AppVersion` in `installer.iss` does not match the version in `pyproject.toml`, the CI verification step will catch this. Locally, check the `output\` directory for what was actually produced.

---

## Running Tests

**Regression tests (pytest):**
```bash
python -m pytest tests/ -v
```
Excludes `smoke_test_exe.py` and `smoke_test_docker.py` (run by CI separately).

**Smoke tests (standalone, optional):**
```bash
python tests/smoke_test_docker.py   # Validate Docker image builds
python tests/smoke_test_exe.py dist\RecipeParser\RecipeParser.exe 3.0.0  # After PyInstaller build
```

All Gemini interactions are mocked — no live API calls or API key required.

---

## Notes on Photo Coverage

Photo coverage varies significantly by book and is driven entirely by the EPUB's own image-to-recipe ratio:

- **Modern photographed cookbooks** (e.g. *The Woks of Life*, *Paul Hollywood's Pies & Puds*) typically have one hero photo per recipe and achieve 80–100% coverage.
- **Classic/text-heavy cookbooks** (e.g. *An Invitation to Indian Cooking*, *Italian Food*) use sparse plate photography to illustrate chapters rather than individual recipes. Coverage of 15–40% on these books is expected and correct — the parser is not missing photos that exist.

The `[HERO IMAGE:]` look-ahead mechanism specifically addresses books where the photo appears on a standalone page before the recipe, rather than inline with the recipe text.

---

## Known Limitations

- **Baker's percentage tables** in very long chapters (> ~76,000 characters after normalisation) may still fail to extract fully. This is a planned improvement.
- **Scanned / image-only EPUBs and PDFs** contain no machine-readable text and cannot be processed. PDFs without a text layer fail pre-flight.
- **DRM-protected EPUBs** and **password-protected PDFs** cannot be opened. You must hold a legitimate copy in a DRM-free format (e.g. via your own Calibre library).
