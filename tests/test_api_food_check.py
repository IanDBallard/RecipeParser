"""A URL import's picture passes the food check before it is stored (Cayenne Fix Roadmap F-209).

The page offers its candidates in order (og:image, the JSON-LD Recipe's images, the scraper's
markdown images); each is fetched and checked, and the first that is food is stored. Every other
route reaches the check through RecipePipeline, which is handed the same call.
"""
from __future__ import annotations

import asyncio
import io
import os
from typing import Any, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image

# As tests/test_api.py: the auth bypass must be set before the app is imported.
os.environ.setdefault("DISABLE_AUTH", "1")
os.environ.setdefault("TEST_USER_ID", "00000000-0000-0000-0000-000000000001")
os.environ.setdefault("GOOGLE_API_KEY", "dummy-key-for-tests")

from recipeparser.adapters import api as api_mod  # noqa: E402
from recipeparser.adapters import ingest_jobs  # noqa: E402
from recipeparser.adapters import page_fetch as page_fetch_mod  # noqa: E402
from recipeparser.adapters.api import app  # noqa: E402
from recipeparser.adapters.job_sink import JobSink  # noqa: E402
from recipeparser.adapters.page_fetch import (  # noqa: E402
    NotDownloaded,
    PictureFetchError,
    Refused,
    Stored,
    fetch_picture,
    page_pictures,
    upload_image_to_storage,
)
from recipeparser.core.picture_check import MAX_PICTURE_CANDIDATES, FoodVerdict  # noqa: E402
from recipeparser.core.picture_loss import LostPicture  # noqa: E402
from recipeparser.io.readers.url import PageMeta  # noqa: E402
from tests.page_gets import page_gets  # noqa: E402
from tests.queued_ingest import QueuedIngests  # noqa: E402
from tests.test_api import _patch_pipeline_and_writer  # noqa: E402

#: The job owner's language read is test_ingest_base_language.py's; here every owner's is English.
pytestmark = pytest.mark.usefixtures("owner_reads_english")

_QUEUED = QueuedIngests()


@pytest.fixture(autouse=True)
def queued_rows(monkeypatch: Any) -> Any:
    """A submit only inserts its pending row; ``_drain`` runs it as the dispatcher does after its claim."""
    _QUEUED.rows.clear()
    monkeypatch.setattr(api_mod._job_rows, "create", _QUEUED.create)
    yield _QUEUED
    _QUEUED.rows.clear()


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (400, 300), (190, 100, 40)).save(out, "JPEG")
    return out.getvalue()


def _ask(kind: str):
    seen: List[int] = []

    def ask(data: bytes, mime_type: str) -> FoodVerdict:
        seen.append(len(data))
        return FoodVerdict(kind=kind)  # type: ignore[arg-type]

    ask.seen = seen  # type: ignore[attr-defined]
    return ask


# ── the candidates, in order ──────────────────────────────────────────────────


def test_the_og_image_then_the_json_ld_images_then_the_markdowns_each_once_at_most_three():
    meta = PageMeta("https://x.test/og.jpg", None, ("https://x.test/og.jpg", "https://x.test/ld.jpg"))
    markdown = "![a](https://x.test/md1.jpg) ![b](https://x.test/md2.jpg)"
    assert page_pictures(meta, markdown, limit=MAX_PICTURE_CANDIDATES) == [
        "https://x.test/og.jpg", "https://x.test/ld.jpg", "https://x.test/md1.jpg",
    ]


def test_a_badge_is_never_a_candidate_wherever_it_comes_from():
    logo = "https://x.test/assets/site-logo.png"
    meta = PageMeta(logo, None, (logo,))
    markdown = f"og:image: {logo}\n![Logo]({logo}) ![Dish](https://x.test/dish.jpg)"
    assert page_pictures(meta, markdown, limit=MAX_PICTURE_CANDIDATES) == ["https://x.test/dish.jpg"]


def test_a_page_with_no_picture_has_no_candidates():
    assert page_pictures(PageMeta(None, None), "1 cup flour", limit=MAX_PICTURE_CANDIDATES) == []


# ── one candidate: fetched, checked, stored ─────────────────────────────────


