"""FastAPI application for the Cayenne Ingestion API.

Endpoints (canonical — Phase 6):
  POST /jobs              — fire-and-forget URL/text job (returns 202 + { job_id })
  POST /jobs/file         — fire-and-forget file upload job (returns 202 + { job_id })
  GET  /jobs/{job_id}     — poll job status from _active_jobs registry
  POST /jobs/{job_id}/pause   — pause a running job
  POST /jobs/{job_id}/resume  — resume a paused job
  POST /jobs/{job_id}/cancel  — cancel a job
  POST /recipes/{recipe_id}/image   — store the picture a cook chose (200 + { image_url })
  POST /recipes/{recipe_id}/image/generate — return a generated picture in JPEG (200 + bytes, stores nothing)
  DELETE /recipes/{recipe_id}/image — clear it (200 + { image_url: null })
  GET  /recipes/{recipe_id}/image/page — the recipe page's pictures as signed previews (200 + { pictures, missed })
  POST /recipes/{recipe_id}/image/page — the picked page picture in JPEG (200 + bytes, stores nothing)
  POST /recipes/{recipe_id}/full-recipe — a variation written out in full, a draft as an NDJSON stream (stores nothing)
  POST /recipes/{recipe_id}/adjust-region — Adjust for <country>: the region step on one recipe (200 + { result })
  POST /region/answers — the cook's Keep or Don't adjust (200 + { results })
  POST /embed             — generate a 1536-dim embedding (returns 200 + {embedding})
  POST /shopping/classify — label a Generate's ingredients (200 + {items})
  POST /shopping/aisles   — sort typed shopping foods into aisles (200 + {items})
  POST /search/ask        — a deeper Library search, answered as an NDJSON stream (Cayenne AI search)
  POST /assist/ask        — Help: a question answered from Cayenne's guide (200 + {kind, ...})
  GET  /health            — liveness probe + the auth mode the app booted with

Auth:
  HTTPBearer JWT verified against Supabase; the decoded ``sub`` claim is the
  user_id every write is attributed to.

  DISABLE_AUTH=1 + TEST_USER_ID=<uuid> bypasses verification. It exists for the
  automated test suite and explicitly opted-in local development only. The
  bypass is deliberately strict — a UUID TEST_USER_ID is mandatory and a
  production/staging APP_ENV refuses it outright — because a bypass that half
  works is worse than one that fails: it silently files every ingested recipe
  under the wrong subject, where PowerSync will never sync it to the user who
  submitted it. GET /health reports which mode is live.
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
import threading
from contextlib import asynccontextmanager
from typing import Any, Callable, Dict, Literal, Mapping, Optional, Sequence

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import recipeparser.gemini as _gemini_mod
from recipeparser import config, usage
from recipeparser.adapters import auth as _auth
from recipeparser.adapters.adjust_api import build_router as _build_adjust_router
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.auth import TRUTHY, SignInBeforeBody, check_service_key_name, verify_supabase_jwt
from recipeparser.adapters.contract import (
    API_CONTRACT,
    BUILD_HEADER,
    CONTRACT_HEADER,
    RELEASE,
    VERSION_HEADER,
    ContractMiddleware,
)
from recipeparser.adapters.full_recipe_api import build_router as _build_full_recipe_router
from recipeparser.adapters.help_api import build_router as _build_help_router
from recipeparser.adapters.help_corpus import HelpCorpus
from recipeparser.adapters.household_api import build_router as _build_household_router
from recipeparser.adapters.idempotency import IdempotencyCache
from recipeparser.adapters.ingest_api import build_router as _build_ingest_router
from recipeparser.adapters.ingest_jobs import IngestJobs
from recipeparser.adapters.job_records import JobRecords
from recipeparser.adapters.jobs_api import build_router as _build_jobs_router
from recipeparser.adapters.place_finder import PLACE_REFERENCES
from recipeparser.adapters.recipe_images_api import build_router as _build_recipe_images_router
from recipeparser.adapters.region_answers_api import build_router as _build_region_answers_router
from recipeparser.adapters.search_api import build_router as _build_search_router
from recipeparser.adapters.shares_api import RecipientCheckLimiter
from recipeparser.adapters.shares_api import build_router as _build_share_router
from recipeparser.adapters.shopping_api import build_router as _build_shopping_router
from recipeparser.adapters.suggestion_finder import SuggestionFinder
from recipeparser.adapters.suggestion_run import Pass
from recipeparser.adapters.translate_api import build_router as _build_translate_router
from recipeparser.adapters.variation_finder import VARIATIONS
from recipeparser.config import (
    AI_SEARCH_MODEL,
    HELP_EFFORT,
    HELP_MODEL,
    REFERENCES_AFTER_DELIVERY_SECS,
    VARIATIONS_DB_TIMEOUT_SECS,
    VARIATIONS_TIME_SECS,
    ai_search_secrets,
    anthropic_secret,
    brave_secret,
)
from recipeparser.config import live_writes_blocked as _live_writes_blocked
from recipeparser.core.picture_check import AskFood
from recipeparser.io import formats
from recipeparser.io.writers.image_store import SupabaseImageStore
from recipeparser.logging_setup import configure_logging

# Before the first logger call in this module: uvicorn leaves the root logger
# bare, so without this every INFO line in the package is silent.
configure_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App setup
# ---------------------------------------------------------------------------

def _worker_enabled(env: Mapping[str, str]) -> bool:
    """REGEN_WORKER_ENABLED gates the background regen/recategorise workers."""
    return env.get("REGEN_WORKER_ENABLED", "").strip().lower() in TRUTHY


def _delivery_enabled(env: Mapping[str, str]) -> bool:
    """
    DELIVERY_WORKER_ENABLED gates the DeliveryWorker, which runs only beside the others (REGEN_WORKER_ENABLED).
    Off until Cayenne shows a translated recipe: once on, every pending delivery is translated, and charged where
    it is not free.
    """
    return env.get("DELIVERY_WORKER_ENABLED", "").strip().lower() in TRUTHY


def _log_delivery_state(env: Mapping[str, str], workers_run: bool) -> None:
    """Says once, at start-up, whether recipes that wait for their cook's language are translated."""
    if not _delivery_enabled(env):
        logger.warning(
            "DELIVERY_WORKER_ENABLED is not set: no recipe waiting for its cook's language is translated."
        )
    elif not workers_run:
        logger.warning(
            "DELIVERY_WORKER_ENABLED is set, but without REGEN_WORKER_ENABLED no recipe waiting for its "
            "cook's language is translated."
        )
    else:
        logger.info("DELIVERY_WORKER_ENABLED is set: recipes waiting for their cook's language are translated.")


