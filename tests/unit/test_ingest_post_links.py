"""An import of a social post that links to its recipe, from the job's read to its row (social post links design)."""
from __future__ import annotations

import logging
from typing import Any, List, Tuple
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest

from recipeparser.adapters import ingest_jobs, page_fetch, post_follow
from recipeparser.adapters.page_fetch import Stored
from recipeparser.core.chunk_recipes import ChunkRecipes
from recipeparser.core.models import Chunk, InputType
from recipeparser.exceptions import SiteRefusedError
from recipeparser.io.readers.url import PageMeta
from recipeparser.models import RecipeExtraction
from tests.unit.test_ingest_base_language import _jobs, _Profiles, _Rows, _run
from tests.unit.test_ingest_base_language import pipeline as pipeline  # the fixture

POST = "https://www.instagram.com/p/EXAMPLE/"
SOUP = "https://example.com/lemon-lentil-soup"
POST_TEXT = (
    f'Title: A Cook on Instagram: "Lemon lentil soup\n\nFull recipe: {SOUP}"\n\n'
    f"URL Source: {POST}\n\nMarkdown Content:\n" + "A bowl for cold days. " * 60
)
SOUP_TEXT = "Lemon lentil soup. " * 60


class _Web:
    """The pages the reader answers, the recipes the AI finds in each, and what was asked of them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.pages: dict[str, Any] = {POST: POST_TEXT, SOUP: SOUP_TEXT}  # address -> text or an exception
        self.recipes: dict[str, ChunkRecipes] = {}
        self.read: List[str] = []

        def read(url: str) -> List[Chunk]:
            self.read.append(url)
            text = self.pages[url]
            if isinstance(text, Exception):
                raise text
            return [Chunk(text=text, input_type=InputType.URL, source_url=url)]

        async def head(url: str, *, base_language: str) -> PageMeta:
            return PageMeta(f"{url.rstrip('/')}/hero.jpg", None)

        reader = create_autospec(page_fetch.UrlReader)
        reader.return_value.read.side_effect = read
        self.extract = create_autospec(
            post_follow.chunk_recipes, side_effect=lambda chunk, *_a, **_k: self.recipes[chunk.source_url]
        )
        self.final_address = create_autospec(post_follow.final_address, side_effect=lambda url, **_k: url)
        self.upload = AsyncMock(
            spec=ingest_jobs.upload_image_to_storage, return_value=Stored("https://bucket.example/stored.jpg")
        )
        monkeypatch.setattr(page_fetch, "UrlReader", reader)
        monkeypatch.setattr(page_fetch, "fetch_page_meta", head)
        monkeypatch.setattr(post_follow, "chunk_recipes", self.extract)
        monkeypatch.setattr(post_follow, "final_address", self.final_address)
        monkeypatch.setattr(ingest_jobs, "resolve_share_link", lambda url, *, base_language: url)
        monkeypatch.setattr(ingest_jobs, "upload_image_to_storage", self.upload)

    def pictures_tried(self) -> List[str]:
        return [call.args[0] for call in self.upload.call_args_list]


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> _Web:
    return _Web(monkeypatch)


def _import(url: str) -> Tuple[_Rows, List[Tuple[str, bool]]]:
    """The job's row and the refusals it noted, after ``url`` was imported."""
    rows = _Rows()
    notes: List[Tuple[str, bool]] = []
    jobs = _jobs(_Profiles([{"base_language": "en"}]), rows)
    jobs.note_refusal = lambda host, refused: notes.append((host, refused))  # type: ignore[method-assign]
    _run(jobs, {"url": url})
    return rows, notes


def test_the_pipeline_gets_the_linked_page_with_its_own_picture_and_the_carried_recipe(
    web: _Web, pipeline: MagicMock,  # noqa: F811
) -> None:
    soup = RecipeExtraction(
        name="Lemon Lentil Soup", ingredients=["1 onion", "2 lemons", "salt"], directions=["Boil.", "Serve."],
    )
    web.recipes = {POST: ChunkRecipes([], [], 0), SOUP: ChunkRecipes([soup], [], 1)}
    rows, _notes = _import(POST)
    (chunk,) = pipeline.return_value.run.call_args.args[0]
    assert (chunk.source_url, chunk.citation.key) == (SOUP, "example.com")
    assert chunk.image_url == "https://bucket.example/stored.jpg"
    assert chunk.carried == ChunkRecipes([soup], [], 1)
    assert web.pictures_tried() == [f"{SOUP}/hero.jpg"]
    assert rows.finalized[-1]["status"] == "done"


def test_a_post_whose_link_gives_nothing_ends_with_the_sentence_alone(
    web: _Web, pipeline: MagicMock,  # noqa: F811
) -> None:
    web.pages[SOUP] = SiteRefusedError("refused the automated reader.", "example.com")
    web.recipes = {POST: ChunkRecipes([], [], 0)}
    rows, notes = _import(POST)
    (payload,) = rows.finalized
    assert (payload["status"], payload["error_message"], payload["error_reason"]) == (
        "error",
        f"This post links to its recipe at {SOUP}, but that page could not be read. "
        "Open it and paste the recipe's text.",
        None,
    )
    assert notes == [("example.com", True)]  # the linked site refused, not the post's
    pipeline.return_value.run.assert_not_called()
    assert web.pictures_tried() == []


def test_an_ordinary_page_is_neither_followed_nor_extracted_in_the_read(
    web: _Web, pipeline: MagicMock, caplog: pytest.LogCaptureFixture,  # noqa: F811
) -> None:
    page = "https://example.org/a-cooks-diary"
    web.pages[page] = POST_TEXT
    with caplog.at_level(logging.INFO, logger=post_follow.__name__):
        _import(page)
    (chunk,) = pipeline.return_value.run.call_args.args[0]
    assert (chunk.source_url, chunk.carried) == (page, None)
    assert web.read == [page]
    web.extract.assert_not_called()
    web.final_address.assert_not_called()
    assert web.pictures_tried() == [f"{page}/hero.jpg"]
    assert caplog.records == []
