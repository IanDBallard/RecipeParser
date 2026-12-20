"""One stand-in for every page GET in ``recipeparser.io.readers.url``.

Jina's reads call ``requests.get``; ``page_get`` calls the ``get`` of a ``requests.Session`` of its own
(its watchdog needs the connection's socket). Tests that script a read patch both with one mock, so a
list of answers is served in call order across the two, as it was when both were ``requests.get``.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator
from unittest.mock import MagicMock, Mock, patch


@contextmanager
def page_gets(new: Any = None, **kwargs: Any) -> Iterator[MagicMock]:
    """Patch both GETs with one mock: ``new`` (a mock, or a function it calls) or ``MagicMock(**kwargs)``."""
    if new is None:
        mock = MagicMock(**kwargs)
    elif isinstance(new, Mock):
        mock = new
    else:
        mock = MagicMock(side_effect=new)
    with patch("recipeparser.io.readers.url.requests.get", mock), patch("requests.Session.get", mock):
        yield mock
