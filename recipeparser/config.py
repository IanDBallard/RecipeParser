"""
Central configuration constants for the recipeparser package.

All tuneable values live here so that CLI arguments, environment variable
overrides, or future config-file loading only need to touch one place.
"""
import os
from typing import Optional

# ---------------------------------------------------------------------------
# EPUB / chunking
# ---------------------------------------------------------------------------

# Images smaller than this are treated as decorative separators/icons.
# Real recipe photos are consistently >= 20 KB; separators are typically 2-14 KB.
MIN_PHOTO_BYTES: int = 20_000

# A book image that decodes is kept as a photograph only when it looks like one
# (book_images.photo_refusal, Fix Roadmap F-203). Byte size alone let through a
# blank white page crop and a black ornament, both well over MIN_PHOTO_BYTES.
# The shortest edge a photo of a dish has: a spacer, a bullet or a rule is
# smaller. Cayenne draws a thumbnail at 44-160 px, so 100 is still a picture;
# larger ornaments are left to the line-art test below.
MIN_PHOTO_EDGE_PX: int = 100
# Wider than this (either way round) is a rule, a banner or a border strip.
MAX_PHOTO_ASPECT: float = 4.0
# Luminance standard deviation (0-255, at 64 px) below which an image is a flat
# field: a blank page, a solid block, a paper texture (0-1 measured). Photographs
# measured 12-71, the lowest a dark, narrow-range one (the moon); 6 leaves margin.
MIN_PHOTO_CONTRAST: float = 6.0
# Line art (an ink ornament, a silhouette, a block of text) is ink on paper: at
# least LINE_ART_EXTREMES_SHARE of it in the darkest or lightest quarter of
# luminance, AND at least LINE_ART_TOP_TWO_SHARE in its two commonest colours,
# AND fewer than MIN_PHOTO_COLOURS colours. Measured 2026-10-02 at 64 px and 8
# levels a channel: a black spiky ornament 0.92 / 0.88 / 8; a block of text
# 0.96 / 0.96 / 3; colour photos 0.05-0.64 / 0.15-0.37 / 35-80; black-and-white
# photos 0.01-0.57, the narrow-range ones (grass, gravel, a clock) at most 0.25;
# a cup of coffee small on a white page 0.91 / 0.89 / 26, kept by its colours.
# A coloured ornament (red on white, 0.77) is NOT caught: red is not ink-dark.
LINE_ART_EXTREMES_SHARE: float = 0.9
LINE_ART_TOP_TWO_SHARE: float = 0.8
MIN_PHOTO_COLOURS: int = 12

# Maximum characters per text chunk sent to the LLM.
# GEMINI_MODEL has a large context window, but very long chapters inflate
# latency. ~30 k chars ≈ ~7-8 k tokens.
MAX_CHUNK_CHARS: int = 30_000
# A text over that is read in parts, each with this much of its neighbours' text on both sides, so that a recipe a
# cut falls in is whole in the part it stands in (#337). Half the recipes of the book it was
# reported on are under 2,800 characters, and the longest is 8,700. One over about 6,000 can still
# be cut, though seldom. A quarter of MAX_CHUNK_CHARS is the most a margin can be.
CHUNK_MARGIN_CHARS: int = 7_500

# A non-recipe "image-only" chunk is injected as a HERO IMAGE breadcrumb into
# the following chunk only when its non-image text is shorter than this.
HERO_INJECT_MAX_STUB_CHARS: int = 120

# ---------------------------------------------------------------------------
# Gemini API
# ---------------------------------------------------------------------------

