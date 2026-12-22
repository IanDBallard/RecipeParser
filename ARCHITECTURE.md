# RecipeParser Architecture & Design

## 1. Overview & Goals

RecipeParser is an AI-powered recipe extraction engine that converts any recipe source (EPUB, PDF, URL, plain text, or a recipe app's export) into structured `CayenneRecipe` objects with Fat Token directions, scaled ingredients, and semantic embeddings.

### Design Goals

- **Zero technical debt** — no compatibility shims, no legacy bridges, no "temporary" workarounds.
- **Pure core engine** — the extraction engine has no knowledge of file I/O, network, databases, or UI. It accepts text and returns data.
- **Pluggable AI providers** — LLM and embedding backends are swappable via a Protocol interface. Adding a new provider requires only a new file.
- **Wrapper-owned concerns** — file I/O, category sourcing, output format, and status reporting are the responsibility of the adapter (CLI, GUI, or API), not the engine.
- **Externalized FSM** — pipeline state is a first-class object, observable by any adapter and (via Supabase + PowerSync) by the mobile app in real time.
- **Image storage** — the API stores recipe images in Supabase Storage. The local CLI and GUI have no Supabase dependency and upload nothing; their `.paprikarecipes` output embeds a recovered photo's bytes instead.

## 2. Module Map

> **Redrawn 2026-10-08 from `git ls-files recipeparser/`** (Cayenne Fix Roadmap F-251). The earlier map named files that never existed or have since gone (`core/chunker.py`, `io/readers/base.py`, `io/readers/text.py`, `io/writers/base.py`, `io/category_sources/paprika_db_source.py`) and left out most of the package. Each line below is taken from the module's own docstring.

```
recipeparser/
│
├── core/                          # Pure: no imports from io/ or adapters/
│   ├── pipeline.py                # RecipePipeline — routes reader Chunks through the stages, in parallel, rate-limited
│   ├── stages/                    # One module per stage
│   │   ├── extract.py             # EXTRACT — raw recipes from text, held to the verbatim rule
│   │   ├── refine.py              # REFINE — Fat Tokens and the writer's second measure
│   │   ├── tag.py                 # TAG — one axis per call, five recipes per call (F-246)
│   │   ├── categorize.py          # The rules every tagging answer is held to, shared by TAG and recategorise
│   │   ├── embed.py               # EMBED — the 1536-dimension vector
│   │   └── assemble.py            # ASSEMBLE — the final IngestResponse; no API calls
│   ├── fsm.py                     # PipelineController — the externalised state machine (pause, cancel, progress)
│   ├── models.py                  # Chunk, InputType, SourceMeta — the reader → pipeline contract
│   ├── ports.py                   # CategorySource and ImageStore ports
│   ├── engine.py                  # deduplicate_recipes only; there is no RecipeEngine (see §3)
│   ├── citation.py                # Where a recipe came from, as four citation columns
│   ├── durations.py               # Times and servings as min/max plus a note
│   ├── numbers.py                 # The numbers a text writes, by value
│   ├── fat_tokens.py              # The Fat Token grammar and the checks on REFINE's output
│   ├── unit_kinds.py              # What a unit word measures, and a word's singular; a leaf
│   ├── measure_words.py           # The words reader: which written figure is a line's second measure, each or total; a leaf
│   ├── measure_facts.py           # A line's second measure and its facts: every rule and check on a fact, and the one serialiser
│   ├── stored_facts.py            # The facts ask: the measure rules, in REFINE's frame, of lines already stored
│   ├── taxonomy.py                # The one walk from a category to its axis
│   ├── regen.py                   # Pure helpers for regenerating derived recipe data
│   ├── picture_gen.py             # An AI picture of the finished dish: prompt, call, JPEG
│   ├── picture_check.py           # Whether a picture an import would store is food (model call injected)
│   ├── rate_limiter.py            # GlobalRateLimiter — the process-wide Gemini rate limit
│   ├── clock.py                   # utc_timestamp — the one timestamp format written
│   └── providers/                 # an empty __init__.py only: the provider layer of §5 and §6
│                                  # was designed and never built (2026-10-01)
│
├── io/
│   ├── readers/                   # RecipeReader (in __init__.py): source → List[Chunk]
│   │   ├── epub.py                # EpubReader — text, images and chunking
│   │   ├── pdf.py                 # PdfReader — pre-flight, images, page chunks
│   │   ├── url.py                 # UrlReader — via r.jina.ai, direct fetch on failure
│   │   ├── image.py               # ImageReader — a photographed recipe, through vision OCR
│   │   ├── paprika.py             # PaprikaReader — .paprikarecipes archives (Paprika and Cayenne)
│   │   ├── book_images.py         # Carries a book's photographs onto its chunks
│   │   └── photo_check.py         # Whether a book image looks like a photograph of a dish
│   ├── writers/                   # RecipeWriter (in __init__.py): List[IngestResponse] → destination
│   │   ├── supabase.py            # write_recipe_to_supabase — the API is the sole writer of recipes
│   │   ├── image_store.py         # SupabaseImageStore — the ImageStore port on Supabase Storage
│   │   ├── picture_scale.py       # Brings a picture to Cayenne's stored size
│   │   ├── cayenne_zip.py         # CayenneZipWriter — a Paprika archive with _cayenne_meta
│   │   └── paprika_zip.py         # PaprikaWriter — a .paprikarecipes archive
│   └── category_sources/          # CategorySource implementations (the ABC is in core/ports.py)
│       ├── supabase_source.py     # The user's taxonomy from the categories table (API)
│       ├── yaml_source.py         # From a YAML file (CLI and GUI)
│       ├── paprika_db.py          # From a local Paprika SQLite database (CLI and GUI)
│       └── base.py                # Re-export of the ABC for older imports
│
├── adapters/
│   ├── api.py                     # The FastAPI app: /jobs*, /embed, recipe images, /health; mounts shares, shopping and search
│   ├── job_sink.py                # Per-job bookkeeping shared by both ingestion endpoints
│   ├── ingest_liveness.py         # Keeps live ingest rows fresh; ends those whose process died
│   ├── regen_worker.py            # The reprocess worker: stale rows → REFINE and EMBED
│   ├── facts_worker.py            # The facts worker: a new, regenerated or restored recipe's lines → the facts ask
│   ├── delivery_worker.py         # The delivery worker: a foreign-language recipe → its cook's language
│   ├── translate_api.py           # POST /recipes/{id}/translate: Translate again; the translation-count model
│   ├── error_log.py               # An error as a log may hold it: type, code and frames, never the message
│   ├── recat_worker.py            # The bulk recategorise worker
│   ├── share_worker.py            # The recipe-sharing copy job and its sweep
│   ├── shares_api.py              # The recipe-sharing endpoints
│   ├── shopping_api.py            # The shopping classify and aisles endpoints
│   ├── ai_gate.py                 # The AI gate: kill switch, recipe cap, embed and search rate limits
│   ├── search_api.py              # POST /search/ask: the search agent, streamed as NDJSON
│   ├── help_api.py                # POST /assist/ask: Help's answer from the guide
│   ├── help_corpus.py             # Fetches and holds Cayenne's guide (HELP_CORPUS_URL)
│   ├── ai_search/                 # The search agent: sql_gate, ai_db, tools, prompt, answer, agent
│   ├── cli.py                     # CLI adapter: Reader → RecipePipeline → PaprikaWriter
│   └── gui.py                     # CustomTkinter GUI
│
├── gemini.py                      # The Gemini calls, with timeout, back-off and retry
├── categories.py                  # Taxonomy loading and categorisation via Gemini
├── categories.yaml                # The default taxonomy for local use
├── shopping.py                    # The shopping classify call
├── shopping_aisles.py             # The typed-item aisles call (Gemini Decisions API)
├── recategorize.py                # Re-categorise an existing .paprikarecipes archive (CLI)
├── paprika_db.py                  # Locates and reads the live Paprika 3 SQLite database, read-only
├── models.py                      # Pydantic models for structured Gemini output and the API
├── config.py                      # Configuration constants, GEMINI_MODEL among them
├── exceptions.py                  # The RecipeParserError hierarchy
├── logging_setup.py               # One console handler for the package's loggers
├── paths.py                       # User-writable paths for persisted data
├── utils.py                       # Shared file and text helpers
├── __main__.py                    # Entry point: python -m recipeparser
│
└── api.py, epub.py, pdf.py,       # Backward-compatibility shims, each marked
    export.py, supabase_writer.py  # "will be deleted in Phase 7": re-exports of the modules above
```

## 3. Core Engine

> **Status, 2026-10-08: superseded.** There is no `RecipeEngine`. The orchestrator is `RecipePipeline` in `recipeparser/core/pipeline.py`: it routes each reader `Chunk` through the stages in `core/stages/` by its `InputType`, in parallel under `GlobalRateLimiter`, with `PipelineController` (`core/fsm.py`) for pause, cancel and progress. `core/engine.py` holds one helper, `deduplicate_recipes`. Read the rest of this section as the design it was.

The `RecipeEngine` is the heart of the system. It is a pure Python class with no imports from `io/` or `adapters/`. All external dependencies are injected.

### Key Data Types

```python
# core/engine.py

@dataclass
class EngineConfig:
    concurrency: int = 1                 # max parallel Gemini calls
    rpm: Optional[int] = None            # requests-per-minute cap (None = unlimited)

@dataclass
class ImageAsset:
    filename: str                        # original filename from source
    data: bytes                          # raw image bytes
    mime_type: str                       # e.g. "image/jpeg"

@dataclass
class SourceDocument:
    text: str                            # extracted plain text
    images: List[ImageAsset]             # images extracted from source
    source_url: Optional[str] = None     # original URL if applicable

@dataclass
class ExtractionResult:
    recipes: List[CayenneRecipe]         # fully structured recipes
    embeddings: List[List[float]]        # parallel list — one 1536-dim vector per recipe
    images: List[ImageAsset]             # pass-through from SourceDocument
    stats: dict                          # {"chunks": int, "raw_extracted": int, "refined": int}
```

### RecipeEngine Contract

```python
class RecipeEngine:
    def __init__(
        self,
        llm: LLMProvider,
        embedder: EmbeddingProvider,
        config: EngineConfig,
        fsm: Optional[ExtractionFSM] = None,   # injected for observability
    ): ...

    def extract(
        self,
        doc: SourceDocument,
        category_tree: CategoryTree,
    ) -> ExtractionResult:
        """
        Full pipeline: chunk → extract → deduplicate → categorize → refine → embed.
        FSM transitions are fired at each stage boundary.
        Raises RecipeParserError on unrecoverable failure.
        """
```

### Pipeline Sequence

```
SourceDocument.text
       │
       ▼
  [CHUNKING]  chunker.py → List[str]
       │
       ▼
  [EXTRACTING]  llm.extract_recipes(chunk) → List[RecipeExtraction]  (per chunk, concurrent)
       │
       ▼
  [DEDUP]  normalize names, remove duplicates
       │
       ▼
  [CATEGORIZING]  llm.categorize(recipe, category_tree) → List[str]  (per recipe)
       │
       ▼
  [REFINING]  llm.refine_recipe(raw) → CayenneRefinement  (per recipe)
       │
       ▼
  [EMBEDDING]  embedder.embed(title + ingredients) → List[float]  (per recipe)
       │
       ▼
  ExtractionResult
```

## 4. Externalized FSM

The `ExtractionFSM` in `core/fsm.py` is a pure state machine. It holds the current state and fires observer callbacks on every transition. It has no knowledge of Supabase, files, or UI.

### States

```
IDLE → LOADING → CHUNKING → EXTRACTING → CATEGORIZING → REFINING → EMBEDDING → DONE
                                                                              ↘ ERROR
```

| State | Description |
|-------|-------------|
| `IDLE` | Initial state. Engine instantiated but not started. |
| `LOADING` | Source document is being read by the adapter (reader). |
| `CHUNKING` | Text is being split into processable segments. |
| `EXTRACTING` | Gemini is extracting raw recipes from chunks. |
| `CATEGORIZING` | Gemini is assigning taxonomy categories to each recipe. |
| `REFINING` | Gemini is converting raw recipes to Fat Token / Cayenne format. |
| `EMBEDDING` | Gemini `gemini-embedding-001` is generating 1536-dim vectors for each recipe. |
| `DONE` | All recipes extracted, refined, and embedded successfully. |
| `ERROR` | Unrecoverable failure. `error_message` is set. |

### FSM Interface

```python
# core/fsm.py
from enum import Enum, auto
from typing import Callable, Optional

class ExtractionState(Enum):
    IDLE        = auto()
    LOADING     = auto()
    CHUNKING    = auto()
    EXTRACTING  = auto()
    CATEGORIZING = auto()
    REFINING    = auto()
    EMBEDDING   = auto()
    DONE        = auto()
    ERROR       = auto()

class ExtractionFSM:
    def __init__(self):
        self.state: ExtractionState = ExtractionState.IDLE
        self.progress: int = 0          # 0–100
        self.recipe_count: int = 0      # recipes found so far
        self.error_message: Optional[str] = None
        self._observers: list[Callable[["ExtractionFSM"], None]] = []

    def add_observer(self, fn: Callable[["ExtractionFSM"], None]) -> None:
        """Register a callback invoked on every state transition."""
        self._observers.append(fn)

    def transition(
        self,
        new_state: ExtractionState,
        progress: int = 0,
        recipe_count: int = 0,
        error: Optional[str] = None,
    ) -> None:
        """Advance to new_state and notify all observers."""
        self.state = new_state
        self.progress = progress
        self.recipe_count = recipe_count
        self.error_message = error
        for fn in self._observers:
            fn(self)
```

### Observer Pattern — Adapter Responsibility

Each adapter registers its own observer(s):

| Adapter | Observer Action |
|---------|----------------|
| CLI | `log.info("State: %s (%d%%)", fsm.state.name, fsm.progress)` |
| GUI | Update progress bar + status label in the UI thread |
| API | `UPDATE ingestion_jobs SET stage=..., progress_pct=..., status=... WHERE id=:job_id` |

The engine calls `fsm.transition(...)` at each stage boundary. The adapter decides what to do with that information.

## 5. LLM Provider Interface

> **Status, 2026-10-01: a design that was never built.** There is no `LLMProvider` ABC, `base.py` or `factory.py`; `core/providers/` holds an empty `__init__.py`. The Gemini calls are made directly, from `recipeparser/gemini.py` (extraction, refinement, embeddings) and `recipeparser/categories.py`. The models are `GEMINI_MODEL` and `GEMINI_EMBEDDING_MODEL` in `recipeparser/config.py`. This section is kept as the design it was.

All LLM operations are accessed through the `LLMProvider` ABC defined in `core/providers/base.py`. The engine imports only this interface — never a concrete provider.

```python
# core/providers/base.py
from abc import ABC, abstractmethod
from typing import List, Optional
from recipeparser.models import RecipeList, CayenneRefinement, RecipeExtraction

class LLMProvider(ABC):
    """Abstract interface for recipe extraction, refinement, and categorization."""

    @abstractmethod
    def verify_connectivity(self) -> bool:
        """Confirm the provider API is reachable. Called once before processing."""
        ...

    @abstractmethod
    def extract_recipes(self, text: str, units: str) -> Optional[RecipeList]:
        """Extract raw recipes from a text chunk. Returns None on failure."""
        ...

    @abstractmethod
    def refine_recipe(
        self,
        raw: RecipeExtraction,
    ) -> Optional[CayenneRefinement]:
        """Convert a raw RecipeExtraction into Cayenne Fat Token format."""
        ...

    @abstractmethod
    def categorize(
        self,
        recipe: RecipeExtraction,
        category_tree: "CategoryTree",
    ) -> List[str]:
        """Assign 1–3 category names from the provided taxonomy. Returns fallback on failure."""
        ...

    def normalize_baker_table(self, text: str) -> str:
        """Pre-process baker's percentage tables. Default: passthrough (no-op)."""
        return text
```

### Provider Factory

```python
# core/providers/factory.py
def create_provider(name: str, api_key: str, model: Optional[str] = None) -> LLMProvider:
    """
    Instantiate an LLMProvider by name.
    name: "gemini" | "openai" | "anthropic" | "mock"
    """
```

### Implemented Providers

| Provider | Class | Model | Status |
|----------|-------|-------|--------|
| `gemini` | none; direct calls in `gemini.py` | `GEMINI_MODEL`, `gemini-3.1-flash-lite` by default (`gemini-2.5-flash` is retired) | ✅ The only extraction provider |
| `openai` | `OpenAIProvider` | `gpt-4o` | 🔲 Never built |
| `anthropic` | `AnthropicProvider` | `claude-3-5-sonnet` | 🔲 Never built. Claude is used directly, not as an extraction provider: `POST /search/ask` (`AI_SEARCH_MODEL`, `claude-opus-5-5`) and `POST /assist/ask` (`HELP_MODEL`, `claude-haiku-5-5`) |

Every model in use is in the README's [AI models](README.md#ai-models) table.
| `mock` | `MockProvider` | n/a | ✅ Tests |

### Retry & Back-off

Each provider implementation is responsible for its own retry logic. The `GeminiProvider` uses the existing exponential back-off from `gemini.py` (`_call_with_retry`). Other providers implement equivalent logic appropriate to their SDK.

## 6. Embedding Strategy

> **Status, 2026-10-01: a design that was never built.** There is no `EmbeddingProvider` ABC or factory. Embedding is one function, `get_embeddings()` in `recipeparser/gemini.py`, using `GEMINI_EMBEDDING_MODEL` (`gemini-embedding-001`, 1536 dimensions).

Embedding is a separate concern from LLM extraction and uses its own provider interface.

```python
# core/providers/base.py (continued)

class EmbeddingProvider(ABC):
    """Abstract interface for vector embedding — independent of the LLM provider."""

    @abstractmethod
    def embed(self, text: str) -> List[float]:
        """
        Generate a fixed-dimension embedding vector for the given text.
        All implementations MUST return exactly `self.dimensions` floats.
        """
        ...

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """The output vector dimension. Must match the database schema."""
        ...
```

### Selected Model: Gemini `gemini-embedding-001`

| Property | Value |
|----------|-------|
| Model | `gemini-embedding-001` |
| Provider | Google Gemini (same SDK as LLM provider) |
| Output dimensions | **1536** (via `output_dimensionality=1536`) |
| Schema match | ✅ `vector(1536)` in Supabase + `sqlite-vec` |
| Cost | Included in Gemini API quota — no second API key required |
| Rationale | Already shipped in v3.0.2; reuses the existing Gemini client; eliminates the OpenAI SDK dependency and a second API key |

### Embedding Input

The text passed to `embedder.embed()` is a concatenation of the recipe title and ingredient names:

```python
embed_text = f"{recipe.title}. {', '.join(i.name for i in recipe.structured_ingredients)}"
```

This produces a semantically rich vector that captures both the dish identity and its key components, optimized for the hybrid search query pattern used in the Cayenne app.

### Embedding Provider Factory

```python
# core/providers/factory.py
def create_embedding_provider(name: str, api_key: str) -> EmbeddingProvider:
    """
    name: "gemini" | "mock"
    Default: "gemini" — reuses the same API key as the LLM provider.
    """
    match name.lower():
        case "gemini":
            from .gemini import GeminiEmbeddingProvider
            return GeminiEmbeddingProvider(api_key=api_key)
        case "mock":
            from .mock import MockEmbeddingProvider
            return MockEmbeddingProvider()
        case _:
            raise ValueError(f"Unknown embedding provider: '{name}'")
```

### Environment Configuration

```
# .env
LLM_PROVIDER=gemini
GOOGLE_API_KEY=AIza...           # Single key — used for both LLM and embedding
EMBEDDING_PROVIDER=gemini        # Default; reuses GOOGLE_API_KEY
```

The CLI and GUI read these from `.env`. The API adapter reads them from environment variables set at deploy time (Docker / Cloud Run). No second API key is required.

## 7. Input Readers

All input sources are normalized to a `SourceDocument` before the engine sees them. Readers live in `io/readers/` and are the adapter's responsibility to invoke.

### SourceReader ABC

```python
# io/readers/base.py
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional

@dataclass
class ImageAsset:
    filename: str
    data: bytes
    mime_type: str

@dataclass
class SourceDocument:
    text: str
    images: List[ImageAsset] = field(default_factory=list)
    source_url: Optional[str] = None

class SourceReader(ABC):
    @abstractmethod
    def read(self, source: str) -> SourceDocument:
        """
        Read the source and return a SourceDocument.
        source: file path, URL, or raw text depending on reader type.
        Raises RecipeParserError on unrecoverable read failure.
        """
        ...
```

### Reader Implementations

| Reader | Class | Input | Notes |
|--------|-------|-------|-------|
| `epub.py` | `EpubReader` | File path | Extracts text + images from EPUB spine |
| `pdf.py` | `PdfReader` | File path | Extracts text + embedded images from PDF |
| `url.py` | `UrlReader` | URL string | Fetches via `https://r.jina.ai/{url}`; when Jina fails, fetches the page directly, asking for it in the job owner's base language (`profiles.base_language`), and reads its schema.org Recipe JSON-LD, else its article text; no images |
| `text.py` | `TextReader` | Raw string | Passthrough; no images |
| `paprika.py` | `PaprikaReader` | File path | Handles both Paprika and Cayenne `.paprikarecipes` formats |
| `mela.py` | `MelaReader` | File path | Reads a Mela `.melarecipes` library (ZIP) or one `.melarecipe` (JSON); the API routes both by extension; the library is exempt from the upload ceiling, the single recipe keeps it |
| `recipe_keeper.py` | `RecipeKeeperReader` | File path | Reads a Recipe Keeper export (.zip holding recipes.html and images/) one recipe at a time; collections become list_paths, made and linked as lists when each recipe is written (`JobSink`); exempt from the upload ceiling |
| `json_ld.py` | `JsonLdReader` | File path | Reads a schema.org Recipe JSON-LD file (`.json`, `.jsonld`: one object, an array or a `@graph`) into one chunk per Recipe node, through the page reader's own JSON-LD walk and text layout (`url.json_ld_recipes`, `recipe_json_ld_to_text`); pictures named by address are not fetched; keeps the upload ceiling |
| `copy_me_that.py` | `CopyMeThatReader` | File path | Reads a Copy Me That export (.zip holding recipes.html and images/) one recipe at a time through the full pipeline; categories become list_paths, made and linked as lists when each recipe is written (`JobSink`); starred, rating, photo, notes and description are kept; exempt from the upload ceiling |
| `crouton.py` | `CroutonReader` | File path | Reads a Crouton export (.zip holding one `.crumb` JSON file per recipe, at any depth) or one shared `.crumb`; the API routes the `.crumb` by extension and the `.zip` by its members; each recipe goes through the full pipeline with its picture, servings, times, nutrition, notes and web link kept; the zip is exempt from the upload ceiling, the single recipe keeps it |
| `_pictures.py` | (helpers) | base64 picture | `decode_picture`, which Mela and Crouton share: one picture decoded under a per-entry budget |
| `_html_library.py` | (helpers) | zip file | The zip-of-HTML helpers Recipe Keeper and Copy Me That share: the export root, the head both format markers read, the capped reader, photo reads and the block walk; each reader passes its own bounds |

### Paprika Reader — Format Detection

The `PaprikaReader` inspects each recipe entry in the ZIP archive:

```python
# io/readers/paprika.py
def _detect_format(entry: dict) -> str:
    """Returns 'cayenne' if _cayenne_meta key present, else 'paprika'."""
    return "cayenne" if "_cayenne_meta" in entry else "paprika"
```

- **Cayenne format**: `_cayenne_meta` key present → extract `CayenneRecipe` directly, skip Gemini extraction/refinement. The adapter signals the engine to bypass those stages. A restore keeps the cook's title, time spans, servings (for an archive that predates `servings_source`, `core/servings.py` derives it without the model: a stated or counted yield keeps the exported base with no source, otherwise the tin table gives `tin`, otherwise the base as exported), favourite, measuring system, stale flag and removed tins as exported (`_cayenne_meta` v2), creates any category path the new account lacks (`io/category_sources/restore_paths.py`, depth capped at 4) and copies the recipe's picture into the new account's bucket (`io/writers/picture_copy.py`; a download that fails or comes back empty raises `ImageStoreError`, and the recipe is kept without the picture and the loss reported on the job through `on_picture_lost`). The reader reads each line's second measure by its words, as an import does, on a line that holds no measure fact (every new key absent or null), ignoring an old file's pair (the writer's and the AI's alike), settles a line that holds any fact against the second measure it held (`settle_against_held`: a held each or total is kept only beside the same figure), logging a count of lines whose second measure changed, and drops a fact its line cannot hold (`core/measure_facts.py`, `read_archive_line` and `drop_bad_facts`); a restored recipe with a line still due is inserted with `facts_due` true, for the facts worker (§13). The restore itself makes no AI call and leaves `ai_processed` false. An entry whose `_cayenne_meta` cannot be read is skipped with a reported line and is never sent to the AI path. **Citation.** The four citation facts are restored as exported; an archive that predates them (no `source_kind`) has its `source` and link read by the readers' rule (`core.citation.source_citation`), and its link is cleaned as every import's is (`clean_source_url`, in `assemble()`). **Language and original (foreign-language D12).** A master's `language` in the archive is kept when it is `und` or one `core.language.is_readable_language` accepts, and with it the archive's own `source_region` and `source_region_from` (`restored_region`: a region that is not an ISO country is dropped, and so is an origin without a region; a region with no origin, the cook's own, comes back with none); an archive with no such language is detected as before. An `original`, the recipe's `recipe_originals` row as the device held it, is read into `models.RecipeOriginal`, held to the table's checks; one that does not fit is dropped with a warning naming the field and the kind of fault, never a value, and the recipe is restored without it. With one, the ten source-text columns are written exactly as archived, empty ones included (no trimming, no steps filled from the derived data), because its `delivered_hash` was taken over them, and the writer sends it as `write_recipe`'s `p_archive` (only its language, kind, twelve text columns, `delivered_hash`, `delivery` and `delivery_error`; `storable_text` applies to it as to the row). Without one the key is left out.
- **Paprika format**: No `_cayenne_meta` → flatten ingredients + directions to plain text → pass through full engine pipeline.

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

