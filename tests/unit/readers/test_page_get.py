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
from recipeparser.io.readers.url import page_get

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
    with patch("recipeparser.io.readers.url._resolves_to_public", return_value=True):
        yield


def _get(responses: List[Any]) -> Any:
    return patch("recipeparser.io.readers.url.requests.get", side_effect=responses)


def test_page_get_checks_every_hop() -> None:
    with _get([_Response(status=302, location="http://127.0.0.1/")]) as get:
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5)
    assert str(excinfo.value) == "is not a public web address."
    assert [c.args[0] for c in get.call_args_list] == [_PAGE]


def test_page_get_refuses_past_max_bytes() -> None:
    body = b"x" * 20
    with _get([_Response(body)]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, max_bytes=10)
    assert "is larger than" in str(excinfo.value)
    with _get([_Response(body)]):
        assert page_get(_PAGE, timeout=5, max_bytes=None).content == body


def test_page_get_reads_a_body_within_max_bytes() -> None:
    with _get([_Response(b"x" * 10)]):
        response = page_get(_PAGE, timeout=5, max_bytes=10)
    assert response.content == b"x" * 10


def test_page_get_falls_back_without_the_proxy(monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    final = _Response(b"ok")
    with _get([requests.exceptions.ProxyError("down"), _Response(status=302, location="http://127.0.0.1/")]) as get:
        with pytest.raises(UrlFetchError, match="not a public web address"):
            page_get(_PAGE, timeout=5)
    proxies = [c.kwargs["proxies"] for c in get.call_args_list]
    assert proxies == [{"http": _PROXY, "https": _PROXY}, None]
    with _get([requests.exceptions.ConnectTimeout("slow"), final]) as get:
        assert page_get(_PAGE, timeout=5) is final
    assert [c.kwargs["proxies"] for c in get.call_args_list] == [{"http": _PROXY, "https": _PROXY}, None]


def test_page_get_closes_the_response() -> None:
    refused = _Response(b"x" * 20)
    with _get([refused]):
        with pytest.raises(UrlFetchError):
            page_get(_PAGE, timeout=5, max_bytes=10)
    assert refused.closed
    hop, final = _Response(status=302, location="https://www.example.com/final"), _Response(b"ok")
    with _get([hop, final]):
        page_get(_PAGE, timeout=5)
    assert hop.closed and final.closed


def test_page_get_returns_an_error_status_for_the_caller_to_check() -> None:
    with _get([_Response(b"no", status=404)]):
        assert page_get(_PAGE, timeout=5).status_code == 404


def test_page_get_names_a_timeout_and_too_many_redirects() -> None:
    with _get([requests.exceptions.ReadTimeout("slow")]):
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5)
    loop = [_Response(status=302, location=_PAGE) for _ in range(10)]
    with _get(loop):
        with pytest.raises(UrlFetchError, match="redirected too many times"):
            page_get(_PAGE, timeout=5)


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
    with patch("recipeparser.io.readers.url.is_unsafe_fetch_target", return_value=False):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(url, timeout=1, max_bytes=15_000_000, total=2)
    elapsed = time.monotonic() - started
    assert str(excinfo.value) == "did not respond in time."
    assert elapsed < 3.5


def test_the_budget_is_checked_between_redirect_hops() -> None:
    clock = [0.0]

    def hop(*args: Any, **kwargs: Any) -> _Response:
        clock[0] += 4.0
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.url.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = hop
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, total=10)
    assert str(excinfo.value) == "did not respond in time."
    assert get.call_count == 3


def test_the_budget_defaults_to_three_read_timeouts() -> None:
    clock = [0.0]

    def hop(*args: Any, **kwargs: Any) -> _Response:
        clock[0] += 4.0
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.url.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = hop
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5)
    assert get.call_count == 4  # 4, 8, 12, 16 s: the fourth hop ends past 15


def test_the_budget_spans_the_direct_fallback(monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    clock = [0.0]

    def answer(*args: Any, **kwargs: Any) -> Any:
        clock[0] += 6.0
        if kwargs["proxies"]:
            raise requests.exceptions.ConnectTimeout("slow proxy")
        return _Response(status=302, location=_PAGE)

    with patch("recipeparser.io.readers.url.time", SimpleNamespace(monotonic=lambda: clock[0])), \
         _get([]) as get:
        get.side_effect = answer
        with pytest.raises(UrlFetchError, match="did not respond in time"):
            page_get(_PAGE, timeout=5, total=10)
    assert [c.kwargs["proxies"] for c in get.call_args_list] == [{"http": _PROXY, "https": _PROXY}, None]


def test_a_compressed_body_is_decoded_and_capped_by_its_decoded_size() -> None:
    import gzip

    page = b"<html>" + b"soup " * 2000 + b"</html>"
    sent = _Response(gzip.compress(page))
    sent.headers["content-encoding"] = "gzip"
    with _get([sent]):
        assert page_get(_PAGE, timeout=5, max_bytes=len(page)).content == page
    bomb = _Response(gzip.compress(b"x" * 2_000_001))
    bomb.headers["content-encoding"] = "gzip"
    with _get([bomb]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, max_bytes=2_000_000)
    assert str(excinfo.value) == "is larger than 2 MB."


def test_a_malformed_redirect_is_not_a_public_web_address() -> None:
    with _get([_Response(status=302, location="http://[bad/x")]):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5)
    assert str(excinfo.value) == "is not a public web address."
