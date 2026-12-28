"""page_get: one guarded page GET, every hop checked, the body capped, the connection closed (Cayenne F-1080)."""
from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import patch

import pytest
import requests
import urllib3

from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers.guarded_fetch import page_get
from tests.page_gets import page_gets

_PROXY = "http://100.70.123.60:8888"
_PAGE = "https://www.example.com/recipe"


class _Response:
    """A streamed response: its body is read from ``raw`` (a real urllib3 stream), and ``close`` is recorded."""

    def __init__(self, body: bytes = b"", status: int = 200, location: Optional[str] = None) -> None:
        self.raw = urllib3.HTTPResponse(io.BytesIO(body), preload_content=False)
        self.status_code = status
        self.headers: Dict[str, str] = {"location": location} if location else {}
        self.closed = False
        self._content: Optional[bytes] = None

    @property
    def content(self) -> Optional[bytes]:
        return self._content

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


def test_page_get_checks_every_hop() -> None:
    with _get([_Response(status=302, location="http://127.0.0.1/")]) as get:
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, base_language="en")
    assert str(excinfo.value) == "is not a public web address."
    assert [c.args[0] for c in get.call_args_list] == [_PAGE]


def test_page_get_refuses_past_max_bytes() -> None:
    body = b"x" * 20
    with _get([_Response(body)]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, max_bytes=10, base_language="en")
    assert "is larger than" in str(excinfo.value)
    with _get([_Response(body)]):
        assert page_get(_PAGE, timeout=5, max_bytes=None, base_language="en").content == body


def test_page_get_reads_a_body_within_max_bytes() -> None:
    with _get([_Response(b"x" * 10)]):
        response = page_get(_PAGE, timeout=5, max_bytes=10, base_language="en")
    assert response.content == b"x" * 10


def test_page_get_falls_back_without_the_proxy(monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    final = _Response(b"ok")
    with _get([requests.exceptions.ProxyError("down"), _Response(status=302, location="http://127.0.0.1/")]) as get:
        with pytest.raises(UrlFetchError, match="not a public web address"):
            page_get(_PAGE, timeout=5, base_language="en")
    proxies = [c.kwargs["proxies"] for c in get.call_args_list]
    assert proxies == [{"http": _PROXY, "https": _PROXY}, None]
    with _get([requests.exceptions.ConnectTimeout("slow"), final]) as get:
        assert page_get(_PAGE, timeout=5, base_language="en") is final
    assert [c.kwargs["proxies"] for c in get.call_args_list] == [{"http": _PROXY, "https": _PROXY}, None]


def test_page_get_closes_the_response() -> None:
    refused = _Response(b"x" * 20)
    with _get([refused]):
        with pytest.raises(UrlFetchError):
            page_get(_PAGE, timeout=5, max_bytes=10, base_language="en")
    assert refused.closed
    hop, final = _Response(status=302, location="https://www.example.com/final"), _Response(b"ok")
    with _get([hop, final]):
        page_get(_PAGE, timeout=5, base_language="en")
    assert hop.closed and final.closed


def test_page_get_returns_an_error_status_for_the_caller_to_check() -> None:
    with _get([_Response(b"no", status=404)]):
        assert page_get(_PAGE, timeout=5, base_language="en").status_code == 404


def test_page_get_names_a_timeout_and_too_many_redirects() -> None:
    with _get([requests.exceptions.ReadTimeout("slow")]):
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5, base_language="en")
    loop = [_Response(status=302, location=_PAGE) for _ in range(10)]
    with _get(loop):
        with pytest.raises(UrlFetchError, match="redirected too many times"):
            page_get(_PAGE, timeout=5, base_language="en")


# ── the whole call has a wall-clock budget (Cayenne F-1080) ─────────────────────


def _drip_server(body_length: int, pause_s: float) -> str:
    """A local server that answers headers at once, then one byte of the body every ``pause_s``."""
    import socket
    import threading
    import time

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    port = server.getsockname()[1]

    def serve() -> None:
        conn, _ = server.accept()
        conn.recv(4096)
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: "
            + str(body_length).encode() + b"\r\n\r\n"
        )
        for _ in range(body_length):
            try:
                conn.sendall(b"x")
            except OSError:
                break
            time.sleep(pause_s)
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{port}/p.png"


def test_a_drip_fed_body_is_given_up_at_the_budget() -> None:
    import time

    url = _drip_server(body_length=100, pause_s=0.5)
    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(url, timeout=1, max_bytes=15_000_000, total=2, base_language="en")
    elapsed = time.monotonic() - started
    assert str(excinfo.value) == "did not respond in time."
    assert elapsed < 3.5


def test_the_budget_is_checked_between_redirect_hops() -> None:
    clock = [0.0]

    def hop(*args: Any, **kwargs: Any) -> _Response:
        clock[0] += 4.0
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.fetch_watchdog.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = hop
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, total=10, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert get.call_count == 3


def test_the_budget_defaults_to_three_read_timeouts() -> None:
    clock = [0.0]

    def hop(*args: Any, **kwargs: Any) -> _Response:
        clock[0] += 4.0
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.fetch_watchdog.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = hop
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5, base_language="en")
    assert get.call_count == 4  # 4, 8, 12, 16 s: the fourth hop ends past 15


def test_the_budget_spans_the_direct_fallback(monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    clock = [0.0]

    def answer(*args: Any, **kwargs: Any) -> Any:
        clock[0] += 6.0
        if kwargs["proxies"]:
            raise requests.exceptions.ConnectTimeout("slow proxy")
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.fetch_watchdog.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = answer
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5, total=10, base_language="en")
    assert [c.kwargs["proxies"] for c in get.call_args_list] == [{"http": _PROXY, "https": _PROXY}, None]