def _region_step(env: Mapping[str, str]) -> Literal["off", "shadow", "on"]:
    """
    REGION_STEP says whether the RegionWorker, which runs only beside the others (REGEN_WORKER_ENABLED), is
    built, and in which mode: "off" (the default); "shadow", which records what the region step would change
    and changes no recipe; or "on", which holds a question or a review for the cook and writes only notes or
    what the cook kept. Any other value raises, so a misspelt one never leaves the step silently off.
    """
    value = env.get("REGION_STEP", "")
    step = value.strip().lower()
    if step in ("", "off"):
        return "off"
    if step == "shadow":
        return "shadow"
    if step == "on":
        return "on"
    raise RuntimeError(f"REGION_STEP is {value!r}: it takes 'off', 'shadow' or 'on'. Refusing to start.")


def _log_region_state(env: Mapping[str, str], workers_run: bool) -> None:
    """Says once, at start-up, whether the region step runs on new recipes."""
    step = _region_step(env)
    if step == "off":
        logger.warning("REGION_STEP is off: the region step runs on no recipe.")
    elif not workers_run:
        logger.warning("REGION_STEP is %s, but without REGEN_WORKER_ENABLED the region step runs on no recipe.", step)
    elif step == "on":
        logger.info("REGION_STEP is on: the region step holds a question or a review for the cook, and writes only "
                    "notes or what the cook kept.")
    else:
        logger.info("REGION_STEP is shadow: the region step runs on new recipes and changes none.")


def _variation_finder_enabled(env: Mapping[str, str]) -> bool:
    """
    VARIATION_FINDER_ENABLED gates the finder that runs after an import and suggests which of its recipes are
    variations of another. Off until Cayenne shows a suggestion. It needs no REGEN_WORKER_ENABLED: imports do not.
    """
    return env.get("VARIATION_FINDER_ENABLED", "").strip().lower() in TRUTHY


def _log_variation_state(env: Mapping[str, str]) -> None:
    """Says once, at start-up, whether an import is followed by the variation finder."""
    if _variation_finder_enabled(env):
        logger.info("VARIATION_FINDER_ENABLED is set: variations are suggested after an import.")
    else:
        logger.warning("VARIATION_FINDER_ENABLED is not set: no variation is suggested after an import.")


def _place_references_enabled(env: Mapping[str, str]) -> bool:
    """
    PLACE_REFERENCES_ENABLED gates the questions, after an import and after a translation lands, about ingredient
    lines that name another recipe by its place ("the preceding risotto"). Off until Cayenne shows a suggestion.
    It needs no VARIATION_FINDER_ENABLED, and after an import no REGEN_WORKER_ENABLED; only the DeliveryWorker
    lands a translation.
    """
    return env.get("PLACE_REFERENCES_ENABLED", "").strip().lower() in TRUTHY