# The generation model behind every extraction, refinement, categorisation,
# TOC and vision-OCR call. gemini-2.5-flash retires 2026-10-16; this points
# at its GA successor. Override with GEMINI_MODEL to test another model
# without a code change.
#
# This tier is kept knowingly, and it costs tagging accuracy (Cayenne Fix
# Roadmap F-205, ruled 2026-10-03). Measured on 2026-10-03 over 14 recipes
# through the real refine path, five runs each, while refine still asked for
# temperature 0.1 -- before #100 (2026-10-06) stopped sending sampling
# parameters -- so the figures describe the old sampling. Every call now runs
# at the model's default sampling: Google deprecated temperature, top_p, top_k
# and thinking_budget, and gemini._finalize_config refuses them. These rules score 147/160 here (133/160 before
# 9.6.4's empty-axis rule), against 89/96 on gemini-3.5-flash and 96/96 on
# gemini-3.8-flash. The failure is always the same move -- the model reaches for
# the nearest ingredient when an axis would otherwise be empty -- and what
# survives 9.6.4 is gnocchi and cakes taking Egg for eggs in the mixture, plus a
# chicken-stock minestrone calling itself Vegetarian in three runs of five.
# Prompt wording cannot close it at this tier: four other wordings were tried and
# each cost a case that had been passing. ARCHITECTURE.md (section 8) has the
# detail. Do NOT move this to gemini-3.5-flash-lite: it returned no usable
# refinement in 42 of 42 runs.
GEMINI_MODEL: str = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")

# The embedding model behind /embed and the recipe-embedding pipeline stage.
# Not implicated in gemini-2.5-flash's retirement — tracked separately.
GEMINI_EMBEDDING_MODEL: str = os.environ.get(
    "GEMINI_EMBEDDING_MODEL", "models/gemini-embedding-001"
)

# The image model behind POST /recipes/{id}/image/generate (AI recipe picture,
# design 2026-09-28, D8). Nano Banana 3 (stable, released 2026-12-08): half the
# price of gemini-3.1-flash-image (Nano Banana 2) per 1K image, $0.0336 against
# $0.067. Called through the Interactions API (core/picture_gen.py), so an
# override must be a model that API serves, as gemini-3.1-flash-image is.
GEMINI_IMAGE_MODEL: str = os.environ.get("GEMINI_IMAGE_MODEL", "gemini-nano-banana-3")

# The model asked whether a picture an import would store is food (Cayenne F-209,
# core/picture_check.py): one small image at low media resolution and a one-word typed
# answer, so the cheapest tier is enough. Override with GEMINI_FOOD_CHECK_MODEL.
GEMINI_FOOD_CHECK_MODEL: str = os.environ.get("GEMINI_FOOD_CHECK_MODEL", GEMINI_MODEL)

# The food check's own bound, in seconds. It runs inside an import, once per picture; one
# that has not answered in this long keeps the picture unchecked rather than hold the job.
FOOD_CHECK_TIMEOUT_SECS: int = 20

# The picture call's own bound, in seconds. A cook is waiting on it, so it is
# far shorter than HTTP_TIMEOUT_SECS and is never retried.
PICTURE_TIMEOUT_SECS: int = 60

# A cook is waiting at Generate: one bounded call, not a long think. Applied as
# the HTTP timeout of the classify call (shopping design, Part 3 §2).
CLASSIFY_TIMEOUT_SECS: int = 60
# The second, small call about the doubtful lines of the first (Cayenne F-911): the cook is still
# waiting, and when it is slow the lines keep their own words instead.
CLASSIFY_REASK_TIMEOUT_SECS: int = 20

# The model behind POST /shopping/aisles (Cayenne "typed items get a section"): the
# Gemini Decisions API, launched 2026-11-11, which answers closed-set questions with
# calibrated probabilities in one forward pass and bills input tokens only. Typed items
# only; recipe ingredients stay on /shopping/classify, which also names foods and
# counts. Override with GEMINI_DECISION_MODEL.
GEMINI_DECISION_MODEL: str = os.environ.get("GEMINI_DECISION_MODEL", "gemini-decision-1")

# The Decisions endpoint. It is called over httpx rather than google-genai's
# client.decisions, which needs google-genai >= 3.2: that release requires pydantic
# >= 2.12.5 (pinned 2.11.9 here) and moves the SDK onto httpx2, so every route's
# `except httpx.TimeoutException` would stop matching. Override for a test server.
GEMINI_DECISIONS_URL: str = os.environ.get(
    "GEMINI_DECISIONS_URL", "https://generativelanguage.googleapis.com/v1beta/decisions"
)

# The aisles call runs in the background after a typed Add, so it may take longer than a
# cook would wait, but not forever. Applied as the HTTP timeout; never retried.
AISLES_TIMEOUT_SECS: int = 30

