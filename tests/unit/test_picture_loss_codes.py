"""Every picture loss has a typed code (Cayenne F-1081): the status map, the fetch error's kind, the fetch's codes."""
from __future__ import annotations

import asyncio
import gzip
import io
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import AsyncMock, patch

import pytest
import requests
import urllib3

from recipeparser.adapters import page_fetch
from recipeparser.adapters.page_fetch import NotDownloaded, PictureFetchError, Refused, _fetch_picture_sync
from recipeparser.core.picture_check import MAX_PICTURE_PIXELS, PictureDecodeError
from recipeparser.core.picture_loss import code_for_status
from recipeparser.exceptions import SiteRefusedError, UrlFetchError
from recipeparser.io.readers.fetch_watchdog import Watchdog
from recipeparser.io.readers.guarded_fetch import page_get
from tests.page_gets import page_gets

_PAGE = "https://www.example.com/p.jpg"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "refused"), (402, "refused"), (403, "refused"), (429, "refused"), (451, "refused"),
     (404, "not_found"), (410, "not_found"), (500, "other"), (302, "other")],
)
def test_code_for_status(status: int, code: str) -> None:
    assert code_for_status(status) == code


def test_url_fetch_error_kind_defaults_to_other() -> None:
    assert UrlFetchError("x").kind == "other"
    assert UrlFetchError("x", kind="timed_out").kind == "timed_out"
    assert SiteRefusedError("x", host="a.com").kind == "other"


# ── the guarded fetch names its timeout and byte-cap sites ──────────────────────


class _Response:
    def __init__(self, body: bytes = b"", status: int = 200, location: Optional[str] = None) -> None:
        self.raw = urllib3.HTTPResponse(io.BytesIO(body), preload_content=False)
        self.status_code = status
        self.headers: Dict[str, str] = {"location": location} if location else {}
        self._content: Optional[bytes] = None

    @property
    def content(self) -> Optional[bytes]:
        return self._content

    def close(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _no_proxy_and_public_dns(monkeypatch: Any) -> Iterator[None]:
    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True):
        yield


def _kind_of(answers: List[Any], **kwargs: Any) -> str:
    with page_gets(side_effect=answers):
        with pytest.raises(UrlFetchError) as excinfo:
            page_get(_PAGE, timeout=5, base_language="en", **kwargs)
    return excinfo.value.kind


def test_a_connect_timeout_is_timed_out() -> None:
    assert _kind_of([requests.exceptions.ConnectTimeout("slow")]) == "timed_out"


def test_a_read_timeout_is_timed_out() -> None:
    assert _kind_of([requests.exceptions.ReadTimeout("slow")]) == "timed_out"


def test_a_body_read_timeout_is_timed_out() -> None:
    response = _Response(b"x")

    def slow(*args: Any, **kwargs: Any) -> bytes:
        raise urllib3.exceptions.ReadTimeoutError(None, _PAGE, "slow")  # type: ignore[arg-type]

    response.raw.read1 = slow  # type: ignore[method-assign]
    assert _kind_of([response], max_bytes=10) == "timed_out"


def test_a_body_past_the_cap_is_too_large() -> None:
    assert _kind_of([_Response(b"x" * 2_000_001)], max_bytes=2_000_000) == "too_large"


def test_a_decoded_body_past_the_cap_is_too_large() -> None:
    bomb = _Response(gzip.compress(b"x" * 2_000_001))
    bomb.headers["content-encoding"] = "gzip"
    assert _kind_of([bomb], max_bytes=2_000_000) == "too_large"


def test_a_spent_watchdog_is_timed_out() -> None:
    watch = Watchdog(0)
    try:
        with pytest.raises(UrlFetchError) as excinfo:
            watch.check()
    finally:
        watch.stop()
    assert excinfo.value.kind == "timed_out"


def test_the_other_failures_stay_other() -> None:
    assert _kind_of([requests.exceptions.ConnectionError("down")]) == "other"
    assert _kind_of([_Response(status=302, location="http://127.0.0.1/")]) == "other"


# ── the picture fetch's codes ───────────────────────────────────────────────────


class _Picture:
    def __init__(self, status: int = 200) -> None:
        self.status_code = status
        self.content = b"bytes"
        self.headers = {"content-type": "image/png; charset=x"}


def _fetch() -> Any:
    return _fetch_picture_sync(_PAGE, 5, None, "en")


@pytest.mark.parametrize(("kind", "code"), [("timed_out", "timed_out"), ("too_large", "too_large"), ("other", "other")])
def test_a_fetch_error_carries_its_kind_as_the_code(kind: str, code: str) -> None:
    error = UrlFetchError("did not respond in time.", kind=kind)  # type: ignore[arg-type]
    with patch.object(page_fetch, "page_get", side_effect=error):
        with pytest.raises(PictureFetchError) as excinfo:
            _fetch()
    assert excinfo.value.code == code
    assert excinfo.value.__cause__ is error


def test_a_default_fetch_error_is_other_whatever_its_words() -> None:
    with patch.object(page_fetch, "page_get", side_effect=UrlFetchError("did not respond in time.")):
        with pytest.raises(PictureFetchError) as excinfo:
            _fetch()
    assert excinfo.value.code == "other"


@pytest.mark.parametrize(("status", "code"), [(403, "refused"), (404, "not_found"), (500, "other")])
def test_an_error_status_is_coded(status: int, code: str) -> None:
    with patch.object(page_fetch, "page_get", return_value=_Picture(status)):
        with pytest.raises(PictureFetchError) as excinfo:
            _fetch()
    assert excinfo.value.code == code
    assert excinfo.value.reason == f"could not be downloaded: {status}"


def test_bytes_that_are_not_a_picture_are_not_a_picture() -> None:
    with patch.object(page_fetch, "page_get", return_value=_Picture()), \
         patch.object(page_fetch, "picture_header", side_effect=PictureDecodeError("not a picture")):
        with pytest.raises(PictureFetchError) as excinfo:
            _fetch()
    assert excinfo.value.code == "not_a_picture"


def test_a_picture_over_the_pixel_cap_is_too_large() -> None:
    with patch.object(page_fetch, "page_get", return_value=_Picture()), \
         patch.object(page_fetch, "picture_header", return_value=(MAX_PICTURE_PIXELS, 2)):
        with pytest.raises(PictureFetchError) as excinfo:
            _fetch()
    assert excinfo.value.code == "too_large"


def test_not_downloaded_carries_the_fetch_errors_code() -> None:
    error = PictureFetchError("could not be downloaded: 403", "refused")
    with patch.object(page_fetch, "fetch_picture", new=AsyncMock(side_effect=error)):
        outcome = asyncio.run(page_fetch.upload_image_to_storage(_PAGE, "r1", base_language="en"))
    assert outcome == NotDownloaded("could not be downloaded: 403", "refused")
    assert outcome.code == "refused"


def test_a_food_check_refusal_is_not_food() -> None:
    assert Refused("not food (vehicle)").code == "not_food"
