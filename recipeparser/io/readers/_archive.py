"""_archive.py — the bounds every archive reader shares.

A ZIP deflates up to about 1000:1, so a small upload can claim more memory than the server has. An
archive is bounded before it is read (its directory, its entry count, what its members say they
unpack to) and while it is read (the JSON of one entry, the text kept from all of them). Pictures
have their own bounds (``_pictures.py``).
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any, Union

from recipeparser.core.models import Chunk
from recipeparser.exceptions import ArchiveTooLargeError

MAX_ENTRIES = 50_000
# The archive's list of members, which zipfile parses whole when it opens one.
MAX_DIRECTORY_BYTES = 20_000_000
# What a library may unpack to: its photos barely compress, and Caddy takes 500 MB at most.
MAX_EXPANDED_BYTES = 2_000_000_000
# The text of every recipe one read keeps, in characters.
MAX_KEPT_CHARS = 200_000_000
# The values in one entry's JSON, counted by its brackets and commas. A Cayenne entry with its
# embedding has about 2,000; each costs up to a hundred bytes once parsed. Base64 holds none.
MAX_JSON_VALUES = 1_000_000

# Where zipfile._EndRecData puts the entry count and the directory's size.
_END_ENTRIES, _END_SIZE = 4, 5


def open_zip(path: Union[str, Path]) -> zipfile.ZipFile:
    """The archive, opened once its directory is known to be a sane size.

    The size is read the way ``ZipFile`` itself reads it, so an archive cannot tell the two apart.
    Raises ArchiveTooLargeError, or what ``ZipFile`` raises for a file that is not a ZIP.
    """
    with open(path, "rb") as fh:
        end = zipfile._EndRecData(fh)  # type: ignore[attr-defined]
    if end and (end[_END_SIZE] > MAX_DIRECTORY_BYTES or end[_END_ENTRIES] > MAX_ENTRIES):
        raise ArchiveTooLargeError("holds too many files.")
    zf = zipfile.ZipFile(path, "r")
    if len(zf.filelist) > MAX_ENTRIES:  # the count above is only what the archive claims
        zf.close()
        raise ArchiveTooLargeError("holds too many files.")
    return zf


def check_expanded(zf: zipfile.ZipFile, limit: int = MAX_EXPANDED_BYTES) -> None:
    """Refuse an archive whose members add up to more than ``limit``.

    The sizes are the archive's own claims, which bind: ``ZipExtFile`` never reads a member past its claim.
    """
    if sum(info.file_size for info in zf.filelist) > limit:
        raise ArchiveTooLargeError(f"unpacks to more than {limit // 1_000_000} MB.")


def load_entry(raw: bytes) -> Any:
    """One entry's JSON, parsed; ValueError when it is not JSON, or holds more than MAX_JSON_VALUES."""
    if raw.count(b",") + raw.count(b"[") + raw.count(b"{") > MAX_JSON_VALUES:
        raise ValueError("holds too many values")
    try:
        return json.loads(raw)
    except RecursionError as exc:
        raise ValueError("is nested too deeply") from exc


class KeptText:
    """The text one read has kept so far; past MAX_KEPT_CHARS the archive is refused."""

    def __init__(self) -> None:
        self.chars = 0

    def add(self, chunk: Chunk) -> None:
        self.chars += len(chunk.text) + len(repr(chunk.meta)) + len(repr(chunk.pre_parsed))
        self.chars += 8 * len(chunk.pre_parsed_embedding or ())  # a stored number, as characters
        if self.chars > MAX_KEPT_CHARS:
            raise ArchiveTooLargeError("holds too much text.")
