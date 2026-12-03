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
  POST /embed             — generate a 1536-dim embedding (returns 200 + {embedding})
  POST /shopping/classify — label a Generate's ingredients (200 + {items})
  POST /shopping/aisles   — sort typed shopping foods into aisles (200 + {items})
  POST /search/ask        — a deeper Library search, answered as an NDJSON stream (Cayenne AI search)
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
import re
import shutil
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

import httpx
import requests
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from google.genai import errors as genai_errors
from pydantic import BaseModel, Field

import recipeparser.gemini as _gemini_mod
from recipeparser import usage
from recipeparser.adapters import refusing_hosts
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.household_api import build_router as _build_household_router
from recipeparser.adapters.idempotency import HEADER as _IDEMPOTENCY_HEADER
from recipeparser.adapters.idempotency import IdempotencyCache
from recipeparser.adapters.job_sink import JobSink
from recipeparser.adapters.search_api import build_router as _build_search_router
from recipeparser.adapters.shares_api import RecipientCheckLimiter
from recipeparser.adapters.shares_api import build_router as _build_share_router
from recipeparser.adapters.shopping_api import build_router as _build_shopping_router
from recipeparser.config import (
    AI_SEARCH_MODEL,
    MAX_PICTURE_BYTES,
    MAX_UPLOAD_BYTES,
    ai_search_secrets,
    brave_secret,
)
from recipeparser.config import live_writes_blocked as _live_writes_blocked
from recipeparser.core import job_signal
from recipeparser.core.citation import host_of, web_citation
from recipeparser.core.clock import utc_timestamp
from recipeparser.core.fsm import PipelineController, PipelineStatus
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.core.picture_check import MAX_PICTURE_CANDIDATES, AskFood, check_picture
from recipeparser.core.picture_gen import NoPictureError, build_picture_prompt, generate_picture, to_jpeg
from recipeparser.core.pipeline import RecipePipeline, chunk_calls_ai, chunk_needs_ai
from recipeparser.core.taxonomy import descendants_of, root_of
from recipeparser.exceptions import (
    AIServiceTimeoutError,
    CategoryLoadError,
    DailyQuotaExhaustedError,
    ImageStoreError,
    JobCancelledError,
    SiteRefusedError,
    UnreadableInputError,
    UrlFetchError,
)
from recipeparser.io.category_sources.restore_paths import clean_path, ensure_category_paths, restore_grid
from recipeparser.io.category_sources.supabase_source import SupabaseCategorySource
from recipeparser.io.readers.epub import EpubReader as _EpubReader
from recipeparser.io.readers.image import ImageReader as _ImageReader
from recipeparser.io.readers.mela import MelaReader as _MelaReader
from recipeparser.io.readers.paprika import PaprikaReader as _PaprikaReader
from recipeparser.io.readers.pdf import PdfReader as _PdfReader
from recipeparser.io.readers.url import PAGE_HEADERS as _PAGE_HEADERS
from recipeparser.io.readers.url import (
    PASTE_INSTEAD,
    PageMeta,
    UrlReader,
    is_short_page,
    looks_like_badge,
    page_meta_from_html,
)
from recipeparser.io.readers.url import is_unsafe_fetch_target as _is_unsafe_fetch_target
from recipeparser.io.readers.url import page_fetch_proxy as _page_fetch_proxy
from recipeparser.io.writers.image_store import SupabaseImageStore
from recipeparser.io.writers.supabase import _get_creds, write_recipe_to_supabase
from recipeparser.logging_setup import configure_logging

# Before the first logger call in this module: uvicorn leaves the root logger
# bare, so without this every INFO line in the package is silent.
configure_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# App + auth setup
# ---------------------------------------------------------------------------

_TRUTHY = {"1", "true", "yes", "on"}

# Deployment tiers that must never boot with JWT verification switched off.
_PROTECTED_TIERS = {"production", "prod", "staging", "stage"}


class AuthConfigurationError(RuntimeError):
    """Raised when the auth bypass is requested in an unsafe configuration."""


def _resolve_auth_mode(env: Mapping[str, str]) -> tuple[bool, str]:
    """Resolve the auth mode from the environment.

    Returns ``(bypass_engaged, test_user_id)``.

    The bypass is opt-in and deliberately unforgiving. ``DISABLE_AUTH`` can
    arrive from a shell, a launcher, a CI job or a stray ``.env`` line that
    ``recipeparser/__init__.py`` loads on import, so anything short of a fully
    specified bypass raises instead of quietly serving an unauthenticated API:

      * ``TEST_USER_ID`` must be an explicit UUID. There is no fallback
        identity — a placeholder subject writes rows no real user can ever
        sync.
      * ``APP_ENV`` / ``ENVIRONMENT`` must not name a protected tier.
    """
    if env.get("DISABLE_AUTH", "0").strip().lower() not in _TRUTHY:
        return False, ""

    tier = (env.get("APP_ENV") or env.get("ENVIRONMENT") or "").strip().lower()
    if tier in _PROTECTED_TIERS:
        raise AuthConfigurationError(
            f"DISABLE_AUTH is set but the deployment tier is {tier!r}. The auth "
            "bypass is for automated tests and local development only — unset "
            "DISABLE_AUTH."
        )

    test_user_id = env.get("TEST_USER_ID", "").strip()
    if not test_user_id:
        raise AuthConfigurationError(
            "DISABLE_AUTH is set but TEST_USER_ID is empty. The bypass "
            "attributes every ingested recipe to TEST_USER_ID, so it has to be "
            "stated explicitly rather than defaulted."
        )
    try:
        uuid.UUID(test_user_id)
    except ValueError as exc:
        raise AuthConfigurationError(
            f"TEST_USER_ID={test_user_id!r} is not a UUID. Supabase subjects are "
            "UUIDs; anything else writes rows that no user can sync."
        ) from exc

    return True, test_user_id


# The one place in the codebase allowed to name the old variable: it exists
# only to detect and reject a half-configured deployment, never to read the
# value. tests/unit/test_service_key_name.py's tree-wide scan allowlists this
# module by name for exactly that reason — see the comment there.
_LEGACY_SERVICE_KEY_ENV = "SUPABASE_SERVICE_KEY"


def check_service_key_name() -> None:
    """Refuse to boot half-configured.

    The service key was read under two names in different modules, so setting
    only one disabled a subset of writes with a warning rather than an error —
    the worst failure mode available, because most of the app kept working.
    """
    if os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
        return
    if os.environ.get(_LEGACY_SERVICE_KEY_ENV):
        raise RuntimeError(
            f"{_LEGACY_SERVICE_KEY_ENV} is set but SUPABASE_SERVICE_ROLE_KEY is not. "
            "The latter is now the only name read. Rename the variable."
        )


_DISABLE_AUTH, _TEST_USER_ID = _resolve_auth_mode(os.environ)
_bearer = HTTPBearer(auto_error=not _DISABLE_AUTH)

if _DISABLE_AUTH:
    logger.critical(
        "AUTH BYPASS ENGAGED: JWT verification is OFF and every request is "
        "attributed to user %s. Never run this configuration in production.",
        _TEST_USER_ID,
    )


def _worker_enabled(env: Mapping[str, str]) -> bool:
    """REGEN_WORKER_ENABLED gates the background regen/recategorise workers."""
    return env.get("REGEN_WORKER_ENABLED", "").strip().lower() in _TRUTHY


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
        from recipeparser.adapters.embed_worker import EmbedWorker  # noqa: PLC0415
        from recipeparser.adapters.facts_worker import FactsWorker  # noqa: PLC0415
        from recipeparser.adapters.maintenance_worker import MaintenanceWorker  # noqa: PLC0415
        from recipeparser.adapters.recat_worker import RecatWorker  # noqa: PLC0415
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
    # Ingest liveness runs whatever the regen flag says: a dead import blocks every device and
    # every api deploy either way (Cayenne F-001). It needs only the service client.
    liveness: Optional[asyncio.Task] = None
    liveness_sb = _get_supabase_service_client()
    if liveness_sb is not None:
        from recipeparser.adapters import ingest_liveness as _il  # noqa: PLC0415
        liveness = asyncio.create_task(
            _il.run_liveness(liveness_sb, _liveness_view, stop)
        )
    else:
        logger.warning(
            "No Supabase service client: ingest liveness is off, so an import whose process "
            "dies stays 'running' until someone ends it by hand."
        )
    try:
        yield
    finally:
        stop.set()
        await _stop_background([t for t in (task, liveness) if t is not None])
        _close_search_clients()


app = FastAPI(title="Cayenne Ingestion API", version="1.0.0", lifespan=_lifespan)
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
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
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
        "auth_mode": "bypassed" if _DISABLE_AUTH else "verifying",
        "regen_workers": _regen_worker_state,
        "worker_polls": dict(_worker_polls),
    }


# ---------------------------------------------------------------------------
# Auth dependency
# ---------------------------------------------------------------------------

def _blank_subject(sub: Any) -> bool:
    """True if *sub* is missing, ``None``, empty, or whitespace-only.

    A blank subject must never authenticate, and must never match anything as
    an owner — including another blank subject. `_verify_supabase_jwt` and
    `_owned_controller` both call this so the two stay in agreement.
    """
    return not isinstance(sub, str) or not sub.strip()


