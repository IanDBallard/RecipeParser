# RecipeParser: context for coding agents

RecipeParser extracts recipes from EPUB and PDF cookbooks into `.paprikarecipes` archives (the CLI and the Windows app), and is the ingestion API behind Cayenne (FastAPI): it imports recipes from many kinds of source, creates their embeddings, answers Cayenne's search, help, sharing and shopping calls, and writes a recipe variation out in full.

Where to read more:

- [README.md](README.md): installing, running, the endpoints, the environment variables and the release process. Every model in use, and the variable that changes it, is in its [AI models](README.md#ai-models) table.
- [ARCHITECTURE.md](ARCHITECTURE.md): the design and the module map.
- [config/architecture/ARCHITECTURE.md](config/architecture/ARCHITECTURE.md): the rules the compliance gate and the reviews hold the code to.
- [CHANGELOG.md](CHANGELOG.md): every release, and what each needs at deploy.

## Project overview

- **Core tech:** Python 3.14 or later, Gemini through `google-genai`, Claude through `anthropic` (search, help and full recipes only), Pydantic, EbookLib and BeautifulSoup (EPUB), PyMuPDF (PDF), CustomTkinter (GUI), FastAPI and uvicorn (API), Supabase (the API's database and picture storage).
- **Online and offline.** RecipeParser runs only where there is a connection. The Cayenne app works offline for what it already holds (browsing, cooking, scaling, search on synced recipes); it calls RecipeParser to import, embed and ask. The app must never break because RecipeParser cannot be reached.
- **Fat Tokens.** A direction names its ingredient as `{{ing_01|words}}`, so the app can scale the amount. `core/fat_tokens.py` holds the grammar.

## Building and running

```bash
pip install -e ".[dev]"
```

Put `GOOGLE_API_KEY=...` in a `.env` file in the project root, or in `%APPDATA%\RecipeParser\.env`. The CLI and the GUI need nothing else. The API also needs `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`; the README lists the rest.

- **CLI:** `recipeparser path/to/cookbook.epub`
- **GUI:** `recipeparser-gui`
- **API:** `uvicorn recipeparser.adapters.api:app`
- **Tests:** `python -m pytest tests/`. No API key is needed: Gemini is mocked, or replayed from the recordings in `tests/goldens/`.
- **Lint:** `ruff check .`
- **Windows installer:** `.\build_installer.ps1` (needs Inno Setup 6 and PyInstaller). It is for local testing; releases are built by GitHub Actions.

## Code map

[ARCHITECTURE.md](ARCHITECTURE.md) §2 lists every module.

| Where | What |
|---|---|
| `recipeparser/core/` | The engine: `pipeline.py` (`RecipePipeline`), `fsm.py` (`PipelineController`), `stages/`, and the pure rules on numbers, measures, language and pictures |
| `recipeparser/io/` | `readers/` (a source to `List[Chunk]`), `writers/` (recipes to an archive or Supabase), `category_sources/`, and `formats.py`, the registry of what an import accepts |
| `recipeparser/adapters/` | `cli.py`, `gui.py`, `api.py` with its `*_api.py` routers, the background workers, and `ai_search/` (the Claude agents) |
| `recipeparser/gemini.py` | The Gemini calls, prompts, retries and back-off |
| `recipeparser/models.py`, `config.py`, `exceptions.py` | The Pydantic models, the constants and the error hierarchy |

### How an import runs

A reader turns the source into chunks. `RecipePipeline` runs each chunk through EXTRACT, REFINE, EMBED and ASSEMBLE, in parallel and under one rate limiter, and TAG files the finished recipes in batches of five. A Cayenne archive skips the stages it already has answers for.

A social post that holds no complete recipe but links to one is imported as the page it links to (`adapters/post_follow.py`). That happens in the read, before the pipeline starts, and the recipes found there travel on the chunk, so EXTRACT does not ask again. The page's recipe is taken only when it is the post's dish. When the link gives nothing, the post's own partial recipe is imported; with none either, the job ends in an error whose sentence names the link and asks for the recipe's text.

The API never answers with a stored recipe. `POST /jobs` stores a pending `ingestion_jobs` row and answers `202 { job_id }`; a dispatcher claims the row, runs the pipeline, writes each recipe to Supabase as it finishes, and ends the row `done`, `error` or `cancelled`. The app follows the row and receives the recipes by sync.

The one exception is `POST /recipes/{id}/full-recipe`: it answers with a draft, a variation and its original written as one recipe, and stores nothing. The app stores it once the cook saves it.

Once an import's row is finished, the variation finder (`adapters/variation_finder.py`, off unless `VARIATION_FINDER_ENABLED` is set) may suggest which of its recipes are variations of another. A second pass (`adapters/place_finder.py`, off unless `PLACE_REFERENCES_ENABLED` is set) may then suggest which recipe an ingredient line such as "the preceding ragout" means. It also runs after a translation has landed. Both passes share one runner (`adapters/suggestion_finder.py`).

## Development Conventions

- **Data validation:** use the Pydantic models in `recipeparser/models.py` for recipe data. Cayenne shares their shape.
- **No cross-layer imports:** `core/` must never import from `io/` or `adapters/`. Adapters import from both `core/` and `io/`. What `core/` needs from outside comes in through a port (`core/ports.py`) or an injected callable.
- **Model calls:** only the modules listed under *Model SDK owners* in `config/architecture/ARCHITECTURE.md` import `google.genai` or `anthropic`. Every other module takes the client it is given. There is no provider abstraction: [PROVIDER_GUIDE.md](PROVIDER_GUIDE.md) describes one that was designed and never built.
- **Error handling:** raise a class from `recipeparser/exceptions.py`, and never swallow an error silently. Some Gemini calls return `None` when they get no usable answer, and the caller handles it. `JobCancelledError` and `DailyQuotaExhaustedError` always propagate.
- **Configuration:** tuneable constants (timeouts, retry counts, model names) live in `recipeparser/config.py`.
- **Rate limits:** `GlobalRateLimiter` (`core/rate_limiter.py`) spaces the Gemini calls of the whole process, and `gemini.py` retries with exponential back-off. No Gemini call may set `temperature`, `top_p`, `top_k` or `thinking_budget`; `_finalize_config` refuses them.
- **Timestamps:** every datetime is timezone-aware, and a stored one is written with `core/clock.py`'s `utc_timestamp`.
- **Versioning:** `pyproject.toml` holds the version, and `installer.iss` must match it. A release gets its entry in `CHANGELOG.md`.
- **Dependencies:** edit `pyproject.toml`, then run `python scripts/ci/lock_requirements.py`. Do not edit `requirements.txt` by hand.
- **Fat Token format:** `{{ing_01|words}}`, with an optional third part for the amount a step uses. Ids are sequential (`ing_01`, `ing_02`, ...).
- **Measure facts:** the facts worker asks for the AI's facts of every recipe's lines, new, regenerated, restored or a shared copy still due (under the recipient). REFINE asks for none and works out the writer's second measure from the line's words, and the archive reader reads old archives' lines by their words and ignores an old file's pair. All of them go through `core/measure_facts.py`, the only module that holds a rule about a fact (it calls the words reader, `core/measure_words.py`, which names no field). The rules: `config/architecture/ARCHITECTURE.md`, *Measure facts*.
