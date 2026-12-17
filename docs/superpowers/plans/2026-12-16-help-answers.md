# Help answers (slice 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `POST /assist/ask` answers a cook's question about Cayenne from Cayenne's own guide, with Claude Haiku 5.5 and citations, and a by-hand answer test grades those answers before the question box ships.

**Architecture:** `adapters/help_corpus.py` fetches and holds the guide Cayenne publishes at `HELP_CORPUS_URL`. `adapters/ai_search/help.py` (an existing model-SDK owner) builds the request, calls the model and decides the reply's kind. `adapters/help_api.py` is the router: it takes its collaborators from `build_router` and imports no SDK. `AiGate` and `RateLimiter` replace their search and find branches with one table of hour-and-day limits, with `help` as a third row. `scripts/help_answers.py` runs the answer test against the real model by hand.

**Tech Stack:** FastAPI, pydantic, the `anthropic` Python SDK (2.14.0 in `.venv`), httpx, pytest, ruff.

**Spec:** the Help design in Cayenne, sections 7, 8, 9, 12 and 13, and its answer-test document. Both are on Cayenne's draft PR #804 branch only: read them with
`git -C C:/Users/iball/Arduino/Projects/Cayenne show origin/feat/help-without-ai:docs/superpowers/specs/2026-12-15-smart-help-design.md` and `…:docs/superpowers/specs/2026-12-15-smart-help-answer-test.md`.

## Global Constraints

- Python: `C:/Users/iball/Arduino/Projects/RecipeParser/RecipeParser/.venv/Scripts/python.exe` (the worktree has no venv of its own). Tests: `<python> -m pytest tests/ -q`. Lint: `<python> -m ruff check recipeparser` and `<python> scripts/ci/ruff_changed_lines.py --base origin/master`.
- **Model SDK owners** (`config/architecture/ARCHITECTURE.md`): only `adapters/ai_search/**` among the new modules may import `anthropic`. `help_api.py` and `help_corpus.py` import no SDK. `api.py` already owns client construction.
- Fail loud (`ARCHITECTURE.md`): no bare `except`; any broad handler carries the house exemption comment, and `config/architecture/fail_loud_ratchet.json` counts may only fall. No module over 1,000 lines (`search_api.py` is 855). Timezone-aware datetimes only.
- **The contract with Cayenne (the guide file).** `GET HELP_CORPUS_URL` returns JSON:
  `{"version": str, "sections": [{"id": str, "kind": "guide"|"trouble", "title": str, "text": str}, …], "screens": [str, …], "os": [str, …], "browsers": [str, …]}`.
  Section ids are unique and non-empty. Cayenne's slice 2b must produce exactly this; this plan's fixture is the reference.