def _verify_supabase_jwt(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> dict[str, Any]:
    """Verify a Supabase-issued JWT and return the decoded payload.

    When the bypass is engaged the token is not verified and the validated
    TEST_USER_ID resolved at import time is used as the subject claim.
    """
    if _DISABLE_AUTH:
        return {"sub": _TEST_USER_ID}

    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )

    token = credentials.credentials
    supabase_url = os.environ.get("SUPABASE_URL", "")
    # (the SUPABASE_SERVICE_ROLE_KEY read that was here is gone: JWT verification
    #  uses the JWKS endpoint, and the variable was never referenced)

    try:
        import jwt as pyjwt  # noqa: PLC0415

        jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
        jwks_client = pyjwt.PyJWKClient(jwks_url)
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        # Supabase's current signing keys are ECC (ES256); older projects, and any
        # project that chooses RSA, sign with RS256. The JWKS client selects the key
        # by the token's `kid`, so accepting both algorithms verifies either kind and
        # still refuses a token whose algorithm is anything else (`none` included).
        payload: dict[str, Any] = pyjwt.decode(
            token,
            signing_key.key,
            algorithms=["ES256", "RS256"],
            audience="authenticated",
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid token: {exc}",
        ) from exc

    # Every write in this service is attributed to `sub`. A token that clears
    # signature verification but carries no subject (empty or whitespace-only
    # included) would otherwise create rows owned by that blank value — and
    # since the ownership check in _owned_controller is a plain equality, a
    # second sub-less token would match the same blank value and be handed
    # the first caller's job.
    if _blank_subject(payload.get("sub")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has no subject claim",
        )
    return payload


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
    """Return the Gemini Decisions client behind POST /shopping/aisles.

    Raises RuntimeError if GOOGLE_API_KEY is not set. A named top-level so tests can
    patch ``recipeparser.adapters.api._get_decisions_client``.
    """
    api_key = os.environ.get("GOOGLE_API_KEY", "")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY not found in environment")
    from recipeparser.shopping_aisles import DecisionsClient  # noqa: PLC0415
    return DecisionsClient(api_key)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------

def _extract_image_url_from_markdown(md: str) -> Optional[str]:
    """Extract the best image URL from Jina-flavoured markdown.

    Priority:
      1. ``og:image: <url>`` meta line
      2. ``twitter:image: <url>`` meta line
      3. The first Markdown image ``![alt](url)`` that is not a badge or a logo
         (``looks_like_badge``): on an NYT page the only markdown image is the
         Edamam "Powered by" logo, and it was the hero for a day.

    A trailing ``))`` is cleaned to a single ``)``.
    """
    # 1 & 2 — og/twitter meta lines
    meta_match = re.search(
        r"(?:og|twitter):image:\s*(https?://\S+)", md
    )
    if meta_match:
        url = meta_match.group(1)
        if url.endswith("))"):
            url = url[:-1]
        return url

    # 3 — first Markdown image tag that is a photograph
    for md_match in re.finditer(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", md):
        alt, url = md_match.group(1), md_match.group(2)
        if not looks_like_badge(url, alt):
            return url

    return None


def html_to_text(markdown: str) -> str:
    """Strip Markdown formatting to produce plain text for the pipeline.

    Removes:
      - Markdown image tags ``![alt](url)``
      - Inline links ``[text](url)`` → ``text``
      - Heading markers ``#``
      - Bold/italic markers ``**`` / ``*`` / ``__`` / ``_``
      - Meta lines (``og:image:``, ``twitter:image:``)
    """
    text = markdown
    # Remove meta lines
    text = re.sub(r"(?:og|twitter):\S+:.*\n?", "", text)
    # Remove image tags entirely
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    # Convert links to their display text
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    # Remove heading markers
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r"\*{1,2}|_{1,2}", "", text)
    return text.strip()


async def _fetch_picture(image_url: str) -> Optional[Tuple[bytes, str]]:
    """The picture at *image_url* and its content type, or None if it cannot be had (logged)."""
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            response = await http.get(image_url)
            response.raise_for_status()
            content_type = response.headers.get("content-type", "image/jpeg").split(";")[0].strip()
            return response.content, content_type
    except Exception:
        logger.exception("Could not fetch %s — continuing without it.", image_url)
        return None


async def _upload_image_to_storage(
    image_url: str, recipe_id: str, ask_food: Optional[AskFood] = None
) -> Optional[str]:
    """Download *image_url*, check it is food, and store it, returning the public URL or None.

    A thin wrapper over the same ImageStore the pipeline uses: this path exists
    for URL submissions, which arrive with an address rather than bytes. With
    ``ask_food`` the picture is shown to the model first and one that is not food
    is not stored (Cayenne F-209); a check that cannot run stores it, as before.
    A picture that cannot be fetched, or is not food, is None. A storage failure
    raises ImageStoreError (ImageStore port), so the caller can report the lost
    picture on the job; it is still a recipe without a picture, not a failed job.
    """
    fetched = await _fetch_picture(image_url)
    if fetched is None:
        return None
    data, content_type = fetched
    if ask_food is not None:
        verdict = await asyncio.to_thread(check_picture, data, content_type, ask_food)
        if not verdict.keep:
            logger.info("Food check refused %s for recipe %s: %s.", image_url, recipe_id, verdict.reason)
            return None
    return await asyncio.to_thread(SupabaseImageStore().put, data, recipe_id, content_type)


def _url_source_meta(page_meta: PageMeta) -> Optional[SourceMeta]:
    """What a page states for itself: its meta description and its JSON-LD times (Cayenne F-877); None when nothing."""
    meta = SourceMeta(
        description=page_meta.description,
        prep_time=page_meta.prep_time,
        cook_time=page_meta.cook_time,
        total_time=page_meta.total_time,
    )
    if not any((meta.description, meta.prep_time, meta.cook_time, meta.total_time)):
        return None
    return meta


def _url_picture_candidates(page_meta: PageMeta, markdown: str) -> List[str]:
    """The pictures a URL import may store, in the order they are tried (Cayenne F-209).

    The page's own og/twitter image first, then the pictures its JSON-LD Recipe declares, then
    the scraper's markdown (its meta line, then its first images); badges and logos by their
    address are dropped before any is fetched. Each once, at most MAX_PICTURE_CANDIDATES.
    """
    found: List[str] = []

    def _add(url: Optional[str]) -> None:
        if url and url not in found and not looks_like_badge(url):
            found.append(url)

    _add(page_meta.image_url)
    for url in page_meta.images:
        _add(url)
    _add(_extract_image_url_from_markdown(markdown))
    for md_match in re.finditer(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)", markdown):
        if not looks_like_badge(md_match.group(2), md_match.group(1)):
            _add(md_match.group(2))
    return found[:MAX_PICTURE_CANDIDATES]


def _food_check_for(client: Any) -> AskFood:
    """The food check's model call, bound to this job's Gemini client."""
    return functools.partial(_gemini_mod.ask_is_food, client)


async def _fetch_page_meta(url: str) -> PageMeta:
    """The page's own <meta> tags — its hero image and its description.

    One GET of the page itself, with a browser user-agent (a bare client is
    served a consent wall or a 403 by the sites that matter), read before the
    scraper's markdown is consulted. Any failure — unreachable, not HTML, a
    timeout — is a page without meta, never a failed job. A non-http(s)
    scheme, an empty host, or a host that is plainly local or private
    (``is_unsafe_fetch_target``) is refused before the GET, with no DNS
    resolution performed. With ``PAGE_FETCH_PROXY`` set the GET goes through that
    proxy, and is made without it when the proxy cannot be reached.

    The GET is made with ``requests``, the client UrlReader's page fetch uses, and with its headers
    (Cayenne Fix Roadmap F-687). Through the page proxy, Dotdash Meredith's sites answered this GET
    403 when httpx made it and 200 when requests did (2026-11-20, from the production container): the
    import read the page, found no picture to try, and stored the recipe without one.
    """
    try:
        # Inside the try: urlparse raises on a malformed address ("http://[::1"), and a malformed
        # address is a page without meta, not a failed job.
        if _is_unsafe_fetch_target(url):
            return PageMeta(None, None)
        proxy = _page_fetch_proxy()
        if proxy:
            # Through the page proxy, as UrlReader's direct fetch goes; a proxy that fails is skipped.
            try:
                return await _get_page_meta(url, proxy)
            except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
                logger.warning("Page proxy %s failed for %s (%r) — fetching its meta without it.", proxy, url, exc)
        return await _get_page_meta(url, None)
    except Exception as exc:
        logger.info("Page meta unavailable for %s (%s) — falling back to the scraper's markdown.", url, exc)
        return PageMeta(None, None)


async def _get_page_meta(url: str, proxy: Optional[str]) -> PageMeta:
    """_fetch_page_meta's GET, through ``proxy`` when one is given; raises on any failure."""
    return await asyncio.to_thread(_get_page_meta_sync, url, proxy)


def _get_page_meta_sync(url: str, proxy: Optional[str]) -> PageMeta:
    proxies = {"http": proxy, "https": proxy} if proxy else None
    resp = requests.get(url, headers=_PAGE_HEADERS, timeout=15, proxies=proxies, allow_redirects=True)
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "")
    if ctype and "html" not in ctype.lower():
        return PageMeta(None, None)
    # The head is at the top; a megabyte is more than any head needs.
    return page_meta_from_html(resp.text[:1_000_000])


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class EmbedRequest(BaseModel):
    text: str


class AsyncJobResponse(BaseModel):
    """Returned immediately by POST /jobs and POST /jobs/file (fire-and-forget)."""
    job_id: str


class JobStatusResponse(BaseModel):
    """Returned by GET /jobs/{job_id}."""
    job_id: str
    status: str   # PipelineStatus.value string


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


def _require_ai(user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""))


def _require_ai_import(user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""), imports=True)


_DEFERRED_GATE_SUFFIX = ".paprikarecipes"


def _defers_ai_gate(filename: Optional[str]) -> bool:
    """A Paprika export is gated after it is read, and only if some recipe in it needs AI (owner ruling)."""
    return (filename or "").lower().endswith(_DEFERRED_GATE_SUFFIX)


def _require_ai_import_upload(
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
    file: UploadFile = File(...),
) -> bool:
    """The /jobs/file gate: the import check now, except for a .paprikarecipes upload.

    Returns True when the check was deferred to the job (``_run_ingestion_job`` makes it after the read),
    because a Cayenne restore never counts against the cap, and one with stored embeddings makes no AI call at all.
    """
    if _defers_ai_gate(file.filename):
        return True
    _ai_gate.check(user.get("sub", ""), imports=True)
    return False


class _AiRefusal(Exception):
    """The AI gate's refusal, carried to the job's error path with its sentence as the message."""


