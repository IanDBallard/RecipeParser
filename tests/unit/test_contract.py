"""Every answer names the API's contract number and its release."""
from __future__ import annotations

import asyncio
import tomllib
from pathlib import Path
from typing import Any, List
from unittest.mock import MagicMock

import jwt
import pytest
from fastapi.testclient import TestClient

from recipeparser.adapters import api, auth, contract

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_every_answer_names_the_contract_and_release() -> None:
    for path in ("/health", "/no-such-route"):
        answer = TestClient(api.app).get(path)
        assert answer.headers["cayenne-contract"] == "1"
        assert answer.headers["cayenne-api-version"] == contract.RELEASE


def test_a_sign_in_refusal_names_them_too(monkeypatch: Any) -> None:
    monkeypatch.setattr(auth, "DISABLE_AUTH", False)
    monkeypatch.setattr(jwt, "PyJWKClient", lambda url: MagicMock())
    answer = TestClient(api.app).post("/jobs", json={"text": "x"})
    assert answer.status_code == 401
    assert answer.headers["cayenne-contract"] == "1"
    assert answer.headers["cayenne-api-version"] == contract.RELEASE


def test_health_names_them() -> None:
    body = TestClient(api.app).get("/health").json()
    assert body["contract"] == 1
    assert body["version"] == contract.RELEASE


def test_the_release_is_pyprojects() -> None:
    declared = tomllib.loads(PYPROJECT.read_text("utf-8"))["project"]["version"]
    assert contract.RELEASE == api.app.version == declared


@pytest.mark.parametrize("text", [None, "", "[project]\nname = 'x'\n"], ids=["missing", "empty", "no version"])
def test_a_release_that_cannot_be_read_stops_start_up(tmp_path: Path, text: str | None) -> None:
    file = tmp_path / "pyproject.toml"
    if text is not None:
        file.write_text(text, "utf-8")
    with pytest.raises(RuntimeError, match="pyproject.toml"):
        contract.read_release(file)


def test_cors_allows_and_exposes_the_headers() -> None:
    origin = {"Origin": "http://localhost:5173"}
    preflight = TestClient(api.app).options("/jobs", headers={
        **origin, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "cayenne-contract,cayenne-build"})
    assert preflight.status_code == 200
    exposed = TestClient(api.app).get("/health", headers=origin).headers["access-control-expose-headers"]
    assert {h.strip() for h in exposed.split(",")} == {"Cayenne-Contract", "Cayenne-Api-Version"}


def test_a_streamed_body_is_passed_on_message_by_message() -> None:
    bodies: List[bytes] = []
    before_two: List[bytes] = []

    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"one", "more_body": True})
        before_two.extend(bodies)
        await send({"type": "http.response.body", "body": b"two"})

    async def receive() -> Any:
        return {"type": "http.disconnect"}

    async def send(message: Any) -> None:
        if message["type"] == "http.response.body":
            bodies.append(message["body"])

    asyncio.run(contract.ContractMiddleware(app)({"type": "http"}, receive, send))
    assert before_two == [b"one"]
    assert bodies == [b"one", b"two"]