def _store(url: Optional[str] = "https://storage.test/r.jpg") -> Tuple[MagicMock, object]:
    store = MagicMock()
    store.return_value.put.return_value = url
    return store, patch.object(page_fetch_mod, "SupabaseImageStore", store)


def test_a_picture_that_is_not_food_is_not_stored():
    store, patched = _store()
    with patched, patch.object(page_fetch_mod, "fetch_picture", new=AsyncMock(return_value=(_jpeg(), "image/jpeg"))):
        url = asyncio.run(upload_image_to_storage("https://x.test/suv.jpg", "rid", _ask("vehicle"), base_language="de"))
    assert url == Refused("not food (vehicle)")
    store.return_value.put.assert_not_called()


def test_a_picture_of_food_is_stored():
    store, patched = _store()
    data = _jpeg()
    with patched, patch.object(page_fetch_mod, "fetch_picture", new=AsyncMock(return_value=(data, "image/jpeg"))):
        url = asyncio.run(upload_image_to_storage("https://x.test/dish.jpg", "rid", _ask("dish"), base_language="de"))
    assert url == Stored("https://storage.test/r.jpg")
    store.return_value.put.assert_called_once_with(data, "rid", "image/jpeg")


def test_a_check_that_cannot_run_stores_the_picture_as_before():
    def broken(data: bytes, mime_type: str) -> FoodVerdict:
        raise TimeoutError("read timed out")

    store, patched = _store()
    with patched, patch.object(page_fetch_mod, "fetch_picture", new=AsyncMock(return_value=(_jpeg(), "image/jpeg"))):
        url = asyncio.run(upload_image_to_storage("https://x.test/dish.jpg", "rid", broken, base_language="de"))
    assert url == Stored("https://storage.test/r.jpg")


def test_a_picture_that_cannot_be_fetched_is_neither_checked_nor_stored():
    store, patched = _store()
    ask = _ask("dish")
    with patched, patch.object(
        page_fetch_mod, "fetch_picture",
        new=AsyncMock(side_effect=PictureFetchError("could not be downloaded: 404", "not_found"))
    ):
        outcome = asyncio.run(upload_image_to_storage("https://x.test/gone.jpg", "rid", ask, base_language="de"))
    assert outcome == NotDownloaded("could not be downloaded: 404", "not_found")
    assert ask.seen == []  # type: ignore[attr-defined]
    store.return_value.put.assert_not_called()


# ── the URL job ───────────────────────────────────────────────────────────────


class _Resp:
    text = "Title: Duck\n\n![Dish](https://cdn.site.test/uploads/dish.jpg)\n\n1 duck breast"

    def raise_for_status(self) -> None:
        return None


def _losses_spy() -> Any:
    """Watch what JobSink.on_picture_lost is handed, while it still does its work (Cayenne F-1081)."""
    return patch.object(JobSink, "on_picture_lost", autospec=True, side_effect=JobSink.on_picture_lost)


def _handed(spy: Any) -> List[LostPicture]:
    return [c.args[1] for c in spy.call_args_list]


def _writes_one_recipe(mock_pipeline_cls: Any) -> None:
    """The mocked pipeline counts one recipe as written on the job's sink, with no database.

    A read-time lost picture is reported only when the job wrote a recipe (Cayenne F-1081, G4).
    """
    def _run(chunks: Any, *, on_result: Any, **_kwargs: Any) -> List[Any]:
        on_result.__self__.recipe_count += 1
        return []

    mock_pipeline_cls.return_value.run.side_effect = _run


def _drain(tc: TestClient, body: dict) -> None:
    resp = tc.post("/jobs", json=body)
    assert resp.status_code == 202
    _QUEUED.run(resp.json()["job_id"], tc)


def test_a_refused_og_image_gives_way_to_the_pages_photo():
    stack, _client, mock_pipeline_cls = _patch_pipeline_and_writer()
    upload = AsyncMock(side_effect=[Refused("an advert"), Stored("https://storage.test/dish.jpg")])
    with stack, \
         page_gets(return_value=_Resp()), \
         patch.object(page_fetch_mod, "fetch_page_meta",
                      new=AsyncMock(return_value=PageMeta("https://cdn.site.test/suv-advert.jpg", None))), \
         patch.object(ingest_jobs, "upload_image_to_storage", new=upload), \
         TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"url": "https://www.epicurious.test/recipes/duck"})

    assert [c.args[0] for c in upload.await_args_list] == [
        "https://cdn.site.test/suv-advert.jpg", "https://cdn.site.test/uploads/dish.jpg",
    ]
    assert all(c.args[2] is not None for c in upload.await_args_list)  # each one checked
    chunks = mock_pipeline_cls.return_value.run.call_args.args[0]
    assert chunks[0].image_url == "https://storage.test/dish.jpg"