def _check_ai_after_read(user_id: str, chunks: List[Chunk]) -> None:
    """The gate for a deferred job; a refusal is the job's error.

    Some chunk runs REFINE: the full import check (pause and cap). Otherwise some chunk still calls
    Gemini (a restore without a stored embedding runs EMBED): the pause only, since restores never count.
    Otherwise (every restore has its embedding) no check.
    """
    if any(chunk_needs_ai(c) for c in chunks):
        imports = True
    elif any(chunk_calls_ai(c) for c in chunks):
        imports = False
    else:
        return
    try:
        _ai_gate.check(user_id, imports=imports)
    except HTTPException as exc:
        raise _AiRefusal(exc.detail) from exc


def _require_ai_embed(user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> None:
    _ai_gate.check(user.get("sub", ""), embed=True)


@app.post("/embed", response_model=EmbedResponse, status_code=200)
def embed_text(
    body: EmbedRequest,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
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

def _get_supabase_service_client() -> Any:
    """Return a synchronous supabase-py client using the service role key.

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
    from supabase import create_client  # type: ignore[import-not-found]
    return create_client(supabase_url, supabase_key)


def _picture_source() -> Any:
    """The bucket-picture source a Cayenne restore copies pictures with, or None without credentials."""
    client = _get_supabase_service_client()
    if client is None:
        return None
    from recipeparser.io.writers.picture_copy import BucketPictures
    return BucketPictures(os.environ.get("SUPABASE_URL", ""), client)


def _create_ingestion_job(
    job_id: str,
    user_id: str,
    source_hint: Optional[str] = None,
) -> None:
    """INSERT the initial ingestion_jobs row into Supabase.

    Called synchronously before the background task is fired so the row
    exists immediately and the Cayenne app can start polling.

    Failures are logged but NOT re-raised — a missing job row is bad UX
    but must never prevent the job from starting.
    """
    sb = _get_supabase_service_client()
    if sb is None:
        logger.warning("Job %s: Supabase credentials not set — skipping ingestion_jobs INSERT.", job_id)
        return
    now = utc_timestamp()
    try:
        sb.table("ingestion_jobs").insert({
            "id": job_id,
            "user_id": user_id,
            "status": "running",
            "stage": "IDLE",
            "progress_pct": 0,
            "recipe_count": 0,
            "skipped_count": 0,
            "skipped": [],
            "source_hint": source_hint,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }).execute()
        logger.info("Job %s: ingestion_jobs row created (user=%s).", job_id, user_id)
    except Exception:
        # Not raised — a raise here would break the endpoint contract — but this
        # is not a recoverable condition: the client only ever polls this row, so
        # with no row it will show nothing for this job, forever. The first thing
        # to check is a schema mismatch: this INSERT (and JobSink.finalize_payload)
        # write `skipped_count` / `skipped`, columns added by Cayenne migration 009,
        # and PostgREST rejects an INSERT naming a column that does not exist yet.
        logger.error(
            "Job %s: COULD NOT CREATE ingestion_jobs ROW — the client will never "
            "see this job. First suspect: a schema mismatch, e.g. missing "
            "skipped_count/skipped columns (Cayenne migration 009 not applied).",
            job_id,
            exc_info=True,
        )


def _job_error_message(name: Optional[str], exc: BaseException) -> str:
    """The job row's error_message: the user's file or URL, then what went wrong.

    A reader's refusal is a predicate about the input ("is DRM-protected: …"),
    so the two join as a sentence. Anything else keeps the "<name>: <error>"
    shape. A pasted-text job has no name and reports the error alone.
    """
    if isinstance(exc, (_AiRefusal, AIServiceTimeoutError, DailyQuotaExhaustedError, CategoryLoadError)):
        # A sentence of its own, as the endpoint (or the vision OCR, or the quota stop, or the
        # category source) worded it for the cook.
        return str(exc)
    if not name:
        return str(exc)
    if isinstance(exc, UnreadableInputError):
        return f"{name} {exc}"
    return f"{name}: {exc}"


def _job_error_reason(exc: BaseException) -> Optional[dict[str, str]]:
    """The job row's error_reason: why it failed, typed, for the client to act on (Cayenne F-480).

    Only a site that refuses automated readers has one so far: ``site_blocked``
    with the host, so Cayenne names the site and offers a screenshot or the
    recipe's text instead of parsing ``error_message``. Every other failure has
    none, and its sentence stays the whole account.
    """
    if isinstance(exc, SiteRefusedError):
        return {"code": "site_blocked", "host": exc.host}
    return None


def _finalize_ingestion_job(job_id: str, payload: dict[str, Any]) -> None:
    """UPDATE ingestion_jobs to the terminal state the JobSink built.

    The payload comes from JobSink.finalize_payload, which is where the rules
    about counts and progress live.

    A failed write is tried once more. If that fails too it is logged at ERROR and
    NOT re-raised: this runs as the job's last step, after the recipes are written,
    so there is no caller left to tell. The row is left ``running``, and the ingest
    liveness reaper (``adapters/ingest_liveness.reap_stale_ingests``) ends it: the
    caller's ``finally`` drops the job from ``_active_jobs``, so its heartbeat stops
    and the row goes stale within ``LEASE_MINUTES`` and is ended as an error with
    ``INTERRUPTED_MESSAGE``. The cook is told the import stopped rather than seeing
    it run for ever; the counts this payload carried are lost (they are in the log).
    """
    if _live_writes_blocked():
        logger.warning("Test run: skipping the finalize for job %s.", job_id)
        return
    sb = _get_supabase_service_client()
    if sb is None:
        logger.warning("Job %s: Supabase credentials not set — skipping ingestion_jobs finalize.", job_id)
        return
    for attempt in (1, 2):
        try:
            # Never over a row already ended as an error by someone else: the liveness tick ends a
            # hung job's row and cancels the job, and a job that wakes later must not overwrite
            # that ending with its own. 'cancelled' stays writable: the cancel endpoint writes the
            # status first and the job adds its counts here (Cayenne F-426).
            sb.table("ingestion_jobs").update(payload).eq("id", job_id).in_(
                "status", ["pending", "running", "cancelled"]
            ).execute()
        except Exception:  # fail-loud.bare-except-ok: retried once, then left to the liveness reaper (docstring)
            if attempt == 1:
                logger.warning("Job %s: finalizing the ingestion_jobs row failed — trying once more.", job_id,
                               exc_info=True)
                continue
            logger.error(
                "Job %s: COULD NOT FINALIZE the ingestion_jobs row (twice) — it stays running until the "
                "liveness reaper ends it. Lost payload: %s",
                job_id, payload, exc_info=True,
            )
            return
        logger.info(
            "Job %s: finalized — status=%s, recipes=%s, skipped=%s.",
            job_id, payload.get("status"), payload.get("recipe_count"), payload.get("skipped_count"),
        )
        return


def _make_stage_callback(job_id: str) -> Callable[[str], None]:
    """
    Return a synchronous ``StageChangeCallback`` that writes the new stage
    name to ``ingestion_jobs.stage`` in Supabase.

    Called from a ThreadPoolExecutor worker thread (pipeline.run runs in
    asyncio.to_thread), so we use the synchronous supabase-py client.

    Failures are logged but **re-raised** (§11.4 — FAIL LOUDLY): a silent
    failure here leaves the Cayenne app showing a stale stage label, which
    is indistinguishable from a zombie job.
    """
    supabase_url = os.environ.get("SUPABASE_URL", "")
    supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")

    def _on_stage_change(stage: str) -> None:
        job_signal.touch()
        if _live_writes_blocked():
            logger.warning("Test run: skipping the stage update for job %s.", job_id)
            return
        if not supabase_url or not supabase_key:
            logger.warning(
                "Job %s: Supabase credentials not set — cannot update stage to '%s'.",
                job_id, stage,
            )
            return
        try:
            from supabase import create_client  # type: ignore[import-not-found]
            sb = create_client(supabase_url, supabase_key)
            # Only while the row is still running: the cancel endpoint writes 'cancelled'
            # first, and a stage write must not flip it back (Cayenne F-426).
            sb.table("ingestion_jobs").update({
                "stage": stage,
                "status": "running",
                "updated_at": utc_timestamp(),
            }).eq("id", job_id).in_("status", ["pending", "running"]).execute()
            logger.debug("Job %s: stage → %s", job_id, stage)
        except Exception:
            logger.exception(
                "Job %s: failed to update ingestion_jobs.stage to '%s' — re-raising (§11.4).",
                job_id, stage,
            )
            raise

    return _on_stage_change


def _make_progress_writer(job_id: str) -> Callable[[int], None]:
    """Write one whole-percent progress update to the job row.

    Unlike the stage callback this does not re-raise: a missed percentage is a
    bar that lags, not a job whose state is unknowable. Because of that, the
    *entire* body — including building the Supabase client — runs inside the
    try/except: RecipePipeline.run's on_progress callback deliberately
    re-raises, so any exception that escaped this function would kill the
    whole import over nothing worse than a stale progress bar.
    """
    def _write(pct: int) -> None:
        job_signal.touch()
        if _live_writes_blocked():
            return
        try:
            sb = _get_supabase_service_client()
            if sb is None:
                return
            sb.table("ingestion_jobs").update({
                "progress_pct": pct,
                "updated_at": utc_timestamp(),
            }).eq("id", job_id).execute()
        except Exception:
            logger.exception("Job %s: failed to write progress %d%%.", job_id, pct)

    return _write


def _source_key_of(chunks: List[Chunk]) -> Optional[str]:
    """The source key the job's chunks carry, when they all carry the same one
    — and only when that one key is a web citation's.

    A book's chunks all carry the book; a URL's one chunk carries its host. A
    Paprika archive carries many, and answers None: no single key is true of
    it, so the row keeps the hint the endpoint set. Only a web citation's key
    is written before extraction, even when the batch carries exactly one
    book key: a running import's banner shows the hint verbatim, and a book's
    filename is what a cook expects to see there. The book's key arrives at
    finalize, once the recipes that justify it exist.
    """
    keys = {
        chunk.citation.key
        for chunk in chunks
        if chunk.citation is not None and chunk.citation.key
    }
    if len(keys) != 1:
        return None
    (key,) = keys
    citation = next(
        chunk.citation
        for chunk in chunks
        if chunk.citation is not None and chunk.citation.key == key
    )
    if citation.kind != "web":
        return None
    return key


def _update_total_chunks(job_id: str, total: int, source_hint: Optional[str] = None) -> None:
    """Record how many chunks this job will attempt, and which source they carry.

    The ingestion_jobs row is inserted before the background task is scheduled
    and the source is only read inside _run(), so the INSERT cannot carry this
    number — it arrives as an UPDATE once the reader has returned and before
    the pipeline starts. The column is nullable for exactly that window.

    Like the progress writer and unlike everything else here, this logs and
    returns rather than re-raising (§11.4's third deliberate exception): a
    missing denominator is a notice that omits "of 827", not a job whose state
    is unknowable. The entire body — including building the client, which can
    itself raise — is inside the try, which is also what keeps a deploy that
    ran before Cayenne migration 011 costing one number instead of the import.

    ``source_hint`` rides the same UPDATE (design 2026-09-11): once the reader
    has returned, the job's hint becomes the recipes' source_key, so a
    Recent-imports row opens the library on exactly what the job wrote. It is
    sent only when known; None leaves the row's hint as the endpoint set it.
    """
    if _live_writes_blocked():
        logger.warning("Test run: skipping the total_chunks update for job %s.", job_id)
        return
    try:
        sb = _get_supabase_service_client()
        if sb is None:
            return
        payload: Dict[str, Any] = {
            "total_chunks": total,
            "updated_at": utc_timestamp(),
        }
        if source_hint is not None:
            payload["source_hint"] = source_hint
        sb.table("ingestion_jobs").update(payload).eq("id", job_id).execute()
        logger.info("Job %s: total_chunks = %d, source_hint = %r.", job_id, total, source_hint)
    except Exception:
        logger.exception("Job %s: failed to write total_chunks=%d.", job_id, total)


# Process-level registry: job_id → (user_id, PipelineController)
# The user id is kept so the control endpoints can refuse a job the caller does
# not own; without it any caller who reached the API could cancel any import.
_active_jobs: Dict[str, tuple[str, PipelineController]] = {}

# job_id → the job's JobSignal (Cayenne F-426): the cancel the endpoint can reach in every
# phase of the job, including the read, before the controller has left IDLE, and the
# activity clock the liveness loop reads to tell a hung job from a slow one.
_job_signals: Dict[str, job_signal.JobSignal] = {}


def _register_job(job_id: str, user_id: str) -> PipelineController:
    """Put a new ingest job in both registries; ``_run_ingestion_job`` removes it from both."""
    controller = PipelineController(on_stage_change=_make_stage_callback(job_id))
    _job_signals[job_id] = job_signal.JobSignal()
    _active_jobs[job_id] = (user_id, controller)
    return controller


def _liveness_view() -> Dict[str, Optional[job_signal.JobSignal]]:
    """This process's jobs for the liveness tick: each with its signal, or None when paused.

    A paused job is waiting for its owner, not hung, so it must never count as stalled.
    """
    view: Dict[str, Optional[job_signal.JobSignal]] = {}
    for job_id, (_user, controller) in list(_active_jobs.items()):
        paused = controller.status in (PipelineStatus.PAUSING, PipelineStatus.PAUSED)
        view[job_id] = None if paused else _job_signals.get(job_id)
    return view


# ---------------------------------------------------------------------------
# Phase 6 helpers
# ---------------------------------------------------------------------------

_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png")
_IMAGE_CONTENT_TYPES = ("image/jpeg", "image/jpg", "image/png")
_HEIC_EXTENSIONS = (".heic", ".heif")
_HEIC_CONTENT_TYPES = ("image/heic", "image/heif")
# The installed PyMuPDF (1.27.2) fails at fitz.open() on a real WebP file, so a
# WebP upload is refused plainly rather than silently becoming a failed job —
# same shape as the HEIC refusal below.
_WEBP_EXTENSIONS = (".webp",)
_WEBP_CONTENT_TYPES = ("image/webp",)
# When a photo arrives with no extension, the temp file the reader opens needs
# one PyMuPDF recognises; the content type is the only clue left.
# An upload is copied to its temporary file this many bytes at a time.
_COPY_CHUNK_BYTES = 1024 * 1024

_IMAGE_SUFFIX_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
}
# A word-processor or plain-text document: nothing here reads one, but the cook has two ways
# in that work today, so the refusal names them rather than stopping (Cayenne F-253).
_DOCUMENT_EXTENSIONS = (".docx", ".doc", ".odt", ".rtf", ".pages", ".txt")
_DOCUMENT_CONTENT_TYPES = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/msword",
    "application/vnd.oasis.opendocument.text",
    "application/rtf",
    "text/rtf",
    "text/plain",
)
_DOCUMENT_INSTEAD = "Save it as a PDF, or copy the recipe's text and paste it here."
_HEIC_SENTENCE = "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."
_WEBP_SENTENCE = "Cayenne can't read WebP photos yet. Share it as a JPEG instead."


def _too_large_sentence(size: int, ceiling: Optional[int] = None) -> str:
    """The 413 detail: the client shows it verbatim, like the 422 sentences above.

    ``ceiling`` is the limit that refused it: ``MAX_UPLOAD_BYTES`` (the default,
    read at call time) for an import, ``MAX_PICTURE_BYTES`` for a picture.
    """
    ceiling = MAX_UPLOAD_BYTES if ceiling is None else ceiling
    # Always MB with one decimal; Cayenne's formatBytes agrees at or above 1 MB —
    # the two must stay in step if the ceiling ever drops below that.
    return (
        f"This file is {size / 1_000_000:.1f} MB. "
        f"Cayenne takes files up to {ceiling // 1_000_000} MB."
    )


def _select_reader(filename: str, content_type: str) -> str:
    """Return a reader tag from the filename extension, falling back to the content type.

    Returns one of: 'pdf', 'epub', 'paprika', 'mela', 'image'.
    A recognised extension decides on its own, whatever the content type says —
    browsers mislabel content types, and a ``.jpg`` sent as ``image/heic`` is
    still a JPEG (and a ``.docx`` sent as ``image/jpeg`` is still a ``.docx``).
    The content type is consulted only when there is no extension at all.
    Raises ValueError for anything else; its message is the sentence the endpoint
    sends as the 422 ``detail`` and the client shows verbatim (INGESTION_API.md,
    *Input media* 2), so it names the type and nothing internal.
    """
    ext = Path(filename).suffix.lower()
    if ext:
        # 1 — an extension is present: it decides on its own, recognised or not.
        #     Falling through to the content type here would let a mislabeled
        #     content type override a plainly-named file (see menu.docx below).
        if ext == ".pdf":
            return "pdf"
        if ext == ".epub":
            return "epub"
        # .paprikarecipes files are ZIP archives; this catches every one of them
        # by name, whatever content type the browser or Node sent it as.
        if ext == ".paprikarecipes":
            return "paprika"
        # A Mela library (.melarecipes, a ZIP) or one shared Mela recipe (.melarecipe, JSON),
        # decided by name whatever content type it arrives with (Mela import 5.2).
        if ext in (".melarecipes", ".melarecipe"):
            return "mela"
        if ext in _HEIC_EXTENSIONS:
            # The iOS picker hands the browser a JPEG anyway; a HEIC only
            # arrives through a share or a desktop drop, and there is no
            # decoder here yet.
            raise ValueError(_HEIC_SENTENCE)
        if ext in _WEBP_EXTENSIONS:
            # PyMuPDF 1.27.2 fails to open a real WebP file at all; refuse it
            # plainly instead of letting it become a failed job.
            raise ValueError(_WEBP_SENTENCE)
        if ext in _IMAGE_EXTENSIONS:
            return "image"
        if ext in _DOCUMENT_EXTENSIONS:
            raise ValueError(f"Cayenne can't read {ext} files yet. {_DOCUMENT_INSTEAD}")
        raise ValueError(f"Cayenne can't read {ext} files yet.")
    # 2 — no extension at all: the content type is the only clue left.
    if content_type == "application/pdf":
        return "pdf"
    if content_type == "application/epub+zip":
        return "epub"
    if content_type in _HEIC_CONTENT_TYPES:
        raise ValueError(_HEIC_SENTENCE)
    if content_type in _WEBP_CONTENT_TYPES:
        raise ValueError(_WEBP_SENTENCE)
    if content_type in _IMAGE_CONTENT_TYPES:
        return "image"
    if content_type in _DOCUMENT_CONTENT_TYPES:
        raise ValueError(f"Cayenne can't read this file yet. {_DOCUMENT_INSTEAD}")
    raise ValueError("Cayenne can't read this file yet.")


# ---------------------------------------------------------------------------
# The ingestion job both job endpoints start
# ---------------------------------------------------------------------------

def _create_restore_categories(user_id: str, chunks: List[Chunk]) -> Dict[str, List[Tuple[str, str]]]:
    """Create the categories a Cayenne restore needs and point each chunk at its leaves.

    Reads every ``_cayenne_meta`` category path and list path (the latter start below the
    account's Lists root), creates the missing nodes, then replaces the
    chunk's ``grid_categories`` with the leaves that were placed, so the writer's junction write
    links them by name. A v1 archive (no non-empty path) is left alone. A failure creating them
    is logged and the restore goes on: the leaves are linked by name wherever they already exist.

    Returns, by recipe title, the ``(leaf, reason)`` of each path that depth cut short, for the
    job to report as a refused link on that recipe (never a skipped line).
    """
    wanted = []
    for chunk in chunks:
        # Only a Cayenne restore's pre_parsed carries category and list paths.
        if chunk.input_type != InputType.PAPRIKA_CAYENNE or chunk.pre_parsed is None:
            continue
        paths = [p for p in (clean_path(p) for p in chunk.pre_parsed.category_paths) if p]
        lists = [p for p in (clean_path(p) for p in chunk.pre_parsed.list_paths) if p]
        if paths or lists:
            wanted.append((chunk, paths, lists))
    if not wanted:
        return {}
    try:
        url, key = _get_creds()
        placed = ensure_category_paths(
            user_id, [p for _, ps, _ in wanted for p in ps],
            list_paths=[p for _, _, ls in wanted for p in ls], supabase_url=url, service_key=key,
        )
    except Exception:
        logger.warning(
            "Restore: could not create the categories for user %s; linking those that exist.",
            user_id, exc_info=True,
        )
        placed = {p: p[-1] for _, ps, ls in wanted for p in ps + ls}
    too_deep: Dict[str, List[Tuple[str, str]]] = {}
    for chunk, paths, lists in wanted:
        names = []
        for path in paths + lists:
            name = placed.get(path)
            if name is None:
                continue
            names.append(name)
            if name != path[-1]:
                note = (path[-1], f"category '{path[-1]}' is nested too deep to restore")
                notes = too_deep.setdefault(chunk.pre_parsed.title, [])
                if note not in notes:
                    notes.append(note)
        chunk.pre_parsed.grid_categories = restore_grid(names)
    return too_deep


def _reporting_deep_paths(
    write: Callable[..., Any], too_deep: Dict[str, List[Tuple[str, str]]],
) -> Callable[..., Any]:
    """Wrap the recipe writer so a too-deep note reaches the job through ``on_link_refused``.

    The notes are keyed by recipe title and go out right after that recipe is written, so the
    sink's count and log name the recipe whose path was cut.
    """
    pending = {t: list(n) for t, n in too_deep.items()}

    def _write(recipe: Any, user_id: str, **kwargs: Any) -> Any:
        result = write(recipe, user_id, **kwargs)
        refuse = kwargs.get("on_link_refused")
        for leaf, reason in pending.pop(getattr(recipe, "title", None), []):
            if refuse is not None:
                refuse({"category_id": leaf, "reason": reason})
        return result

    return _write


def _note_refusal(host: str, refused: bool) -> None:
    """Record (``refused``) or clear ``host`` in the shared refusal record; never raises.

    The client is None in a test run and without credentials, so nothing is written then; an
    empty host (an address without one) is never written either.
    """
    if not host:
        return
    try:
        sb = _get_supabase_service_client()
        if sb is None:
            return
        (refusing_hosts.record_refusal if refused else refusing_hosts.clear_refusal)(sb, host)
    except Exception:
        logger.exception("Could not update the refusal record for %s.", host)


async def _run_ingestion_job(
    job_id: str,
    user_id: str,
    controller: PipelineController,
    read: Callable[[], Awaitable[Tuple[Any, List[Chunk]]]],
    failure_name: Optional[str],
    log_label: str,
    gate_after_read: bool = False,
    url_host: Optional[str] = None,
    pictures_lost: Optional[List[Tuple[Optional[str], str]]] = None,
) -> None:
    """Run one ingestion job to its end: the half ``POST /jobs`` and ``POST /jobs/file`` share.

    ``read`` produces the Gemini client and the chunks, and is all that differs
    between a URL, a pasted text and a file. Everything after it is the same: the
    category map, the sink, progress, the pipeline, and the job row's last write.
    A failure in ``read`` or after it finishes the row as an error, worded with
    ``failure_name`` (the URL or the file name).

    ``gate_after_read`` is set for a .paprikarecipes upload, which the endpoint did not gate:
    once the chunks are read, the import gate runs if any of them needs AI, and the pause alone if
    only an EMBED call is left. A restore with stored embeddings (no AI call) runs at the cap and
    while paused; one without them is covered by the pause but never by the cap.

    ``url_host`` is set only for a job that fetched a web address: a clean finish that wrote a
    recipe clears that host from the refusal record, and a SiteRefusedError records it. A page
    that came back very short and gave no recipe is an error, not a page without one (Cayenne
    F-914). A pasted text never sets it.

    ``pictures_lost`` is filled by ``read`` with each ``(label, reason)`` picture it could not
    store (a URL import stores its page picture before the pipeline runs); once the sink exists
    each is counted on the job as the pipeline's own lost pictures are.
    """
    # NOTE: Do NOT call controller.transition("start") here.
    # RecipePipeline.run() calls it internally (IDLE → RUNNING).
    # Calling it here first would cause an invalid double-transition.
    sink = None
    signal = _job_signals.setdefault(job_id, job_signal.JobSignal())
    with usage.attributed(user_id, "import", job_id, get_client=_get_supabase_service_client), \
            job_signal.active(signal):
        try:
            client, chunks = await read()
            # The read can be most of a photo's job (its OCR is the read): stop here if it was
            # cancelled meanwhile, before any recipe is written.
            job_signal.checkpoint()
            if gate_after_read:
                await asyncio.to_thread(_check_ai_after_read, user_id, chunks)

            too_deep = await asyncio.to_thread(_create_restore_categories, user_id, chunks)
            category_source = SupabaseCategorySource()
            category_ids = category_source.load_category_ids(user_id)
            sink = JobSink(
                job_id=job_id,
                user_id=user_id,
                category_ids=category_ids,
                write=_reporting_deep_paths(write_recipe_to_supabase, too_deep),
                consume=_ai_gate.consume_recipe,
                on_cap=controller.request_cancel,
            )
            for label, reason in pictures_lost or []:
                sink.on_picture_lost(label, reason)
            # For the closing note only; consume_recipe is what enforces the cap. A failed read
            # must not fail the import, so it falls back to a note without the number.
            try:
                allowance = await asyncio.to_thread(_ai_gate.allowance, user_id)
                sink.cap = allowance.recipe_cap if allowance is not None else None
            except Exception:
                logger.exception("Job %s: could not read the recipe allowance for the cap note.", job_id)
            write_progress = _make_progress_writer(job_id)

            def _on_progress(stage: str, completed: int, total: int) -> None:
                before = len(sink.progress_updates)
                sink.on_progress(stage, completed, total)
                if len(sink.progress_updates) > before:
                    write_progress(sink.progress_updates[-1])

            # RecipePipeline.run() transitions IDLE→RUNNING internally,
            # processes all chunks (with per-chunk error isolation), then
            # transitions RUNNING→IDLE on success.
            pipeline = RecipePipeline(
                client=client,
                controller=controller,
                category_source=category_source,
                image_store=SupabaseImageStore(),
                picture_source=_picture_source() if any(
                    c.input_type == InputType.PAPRIKA_CAYENNE for c in chunks
                ) else None,
                food_check=_food_check_for(client),
            )
            await asyncio.to_thread(_update_total_chunks, job_id, len(chunks), _source_key_of(chunks))
            await asyncio.to_thread(
                lambda: pipeline.run(
                    chunks,
                    on_progress=_on_progress,
                    user_id=user_id,
                    on_result=sink.on_result,
                    on_skip=sink.on_skip,
                    on_tags=sink.on_tags,
                    on_tag_failed=sink.on_tag_failed,
                    on_picture_lost=sink.on_picture_lost,
                )
            )
            logger.info(
                "Job %s completed — %d recipe(s), %d skipped, %d refused link(s), lost tag write(s) or picture(s).",
                job_id, sink.recipe_count, sink.skipped_count, sink.refused_link_count,
            )
            stopped = controller.cancel_requested or signal.cancelled
            if (
                url_host and not stopped and sink.recipe_count == 0 and sink.skipped_count == 0
                and any(c.text for c in chunks) and all(is_short_page(c.text) for c in chunks)
            ):
                raise UrlFetchError(f"came back almost empty. {PASTE_INSTEAD}")
            await asyncio.to_thread(
                _finalize_ingestion_job,
                job_id,
                # The controller is back at IDLE by now, so the flag is the only
                # thing that still knows the user pressed Cancel (spec 5.1). The signal
                # also knows a cancel that came before the controller left IDLE.
                sink.finalize_payload(True, cancelled=controller.cancel_requested or signal.cancelled),
            )
            if url_host and sink.recipe_count > 0 and not stopped:
                await asyncio.to_thread(_note_refusal, url_host, False)
        except JobCancelledError:
            # Stopped by its owner at a checkpoint (Cayenne F-426): not a failure. The row
            # already reads 'cancelled' (the endpoint wrote it); this adds the counts, and
            # the recipes written before the cancel stay.
            logger.info("%s %s stopped: cancelled by its owner.", log_label, job_id)
            payload = (
                sink.finalize_payload(True, cancelled=True)
                if sink is not None
                else {"status": "cancelled", "stage": "DONE", "updated_at": utc_timestamp()}
            )
            await asyncio.to_thread(_finalize_ingestion_job, job_id, payload)
        except Exception as exc:
            if isinstance(exc, _AiRefusal):
                logger.warning("%s %s refused by the AI gate: %s", log_label, job_id, exc)
            else:
                logger.error("%s %s failed: %s", log_label, job_id, exc, exc_info=True)
            # Transition to IDLE via "error" event.  The FSM allows this from
            # RUNNING, PAUSING, and RESUMING states.  If the pipeline never
            # started (e.g. a reader raised before pipeline.run()), the controller
            # is still IDLE and the transition is a no-op (logs a warning).
            controller.transition("error")
            message = _job_error_message(failure_name, exc)
            payload = (
                sink.finalize_payload(False, message)
                if sink is not None
                else {"status": "error", "stage": "ERROR", "error_message": message}
            )
            reason = _job_error_reason(exc)
            if reason is not None:
                payload["error_reason"] = reason
            if isinstance(exc, SiteRefusedError):
                await asyncio.to_thread(_note_refusal, exc.host, True)
            await asyncio.to_thread(_finalize_ingestion_job, job_id, payload)
        finally:
            _active_jobs.pop(job_id, None)
            _job_signals.pop(job_id, None)



# ---------------------------------------------------------------------------
# POST /jobs  — canonical URL/text fire-and-forget endpoint
# ---------------------------------------------------------------------------

_SOURCE_URL_MAX = 2000


class JobsRequest(BaseModel):
    """Request body for POST /jobs."""
    url: Optional[str] = None
    text: Optional[str] = None
    # The web address a pasted text came from: kept as the recipe's source, never fetched.
    source_url: Optional[str] = None


@app.post("/jobs", response_model=AsyncJobResponse, status_code=202)
async def submit_job(
    body: JobsRequest,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
    _gate: None = Depends(_require_ai_import),
    idempotency_key: Optional[str] = Header(default=None, alias=_IDEMPOTENCY_HEADER),
) -> AsyncJobResponse:
    """Fire-and-forget URL or text ingestion job.

    Returns 202 + ``{ job_id }`` immediately.  The pipeline runs in the
    background via ``asyncio.to_thread()``.  Recipes appear in the app
    automatically when PowerSync syncs the new ``recipes`` row written by
    the pipeline.
    """
    if not body.url and not body.text:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Either 'url' or 'text' must be provided.",
        )

    if body.source_url is not None:
        if not body.text or body.url:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="'source_url' is accepted only together with 'text'.",
            )
        if len(body.source_url) > _SOURCE_URL_MAX or not body.source_url.lower().startswith("https://"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"'source_url' must be an https address of at most {_SOURCE_URL_MAX} characters.",
            )

    user_id: str = user.get("sub", "")
    with _idempotency.once(user_id, idempotency_key) as slot:
        if slot.replay is not None:
            return AsyncJobResponse(**slot.replay)
        job_id = str(uuid.uuid4())
        controller = _register_job(job_id, user_id)
        pictures_lost: List[Tuple[Optional[str], str]] = []

        async def _read() -> Tuple[Any, List[Chunk]]:
            client = _get_client()
            source_text: str
            source_url: Optional[str] = body.source_url
            stored_image_url: Optional[str] = None

            page_meta = PageMeta(None, None)
            if body.url:
                source_url = body.url
                # UrlReader is the one place that decides what a fetched URL means: the Jina
                # fetch, its timeout, and every refusal (an HTTP error, a timeout, a blank page,
                # a bot-protection challenge) as a UrlFetchError. This endpoint kept its own copy
                # until 2026-09-28, and #54's reader fix was dead code here until #55 copied it
                # (RecipeParser#57, Fix Roadmap F-014). The reader is synchronous, so it runs in
                # a thread.
                [fetched] = await asyncio.to_thread(UrlReader().read, body.url)
                markdown_text = fetched.text
                # The page's own head first (og:image, the description), the
                # scraper's markdown second: the markdown dropped both on the
                # NYT page of 2026-09-12 and offered a logo instead.
                page_meta = await _fetch_page_meta(body.url)
                # Tried in order, the first that is food stored (F-209): a page whose og:image
                # is its logo or an advert falls through to the recipe's own photo.
                recipe_id_for_img = str(uuid.uuid4())
                ask_food = _food_check_for(client)
                for candidate in _url_picture_candidates(page_meta, markdown_text):
                    try:
                        stored_image_url = await _upload_image_to_storage(candidate, recipe_id_for_img, ask_food)
                    except ImageStoreError as exc:
                        # Storage itself refused: the next candidate would fare no better. The
                        # recipe goes without a picture and the job says so.
                        logger.error("Job %s: the page picture could not be stored: %s", job_id, exc)
                        pictures_lost.append((body.url, f"the picture could not be stored: {exc}"))
                        break
                    if stored_image_url:
                        break
                source_text = html_to_text(markdown_text)
            else:
                source_text = (body.text or "").strip()

            # Build a single URL/text chunk for the pipeline.
            # Both URL-scraped and raw-text paths use InputType.URL so the
            # pipeline routes them through the full EXTRACT→REFINE→…→ASSEMBLE
            # sequence.  source_url is None for raw-text submissions.
            # A list of one, so _run_ingestion_job takes the same shape here
            # as it does from the file endpoint.
            # The page's description is the page's own statement, so it rides
            # SourceMeta and beats the model's reading, as a Paprika entry's does.
            chunks = [
                Chunk(
                    text=source_text,
                    input_type=InputType.URL,
                    source_url=source_url,
                    image_url=stored_image_url,
                    citation=web_citation(source_url) if source_url else None,
                    meta=_url_source_meta(page_meta),
                )
            ]
            return client, chunks

        _create_ingestion_job(job_id, user_id, source_hint=body.url or None)
        asyncio.create_task(_run_ingestion_job(
            job_id, user_id, controller, _read, body.url, "Job",
            url_host=host_of(body.url) if body.url else None,
            pictures_lost=pictures_lost,
        ))
        slot.done({"job_id": job_id})
        return AsyncJobResponse(job_id=job_id)


# ---------------------------------------------------------------------------
# POST /jobs/file  — canonical file upload fire-and-forget endpoint
# ---------------------------------------------------------------------------

@app.post("/jobs/file", response_model=AsyncJobResponse, status_code=202)
async def submit_file_job(
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
    gate_after_read: bool = Depends(_require_ai_import_upload),
    idempotency_key: Optional[str] = Header(default=None, alias=_IDEMPOTENCY_HEADER),
) -> AsyncJobResponse:
    """Fire-and-forget file upload ingestion job.

    Accepts PDF, EPUB, .paprikarecipes, .melarecipes / .melarecipe or a photo (JPEG or PNG).  Routes
    to the correct reader via ``_select_reader()``.  Returns 202 +
    ``{ job_id }`` immediately.
    """
    filename = file.filename or ""
    content_type = file.content_type or ""

    try:
        reader_tag = _select_reader(filename, content_type)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc

    user_id: str = user.get("sub", "")
    with _idempotency.once(user_id, idempotency_key) as slot:
        if slot.replay is not None:
            return AsyncJobResponse(**slot.replay)
        # The upload goes to a temporary file in 1 MB pieces (readers take a path), so a large
        # Paprika library is never held in memory. Starlette has already spooled the body to disk.
        suffix = Path(filename).suffix or _IMAGE_SUFFIX_BY_TYPE.get(content_type, ".bin")
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            await asyncio.to_thread(shutil.copyfileobj, file.file, tmp, _COPY_CHUNK_BYTES)
            tmp_path = tmp.name
            size = tmp.tell()

        # The ceiling (config.MAX_UPLOAD_BYTES), after the type check so a small .docx is still a 422.
        # A Paprika or Mela library export is exempt: it is a whole library with its photos, not a
        # single item, and its reader takes one entry at a time, bounding each. One shared Mela
        # recipe (.melarecipe) is a single item and keeps the ceiling (owner ruling 2026-11-18).
        library = reader_tag == "paprika" or (reader_tag == "mela" and suffix.lower() == ".melarecipes")
        if not library and size > MAX_UPLOAD_BYTES:
            os.unlink(tmp_path)
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=_too_large_sentence(size),
            )
        job_id = str(uuid.uuid4())
        controller = _register_job(job_id, user_id)

        async def _read() -> Tuple[Any, List[Chunk]]:
            try:
                client = _get_client()
                # Use the appropriate reader to produce List[Chunk].
                # The pipeline's stage router (_get_stages) inspects each
                # chunk's input_type and routes accordingly:
                #   PDF / EPUB          → full pipeline (EXTRACT→…→ASSEMBLE)
                #   IMAGE               → full pipeline (EXTRACT→…→ASSEMBLE)
                #   PAPRIKA_LEGACY      → full pipeline (EXTRACT→…→ASSEMBLE)
                #   MELA                → full pipeline (EXTRACT→…→ASSEMBLE)
                #   PAPRIKA_CAYENNE + embedding  → ASSEMBLE only ($0)
                #   PAPRIKA_CAYENNE no embedding → EMBED + ASSEMBLE (1 call)
                if reader_tag == "pdf":
                    # With the client, a scan is transcribed rather than refused (Input media 1).
                    chunks = await asyncio.to_thread(_PdfReader(client=client).read, tmp_path)
                elif reader_tag == "epub":
                    chunks = await asyncio.to_thread(_EpubReader().read, tmp_path)
                elif reader_tag == "image":
                    # A model call inside the reader: the OCR is the read.
                    chunks = await asyncio.to_thread(_ImageReader(client).read, tmp_path)
                elif reader_tag == "mela":
                    chunks = await asyncio.to_thread(_MelaReader().read, tmp_path)
                else:  # paprika
                    chunks = await asyncio.to_thread(_PaprikaReader().read, tmp_path)
            finally:
                os.unlink(tmp_path)
            return client, chunks

        _create_ingestion_job(job_id, user_id, source_hint=filename or None)
        asyncio.create_task(
            _run_ingestion_job(
                job_id, user_id, controller, _read, filename, "File job", gate_after_read=gate_after_read
            )
        )
        slot.done({"job_id": job_id})
        return AsyncJobResponse(job_id=job_id)


def _owned_controller(job_id: str, user: dict[str, Any]) -> PipelineController:
    """Return the caller's own job, or 404.

    Not 403 for someone else's job: that would confirm the id exists and make
    the registry enumerable.

    A blank caller subject is refused outright, independently of whether it
    matches the stored owner: _verify_supabase_jwt already rejects a blank
    subject before a real request can reach here, but this is a second line
    of defence — a blank subject must never match anything, including a
    registry entry that (via some future bug, or a pre-fix leftover row) is
    itself owned by a blank value.
    """
    sub = user.get("sub", "")
    entry = _active_jobs.get(job_id)
    if _blank_subject(sub) or entry is None or entry[0] != sub:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job '{job_id}' not found.",
        )
    return entry[1]


# ---------------------------------------------------------------------------
# POST /jobs/recategorize  — queue a bulk recategorise (philosophy spec 6.1)
# ---------------------------------------------------------------------------

class RecategorizeRequest(BaseModel):
    """Request body for POST /jobs/recategorize."""
    category_ids: list[str]


@app.post("/jobs/recategorize", response_model=AsyncJobResponse, status_code=202)
def submit_recategorize_job(
    body: RecategorizeRequest,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
    _gate: None = Depends(_require_ai),
) -> AsyncJobResponse:
    """Queue a bulk recategorise over the caller's whole library.

    The client does NOT insert this row. ``ingestion_jobs`` carries a
    SELECT-only policy, so a PowerSync insert is rejected 42501 and the
    connector drops it silently — which is why the capability sat unreachable
    from the day it was specified until 2026-09-13. This endpoint holds the
    service role and does the two things that must not be trusted to a device:
    it checks the caller owns every id, and it expands each one to its subtree.

    Returns 202 + ``{ job_id }``; ``RecatWorker`` picks the row up on its next
    poll. Nothing runs without this call.
    """
    user_id: str = user.get("sub", "")
    requested = [cid for cid in dict.fromkeys(body.category_ids) if cid]
    if not requested:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="No categories given: a recategorise job needs at least one.",
        )

    sb = _get_supabase_service_client()
    if sb is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recipe AI is not configured to queue this job.",
        )

    rows = (
        sb.table("categories").select("id,name,parent_id,is_lists_root").eq("user_id", user_id).execute().data or []
    )
    owned = {r["id"] for r in rows if r.get("id")}
    unknown = [cid for cid in requested if cid not in owned]
    if unknown:
        # The count, never the ids: echoing them back would confirm which of a
        # guessed set exist, and this is the one place a caller names rows it may
        # not own. Same reasoning as _owned_controller's 404-not-403.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{len(unknown)} of {len(requested)} categories were not found.",
        )

    # Lists are the user's own bookkeeping, never a taxonomy: refuse the Lists
    # root and anything under it before a job exists.
    listed = {r["id"] for r in rows if r.get("id") and r.get("is_lists_root")}
    if any(root_of(cid, rows) in listed for cid in requested):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Lists can't be tagged automatically.",
        )

    # D4: a folder offers its subtree. Expanded here, with the same walk the
    # worker builds its axes from, so what the job carries and what the model is
    # offered cannot drift apart.
    expanded: list[str] = []
    for cid in requested:
        for descendant in descendants_of(cid, rows):
            if descendant not in expanded:
                expanded.append(descendant)

    names = [r["name"] for r in rows if r.get("id") in set(requested)]
    hint = ", ".join(n for n in names if n)[:80]

    job_id = str(uuid.uuid4())
    now = utc_timestamp()
    try:
        sb.table("ingestion_jobs").insert({
            "id": job_id,
            "user_id": user_id,
            "kind": "recategorize",
            # pending, not running: the worker claims it, and the claim is the
            # compare-and-swap that stops two workers taking the same job.
            "status": "pending",
            "stage": "IDLE",
            "progress_pct": 0,
            "recipe_count": 0,
            "skipped_count": 0,
            "skipped": [],
            "params": {"category_ids": expanded},
            "source_hint": hint,
            "error_message": None,
            "created_at": now,
            "updated_at": now,
        }).execute()
    except Exception as exc:  # noqa: BLE001
        # Unlike the ingest insert, this one IS raised: there is no background work
        # already running that the row merely describes. If the row is not there,
        # nothing will ever happen, and the caller needs to know now.
        logger.exception("Could not queue recategorise job for user %s.", user_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not queue the job.",
        ) from exc

    logger.info(
        "Recategorise job %s queued (user=%s, %d requested -> %d with descendants).",
        job_id, user_id, len(requested), len(expanded),
    )
    return AsyncJobResponse(job_id=job_id)


# ---------------------------------------------------------------------------
# GET /jobs/{job_id}  — status polling
# ---------------------------------------------------------------------------

@app.get("/jobs/{job_id}", response_model=JobStatusResponse)
def get_job_status(
    job_id: str,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
) -> JobStatusResponse:
    """Return the current FSM status of the caller's running job.

    Returns 404 if the job is not in the active registry (already completed
    or never existed) or is not owned by the caller.
    """
    controller = _owned_controller(job_id, user)
    return JobStatusResponse(job_id=job_id, status=controller.status.value)


# ---------------------------------------------------------------------------
# POST /jobs/{job_id}/pause|resume|cancel  — control endpoints
# ---------------------------------------------------------------------------

@app.post("/jobs/{job_id}/pause", status_code=200)
def pause_job(job_id: str, user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> dict[str, str]:
    """Request a pause on the caller's running job."""
    controller = _owned_controller(job_id, user)
    controller.request_pause()
    return {"job_id": job_id, "status": controller.status.value}


@app.post("/jobs/{job_id}/resume", status_code=200)
def resume_job(job_id: str, user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> dict[str, str]:
    """Resume the caller's paused job."""
    controller = _owned_controller(job_id, user)
    controller.request_resume()
    return {"job_id": job_id, "status": controller.status.value}


@app.post("/jobs/{job_id}/cancel", status_code=200)
def cancel_job(job_id: str, user: dict[str, Any] = Depends(_verify_supabase_jwt)) -> dict[str, str]:
    """Cancel the caller's job: 200 when it is now cancelled, 404 or 409 when nothing could be.

    The row is the one source of truth (Cayenne F-426). Cancelling writes
    ``status = 'cancelled'`` to it at once, for both kinds:

    - a recategorise job runs in the background worker, possibly in another process and
      possibly not started yet, which reads the row between batches;
    - an ingest job runs in this process, so its ``JobSignal`` is set as well and the job
      stops at its next checkpoint: between stages, between chunks, between Gemini
      retries and inside a back-off wait. Recipes it already wrote stay; it then adds its
      counts to the row. Another instance running it learns from the row on its next
      liveness tick.

    Until 2026-10-18 an ingest cancel only asked the job's in-memory controller, which
    ignored it while the job was still reading its source (``invalid transition (idle,
    'cancel')``) — the whole of a photo's OCR — and answered 200 regardless. Now 404 means
    no such job of the caller's (never 403: someone else's job must not be told apart from
    none), and 409 means it has already finished.

    The client cannot make the row write itself: ``ingestion_jobs`` is SELECT-only to it
    (philosophy spec 6.3, amended 2026-09-13).
    """
    sub = user.get("sub", "")
    if _blank_subject(sub):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")
    entry = _active_jobs.get(job_id)
    local = entry is not None and entry[0] == sub
    row = _owned_job_row(job_id, sub)
    if row is None and not local:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Job '{job_id}' not found.")

    if row is not None:
        current = row.get("status")
        if current not in ("pending", "running"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Job '{job_id}' has already finished ({current}).",
            )
        sb = _get_supabase_service_client()
        if sb is not None:
            sb.table("ingestion_jobs").update({
                "status": "cancelled",
                "updated_at": utc_timestamp(),
            }).eq("id", job_id).eq("user_id", sub).in_("status", ["pending", "running"]).execute()
        if row.get("kind") == "recategorize":
            logger.info("Recategorise job %s cancelled by its owner.", job_id)
            return {"job_id": job_id, "status": "cancelled"}

    if local:
        signal = _job_signals.get(job_id)
        if signal is not None:
            signal.cancel()
        assert entry is not None
        controller = entry[1]
        # The controller only takes a cancel once the pipeline is running; before that the
        # signal alone stops the job, and asking the controller would only log a warning.
        if controller.status != PipelineStatus.IDLE:
            controller.request_cancel()
    logger.info("Ingest job %s cancelled by its owner%s.", job_id, "" if local else " (not running here)")
    return {"job_id": job_id, "status": "cancelled"}


def _owned_job_row(job_id: str, sub: str) -> Optional[dict[str, Any]]:
    """The caller's own job row (any kind), or None.

    None covers: no such row, not the caller's, and no Supabase configured (tests, the
    desktop app). A failed read is None too: the in-process registry still answers for a
    job running here, and anything else is a 404 the client words as "couldn't be
    cancelled" — better than a 500 for a read that may succeed a moment later.
    """
    sb = _get_supabase_service_client()
    if sb is None:
        return None
    try:
        rows = (
            sb.table("ingestion_jobs").select("id,status,kind")
            .eq("id", job_id).eq("user_id", sub)
            .limit(1).execute().data or []
        )
    except Exception:  # noqa: BLE001
        logger.exception("Could not read job %s while cancelling.", job_id)
        return None
    return rows[0] if rows else None


# ---------------------------------------------------------------------------
# POST/DELETE /recipes/{recipe_id}/image — the cook's own picture
# ---------------------------------------------------------------------------

class RecipeImageResponse(BaseModel):
    """Returned by POST and DELETE /recipes/{recipe_id}/image."""
    image_url: Optional[str] = None


# A picture chosen in the editor is never read by the extractor: it is stored
# and handed back to the browser, which is why this list is wider than
# `_select_reader`'s. WebP and GIF are refused there because PyMuPDF cannot open
# them for OCR; nothing opens this one, so every format a browser renders is
# welcome. HEIC is not one of them — no browser decodes it — so the OCR path's
# sentence is reused verbatim rather than letting a cook store a picture that
# would show as a broken image on every device.
_PICTURE_TYPE_BY_EXTENSION = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_PICTURE_CONTENT_TYPES = {
    "image/jpeg": "image/jpeg",
    "image/jpg": "image/jpeg",
    "image/png": "image/png",
    "image/webp": "image/webp",
    "image/gif": "image/gif",
}


def _select_picture_type(filename: str, content_type: str) -> str:
    """Return the content type to store a cook's picture under.

    The extension decides when there is one, for `_select_reader`'s reason: a
    browser's content type is a guess and a plainly named file is not. Raises
    ValueError whose message is the 422 ``detail`` the client shows verbatim.
    """
    ext = Path(filename).suffix.lower()
    if ext:
        if ext in _HEIC_EXTENSIONS:
            raise ValueError(_HEIC_SENTENCE)
        if ext in _PICTURE_TYPE_BY_EXTENSION:
            return _PICTURE_TYPE_BY_EXTENSION[ext]
        raise ValueError(f"Cayenne can't use {ext} files as a picture.")
    if content_type in _HEIC_CONTENT_TYPES:
        raise ValueError(_HEIC_SENTENCE)
    if content_type in _PICTURE_CONTENT_TYPES:
        return _PICTURE_CONTENT_TYPES[content_type]
    raise ValueError("Cayenne can't use this file as a picture.")


def _versioned(url: str, stamp: int) -> str:
    """``url`` with a cache-busting ``v`` parameter.

    The object key is the recipe id, so a replacement picture lands on the
    address the old one had: without this the browser, the service worker and
    Supabase's CDN all keep showing the picture the cook has just replaced. The
    stamp travels in ``recipes.image_url``, so every device that syncs the row
    fetches the new picture and none of them fetch it twice.
    """
    return f"{url}{'&' if '?' in url else '?'}v={stamp}"


async def _owned_recipe_client(recipe_id: str, user_id: str) -> Any:
    """The service client, having confirmed the caller owns ``recipe_id``.

    404, never 403, for a recipe the caller does not own — `_owned_controller`'s
    reasoning: a row someone else owns must not be distinguishable from one that
    does not exist, or the table becomes enumerable by id.
    """
    sb = _get_supabase_service_client()
    if sb is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recipe AI is not configured to store pictures.",
        )
    try:
        query = sb.table("recipes").select("id").eq("id", recipe_id).eq("user_id", user_id).limit(1)
        rows = await asyncio.to_thread(lambda: query.execute().data or [])
    except Exception as exc:  # noqa: BLE001
        logger.exception("Could not read recipe %s while changing its picture.", recipe_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not reach the recipe.",
        ) from exc
    if not rows:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Recipe '{recipe_id}' not found.")
    return sb


async def _write_image_url(
    sb: Any, recipe_id: str, user_id: str, image_url: Optional[str], image_source: Optional[str] = None,
) -> None:
    """Write ``image_url`` and ``image_source`` on the recipe together, or fail the request.

    One update, so no device ever syncs a picture carrying the other picture's
    marker (AI recipe picture, D6). ``image_source`` is null for anything but a
    generated picture, which is what clears the marker when a photo replaces it.

    Raised, not logged and swallowed as the ingestion path does with a hero
    image: there the picture is a bonus on a recipe that is being created
    anyway, here it is the whole request, and a cook told "saved" over a row
    that did not change would have no way to tell.
    """
    try:
        update = (
            sb.table("recipes")
            .update({"image_url": image_url, "image_source": image_source})
            .eq("id", recipe_id)
            .eq("user_id", user_id)
        )
        await asyncio.to_thread(update.execute)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Could not write image_url for recipe %s.", recipe_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not save the picture.",
        ) from exc


@app.post("/recipes/{recipe_id}/image", response_model=RecipeImageResponse, status_code=200)
async def set_recipe_image(
    recipe_id: str,
    file: UploadFile = File(...),
    source: Optional[str] = Form(None),
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
) -> RecipeImageResponse:
    """Store a picture the cook chose in the editor and hand back its URL.

    The bucket keeps its single writer: the client holds no service-role key and
    no storage policy is widened for it (Cayenne's SUPABASE_CONFIGURATION.md,
    *Storage*). The device does not write ``image_url`` for its own sake either
    — PowerSync delivers the row this endpoint updates — so one place decides
    what a recipe's picture is.

    ``source=generated`` marks the picture as AI-generated (``image_source``);
    omitted, the column is written null. Any other value is a 422.

    422 for a file that is not a picture, 413 over the ceiling, 404 for a recipe
    the caller does not own, 200 + ``{ image_url }`` otherwise.
    """
    if source is not None and source != "generated":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown picture source '{source}'.",
        )
    filename = file.filename or ""
    try:
        content_type = _select_picture_type(filename, file.content_type or "")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    # The picture ceiling (config.MAX_PICTURE_BYTES, lower than an import's) and
    # `/jobs/file`'s sentence, after the type check for the same reason: a small
    # file of the wrong kind is a 422, not a 413.
    size = file.size
    data: Optional[bytes] = None
    if size is None:
        data = await file.read()
        size = len(data)
    if size > MAX_PICTURE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=_too_large_sentence(size, MAX_PICTURE_BYTES),
        )
    if data is None:
        data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="That picture is empty.")

    user_id: str = user.get("sub", "")
    sb = await _owned_recipe_client(recipe_id, user_id)

    store = SupabaseImageStore()
    try:
        public_url = await asyncio.to_thread(store.put, data, recipe_id, content_type)
    except ImageStoreError as exc:
        logger.error("Recipe %s: the new picture could not be stored: %s", recipe_id, exc)
        public_url = None
    if not public_url:
        # A storage failure (ImageStoreError) or credentials the process does not have (None).
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not store the picture.",
        )
    # A JPEG replaced by a PNG is a second object under a second key; the old one
    # is now unreachable and would be paid for for ever. The key kept is the one put()
    # wrote, read from its URL: put() scales a large picture to a JPEG, so the type the
    # upload named is not always the object's.
    written = public_url.split("?", 1)[0].rsplit("/", 1)[-1]
    await asyncio.to_thread(store.remove, recipe_id, written)

    image_url = _versioned(public_url, int(time.time()))
    await _write_image_url(sb, recipe_id, user_id, image_url, source)
    logger.info("Recipe %s took a new picture (%s, %d bytes).", recipe_id, content_type, len(data))
    return RecipeImageResponse(image_url=image_url)


