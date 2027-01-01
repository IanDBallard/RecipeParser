# RecipeParser

RecipeParser uses AI to extract recipes from **EPUB and PDF cookbooks** and saves them as a `.paprikarecipes` file you can import into [Paprika 3](https://www.paprikaapp.com/). It reads each recipe's ingredients, directions, times and servings, matches its photo, and files it under your own categories.

It is also the ingestion engine behind **[Cayenne](https://cayennerecipe.com/about)**, an advanced recipe manager designed for managing a whole recipe library, with built-in hybrid RAG search ([more below](#cayenne-the-recipe-manager)).

RecipeParser comes in three forms:
- **Windows app**: an installer, `RecipeParser-Setup-<version>.exe`, that needs no Python
- **Python CLI**: for scripting and batch runs
- **Ingestion API**: the FastAPI server that Cayenne uses to import, embed and search recipes

Extraction runs on Google's **Gemini** (`gemini-3.1-flash-lite` by default; set `GEMINI_MODEL` to try another). You need your own Gemini API key.

### AI models

Every default is in `recipeparser/config.py`, and each can be changed with the environment variable beside it.

| What it does | Provider | Default model | Variable |
|---|---|---|---|
| Recipe extraction and refinement (EPUB, PDF, URL and photo imports), and classifying a recipe's ingredients for the shopping list | Google | `gemini-3.1-flash-lite` | `GEMINI_MODEL` |
| Embeddings for search (`POST /embed` and the import's embedding step), 1536 dimensions | Google | `gemini-embedding-001` | `GEMINI_EMBEDDING_MODEL` |
| A picture of a recipe's dish (`POST /recipes/{id}/image/generate`, through Google's Interactions API) | Google | `gemini-nano-banana-3` (Nano Banana 3) | `GEMINI_IMAGE_MODEL` |
| Whether an imported picture shows food | Google | the same as `GEMINI_MODEL` | `GEMINI_FOOD_CHECK_MODEL` |
| A typed shopping item's aisle (`POST /shopping/aisles`, Google's Decisions API) | Google | `gemini-decision-1` | `GEMINI_DECISION_MODEL` |
| Answers about the cook's recipes (`POST /search/ask`) | Anthropic | `claude-opus-5-5` | `AI_SEARCH_MODEL` |
| Answers from Cayenne's help guide (`POST /assist/ask`) | Anthropic | `claude-haiku-5-5` | `HELP_MODEL` |
| A variation written out in full (`POST /recipes/{id}/full-recipe`) | Anthropic | `claude-opus-5-5` | `FULL_RECIPE_MODEL` |
| Which imported recipes are variations of another, and of which (Google's Decisions API; off by default) | Google | `gemini-decision-1` | `GEMINI_DECISION_MODEL` |
| Which ingredient lines mean another recipe, named by its place, and which one (Google's Decisions API; off by default) | Google | `gemini-decision-1` | `GEMINI_DECISION_MODEL` |

The Google calls use `GOOGLE_API_KEY` and the Anthropic calls `ANTHROPIC_API_KEY`. Keep extraction off `gemini-3.5-flash-lite`: it returned no usable refinement in 42 of 42 runs.

---

## Cayenne, the recipe manager

[Cayenne](https://cayennerecipe.com/about) is for cooks with a large recipe collection. RecipeParser gets recipes out of books; Cayenne is where you keep, search and cook from them.

- **Ask your library in plain words.** "Which of my soups freeze well?" is answered from your own recipes.
- **Hybrid RAG search.** Cayenne retrieves recipes by meaning (vector embeddings), by keyword, and by structured queries over your categories and recipe details. An AI agent then answers from the recipes it found.
- **Many import sources.** Most recipe websites, pasted text, photos, PDF and EPUB cookbooks, and Paprika, Mela, Recipe Keeper, Copy Me That and Crouton libraries.
- **Library management.** Your own nested category groups, filters that combine, and AI tagging into the categories you already use.
- **Cook, plan and shop.** Scaling to servings or to the tins you own, meal plans, and a merged shopping list grouped by aisle.
- **Works offline, on any device.** It installs from the browser. Importing and AI search need a connection.
- **No lock-in.** Export the whole library to Paprika's format at any time, pictures included.

Cayenne is in an invite-only beta, and free while it lasts. **[Request an invite](https://cayennerecipe.com/about)**.

---

## Features

These apply to the Windows app and the CLI:

- **Extracts the standard recipe fields**: name, ingredients, directions, servings, prep and cook time, description and notes
- **Embeds photos**: matches each recipe to its photo, including books that put the photo on its own page before the recipe
- **Categorises automatically**: files recipes under the categories in your own `categories.yaml`, which you can sync from Paprika
- **Category editor**: add, rename, reorder and delete categories in the app, without touching YAML
- **Handles varied layouts**: prose recipes, ingredient lists, baker's percentage tables and chapters with several recipes
- **Batch tools (CLI)**: process a folder of books, merge exports, or recategorise an existing export
- **Keeps going**: rate limits are retried, a failed section is skipped instead of ending the run, and a run that stops early saves the recipes it finished

The API reads more kinds of source (web pages, photos, scanned PDFs and other apps' exports) and stores structured recipes with embeddings. See [Cayenne Ingestion API](#cayenne-ingestion-api).

---

## Windows Installer (GUI)

### Download and Install

1. Download `RecipeParser-Setup-<version>.exe` from the [latest release](https://github.com/IanDBallard/RecipeParser/releases/latest) (or build it yourself — see [Local Build](#local-build-developer--build-only-no-release) below).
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
| Google API Key | Your Gemini key — click **Save** to persist it to `%APPDATA%\RecipeParser\.env` |
| **Free tier** | Check to limit to 5 requests/min (default on). Uncheck to use the Concurrency setting. |
| **Concurrency** | Max in-flight API calls (1–10, default 1). Enabled when Free tier is unchecked. |
| Parse Recipes | Starts the extraction pipeline; progress streams live to the log panel |
| Pause / Cancel | Pauses, resumes or stops the run |
| Open Folder | Opens the output folder in Explorer |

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

- Python 3.14 or later (`.python-version` names the version CI and the Docker image run)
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

The pre-push hook runs two checks. A pushed release tag (`v*`) must match the version in `pyproject.toml` and `installer.iss`. A pushed branch must pass the architecture-compliance gate (`acf-check-diff`, the mandates in `config/architecture/mandates.yml`). The gate comes from the arch-compliance package. Install the version CI pins in `.github/workflows/arch-compliance.yml` into the same Python that has this project's dependencies:

```bash
pip install "git+https://github.com/IanDBallard/arch-compliance-for-superpowers@v0.8.0"
```

Pull requests run the same gate in CI (`.github/workflows/arch-compliance.yml`), with ruff on the whole repository and the dependency checks described under [Dependency Management](#dependency-management).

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
usage: recipeparser [-h] [--version] [--output OUTPUT] [--sync-categories]
                    [--concurrency N] [--rpm N] [--folder DIR]
                    [--merge FILE [FILE ...]] [--recategorize FILE]
                    [epub]

positional arguments:
  epub                  Path to an .epub or .pdf cookbook, or a directory containing one

options:
  --version             Show the version and exit
  --output OUTPUT       Directory to write the .paprikarecipes file
  --sync-categories     Pull the live category hierarchy from your local Paprika database
                        and save to the user categories file. No EPUB required.
  --concurrency N       Max in-flight Gemini API calls (1–10, default 1). When --rpm is set,
                        RPM is the constraining factor.
  --rpm N               Requests per minute limit. When set, no more than N requests
                        start in any 60s window. Omit for no RPM cap.
  --folder DIR          Process every .epub and .pdf in DIR, one after another. Each book
                        gets its own .paprikarecipes file.
  --merge FILE [FILE ...]
                        Merge .paprikarecipes files into merged_<timestamp>.paprikarecipes,
                        dropping duplicates by name.
  --recategorize FILE   Categorise every recipe in a .paprikarecipes file again and write
                        <name>_recategorized.paprikarecipes.
```

**A free-tier key runs out of requests for the day.** Gemini's free tier allows a fixed number
of requests per model per day (500 at the time of writing), and a large cookbook needs more.
When the day's quota is used up, the CLI waits until Gemini says it resets (or tries every
30 minutes if Gemini gives no time) and carries on by itself, giving up after 24 hours of
waiting. If a run stops early — you press Ctrl-C, `docker stop` it, it gives up, or it
fails — the recipes finished so far are saved to `<book>-partial.paprikarecipes` beside
the normal output.

Each log line starts with the date, the time and the offset from UTC, such as
`2026-12-25 07:07:49 -0800`. A Docker container's clock is usually UTC (`+0000`). To log in your
own time, set `TZ`: `docker compose run -e TZ=America/Los_Angeles …`.

**Examples:**

```bash
# Standard extraction
recipeparser "The Woks of Life.epub"

# Pass a Calibre folder directly
recipeparser "C:\Calibre Library\Ken Forkish\The Elements of Pizza (621)"

# Write to a specific folder
recipeparser "Ottolenghi Simple.epub" --output ~/Desktop/paprika_imports

# Process a folder of cookbooks
recipeparser --folder ~/cookbooks --output ~/exports

# Merge two exports, dropping duplicates
recipeparser --merge a.paprikarecipes b.paprikarecipes --output ~/exports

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

The project includes the FastAPI server behind [Cayenne](https://cayennerecipe.com/about). It imports recipes, creates their embeddings, and runs Cayenne's AI search, sharing and shopping calls. It needs Cayenne's Supabase database, whose schema lives in Cayenne's private repository, so this section is mainly for Cayenne's own deployment.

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
{"status":"ok","contract":1,"version":"9.87.0","auth_mode":"verifying","regen_workers":"started","worker_polls":{"RegenWorker":"2026-09-30T19:05:28.123456+00:00","RecatWorker":"2026-09-30T19:05:31.004211+00:00"}}
```

`contract` is the contract number this API speaks and `version` is its release. Answers carry the
same two in the `Cayenne-Contract` and `Cayenne-Api-Version` headers, except an unhandled 500 and a
CORS preflight.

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
>
> Four later Cayenne migrations are deploy blockers in the same way:
>
> - `20261017090000_servings_source.sql`: every INSERT writes `servings_source`.
> - `20261221120000_recipe_originals.sql`: every import is written through its
>   `write_recipe` function and reads `profiles.base_language`, and the AI gate reads
>   its `allowance_left`. Without it every import fails and all AI work is refused.
> - `20261221200000_recipe_originals_complete.sql`: without it every share item fails,
>   both translation-count endpoints answer 503, and a restore that carries an original fails.
> - `20261230120000_recipe_video.sql`: every INSERT writes `video_url` and `video_title`, so
>   without it every import and restore fails.
>
> `20261231120000_recipe_variations.sql` stops no import, but without it `POST /recipes/{id}/full-recipe`
> answers 503 and the variation finder can suggest nothing. `20270103120000_recipe_uses_suggested.sql`
> stops none either, but without it no place reference can be suggested.
>
> [ARCHITECTURE.md](ARCHITECTURE.md) §13 has the detail.

**Required environment variables:**

| Variable | Description |
|---|---|
| `GOOGLE_API_KEY` | Google AI Studio key for Gemini API calls |
| `SUPABASE_URL` | Your Supabase project URL, e.g. `https://<ref>.supabase.co` — required for image uploads to the `recipe-images` bucket |
| `SUPABASE_SERVICE_ROLE_KEY` | Supabase **service-role** key (never the anon key) — required for image uploads, and the key the page-picture tokens are signed with (HKDF-derived). Never ship it in the Cayenne client. |

**Optional environment variables:**

| Variable | Default | Description |
|---|---|---|
| `ANTHROPIC_API_KEY` | unset | The Anthropic key behind `POST /search/ask`, `POST /search/look`, `POST /assist/ask` and `POST /recipes/{id}/full-recipe`, which answer 503 without it. The two searches also need `AI_READER_DATABASE_URL`. |
| `AI_READER_DATABASE_URL` | unset | A Supavisor pooler DSN that logs in as Cayenne's `ai_reader` role, with its password: where the search agent's SQL runs. |
| `AI_SEARCH_MODEL` | `claude-opus-5-5` | The model behind `POST /search/ask`. |
| `GEMINI_MODEL`, `GEMINI_EMBEDDING_MODEL`, `GEMINI_IMAGE_MODEL`, `GEMINI_FOOD_CHECK_MODEL`, `GEMINI_DECISION_MODEL` | see [AI models](#ai-models) | The Gemini models, one for each kind of call. |
| `HELP_CORPUS_URL` | unset | Where Cayenne publishes its help guide as JSON. Without it, or until it serves a usable guide, `POST /assist/ask` answers 503. Also needs `ANTHROPIC_API_KEY`. |
| `HELP_MODEL` | `claude-haiku-5-5` | The model behind `POST /assist/ask`. |
| `HELP_EFFORT` | `medium` | The effort sent with every Help question (the lowest that passes the answer test). |
| `FULL_RECIPE_MODEL` | `claude-opus-5-5` | The model behind `POST /recipes/{id}/full-recipe`. |
| `BRAVE_SEARCH_API_KEY` | unset | Brave Search key for a look's plain links and for Add Recipe's search (`POST /search/find`). Without it a look shows no plain links and `POST /search/find` answers 503. |
| `REGEN_WORKER_ENABLED` | `0` | Set to `1` to run the background workers inside the API process: regen, bulk recategorise, sharing, embedding, the delivery worker (only with `DELIVERY_WORKER_ENABLED` too), which translates a recipe found or received in another language, and the facts worker, which asks for the measure facts (what relates a line's weight, volume and count) of every recipe's lines, new, regenerated, restored or a shared copy still due. With it off no recipe gets them, and each stays queued. Requires `SUPABASE_SERVICE_ROLE_KEY` and Cayenne migration 014 (`regen_rpcs`) on top of the mandatory 013 above — without 014 the `claim_stale_recipes` / `regen_failed` RPCs do not exist and every poll raises. The facts worker's `claim_due_facts` / `facts_failed` RPCs come with `20261201010000_measure_facts_queue.sql`, and the delivery worker's with `20261221120000_recipe_originals.sql`. This flag gates only the workers; migration 013 is required regardless of its value. |
| `DELIVERY_WORKER_ENABLED` | `0` | Set to `1`, beside `REGEN_WORKER_ENABLED`, to run the delivery worker, which translates a recipe found or received in another language into its cook's. Off by default; the start-up log says which it is. Set it only once Cayenne shows a translated recipe: every delivery left pending since 9.70.0 is then translated, and charged a slot where it is not free. |
| `REGION_STEP` | `off` | `off` or `shadow`; any other value stops start-up. `shadow` runs the region step on each new recipe (one created in the last 7 days, once its lines are settled in its cook's language) and records what it would change in Cayenne's `region_step_runs`; it changes no recipe and costs the cook nothing. It needs `REGEN_WORKER_ENABLED` and Cayenne migration `20261224120000_region_step_runs.sql`. The owner's AI pause stops it, and the start-up log says which state it is in. |
| `VARIATION_FINDER_ENABLED` | `0` | Set to `1` to have each finished import followed by the variation finder, which suggests which of its recipes are variations of another. Off by default; the start-up log says which it is. Set it only once Cayenne shows a suggestion. It needs `GOOGLE_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY` and Cayenne migration `20261231120000_recipe_variations.sql`, not `REGEN_WORKER_ENABLED`. It asks nothing about an account for which AI is paused. |
| `PLACE_REFERENCES_ENABLED` | `0` | Set to `1` to have the place references suggested: for an ingredient line such as "the preceding ragout", the recipe it means. They are asked for after each import, once the variations are done, and after a translation lands (which needs `DELIVERY_WORKER_ENABLED`). Off by default, and apart from `VARIATION_FINDER_ENABLED`; the start-up log says which it is. Set it only once Cayenne shows the suggestions. It needs `GOOGLE_API_KEY`, `SUPABASE_SERVICE_ROLE_KEY` and Cayenne migration `20270103120000_recipe_uses_suggested.sql`. It asks nothing about an account for which AI is paused. |
| `VARIATIONS_TIMEOUT_SECS` | `30` | The longest either of these two waits for one answer. Their run after an import is held to about 60 seconds in all, and the one after a translation to about 30, which are not settings. |
| `PAGE_FETCH_PROXY` | unset | HTTP proxy for recipe-page fetches only (`UrlReader`'s direct fetch and the page-meta GET), e.g. `http://proxy.example:8888`. Jina, Gemini and Supabase never use it; an unreachable proxy is skipped. See CHANGELOG 9.35.0. |
| `CORS_ORIGINS` | the local dev servers (`http://localhost:5173`, `:4173`, `:4174`) | Comma-separated browser origins allowed to call the API. A deployment whose app is served from another origin must set it. Never a wildcard. |
| `LOG_LEVEL` | `INFO` | The level of the package's own loggers. uvicorn's `--log-level` sets only uvicorn's. The lines of httpx and hpack stay off at every level: they hold whole addresses, and so user ids. |
| `GEMINI_THINKING_LEVEL` | `minimal` | The thinking level sent with Gemini calls: `minimal`, `low`, `medium` or `high`. |
| `AISLE_MIN_CONFIDENCE` | `0.5` | Below this confidence `POST /shopping/aisles` answers `other`. |
| `GEMINI_DECISIONS_URL` | Google's `v1beta/decisions` address | The Decisions API endpoint. Override it for a test server. |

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
`SpecificationDocumentation/INGESTION_API.md` (in its private repository),
which is the source of truth; `recipeparser/adapters/api.py` implements it. Every endpoint but
`GET /health` takes `Authorization: Bearer <Supabase access token>`.

| Endpoint | Purpose |
|---|---|
| `POST /jobs` | Ingest a URL or pasted text. Answers `202 { job_id }` at once; the recipes reach the app by sync. |
| `POST /jobs/file` | Ingest a PDF, EPUB, `.paprikarecipes` export, Mela `.melarecipes` export or single `.melarecipe`, a Recipe Keeper, Copy Me That or Crouton export (`.zip`), a single Crouton recipe (`.crumb`), Plan to Eat export (`.csv`), schema.org Recipe JSON-LD file (`.json`, `.jsonld`), or a JPEG/PNG photo, the same way. |
| `POST /jobs/recategorize` | Queue a recategorisation of the caller's whole library, run by the recategorise worker. |
| `POST /jobs/{job_id}/cancel` | Stop the caller's job. |
| `GET /jobs/{job_id}`, `POST /jobs/{job_id}/pause`, `POST /jobs/{job_id}/resume` | The caller's ingestion_jobs row. Pause and resume are 409 until this process has claimed the job. Cayenne calls none of them. |
| `POST /recipes/{recipe_id}/image` | Store the picture a cook chose for their recipe. |
| `GET /recipes/{recipe_id}/image/page` | List the pictures on the recipe's web page as previews: `{ pictures: [{ token, preview }], missed }` (up to 8; `preview` a base64 JPEG within 320 pixels, `token` signed and good for 15 minutes). Stores nothing. Rate-limited to 30 an hour and 100 a day per user, even for a cook exempt from the AI allowance; it takes no AI allowance. 503 without `SUPABASE_SERVICE_ROLE_KEY`. |
| `POST /recipes/{recipe_id}/image/page` | `{ token }` → the picked picture as a JPEG within 1600 pixels. Stores nothing; the app then stores it with `POST /recipes/{recipe_id}/image`. Rate-limited to 60 an hour and 200 a day per user, with no AI allowance. |
| `POST /recipes/{recipe_id}/image/generate` | Ask Gemini for a picture of the recipe as drafted. |
| `DELETE /recipes/{recipe_id}/image` | Remove the recipe's picture. |
| `POST /recipes/{recipe_id}/translate` | Translate again: queue the delivery of the caller's recipe into their language once more, when it stopped or the master changed after one landed. Answers `{ result }`: `queued`, `changed` (the master is no longer the text delivered), `no_allowance` or `refused` (the delivery is waiting or landed); 404 for a recipe that is not the caller's. Rate-limited to 10 an hour and 30 a day per user; 503 while AI is paused. |
| `POST /recipes/{recipe_id}/full-recipe` | A variation and its original written as one full recipe: `{ original_id, ingredients, directions }` (the variation's lines as the device has them) → an NDJSON stream of one `progress` line, a `waiting` line for each two silent seconds, then one `draft` or `error` line. Stores nothing. Spends one of the cook's recipes when the draft is sent, and none on a failure; rate-limited to 10 an hour and 30 a day per user. 404 for a recipe that is not the caller's; 409 when the original is a variation itself, or the stored lines are not those sent; 503 without `ANTHROPIC_API_KEY`, or while AI is paused. See ARCHITECTURE.md §17. |
| `POST /embed` | `{ text }` → `{ embedding }`, a 1536-float vector from `gemini-embedding-001`, for Cayenne's search. |
| `POST /search/ask` | A deeper Library search: `{ text, today, measuring, history }` (`history`: 0–5 earlier turns of the conversation, oldest first, each `{ question, answer, chosen }`; `previous` and `filters` are still accepted for now and a later release removes them) → an NDJSON stream of `progress` lines, then one `answer` or `error` line. Rate-limited to 10 an hour and 30 a day per user; 503 until `ANTHROPIC_API_KEY` and `AI_READER_DATABASE_URL` are both set. See ARCHITECTURE.md §15. |
| `POST /search/look` | A look for an answer's gaps: `{ question, answer, chosen, measuring, exclude, scope }` (`scope` `"sites"`, the cook's own sites, the default, or `"web"`) → an NDJSON stream of `progress` lines, then one `candidates` line (the agent's checked finds, with up to 3 plain links (empty note) after the finds; a numbered round-up is dropped by its title, and every other page is fetched first, about 4 s at most, and dropped when it declares no schema.org Recipe with ingredients and steps in JSON-LD, while a page that cannot be fetched is kept) or one `error` line. Spends one search slot; 503 as `POST /search/ask`. |
| `POST /assist/ask` | Cayenne's Help: `{ question, history, screen, problems, os, browser, installed }` (`history`: 0–5 earlier `{ question, answer }` turns, oldest first) → `{ kind: "answer", text, sections }` (the ids of the guide sections cited) or `{ kind: "not_covered" }`. Answered by Claude Haiku 5.5 from the guide at `HELP_CORPUS_URL`. Rate-limited to 20 an hour and 60 a day per user; 503 when paused, not configured or without a usable guide; 502 on a failed call. See ARCHITECTURE.md §16. |
| `POST /search/find` | Add Recipe's search turn, Brave Search alone with no model: `{ query, exclude }` (`query` 1–120 characters once trimmed; `exclude` up to 100 addresses, compared once normalised) → JSON `{ sites, web, sites_asked }`: up to 3 rows on the cook's own sites (results with a recipe block first) and up to 5 from the open web, each `{ url, title, site, note, status }` (`recipe_id` too when `status` is `yours`). A numbered round-up is dropped by its title. Results without a recipe block are fetched (at most 8, about 4 s in all): one that declares no schema.org Recipe with ingredients and steps is dropped, and one that cannot be fetched comes after the rest. Two Brave requests at once, 5 s each; one failing leaves its group empty, all failing is 502. Its own cap of 30 an hour and 100 a day per user, apart from search; 503 without `BRAVE_SEARCH_API_KEY` or `AI_READER_DATABASE_URL`, or while AI is paused. |
| `POST /shopping/classify`, `POST /shopping/aisles` | Work out the food, count and aisle of shopping-list lines, and the aisle of items typed by hand. |
| `POST /shares`, `POST /shares/recipient`, `POST /shares/{share_id}/accept`, `/decline`, `/cancel` | Send recipes to another cook, who accepts or declines them. |
| `POST /shares/{share_id}/translation-count` | Before accepting, with the items skipped so far (`{ skip_item_ids }`, optional): `{ needs_translation, slots, slots_left }`, at most how many of the recipes would wait for translation into the recipient's language, the slots they take and the slots left (`null` for an exempt account, 0 for one with no allowance). 404 unless the caller is the recipient; 409 once the share is no longer pending. |
| `POST /household/invites`, `POST /household/invites/{invite_id}/accept`, `/decline`, `/cancel` | Invite someone to a household, and answer or withdraw the invitation. |
| `POST /household/leave`, `POST /household/members/{member_id}/remove`, `POST /household/copy` | Leave a household, remove a member, or copy the household's recipes. |
| `GET /household/recipes/{recipe_id}/translation-count` | Before copying a member's recipe: the same `{ needs_translation, slots, slots_left }`, at most how many would wait for translation into the caller's language, the slots they take and the slots left (`null` for an exempt account, 0 for one with no allowance); 404 for a recipe the caller may not copy. |
| `GET /health` | Liveness and boot state (above). |

Ingestion is never synchronous: there is no `POST /ingest` (removed; recipes are written by the job
and synced to the app, never returned in a response). The one recipe a response holds is the unsaved
draft of `POST /recipes/{recipe_id}/full-recipe`.

---

## Using It from Python

```python
import os

from google import genai

from recipeparser.adapters.cli import run_cli_pipeline

client = genai.Client(api_key=os.environ["GOOGLE_API_KEY"])
output_path = run_cli_pipeline("path/to/cookbook.epub", "./output", client, rpm=5, base_language="en")
print(f"Exported to: {output_path}")
```

This is the function the CLI and the Windows app call. `base_language` is required: it is the two-letter code of the language a chunk's figures are read under when its own language cannot be detected. It raises `RecipeParserError`, `RuntimeError` or `ValueError` when a book cannot be processed.

---

## How It Works

### 1. EPUB Parsing
The EPUB is opened with `ebooklib`. Each HTML chapter is parsed with BeautifulSoup: `<img>` tags are replaced with plain-text `[IMAGE: filename.jpg]` breadcrumb markers, then the HTML is stripped to plain text. Images smaller than 20 KB (decorative separators, icons) are discarded, and so is any image that does not look like a photograph: under 100 px on an edge, wider than 4:1, blank or nearly uniform, or ink-on-paper line art such as an ornament or a block of text (`io/readers/photo_check.py`); qualifying photos are extracted to a temporary directory, and each chunk carries the bytes of the photos its markers name, so the photo the model picks for a recipe is still there when it is stored or embedded in the export. PDFs follow the same path, one chunk per page, or a single chunk when the whole document is short.

### 2. Hero-Image Look-Ahead Injection
Some books (e.g. Paul Hollywood's *Pies & Puds*) place the hero photograph on a standalone page immediately before the recipe text. That tiny page contains no recipe content, so it would normally be skipped. The reader (EPUB and PDF alike) detects these "image-only stubs" and prepends the image filename as a `[HERO IMAGE: ...]` marker into the following recipe chunk, giving the LLM a definitive signal.

### 3. Recipe Candidate Filtering
A fast heuristic (`is_recipe_candidate`) checks each chunk for the co-presence of quantity keywords (`cup`, `tbsp`, `gram`, `ml`, `oz`, etc.) and structural keywords (`preheat`, `bake`, `stir`, `method`, `ingredients`, etc.) before any API call is made. It knows the same kinds of word in French, German, Italian, Spanish and Dutch, and a chapter in any other language is read rather than dropped. Author bios, glossaries, copyright pages and the back-of-book index are left out without spending any API quota. The filter applies to EPUBs; every page of a PDF is sent.

### 4. Pre-Normalisation for Complex Tables
Cookbooks that use baker's percentage tables (columnar `INGREDIENT / QUANTITY / BAKER'S %` layouts — common in professional bread books) are detected and sent through a separate Gemini normalisation pass before extraction. The table is converted to a readable `ingredient: quantity — percentage` format that the extraction prompt can handle reliably.

### 5. Extraction and Refinement
Chunks run in parallel, up to the concurrency you set (1 by default for the CLI and the app), and a shared rate limiter keeps to `--rpm`. For each chunk, Gemini extracts the recipes, then refines each one into structured ingredients and directions and creates its embedding. Every API call has its own timeout. A chunk lost to a busy or rate-limited Gemini is tried once more at the end; any other failure is logged and skipped without ending the run.

### 6. Categorisation
Finished recipes are categorised five at a time against your `categories.yaml`. Only names from your list are accepted, at most two per recipe, and never a category together with its own parent.

### 7. Paprika Export
Each recipe is written as a gzip-compressed JSON entry in Paprika 3's format, inside a ZIP archive with the `.paprikarecipes` extension. Its photo is embedded in the entry; a recipe with no matched photo leaves the photo fields out.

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

Top-level entries and subcategories are both valid Paprika category names. A new installation starts with `EPUB Imports` alone, so add your own categories or run `recipeparser --sync-categories` before your first book.

---

## Package Structure

```
recipeparser/
├── __main__.py        CLI entry point (argparse)
├── core/              The pipeline and its stages (extract, refine, embed, assemble, tag); no file or database code
├── io/
│   ├── readers/       EPUB, PDF, web page, photo, Paprika, Mela, Recipe Keeper, Copy Me That, Plan to Eat, JSON-LD and Crouton
│   ├── writers/       Paprika archive, Cayenne archive, Supabase and image storage
│   └── category_sources/  YAML file, Paprika database, Supabase
├── adapters/
│   ├── cli.py         Runs the pipeline for the CLI and the Windows app
│   ├── gui.py         CustomTkinter app: parse window and category editor
│   ├── api.py         The FastAPI server; its routes live in the *_api.py files beside it
│   ├── *_worker.py    Background workers (regenerate, recategorise, embed, share, facts, delivery, maintenance)
│   └── ai_search/     The agent behind Cayenne's AI search
├── gemini.py          Gemini calls, prompts and retries
├── config.py          Tuneable constants and model names
├── models.py          Pydantic models
└── paths.py           User-writable paths (app data, categories, output)

scripts/               Operator scripts, run by hand; each one's docstring says how. judge_roles.py judges which recipes are a Dish, a Component or both; find_variations.py suggests which are variations of another; find_references.py suggests which recipe a line such as "the preceding ragout" means
tests/                 pytest suite, golden files and post-build smoke tests
recipeparser.spec      PyInstaller build spec
installer.iss          Inno Setup installer script
build_installer.ps1    Local installer build (PowerShell)
```

[ARCHITECTURE.md](ARCHITECTURE.md) describes the design in detail, and [CHANGELOG.md](CHANGELOG.md) lists every release.

---

## Build & Release Pipeline

**GitHub Actions is the source of truth for releases.** The workflow builds on a fixed environment (the Python in `.python-version`, pinned deps) so the installer is consistent across all contributors, regardless of local Python version. To publish a release, merge a new minor version to `master`: CI tags it and does the rest. A patch is released only when you tag it yourself.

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
Pull request / push to master / v* tag
      │
      ▼
┌─────────────────────────────────────────────────────┐
│  Job 1: test  (ubuntu-26.04, Python 3.14)          │
│                                                     │
│  • pip install -r requirements.txt + pytest         │
│  • pytest tests/ --cov=recipeparser                 │
│  • Runs on every PR, on master and on a v* tag      │
│  • Fast feedback — no Windows runner needed         │
└─────────────────────────────────────────────────────┘
      │  (tag push or workflow_dispatch only)
      ├─────────────────────────────────────────────────┐
      ▼                                                 ▼
┌─────────────────────────────┐  ┌─────────────────────────────────────┐
│  Job 2: build               │  │  Job 3a: smoke-test-docker           │
│  (windows-2025-vs2026)      │  │  (ubuntu-26.04)                      │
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
│  Job 3b: smoke-test  (windows-2025-vs2026)          │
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
│  Job 4: release  (ubuntu-26.04)                     │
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
pyproject.toml   →  version = "X.Y.Z"
installer.iss    →  #define AppVersion "X.Y.Z"
```

> The CI workflow validates these match before building. If they differ it fails immediately with a clear error message.

**Step 2 — Merge to `master`:**

When the tests pass, the `tag` job tags the first version of a new minor series (`9.65.0` after `9.64.x`) and starts its release. Nothing else is needed.

A patch (`9.65.1` after `v9.65.0`) is not tagged. To release one, tag its merge commit on `master`:

```bash
git tag v9.65.1 <commit>
git push origin v9.65.1
```

**Step 3 — GitHub Actions takes over automatically:**

- Builds the PyInstaller bundle on `windows-2025-vs2026`
- Validates customtkinter assets are present in the bundle
- Compiles the Inno Setup installer
- Creates a GitHub Release named `vX.Y.Z` with auto-generated release notes
- Attaches `RecipeParser-Setup-X.Y.Z.exe` to the release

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
python tests/smoke_test_exe.py dist\RecipeParser\RecipeParser.exe X.Y.Z  # After PyInstaller build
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

- **Scanned PDFs** without a text layer have no text to read, and the CLI and the Windows app refuse them. Run the file through an OCR program first ([OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) is a free one) and use the copy it makes. The API transcribes scans of up to 40 pages with AI.
- **Image-only EPUBs** cannot be processed.
- **Very long PDFs**, over 2,000 pages, are refused.
- **DRM-protected EPUBs** and **password-protected PDFs** cannot be opened. You must hold a legitimate copy in a DRM-free format (e.g. via your own Calibre library).

---

## License

RecipeParser is free software under the [GNU General Public License v3.0](LICENSE) (GPL-3.0-only). You may use, change and share it; if you distribute a version of it, you must provide that version's source code under the same license.

It uses two libraries under the GNU Affero General Public License: [EbookLib](https://github.com/aerkalov/ebooklib), which reads EPUBs, and [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which reads PDFs. The AGPL adds a condition for network services: if you change RecipeParser and let people use it over a network, offer them the source code of the version you run.
