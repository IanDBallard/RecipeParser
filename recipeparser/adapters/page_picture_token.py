"""A signed, expiring token for a page picture on offer (Cayenne picture ways in, 2b).

The token is URL-safe base64 of ``{"u": url, "e": expiry, "m": mac}``. The MAC is HMAC-SHA256
over ``recipe_id \\0 user_id \\0 url \\0 expiry``, so a token holds for one recipe, one user and
one address. The fields are separated by NUL and none may contain one: ``sign`` and ``verify``
refuse such a field, so no two field sets can produce the same message.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

TOKEN_TTL_SECONDS = 900
_KEY_ENV = "SUPABASE_SERVICE_ROLE_KEY"
_KEY_INFO = b"page-picture"
# A real token is a few hundred characters; a longer one is refused before it is decoded.
_MAX_TOKEN_CHARS = 4096


class TokenError(Exception):
    """The token is malformed, forged, expired, for another recipe or user, or cannot be made."""


def token_key() -> bytes:
    """The signing key, derived from the service-role key at call time; raises when it is unset."""
    secret = os.environ.get(_KEY_ENV, "")
    if not secret:
        raise TokenError(f"{_KEY_ENV} is not set; a page-picture token cannot be signed")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_KEY_INFO).derive(
        secret.encode("utf-8")
    )


def _mac(key: bytes, recipe_id: str, user_id: str, url: str, expiry: int) -> bytes:
    for field in (recipe_id, user_id, url):
        if not isinstance(field, str) or "\0" in field:
            raise TokenError("a token field is not a string, or holds a NUL")
    try:
        message = "\0".join((recipe_id, user_id, url, str(expiry))).encode("utf-8")
    except UnicodeEncodeError as exc:  # a lone surrogate
        raise TokenError("a token field is not valid text") from exc
    return hmac.new(key, message, hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign(key: bytes, *, recipe_id: str, user_id: str, url: str, now: float) -> str:
    expiry = int(now) + TOKEN_TTL_SECONDS
    mac = _mac(key, recipe_id, user_id, url, expiry)
    body = json.dumps({"u": url, "e": expiry, "m": _b64(mac)}, separators=(",", ":"))
    return _b64(body.encode("utf-8"))


def verify(key: bytes, token: str, *, recipe_id: str, user_id: str, now: float) -> str:
    """The picture's address, or ``TokenError``."""
    if not isinstance(token, str) or len(token) > _MAX_TOKEN_CHARS:
        raise TokenError("the token is malformed")
    try:
        body = json.loads(_unb64(token))
        url, expiry, mac = body["u"], body["e"], _unb64(body["m"])
    except (ValueError, KeyError, TypeError, binascii.Error, AttributeError, RecursionError) as exc:
        raise TokenError("the token is malformed") from exc
    if not isinstance(url, str) or isinstance(expiry, bool) or not isinstance(expiry, int):
        raise TokenError("the token is malformed")
    if not hmac.compare_digest(mac, _mac(key, recipe_id, user_id, url, expiry)):
        raise TokenError("the token does not match")
    if not now <= expiry:  # fails closed: a NaN `now` is refused too
        raise TokenError("the token has expired")
    return url