def test_no_candidate_that_is_food_is_a_recipe_without_a_picture_not_a_failed_job():
    stack, _client, mock_pipeline_cls = _patch_pipeline_and_writer()
    with stack, \
         page_gets(return_value=_Resp()), \
         patch.object(page_fetch_mod, "fetch_page_meta", new=AsyncMock(return_value=PageMeta(None, None))), \
         patch.object(
             ingest_jobs, "upload_image_to_storage",
             new=AsyncMock(return_value=NotDownloaded("is not a picture", "not_a_picture"))
         ), \
         TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"url": "https://www.epicurious.test/recipes/duck"})

    mock_pipeline_cls.return_value.run.assert_called_once()
    assert mock_pipeline_cls.return_value.run.call_args.args[0][0].image_url is None


def test_a_storage_failure_keeps_the_url_recipe_and_counts_the_lost_picture():
    """A storage outage is not "no picture": it is counted on the job (architecture review 2026-11-25)."""
    from recipeparser.exceptions import ImageStoreError

    stack, _client, mock_pipeline_cls = _patch_pipeline_and_writer()
    _writes_one_recipe(mock_pipeline_cls)
    upload = AsyncMock(side_effect=ImageStoreError("bucket unreachable"))
    with stack, _losses_spy() as spy, \
         page_gets(return_value=_Resp()), \
         patch.object(page_fetch_mod, "fetch_page_meta",
                      new=AsyncMock(return_value=PageMeta("https://cdn.site.test/dish.jpg", None))), \
         patch.object(ingest_jobs, "upload_image_to_storage", new=upload), \
         TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"url": "https://www.epicurious.test/recipes/duck"})

    assert upload.await_count == 1, "storage refused: no point trying the next candidate"
    run = mock_pipeline_cls.return_value.run
    run.assert_called_once()
    assert run.call_args.args[0][0].image_url is None
    sink = run.call_args.kwargs["on_result"].__self__
    assert sink.pictures_lost_count == 1
    assert sink.refused_links == []
    assert sink.finalize_payload(True)["pictures_lost"] == {
        "count": 1, "items": [{"label": None, "code": "not_stored"}],
    }
    # The sink's own on_picture_lost (the spy wraps it).
    assert run.call_args.kwargs["on_picture_lost"].__self__ is sink
    [loss] = _handed(spy)
    assert (loss.label, loss.code) == (None, "not_stored")  # a URL import's label is null (F-1081)


def test_the_pipeline_is_handed_the_food_check_for_every_other_route():
    """A file (PDF, EPUB, Paprika) or pasted text: the pipeline asks before it stores."""
    stack, mock_client, mock_pipeline_cls = _patch_pipeline_and_writer()
    with stack, patch.object(api_mod._gemini_mod, "ask_is_food", return_value=FoodVerdict(kind="dish")) as ask, \
            TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"text": "Boil water. Add pasta."})
        food_check = mock_pipeline_cls.call_args.kwargs["food_check"]
        assert food_check(b"jpeg", "image/jpeg").kind == "dish"
    ask.assert_called_once_with(mock_client.return_value, b"jpeg", "image/jpeg")


# ── the lost picture (Cayenne F-1080, design 1c) ───────────────────────────────


class _Page:
    """What ``page_get`` answers: a status, a body and a content type."""

    def __init__(self, status: int = 200, content: bytes = b"", ctype: str = "image/jpeg") -> None:
        self.status_code = status
        self.content = content
        self.headers = {"content-type": ctype}