def test_a_compressed_body_is_decoded_and_capped_by_its_decoded_size() -> None:
    import gzip

    page = b"<html>" + b"soup " * 2000 + b"</html>"
    sent = _Response(gzip.compress(page))
    sent.headers["content-encoding"] = "gzip"
    with _get([sent]):
        assert page_get(_PAGE, timeout=5, max_bytes=len(page), base_language="en").content == page
    bomb = _Response(gzip.compress(b"x" * 2_000_001))
    bomb.headers["content-encoding"] = "gzip"
    with _get([bomb]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, max_bytes=2_000_000, base_language="en")
    assert str(excinfo.value) == "is larger than 2 MB."


def test_a_malformed_redirect_is_not_a_public_web_address() -> None:
    with _get([_Response(status=302, location="http://[bad/x")]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, base_language="en")
    assert str(excinfo.value) == "is not a public web address."


# ── headers sent slowly are cut at the budget too: the watchdog shuts the socket ─────────


def _header_drip_server() -> str:
    """A local server (or proxy: it answers any request alike) that sends its status line, then
    its headers one byte every half second."""
    import socket
    import threading
    import time

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)
    port = server.getsockname()[1]

    def serve() -> None:
        conn, _ = server.accept()
        conn.recv(4096)
        conn.sendall(b"HTTP/1.1 200 OK\r\n")
        for byte in b"X-Slow: " + b"a" * 40 + b"\r\nContent-Length: 1\r\n\r\nx":
            try:
                conn.sendall(bytes([byte]))
            except OSError:
                break
            time.sleep(0.5)
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return f"http://127.0.0.1:{port}"


def test_headers_sent_a_byte_at_a_time_are_given_up_at_the_budget() -> None:
    import time

    url = _header_drip_server() + "/p.png"
    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(url, timeout=1, max_bytes=15_000_000, total=2, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert time.monotonic() - started < 3.5


def test_headers_sent_slowly_through_the_proxy_are_given_up_at_the_budget(monkeypatch: Any) -> None:
    import time

    monkeypatch.setenv("PAGE_FETCH_PROXY", _header_drip_server())
    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get("http://site.test/p.png", timeout=1, total=2, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert time.monotonic() - started < 3.5


def test_a_fetch_leaves_no_thread_behind() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class _Ok(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/p"
        with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
            page_get(url, timeout=5, base_language="en")  # warm: the server's own handler thread comes and goes
            before = {t.ident for t in threading.enumerate() if isinstance(t, threading.Timer)}
            assert page_get(url, timeout=5, base_language="en").content == b"ok"
            after = {t.ident for t in threading.enumerate() if isinstance(t, threading.Timer)}
    finally:
        server.shutdown()
        server.server_close()
    assert after == before == set()


# ── a connect that ends after the deadline is shut then too (round 2) ──────────────────────


def _serve_each(handler: Any) -> int:
    """A local server that runs ``handler(conn)`` for every connection; its port."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(5)

    def loop() -> None:
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    threading.Thread(target=loop, daemon=True).start()
    return int(server.getsockname()[1])


def _drip_headers(conn: Any) -> None:
    import time

    conn.recv(4096)
    try:
        conn.sendall(b"HTTP/1.1 200 OK\r\n")
        for byte in b"X-Slow: " + b"a" * 80 + b"\r\nContent-Length: 1\r\n\r\nx":
            conn.sendall(bytes([byte]))
            time.sleep(0.5)
    except OSError:
        return


def test_a_connect_that_ends_after_the_deadline_is_given_up() -> None:
    """Hop 1 answers its redirect just before the deadline; hop 2's connect ends just after it."""
    import time

    import urllib3.connection

    drip = _serve_each(_drip_headers)

    def redirect(conn: Any) -> None:
        conn.recv(4096)
        message = f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{drip}/p\r\nContent-Length: 0\r\n\r\n".encode()
        for byte in message:
            conn.sendall(bytes([byte]))
            time.sleep(1.6 / len(message))
        time.sleep(30)

    first = _serve_each(redirect)
    real = urllib3.connection.connection.create_connection

    def slow_to_drip(address: Any, *args: Any, **kwargs: Any) -> Any:
        if address[1] == drip:
            time.sleep(0.6)
        return real(address, *args, **kwargs)

    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False), \
         patch("urllib3.connection.connection.create_connection", slow_to_drip):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(f"http://127.0.0.1:{first}/r", timeout=1, total=2, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert time.monotonic() - started < 3.5


def test_a_slow_name_lookup_in_the_connect_is_given_up_when_it_ends() -> None:
    import time

    import urllib3.connection

    drip = _serve_each(_drip_headers)
    real = urllib3.connection.connection.create_connection

    def slow_lookup(*args: Any, **kwargs: Any) -> Any:
        time.sleep(2.5)
        return real(*args, **kwargs)

    started = time.monotonic()
    with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False), \
         patch("urllib3.connection.connection.create_connection", slow_lookup):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(f"http://127.0.0.1:{drip}/p", timeout=1, total=2, base_language="en")
    assert str(excinfo.value) == "did not respond in time."
    assert time.monotonic() - started < 3.5


def test_a_cookie_set_on_one_hop_is_not_sent_on_the_next() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: List[Any] = []

    class _Consent(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            return None

        def do_GET(self) -> None:
            seen.append((self.path, self.headers.get("Cookie")))
            if self.path == "/a":
                self.send_response(302)
                self.send_header("Location", "/b")
                self.send_header("Set-Cookie", "consent=yes; Path=/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Consent)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with patch("recipeparser.io.readers.guarded_fetch.is_unsafe_fetch_target", return_value=False):
            page_get(f"http://127.0.0.1:{server.server_address[1]}/a", timeout=5, base_language="en")
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/a", None), ("/b", None)]