Category taxonomy is injected into the engine by the adapter. The adapter fetches the taxonomy from its appropriate source and passes a `CategoryTree` object to `engine.extract()`.

### CategorySource ABC

```python
# core/ports.py
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import List, Optional, Tuple

# (leaf_name, parent_name_or_None)
CategoryEntry = Tuple[str, Optional[str]]

@dataclass
class CategoryTree:
    entries: List[CategoryEntry]

    @property
    def leaf_names(self) -> List[str]:
        """Flat list of all category names (used for LLM prompt)."""
        return [name for name, _ in self.entries]

class CategorySource(ABC):
    @abstractmethod
    def load(self) -> CategoryTree:
        """Load and return the category taxonomy. Raises RecipeParserError on failure."""
        ...
```

### Source Implementations

| Source | Class | Used By | Notes |
|--------|-------|---------|-------|
| `yaml_source.py` | `YamlCategorySource` | CLI, GUI | Reads `categories.yaml`; creates default if missing |
| `paprika_db_source.py` | `PaprikaDbCategorySource` | CLI, GUI | Reads from Paprika SQLite (`--sync-categories`) |
| `supabase_source.py` | `SupabaseCategorySource` | API | Queries `categories` table filtered by `user_id` |

### Adapter Responsibility

```python
# adapters/api.py (example)
async def process_job(job_id: str, user_id: str, request: IngestRequest):
    # 1. Load category taxonomy for this user from Supabase
    cat_source = SupabaseCategorySource(user_id=user_id)
    category_tree = cat_source.load()

    # 2. Run engine with injected taxonomy
    result = engine.extract(doc, category_tree)
```

