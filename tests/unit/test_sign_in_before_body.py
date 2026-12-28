"""A request with no valid token is refused before its body is read (Cayenne F-1096)."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple
from unittest.mock import MagicMock

import jwt
import pytest

from recipeparser.adapters import api, auth

_ORIGIN = b"http://localhost:5173"


def _post(path: str, headers: List[Tuple[bytes, bytes]]) -> Tuple[int, Dict[bytes, bytes], int]:
    """POST an endless multipart body to the app; the status, the headers and how many times it was read."""
    reads = 0
    sent: List[Dict[str, Any]] = []

    async def receive() -> Dict[str, Any]:
        nonlocal reads
        reads += 1
        if reads > 5:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"x" * 1000, "more_body": True}

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"multipart/form-data; boundary=b"), (b"origin", _ORIGIN), *headers],
        "client": ("1.2.3.4", 1), "server": ("testserver", 80),
    }
    asyncio.run(api.app(scope, receive, send))
    return sent[0]["status"], dict(sent[0]["headers"]), reads


@pytest.fixture(autouse=True)
def _real_auth(monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "DISABLE_AUTH", False)
    monkeypatch.setattr(jwt, "PyJWKClient", lambda url: MagicMock())


@pytest.mark.parametrize("path", ["/jobs/file", "/jobs", "/recipes/r/image"])
@pytest.mark.parametrize("headers", [[], [(b"authorization", b"Bearer forged")]], ids=["none", "forged"])
def test_an_unsigned_request_is_refused_unread(path: str, headers: List[Tuple[bytes, bytes]]) -> None:
    status, answered, reads = _post(path, headers)
    assert (status, reads) == (401, 0)
    assert answered[b"connection"] == b"close"
    assert answered[b"access-control-allow-origin"] == _ORIGIN


def test_a_signed_request_reaches_its_route(monkeypatch: Any) -> None:
    monkeypatch.setattr(jwt, "decode", lambda *a, **k: {"sub": "u1"})
    status, _, reads = _post("/jobs", [(b"authorization", b"Bearer good")])
    assert status != 401
    assert reads > 0


def test_the_signing_keys_are_kept_between_checks(monkeypatch: Any) -> None:
    make = MagicMock()
    monkeypatch.setattr(jwt, "PyJWKClient", make)
    monkeypatch.setattr(jwt, "decode", lambda *a, **k: {"sub": "u1"})
    credentials = MagicMock(credentials="t")
    auth.verify_supabase_jwt(credentials)
    auth.verify_supabase_jwt(credentials)
    assert make.call_count == 1