@app.delete("/recipes/{recipe_id}/image", response_model=RecipeImageResponse, status_code=200)
async def clear_recipe_image(
    recipe_id: str,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
) -> RecipeImageResponse:
    """Clear a recipe's picture: the objects go, and ``image_url`` becomes null.

    404 for a recipe the caller does not own, 200 + ``{ image_url: null }``
    otherwise — including for a recipe that had no picture, since the state the
    caller asked for is the state it is in.
    """
    user_id: str = user.get("sub", "")
    sb = await _owned_recipe_client(recipe_id, user_id)
    await _write_image_url(sb, recipe_id, user_id, None)
    # After the column, not before: a cook whose objects were deleted and whose
    # row still cited them would see a broken image on every device.
    await asyncio.to_thread(SupabaseImageStore().remove, recipe_id)
    logger.info("Recipe %s lost its picture.", recipe_id)
    return RecipeImageResponse(image_url=None)


class PictureRequest(BaseModel):
    """What POST /recipes/{recipe_id}/image/generate is told: the draft as it is on screen (design D5)."""
    title: str
    description: Optional[str] = None
    ingredients: List[str] = Field(default_factory=list, max_length=200)


_NO_PICTURE = "Could not make a picture for this recipe."
_PICTURE_SERVICE_UNAVAILABLE = "The picture service is unavailable. Try again later."


