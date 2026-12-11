"""_pictures.py — the picture bounds every library reader shares.

A picture is a nicety, so it is bounded twice: each picture (``MAX_PICTURE_BYTES``), and all
the pictures one read keeps (``MAX_KEPT_PICTURE_BYTES``; a hostile archive deflates ~1000:1,
so a small file can otherwise claim gigabytes). A recipe is never dropped for its picture.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

MAX_PICTURE_BYTES = 15_000_000
MAX_KEPT_PICTURE_BYTES = 512_000_000


def picture_type(data: bytes) -> str:
    """The content type from the magic bytes: PNG, WebP, else JPEG."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


class PictureBudget:
    """What one read may still keep in pictures; once spent, every later picture is dropped.

    ``limit`` defaults to ``MAX_KEPT_PICTURE_BYTES`` as it stands when the budget is made.
    """

    def __init__(self, reader: str, limit: Optional[int] = None) -> None:
        self.reader = reader
        self.limit = MAX_KEPT_PICTURE_BYTES if limit is None else limit
        self.kept = 0
        self.spent = False

    def admit(self, size: int, label: str) -> bool:
        if self.spent or self.kept + size > self.limit:
            if not self.spent:
                log.warning(
                    "%s: pictures kept reached %d bytes at %r — later recipes import without pictures.",
                    self.reader, self.limit, label,
                )
            self.spent = True
            return False
        self.kept += size
        return True