```python
# adapters/cli.py (example)
def run(args):
    # Load from YAML by default; Paprika DB if --sync-categories was run
    cat_source = YamlCategorySource(path=args.categories or DEFAULT_CATEGORIES_PATH)
    category_tree = cat_source.load()
    result = engine.extract(doc, category_tree)
```

### Fallback Behavior

If the category source returns an empty tree (no categories configured), the engine's categorizer falls back to `["Uncategorized"]` for all recipes. This is logged as a warning, not an error.

### What the pinned model can and cannot judge

`gemini.TAGGING_RULES` — in `build_categorize_batch_prompt` (#88), which every path that tags now uses; until 9.8.0 the refine prompt carried it too — asks for a tag that is true of the dish as a whole. Measured on 2026-10-03 through the real refine path, over 14 recipes whose right answer is uncontroversial with five runs each (the numbers are in Cayenne's Fix Roadmap, F-205), the pinned `gemini-3.1-flash-lite` obeys those rules **only where an axis has a legitimate answer**. The fault is one move: it reaches for the nearest thing the recipe mentions when an axis would otherwise be empty. Chicken schnitzel and beef meatballs never take Egg, because Protein is already answered; gnocchi and a Victoria sponge always do.

9.6.4 names that move as the mistake and says an empty axis is one of the commonest right answers, which took the set from 133/160 assertions to 147/160. What that leaves:

- Reliable (100% across runs): a technique over a preliminary step — searing before a braise, boiling before a bake — and every positive control, including a dish that really is about eggs.
- Fixed by 9.6.4: pancakes no longer take Egg, French onion soup no longer takes Beef from its stock, and a chicken-stock risotto is no longer called Vegetarian.
- Still wrong, and not fixable by wording at this tier: eggs worked into a dough or a batter make gnocchi and the sponge Egg recipes, in every run.
- Unstable: the minestrone stopped taking Chicken for good, but claims Vegetarian in its place in three runs of five.

**How many axes one request offers is the variable, not where the request lives.** `scripts/retag_axis.py` offers **one axis per call** over batches of ten recipes; `refine_recipe_for_cayenne` offers every axis at once for a single recipe. Same model, same rules block: measured on 2026-10-03 the one-axis shape scored **105/105** on the sample taxonomy, returning an empty Protein axis for gnocchi and a Victoria sponge — the two cases the import path gets wrong in every single run. Offering the same six axes in one batch call reproduced the import path's failures exactly. So since 9.8.0 the import asks per axis too (Cayenne F-246): REFINE no longer tags, and the pipeline's TAG stage runs `categorize_batch` over every five finished recipes, one axis per call, at the model's default sampling (see below). Five and not the retag's ten: measured on 2026-10-05 over a rebuilt fourteen-recipe sample, three runs each, one recipe per call scored 99/99, five per call 99/99, and ten 95/99, two stock-based soups batched beside vegetarian dishes taking `Vegetarian` in two runs of three. The retag now batches by five too. A batch's tags are written as links to rows already in the table (`write_recipe_categories`), and an axis whose call fails twice leaves only that axis empty and is counted with the job's refused links. A Cayenne restore is never tagged; it carries its own. An axis that mixes a property of the dish with a property of its ingredients is overtagged whatever the prompt says, and the fix for that shape is the caller's taxonomy: moving `Vegetarian` off the owner's Protein axis took it from 61.6% of the library to 43.4%, and `Egg` on that axis had to be fixed by a no-model pass instead.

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

Each adapter is responsible for exactly these concerns — no more, no less:

| Concern | CLI | GUI | API |
|---------|-----|-----|-----|
| Select & invoke reader | ✅ | ✅ | ✅ |
| Load category source | ✅ YAML/PaprikaDB | ✅ YAML/PaprikaDB | ✅ Supabase |
| Instantiate providers via factory | ✅ | ✅ | ✅ |
| Register FSM observer | ✅ log | ✅ progress bar | ✅ Supabase job row |
| Call `engine.extract()` | ✅ | ✅ | ✅ (background task) |
| Upload images to Supabase Storage | ❌ (photo bytes embedded in the archive) | ❌ (same, via the CLI path) | ✅ |
| Invoke writer | ✅ `PaprikaWriter` only | ✅ `PaprikaWriter` only (via `run_cli_pipeline`) | ❌ (API returns JSON) |
| Return HTTP response | ❌ | ❌ | ✅ 202 + job_id |
| Write to Supabase `recipes` table | ❌ out of scope | ❌ out of scope | ✅ |

### API Adapter — Fire-and-Forget Flow

```
POST /jobs  →  INSERT ingestion_jobs (kind=ingest, status=pending, params)
               →  202 { job_id }
                   │
                   └─ dispatcher later claims the row and runs the pipeline:
                        1. fsm.transition(LOADING)   → UPDATE ingestion_jobs
                        2. reader.read(source)
                        3. fsm.transition(CHUNKING)  → UPDATE ingestion_jobs
                        4. engine.extract(doc, tree)  (FSM transitions fire internally)
                        5. Upload images → Supabase Storage
                        6. INSERT recipes + embeddings → Supabase
                        7. fsm.transition(DONE)      → UPDATE ingestion_jobs

GET /jobs/{job_id}  →  { job_id, status }
```

GET reads the caller's `ingestion_jobs` row; a missing row is 404; a paused controller in this process overlays `paused`, `pausing`, or `cancelling`.

## 11. Image Storage

All recipe images are stored in Supabase Storage. This is the single source of truth regardless of ingestion path.

### Bucket Layout

```
Bucket: recipe-images  (private)
Path:   {user_id}/{recipe_id}/{original_filename}
```

### Upload (Adapter Responsibility)

Only the API uploads. It passes a `SupabaseImageStore` to the pipeline (`io/writers/image_store.py`), which stores the picture and puts the resulting URL in the recipe's `image_url`. The CLI and GUI pass no image store, so nothing is uploaded and `PaprikaWriter` embeds the recovered photo's bytes in the archive instead.

### Output Format Behavior

| Format | Image in output | Image in Supabase |
|--------|----------------|-------------------|
| `.paprikarecipes` from `PaprikaWriter` (CLI/GUI) | Recovered photo's bytes embedded (`photo_data`) | ❌ Not uploaded |
| `.paprikarecipes` from `CayenneZipWriter` (tests only) | `image_url` string only, also in `_cayenne_meta` | — (no adapter calls it) |
| API → Supabase INSERT | `image_url` in `recipes` row | ✅ Uploaded |

### RLS Policy

```sql
-- Users can only read/write their own images
CREATE POLICY "user_images" ON storage.objects
  FOR ALL USING (auth.uid()::text = (storage.foldername(name))[1]);
```

## 12. Ingestion Job Status (Supabase + PowerSync)

The API adapter writes FSM state transitions to an `ingestion_jobs` table in Supabase. PowerSync syncs this table to the local SQLite database on the mobile app, giving the user real-time progress visibility without polling.

### Supabase Table DDL

```sql
create table ingestion_jobs (
    id              uuid primary key default uuid_generate_v4(),
    user_id         uuid references auth.users not null,
    status          text not null default 'pending'
                    check (status in ('pending', 'running', 'done', 'error')),
    stage           text not null default 'IDLE'
                    check (stage in ('IDLE','LOADING','CHUNKING','EXTRACTING',
                                     'CATEGORIZING','REFINING','EMBEDDING','DONE','ERROR')),
    progress_pct    integer not null default 0 check (progress_pct between 0 and 100),
    recipe_count    integer not null default 0,
    source_hint     text,           -- e.g. "Ottolenghi Simple" or "https://..."
    error_message   text,
    created_at      timestamp with time zone default timezone('utc', now()),
    updated_at      timestamp with time zone default timezone('utc', now())
);

-- RLS
alter table ingestion_jobs enable row level security;
create policy "user_jobs" on ingestion_jobs
    for all using (auth.uid() = user_id);
```

### PowerSync Sync Rules (`sync-rules.yaml` addition)

```yaml
- table: ingestion_jobs
  parameters:
    - name: user_id
      value: token_parameters.user_id
  where: user_id = :user_id
```

### Local SQLite Migration (Cayenne app)

```sql
-- migrations/006_ingestion_jobs.sql
create table if not exists ingestion_jobs (
    id              text primary key,
    user_id         text not null,
    status          text not null,
    stage           text not null,
    progress_pct    integer not null,
    recipe_count    integer not null,
    source_hint     text,
    error_message   text,
    created_at      text not null,
    updated_at      text not null
);
```

### API Observer Implementation

```python
# adapters/api.py
def make_supabase_observer(job_id: str, supabase_client) -> Callable:
    def observer(fsm: ExtractionFSM) -> None:
        status = "running"
        if fsm.state == ExtractionState.DONE:
            status = "done"
        elif fsm.state == ExtractionState.ERROR:
            status = "error"
        supabase_client.table("ingestion_jobs").update({
            "status": status,
            "stage": fsm.state.name,
            "progress_pct": fsm.progress,
            "recipe_count": fsm.recipe_count,
            "error_message": fsm.error_message,
            "updated_at": datetime.utcnow().isoformat(),
        }).eq("id", job_id).execute()
    return observer
```

### Cayenne App — `useIngestionJobs` Hook

```typescript
// src/hooks/useIngestionJobs.ts
export function useIngestionJobs(): IngestionJobRow[] {
  // Queries local SQLite via PowerSync — zero network calls
  return usePowerSyncQuery<IngestionJobRow>(
    "SELECT * FROM ingestion_jobs ORDER BY created_at DESC LIMIT 20"
  );
}
```

The Library screen shows a dismissible banner for any job with `status = 'running'`, and a success/error toast when `status` transitions to `done` or `error`.

## 13. Recipe Edits and Regeneration

Spec: `docs/superpowers/specs/2026-09-07-recipe-edit-philosophy-design.md`.

The client edits **raw** columns only (`title`, `ingredient_lines`, `direction_steps`, metadata) and bumps `body_rev` on free-text changes. The server is the sole writer of **derived** columns (`structured_ingredients`, `tokenized_directions`, `embedding`, `derived_rev`). A recipe is stale when `derived_rev < body_rev`; stale rows are the queue.

| Module | Role |
|--------|------|
| `core/durations.py` | Deterministic prep/cook/servings parser. Shares `tests/fixtures/duration_cases.json` with the Cayenne TypeScript parser. |
| `core/servings.py` | Pure: classifies a yield as stated, counted, the bake itself or none, and composes that with the tin table and the model's estimate into `base_servings` and `servings_source` (stated, counted, tin, estimated). A yield in a container or volume (`CONTAINER_NOUNS`: jars, bottles, pots, tubs, cups, pints, quarts, gallons, litres, ml, fl oz) keeps its own count and unit and is `counted`, never sent to the tins or the model (D52, 9.17.1). Shares `tests/fixtures/servings_source_cases.json` with the Cayenne TypeScript twin. |
| `core/tin_servings.py` | The tin table (`HINT_TINS`, equal to `tests/fixtures/hint_tins.json`): serving footprints per tin, first matching rule wins; `estimate_from_tins`. |
| `core/regen.py` | Pure: REFINE input from a row, write-back payload, raw lines from derived data. |
| `adapters/regen_worker.py` | `RegenWorker.run_once()`: `claim_stale_recipes` RPC → the claim's `language` and `region` as one `Convention`, which REFINE and the carried facts read figures under (a claim with no language is a failure, before any call) → REFINE → EMBED → `update … where id = ? and body_rev = ?`. Failures via `regen_failed` RPC. `run_workers()` is the shared poll loop. |
| `adapters/recat_worker.py` | `RecatWorker.run_once()`: one pending `ingestion_jobs` row with `kind = 'recategorize'` → batches of 10 recipes → `categorize_batch` (with `build_categorize_batch_prompt()`) → additive junction upserts. |
| `core/stored_facts.py` | `ask_lines`: the one call that asks the AI's measure facts. REFINE's frame, with the measure rules REFINE's own ask leaves out, asked of stored lines, at most twenty to a call, each answer matched to its line by the line's text. The facts worker and `scripts/measure_benchmark.py` share it. |
| `adapters/facts_worker.py` | `FactsWorker.run_once()`: `claim_due_facts` RPC, whose `language` and `region` the lines are read under → `ask_lines` for the lines with an amount and no answer (never a blank line, nor one over 2,000 characters) → an update of their null fields alone, guarded by `body_rev`, `derived_rev`, `facts_due` and the claim. It adds no second measure, which code settled before the line was stored; an answer fills `also_each` only beside a stored `also_amount` and `also_unit` that have none. A batch's answers are written before the next batch is asked; a batch with none is not written on its own. A line is left out of a reply that reads when no row repeats its text, so also when the reply has no rows. One that a batch's ask and its one re-ask both leave out is given up: settled with no AI facts, its `measure_food` stored empty, which a reader takes as none and is never due, as when an answer names no food. A call that fails, or a reply that cannot be read, settles nothing: the row is held for a day (the quota and a cancel release it), through the `facts_failed` RPC where the call raised. So the lines the model skips cost a recipe at most two calls for each batch of up to twenty due lines, once (45 lines are at most 6 calls), and a batch whose call fails or whose reply cannot be read costs at most two calls a day while that lasts. A paused owner's row is passed over; the per-user import cap counts recipes imported, so it bounds an import's calls and covers no restore and no regeneration (`adapters/ai_gate.py`). Its calls are recorded under the action `facts`. Every recipe with a line due is queued by what writes its lines: `_recipe_row` for a new import and a restore alike, `build_update` for a regeneration, whose lines have no AI facts (it also clears `facts_claimed_at`, which voids a claim on the old lines), and `copy_shared_item`, which carries `facts_due` to a shared copy, asked, and paid for, under the recipient. One recipe is claimed at each poll, so about ten seconds each: a long import waits, with regenerations and embeddings in the same rounds. |
| `adapters/delivery_worker.py` | Runs only with `DELIVERY_WORKER_ENABLED=1` beside `REGEN_WORKER_ENABLED=1`. `DeliveryWorker.run_once()`: `claim_deliveries` RPC, up to five pending `recipe_originals` rows, two at a time → for each, before anything is paid for: a changed master is reported (`deliver_recipe` with no text), a language outside `TRANSLATABLE`, an original the numbers check cannot read or doubts (`read_side`) or an owner with no slot left stops the delivery (`delivery_failed`; a `delivery_free` row is not asked), a paused owner's row waits out its lease (`delivery_release`), and a claim too old for one more call (its age, `HTTP_TIMEOUT_SECS` and a minute's margin past the lease) is left to it → `translate_recipe`, recorded under the action `translate` → `numbers_refused`, the original read under its language and region, the translation under the target language alone → `deliver_recipe`, which spends the slot only on a text that lands. A service that still will not answer when the back-off gives up (`ModelUnavailableError`: a 5xx, a rate limit that is not the daily quota) counts none, and its lease is left to lapse. A timeout, another 4xx, a malformed reply, a refused translation and an error from `deliver_recipe` each count a try, and the third stops the delivery; an error of any other kind counts one too, then propagates. The quota and a cancel release the claim, count none and end the poll. A database that cannot be reached is an outage: it propagates, and the lease brings the row back. One row's error never stops the batch's others. Its logs hold no recipe text: an error is its type, its causes' types, their SQLSTATEs and where it was raised (`adapters/error_log.py`), as in `run_workers`' own log. |
| `adapters/translate_api.py` | `build_router(verify, gate, service_client)`: `POST /recipes/{id}/translate`, the cook's Translate again. `AiGate.check(sub, limit="translate")` first (503 paused; 429 with `Retry-After` past 10 an hour or 30 a day), then one call of `translate_again(p_caller, p_id)`, the caller taken from the token. It answers `queued`, `changed`, `no_allowance` or `refused`; `not_found` is a 404 and any other answer, or a database error, a 503. `TranslationCount` is the answer of the two counts a copy asks first, `POST /shares/{id}/translation-count` (`share_translation_count`) and `GET /household/recipes/{id}/translation-count` (`household_translation_count`): `needs_translation` (at most: the database counts a recipe in a language outside the translatable list too), `slots`, and `slots_left` as the database gives it (null for an exempt account, 0 for one with no allowance row). None of the three logs a database error's message, only its type and SQLSTATE. |

