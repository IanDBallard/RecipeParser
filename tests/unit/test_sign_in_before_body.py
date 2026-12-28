"""A request with no valid token is refused before its body is read (Cayenne F-1096)."""
from __future__ import annotations

import asyncio
import socket
import threading
import time
from typing import Any, Dict, Iterator, List, Tuple
from unittest.mock import MagicMock

import jwt
import pytest
import uvicorn

from recipeparser.adapters import api, auth

_ORIGIN = b"http://localhost:5173"


def _post(path: str, headers: List[Tuple[bytes, bytes]]) -> Tuple[int, Dict[bytes, bytes], int]:
    """POST an endless multipart body to the app; the status, the headers and how many reads came before the answer."""
    reads = 0
    reads_before_answer = -1
    sent: List[Dict[str, Any]] = []

    async def receive() -> Dict[str, Any]:
        nonlocal reads
        reads += 1
        if reads > 5:
            return {"type": "http.disconnect"}
        return {"type": "http.request", "body": b"x" * 1000, "more_body": True}

    async def send(message: Any) -> None:
        nonlocal reads_before_answer
        if not sent:
            reads_before_answer = reads
        sent.append(message)

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
        "headers": [(b"content-type", b"multipart/form-data; boundary=b"), (b"origin", _ORIGIN), *headers],
        "client": ("1.2.3.4", 1), "server": ("testserver", 80),
    }
    asyncio.run(api.app(scope, receive, send))
    return sent[0]["status"], dict(sent[0]["headers"]), reads_before_answer


@pytest.fixture(autouse=True)
def _real_auth(monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "DISABLE_AUTH", False)
    monkeypatch.setattr(jwt, "PyJWKClient", lambda url: MagicMock())


@pytest.mark.parametrize("path", ["/jobs/file", "/jobs", "/recipes/r/image"])
@pytest.mark.parametrize("headers", [[], [(b"authorization", b"Bearer forged")]], ids=["none", "forged"])
def test_an_unsigned_request_is_refused_before_it_is_read(path: str, headers: List[Tuple[bytes, bytes]]) -> None:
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


@pytest.fixture
def server_port() -> Iterator[int]:
    """The app's sign-in check behind the server production runs, on a port of its own."""
    app = auth.SignInBeforeBody(api.app)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True
    thread.join(10)


def _head(length: int) -> bytes:
    return f"POST /jobs/file HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode()


def test_a_refusal_reaches_a_client_that_is_still_sending(server_port: int) -> None:
    """Closing on it resets the connection, and the refusal is lost: Caddy then answers 502."""
    piece = b"x" * 50_000
    with socket.create_connection(("127.0.0.1", server_port), 10) as client:
        client.sendall(_head(100 * len(piece)))
        for _ in range(100):
            client.sendall(piece)
            time.sleep(0.001)
        assert client.recv(1000).startswith(b"HTTP/1.1 401")


def test_a_refusal_does_not_wait_for_the_body(server_port: int, monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "_DISCARD_SECONDS", 0.5)
    with socket.create_connection(("127.0.0.1", server_port), 10) as client:
        client.sendall(_head(1_000_000) + b"x")
        client.settimeout(0.4)
        answer = b""
        while not answer.endswith(b'"}'):
            answer += client.recv(1000)
        assert answer.startswith(b"HTTP/1.1 401")
        client.settimeout(10)
        assert client.recv(1000) == b""  # a client that stalls is not waited for long
