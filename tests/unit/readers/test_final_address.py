"""final_address: where a link ends, every hop guarded as page_get's are, the page itself not downloaded."""
from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional
from unittest.mock import Mock, patch

import pytest
import requests

from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers.guarded_fetch import final_address, page_get
from tests.page_gets import page_gets

_PROXY = "http://100.70.123.60:8888"
_SHORT = "https://sho.rt/a"
_PAGE = "https://example.com/soup"


class _Response:
    """A streamed response whose body must not be read; ``close`` is recorded."""

    def __init__(self, url: str, status: int = 200, location: Optional[str] = None) -> None:
        self.url = url
        self.raw = Mock()
        self.raw.read1.side_effect = AssertionError("the body was read")
        self.status_code = status
        self.headers: Dict[str, str] = {"location": location} if location else {}
        self.closed = False

    def close(self) -> None:
        self.closed = True


@pytest.fixture(autouse=True)
def _no_proxy_and_public_dns(monkeypatch: Any) -> Iterator[None]:
    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    # The servers these tests start are on 127.0.0.1; test_hostile_addresses.py tests both checks.
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
            patch("recipeparser.io.readers.guarded_fetch._check_peer"):
        yield


def _get(responses: List[Any]) -> Any:
    return page_gets(side_effect=responses)


def test_it_follows_every_redirect_and_reads_no_body() -> None:
    hops = [
        _Response(_SHORT, status=301, location="https://www.example.com/s"),
        _Response("https://www.example.com/s", status=302, location=_PAGE),
        _Response(_PAGE),
    ]
    with _get(hops) as get:
        assert final_address(_SHORT, base_language="en") == _PAGE
    assert [c.args[0] for c in get.call_args_list] == [_SHORT, "https://www.example.com/s", _PAGE]


@pytest.mark.parametrize("status", [403, 404, 500])
def test_a_page_that_answers_with_an_error_is_still_where_the_link_ends(status: int) -> None:
    with _get([_Response(_SHORT, status=302, location=_PAGE), _Response(_PAGE, status=status)]):
        assert final_address(_SHORT, base_language="en") == _PAGE


def test_a_redirect_to_a_private_address_is_refused() -> None:
    with _get([_Response(_SHORT, status=302, location="http://127.0.0.1/")]) as get:
        with pytest.raises(UrlFetchError) as excinfo:
            final_address(_SHORT, base_language="en")
    assert str(excinfo.value) == "is not a public web address."
    assert get.call_count == 1


def test_it_gives_up_after_too_many_redirects() -> None:
    with _get([_Response(_SHORT, status=302, location=_SHORT) for _ in range(10)]):
        with pytest.raises(UrlFetchError) as excinfo:
            final_address(_SHORT, base_language="en")
    assert str(excinfo.value) == "redirected too many times."