Workers start from the FastAPI lifespan when `REGEN_WORKER_ENABLED=1` and the service-role Supabase client is configured; the delivery worker only when `DELIVERY_WORKER_ENABLED=1` as well (off by default, and the start-up log says which). Poll every 10 s; regen and delivery concurrency 2.

> **⚠️ Migration 013 is a deploy blocker, not a worker prerequisite.** `write_recipe_to_supabase` writes `ingredient_lines`, `direction_steps`, `body_rev`, `derived_rev`, `amount_overrides`, `servings_source` and the nine duration/servings columns on **every** INSERT, unconditionally and behind no feature flag (`io/writers/supabase.py`). Against a pre-013 schema PostgREST rejects the row with `PGRST204` and ingest raises `RuntimeError` — **every ingest fails, for every user, on every path**, whether or not `REGEN_WORKER_ENABLED` is set. Apply Cayenne migration 013 (`recipe_edit_columns`) before deploying this version. `servings_source` is the same kind of blocker: apply the scale-sheet PR A migration (`20261017090000_servings_source.sql`, Cayenne #328) first, or every ingest fails the same way. So is `facts_due`, with `facts_claimed_at` on every regeneration (`20261201010000_measure_facts_queue.sql`). So is `20261221120000_recipe_originals.sql`: every import writes its recipe and original through `write_recipe` (without that function every import fails at the write), every import reads its owner's `profiles.base_language`, the AI gate reads `ai_allowance`'s computed `allowance_left` (without it all AI work is refused as paused), and both claims must return `language` and `region`. Migration 014 (`regen_rpcs`) is required in addition before setting `REGEN_WORKER_ENABLED=1`, because `claim_stale_recipes` and `regen_failed` do not exist without it; their required semantics are recorded in `docs/sql/regen-rpcs.md`. The facts worker's `claim_due_facts` and `facts_failed` come with `20261201010000_measure_facts_queue.sql`. The delivery worker's `claim_deliveries`, `delivery_release`, `delivery_failed` and `deliver_recipe`, and the usage log's `translate` action, come with `20261221120000_recipe_originals.sql`.

> **⚠️ Cayenne's `20261221200000_recipe_originals_complete.sql` is a deploy blocker too.** It brings `recipe_duplicate_of`, `share_translation_count`, `household_translation_count` and the `write_recipe` that takes `p_archive` and sets the original's `delivery_free` false itself (the version before it reads `delivery_free` from the archive, which RecipeParser never sends). It must be live before this version deploys. Without it every share item fails (the share worker asks `recipe_duplicate_of` before storing a picture), both translation-count endpoints answer 503, and a restore that carries an original fails on the original's `delivery_free` NOT NULL.

REFINE's `base_servings` is the model's estimate and is used only when the yield text and the tins give nothing; at ingest `servings_source` records how the base was reached. Both are discarded on regen, being user-owned after ingest, and REFINE returns no tags since 9.8.0, so a regen leaves a recipe's categories as they are. `amount_overrides` is emptied on every successful regen because the new structured entries reflect the rewritten lines.

Since 9.53.0 a line holds its measure facts. REFINE's prompt and schema did not change for them: asked in REFINE's own call, the rules cost REFINE its detected system (Cayenne's measure facts design, *Why REFINE does not ask*). `refine()` works out `also_*` from a line's words and stores no AI fact, even one the reply carries; the facts worker asks for those once the recipe is stored. `core/measure_facts.py` checks every answer against its own line before it is stored. The rules are in `config/architecture/ARCHITECTURE.md`, *Measure facts*.

## 14. Recipe Sharing

Spec: Cayenne's `docs/superpowers/specs/2026-09-30-recipe-sharing-design.md`. Plans: Cayenne's `docs/superpowers/plans/2026-09-30-recipe-sharing-database.md` (the database) and `…-recipe-sharing-recipeparser.md` (this side).

| Module | Role |
|--------|------|
| `adapters/shares_api.py` | `build_router(verify, service_client, limiter)`: `POST /shares/recipient`, `POST /shares`, `POST /shares/{id}/accept`, `/decline`, `/cancel`, and `POST /shares/{id}/translation-count` (`adapters/translate_api.py`). Each change is one call to a Cayenne `security definer` function executable by `service_role` only (`user_id_for_email`, `create_recipe_share`, `accept_recipe_share`, `close_recipe_share`); supabase-py cannot hold a transaction, so the function is the transaction. A refused transition reads the share once to answer 404 (not a party) or 409 (no longer pending). `RecipientCheckLimiter` holds D6's 20 lookups an hour per sender in memory. |
| `adapters/share_worker.py` | `ShareWorker.run_once()`: claims a `kind = 'share_accept'` job as `RecatWorker` claims a recategorise job (compare-and-swap; a `running` job untouched for `STALE_LEASE_MINUTES` is reclaimed). Then one item per poll: the picture read from the bucket and stored under `uuid5(SHARE_NAMESPACE, item id)`, unless `recipe_duplicate_of` finds the recipe already in the recipient's library (a copy received before, or their own come back unchanged), then `copy_shared_item`, retried once; an item that still fails becomes `failed` and the rest go on, its log naming the error's type and SQLSTATE, never its message. With no item left it calls `finish_recipe_share` and ends the job `done`. A database failure is raised, never turned into an `error` job, because that would leave the share in `accepting` for ever: `run_workers` counts the raised poll as idle and sleeps, the worker keeps the job and carries on at the next poll, and `/health`'s stamp for `ShareWorker` stops advancing while it fails. After a restart the lease brings the job back. The same poll runs `expire_recipe_shares` every 15 minutes and `purge_recipe_shares` daily. |

The job's `stage` stays `IDLE` until it ends: the stage check has no copying value, and the client follows the share's items, not the job.

---

## 15. AI Search (`POST /search/ask`)

Spec: Cayenne's Library AI search design (§7) and its Stage 3 plan. A cook's deeper search is answered by a Claude agent (`AI_SEARCH_MODEL`, `claude-opus-5-5`) that reads the cook's own library through SQL and two search functions. Nothing is stored server-side: the device holds the conversation (at most 6 turns) and sends every earlier turn back as `history` (0–5 turns, oldest first, each `{question, answer, chosen}`, where `chosen` is the alternative the cook was looking at). The previous release's `previous` (one turn, read as `history` with `chosen` 0; sending both is a 422) and `filters` are accepted transitionally until a later release removes them.

**The gate.** `search_api.build_router` refuses in this order, each an ordinary JSON error: 401 (token), 422 (body), 503 `Searching more deeply isn't available right now.` when either secret is missing (before any slot is spent), then `AiGate.check(sub, search=True)`: 503 while paused (exempt users excepted), 429 with `Retry-After` past 10 an hour or 30 a day (exempt users uncapped). The slot is spent there, immediately before the agent starts, and stays spent if the cook leaves. The `semantic_search` tool's Gemini call spends no `/embed` slot.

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