# Below this confidence (the calibrated probability of the winning aisle) a food is
# answered "other", where a typed item already sits. The Decisions docs give no universal
# threshold ("set thresholds using labeled examples"; their routing example is 0.7, where
# the fallback is a human). Here the fallback costs nothing - the item stays in Other and
# the shopper can move it - so 0.5 is used: the winner must be likelier than all eleven
# other aisles together. Override with AISLE_MIN_CONFIDENCE.
AISLE_MIN_CONFIDENCE: float = float(os.environ.get("AISLE_MIN_CONFIDENCE", "0.5"))

# How many matches of the table's English spelling and vocabulary evidence a country needs
# before a recipe's own text names it (regional ingredients slice 2 spec, "Recognising a
# line", step 3): one word is too little to go on. Override with REGION_MIN_TEXT_VOTES.
REGION_MIN_TEXT_VOTES: int = int(os.environ.get("REGION_MIN_TEXT_VOTES", "2"))

# The region step's Decisions call (core.region.classify). Below this confidence a line's
# food and the source country are taken as unsettled, which changes nothing: the winner must
# be likelier than all the other options together. Override with REGION_MIN_CONFIDENCE.
REGION_MIN_CONFIDENCE: float = float(os.environ.get("REGION_MIN_CONFIDENCE", "0.5"))

# The same call's HTTP timeout in seconds; never retried. Override with REGION_TIMEOUT_SECS.
REGION_TIMEOUT_SECS: float = float(os.environ.get("REGION_TIMEOUT_SECS", "20"))

# The Role judge (core.roles) says a recipe is a Dish, a Component, or both: a role whose
# chance of yes reaches this counts. Even odds: the owner read a judged sample and accepted
# it with this threshold (2026-12-26). Override with ROLE_MIN_CHANCE.
ROLE_MIN_CHANCE: float = float(os.environ.get("ROLE_MIN_CHANCE", "0.5"))

# The judge's HTTP timeout in seconds, so a batch job never hangs on one request. Both callers
# (the TAG stage, scripts/judge_roles.py) try a request twice, so one that hangs costs double.
# Override with ROLES_TIMEOUT_SECS.
ROLES_TIMEOUT_SECS: float = float(os.environ.get("ROLES_TIMEOUT_SECS", "30"))

# Every call this package makes is a bounded extraction, refinement or
# classification task with one correct JSON (or plain-text) answer, not
# open-ended reasoning — thinking tokens buy nothing here and bill at the
# output rate. Defaults to "minimal" for Gemini 3; override with
# GEMINI_THINKING_LEVEL ('minimal', 'low', 'medium', 'high') to re-enable
# thinking for a specific investigation.
THINKING_LEVEL: str = os.environ.get("GEMINI_THINKING_LEVEL", "minimal")

# Per-call HTTP timeout passed to generate_content (seconds).
HTTP_TIMEOUT_SECS: int = 180

# Maximum retries on 429 / quota errors before giving up.
MAX_RETRIES: int = 5

# A reply that will not parse is not a rate-limit signal: the transport
# succeeded and the model simply returned truncated or malformed JSON. The
# 2026-09-04 import showed such replies parse cleanly when asked again, so a
# short, flat retry recovers them without adding the quota ladder's minutes to
# every bad chunk of a large import.
MAX_PARSE_RETRIES: int = 2
PARSE_RETRY_DELAY_SECS: float = 1.0

# The longest reply an extraction may write, in tokens. The model can fall into repeating itself: on
# 2026-12-29 one recipe of 685 tokens ran to the model's own limit of 65,520, and the cook waited two
# minutes for a reply that could not be parsed. The longest good reply of 4,851 was 9,119 tokens. The
# last try is sent without this limit, so a chunk that needs a longer reply gets one try at it.
EXTRACTION_MAX_OUTPUT_TOKENS: int = 16_384

# Initial exponential back-off delay (seconds); doubles after each retry,
# capped at BACKOFF_MAX_SECS.
BACKOFF_BASE_SECS: float = 2.0
BACKOFF_MAX_SECS: float = 120.0

# One slice of a daily-quota wait. job_signal.sleep of this length keeps the
# stall lease alive and lets a cancel land without sleeping until the reset.
QUOTA_WAIT_CHUNK_SECS: int = 30

