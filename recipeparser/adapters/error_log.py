"""An error as a log may hold it: its type, a database error's code, and where it was raised.

Never its message, nor ``exc_info``, which prints it: Postgres and pydantic quote the row or the value they
refuse, and so a recipe's text.
"""
from __future__ import annotations

import traceback
from typing import List, Optional

from postgrest.exceptions import APIError


def error_name(exc: BaseException) -> str:
    """
    The type of ``exc`` and of each error it was raised from, or while handling, a database error with its SQLSTATE or
    API code. A context is followed as a traceback shows it: where there is no cause and ``from None`` hid none. So a
    failure to record a failure names both.
    """
    text = ""
    seen: List[BaseException] = []
    error: Optional[BaseException] = exc
    link = ""
    while error is not None and not any(error is s for s in seen):  # causes can be set by hand, into a cycle
        seen.append(error)
        name = type(error).__name__
        text += link + (f"{name} ({error.code})" if isinstance(error, APIError) else name)
        if error.__cause__ is not None:
            error, link = error.__cause__, ", caused by "
        elif not error.__suppress_context__:
            error, link = error.__context__, ", raised while handling "
        else:
            error = None
    return text


def error_name_and_frames(exc: BaseException) -> str:
    """``error_name``, then the frames ``exc`` passed through, one entry to a line."""
    return f"{error_name(exc)}\n{''.join(traceback.format_tb(exc.__traceback__))}"
