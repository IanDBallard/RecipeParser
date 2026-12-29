"""recipeparser/adapters/owned_recipe.py - a recipe read as its owner's, or refused in the caller's words."""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from postgrest.exceptions import APIError

from recipeparser.adapters import recipe_images_api
from recipeparser.adapters.owned_recipe import OwnedRecipeWords, owned_recipe
from tests.unit.share_fakes import FakeSupabase

RECIPE = "11111111-1111-1111-1111-111111111111"
WORDS = OwnedRecipeWords(
    not_configured="No kitchen here.",
    unreachable="The shelf is out of reach.",
    not_found="No recipe '{recipe_id}'.",
    doing="testing it",
)


def _library() -> FakeSupabase:
    sb = FakeSupabase()
    sb.tables["recipes"] = [{"id": RECIPE, "user_id": "cook-1", "title": "Plum tart"}]
    return sb


def _refusal(sb: Any, user_id: str = "cook-1", recipe_id: str = RECIPE) -> tuple[int, str]:
    with pytest.raises(HTTPException) as e:
        owned_recipe(lambda: sb, recipe_id, user_id, words=WORDS)
    return e.value.status_code, e.value.detail


def test_the_owner_gets_the_client_and_the_row() -> None:
    sb = _library()
    client, row = owned_recipe(lambda: sb, RECIPE, "cook-1", "id, title", words=WORDS)
    assert client is sb
    assert (row["id"], row["title"]) == (RECIPE, "Plum tart")


def test_only_the_named_columns_are_read_and_the_id_alone_by_default() -> None:
    sb = MagicMock()
    chain = sb.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value
    chain.execute.return_value.data = [{"id": RECIPE}]
    owned_recipe(lambda: sb, RECIPE, "cook-1", words=WORDS)
    owned_recipe(lambda: sb, RECIPE, "cook-1", "id, source_url", words=WORDS)
    assert [c.args for c in sb.table.return_value.select.call_args_list] == [("id",), ("id, source_url",)]


def test_another_cooks_recipe_reads_as_one_that_does_not_exist() -> None:
    assert _refusal(_library(), user_id="cook-2") == (404, f"No recipe '{RECIPE}'.")
    assert _refusal(_library(), recipe_id="missing") == (404, "No recipe 'missing'.")


def test_no_client_is_a_503_in_the_callers_words() -> None:
    assert _refusal(None) == (503, "No kitchen here.")


def test_a_database_error_is_a_503_and_its_message_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    sb = _library()
    sb.raises[("recipes", "select")] = APIError({"code": "57014", "message": "Plum tart", "details": "200 g plums"})
    with caplog.at_level(logging.ERROR):
        assert _refusal(sb) == (503, "The shelf is out of reach.")
    assert f"Could not read recipe {RECIPE} while testing it: APIError (57014)" in caplog.text
    assert "lum" not in caplog.text


# -- the picture endpoints, its first callers -----------------------------------------------------

PICTURE_CALLS = [
    ("post", "/image", {"files": {"file": ("dinner.jpg", b"\xff\xd8", "image/jpeg")}}),
    ("delete", "/image", {}),
    ("post", "/image/generate", {"json": {"title": "Plum tart"}}),
    ("get", "/image/page", {}),
    ("post", "/image/page", {"json": {"token": "t"}}),
]


def _pictures(get_service_client: Any, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(recipe_images_api, "_page_picture_key", lambda: b"k" * 32)
    app = FastAPI()
    app.include_router(
        recipe_images_api.build_router(
            lambda: {"sub": "cook-2"}, lambda: None, get_service_client, MagicMock, lambda kind, user_id: None
        )
    )
    return TestClient(app)


@pytest.mark.parametrize(("method", "path", "body"), PICTURE_CALLS)
def test_each_picture_request_keeps_its_words(
    method: str, path: str, body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(sb: Any) -> tuple[int, str]:
        resp = getattr(_pictures(lambda: sb, monkeypatch), method)(f"/recipes/{RECIPE}{path}", **body)
        return resp.status_code, resp.json()["detail"]

    broken = _library()
    broken.raises[("recipes", "select")] = RuntimeError("down")
    assert answer(None) == (503, "Recipe AI is not configured to store pictures.")
    assert answer(broken) == (503, "Could not reach the recipe.")
    assert answer(_library()) == (404, f"Recipe '{RECIPE}' not found.")


@pytest.mark.parametrize(("method", "path", "body"), PICTURE_CALLS)
def test_each_picture_request_reads_off_the_event_loop(
    method: str, path: str, body: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    loops: list[bool] = []

    def client() -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loops.append(False)
        else:
            loops.append(True)

    getattr(_pictures(client, monkeypatch), method)(f"/recipes/{RECIPE}{path}", **body)
    assert loops == [False]