@app.post(
    "/recipes/{recipe_id}/image/generate",
    status_code=200,
    response_class=Response,
    responses={200: {"content": {"image/jpeg": {}}}},
)
async def generate_recipe_image(
    recipe_id: str,
    body: PictureRequest,
    user: dict[str, Any] = Depends(_verify_supabase_jwt),
    _gate: None = Depends(_require_ai),
) -> Response:
    """A generated picture of the recipe's dish, as JPEG bytes. Nothing is stored.

    The cook previews it in the editor as a pending picture; Save stores it through
    POST /recipes/{id}/image with source=generated (AI recipe picture, D4). The
    ownership read comes first so a stranger's id costs no Gemini call.

    404 not the caller's recipe; 422 blank title or no image in the reply; 503 no
    key, quota, or Gemini down; 504 past PICTURE_TIMEOUT_SECS.
    """
    if not body.title.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="A picture needs the recipe's title.",
        )
    user_id: str = user.get("sub", "")
    await _owned_recipe_client(recipe_id, user_id)
    prompt = build_picture_prompt(body.title, body.description, body.ingredients)
    try:
        client = _get_client()
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Recipe AI is not configured to make pictures.",
        ) from exc
    def _make_picture() -> bytes:
        data, _mime = generate_picture(client, prompt)
        return to_jpeg(data)

    try:
        with usage.attributed(user_id, "picture", get_client=_get_supabase_service_client):
            jpeg = await asyncio.to_thread(_make_picture)
    except NoPictureError as exc:
        logger.warning("No picture for recipe %s: %s", recipe_id, exc)
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=_NO_PICTURE) from exc
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="Making the picture took too long. Try again.",
        ) from exc
    except httpx.HTTPError as exc:
        logger.warning("The picture service was unreachable for recipe %s: %s", recipe_id, exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_PICTURE_SERVICE_UNAVAILABLE,
        ) from exc
    except genai_errors.APIError as exc:
        logger.warning("Gemini refused a picture for recipe %s: %s", recipe_id, exc)
        busy = getattr(exc, "code", None) == 429
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The picture service is busy. Try again in a minute." if busy
            else _PICTURE_SERVICE_UNAVAILABLE,
        ) from exc
    logger.info("Recipe %s got a generated picture (%d bytes).", recipe_id, len(jpeg))
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Recipe sharing — POST /shares/recipient, /shares, /shares/{id}/accept|decline|cancel
# ---------------------------------------------------------------------------
# The endpoints live in shares_api.py. The client factory is passed as a lambda so that it
# is looked up on every call, which is what lets a test replace _get_supabase_service_client.
_share_check_limiter = RecipientCheckLimiter()
# One answer per Idempotency-Key for the three endpoints that make something (F-200).
_idempotency = IdempotencyCache()
app.include_router(_build_share_router(
    _verify_supabase_jwt, lambda: _get_supabase_service_client(), _share_check_limiter, _idempotency,
))

