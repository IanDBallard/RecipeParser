"""An error as a log may hold it: its type, a database error's code, and where it was raised.

Never its message, nor ``exc_info``, which prints it: Postgres and pydantic quote the row or the value they
refuse, and so a recipe's text.
"""
from __future__ import annotations

import traceback
from typing import List, Optional

from postgrest.exceptions import APIError


def error_name(exc: BaseException) -> str:
    """The type of ``exc`` and of each error it was raised from, a database error with its SQLSTATE or API code."""
    names: List[str] = []
    seen: List[BaseException] = []
    error: Optional[BaseException] = exc
    while error is not None and not any(error is s for s in seen):  # causes can be set by hand, into a cycle
        seen.append(error)
        name = type(error).__name__
        names.append(f"{name} ({error.code})" if isinstance(error, APIError) else name)
        error = error.__cause__
    return ", caused by ".join(names)


def error_name_and_frames(exc: BaseException) -> str:
    """``error_name``, then the frames ``exc`` passed through, one entry to a line."""
    return f"{error_name(exc)}\n{''.join(traceback.format_tb(exc.__traceback__))}"
