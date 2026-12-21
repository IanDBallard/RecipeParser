"""The cook's base language, read from their profile (foreign-language recipes D3)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from postgrest.exceptions import APIError

from recipeparser.adapters.profiles import read_base_language
from recipeparser.exceptions import ProfileReadError


class _Profiles:
    """The ``profiles`` read as PostgREST answers it: rows, or an error."""

    def __init__(self, answer: Any) -> None:
        self.answer, self.asked = answer, []

    def table(self, name: str) -> "_Profiles":
        self.asked.append(name)
        return self

    def select(self, columns: str) -> "_Profiles":
        self.asked.append(columns)
        return self

    def eq(self, column: str, value: str) -> "_Profiles":
        self.asked.append((column, value))
        return self

    def limit(self, n: int) -> "_Profiles":
        return self

    def execute(self) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return MagicMock(data=self.answer)


def test_the_cooks_own_row_answers() -> None:
    sb = _Profiles([{"base_language": "de"}])
    assert read_base_language(sb, "u1") == "de"
    assert sb.asked == ["profiles", "base_language", ("id", "u1")]


@pytest.mark.parametrize(
    "answer",
    [
        [], None, [{"base_language": None}], [{"base_language": ""}],
        httpx.ConnectError("down"), APIError({"message": "no", "code": "42501", "hint": None, "details": None}),
    ],
    ids=["no row", "no data", "null", "blank", "network", "database"],
)
def test_a_failed_or_empty_read_raises_and_never_answers_english(answer: Any) -> None:
    with pytest.raises(ProfileReadError):
        read_base_language(_Profiles(answer), "u1")


def test_no_database_raises() -> None:
    with pytest.raises(ProfileReadError):
        read_base_language(None, "u1")