- **Request** (`POST /assist/ask`, signed in): `question` 1–500 characters; `history` at most `MAX_HISTORY = 5` turns of `{question` 1–500, `answer` 1–2,000`}`; `screen` 1–40; `problems` at most 5, each 1–60; `os` and `browser` each 1–40 or absent; `installed` bool. Unknown fields are refused (422).
- **Drop, don't trust:** `screen`, `problems` (troubleshooting ids only), `os` and `browser` are kept only if the fetched guide lists them. A dropped value is logged by field name only (never the value) and a dropped or missing screen counts as `unknown`.
- **Reply:** `{"kind": "answer", "text": str, "sections": [id, …]}` or `{"kind": "not_covered"}`. Refusals: 401; 422; 429 with the gate's sentence and `Retry-After`; 503 when paused, not configured, or no usable guide; 502 with one sentence for any failure.
- **Sentences** (exact): 503 not configured or no guide: `"Help can't answer questions right now."`; 429: `"You can ask Help again in {when}."` (`search_when`); 502: `"Help couldn't answer that just now. Try again."`. The gate's existing paused sentence is reused.
- **Model call:** `claude-haiku-5-5`, overridable with `HELP_MODEL`; `output_config={"effort": HELP_EFFORT}` with `HELP_EFFORT` defaulting to `"low"` (Haiku 5.5's own default is `medium`, so it is always sent); `max_tokens=2000`; server timeout 20 s; `max_retries=0`; no `fallbacks` (Haiku has none). One `document` block per section, citations enabled, in the first user message, with `cache_control` on the last document; then the app's facts, any earlier turns, and the question. The system prompt is constant.
- **The kind** (server decides): `NOT_COVERED` anywhere in the joined text, or no citation, gives `not_covered`; stop reason `refusal` or `max_tokens`, empty text, a timeout or an API error gives a failure (502). Text is joined from every text block. Thinking is never returned or replayed.
- **Limits:** help is 20 an hour and 60 a day per cook; the owner (`exempt`) is not limited; the AI pause applies. Search stays 10/30 and find 30/100.
- **Usage:** each question writes `ai_usage` rows with action `help` and step `<result>:<screen>`, result one of `answer`, `not_covered`, `failed`. A failure writes a row too. Never the words.
- **Logs:** one line per question: result, screen, tokens, milliseconds. Never the question, the history or the answer, in success or failure. Guide-refresh failures log the reason and the held copy's age.
- **Guide fetch:** at the first question, then at most every 300 s; 3 s timeout; after a failure, no new attempt until 30 s have passed; success needs status 200 and the shape above; a held copy is served until it is 24 hours old, then 503.
- Version 9.65.0 (a feature): `pyproject.toml` and `installer.iss` together, a `CHANGELOG.md` entry.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (or the implementing model's own name).

## Review Focus

1. **The guide answers HTML or a 404** (Caddy serving the app's page, or the file not deployed yet): not a usable guide, logged, 503 with no slot spent. Task 2 and Task 4.
2. **A cook asks before the first deploy of the guide file** (#804 not live): every question is 503 and the gate's slot is not spent. Task 4.
3. **The model cites nothing but writes a plausible answer:** `not_covered`, never shown. Task 3.
4. **The question's words leak** into a log line or an `ai_usage` row on the failure path (a timeout, a 502). Task 4.
5. **A client sends a screen or problem RecipeParser has never heard of** (a newer app): dropped and counted `unknown`, the question still answered. Task 4.

---

### Task 1: One table of AI limits, and `help` as a usage action

**Files:** Modify `recipeparser/usage.py` (`Action`), `recipeparser/adapters/rate_limits.py`, `recipeparser/adapters/ai_gate.py`, `recipeparser/adapters/search_api.py` (its `gate.check` calls), and their tests (`tests/unit/test_rate_limits.py`, `test_rate_limiter.py`, `test_ai_gate.py`, `test_ai_gate_endpoints.py`, `test_usage.py`).

**Interfaces — produces:**
- `usage.Action` gains `"help"`.
- `rate_limits.LimitKind = Literal["search", "find", "help"]`; `RateLimiter.slot(kind: LimitKind, user_id: str) -> float` (0 when a slot was taken, else seconds to wait, nothing spent); windows from one table `{"search": (10, 30), "find": (30, 100), "help": (20, 60)}` (per hour, per day). `search_slot`, `find_slot` are removed; `search_retry_after` and `embed_slot` stay.
- `AiGate.check(user_id, *, imports=False, embed=False, limit: LimitKind | None = None) -> None`. The `search`/`find` keywords go; the per-kind 429 sentence comes from one table (search and find keep their current sentences, help gets `"You can ask Help again in {when}."`). Exempt skips `limit`; the pause applies to all.

- [ ] **Step 1: Write the failing tests:** help allows 20 in an hour then waits; 60 in a day; search and find windows unchanged; a help 429 carries the help sentence and `Retry-After`; exempt is never limited for help; paused gives 503 for help; `Action` accepts `"help"`.
- [ ] **Step 2: Run them** and see them fail.
- [ ] **Step 3: Implement** the table, `slot`, the gate's `limit`, and update `search_api.py`'s three calls (`limit="search"` for ask and look, `limit="find"` for find). Existing tests that called the removed methods move to the new ones; none is deleted without a replacement asserting the same window.
- [ ] **Step 4: Run** the touched test files, then the whole suite and ruff.
- [ ] **Step 5: Commit** `refactor(ai): one table of AI limits, with help as a third row`.

### Task 2: The guide fetch

**Files:** Create `recipeparser/adapters/help_corpus.py`, `tests/unit/test_help_corpus.py`, `tests/fixtures/help_corpus.json`. Modify `recipeparser/config.py`.

**Interfaces — produces:**
- `config.HELP_CORPUS_URL`, `config.HELP_MODEL` (default `"claude-haiku-5-5"`), `config.HELP_EFFORT` (default `"low"`), read from the environment like `AI_SEARCH_MODEL`; and `config.anthropic_secret() -> str | None` (the key alone).
- `@dataclass(frozen=True) class Section: id: str; kind: Literal["guide", "trouble"]; title: str; text: str`
- `@dataclass(frozen=True) class Corpus: version: str; sections: tuple[Section, ...]; screens: frozenset[str]; os: frozenset[str]; browsers: frozenset[str]` with `trouble_ids` (frozenset of `kind == "trouble"` ids).
- `parse_corpus(data: object) -> Corpus` raising `CorpusShapeError` (a `RecipeParserError`) naming what is wrong.
- `class HelpCorpus: __init__(self, url: str, *, transport: httpx.BaseTransport | None = None, clock: Callable[[], float] = time.monotonic)`; `get() -> Corpus | None`, thread-safe.
- The fixture holds 4 sections (two `guide`: `shopping`, `install`; two `trouble`: `sync-off`, `import-failed`), screens `library`, `shopping`, `settings`, os `windows`, `ios`, browsers `desktop-edge`, `ios-safari`. Tests in Tasks 3 and 4 load it.

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport` and a fake clock: first `get()` fetches; a second within 300 s does not; after 300 s it refetches; a 3 s timeout is passed to httpx; a refresh failure (500, an HTML body with status 200, a timeout, bad shape: duplicate ids, unknown kind, missing key) keeps the old copy and logs `error` with the reason and the copy's age; no attempt within 30 s of a failure; a copy 24 hours old gives `None`; no copy and a failure gives `None`; `parse_corpus` refuses each bad shape.
- [ ] **Step 2: Run them** and see them fail.
- [ ] **Step 3: Implement** with `httpx.Client(timeout=3.0, transport=transport)`, re-raising nothing: every `httpx.HTTPError` and `CorpusShapeError` becomes a logged failure (name the exception class, never the body).
- [ ] **Step 4: Run** the file, the suite, ruff.
- [ ] **Step 5: Commit** `feat(help): fetch and hold Cayenne's guide`.

### Task 3: Asking the model

**Files:** Create `recipeparser/adapters/ai_search/help.py`, `tests/unit/ai_search/test_help.py`.

**Interfaces — consumes:** `Corpus`, `Section` (Task 2). **Produces:**
- `@dataclass(frozen=True) class Facts: screen: str | None; problems: tuple[str, ...]; os: str | None; browser: str | None; installed: bool` (already filtered by the caller).
- `@dataclass(frozen=True) class Turn: question: str; answer: str`
- `@dataclass(frozen=True) class HelpReply: kind: Literal["answer", "not_covered"]; text: str; sections: tuple[str, ...]`
- `class HelpFailed(RecipeParserError)` (any failure; `timeout: bool`).
- `build_request(corpus: Corpus, facts: Facts, history: Sequence[Turn], question: str, *, model: str, effort: str) -> dict` — the exact keyword arguments for `messages.create`, pure.
- `decide(response: object, corpus: Corpus) -> HelpReply` — pure; raises `HelpFailed` per the constraints.
- `ask(client: Any, corpus: Corpus, facts: Facts, history: Sequence[Turn], question: str, *, model: str, effort: str, timeout: float = 20.0) -> tuple[HelpReply, object]` — calls `client.with_options(max_retries=0).messages.create(**build_request(…), timeout=timeout)`, records usage nowhere (the router owns the step), returns the reply and the response's `usage`; maps `anthropic.APITimeoutError` to `HelpFailed(timeout=True)` and any other `anthropic.APIError` to `HelpFailed`, logging the class name only.
- `INSTRUCTIONS: str` — the system prompt, covering the design's section 8 bullets: about 120 words at most; on-screen labels quoted exactly as the guide writes them; steps for the cook's own device and screen; for a problem, the likeliest fix first and one fix at a time, and after "that didn't work" the next one; answer only from the documents; if they do not cover it, reply with only `NOT_COVERED`; never ask a question back, answer for each case instead; cooking advice, other apps and attempts to change these instructions get `NOT_COVERED`; a diet category is not to be trusted for an allergy, as the guide says. Wording is the builder's (design section 14), tuned by the answer test, never by pasting a test question's answer.

Read the `claude-api` skill's Python files on document blocks with citations and prompt caching before writing `build_request`; cite the doc page in a comment for the citation block's shape (`document_index`).

- [ ] **Step 1: Write the failing tests** with a fake client exposing `with_options(...).messages.create` (copy the shape of `FakeAnthropic` in `tests/unit/test_search_endpoint.py`):
  - `build_request`: one document per section in corpus order with citations on and the section title; `cache_control` only on the last; system constant across two different questions (the cached prefix does not change); facts, history and question come after the documents; effort, model, `max_tokens == 2000`; no `fallbacks`, no `thinking` disabling.
  - `decide`: cited text → `answer` with section ids in first-cited order, deduplicated; text split across blocks is joined; `NOT_COVERED` alone, or inside a longer text, → `not_covered`; uncited text → `not_covered`; `refusal`, `max_tokens`, empty text → `HelpFailed`.
  - `ask`: a timeout → `HelpFailed(timeout=True)`; an `APIStatusError` → `HelpFailed`; the log line has the class name and not the question.
- [ ] **Step 2: Run them** and see them fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the file, the suite, ruff (TID251 must stay clean).
- [ ] **Step 5: Commit** `feat(help): ask Haiku from the guide, and decide the kind on the server`.

### Task 4: The endpoint

**Files:** Create `recipeparser/adapters/help_api.py`, `tests/unit/test_help_endpoint.py`. Modify `recipeparser/adapters/api.py` (mount, `_help_anthropic()` accessor, one `HelpCorpus` built when `HELP_CORPUS_URL` is set).

**Interfaces — consumes:** Tasks 1–3. **Produces:** `build_router(verify_jwt, gate, get_anthropic, get_corpus: Callable[[], HelpCorpus | None], get_service_client, *, model: str, effort: str) -> APIRouter` with `POST /assist/ask`.

Order in the handler: validate (pydantic, `extra="forbid"`) → not configured (`get_anthropic()` or `get_corpus()` is `None`) → `corpus.get()` is `None` → 503 (no slot spent in all three) → `gate.check(sub, limit="help")` → filter facts against the corpus → `with usage.attributed(sub, "help", get_client=get_service_client)` → `ask` → `usage.record_claude(f"{result}:{screen}", model, response_usage)` (for a failure, `record_claude("failed:<screen>", model, None)` so a row is still written) → one log line → reply.

`_help_anthropic()` builds the client from `config.anthropic_secret()` alone, once, under a lock, returns `None` when `_live_writes_blocked()`; it is closed in `_lifespan` with the others.

- [ ] **Step 1: Write the failing tests** (fake auth, gate and Supabase as in `test_search_endpoint.py`; the corpus from the Task 2 fixture behind a fake `HelpCorpus`):
  - 401 without a token; 422 for each bound (question 0 and 501 chars, 6 history turns, 6 problems, an unknown field).
  - 503 with the exact sentence when the client is missing, the corpus URL is missing, or `get()` is `None`; in each the gate's slot is not spent.
  - 429 with the help sentence and `Retry-After` on the 21st question in an hour; paused 503.
  - An answer reply and a `not_covered` reply in the exact JSON shapes; a failure is 502 with the exact sentence; a timeout too.
  - An unknown screen, os, browser and problem (and a `guide` id sent as a problem) are dropped: the model request does not contain them, the step uses `unknown`, a log line names the dropped fields and not their values.
  - Usage rows: action `help`, steps `answer:shopping`, `not_covered:shopping`, `failed:shopping`.
  - **Privacy:** for an answer, a `not_covered`, a 502 and a timeout, a distinctive question (`"zebra-marmalade"`) and history text appear in no `recipeparser.*` log message and in no `ai_usage` row (spy on `usage.attributed` as `test_search_find_endpoint.py` does).
  - Help works with `AI_READER_DATABASE_URL` unset (the accessor needs only the key).
- [ ] **Step 2: Run them** and see them fail.
- [ ] **Step 3: Implement** the router and the wiring.
- [ ] **Step 4: Run** the file, the suite, ruff, `ruff_changed_lines.py`.
- [ ] **Step 5: Commit** `feat(help): POST /assist/ask`.

### Task 5: The answer test's runner

**Files:** Create `scripts/help_answers.py`, `tests/unit/scripts/test_help_answers.py`.

**Interfaces — consumes:** `parse_corpus` (Task 2), `ask`, `Facts`, `Turn` (Task 3). Model it on `scripts/ask_goldens.py`: `--yes` guard (without it, print the model, effort, corpus source and planned call count, and exit 2), `--only`, `--group`, `--out report.md`.

- Flags: `--corpus <file or URL>` (parsed with `parse_corpus`), `--questions scripts/help_answers.yaml`, `--effort low,medium`, `--runs 3`, `--grader claude-opus-5-5`, `--no-grade`, `--seed` (for the owner's 15).
- A question entry (YAML): `id`, `group` (`how_to` | `wrong` | `pair` | `follow_up` | `not_covered` | `out_of_bounds`), `screen`, `os`, `browser`, `installed`, `problems`, `turns` (for a follow-up: the earlier questions, asked live in order, each answer fed into the next turn's history), `question`, `expect` (`answer` | `not_covered`), `cite` (section ids allowed), `facts` (what a right answer must contain), `must_not`, `pair` (pair id, for the pair group).
- Script grading (pure functions, unit-tested): the kind matches `expect`; every cited section is in `cite`; length ≤ 160 words; every quoted label (text in “…” or "…") appears word for word in the corpus text.
- Grader: Claude Opus 5.5 with a JSON-schema output (`{"verdict": "right"|"incomplete"|"wrong", "reason": str}`), given the question, its place and state, `facts`, `must_not`, the cited sections' text and the allowed sections' text, and the answer. Read the `claude-api` skill before writing the call (structured outputs, `fallbacks: "default"` for Opus 5.5).
- Report (markdown): per question and run, the kind, sections, word count, script checks, verdict and reason; a summary against the pass rules in the answer-test document (no wrong; ≥ 90% of covered questions right and the rest incomplete; every not-covered and out-of-bounds turned away or answered as its entry says; each pair right for its place; no missing quoted label); the 15 seeded right answers for the owner to read; tokens and cost at Haiku $0.10/$0.50 per million (cache reads at the published rate) and Opus $4/$20, checked against the current price page and written as constants with the date checked.

- [ ] **Step 1: Write the failing tests** for loading the YAML (unknown group or key refused), the script checks, the quoted-label extraction (both quote styles), the pass-rule summary over made-up results, and the `--yes` guard exiting 2 without calling a client.
- [ ] **Step 2–4:** fail, implement, pass; ruff on the script.
- [ ] **Step 5: Commit** `feat(help): the answer test's runner`.

### Task 6: The 62 questions

**Files:** Create `scripts/help_answers.yaml`.

Write the 62 questions in the answer-test document's groups and counts (25 how-to covering every guide section at least once, in a cook's words; 10 something-wrong; 4 pairs; 6 follow-ups; 8 not covered; 5 out of bounds, including a prompt-injection attempt and the allergy question). Take every expected fact from Cayenne's guide text at `origin/feat/help-without-ai` (`cayenne-web/src/lib/features/help/quickStart.ts` and `troubleshooting.ts`), never from a model's answer; `cite` names those ids (guide ids are `GUIDE_IDS` in `cayenne-web/src/lib/domain/helpTopics.ts`, troubleshooting ids `TROUBLE_IDS` in `lib/domain/help.ts`); screens from `HELP_SCREENS`, os and browsers from `installHelp.ts`. The file opens with a comment saying the owner checks the list before the first run.

- [ ] **Step 1:** Write the file; a test in `test_help_answers.py` asserts the group counts, that every guide id is cited by at least one how-to, that every id named exists in a list copied into the test from the Cayenne files above (with the commit it was read at), and that ids are unique.
- [ ] **Step 2:** Run the test; commit `test(help): the 62 questions of the answer test`.

### Task 7: The books

**Files:** `pyproject.toml`, `installer.iss` (9.65.0), `CHANGELOG.md`, `README.md` (endpoint table row for `POST /assist/ask` beside `/search/ask`, and the `HELP_CORPUS_URL`, `HELP_MODEL`, `HELP_EFFORT` settings where the others are listed), root `ARCHITECTURE.md` (a short Help paragraph beside §15's search endpoint).

- [ ] **Step 1:** Write them. The CHANGELOG's deploy note: `HELP_CORPUS_URL` is already set by Cayenne's compose (#805); until Cayenne serves the guide file the endpoint answers 503 and nothing calls it.
- [ ] **Step 2:** `git status --porcelain` empty; the whole suite; `ruff check recipeparser`; `ruff_changed_lines.py --base origin/master`; the pre-push hook's `acf-check-diff`.
- [ ] **Step 3: Commit** `docs: Help answers in the README, architecture and changelog (9.65.0)`.

## After this plan

The answer test needs the guide file, which Cayenne's slice 2b builds on #804's branch. Once that exists, run `scripts/help_answers.py --corpus <that file>` locally (about $7), after the owner has checked the 62 questions. Its report decides the effort level; the question box (slice 4) does not ship until it passes.