def _log_place_state(env: Mapping[str, str]) -> None:
    """Says once, at start-up, whether an import or a delivery is followed by the questions about place references."""
    if _place_references_enabled(env):
        logger.info("PLACE_REFERENCES_ENABLED is set: links for place references are suggested after an import and, "
                    "where the delivery worker runs, after a translation lands.")
    else:
        logger.warning("PLACE_REFERENCES_ENABLED is not set: no link for a place reference is suggested.")


# What the lifespan actually did, published by /health. "disabled" until a
# lifespan runs, so a server that never started its workers never claims to.
# Two reachable states: "disabled" (flag unset) and "started" (flag set,
# workers running). A misconfigured flag (set, no Supabase) no longer starts
# a server at all — see the RuntimeError below.
_regen_worker_state: str = "disabled"

# Worker class name -> UTC time its last poll completed, filled in by run_workers and
# published by /health (Fix Roadmap F-009). _regen_worker_state says only what boot did;
# this says whether each worker is still getting through polls. Empty when disabled.
_worker_polls: Dict[str, str] = {}

# How long shutdown waits for the background tasks after setting `stop`. The
# workers look at `stop` only between polls, and one poll can be a whole REFINE,
# so the wait used to be as long as that poll — past Docker's default 10 s stop
# grace, where the container is killed instead of stopped (Fix Roadmap F-007).
# Five seconds leaves the other half of the grace for uvicorn's own shutdown.
BACKGROUND_STOP_SECONDS = 5.0