# A transient server error (504 DEADLINE_EXCEEDED, 503, 500) is retried on the
# ladder above only while the call has spent less than this many seconds, waits
# included (Cayenne F-426). Each 504 came back after 35-45 s on 2026-10-18, so the
# five-retry ladder alone could hold one call for several minutes while the cook
# watched 0%. A rate-limit ladder is not cut short by this: a 429 says "later",
# not "never".
TRANSIENT_RETRY_BUDGET_SECS: float = 180.0

# The vision OCR call's own HTTP timeout (seconds): tighter than HTTP_TIMEOUT_SECS,
# because one page image that has not been read in this long is not going to be.
VISION_TIMEOUT_SECS: int = 90

# The longest edge, in pixels, of any image the vision OCR sends (Cayenne F-426).
# A phone photo is 3000x4000 already; the old 2x render made it 6000x8000 and a
# lossless PNG (144 MB decoded), which is what OOM-killed the API on 2026-10-18.
# 2000 px keeps cookbook body text legible to the model.
VISION_MAX_EDGE_PX: int = 2000
# The JPEG quality a photo is re-encoded at once it is downscaled.
VISION_JPEG_QUALITY: int = 85

# ---------------------------------------------------------------------------
# Library AI search (Cayenne AI search §7)
# ---------------------------------------------------------------------------

# The model behind POST /search/ask. Override with AI_SEARCH_MODEL to try another.
AI_SEARCH_MODEL: str = os.environ.get("AI_SEARCH_MODEL", "claude-opus-5-5")

# The two secrets POST /search/ask needs, named here and read when the endpoint first runs (not
# at import), so a test can unset them. Without both, the endpoint answers 503. Never logged.
ANTHROPIC_API_KEY: str = "ANTHROPIC_API_KEY"
# A Supavisor pooler DSN that logs in as the ai_reader role, with its password.
AI_READER_DATABASE_URL: str = "AI_READER_DATABASE_URL"


def ai_search_secrets() -> Optional[tuple[str, str]]:
    """(Anthropic key, ai_reader DSN) from the environment, or None unless both are set."""
    key = os.environ.get(ANTHROPIC_API_KEY, "").strip()
    dsn = os.environ.get(AI_READER_DATABASE_URL, "").strip()
    return (key, dsn) if key and dsn else None


# ---------------------------------------------------------------------------
# Help answers (POST /assist/ask)
# ---------------------------------------------------------------------------

# Where Cayenne publishes its help guide as JSON. Unset means Help answers 503.
HELP_CORPUS_URL: str = os.environ.get("HELP_CORPUS_URL", "")
# The model behind POST /assist/ask, and its effort (Haiku 5.5's own default is medium, so it is always sent).
HELP_MODEL: str = os.environ.get("HELP_MODEL", "claude-haiku-5-5")
HELP_EFFORT: str = os.environ.get("HELP_EFFORT", "medium")


def anthropic_secret() -> Optional[str]:
    """The Anthropic key alone from the environment, stripped, or None when unset or blank."""
    return os.environ.get(ANTHROPIC_API_KEY, "").strip() or None


# ---------------------------------------------------------------------------
# Recipe variations (Cayenne recipe variations and the full recipe)
# ---------------------------------------------------------------------------

# The model behind POST /recipes/{id}/full-recipe. Override with FULL_RECIPE_MODEL to try another.
FULL_RECIPE_MODEL: str = os.environ.get("FULL_RECIPE_MODEL", "claude-opus-5-5")
# The bound on its one call, in seconds. Cayenne's client waits a little longer than this.
FULL_RECIPE_TIMEOUT_SECS: int = 120

# The finder that asks, after an import, whether each recipe is a variation of another. One request's
# HTTP timeout in seconds. Override with VARIATIONS_TIMEOUT_SECS.
VARIATIONS_TIMEOUT_SECS: float = float(os.environ.get("VARIATIONS_TIMEOUT_SECS", "30"))
# The bound on the finder's whole run after one import, in seconds: the next import waits for it. Nothing is
# begun after it, but a database call under way is waited for, and then the usage is written: with a database
# that hangs, about two of the timeouts below more. The gate's pause check has the usual, longer one.
VARIATIONS_TIME_SECS: float = 60.0
# How long the finder waits for one database call, in seconds, tried once. The library's own is 120, and it
# tries a read again.
VARIATIONS_DB_TIMEOUT_SECS: float = 10.0
# How many recipes it asks about at once.
VARIATIONS_WORKERS: int = 8
# The bound on the questions about place references after a poll that delivered translations, in seconds, shared by
# the poll's cooks. The next import waits for them, and so does every other background worker, the copying of shared
# recipes included. As above, a database call under way is waited for, and the gate's pause check has the usual,
# longer timeout.
REFERENCES_AFTER_DELIVERY_SECS: float = 30.0