def _run_url_job(
    page_meta: PageMeta, *, upload: Any = None, page_get_answer: Any = None, ask_is_food: Any = None,
    jina: Any = None,
) -> Any:
    """Drain one URL job that writes one recipe and return the pipeline's ``run`` mock."""
    stack, _client, mock_pipeline_cls = _patch_pipeline_and_writer()
    _writes_one_recipe(mock_pipeline_cls)
    with stack, \
         page_gets(return_value=jina or _Resp()), \
         patch.object(page_fetch_mod, "fetch_page_meta", new=AsyncMock(return_value=page_meta)), \
         patch.object(page_fetch_mod, "page_get", new=page_get_answer or MagicMock()), \
         patch.object(page_fetch_mod, "SupabaseImageStore", MagicMock()), \
         patch.object(
             ingest_jobs, "upload_image_to_storage",
             **({"new": upload} if upload else {"wraps": upload_image_to_storage}),
         ), \
         patch.object(
             api_mod._gemini_mod, "ask_is_food",
             new=ask_is_food or MagicMock(return_value=FoodVerdict(kind="dish")),
         ), \
         TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"url": "https://www.epicurious.test/recipes/duck"})
    return mock_pipeline_cls.return_value.run


def test_a_refused_download_is_reported_lost():
    with _losses_spy() as spy:
        run = _run_url_job(
            PageMeta("https://cdn.site.test/og.jpg", None),
            page_get_answer=MagicMock(return_value=_Page(status=403)),
        )
    run.assert_called_once()
    assert run.call_args.args[0][0].image_url is None
    sink = run.call_args.kwargs["on_result"].__self__
    assert sink.pictures_lost_count == 1  # two candidates tried, one loss
    assert sink.refused_links == []
    # The last candidate's code; the label is null, since the recipe is not yet named (F-1081).
    assert sink.finalize_payload(True)["pictures_lost"] == {"count": 1, "items": [{"label": None, "code": "refused"}]}
    assert _handed(spy) == [LostPicture(None, "refused", "could not be downloaded: 403")]


def test_a_malformed_redirect_is_a_lost_picture_not_a_failed_job():
    """A picture whose redirect names no address ("http://[bad/x") is lost; the recipe is kept."""
    from recipeparser.io.readers import guarded_fetch

    class _Everywhere(_Resp):
        """Jina's answer, and every picture GET's: a redirect to a malformed address."""

        status_code = 302
        headers = {"location": "http://[bad/x"}

        def close(self) -> None:
            return None

    with patch.object(guarded_fetch, "_resolves_to_public", return_value=True):
        run = _run_url_job(
            PageMeta("https://cdn.site.test/og.jpg", None), page_get_answer=guarded_fetch.page_get, jina=_Everywhere(),
        )
    run.assert_called_once()
    assert run.call_args.args[0][0].image_url is None
    sink = run.call_args.kwargs["on_result"].__self__
    assert sink.pictures_lost_count == 1
    assert sink.refused_links == []
    assert [i["label"] for i in sink.finalize_payload(True)["pictures_lost"]["items"]] == [None]


def test_a_food_refusal_is_reported_lost():
    with _losses_spy() as spy:
        run = _run_url_job(
            PageMeta("https://cdn.site.test/og.jpg", None),
            page_get_answer=MagicMock(return_value=_Page(content=_jpeg())),
            ask_is_food=MagicMock(return_value=FoodVerdict(kind="vehicle")),
        )
    sink = run.call_args.kwargs["on_result"].__self__
    assert sink.pictures_lost_count == 1
    assert sink.refused_links == []
    assert sink.finalize_payload(True)["pictures_lost"] == {"count": 1, "items": [{"label": None, "code": "not_food"}]}
    assert _handed(spy) == [LostPicture(None, "not_food", "not food (vehicle)")]
    assert run.call_args.args[0][0].image_url is None


def test_a_stored_picture_is_not_a_loss():
    run = _run_url_job(
        PageMeta("https://cdn.site.test/og.jpg", None),
        upload=AsyncMock(return_value=Stored("https://storage.test/dish.jpg")),
    )
    assert run.call_args.args[0][0].image_url == "https://storage.test/dish.jpg"
    sink = run.call_args.kwargs["on_result"].__self__
    assert sink.pictures_lost_count == 0
    assert "pictures_lost" not in sink.finalize_payload(True)