def test_a_proxy_that_cannot_be_reached_is_skipped(monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    with _get([requests.exceptions.ProxyError("down"), _Response(_PAGE)]) as get:
        assert final_address(_PAGE, base_language="en") == _PAGE
    assert [c.kwargs["proxies"] for c in get.call_args_list] == [{"http": _PROXY, "https": _PROXY}, None]


def test_the_response_is_closed() -> None:
    hop, final = _Response(_SHORT, status=302, location=_PAGE), _Response(_PAGE)
    with _get([hop, final]):
        final_address(_SHORT, base_language="en")
    assert hop.closed and final.closed


def test_an_answer_past_the_deadline_is_not_an_answer() -> None:
    """Headers cut off by the watchdog's shut socket can read as a whole 200 with no redirect."""
    clock = [0.0]

    def late(*args: Any, **kwargs: Any) -> _Response:
        clock[0] += 31.0
        return _Response(_SHORT)

    with patch("recipeparser.io.readers.fetch_watchdog.time", SimpleNamespace(monotonic=lambda: clock[0])), \
            _get([]) as get:
        get.side_effect = late
        with pytest.raises(UrlFetchError) as excinfo:
            final_address(_SHORT, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert excinfo.value.kind == "timed_out"


def test_headers_sent_a_byte_at_a_time_are_given_up_at_the_budget() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def drip() -> None:
        conn, _ = server.accept()
        with server, conn:
            conn.recv(4096)
            try:
                conn.sendall(b"HTTP/1.1 200 OK\r\n")
                for byte in b"X-Slow: " + b"a" * 40:
                    conn.sendall(bytes([byte]))
                    time.sleep(0.25)
            except OSError:
                return  # the caller hung up, as it should

    url = f"http://127.0.0.1:{server.getsockname()[1]}/a"
    threading.Thread(target=drip, daemon=True).start()
    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
        with pytest.raises(UrlFetchError) as excinfo:
            final_address(url, base_language="en", timeout=1, total=1)
    assert str(excinfo.value) == "did not respond in time."
    assert excinfo.value.kind == "timed_out"
    assert time.monotonic() - started < 2.5


def test_over_a_real_connection_it_names_the_last_page_and_sends_no_cookie() -> None:
    seen: List[Any] = []

    class _Shortener(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Cookie")))
            if self.path == "/a":
                self.send_response(302)
                self.send_header("Location", "/soup")
                self.send_header("Set-Cookie", "consent=yes; Path=/")
            else:
                self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Shortener)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
            assert final_address(f"{site}/a", base_language="en") == f"{site}/soup"
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/a", None), ("/soup", None)]


@contextmanager
def _answering(answer: Callable[[str], bytes], big_body: int = 0) -> Iterator[Any]:
    """A server that sends ``answer(path)`` as it is, and ``big_body`` more bytes after a redirect; it yields its
    address, the paths asked for and, for each redirect, how much of that body it could send."""
    asked: List[str] = []
    sent: List[int] = []
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return  # the test closed the server
            with conn:
                path = conn.recv(65536).split(b" ")[1].decode("ascii")
                asked.append(path)
                reply = answer(path)
                conn.sendall(reply)
                if not big_body or b" 302 " not in reply:
                    continue
                sent.append(0)
                try:
                    while sent[-1] < big_body:
                        sent[-1] += conn.send(b"x" * 65536)
                except OSError:
                    continue  # the reader hung up, as it should

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
            yield f"http://127.0.0.1:{server.getsockname()[1]}", asked, sent
    finally:
        server.close()
        worker.join(5)


def _redirect(location: bytes, length: int = 0) -> bytes:
    return b"HTTP/1.1 302 Found\r\nLocation: %s\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % (location, length)


_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
_BIG = 100_000_000


@pytest.mark.parametrize("fetch", [final_address, page_get])
def test_a_redirects_body_is_not_read(fetch: Callable[..., Any]) -> None:
    with _answering(lambda path: _redirect(b"/soup", _BIG) if path == "/a" else _OK, _BIG) as (site, asked, sent):
        result = fetch(f"{site}/a", base_language="en", timeout=15, total=30)
        assert asked == ["/a", "/soup"]
    if fetch is final_address:
        assert result == f"{site}/soup"
    else:
        assert (result.url, result.content) == (f"{site}/soup", b"ok")
    assert sent[0] < _BIG / 4  # what the sockets' own buffers took


@pytest.mark.parametrize("location,path", [
    (b"/caf\xe9", "/caf%E9"),  # Latin-1, as some old sites send
    ("/café".encode(), "/caf%C3%A9"),
    (b"/caf%C3%A9?q=a%20b", "/caf%C3%A9?q=a%20b"),
])
@pytest.mark.parametrize("fetch", [final_address, page_get])
def test_a_redirect_to_an_accented_path_is_followed(fetch: Callable[..., Any], location: bytes, path: str) -> None:
    with _answering(lambda asked: _redirect(location) if asked == "/a" else _OK) as (site, asked, _):
        result = fetch(f"{site}/a", base_language="en", timeout=5, total=10)
        assert asked == ["/a", path]
    assert (result if fetch is final_address else result.url) == f"{site}{path}"


def test_a_redirect_whose_address_cannot_be_read_is_a_fetch_error() -> None:
    with _answering(lambda path: _redirect(b"http://[\xe9/x")) as (site, asked, _):
        with pytest.raises(UrlFetchError, match="is not a public web address"):
            final_address(f"{site}/a", base_language="en", timeout=5, total=10)
        assert asked == ["/a"]
