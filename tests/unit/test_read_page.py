"""One function reads a page into a chunk, and the picture step takes what it read. Every fetch is faked."""
from __future__ import annotations

import asyncio
import logging
from typing import Any, List
from unittest.mock import MagicMock, create_autospec

import pytest

from recipeparser.adapters import ingest_jobs, page_fetch
from recipeparser.adapters.page_fetch import NotDownloaded, ReadPage, Refused, Stored, read_page
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_loss import LostPicture
from recipeparser.exceptions import SiteRefusedError, UrlFetchError
from recipeparser.io.readers.url import PageMeta

PAGE = "https://example.com/x"
RAW = "Soup [recipe](https://example.com/a_b)"


def _page_is(monkeypatch: pytest.MonkeyPatch, page_meta: PageMeta, **stated: Any) -> List[str]:
    """The reader answers RAW and the page's head ``page_meta``; returns the fetches, in order."""
    fetches: List[str] = []

    def read(url: str) -> List[Chunk]:
        fetches.append(f"text {url}")
        return [Chunk(text=RAW, input_type=InputType.URL, source_url=url, **stated)]

    async def head(url: str, *, base_language: str) -> PageMeta:
        fetches.append(f"head {url} {base_language}")
        return page_meta

    reader = create_autospec(page_fetch.UrlReader)
    reader.return_value.read.side_effect = read
    monkeypatch.setattr(page_fetch, "UrlReader", reader)
    monkeypatch.setattr(page_fetch, "fetch_page_meta", head)
    return fetches


def test_read_page_keeps_the_text_as_read_beside_the_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    meta = PageMeta("https://example.com/soup.jpg", "A soup.", stated_language="de", stated_region="CH")
    fetches = _page_is(monkeypatch, meta)
    page = asyncio.run(read_page(PAGE, base_language="en"))
    assert page.raw == RAW
    assert page.meta is meta
    assert page.chunk.text == "Soup recipe"
    assert page.chunk.input_type is InputType.URL
    assert page.chunk.citation is not None and page.chunk.meta is not None
    assert (page.chunk.source_url, page.chunk.citation.title) == (PAGE, "example.com")
    assert page.chunk.meta.description == "A soup."
    assert (page.chunk.stated_language, page.chunk.stated_region) == ("de", "CH")
    assert page.chunk.image_url is None
    assert fetches == [f"text {PAGE}", f"head {PAGE} en"]


def test_the_language_the_text_was_read_with_wins_over_the_heads_and_brings_its_own_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _page_is(monkeypatch, PageMeta(None, None, stated_language="de", stated_region="CH"), stated_language="fr")
    page = asyncio.run(read_page(PAGE, base_language="en"))
    assert (page.chunk.stated_language, page.chunk.stated_region) == ("fr", None)


def test_the_recipe_the_page_states_travels_on_its_chunk(monkeypatch: pytest.MonkeyPatch) -> None:
    _page_is(monkeypatch, PageMeta(None, None, stated_recipe="# Soup"))
    page = asyncio.run(read_page(PAGE, base_language="en"))
    assert (page.chunk.text, page.chunk.stated_recipe) == ("Soup recipe", "# Soup")


@pytest.mark.parametrize("error", [UrlFetchError("came back empty."), SiteRefusedError("refused.", "example.com")])
def test_a_page_that_cannot_be_read_raises_and_its_head_is_not_fetched(
    monkeypatch: pytest.MonkeyPatch, error: Exception,
) -> None:
    fetches = _page_is(monkeypatch, PageMeta(None, None))
    page_fetch.UrlReader.return_value.read.side_effect = error  # type: ignore[attr-defined]
    with pytest.raises(type(error)) as raised:
        asyncio.run(read_page(PAGE, base_language="en"))
    assert raised.value is error
    assert fetches == []


def _store(monkeypatch: pytest.MonkeyPatch, page: ReadPage, outcomes: List[Any]) -> Any:
    """Run the picture step for a submitted address that is not the page's: what it returned, tried and lost."""
    upload = create_autospec(ingest_jobs.upload_image_to_storage, side_effect=outcomes)
    monkeypatch.setattr(ingest_jobs, "upload_image_to_storage", upload)
    jobs = ingest_jobs.IngestJobs(
        service_client=MagicMock(), ai_gate=MagicMock(), job_rows=MagicMock(), picture_source=MagicMock(),
        food_check_for=MagicMock(),
    )
    lost: List[LostPicture] = []
    stored = asyncio.run(jobs._store_page_picture(page, "https://social.test/post", MagicMock(), "en", lost))
    return stored, [call.args[0] for call in upload.await_args_list], lost


def _read(raw: str, meta: PageMeta) -> ReadPage:
    return ReadPage(Chunk(text="Soup", input_type=InputType.URL, source_url=PAGE), raw, meta)


def test_the_picture_step_tries_the_pictures_of_the_page_it_is_given(monkeypatch: pytest.MonkeyPatch) -> None:
    page = _read("![Soup](https://example.com/bowl.jpg)", PageMeta("https://example.com/advert.jpg", None))
    stored, tried, lost = _store(monkeypatch, page, [Refused("an advert"), Stored("https://storage.test/bowl.jpg")])
    assert stored == "https://storage.test/bowl.jpg"
    assert tried == ["https://example.com/advert.jpg", "https://example.com/bowl.jpg"]
    assert lost == []


def test_the_picture_step_names_the_submitted_address_in_its_log_line(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    page = _read("Soup", PageMeta("https://example.com/bowl.jpg", None))
    with caplog.at_level(logging.INFO, logger=ingest_jobs.__name__):
        stored, _tried, lost = _store(monkeypatch, page, [NotDownloaded("is not a picture", "not_a_picture")])
    assert stored is None
    assert lost == [LostPicture(None, "not_a_picture", "is not a picture")]
    assert caplog.messages == [
        "No picture of https://social.test/post was stored; the last tried was https://example.com/bowl.jpg."
    ]