def test_no_candidates_is_no_loss():
    upload = AsyncMock()
    stack, _client, mock_pipeline_cls = _patch_pipeline_and_writer()

    class _Bare:
        text = "Title: Duck\n\n1 duck breast"

        def raise_for_status(self) -> None:
            return None

    with stack, \
         page_gets(return_value=_Bare()), \
         patch.object(page_fetch_mod, "fetch_page_meta", new=AsyncMock(return_value=PageMeta(None, None))), \
         patch.object(ingest_jobs, "upload_image_to_storage", new=upload), \
         TestClient(app, raise_server_exceptions=False) as tc:
        _drain(tc, {"url": "https://www.epicurious.test/recipes/duck"})
    upload.assert_not_awaited()
    assert mock_pipeline_cls.return_value.run.call_args.kwargs["on_result"].__self__.refused_link_count == 0


# ── fetch_picture ─────────────────────────────────────────────────────────────


def _fetch(answer: Any) -> Any:
    mock = MagicMock(side_effect=answer) if isinstance(answer, Exception) else MagicMock(return_value=answer)
    return patch.object(page_fetch_mod, "page_get", new=mock)


def test_fetch_picture_returns_the_bytes_and_their_type():
    data = _jpeg()
    with _fetch(_Page(content=data, ctype="image/jpeg; charset=binary")):
        assert asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de")) == (data, "image/jpeg")


def test_fetch_picture_gives_page_get_its_budget():
    data = _jpeg()
    with _fetch(_Page(content=data)) as get:
        asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
        asyncio.run(fetch_picture("https://x.test/a.jpg", timeout=10, total=42, base_language="de"))
    assert [(c.kwargs["timeout"], c.kwargs["total"]) for c in get.call_args_list] == [(30, None), (10, 42)]
    assert {c.kwargs["base_language"] for c in get.call_args_list} == {"de"}


def test_fetch_picture_refuses_html():
    with _fetch(_Page(content=b"<html><body>Not found</body></html>", ctype="text/html")):
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
    assert excinfo.value.reason == "is not a picture"


def test_fetch_picture_refuses_a_large_header():
    out = io.BytesIO()
    Image.new("1", (7000, 6000)).save(out, "PNG")  # 42 megapixels, a few KB
    with _fetch(_Page(content=out.getvalue(), ctype="image/png")):
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.png", base_language="de"))
    assert excinfo.value.reason == "is too large"


def test_fetch_picture_reports_the_status():
    with _fetch(_Page(status=403)):
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
    assert excinfo.value.reason == "could not be downloaded: 403"


def test_fetch_picture_goes_through_page_get():
    """A redirect to a private address is refused by page_get's per-hop check, not followed."""
    import requests

    hop = requests.Response()
    hop.status_code = 302
    hop.headers["location"] = "http://127.0.0.1/secret.jpg"
    hop.raw = _raw(b"")
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
         page_gets(side_effect=[hop]) as get:
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
    assert excinfo.value.reason == "is not a public web address"
    assert get.call_count == 1


def _raw(body: bytes) -> Any:
    import urllib3

    return urllib3.HTTPResponse(io.BytesIO(body), preload_content=False)


def test_fetch_picture_reads_a_capped_body_on_a_real_response():
    """page_get's capped read, on a real requests.Response over a urllib3 stream, not a fake ``.content``."""
    import requests

    data = _jpeg()
    real = requests.Response()
    real.status_code = 200
    real.headers["content-type"] = "image/jpeg"
    real.raw = _raw(data)
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
         page_gets(return_value=real):
        assert asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de")) == (data, "image/jpeg")


def test_an_oversize_download_says_exactly_how_large_is_too_large():
    import requests

    real = requests.Response()
    real.status_code = 200
    real.raw = _raw(b"x" * 15_000_001)
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True), \
         page_gets(return_value=real):
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
    assert excinfo.value.reason == "is larger than 15 MB"


def test_a_network_failure_is_a_reason_not_a_crash():
    from recipeparser.exceptions import UrlFetchError

    with _fetch(UrlFetchError("did not respond in time.")):
        with pytest.raises(PictureFetchError) as excinfo:
            asyncio.run(fetch_picture("https://x.test/a.jpg", base_language="de"))
    assert excinfo.value.reason == "did not respond in time"
