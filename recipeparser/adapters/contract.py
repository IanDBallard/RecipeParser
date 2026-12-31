"""
recipeparser/adapters/contract.py — the contract number and the release every answer names.

The Cayenne app and this API deploy separately, so each answer says which contract this API
speaks and which release it is. Nothing is refused here.
"""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, MutableMapping

from recipeparser.adapters.auth import _ASGIApp, _Receive, _Scope, _Send

API_CONTRACT = 1

CONTRACT_HEADER = "Cayenne-Contract"
BUILD_HEADER = "Cayenne-Build"
VERSION_HEADER = "Cayenne-Api-Version"


def read_release(pyproject: Path = Path(__file__).resolve().parents[2] / "pyproject.toml") -> str:
    """The release pyproject.toml declares. An unreadable one stops start-up."""
    try:
        return str(tomllib.loads(pyproject.read_text("utf-8"))["project"]["version"])
    except (OSError, tomllib.TOMLDecodeError, KeyError) as exc:
        raise RuntimeError(f"cannot read the release from {pyproject}") from exc


RELEASE: str = read_release()


class ContractMiddleware:
    """ASGI middleware: every HTTP answer carries the contract number and the release."""

    def __init__(self, app: _ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: _Scope, receive: _Receive, send: _Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_named(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                message = {**message, "headers": [
                    *message.get("headers", []),
                    (CONTRACT_HEADER.lower().encode(), str(API_CONTRACT).encode()),
                    (VERSION_HEADER.lower().encode(), RELEASE.encode()),
                ]}
            await send(message)

        await self.app(scope, receive, send_named)