async def _stop_background(tasks: list) -> None:
    """Wait up to BACKGROUND_STOP_SECONDS for ``tasks``, then cancel the rest.

    Cancelling ends the asyncio task but cannot interrupt a thread already inside a
    run_once() — Python has no way to. That is safe to abandon: a regen claim lapses
    with its five-minute lease, and a recategorise job resumes from the cursor its
    last finished batch wrote.
    """
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=BACKGROUND_STOP_SECONDS)
    for t in pending:
        logger.warning(
            "Background task %s did not stop within %.0f s of shutdown — cancelled.",
            t.get_coro().__qualname__, BACKGROUND_STOP_SECONDS,
        )
        t.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for t in done:
        if not t.cancelled() and t.exception() is not None:
            logger.error("Background task %s ended with an error.", t.get_coro().__qualname__,
                         exc_info=t.exception())


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Start the background workers when enabled; stop them cleanly on shutdown."""
    global _regen_worker_state
    task: Optional[asyncio.Task] = None
    stop = asyncio.Event()
    # Read before anything starts, workers or not: an unknown value refuses start-up.
    region_step = _region_step(os.environ)
    _regen_worker_state = "disabled"
    _worker_polls.clear()
    if _worker_enabled(os.environ):
        supabase = _get_supabase_service_client()
        if supabase is None:
            # Refuse rather than warn: a server that starts here answers every request correctly
            # and drains nothing, and nothing reads /health (ROADMAP, Stage 4).
            raise RuntimeError(
                "REGEN_WORKER_ENABLED is set but the Supabase service client is not configured "
                "(SUPABASE_URL and the service-role key): refusing to start a server that would "
                "leave every edited recipe stale."
            )
        # Imported here so the worker modules are not a hard dependency of the API import.
        from recipeparser.adapters import regen_worker as _rw  # noqa: PLC0415
        from recipeparser.adapters.delivery_worker import DeliveryWorker  # noqa: PLC0415
        from recipeparser.adapters.embed_worker import EmbedWorker  # noqa: PLC0415
        from recipeparser.adapters.facts_worker import FactsWorker  # noqa: PLC0415
        from recipeparser.adapters.maintenance_worker import MaintenanceWorker  # noqa: PLC0415
        from recipeparser.adapters.recat_worker import RecatWorker  # noqa: PLC0415
        from recipeparser.adapters.region_worker import RegionWorker  # noqa: PLC0415
        from recipeparser.adapters.share_worker import ShareWorker  # noqa: PLC0415
        workers: list[_rw.Worker] = [
            _rw.RegenWorker(
                supabase, _get_client(),
                ai_allowed=_ai_gate.ai_allowed,
                usage_client=lambda: _get_supabase_service_client(),
            ),
            RecatWorker(
                supabase, _get_client(),
                ai_allowed=_ai_gate.ai_allowed,
                usage_client=lambda: _get_supabase_service_client(),
            ),
            ShareWorker(supabase, SupabaseImageStore()),
            MaintenanceWorker(supabase),
            EmbedWorker(
                supabase, _get_client(),
                ai_allowed=_ai_gate.ai_allowed,
                usage_client=lambda: _get_supabase_service_client(),
            ),
            FactsWorker(
                supabase, _get_client(),
                ai_allowed=_ai_gate.ai_allowed,
                usage_client=lambda: _get_supabase_service_client(),
            ),
        ]
        if _delivery_enabled(os.environ):
            workers.append(DeliveryWorker(
                supabase, _get_client(),
                ai_allowed=_ai_gate.ai_allowed,
                allowance=_ai_gate.allowance,
                usage_client=lambda: _get_supabase_service_client(),
                landed=_asking_after_delivery(),
            ))
        if region_step != "off":
            workers.append(RegionWorker(
                supabase, _get_decisions_client(),
                paused=_ai_gate.paused,
                usage_client=lambda: _get_supabase_service_client(),
                mode=region_step,
            ))
        task = asyncio.create_task(_rw.run_workers(workers, stop, polls=_worker_polls))
        _regen_worker_state = "started"
        logger.info("Background workers started: %s", [type(w).__name__ for w in workers])
    else:
        # WARNING, not INFO: uvicorn's --log-level configures only its own loggers, so this is the
        # lowest level that reaches the console under the default root configuration.
        logger.warning(
            "REGEN_WORKER_ENABLED is not set: no regeneration worker will run, and an edited "
            "recipe stays stale until one does."
        )
    _log_delivery_state(os.environ, workers_run=task is not None)
    _log_region_state(os.environ, workers_run=task is not None)
    _log_variation_state(os.environ)
    _log_place_state(os.environ)
    # Ingest liveness runs whatever the regen flag says: a dead import blocks every device and
    # every api deploy either way (Cayenne F-001). It needs only the service client.
    liveness: Optional[asyncio.Task] = None
    dispatcher: Optional[asyncio.Task] = None
    liveness_sb = _get_supabase_service_client()
    if liveness_sb is not None:
        from recipeparser.adapters import ingest_liveness as _il  # noqa: PLC0415
        liveness = asyncio.create_task(
            _il.run_liveness(liveness_sb, _ingest.liveness_view, stop)
        )
        dispatcher = asyncio.create_task(_ingest.serve(stop))
    else:
        logger.warning(
            "No Supabase service client: ingest liveness is off, so an import whose process "
            "dies stays 'running' until someone ends it by hand."
        )
    try:
        yield
    finally:
        stop.set()
        await _stop_background([t for t in (task, liveness, dispatcher) if t is not None])
        _close_search_clients()
        _close_help_client()


app = FastAPI(title="Cayenne Ingestion API", version=RELEASE, lifespan=_lifespan)
check_service_key_name()

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------
# The Cayenne client is a browser app served from its own origin, so every call
# here is cross-origin and starts with a preflight OPTIONS that FastAPI answers
# 405 to unless this middleware is installed. The client sends an Authorization
# header and a JSON body, so both must be allowed for the real request to follow.
#
# Origins are configured, never wildcarded: `allow_credentials` with "*" is
# rejected by browsers, and an ingestion endpoint that writes to a user's
# library should not answer any page on the internet. Set CORS_ORIGINS to a
# comma-separated list to override the development defaults below (a deployment
# adds its own origin; a tailnet or tunnel host used for phone testing adds
# that host, scheme and port included).
_DEFAULT_CORS_ORIGINS = (
    "http://localhost:5173,"   # vite dev
    "http://localhost:4173,"   # vite preview / sirv on the built app
    "http://localhost:4174"    # playwright's e2e build
)
_cors_origins = [
    origin.strip()
    for origin in os.environ.get("CORS_ORIGINS", _DEFAULT_CORS_ORIGINS).split(",")
    if origin.strip()
]
# Added before CORS, so inside it: a refusal carries the CORS headers the browser needs to show it.
app.add_middleware(SignInBeforeBody)
# Around the sign-in check, so a refusal names the contract too.
app.add_middleware(ContractMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    # DELETE since 2026-09-14, for DELETE /recipes/{id}/image: without it the
    # browser's preflight refuses the only verb that clears a recipe's picture,
    # so Remove would fail in a browser while passing every server-side test.
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    # Idempotency-Key since 9.9.0 (Cayenne F-200): a custom header is preflighted, and a
    # refused preflight fails every import and share from a cross-origin dev server.
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key", CONTRACT_HEADER, BUILD_HEADER],
    expose_headers=[CONTRACT_HEADER, VERSION_HEADER],
)
logger.info("CORS enabled for: %s", ", ".join(_cors_origins))


@app.get("/health", status_code=200)
def health() -> Dict[str, Any]:
    """Liveness probe reporting the auth mode and worker state the app booted with.

    A bypassed server is indistinguishable from a verifying one until it
    misattributes a write, so the mode is published rather than inferred. The
    same holds for the regen workers: with an empty queue a server that never
    started them looks exactly like one that did, and the difference only
    surfaces as a recipe that stays stale forever. ``regen_workers`` is
    ``"disabled"`` (REGEN_WORKER_ENABLED unset) or ``"started"`` (set, workers
    running) — a flag set without a Supabase service client refuses to boot
    rather than reporting a third state here.

    ``regen_workers`` is a boot-time fact and stays one: Cayenne's deploy
    (deploy/lib/health.sh) requires ``"auth_mode":"verifying"`` and
    ``"regen_workers":"started"``, so neither key changes. Liveness is the
    separate ``worker_polls``: each worker's class name mapped to the UTC time its
    last poll completed (Fix Roadmap F-009). A stamp that stops advancing is a
    worker stuck in a poll or failing every one.
    """
    return {
        "status": "ok",
        "contract": API_CONTRACT,
        "version": RELEASE,
        "auth_mode": "bypassed" if _auth.DISABLE_AUTH else "verifying",
        "regen_workers": _regen_worker_state,
        "worker_polls": dict(_worker_polls),
    }


# ---------------------------------------------------------------------------
# Client factory (mockable)
# ---------------------------------------------------------------------------

def _get_client() -> Any:
    """Create and return a Gemini generative client (google.genai.Client).

    Raises RuntimeError if GOOGLE_API_KEY is not set.
    This function is a named top-level so tests can patch it via
    ``recipeparser.adapters.api._get_client``.
    """
    api_key = os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY not found in environment")
    from google import genai  # noqa: PLC0415
    return genai.Client(api_key=api_key)


def _get_decisions_client() -> Any:
    """Return the Gemini Decisions client behind POST /shopping/aisles and the region step's shadow worker.

    Raises RuntimeError if GOOGLE_API_KEY is not set. A named top-level so tests can
    patch ``recipeparser.adapters.api._get_decisions_client``.
    """
    api_key = os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY not found in environment")
    from recipeparser.shopping_aisles import DecisionsClient  # noqa: PLC0415
    return DecisionsClient(api_key)


def _role_judge_client() -> Optional[Any]:
    """The Decisions client that an import's Role judge, the variation finder and the place references ask, or None
    without GOOGLE_API_KEY."""
    return _get_decisions_client() if os.environ.get("GOOGLE_API_KEY") else None


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _food_check_for(client: Any) -> AskFood:
    """The food check's model call, bound to this job's Gemini client."""
    return functools.partial(_gemini_mod.ask_is_food, client)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class EmbedRequest(BaseModel):
    text: str


class EmbedResponse(BaseModel):
    embedding: list[float]


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# The AI gate (AI caps spec §2). A lambda, so a test's monkeypatch of
# _get_supabase_service_client reaches it, as the share router's does.
# ---------------------------------------------------------------------------
_ai_gate = AiGate(lambda: _get_supabase_service_client())


def _require_ai(user: dict[str, Any] = Depends(verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""))


def _require_ai_import(user: dict[str, Any] = Depends(verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""), imports=True)


def _require_ai_import_upload(
    user: dict[str, Any] = Depends(verify_supabase_jwt),
    file: UploadFile = File(...),
) -> bool:
    """The /jobs/file gate: the import check now, except for a .paprikarecipes upload.

    Returns True when the check was deferred to the job (``IngestJobs.run`` makes it after the read),
    because a Cayenne restore never counts against the cap, and one with stored embeddings makes no AI call at all.
    """
    if formats.gate_after_read(file.filename):
        return True
    _ai_gate.check(user.get("sub", ""), imports=True)
    return False


def _require_ai_embed(user: dict[str, Any] = Depends(verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""), embed=True)


@app.post("/embed", response_model=EmbedResponse, status_code=200)
def embed_text(
    body: EmbedRequest,
    user: dict[str, Any] = Depends(verify_supabase_jwt),
    _gate: None = Depends(_require_ai_embed),
) -> EmbedResponse:
    """Generate a 1536-dim embedding for the given text."""
    try:
        client = _get_client()  # validates API key is present
        # One retry, not the whole ladder: a person is waiting on this search.
        with usage.attributed(user.get("sub", ""), "search", get_client=_get_supabase_service_client):
            embedding = _gemini_mod.get_embeddings(body.text, client, max_retries=1)
        return EmbedResponse(embedding=embedding)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc


# ===========================================================================
# Phase 6 — Canonical fire-and-forget endpoints
# ===========================================================================

def _get_supabase_service_client(*, once_within: Optional[float] = None) -> Any:
    """Return a synchronous supabase-py client using the service role key.

    With ``once_within`` each database call is tried once and waits at most that many seconds; without it the
    library's own timeout and retries hold.

    Returns None if credentials are not configured (test/offline mode), or if this
    is a test run that must not reach a real project (see _live_writes_blocked).
    """
    if _live_writes_blocked():
        logger.warning("Test run: refusing to build a Supabase client against a real project.")
        return None
    supabase_url = os.environ.get("SUPABASE_URL", "")
    supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not supabase_url or not supabase_key:
        return None
    from supabase import ClientOptions, create_client  # type: ignore[import-not-found]
    if once_within is None:
        return create_client(supabase_url, supabase_key)
    options = ClientOptions(postgrest_client_timeout=once_within, postgrest_client_retry=False)
    return create_client(supabase_url, supabase_key, options)


def _picture_source() -> Any:
    """The bucket-picture source a Cayenne restore copies pictures with, or None without credentials."""
    client = _get_supabase_service_client()
    if client is None:
        return None
    from recipeparser.io.writers.picture_copy import BucketPictures
    return BucketPictures(os.environ.get("SUPABASE_URL", ""), client)


def _suggestion_finder(passes: Sequence[Pass], seconds: float) -> SuggestionFinder:
    """A finder of *passes*, run in that order, with *seconds* for all of them together."""
    return SuggestionFinder(
        passes=passes,
        service_client=lambda: _get_supabase_service_client(once_within=VARIATIONS_DB_TIMEOUT_SECS),
        decisions_client=lambda: _role_judge_client(),
        ai_allowed=_ai_gate.ai_allowed,
        seconds=seconds,
    )


def _import_finder() -> Optional[SuggestionFinder]:
    """The finder an import is followed by, or None where neither of its switches is on."""
    passes: list[Pass] = []
    if _variation_finder_enabled(os.environ):
        passes.append(VARIATIONS)
    if _place_references_enabled(os.environ):
        passes.append(PLACE_REFERENCES)  # last, so that a run cut short loses these and not the variations
    return _suggestion_finder(passes, VARIATIONS_TIME_SECS) if passes else None


def _asking_after_delivery() -> Optional[Callable[[str, Sequence[str], float], None]]:
    """What asks about the recipes a poll delivered to a cook, or None where its switch is off. The variations are
    not asked about: the import did that."""
    if not _place_references_enabled(os.environ):
        return None
    finder = _suggestion_finder([PLACE_REFERENCES], REFERENCES_AFTER_DELIVERY_SECS)
    return lambda user_id, recipe_ids, seconds: finder.run(user_id, None, recipe_ids, seconds=seconds)


# The writes to this process's ingest job rows; the lambdas are looked up per call, so a test
# can replace _get_supabase_service_client or _live_writes_blocked here.
_job_rows = JobRecords(lambda: _get_supabase_service_client(), lambda: _live_writes_blocked())


# This process's import jobs and their registries; the factories are lambdas, looked up per call,
# so a test can replace them here.
_ingest = IngestJobs(
    service_client=lambda: _get_supabase_service_client(),
    ai_gate=lambda: _ai_gate,
    job_rows=_job_rows,
    picture_source=lambda: _picture_source(),
    food_check_for=lambda client: _food_check_for(client),
    model_client=lambda: _get_client(),
    decisions_client=lambda: _role_judge_client(),
    import_finder=lambda: _import_finder(),
)
_active_jobs = _ingest.active_jobs
_job_signals = _ingest.job_signals

# One answer per Idempotency-Key for the endpoints that make something (F-200): the two
# submits below and the share and household routers.
_idempotency = IdempotencyCache()

# ---------------------------------------------------------------------------
# Starting an import — POST /jobs, POST /jobs/file
# ---------------------------------------------------------------------------
# The endpoints live in ingest_api.py and the job they start in ingest_jobs.py.
app.include_router(_build_ingest_router(
    verify_supabase_jwt, _require_ai_import, _require_ai_import_upload, lambda: _get_client(),
    _ingest, _job_rows, _idempotency, lambda client: _food_check_for(client),
))

# ---------------------------------------------------------------------------
# Job status, control and recategorise — GET /jobs/{id}, POST /jobs/{id}/pause|resume|cancel,
# POST /jobs/recategorize
# ---------------------------------------------------------------------------
# The endpoints live in jobs_api.py. The registries are the dicts above, shared; the client
# factory is a lambda so a test can replace _get_supabase_service_client.
app.include_router(_build_jobs_router(
    verify_supabase_jwt, _require_ai, lambda: _get_supabase_service_client(), _active_jobs, _job_signals,
))

# ---------------------------------------------------------------------------
# A recipe's picture — POST/DELETE /recipes/{id}/image, POST /recipes/{id}/image/generate,
# GET/POST /recipes/{id}/image/page
# ---------------------------------------------------------------------------
# The endpoints live in recipe_images_api.py; the factories are lambdas, looked up per call,
# so a test can replace _get_supabase_service_client, _get_client and _ai_gate.
app.include_router(_build_recipe_images_router(
    verify_supabase_jwt, _require_ai, lambda: _get_supabase_service_client(), lambda: _get_client(),
    lambda kind, user_id: _ai_gate.spend(kind, user_id),
))

# ---------------------------------------------------------------------------
# Recipe sharing — POST /shares/recipient, /shares, /shares/{id}/accept|decline|cancel
# ---------------------------------------------------------------------------
# The endpoints live in shares_api.py. The client factory is passed as a lambda so that it
# is looked up on every call, which is what lets a test replace _get_supabase_service_client.
_share_check_limiter = RecipientCheckLimiter()
app.include_router(_build_share_router(
    verify_supabase_jwt, lambda: _get_supabase_service_client(), _share_check_limiter, _idempotency,
))

# ---------------------------------------------------------------------------
# Shopping — POST /shopping/classify (shopping list design, Part 3 §2)
# ---------------------------------------------------------------------------
# The endpoint lives in shopping_api.py. The client factory is a lambda so a
# test can replace _get_client, as the shares block does for Supabase.
app.include_router(_build_shopping_router(
    verify_supabase_jwt, lambda: _get_client(), _require_ai, lambda: _get_supabase_service_client(),
    lambda: _get_decisions_client(),
))

# ---------------------------------------------------------------------------
# Library AI search — POST /search/ask (Cayenne AI search §7.1)
# ---------------------------------------------------------------------------
# The endpoint lives in search_api.py. The ai_reader pool and the Anthropic client are built once
# per process, on the first request that finds both secrets set (config.ai_search_secrets); until
# then the endpoint answers 503 before the gate spends a slot. A test run never builds either: the
# live-write guard covers a real project's database here too. The pool closes in _lifespan.
# The Brave client behind a look's plain links (§11) is built the same way, once, under the same lock,
# from BRAVE_SEARCH_API_KEY; without the key a look runs without plain links (one warning per process).
_search_clients: dict[str, Any] = {}
_search_clients_lock = threading.Lock()
_brave_key_warned = False


def _build_ai_reader_db(dsn: str) -> Any:
    from recipeparser.adapters.ai_search.ai_db import AiReaderDb  # noqa: PLC0415
    return AiReaderDb(dsn)


def _build_anthropic(api_key: str) -> Any:
    import anthropic  # noqa: PLC0415
    return anthropic.Anthropic(api_key=api_key)


def _search_client(name: str) -> Any:
    """The built ai_reader pool ("db") or Anthropic client ("anthropic"), or None when not configured."""
    secrets = ai_search_secrets()
    if secrets is None:
        return None
    if _live_writes_blocked():
        logger.warning("Test run: refusing to build the search clients against a real project.")
        return None
    with _search_clients_lock:
        if "db" not in _search_clients:
            key, dsn = secrets
            anthropic_client = _build_anthropic(key)
            _search_clients["db"] = _build_ai_reader_db(dsn)
            _search_clients["anthropic"] = anthropic_client
        return _search_clients.get(name)


def _search_db() -> Any:
    return _search_client("db")


def _search_anthropic() -> Any:
    return _search_client("anthropic")


def _build_brave(api_key: str) -> Any:
    from recipeparser.adapters.brave import BraveSearch  # noqa: PLC0415
    return BraveSearch(api_key)


def _search_brave() -> Any:
    """The built Brave Search client, or None without BRAVE_SEARCH_API_KEY or in a test run."""
    global _brave_key_warned
    key = brave_secret()
    if key is None:
        with _search_clients_lock:
            warn, _brave_key_warned = not _brave_key_warned, True
        if warn:
            logger.warning("BRAVE_SEARCH_API_KEY is not set; looks will show no plain links.")
        return None
    if _live_writes_blocked():
        return None
    with _search_clients_lock:
        if "brave" not in _search_clients:
            _search_clients["brave"] = _build_brave(key)
        return _search_clients["brave"]


def _close_search_clients() -> None:
    with _search_clients_lock:
        db = _search_clients.pop("db", None)
        _search_clients.clear()
    if db is not None:
        try:
            db.close()
        except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: shutting down; nothing to hand the error to
            logger.exception("Could not close the search connection pool.")


app.include_router(_build_search_router(
    verify_supabase_jwt,
    _ai_gate,
    lambda: _search_db(),
    lambda: _search_anthropic(),
    lambda: _get_client(),
    lambda: _get_supabase_service_client(),
    AI_SEARCH_MODEL,
    get_brave=lambda: _search_brave(),
))

# ---------------------------------------------------------------------------
# Help — POST /assist/ask (Help answers)
# ---------------------------------------------------------------------------
# The endpoint lives in help_api.py. Its Anthropic client needs the key alone (no ai_reader database),
# is built once under the same lock, and is None in a test run. One HelpCorpus per process holds the
# guide fetched from HELP_CORPUS_URL; an empty URL means not configured (the endpoint answers 503).
_help_client: Any = None
_help_corpus_holder: Optional[HelpCorpus] = None


def _help_anthropic() -> Any:
    """The Anthropic client for Help, or None without ANTHROPIC_API_KEY or in a test run."""
    global _help_client
    key = anthropic_secret()
    if key is None:
        return None
    if _live_writes_blocked():
        logger.warning("Test run: refusing to build the Help client against a real project.")
        return None
    with _search_clients_lock:
        if _help_client is None:
            _help_client = _build_anthropic(key)
        return _help_client


def _help_corpus() -> Optional[HelpCorpus]:
    """The one HelpCorpus, built on first use when HELP_CORPUS_URL is set; None otherwise."""
    global _help_corpus_holder
    url = config.HELP_CORPUS_URL.strip()
    if not url:
        return None
    with _search_clients_lock:
        if _help_corpus_holder is None:
            _help_corpus_holder = HelpCorpus(url)
        return _help_corpus_holder


def _close_help_client() -> None:
    global _help_client
    with _search_clients_lock:
        client, _help_client = _help_client, None
    if client is not None:
        client.close()


app.include_router(_build_help_router(
    verify_supabase_jwt,
    _ai_gate,
    lambda: _help_anthropic(),
    lambda: _help_corpus(),
    lambda: _get_supabase_service_client(),
    model=HELP_MODEL,
    effort=HELP_EFFORT,
))

# ---------------------------------------------------------------------------
# Households — POST /household/invites, /invites/{id}/accept|decline|cancel, /leave,
# /members/{id}/remove, /copy (Cayenne's household shopping design, Part 3)
# ---------------------------------------------------------------------------
# The endpoints live in household_api.py. The recipient-check limiter and the idempotency cache are
# the sharing endpoints' own: one budget of checks, one answer per Idempotency-Key.
app.include_router(_build_household_router(
    verify_supabase_jwt, lambda: _get_supabase_service_client(), _share_check_limiter, _idempotency,
))

# ---------------------------------------------------------------------------
# Translate again — POST /recipes/{id}/translate (Cayenne's foreign-language recipes design, D3 and D11)
# ---------------------------------------------------------------------------
# The endpoint lives in translate_api.py; the client factory is a lambda, so a test can replace
# _get_supabase_service_client, and the gate is the AI gate above.
app.include_router(_build_translate_router(
    verify_supabase_jwt, _ai_gate, lambda: _get_supabase_service_client(),
))

# ---------------------------------------------------------------------------
# Adjust for <country> — POST /recipes/{id}/adjust-region (Cayenne's regional ingredients slice 3b)
# ---------------------------------------------------------------------------
# The endpoint lives in adjust_api.py. It answers only while REGION_STEP is on, read on each press; the client
# factories are lambdas, so a test can replace them.
app.include_router(_build_adjust_router(
    verify_supabase_jwt, _ai_gate, lambda: _get_supabase_service_client(), lambda: _role_judge_client(),
    mode=lambda: _region_step(os.environ),
))

# ---------------------------------------------------------------------------
# The cook's Keep or Don't adjust — POST /region/answers (Cayenne's regional ingredients slice 4a)
# ---------------------------------------------------------------------------
# The endpoint lives in region_answers_api.py. It answers only while REGION_STEP is on, read on each call; it calls
# no model, so it takes no gate and no Decisions client.
app.include_router(_build_region_answers_router(
    verify_supabase_jwt, lambda: _get_supabase_service_client(), mode=lambda: _region_step(os.environ),
))

# ---------------------------------------------------------------------------
# The full recipe of a variation — POST /recipes/{id}/full-recipe (Cayenne's recipe variations design, section 8)
# ---------------------------------------------------------------------------
# The endpoint lives in full_recipe_api.py. It needs the Anthropic key alone, as Help does, so it takes Help's client.
app.include_router(_build_full_recipe_router(
    verify_supabase_jwt,
    _ai_gate,
    lambda: _help_anthropic(),
    lambda: _get_supabase_service_client(),
    model=config.FULL_RECIPE_MODEL,
    timeout=config.FULL_RECIPE_TIMEOUT_SECS,
))