# The Brave Search key behind a look's plain links (Cayenne AI search §11), read when first used.
# Without it a look shows no plain links and otherwise runs as before; it never 503s. Never logged.
BRAVE_SEARCH_API_KEY: str = "BRAVE_SEARCH_API_KEY"


def brave_secret() -> Optional[str]:
    """The Brave Search key from the environment, stripped, or None when unset or blank."""
    return os.environ.get(BRAVE_SEARCH_API_KEY, "").strip() or None


# ---------------------------------------------------------------------------
# Pipeline concurrency
# ---------------------------------------------------------------------------

# Maximum Gemini API calls in-flight at once (default when not overridden by CLI/GUI).
# Gemini free tier = 5 requests per minute; use 1 and spacing (below) to stay under.
MAX_CONCURRENT_API_CALLS: int = 1

# Hard cap on concurrency (--concurrency and GUI are clamped to this).
# Google docs cite rate limits (RPM) rather than a concurrency number; 10 is a
# conservative per-key ceiling to stay within typical RPM.
MAX_CONCURRENT_CAP: int = 10

# When rpm is not set and concurrency is 1, wait this long between requests
# to stay under free-tier 5 requests/minute.
FREE_TIER_DELAY_SECS: float = 12.0

# No SEGMENT_TIMEOUT_SECS here any more. It named a per-chunk wall-clock bound
# the pipeline never enforced: as_completed() only yields finished futures, so
# the future.result(timeout=...) it fed could not block, and a running thread
# cannot be cancelled in any case. The bound that does exist is per API call —
# HTTP_TIMEOUT_SECS above, applied in gemini._call_with_retry.

# ---------------------------------------------------------------------------
# TOC extraction and chunking (Phase 2)
# ---------------------------------------------------------------------------

# Fewer than this = treat as no TOC, fall back to raw chunks.
MIN_TOC_ENTRIES: int = 2

# Fraction of TOC entries that must be classified as recipe names (not section headers).
# Below this = fall back to raw chunking.
MIN_TOC_RECIPE_RATIO: float = 0.5

# Fraction of TOC titles that must be found in text to use TOC-driven chunking.
# Below this = fall back to raw chunks.
MIN_TOC_MATCH_RATIO: float = 0.3

# Number of front-matter pages to scan for AI TOC parsing when PDF outline is empty.
# Many cookbooks place the TOC on pages 5-8; scanning 10 pages covers typical layouts.
TOC_PDF_FRONT_MATTER_PAGES: int = 10

# ---------------------------------------------------------------------------
# PDF pre-flight (Phase 1)
# ---------------------------------------------------------------------------

# Below this average of chars per page, over the whole document, a PDF is taken for a scan.
PDF_PREFLIGHT_MIN_CHARS_PER_PAGE: int = 100
PDF_PREFLIGHT_MIN_PAGES: int = 1  # Reject if 0 pages; warn if below this (e.g. pamphlet).
PDF_PREFLIGHT_MAX_PAGES: Optional[int] = 2000  # Optional cap to avoid runaway cost; None = no cap.
# A scan is transcribed one vision call per page; a photo or a few pages is the use case, not a scanned book.
PDF_OCR_MAX_PAGES: int = 40

# How long one import may stay paused in all before it resumes itself. The server runs one heavy job
# at a time, so a paused import holds up everyone else's.
MAX_PAUSE_SECONDS: float = 600.0

