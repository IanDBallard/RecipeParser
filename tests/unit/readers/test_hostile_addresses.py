"""The fetch guard checks the host requests will ask, and the address a direct connection reached."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Iterator, List
from unittest.mock import patch

import pytest

from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers import guarded_fetch
from recipeparser.io.readers.guarded_fetch import is_unsafe_fetch_target, page_get


@pytest.fixture
def local_server() -> Iterator[Any]:
    asked: List[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_port, asked
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.mark.parametrize("url", [
    "http://192.168.1.1\\@public.example/../admin",
    "http://127.0.0.1\\@public.example/",
    "http://169.254.169.254\\.public.example/",
    "http://user@10.0.0.1/",
    "http://localhost./",
])
def test_an_address_requests_reads_as_private_is_unsafe(url: str) -> None:
    assert is_unsafe_fetch_target(url)


@pytest.mark.parametrize("url", [
    "https://www.example.com/a b/recette-crêpes?x=1#top",
    "https://café.example/tarte",
    "https://EXAMPLE.com:8443/",
    "https://93.184.215.14/",
])
def test_an_ordinary_address_is_not(url: str) -> None:
    assert not is_unsafe_fetch_target(url)


def test_the_name_looked_up_is_the_one_requests_asks_for() -> None:
    with patch.object(guarded_fetch, "_resolves_to_public", return_value=False) as resolves:
        with pytest.raises(UrlFetchError, match="not a public web address"):
            page_get("http://inside.example\\@public.example/", timeout=5, base_language="en")
    resolves.assert_called_once_with("inside.example")


def test_a_name_that_answers_differently_at_the_connect_is_refused(local_server: Any, monkeypatch: Any) -> None:
    """A rebinding DNS server: public when checked, 127.0.0.1 when requests connects."""
    port, asked = local_server
    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    with patch.object(guarded_fetch, "is_unsafe_fetch_target", return_value=False), \
            patch.object(guarded_fetch, "_resolves_to_public", return_value=True):
        with pytest.raises(UrlFetchError, match="not a public web address"):
            page_get(f"http://127.0.0.1:{port}/", timeout=5, base_language="en")
    assert asked == []


def test_the_proxy_itself_may_be_private(local_server: Any, monkeypatch: Any) -> None:
    port, asked = local_server
    monkeypatch.setenv("PAGE_FETCH_PROXY", f"http://127.0.0.1:{port}")
    with patch.object(guarded_fetch, "_resolves_to_public", return_value=True):
        assert page_get("http://public.example/x", timeout=5, base_language="en").content == b"ok"
    assert asked == ["http://public.example/x"]
