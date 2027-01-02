# RecipeParser Architecture & Design

## 1. Overview & Goals

RecipeParser is an AI-powered recipe extraction engine that converts any recipe source (EPUB, PDF, URL, photo, plain text, or a recipe app's export) into structured `CayenneRecipe` objects with Fat Token directions, structured ingredients, and semantic embeddings.

### Design Goals

- **Zero technical debt**: no compatibility shims, no legacy bridges, no "temporary" workarounds.
- **An engine without I/O**: `core/` knows nothing of files, databases, HTTP routes or UI. It takes chunks of text and returns recipes. It does call the model, through `recipeparser.gemini` with the client it is given.
- **Adapter-owned concerns**: reading the source, sourcing categories, writing the output and reporting status belong to the adapter (CLI, GUI or API).
- **An explicit state machine**: a run's status is a first-class object any adapter can observe, pause and cancel.
- **Image storage**: the API stores recipe pictures in Supabase Storage. The CLI and GUI have no Supabase dependency and upload nothing; their `.paprikarecipes` output embeds a recovered photo's bytes instead.

An earlier version of this document described a provider abstraction, a `RecipeEngine` and an `ExtractionFSM`. They were designed and never built, and were removed from here on 2026-12-23. [PROVIDER_GUIDE.md](PROVIDER_GUIDE.md) and the git history keep them.

## 2. Module Map

> Redrawn 2026-12-23 from `git ls-files recipeparser/`. Each line is taken from the module's own docstring. A pull request that adds, moves or deletes a module changes this map.

```
recipeparser/
│
├── core/                          # No imports from io/ or adapters/
│   ├── pipeline.py                # RecipePipeline: routes Chunks through the stages, in parallel, rate-limited
│   ├── stages/                    # One module per stage
│   │   ├── extract.py             # EXTRACT: raw recipes from text, held to the verbatim rule
│   │   ├── refine.py              # REFINE: Fat Tokens and the writer's second measure
│   │   ├── embed.py               # EMBED: the 1536-dimension vector
│   │   ├── assemble.py            # ASSEMBLE: the final IngestResponse; no API calls
│   │   ├── tag.py                 # TAG: Dish/Component judged, then one axis per call, five recipes per call (F-246)
│   │   └── categorize.py          # The rules every tagging answer is held to, shared by TAG and recategorise
│   ├── fsm.py                     # PipelineController: the state machine (pause, cancel, progress)
│   ├── job_signal.py              # One running job's cancel flag and its last sign of life
│   ├── quota_wait.py              # Waiting out a used-up daily Gemini quota
│   ├── rate_limiter.py            # GlobalRateLimiter: the process-wide Gemini rate limit
│   ├── models.py                  # Chunk, InputType, SourceMeta: the reader → pipeline contract
│   ├── ports.py                   # The CategorySource and ImageStore ports
│   ├── chunk_recipes.py           # The one way to take the recipes from a chunk's text: EXTRACT and its checks
│   ├── lost_ingredients.py        # The ingredient lines and amounts a page states and its text came without, put back
│   ├── placing.py                 # Which of two overlapping parts a recipe is taken from
│   ├── markdown_links.py          # The links and images of a Markdown text, read in one pass
│   ├── sites.py                   # Which listed site a host is on, and the social and video sites
│   ├── post_links.py              # The links in a social post's own text, and which one is its recipe's
│   ├── post_recipe.py             # Whether a recipe is complete, and which one on a linked page is the post's dish
│   ├── engine.py                  # deduplicate_recipes only
│   ├── regen.py                   # Pure helpers for regenerating derived recipe data
│   ├── citation.py                # Where a recipe came from, as four citation columns
│   ├── video.py                   # A recipe's one video: one form per video, its title, what may be stored
│   ├── taxonomy.py                # The one walk from a category to its axis
│   ├── roles.py                   # The one judge of whether a recipe is a Dish, a Component or both
│   ├── variations.py              # Whether a recipe is a variation of another, and of which: the two questions
│   ├── place_references.py        # Which recipe an ingredient line names by its place: the three questions
│   ├── full_recipe.py             # The checks a full recipe passes before the cook sees it
│   ├── derived_id.py              # The id a row gets from its owner and what it is about; twin of Cayenne's
│   ├── clock.py                   # utc_timestamp: the one timestamp format written
│   ├── db_text.py                 # Text taken down to what the database can hold
│   │
│   ├── language.py                # A chunk's language, and the convention its figures are read under
│   ├── convention.py              # How a written figure is read under a language and region
│   ├── recipe_words.py            # The words that mark a recipe in each translatable language
│   ├── translation.py             # The translation of a recipe's source text, by one Gemini call
│   ├── numbers_check.py           # The numbers check of a translation, and the languages translated
│   ├── fixed_measures.py          # Old measures of one agreed size, written in grams before a translation
│   ├── foreign_spans.py           # Times and yields written in French, German, Italian, Spanish or Dutch
│   │
│   ├── fat_tokens.py              # The Fat Token grammar and the checks on REFINE's output
│   ├── lost_words.py              # A token that holds its use where its words belong gets them back from the source
│   ├── made_food.py               # REFINE's third answer for an ingredient line, a food made beforehand, stored as an ingredient
│   ├── count_tokens.py            # Counts in the method that must scale with the recipe
│   ├── headings.py                # The text rules for an ingredient-list heading
│   ├── numbers.py                 # The numbers a text writes, by value
│   ├── number_words.py            # The number words of recipe text, one table keyed by language
│   ├── durations.py               # Times and servings as min/max plus a note
│   ├── temperatures.py            # The temperatures a direction states, each wrapped in a token
│   ├── pans.py                    # The tins a recipe names, its bake type and step, its core temperatures
│   ├── servings.py                # What a yield text says, and base_servings with its source
│   ├── tin_servings.py            # How many servings a bake makes, from its tins
│   ├── yields.py                  # The yield kinds a recipe has, and the container of a pie or pastry
│   ├── unit_kinds.py              # What a unit word measures, and a word's singular; a leaf
│   ├── stated_sizes.py            # Sizes that tell one measuring system from another
│   ├── measure_words.py           # The words reader: which written figure is a line's second measure; a leaf
│   ├── measure_facts.py           # A line's second measure and its facts: every rule and check on a fact
│   ├── stored_facts.py            # The facts ask: the measure rules, in REFINE's frame, of lines already stored
│   │
│   ├── recipe_pictures.py         # A recipe's picture, for RecipePipeline: food check, choice, storing, losses
│   ├── picture_check.py           # Whether a picture an import would store is food (model call injected)
│   ├── picture_gen.py             # An AI picture of the finished dish: prompt, call, JPEG
│   ├── picture_loss.py            # Why a recipe was written without its picture
│   └── providers/                 # An empty __init__.py only: the provider layer was never built
│
├── io/
│   ├── formats.py                 # The one registry of what an import accepts (§7)
│   ├── readers/                   # RecipeReader (in __init__.py): source → List[Chunk]
│   │   ├── epub.py                # EpubReader: text, images and chunking
│   │   ├── parts.py               # Reads a long text in overlapping parts
│   │   ├── pdf.py                 # PdfReader: pre-flight, images, pages joined into chunks
│   │   ├── pdf_layout.py          # A PDF page's lines, measured as shares of its height
│   │   ├── running_heads.py       # Leaves a PDF's running headers and page numbers out
│   │   ├── url.py                 # UrlReader: via r.jina.ai, direct fetch on failure
│   │   ├── tiktok.py              # A TikTok post's own caption, from the page TikTok serves
│   │   ├── page_video.py          # A page's video: the one its recipe data names, else its only player
│   │   ├── image.py               # ImageReader: a photographed recipe, through vision OCR
│   │   ├── paprika.py             # PaprikaReader: .paprikarecipes archives (Paprika and Cayenne)
│   │   ├── mela.py                # MelaReader
│   │   ├── recipe_keeper.py       # RecipeKeeperReader
│   │   ├── copy_me_that.py        # CopyMeThatReader
│   │   ├── plan_to_eat.py         # PlanToEatReader
│   │   ├── crouton.py             # CroutonReader
│   │   ├── json_ld.py             # JsonLdReader
│   │   ├── book_images.py         # Carries a book's photographs onto its chunks
│   │   ├── photo_check.py         # Whether a book image looks like a photograph of a dish
│   │   ├── guarded_fetch.py       # The one way a page, a picture or a share link is fetched, or a link followed to its end
│   │   ├── fetch_watchdog.py      # Holds a guarded fetch to its wall-clock budget
│   │   ├── _html_library.py       # What the zip-of-HTML readers share
│   │   ├── _pictures.py           # The picture bounds every library reader shares
│   │   └── _recipe_text.py        # The chunk text a library reader builds for one recipe
│   ├── writers/                   # RecipeWriter (in __init__.py): List[IngestResponse] → destination
│   │   ├── supabase.py            # write_recipe_to_supabase: the API is the sole writer of recipes
│   │   ├── image_store.py         # SupabaseImageStore: the ImageStore port on Supabase Storage
│   │   ├── picture_scale.py       # Brings a picture to Cayenne's stored size
│   │   ├── picture_copy.py        # Reads a picture back out of the bucket, for a restore
│   │   ├── paprika_zip.py         # PaprikaWriter: a .paprikarecipes archive
│   │   ├── cayenne_zip.py         # CayenneZipWriter: a Paprika archive with _cayenne_meta
│   │   └── entry_names.py         # Archive entry names, kept distinct
│   └── category_sources/          # CategorySource implementations (the port is in core/ports.py)
│       ├── supabase_source.py     # The user's taxonomy from the categories table (API)
│       ├── yaml_source.py         # From a YAML file (CLI and GUI)
│       ├── paprika_db.py          # From a local Paprika SQLite database
│       └── restore_paths.py       # Creates the categories a Cayenne restore needs, level by level
│
├── adapters/
│   ├── cli.py                     # run_cli_pipeline: Reader → RecipePipeline → PaprikaWriter
│   ├── gui.py                     # CustomTkinter GUI
│   ├── api.py                     # The FastAPI app, its lifespan and wiring; /health and /embed
│   ├── auth.py                    # Who a request is: the Supabase JWT check, and the test bypass
│   ├── idempotency.py             # One answer per Idempotency-Key
│   ├── ai_gate.py                 # The AI gate: kill switch, recipe cap, rate limits
│   ├── rate_limits.py             # The in-process rate windows behind the gate
│   ├── profiles.py                # A cook's base language, from their profile
│   ├── owned_recipe.py            # A recipe read as its owner's, or refused in the caller's words
│   ├── ndjson.py                  # An answer streamed as NDJSON from a worker thread
│   ├── error_log.py               # An error as a log may hold it: type, code and frames, never the message
│   │
│   ├── ingest_api.py              # POST /jobs and POST /jobs/file
│   ├── upload_rules.py            # The 413 sentence an upload and a picture share
│   ├── ingest_jobs.py             # An import job, from its read to its row's last write; the dispatcher
│   ├── jobs_api.py                # Job status, pause, resume, cancel, and POST /jobs/recategorize
│   ├── job_records.py             # An ingest job's row in ingestion_jobs
│   ├── job_claim.py               # Claims the oldest pending job of one kind
│   ├── job_sink.py                # Per-job bookkeeping: what was written, skipped, refused or lost
│   ├── ingest_liveness.py         # Keeps live ingest rows fresh; ends those whose process died
│   ├── heavy_slot.py              # One heavy Gemini job at a time in this process
│   ├── suggestion_finder.py       # After an import or a delivery, asks about its recipes, one pass after another (§17)
│   ├── suggestion_run.py          # What the passes share: the time, the threads, the reads, the writing thread
│   ├── variation_finder.py        # The pass that suggests which recipes are variations (§17)
│   ├── place_finder.py            # The pass that suggests which recipe a line names by its place (§17)
│   ├── page_fetch.py              # Reads a page into a chunk for a URL import; its picture
│   ├── post_follow.py             # Follows a social post's link to its recipe, for a URL import (§10)
│   ├── refusing_hosts.py          # The record of websites that refuse automated imports
│   │
│   ├── recipe_images_api.py       # A recipe's own picture: store, remove, generate, take from its page
│   ├── page_picture_token.py      # A signed, expiring token for a page picture on offer
│   ├── shares_api.py              # The recipe-sharing endpoints
│   ├── household_api.py           # The household endpoints
│   ├── translate_api.py           # POST /recipes/{id}/translate; the translation-count model
│   ├── full_recipe_api.py         # POST /recipes/{id}/full-recipe: a variation written out in full (§17)
│   ├── shopping_api.py            # The shopping classify and aisles endpoints
│   ├── search_api.py              # POST /search/ask, /search/look and /search/find
│   ├── brave.py                   # The Brave Web Search client
│   ├── help_api.py                # POST /assist/ask: Help's answer from the guide
│   ├── help_corpus.py             # Fetches and holds Cayenne's guide (HELP_CORPUS_URL)
│   │
│   ├── regen_worker.py            # The reprocess worker: stale rows → REFINE and EMBED; run_workers
│   ├── embed_worker.py            # Keeps every recipe's embedding current
│   ├── facts_worker.py            # Asks the measure facts of recipes' lines
│   ├── recat_worker.py            # The bulk recategorise worker
│   ├── share_worker.py            # The recipe-sharing copy job
│   ├── maintenance_worker.py      # The timed share and household sweeps
│   ├── delivery_worker.py         # Translates a foreign-language recipe into its cook's language
│   │
│   └── ai_search/
│       ├── agent.py               # The agent loop behind /search/ask
│       ├── prompt.py              # Its instructions and request context
│       ├── tools.py               # Its four tools, and the record of every recipe id they return
│       ├── sql_gate.py            # The allow-list for SQL the agent writes
│       ├── ai_db.py               # The ai_reader connection its SQL runs through
│       ├── answer.py              # The answer's shape and the checks that clean it
│       ├── look.py                # The look agent behind /search/look
│       ├── look_prompt.py         # Its instructions and request
│       ├── links.py               # Plain links from Brave Search, for a look
│       ├── find.py                # The rules of /search/find: its queries, and what becomes a row
│       ├── recipe_pages.py        # Whether a page declares a recipe
│       ├── roundups.py            # A numbered round-up, told from its title
│       ├── help.py                # The Help request, call and reply kind
│       └── full_recipe.py         # The one call that writes a full recipe
│
├── gemini.py                      # The Gemini calls, with timeout, back-off and retry
├── prompt_rules.py                # Prompt texts more than one path of gemini.py sends
├── yield_rules.py                 # The yield rules the model reads
├── decisions.py                   # The Gemini Decisions API client
├── usage.py                       # Who an AI call is for, and the record of its tokens
├── shopping.py                    # The shopping classify call
├── shopping_words.py              # Whether a classified food is in its line's own words
├── shopping_aisles.py             # The typed-item aisles call
├── categories.py                  # Taxonomy loading and categorisation for the CLI's recategorise
├── categories.yaml                # The taxonomy file bundled with the package
├── recategorize.py                # Re-categorise an existing .paprikarecipes archive (CLI)
├── paprika_db.py                  # Locates and reads the live Paprika 3 SQLite database, read-only
├── models.py                      # Pydantic models for structured Gemini output and the API
├── config.py                      # Configuration constants, the model names among them
├── exceptions.py                  # The RecipeParserError hierarchy
├── logging_setup.py               # One console handler for the package's loggers; the run log's format
├── paths.py                       # User-writable paths for persisted data
├── utils.py                       # Shared file and text helpers
└── __main__.py                    # Entry point: python -m recipeparser
```

## 3. Core Engine

The orchestrator is `RecipePipeline` (`core/pipeline.py`). An adapter builds one with a Gemini client, a `PipelineController` and a `CategorySource`, and optionally an `ImageStore`, a picture source, a food check and a Decisions client, then calls `run(chunks, base_language=..., ...)`.

### Stages

`chunk_stages()` picks a chunk's stages from its `InputType`:

| Chunk | Stages |
|---|---|
| A Cayenne archive entry with its embedding | ASSEMBLE (no model call) |
| A Cayenne archive entry without one | EMBED, ASSEMBLE |
| An entry its reader marked as skipped | none; the reason is reported |
| Everything else | EXTRACT, REFINE, EMBED, ASSEMBLE, then TAG |

```
List[Chunk]
     │   in parallel, each chunk inside its own error boundary
     ▼
  EXTRACT    raw recipes, their numbers and language held to the source text
     ▼
  REFINE     structured ingredients and Fat Token directions
     ▼
  EMBED      the 1536-dimension vector
     ▼
  ASSEMBLE   the IngestResponse, handed to on_result as soon as it is made
     ▼
  TAG        over every five finished recipes, one axis per call (§8); handed to on_tags
```

A chunk may bring its recipes with it (`Chunk.carried`): the read of a social post extracts them before the pipeline starts (§10). EXTRACT is still announced for such a chunk, and makes no model call. Either way the recipes come from `core/chunk_recipes.py`, which checks the figures, drops what the text does not hold and says why. Where a web page's text gives a recipe without a method, or none, it also reads the page's own text (`Chunk.second_text`: the recipe it states in its JSON-LD, else its visible text, `io/readers/page_text.py`) and gives that dish the method found there. An ingredient line the page states in its JSON-LD (`Chunk.stated_ingredients`) and the recipe has nothing like is put back without a reading (`core/lost_ingredients.py`).

TAG is not a per-chunk stage: it runs over recipes `on_result` has already received, so a tagging failure never costs a recipe.

Before the axes, TAG has each recipe with ingredient lines judged Dish, Component or both (`core/roles.py`, `IngestResponse.roles`), for an account with no axes too, because a recipe that is a Component and not a Dish is not asked for Meal or Course. It judges only with a Decisions client (the API passes one when `GOOGLE_API_KEY` is set) and an account that has both Role rows, ten recipes to a request (`ROLES_BATCH_SIZE`); `on_tags` links them by key (`role.dish`, `role.component`), in a write of its own. A request that fails twice leaves its recipes' roles unset and is reported as a failed "Used as"; a 429 is not tried again, and the requests still to make for that batch are given up on with it. After three groups in a row have failed (`ROLES_STOP_AFTER`; a 429 counts as one, an answered group starts the count again) the judge is asked no more in that run (`JudgeRun`), and the recipes left are reported as failed "Used as" too. The Decisions client raises its own `DecisionsAPIError` for a spent quota, so that neither waits in `QuotaWait` nor stops the run.

### What a failure costs

- A failed chunk is reported through `on_skip` and never ends the run. One lost to a busy or rate-limited Gemini is tried once more at the end.
- A category source that cannot load raises `CategoryLoadError` before any chunk starts, so a run never finishes untagged by accident.
- `JobCancelledError` and `DailyQuotaExhaustedError` stop the whole run. The CLI, and a running ingest job in the API, install a `QuotaWait` (`core/quota_wait.py`) that waits for the daily quota to reset and gives up after 24 hours.
- A picture that cannot be stored costs the picture, not the recipe, and is reported through `on_picture_lost`.

## 4. Externalized FSM

`PipelineController` (`core/fsm.py`) holds a run's status and its pause and cancel signals. It knows nothing of Supabase, files or UI.

| Status | Meaning |
|---|---|
| `IDLE` | Not running. A finished run returns here, whether it completed, failed or was cancelled. |
| `RUNNING` | Processing chunks. |
| `PAUSING` | A pause was asked for; the worker has not reached a pause point yet. |
| `PAUSED` | Stopped at a pause point until resumed or cancelled. |
| `RESUMING` | A resume was asked for; the worker is about to continue. |
| `CANCELLING` | A cancel was asked for; the run is winding down. |

`_TRANSITIONS` maps each (status, event) pair to the next status. `transition(event)` applies one, and returns `False` with a warning for a pair the table does not hold; `transition_or_raise(event)` raises `PipelineTransitionError` instead. No other code assigns `status`.

- **Control:** `request_pause()`, `request_resume()` and `request_cancel()` may be called from any thread. The pipeline calls `check_pause_point()` between units of work: it blocks while paused, and returns `False` when the run is cancelled. `cancel_requested` stays set after the wind-down, because by then the status is `IDLE` again.
- **Observation:** the controller takes two callbacks. `on_stage_change(stage)` fires as the run enters a stage (`EXTRACTING`, `REFINING`, `EMBEDDING`, and `CATEGORIZING` for TAG; ASSEMBLE is too quick to announce), and `on_progress(stage, completed, total)` as work completes. A callback that raises stops the run rather than leave a job showing a stale state.

The status says whether a run is moving; the stage says how far it has got. The API writes the stage to the job row (§12).

## 5. Model Calls

There is no provider abstraction. The Gemini calls are functions in `recipeparser/gemini.py`, each taking the `google.genai.Client` its caller holds. Claude is called only from `adapters/ai_search/` (§15, §16, §17). Which modules may import a model SDK is a rule: *Model SDK owners* in `config/architecture/ARCHITECTURE.md`. The models, and the variables that change them, are in the README's [AI models](README.md#ai-models) table.

### Retry & back-off

- `_with_backoff` retries a rate limit or a transient server error (500, 503, 504) with exponential back-off, up to `MAX_RETRIES` (5). A transient error stops being retried once the call has spent `TRANSIENT_RETRY_BUDGET_SECS` (180 s). When the retries run out the error is raised, and the chunk's error boundary (§3) catches it.
- A used-up daily quota is not retried: it raises `DailyQuotaExhaustedError`, or waits where a `QuotaWait` is installed.
- A reply that cannot be parsed is asked again up to `MAX_PARSE_RETRIES` (2) times by the extraction calls. Every try but the last is limited to `EXTRACTION_MAX_OUTPUT_TOKENS` (16,384), so a reply that repeats itself is cut off early and a chunk that needs a longer one gets one try at it.
- `_finalize_config` refuses `temperature`, `top_p`, `top_k` and `thinking_budget`, which Google has deprecated.
- Every attempt takes a slot from `GlobalRateLimiter`, which the whole process shares.

## 6. Embedding Strategy

One function makes every embedding: `get_embeddings()` in `recipeparser/gemini.py`, with `GEMINI_EMBEDDING_MODEL` (`gemini-embedding-001`) at 1536 dimensions. The dimension must match the `vector(1536)` column in Cayenne's database, so changing it means a migration and re-embedding every recipe.

`build_embedding_text()` (`core/stages/embed.py`) writes the text that is embedded, one line per part and empty parts left out:

1. the title;
2. the category names;
3. the ingredient lines;
4. the first 400 characters of the directions, with each Fat Token replaced by its words.

At import the categories are not known yet, because TAG runs after EMBED. That vector is interim: the database queues the recipe, and the embed worker (`adapters/embed_worker.py`) writes the full one.

## 7. Input Readers

A reader turns one source into a list of `Chunk`s. Readers live in `io/readers/`, and the adapter chooses and calls them.

### The contract

```python
# io/readers/__init__.py
class RecipeReader(ABC):
    @abstractmethod
    def read(self, source: str) -> List[Chunk]: ...
```

`Chunk` (`core/models.py`) carries the text and its `InputType`, with whatever the source states for itself: its citation, its language, its photographs, its own times, notes, rating and video (`SourceMeta`), or, for a Cayenne archive, the finished recipe. What the source states beats what the model reads.

### Reader Implementations

| Reader | Class | Input | Notes |
|--------|-------|-------|-------|
| `epub.py` | `EpubReader` | File path | Extracts text + images from EPUB spine; a chapter over `MAX_CHUNK_CHARS` is read in overlapping parts (`parts.py`, below) |
| `pdf.py` | `PdfReader` | File path | Extracts text + embedded images from PDF; leaves out running headers and page numbers (`running_heads.py`) and joins the pages into one chunk; a longer document is read in overlapping parts (`parts.py`, below) |
| `url.py` | `UrlReader` | URL string | Fetches via `https://r.jina.ai/{url}`; when Jina fails, fetches the page directly, asking for it in the job owner's base language (`profiles.base_language`), and reads its schema.org Recipe JSON-LD, else its article text. A TikTok post is only read directly, for its own caption (`tiktok.py`). Instagram's login page is not read as a post: it is asked for once more past Jina's stored copy, and if it comes back the import fails with a message asking the cook to paste the caption. The page's pictures, video and stated details are fetched beside it (`adapters/page_fetch.py`), and a social post's link to its recipe is followed after it (`adapters/post_follow.py`, §10) |
| `image.py` | `ImageReader` | File path | A JPEG or PNG photograph of a recipe, transcribed by vision OCR |
| `paprika.py` | `PaprikaReader` | File path | Handles both Paprika and Cayenne `.paprikarecipes` formats |
| `mela.py` | `MelaReader` | File path | Reads a Mela `.melarecipes` library (ZIP) or one `.melarecipe` (JSON); the API routes both by extension; the library is exempt from the upload ceiling, the single recipe keeps it |
| `recipe_keeper.py` | `RecipeKeeperReader` | File path | Reads a Recipe Keeper export (.zip holding recipes.html and images/) one recipe at a time; collections become list_paths, made and linked as lists when each recipe is written (`JobSink`); exempt from the upload ceiling |
| `json_ld.py` | `JsonLdReader` | File path | Reads a schema.org Recipe JSON-LD file (`.json`, `.jsonld`: one object, an array or a `@graph`) into one chunk per Recipe node, through the page reader's own JSON-LD walk and text layout (`url.json_ld_recipes`, `recipe_json_ld_to_text`); a Recipe's named video is kept as a link; pictures named by address are not fetched; keeps the upload ceiling |
| `copy_me_that.py` | `CopyMeThatReader` | File path | Reads a Copy Me That export (.zip holding recipes.html and images/) one recipe at a time through the full pipeline; categories become list_paths, made and linked as lists when each recipe is written (`JobSink`); starred, rating, photo, notes and description are kept; exempt from the upload ceiling |
| `crouton.py` | `CroutonReader` | File path | Reads a Crouton export (.zip holding one `.crumb` JSON file per recipe, at any depth) or one shared `.crumb`; the API routes the `.crumb` by extension and the `.zip` by its members; each recipe goes through the full pipeline with its picture, servings, times, nutrition, notes and web link kept; the zip is exempt from the upload ceiling, the single recipe keeps it |
| `plan_to_eat.py` | `PlanToEatReader` | File path | Reads a Plan to Eat export (`.csv`), one chunk per row, through the full pipeline |
| `_pictures.py` | (helpers) | base64 picture | `decode_picture`, which Mela and Crouton share: one picture decoded under a per-entry budget |
| `_html_library.py` | (helpers) | zip file | The zip-of-HTML helpers Recipe Keeper and Copy Me That share: the export root, the head both format markers read, the capped reader, photo reads and the block walk; each reader passes its own bounds |

### Overlapping parts

A text too long for one call is cut by length, and no rule tries to find where a recipe starts: books are laid out in too many ways. Instead each part also holds `CHUNK_MARGIN_CHARS` (7,500) of the text on either side of it, and owns a stretch of its text (`Chunk.own`); the stretches meet and cover the whole. After EXTRACT, `chunk_recipes` keeps the recipes whose first ingredient stands in that stretch, where the recipe's own lines stand closest together (`core/placing.py`): a place that two parts holding a recipe whole both find, so a recipe near a cut, whole in one part and perhaps torn in the next, is taken once and whole. Parts need nothing from each other and run in parallel as any chunks do. A recipe that cannot be placed is kept. A recipe over about 6,000 characters can still be cut.

### Paprika Reader — Format Detection

The `PaprikaReader` decides by each entry in the ZIP archive: one with a `_cayenne_meta` key is a Cayenne entry, and any other is a plain Paprika entry.

- **Cayenne format**: `_cayenne_meta` key present → read as a finished `CayenneRecipe` in a `PAPRIKA_CAYENNE` chunk, which skips EXTRACT, REFINE and TAG (§3). A restore keeps the cook's title, time spans, servings (for an archive that predates `servings_source`, `core/servings.py` derives it without the model: a stated or counted yield keeps the exported base with no source, otherwise the tin table gives `tin`, otherwise the base as exported), favourite, measuring system, stale flag and removed tins as exported (`_cayenne_meta` v2), brings back its video link and title (held in `assemble()` to the same checks as an import's; an archive without the keys, or with no address, restores with none), links the recipe to the Role rows its `roles` names (by key, in `adapters/job_sink.py` right after the recipe row is written; an archive without `roles` restores untagged, a value that is not a list counts as none stated and an unknown word is dropped, and a role whose row the account lacks is counted as a refused link), creates any category path the new account lacks (`io/category_sources/restore_paths.py`, depth capped at 4) and copies the recipe's picture into the new account's bucket (`io/writers/picture_copy.py`; a download that fails or comes back empty raises `ImageStoreError`, and the recipe is kept without the picture and the loss reported on the job through `on_picture_lost`). The reader reads each line's second measure by its words, as an import does, on a line that holds no measure fact (every new key absent or null), ignoring an old file's pair (the writer's and the AI's alike), settles a line that holds any fact against the second measure it held (`settle_against_held`: a held each or total is kept only beside the same figure), logging a count of lines whose second measure changed, and drops a fact its line cannot hold (`core/measure_facts.py`, `read_archive_line` and `drop_bad_facts`); a restored recipe with a line still due is inserted with `facts_due` true, for the facts worker (§13). The restore itself makes no AI call and leaves `ai_processed` false. An entry whose `_cayenne_meta` cannot be read is skipped with a reported line and is never sent to the AI path. **Citation.** The four citation facts are restored as exported; an archive that predates them (no `source_kind`) has its `source` and link read by the readers' rule (`core.citation.source_citation`), and its link is cleaned as every import's is (`clean_source_url`, in `assemble()`). **Language and original (foreign-language D12).** A master's `language` in the archive is kept when it is `und` or one `core.language.is_readable_language` accepts, and with it the archive's own `source_region` and `source_region_from` (`restored_region`: a region that is not an ISO country is dropped, and so is an origin without a region; a region with no origin, the cook's own, comes back with none); an archive with no such language is detected as before. An `original`, the recipe's `recipe_originals` row as the device held it, is read into `models.RecipeOriginal`, held to the table's checks; one that does not fit is dropped with a warning naming the field and the kind of fault, never a value, and the recipe is restored without it. With one, the ten source-text columns are written exactly as archived, empty ones included (no trimming, no steps filled from the derived data), because its `delivered_hash` was taken over them, and the writer sends it as `write_recipe`'s `p_archive` (only its language, kind, twelve text columns, `delivered_hash`, `delivery` and `delivery_error`; `storable_text` applies to it as to the row). Without one the key is left out.
- **Paprika format**: No `_cayenne_meta` → its title, ingredients and directions become plain text in a `PAPRIKA_LEGACY` chunk, which takes the full pipeline.

Pasted text has no reader: `adapters/ingest_jobs.py` puts it in a chunk itself.

### Reader Selection (Adapter Logic)

`io/formats.py` is the one registry of what an import accepts. Each `ImportKind` names its
extensions, content types, stored reader tag, reader maker, whether it is a library (exempt from
`MAX_UPLOAD_BYTES`) and whether the AI check waits until after the read; each `Refusal` holds the
sentence for a type that is not read. Three functions decide:

- `formats.recognise(filename, content_type)` returns the `ImportKind` for an upload. A recognised
  extension decides on its own, whatever the content type says; the content type is consulted only
  when there is no extension. A `.zip` returns `LOOK_INSIDE`, because only its contents say what it
  is. Anything else raises `UnsupportedUploadError`, whose message is the 422 `detail`.
- `formats.identify_zip(path)` looks inside a saved `.zip` and returns the kind whose marker it
  holds (a Recipe Keeper, Copy Me That or Crouton export), or raises `UnsupportedUploadError`.
- `formats.reader_for(tag, client)` builds the reader for a stored tag when the job runs
  (`adapters/ingest_jobs.py`, `_read_file`); a tag no kind names raises `UnknownReaderError`
  rather than falling through to a default reader.

`POST /jobs/file` (`adapters/ingest_api.py`) calls `recognise` and `identify_zip`; the AI-check
deferral (`adapters/api.py`) calls `formats.gate_after_read`; the picture endpoint reads its HEIC
sentence from `formats.refusal("heic")`. The CLI and GUI take the desktop kinds from `formats.kinds_for("desktop")`.

## 8. Category Sources

The adapter gives the pipeline a `CategorySource` (the port in `core/ports.py`), and the pipeline loads the taxonomy from it once per run. A taxonomy is a set of **axes**, each with its list of tags.

| Method | Returns |
|---|---|
| `load_axes(user_id)` | `{axis: [tag, ...]}` |
| `load_parents(user_id)` | `{tag: parent tag}` for a tag nested below another, so a tag is never kept beside its own parent |
| `load_category_ids(user_id)` | `{tag: category UUID}`, for the links the Supabase writer makes |
| `load_component_skip(user_id)` | The axes a component recipe is never filed under |
| `load_role_ids(user_id)` | `{role.dish: UUID, role.component: UUID}`; empty where a source has no keyed rows, and then nothing is judged |

### Source Implementations

| Source | Class | Used by | Notes |
|--------|-------|---------|-------|
| `yaml_source.py` | `YamlCategorySource` | CLI, GUI | Reads `categories.yaml`. A `categories:` tree becomes one axis; an `axes:` file names its own |
| `paprika_db.py` | `PaprikaCategorySource` | none today | Reads a Paprika SQLite file. `--sync-categories` and the GUI's sync read the live database through `recipeparser/paprika_db.py` instead |
| `supabase_source.py` | `SupabaseCategorySource` | API | Reads the `categories` table for the user |

An empty taxonomy means no tagging: recipes are left without categories, with no "Uncategorized" fallback. A source that cannot load raises `CategoryLoadError`, never an empty result. TAG keeps at most two tags per axis, and only names the taxonomy holds.

### What the pinned model can and cannot judge

`gemini.TAGGING_RULES` — in `build_categorize_batch_prompt` (#88), which every path that tags now uses; until 9.8.0 the refine prompt carried it too — asks for a tag that is true of the dish as a whole. Measured on 2026-10-03 through the real refine path, over 14 recipes whose right answer is uncontroversial with five runs each (the numbers are in Cayenne's Fix Roadmap, F-205), the pinned `gemini-3.1-flash-lite` obeys those rules **only where an axis has a legitimate answer**. The fault is one move: it reaches for the nearest thing the recipe mentions when an axis would otherwise be empty. Chicken schnitzel and beef meatballs never take Egg, because Protein is already answered; gnocchi and a Victoria sponge always do.

9.6.4 names that move as the mistake and says an empty axis is one of the commonest right answers, which took the set from 133/160 assertions to 147/160. What that leaves:

- Reliable (100% across runs): a technique over a preliminary step — searing before a braise, boiling before a bake — and every positive control, including a dish that really is about eggs.
- Fixed by 9.6.4: pancakes no longer take Egg, French onion soup no longer takes Beef from its stock, and a chicken-stock risotto is no longer called Vegetarian.
- Still wrong, and not fixable by wording at this tier: eggs worked into a dough or a batter make gnocchi and the sponge Egg recipes, in every run.
- Unstable: the minestrone stopped taking Chicken for good, but claims Vegetarian in its place in three runs of five.

**How many axes one request offers is the variable, not where the request lives.** `scripts/retag_axis.py` offers **one axis per call** over batches of `TAG_BATCH_SIZE` recipes (five; ten when this was measured); `refine_recipe_for_cayenne` offers every axis at once for a single recipe. Same model, same rules block: measured on 2026-10-03 the one-axis shape scored **105/105** on the sample taxonomy, returning an empty Protein axis for gnocchi and a Victoria sponge — the two cases the import path gets wrong in every single run. Offering the same six axes in one batch call reproduced the import path's failures exactly. So since 9.8.0 the import asks per axis too (Cayenne F-246): REFINE no longer tags, and the pipeline's TAG stage runs `categorize_batch` over every five finished recipes, one axis per call, at the model's default sampling (see below). Since 9.76.3 the recategorise job asks one group at a time too. Five and not the retag's ten: measured on 2026-10-05 over a rebuilt fourteen-recipe sample, three runs each, one recipe per call scored 99/99, five per call 99/99, and ten 95/99, two stock-based soups batched beside vegetarian dishes taking `Vegetarian` in two runs of three. The retag now batches by five too. A batch's tags are written as links to rows already in the table (`write_recipe_categories`), and an axis whose call fails twice leaves only that axis empty and is counted with the job's refused links. A Cayenne restore is never tagged; it carries its own. An axis that mixes a property of the dish with a property of its ingredients is overtagged whatever the prompt says, and the fix for that shape is the caller's taxonomy: moving `Vegetarian` off the owner's Protein axis took it from 61.6% of the library to 43.4%, and `Egg` on that axis had to be fixed by a no-model pass instead.

The same prompts score 96/96 on `gemini-3.8-flash` and 89/96 on `gemini-3.5-flash`, so the residue is a capability limit rather than a prompt defect; five other wordings were tried and each cost a case that had been passing — including a generic "the dish's own name is the best evidence of what it is" rule, which regressed two cases on the import path and changed nothing on the retag path. The owner ruled on 2026-10-03 to stay on flash-lite, because `GEMINI_MODEL` drives every call in this service and not only tagging. Three things follow for this codebase. The two egg cases in `tests/goldens/test_tagging_golden.py` were strict xfails naming the model, split from the positive halves that still hold; since 9.8.0 the set runs through the TAG stage, which is what they are judged against. `scripts/retag_axis.py` must not be run as a blind per-axis replace on an affected axis, since it would drop a cook's own links and write the same overtags back. And `gemini-3.5-flash-lite` is not an upgrade path: it returned no usable refinement in 42 of 42 runs. Every figure in this section was measured between 2026-10-03 and 2026-10-05, when the refine call asked for temperature 0.1 and the TAG stage for 0.0. Since #100 (2026-10-06) no call sends a sampling parameter: Google has deprecated `temperature`, `top_p`, `top_k` and `thinking_budget` (Gemini 4 and 3.6+ ignore them; for earlier Gemini 3 models, the pinned `gemini-3.1-flash-lite` among them, Google says to leave them at their defaults), so every call runs at the model's default sampling and none is deterministic. Until 9.46.0 the strip was silent and four callers still asked for 0; `_finalize_config` now refuses a config that sets one (`UnsupportedGenerationParameterError`). So the figures describe the old sampling, and a re-measurement must take several runs per case: a single observation of a tagging case is not a measurement.

## 9. Output Writers

Writers take the pipeline's finished recipes (`List[IngestResponse]` from `RecipePipeline.run()`) and write a file to disk. The adapter invokes them after the pipeline completes.

### RecipeWriter ABC

```python
# io/writers/__init__.py
class RecipeWriter(ABC):
    @abstractmethod
    def write(self, recipes: List[IngestResponse], **kwargs: object) -> None:
        ...
```

All configuration, including the output file path, goes to the concrete writer's `__init__`. `write()` returns nothing and raises `RuntimeError` if the archive cannot be written.

Both file writers produce the same container: a ZIP of `<title>.paprikarecipe` entries, each one gzip-compressed Paprika 3 JSON. In both, Fat Tokens are stripped to their fallback text in the plain `ingredients` and `directions` fields, so stock Paprika 3 can open the archive.

### Paprika Writer (`paprika_zip.py`)

`PaprikaWriter` writes a plain Paprika 3 archive. It embeds **no** `_cayenne_meta`, so importing its output into Cayenne goes through the full AI pipeline again. When a recipe has a recovered photo, the entry embeds its bytes as base64 (`photo`, `photo_data`). `image_url` is written when the recipe has one.

### Cayenne Writer (`cayenne_zip.py`)

`CayenneZipWriter` writes the same kind of `.paprikarecipes` archive (there is no separate `.cayennerecipes` format). It adds a `_cayenne_meta` key to every entry, holding the full `CayenneRecipe` but its free-text `source`, which is read from an old archive and never written (Fat Tokens preserved, the master's language and region among it, and the four citation facts; Paprika's own `source` field is the citation's one line, as `PaprikaWriter` writes it) plus the 1536-dim embedding; a recipe's `original` only when it has one (a restore's), and no `original` key at all otherwise. `PaprikaReader` sees that key and restores the recipe without any Gemini call (Flow B; see the restore notes under Format detection); the facts worker may ask about its lines later (§13). It writes `image_url` but embeds no photo bytes.

No adapter uses `CayenneZipWriter` today. Only the tests (`tests/unit/writers/test_writers.py`, `tests/goldens/`) call it.

### Writer Selection (CLI/GUI)

There is no format choice. The CLI (`__main__.py`) and the Windows GUI (`adapters/gui.py`) both call `run_cli_pipeline` in `adapters/cli.py`, which always uses `PaprikaWriter` and writes `<book stem>.paprikarecipes` into the output folder. The CLI has no `--format` flag, and the GUI asks only for an output folder, with no format radio button.

## 10. Adapter Contracts

| Concern | CLI | GUI | API |
|---------|-----|-----|-----|
| Choose and call the reader | ✅ `formats.kinds_for("desktop")` | ✅ (through `run_cli_pipeline`) | ✅ `formats.recognise` and `identify_zip` |
| Category source | YAML | YAML | Supabase |
| Follow the run | Prints progress | Log panel, Pause and Cancel | Writes the job row (§12) |
| Call `RecipePipeline.run()` | ✅ | ✅ (through `run_cli_pipeline`) | ✅ on a thread, from the dispatcher |
| Keep a recipe's picture | Bytes embedded in the archive | The same | Uploaded to Supabase Storage (§11) |
| Write the recipes | `PaprikaWriter`, once at the end | The same | `write_recipe_to_supabase`, one recipe at a time |
| When a run stops early | Saves `<book>-partial.paprikarecipes` | The same | Keeps the recipes already written |

### API Adapter: how an import runs

```
POST /jobs  →  INSERT ingestion_jobs (kind=ingest, status=pending, params)
            →  202 { job_id }

IngestJobs.serve (the dispatcher, started by the lifespan)
   1. finds a pending ingest and takes heavy_slot, so one heavy Gemini job runs at a time
   2. claims the row (pending → running, compare-and-swap)
   3. reads the source into chunks and writes total_chunks
   4. runs RecipePipeline; JobSink writes each recipe as it finishes, then its tags
   5. writes the row's end: done, error or cancelled, with its counts
   6. with VARIATION_FINDER_ENABLED, asks which of the imported recipes are variations, and then, with
      PLACE_REFERENCES_ENABLED, which of their lines name another recipe by its place (§17)

GET /jobs/{job_id}  →  { job_id, status }
```

**A social post that links to its recipe.** In step 3 the read of an Instagram, Facebook, YouTube, Pinterest or TikTok address goes through `adapters/post_follow.py`, before any picture is stored:

1. It finds the links in the author's own text (`core/post_links.py`). With none, the post goes on as any page does.
2. It extracts the post. A complete recipe goes on, and no link is followed. A pin's text is extracted only if its link gives nothing.
3. It follows up to ten links to the addresses they end at, and chooses one or none.
4. It reads and extracts the chosen page. A recipe is taken only when it is complete and every telling word of its name is in the post (`core/post_recipe.py`).

The linked page then goes on in the post's place, with the recipe it gave (`Chunk.carried`): the source, the citation, the picture and the stated details are that page's. Only a YouTube post's own video is kept, whatever video the page plays. When the link gives nothing, the post's own recipe goes on. When the post has none either, the job ends with a `PostLinkError`, whose sentence names the link and says why: the page could not be read, the AI failed on it, it holds no recipe of the dish, or it is a Patreon post for members only. Patreon's own sign-in hop, which a creator's domain sends a new visitor through, is passed (`settled`). Every other address is read as before, with no further fetch or model call. The rules are in `docs/superpowers/specs/2026-12-29-social-post-links-design.md`.

GET reads the caller's `ingestion_jobs` row; a missing row is 404; a paused controller in this process overlays `paused`, `pausing`, or `cancelling`.

## 11. Image Storage

All recipe images are stored in Supabase Storage. This is the single source of truth regardless of ingestion path.

### Bucket Layout

```
Bucket: recipe-images  (public)
Key:    {recipe_id}.{jpg|png|webp|gif}
```

`SupabaseImageStore.put` brings a picture to Cayenne's stored size first (`picture_scale.py`), uploads it with the service-role key, and returns its public URL. Anyone who has that URL can open the picture. Replacing a picture with one of another type writes a second object, so `remove` deletes the others.

### Upload (Adapter Responsibility)

Only the API uploads. It passes a `SupabaseImageStore` to the pipeline (`io/writers/image_store.py`), which stores the picture and puts the resulting URL in the recipe's `image_url`. The CLI and GUI pass no image store, so nothing is uploaded and `PaprikaWriter` embeds the recovered photo's bytes in the archive instead.

### Output Format Behavior

| Format | Image in output | Image in Supabase |
|--------|----------------|-------------------|
| `.paprikarecipes` from `PaprikaWriter` (CLI/GUI) | Recovered photo's bytes embedded (`photo_data`) | ❌ Not uploaded |
| `.paprikarecipes` from `CayenneZipWriter` (tests only) | `image_url` string only, also in `_cayenne_meta` | — (no adapter calls it) |
| API → Supabase INSERT | `image_url` in `recipes` row | ✅ Uploaded |

The bucket and its policies are defined in Cayenne's migrations.

## 12. Ingestion Job Status (Supabase + PowerSync)

Every queued job is a row in Cayenne's `ingestion_jobs` table: an import (`kind = 'ingest'`), a bulk recategorise (`recategorize`) or a share being copied (`share_accept`). PowerSync brings the row to the app, so the cook sees progress without polling. The table, its checks and its row-level security are defined in Cayenne's `supabase/migrations/`; this section says what RecipeParser writes.

### Status and stage

| Column | Values | Says |
|---|---|---|
| `status` | `pending`, `running`, then `done`, `error` or `cancelled` | How the job stands, or how it ended |
| `stage` | `IDLE`, a pipeline stage (§4), then `DONE` or `ERROR` | How far it got. A cancelled run ends at `DONE`: only `status` says it was cancelled |

### What an import writes

| When | Written by | Columns |
|---|---|---|
| Submitted | `JobRecords.create` | The row: `pending`, `IDLE`, zero counts, `params`, `source_hint` |
| Claimed | `job_claim.claim_pending` | `status = running` |
| Source read | `update_total_chunks` | `total_chunks`, and `source_hint` once the source is known |
| Each stage | `stage_callback` | `stage`. A failed write is raised and stops the run |
| Each whole percent | `progress_writer` | `progress_pct`. A failed write is only logged |
| Waiting for the daily quota | `write_quota_wait` | `error_message` and `error_reason` (`quota_wait`), cleared when calls go through again |
| Ended | `JobRecords.finalize`, with `JobSink.finalize_payload` | `status`, `stage`, `recipe_count`, `skipped_count`, `skipped`, `pictures_lost`, `error_message`, `error_reason` |

A site that refuses automated readers ends the job with `error_reason` `{"code": "site_blocked", "host": ...}`, so the app can name the site. Its host goes in the refusal record (`adapters/refusing_hosts.py`), and so does that of a linked site that refuses, which does not end the job by itself. A web address that gives a recipe clears its own host and that of the recipe's source, which differ when a post's link was followed (§10).

A post that gave no recipe, and whose link gave none either, ends as an `error` with the link's sentence as the whole `error_message` and no `error_reason`.

### Cancel, and a process that dies

- `POST /jobs/{id}/cancel` writes `cancelled` to the row at once. The running job stops at its next checkpoint and adds its counts; the recipes it wrote stay. A stage or progress write never turns the row back.
- `adapters/ingest_liveness.py` keeps a live job's row fresh, and ends as an error one whose process has died. An ingest is never resumed: it has no cursor.

## 13. Recipe Edits and Regeneration

Spec: `docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md`.

The client edits **raw** columns only (`title`, `ingredient_lines`, `direction_steps`, metadata) and bumps `body_rev` on free-text changes. The server is the sole writer of **derived** columns (`structured_ingredients`, `tokenized_directions`, `embedding`, `derived_rev`). A recipe is stale when `derived_rev < body_rev`; stale rows are the queue.

| Module | Role |
|--------|------|
| `core/durations.py` | Deterministic prep/cook/servings parser. Shares `tests/fixtures/duration_cases.json` with the Cayenne TypeScript parser. |
| `core/servings.py` | Pure: classifies a yield as stated, counted, the bake itself or none, and composes that with the tin table and the model's estimate into `base_servings` and `servings_source` (stated, counted, tin, estimated). A yield in a container or volume (`CONTAINER_NOUNS`: jars, bottles, pots, tubs, cups, pints, quarts, gallons, litres, ml, fl oz) keeps its own count and unit and is `counted`, never sent to the tins or the model (D52, 9.17.1). A yield given as a weight (`WEIGHT_NOUNS`) is never a servings figure: the other figure beside it is read ("4 ounces mix, or 1 cocktail" is 1), else it goes to the tins and the model (9.76.2). Shares `tests/fixtures/servings_source_cases.json` with the Cayenne TypeScript twin. |
| `core/tin_servings.py` | The tin table (`HINT_TINS`, equal to `tests/fixtures/hint_tins.json`): serving footprints per tin, first matching rule wins; `estimate_from_tins`. |
| `core/regen.py` | Pure: REFINE input from a row, write-back payload, raw lines from derived data. |
| `adapters/regen_worker.py` | `RegenWorker.run_once()`: `claim_stale_recipes` RPC → the claim's `language` and `region` as one `Convention`, which REFINE and the carried facts read figures under (a claim with no language is a failure, before any call) → REFINE → EMBED → `update … where id = ? and body_rev = ?`. Failures via `regen_failed` RPC. `run_workers()` is the shared poll loop. |
| `adapters/recat_worker.py` | `RecatWorker.run_once()`: one pending `ingestion_jobs` row with `kind = 'recategorize'` → batches of `TAG_BATCH_SIZE` (five) recipes → one `categorize_batch` request per axis (with `build_categorize_batch_prompt()`), as the import's TAG stage asks (Meal and Course are not asked for a recipe tagged Component and not Dish, by the owner's Role links, read with each batch; a failed read is retried and recorded as a failed request is), the row's `updated_at` touched after each → additive junction upserts. |
| `core/stored_facts.py` | `ask_lines`: the one call that asks the AI's measure facts. REFINE's frame, with the measure rules REFINE's own ask leaves out, asked of stored lines, at most twenty to a call, each answer matched to its line by the line's text. The facts worker and `scripts/measure_benchmark.py` share it. |
| `adapters/facts_worker.py` | `FactsWorker.run_once()`: `claim_due_facts` RPC, whose `language` and `region` the lines are read under → `ask_lines` for the lines with an amount and no answer (never a blank line, nor one over 2,000 characters) → an update of their null fields alone, guarded by `body_rev`, `derived_rev`, `facts_due` and the claim. It adds no second measure, which code settled before the line was stored; an answer fills `also_each` only beside a stored `also_amount` and `also_unit` that have none. A batch's answers are written before the next batch is asked; a batch with none is not written on its own. A line is left out of a reply that reads when no row repeats its text, so also when the reply has no rows. One that a batch's ask and its one re-ask both leave out is given up: settled with no AI facts, its `measure_food` stored empty, which a reader takes as none and is never due, as when an answer names no food. A call that fails, or a reply that cannot be read, settles nothing: the row is held for a day (the quota and a cancel release it), through the `facts_failed` RPC where the call raised. So the lines the model skips cost a recipe at most two calls for each batch of up to twenty due lines, once (45 lines are at most 6 calls), and a batch whose call fails or whose reply cannot be read costs at most two calls a day while that lasts. A paused owner's row is passed over; the per-user import cap counts recipes imported, so it bounds an import's calls and covers no restore and no regeneration (`adapters/ai_gate.py`). Its calls are recorded under the action `facts`. Every recipe with a line due is queued by what writes its lines: `_recipe_row` for a new import and a restore alike, `build_update` for a regeneration, whose lines have no AI facts (it also clears `facts_claimed_at`, which voids a claim on the old lines), and `copy_shared_item`, which carries `facts_due` to a shared copy, asked, and paid for, under the recipient. One recipe is claimed at each poll, so about ten seconds each: a long import waits, with regenerations and embeddings in the same rounds. |
| `adapters/delivery_worker.py` | Runs only with `DELIVERY_WORKER_ENABLED=1` beside `REGEN_WORKER_ENABLED=1`. `DeliveryWorker.run_once()`: `claim_deliveries` RPC, up to five pending `recipe_originals` rows, two at a time → for each, before anything is paid for: a changed master is reported (`deliver_recipe` with no text), a language outside `TRANSLATABLE`, an original the numbers check cannot read or doubts (`read_side`) or an owner with no slot left stops the delivery (`delivery_failed`; a `delivery_free` row is not asked), a paused owner's row waits out its lease (`delivery_release`), and a claim too old for one more call (its age, `HTTP_TIMEOUT_SECS` and a minute's margin past the lease) is left to it → `translate_recipe`, recorded under the action `translate` → `numbers_refused`, the original read under its language and region, the translation under the target language alone → `deliver_recipe`, which spends the slot only on a text that lands. A service that still will not answer when the back-off gives up (`ModelUnavailableError`: a 5xx, a rate limit that is not the daily quota) counts none, and its lease is left to lapse. A timeout, another 4xx, a malformed reply, a refused translation and an error from `deliver_recipe` each count a try, and the third stops the delivery; an error of any other kind counts one too, then propagates. The quota and a cancel release the claim, count none and end the poll. A database that cannot be reached is an outage: it propagates, and the lease brings the row back. One row's error never stops the batch's others. With `PLACE_REFERENCES_ENABLED`, the recipes whose text landed are then asked about (§17), which changes nothing about any delivery. Its logs hold no recipe text: an error is its type, its causes' types, their SQLSTATEs and where it was raised (`adapters/error_log.py`), as in `run_workers`' own log. |
| `adapters/region_worker.py` | Built only with `REGION_STEP=shadow` beside `REGEN_WORKER_ENABLED=1`. `RegionWorker.run_once()`: nothing while the owner's AI pause is on → `region_step_candidates` RPC, recipes of the last 7 days whose lines are settled in their cook's language and that have no run → for the first it can lease, an insert into `region_step_runs` with outcome `started` (the run row is the lease; a row already there passes to the next candidate, an insert that raises ends the poll with no call) → `adjust_for_region` (`core/region/step.py`) under the cook's usage context, action `region`, spending none of the cook's allowance → an update of that row with what the step would change. It never writes a recipe. One recipe, so at most one Decisions call, at each poll. Outcomes: `ran`; `no_country` where the cook has picked none, with no call; `quota` where the Decisions API answered 429; `failed` with the error's name. None is retried, and a row whose update fails stays `started`. Its logs hold a recipe's id and an error's name, never its message. |
| `adapters/translate_api.py` | `build_router(verify, gate, service_client)`: `POST /recipes/{id}/translate`, the cook's Translate again. `AiGate.check(sub, limit="translate")` first (503 paused; 429 with `Retry-After` past 10 an hour or 30 a day), then one call of `translate_again(p_caller, p_id)`, the caller taken from the token. It answers `queued`, `changed`, `no_allowance` or `refused`; `not_found` is a 404 and any other answer, or a database error, a 503. `TranslationCount` is the answer of the two counts a copy asks first, `POST /shares/{id}/translation-count` (`share_translation_count`) and `GET /household/recipes/{id}/translation-count` (`household_translation_count`): `needs_translation` (at most: the database counts a recipe in a language outside the translatable list too), `slots`, and `slots_left` as the database gives it (null for an exempt account, 0 for one with no allowance row). None of the three logs a database error's message, only its type and SQLSTATE. |

Workers start from the FastAPI lifespan when `REGEN_WORKER_ENABLED=1` and the service-role Supabase client is configured; the delivery worker only when `DELIVERY_WORKER_ENABLED=1` as well, and the region worker only when `REGION_STEP=shadow` (each off by default, and the start-up log says which). A `REGION_STEP` other than `off` or `shadow` stops start-up, with the workers on or off. Poll every 10 s; regen and delivery concurrency 2.

> **⚠️ Migration 013 is a deploy blocker, not a worker prerequisite.** `write_recipe_to_supabase` writes `ingredient_lines`, `direction_steps`, `body_rev`, `derived_rev`, `amount_overrides`, `servings_source` and the nine duration/servings columns on **every** INSERT, unconditionally and behind no feature flag (`io/writers/supabase.py`). Against a pre-013 schema PostgREST rejects the row with `PGRST204` and ingest raises `RuntimeError` — **every ingest fails, for every user, on every path**, whether or not `REGEN_WORKER_ENABLED` is set. Apply Cayenne migration 013 (`recipe_edit_columns`) before deploying this version. `servings_source` is the same kind of blocker: apply the scale-sheet PR A migration (`20261017090000_servings_source.sql`, Cayenne #328) first, or every ingest fails the same way. So is `facts_due`, with `facts_claimed_at` on every regeneration (`20261201010000_measure_facts_queue.sql`). So is `20261221120000_recipe_originals.sql`: every import writes its recipe and original through `write_recipe` (without that function every import fails at the write), every import reads its owner's `profiles.base_language`, the AI gate reads `ai_allowance`'s computed `allowance_left` (without it all AI work is refused as paused), and both claims must return `language` and `region`. Migration 014 (`regen_rpcs`) is required in addition before setting `REGEN_WORKER_ENABLED=1`, because `claim_stale_recipes` and `regen_failed` do not exist without it; their required semantics are recorded in `docs/sql/regen-rpcs.md`. The facts worker's `claim_due_facts` and `facts_failed` come with `20261201010000_measure_facts_queue.sql`. The delivery worker's `claim_deliveries`, `delivery_release`, `delivery_failed` and `deliver_recipe`, and the usage log's `translate` action, come with `20261221120000_recipe_originals.sql`. The region worker's `region_step_candidates`, `region_step_runs` and the usage log's `region` action come with `20261224120000_region_step_runs.sql`; apply it before setting `REGION_STEP=shadow`.

> **⚠️ Cayenne's `20261221200000_recipe_originals_complete.sql` is a deploy blocker too.** It brings `recipe_duplicate_of`, `share_translation_count`, `household_translation_count` and the `write_recipe` that takes `p_archive` and sets the original's `delivery_free` false itself (the version before it reads `delivery_free` from the archive, which RecipeParser never sends). It must be live before this version deploys. Without it every share item fails (the share worker asks `recipe_duplicate_of` before storing a picture), both translation-count endpoints answer 503, and a restore that carries an original fails on the original's `delivery_free` NOT NULL.

> **⚠️ Cayenne's `20261230120000_recipe_video.sql` is a deploy blocker too.** It adds `recipes.video_url` and `recipes.video_title`, which every INSERT writes, and `write_recipe` refuses a row naming a column it lacks. It must be live before this version deploys: without it every import and restore fails.

REFINE's `base_servings` is the model's estimate and is used only when the yield text and the tins give nothing; at ingest `servings_source` records how the base was reached. Both are discarded on regen, being user-owned after ingest, and REFINE returns no tags since 9.8.0, so a regen leaves a recipe's categories as they are. `amount_overrides` is emptied on every successful regen because the new structured entries reflect the rewritten lines.

Since 9.53.0 a line holds its measure facts. REFINE's prompt and schema did not change for them: asked in REFINE's own call, the rules cost REFINE its detected system (Cayenne's measure facts design, *Why REFINE does not ask*). `refine()` works out `also_*` from a line's words and stores no AI fact, even one the reply carries; the facts worker asks for those once the recipe is stored. `core/measure_facts.py` checks every answer against its own line before it is stored. The rules are in `config/architecture/ARCHITECTURE.md`, *Measure facts*.

## 14. Recipe Sharing

Spec: Cayenne's `docs/superpowers/specs/2026-09-30-recipe-sharing-design.md`. Plans: Cayenne's `docs/superpowers/plans/2026-09-30-recipe-sharing-database.md` (the database) and `…-recipe-sharing-recipeparser.md` (this side).

| Module | Role |
|--------|------|
| `adapters/shares_api.py` | `build_router(verify, service_client, limiter)`: `POST /shares/recipient`, `POST /shares`, `POST /shares/{id}/accept`, `/decline`, `/cancel`, and `POST /shares/{id}/translation-count` (`adapters/translate_api.py`). Each change is one call to a Cayenne `security definer` function executable by `service_role` only (`user_id_for_email`, `create_recipe_share`, `accept_recipe_share`, `close_recipe_share`); supabase-py cannot hold a transaction, so the function is the transaction. A refused transition reads the share once to answer 404 (not a party) or 409 (no longer pending). `RecipientCheckLimiter` holds D6's 20 lookups an hour per sender in memory. |
| `adapters/share_worker.py` | `ShareWorker.run_once()`: claims a `kind = 'share_accept'` job as `RecatWorker` claims a recategorise job (compare-and-swap; a `running` job untouched for `STALE_LEASE_MINUTES` is reclaimed). Then one item per poll: the picture read from the bucket and stored under `uuid5(SHARE_NAMESPACE, item id)`, unless `recipe_duplicate_of` finds the recipe already in the recipient's library (a copy received before, or their own come back unchanged), then `copy_shared_item`, retried once; an item that still fails becomes `failed` and the rest go on, its log naming the error's type and SQLSTATE, never its message. With no item left it calls `finish_recipe_share` and ends the job `done`. A database failure is raised, never turned into an `error` job, because that would leave the share in `accepting` for ever: `run_workers` counts the raised poll as idle and sleeps, the worker keeps the job and carries on at the next poll, and `/health`'s stamp for `ShareWorker` stops advancing while it fails. After a restart the lease brings the job back. |
| `adapters/maintenance_worker.py` | `MaintenanceWorker.run_once()`: the timed sweeps, `expire_recipe_shares` every 15 minutes and `purge_recipe_shares` daily among them. |

The job's `stage` stays `IDLE` until it ends: the stage check has no copying value, and the client follows the share's items, not the job.

---

## 15. AI Search (`POST /search/ask`)

Spec: Cayenne's Library AI search design (§7) and its Stage 3 plan. A cook's deeper search is answered by a Claude agent (`AI_SEARCH_MODEL`, `claude-opus-5-5`) that reads the cook's own library through SQL and two search functions. Nothing is stored server-side: the device holds the conversation (at most 6 turns) and sends every earlier turn back as `history` (0–5 turns, oldest first, each `{question, answer, chosen}`, where `chosen` is the alternative the cook was looking at). The previous release's `previous` (one turn, read as `history` with `chosen` 0; sending both is a 422) and `filters` are accepted transitionally until a later release removes them.

**The gate.** `search_api.build_router` refuses in this order, each an ordinary JSON error: 401 (token), 422 (body), 503 `Searching more deeply isn't available right now.` when either secret is missing (before any slot is spent), then `AiGate.check(sub, limit="search")`: 503 while paused (exempt users excepted), 429 with `Retry-After` past 10 an hour or 30 a day (exempt users uncapped). The slot is spent there, immediately before the agent starts, and stays spent if the cook leaves. The `semantic_search` tool's Gemini call spends no `/embed` slot.

**The connection.** `ai_search/ai_db.py`'s `AiReaderDb` is a psycopg pool on `AI_READER_DATABASE_URL` that logs in as the `ai_reader` role itself (both `current_user` and `session_user` checked). Every statement runs in a `READ ONLY` transaction that first sets the cook's verified JWT claims with `set_config(..., true)`, so row-level security shows that cook's rows only, and is always rolled back. The same `set_config` sets a transaction-local `statement_timeout` of the request's time left, never above the role's 5 s. The statement runs through a server-side cursor (`DECLARE ... CURSOR FOR`, always the extended protocol, so one statement only) and only 201 rows are fetched from it: the 200-row cap bounds this process's memory, not just what the agent sees. `ai_search/sql_gate.py` parses the agent's SQL with pglast before it runs: one `SELECT`, `ai` views and the two `ai` search functions only. `api.py` builds the pool and the Anthropic client once per process on the first request that finds both secrets, never in a test run, and closes the pool in `_lifespan`.

**The loop.** `ai_search/agent.py`'s `run_agent` is a manual loop (not the SDK tool runner): at most 10 tool rounds, a 30 s wall clock, a 40,000-token task budget, effort `medium`, adaptive thinking, server-side refusal fallback, SDK retries off, and a cancel flag checked before every model call and tool run. The four tools (`ai_search/tools.py`: `run_sql`, `semantic_search`, `keyword_search`, `get_recipe`) never raise into the loop except for infrastructure failures (`PoolTimeout`, `NotAiReader`). Every recipe id a tool returns is recorded; `finalize` lets an id into the answer only when a tool returned it in this request (or it was in any turn of the ownership-checked `history`) and `ai.recipes` shows it as the cook's own. The ownership check (`own_recipe_ids`, run as `ai_reader` with the cook's claims) is the binding A2 check, not "a tool returned it": `run_sql` can echo any literal uuid the agent writes (`select '<uuid>'::uuid`), so provenance alone proves nothing. The 30 s also bounds tool work: each tool run gets the seconds left, its statements' timeouts and pool waits are cut to them, the `semantic_search` embedding call gets at most 8 s of them with no retry, and a tool round that ends past the deadline raises `AgentTimeout`. The answer models cap every string and list (text 2,000 characters; note, label and heading 300; 100 ids per list; 10 groups per alternative; 4 alternatives), so an oversize answer in `history` is a 422 rather than a prompt billed on every call; `finalize` cuts the agent's own answer to the same limits. Each model call is recorded in `ai_usage` under action `search`, step `agent`.

**The categories.** Every request carries the cook's category tree, built by `ai_search/ai_db.py`'s `cook_categories` and rendered by `prompt.categories_block` after the measuring line: one quoted, escaped line per top-level category (a name is data, and control characters cannot add a line), cut to the top two levels past a size limit. `semantic_search` and `keyword_search` rows carry each recipe's `categories`; `get_recipe` adds `filed_under` (`axis`, `category`, direct filings only) read from the view `ai.recipe_filed_under` (Cayenne migration `20261118120000_ai_recipe_filed_under.sql`, which must be live before this code is: every `/search/ask` request reads the view before the agent starts, so without it every deeper search fails. If the migration lands after this code is already running, restart the API, because the SQL gate loads its list of views once per process and refuses `run_sql` on `ai.recipe_filed_under` until then). The system prompt tells the agent to look in the cook's categories first, to treat a category as everything below it, and to lead a count with the Library filter's count and reconcile any other recipes after it.

**The stream.** After the gate the response is `application/x-ndjson`: `{"type":"progress","text":…}` lines (`Looking for …`, `Checking …`, `Checking the details`), then exactly one `{"type":"answer","answer":…}` or `{"type":"error","code":"timeout"|"failed","detail":…}`. The agent runs in a worker thread inside `usage.attributed(sub, "search")`; progress crosses to the response through the event loop's thread-safe hand-off. Any failure after the stream began (Anthropic, Gemini, Postgres, the pool) is one `failed` line, logged at ERROR; when the client disconnects, the stream's `finally` sets the cancel event and the agent stops before its next model call. One summary line is logged per request: user, rounds, kind, duration, tokens.

## 16. Help (`POST /assist/ask`)

A cook's question about the Cayenne app is answered by Claude Haiku 5.5 (`HELP_MODEL`, effort `HELP_EFFORT`, default `medium`) from a guide file Cayenne publishes. It is one JSON reply with no stream and no tools, and the device holds the conversation (0–5 earlier turns sent as `history`).

**The guide.** `help_corpus.py`'s `HelpCorpus` fetches `HELP_CORPUS_URL` at the first question and at most every 300 s after (3 s timeout; no new attempt for 30 s after a failure). The JSON is `{version, sections: [{id, kind: guide|trouble, title, text}], screens, os, browsers}`. A failed refresh serves the held copy until it is 24 hours old, then the endpoint answers 503. The request's `screen`, `problems`, `os` and `browser` are kept only if the guide lists them; a dropped value is logged by field name, never by value.

**The call.** `ai_search/help.py` (the only new module that imports the SDK) sends one `document` block per section with citations on and `cache_control` on the last, then the app's facts, the earlier turns and the question, under a constant system prompt. The server decides the kind: `NOT_COVERED` in the text, or no citation, is `not_covered`; a refusal, `max_tokens`, empty text, a timeout or an API error is a failure (502).

**The gate.** `help_api.py` refuses in order: 401, 422, 503 (not configured or no usable guide, before a slot is spent), then `AiGate.check(sub, limit="help")`: 503 paused, 429 with `Retry-After`. Help is 20 an hour and 60 a day per cook, one row of `rate_limits.WINDOWS`; the owner is not limited.

**Privacy.** The question, history and answer are never logged or recorded. Each question writes `ai_usage` rows with action `help` and step `<answer|not_covered|failed>:<screen>`, and logs one line: result, screen, tokens, milliseconds. `usage.flush` never raises, so a refused write (for instance before Cayenne's migration allows the action `help`) is logged and that question's rows are lost.

**The answer test.** `scripts/help_answers.py` runs the 62 questions in `scripts/help_answers.yaml` against a guide file (`--corpus`) and reports per effort level. It runs by hand, or weekly from the owner's PC: `scripts/help_answers_weekly.ps1` runs it from a worktree at `origin/master` against the live guide at medium effort and exits 0 only when the report says PASSES (1 for another verdict, 2 when a step fails); it never runs in CI; the question box does not ship until it passes.

## 17. Recipe variations

Spec: Cayenne's recipe variations design (`docs/superpowers/specs/2026-12-28-recipe-variations-design.md`, §6 to §8 and §10). A cookbook prints many recipes as changes to another one. RecipeParser suggests which recipes are such variations, and writes one out in full when its cook asks. Both need Cayenne's `20261231120000_recipe_variations.sql`: the table `recipe_variations`, the column `recipes.short_version`, and the usage actions `variation` and `full_recipe`.

### The full recipe (`POST /recipes/{id}/full-recipe`)

The body is `{original_id, ingredients, directions}`, the lines being the variation's as the device has them. The answer is a draft; nothing is stored.

**The gate.** `full_recipe_api.build_router` refuses in this order, each an ordinary JSON error: 401; 422 (the body, or a recipe named as its own original); 503 when `ANTHROPIC_API_KEY` or the service client is missing; 404 when either recipe is not the caller's (`owned_recipe.py`); 409 when the original is a variation itself (its `recipe_variations` row is `linked` or `suggested`, and it has no `short_version`); 409 when the stored lines are not those sent; then `AiGate.check(sub, imports=True, limit="full_recipe")`: 503 paused, 429 with no recipes left or past 10 an hour or 30 a day. A database that cannot be read is a 503, and so is a recipe in no known language whose cook's base language cannot be read either: its figures could not be checked.

**The call.** `ai_search/full_recipe.py` asks `FULL_RECIPE_MODEL` once, with no tools, effort `medium` and at most `FULL_RECIPE_TIMEOUT_SECS` (120 s). Both recipes are shown with numbered lines, and every line of the answer names the lines it was made from. The usage is recorded under the action `full_recipe`, step `write`.

**The checks.** `core/full_recipe.py`'s `check_draft` holds the answer to the two recipes. A source line neither used nor listed as left out, a figure that neither recipe has and no stated sum explains (a step may also repeat an amount of the draft's own ingredient list, where that line holds, read by the number convention that made it hold), an ingredient that names no source, and a line marked `same` that says it was multiplied become `checks` in the draft for the cook to look at. A line whose sources cannot be followed, or an answer with no ingredients or no steps where a recipe has some, raises `FullRecipeUnusable`, and no draft is sent. A line marked `same` gets the original's own words, put there by the code. A multiplied line that does not say what it was gets the words of every line it names, the variation's too.

**The stream.** `application/x-ndjson` (`ndjson.py`, which `/search/ask` and `/search/look` use too): one `progress` line, a `waiting` line for each two silent seconds, so that a closed connection is noticed, then one `{"type":"draft","draft":…}` (its shape is `tests/fixtures/full_recipe_draft.json`) or one `error` with the code `timeout`, `failed` or `no_allowance`. A recipe of the cook's allowance is spent after the checks and immediately before the draft is sent, unless the cook has left. A failure spends none, and a refused spend sends no draft.

### The finder

`core/variations.py` asks the Decisions API two questions: is this recipe written as changes to another (`judge`, ten to a request), and for a yes, of which one (`pick`), from at most 60 recipes of the same cook and source: the 30 whose titles best match its wording and the 30 imported nearest to it. They are listed in import order, usually the book's own, each with its place before or after the variation, so that "the preceding recipe" and "the master recipe" can be told. The wording is that of a trial; changing it needs a new one.

**After an import.** With `VARIATION_FINDER_ENABLED` set, `IngestJobs` hands the ids of the recipes a job imported to `SuggestionFinder.run` once the job's row is finished, however it ended. Recipes restored from a backup are not among them. It still holds `heavy_slot`, so the next import waits, and the run ends after `VARIATIONS_TIME_SECS` (60 s), or up to about 20 s later when the database hangs. A source whose recipes cannot be read is not tried again in that run. It asks nothing while AI is not allowed for the account, and nothing about a recipe with no source or no ingredients, or one received from another cook. It inserts a `recipe_variations` row in state `suggested`, only where the recipe has none, so a suggestion never replaces an answer. A failure is logged and not tried again.

**Over existing libraries.** `scripts/find_variations.py` asks the same questions about every recipe with no row that the finder would ask about, in the accounts for which AI is allowed. `plan` writes a CSV, `apply` inserts what it holds, and `undo` takes back the suggestions nobody has answered. Its results file (`scripts/results_file.py`, shared with `judge_roles.py`) lets a stopped run go on; its first line names the command, so an apply refuses an undo's file and an undo an apply's as its own. A plan that another program has open does not end the run: `PLAN.csv.part` beside it holds the whole. A plan holds recipe text, so one inside a git checkout is refused.

### The place references

Spec: Cayenne's references by place design (`docs/superpowers/specs/2026-12-31-references-by-place-design.md`, §5 to §7). An ingredient line can mean what another recipe makes and name it only by where it stands: "the preceding ragout", "a batch of the master recipe". `core/place_references.py` asks the Decisions API three questions: has a recipe such a line (`judge_references`, ten to a request), which of its lines (`result_lines`, one request a recipe), and which recipe that line means (`pick_reference`), from candidates chosen and shown as a variation's are, their titles matched to the line alone. The wording is that of a trial; changing it needs a new one. A suggestion is a `recipe_uses_suggested` row (Cayenne's `20270103120000_recipe_uses_suggested.sql`) with the line as it is stored. Its `id` is made from the owner, the recipe and the line (`reference_id`), and a line that has a row is left as it is. The cook's answers are in another table, which RecipeParser does not touch. The usage is recorded under the action `variation`, steps `uses_judge`, `uses_lines` and `uses_recipe`.

**One runner.** `SuggestionFinder` is given its passes, `VARIATIONS` and `PLACE_REFERENCES`, each with a switch of its own. `SuggestionRun` holds what they share: the time left, the threads, the recipes read from each source, and the one thread that writes. A pass begins only when the one before it has ended whole.

**When it runs.** With `PLACE_REFERENCES_ENABLED` set, it is the second pass after an import, in what is left of `VARIATIONS_TIME_SECS`. The limit on the next import's wait stays the same 60 s, and a run cut short loses these and not the variations. A recipe whose original is still `pending` is left out, since its translation replaces every line. Once that has landed, `DeliveryWorker` has the recipes of its poll asked about, one cook after another, in `REFERENCES_AFTER_DELIVERY_SECS` (30 s) for all of them; it still holds `heavy_slot`, so an import and the other workers wait.

**Over existing libraries.** `scripts/find_references.py` works line by line: it asks about each line with no row, so also about one that failed, was not reached or was reworded. Its `plan`, `apply` and `undo` are `find_variations.py`'s (`scripts/suggestion_pass.py`), but `apply` also passes over a line the recipe no longer holds. `undo` deletes only the rows its own apply added, by id and target.

### The paid checks

`scripts/full_recipe_goldens.py` writes the 11 known pairs of `scripts/variation_goldens.yaml` twice through the endpoint's own reading, call and checks, and `scripts/find_goldens.py` asks the finder's questions about all 20 of its recipes. Both run by hand, cost money, and must pass before a release that changes a wording. A pass says that a gap was reported and a sum done where one is expected; whether it is the right one is for a person to read, at the lines the report marks `READ`. A factor the code cannot read ("2x") is reported, and fails where a sum is expected. The report is written after every draft. Git holds only the recipes' ids; the texts and the reports stay outside it.

`scripts/place_goldens.py` does the same for the place references, with the labels of their trial (`scripts/place_goldens.yaml`: 96 lines and 100 other recipes, by id and place). It passes when at least 24 of the 29 lines whose recipe stands close by get the right one, at least 9 in 10 of all suggestions are right, and at most 2 of the 100 others get a wrong one. A label whose line has moved stops it before anything is asked.
