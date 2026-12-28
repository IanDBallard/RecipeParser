"""
recipeparser/adapters/auth.py — who a request is: the Supabase JWT check, and the test bypass.

``verify_supabase_jwt`` is the FastAPI dependency every endpoint takes: a Supabase-issued
token, verified against the project's JWKS, whose ``sub`` claim is the caller. The bypass
(``DISABLE_AUTH`` with an explicit ``TEST_USER_ID``) is resolved once, on import, and refuses
an unsafe configuration rather than serving an unauthenticated API. Kept out of api.py
(architecture compliance roadmap, Phase 3c); api.py and the routers take the dependency
from here.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from functools import lru_cache
from typing import Any, Awaitable, Callable, Mapping, MutableMapping, Optional

from fastapi import Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from fastapi.requests import Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

logger = logging.getLogger(__name__)

TRUTHY = {"1", "true", "yes", "on"}

# Deployment tiers that must never boot with JWT verification switched off.
_PROTECTED_TIERS = {"production", "prod", "staging", "stage"}


class AuthConfigurationError(RuntimeError):
    """Raised when the auth bypass is requested in an unsafe configuration."""


def resolve_auth_mode(env: Mapping[str, str]) -> tuple[bool, str]:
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
    if env.get("DISABLE_AUTH", "0").strip().lower() not in TRUTHY:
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


DISABLE_AUTH, TEST_USER_ID = resolve_auth_mode(os.environ)
_bearer = HTTPBearer(auto_error=not DISABLE_AUTH)

if DISABLE_AUTH:
    logger.critical(
        "AUTH BYPASS ENGAGED: JWT verification is OFF and every request is "
        "attributed to user %s. Never run this configuration in production.",
        TEST_USER_ID,
    )


def blank_subject(sub: Any) -> bool:
    """True if *sub* is missing, ``None``, empty, or whitespace-only.

    A blank subject must never authenticate, and must never match anything as
    an owner — including another blank subject. `verify_supabase_jwt` and
    `_owned_controller` both call this so the two stay in agreement.
    """
    return not isinstance(sub, str) or not sub.strip()


@lru_cache(maxsize=4)
def _jwks_client(make: Callable[[str], Any], url: str) -> Any:
    """The project's JWKS client, kept so its keys are fetched every few minutes and not per check."""
    return make(url)


def verify_supabase_jwt(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> dict[str, Any]:
    """Verify a Supabase-issued JWT and return the decoded payload.

    When the bypass is engaged the token is not verified and the validated
    TEST_USER_ID resolved at import time is used as the subject claim.
    """
    if DISABLE_AUTH:
        return {"sub": TEST_USER_ID}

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
        jwks_client = _jwks_client(pyjwt.PyJWKClient, jwks_url)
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
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a token that fails to verify is raised as a 401  # fail-loud.quota-cancel-ok: JWT verification raises neither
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
    if blank_subject(payload.get("sub")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has no subject claim",
        )
    return payload


_Scope = MutableMapping[str, Any]
_Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
_Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
_ASGIApp = Callable[[_Scope, _Receive, _Send], Awaitable[None]]


# How long a refused request's body is discarded for. Caddy hangs up once it has the refusal.
_DISCARD_SECONDS = 10.0


async def _refuse(exc: HTTPException, receive: _Receive, send: _Send) -> None:
    """Send the refusal at once, then discard what is still arriving before the connection closes.

    Closing on a client that is still sending resets the connection, which can lose the refusal: Caddy
    then answers 502, and the cook is not told to sign in.
    """
    body = json.dumps({"detail": exc.detail}).encode()
    headers = {
        **(exc.headers or {}), "content-type": "application/json", "content-length": str(len(body)),
        "connection": "close",
    }
    await send({
        "type": "http.response.start", "status": exc.status_code,
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
    })
    await send({"type": "http.response.body", "body": body, "more_body": True})
    try:
        async with asyncio.timeout(_DISCARD_SECONDS):
            while (await receive()).get("more_body"):
                pass
    except TimeoutError:
        logger.info("A refused request was still sending its body after %.0f s.", _DISCARD_SECONDS)
    await send({"type": "http.response.body", "body": b""})


class SignInBeforeBody:
    """ASGI middleware: a request that may carry a body is refused before the body is read (Cayenne F-1096).

    FastAPI parses a route's form or JSON body, spooling an upload to disk, before it runs the route's
    dependencies, ``verify_supabase_jwt`` among them. So without this anyone could fill the disk with no
    token. The dependency still runs, and is what tells the route who is asking.
    """

    _METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

    def __init__(self, app: _ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] == "http" and scope["method"] in self._METHODS:
            try:
                credentials = await _bearer(Request(scope))
                await run_in_threadpool(verify_supabase_jwt, credentials)
            except HTTPException as exc:
                await _refuse(exc, receive, send)
                return
        await self.app(scope, receive, send)