# The largest upload POST /jobs/file takes, refused with a 413 and a sentence. The same number
# sits in Cayenne's domain/ingestion.ts (MAX_UPLOAD_BYTES), where the intake refuses a file before
# the upload with the same sentence; change one, change both. A hundred megabytes (was fifty,
# raised 2026-11-16 by the owner after a cookbook EPUB over 50 MB was refused, bug report
# 63285b5d): a phone photo is 3–8, a multi-page scan 10–20, and an illustrated cookbook EPUB
# runs past 50. The OCR cap above already bounds what a scan can cost. A library export is
# exempt: a .paprikarecipes file, a .melarecipes file, a Recipe Keeper .zip, a Copy Me That .zip
# and a Crouton .zip are each a whole library with its photos (a 250 MB one is real), and each
# library reader bounds what it reads: Paprika, Mela and Crouton by their own `_MAX_ENTRY_BYTES`,
# Recipe Keeper and Copy Me That each by their own `MAX_HTML_BYTES` (io/readers/recipe_keeper.py,
# io/readers/copy_me_that.py). Which kinds are libraries is `library` on each
# ImportKind in io/formats.py; one shared .melarecipe or .crumb is a single item and keeps the ceiling.
MAX_UPLOAD_BYTES: int = 100_000_000

# The largest picture POST /recipes/{id}/image takes. It stays at fifty megabytes: that endpoint
# holds the whole picture in memory to store it, on a VM with 2 GB (deploy/README.md, *Memory and
# swap*; F-426), and no recipe photo needs more. Cayenne's domain/recipeImage.ts has the same
# number (MAX_PICTURE_BYTES); change one, change both.
MAX_PICTURE_BYTES: int = 50_000_000

# ---------------------------------------------------------------------------
# Measure facts (Cayenne's measure facts design)
# ---------------------------------------------------------------------------

# The plausible range of grams per millilitre, and of grams of one counted item, ends included. A
# figure outside it is no answer. Ratios, not unit sizes: nothing converts with them.
MEASURE_G_PER_ML: tuple[float, float] = (0.02, 3.0)
MEASURE_G_EACH: tuple[float, float] = (0.01, 20000.0)

# The most characters, runs of space as one, of an ingredient line, or of a unit, food or form on it,
# whose words the measure facts read. A real line is a few hundred at most; an archive's entry may be
# 50 MB, and the patterns take time by the square of the length. A stored line with more, runs of space
# counted whole, is never sent to a model.
MEASURE_LINE_CHARS: int = 2000

# ---------------------------------------------------------------------------
# Social posts that link to their recipe
# ---------------------------------------------------------------------------

# When a post's own recipe is complete (rule 5 of the social post links design): this many ingredients,
# this share of them holding a digit or a fraction sign, and this many steps or one step of this many words.
POST_MIN_INGREDIENTS: int = 3
POST_MIN_MEASURED_SHARE: float = 1 / 3
POST_MIN_STEPS: int = 2
POST_MIN_STEP_WORDS: int = 20

# Which of a post's links is followed (rule 4): at most this many are, each within its own seconds and all within
# the total, and a link is judged by at most this many of the words before it.
POST_LINKS_MAX: int = 10
POST_LINK_TIMEOUT_S: int = 15
POST_LINKS_TOTAL_S: int = 30
POST_WORDS_BEFORE_LINK: int = 8

# ---------------------------------------------------------------------------
# Live-write guard
# ---------------------------------------------------------------------------
#
# Lives here rather than in adapters/ or io/ because both a write path in
# recipeparser/io/writers/supabase.py and a client-factory path in
# recipeparser/adapters/api.py need to call it, and io/ must never import
# from adapters/ (hexagonal architecture — see the ruff banned-api rule).
# This module is neutral ground both are already allowed to import from.


def live_writes_blocked() -> bool:
    """True when this process is a test run that must not touch a real project.

    The service key sits in .env, so an ordinary `pytest` run picked it up and wrote
    ingestion_jobs rows into the live database: eight of them on 2026-09-04, four left
    at status "running" because the process ended mid-job, which the Cayenne client
    then displayed forever as jobs in progress. Nothing here needs a real project to
    be under test, so the writes are refused rather than the credentials removed --
    a developer who wants the opposite sets ALLOW_LIVE_WRITES_IN_TESTS=1 and means it.
    """
    if os.environ.get("ALLOW_LIVE_WRITES_IN_TESTS") == "1":
        return False
    return "PYTEST_CURRENT_TEST" in os.environ
