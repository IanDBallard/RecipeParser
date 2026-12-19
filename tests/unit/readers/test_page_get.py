"""page_get: one guarded page GET, every hop checked, the body capped, the connection closed (Cayenne F-1080)."""
from __future__ import annotations

from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import patch

import pytest
import requests

from recipeparser.exceptions import UrlFetchError
from recipeparser.io.readers.url import page_get

_PROXY = "http://100.70.123.60:8888"
_PAGE = "https://www.example.com/recipe"


class _Response:
    """A streamed response: its body is read in chunks, and ``close`` is recorded."""

    def __init__(self, body: bytes = b"", status: int = 200, location: Optional[str] = None) -> None:
        self._body = body
        self.status_code = status
        self.headers: Dict[str, str] = {"location": location} if location else {}
        self.closed = False

    def iter_content(self, chunk_size: int = 1) -> Iterator[bytes]:
        for start in range(0, len(self._body), 4):
            yield self._body[start : start + 4]

    @property
    def content(self) -> bytes:
        return self._body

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