# ---------------------------------------------------------------------------
# Shopping — POST /shopping/classify (shopping list design, Part 3 §2)
# ---------------------------------------------------------------------------
# The endpoint lives in shopping_api.py. The client factory is a lambda so a
# test can replace _get_client, as the shares block does for Supabase.
app.include_router(_build_shopping_router(
    _verify_supabase_jwt, lambda: _get_client(), _require_ai, lambda: _get_supabase_service_client(),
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
    _verify_supabase_jwt,
    _ai_gate,
    lambda: _search_db(),
    lambda: _search_anthropic(),
    lambda: _get_client(),
    lambda: _get_supabase_service_client(),
    AI_SEARCH_MODEL,
    get_brave=lambda: _search_brave(),
))

# ---------------------------------------------------------------------------
# Households — POST /household/invites, /invites/{id}/accept|decline|cancel, /leave,
# /members/{id}/remove, /copy (Cayenne's household shopping design, Part 3)
# ---------------------------------------------------------------------------
# The endpoints live in household_api.py. The recipient-check limiter and the idempotency cache are
# the sharing endpoints' own: one budget of checks, one answer per Idempotency-Key.
app.include_router(_build_household_router(
    _verify_supabase_jwt, lambda: _get_supabase_service_client(), _share_check_limiter, _idempotency,
))
