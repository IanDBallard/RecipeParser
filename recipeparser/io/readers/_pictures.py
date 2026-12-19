"""_pictures.py — the picture bounds every library reader shares.

A picture is a nicety, so it is bounded twice: each picture (``MAX_PICTURE_BYTES``), and all
the pictures one read keeps (``MAX_KEPT_PICTURE_BYTES``; a hostile archive deflates ~1000:1,
so a small file can otherwise claim gigabytes). A recipe is never dropped for its picture.
"""
from __future__ import annotations

import base64
import binascii
import logging
from typing import Optional, Tuple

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


def decode_picture(images: object, label: str, budget: PictureBudget, reader: str) -> Tuple[Optional[bytes], str]:
    """The first image of a list of base64 strings, decoded; one too big, over budget or undecodable
    is dropped, never the recipe. Returns ``(None, "image/jpeg")`` on every failure."""
    if not isinstance(images, list) or not images or not isinstance(images[0], str):
        return None, "image/jpeg"
    encoded = "".join(images[0].split())
    if len(encoded) * 3 // 4 > MAX_PICTURE_BYTES + 3:  # judged before decoding, so it is never decoded
        log.warning("%s: picture of %r is over %d bytes — continuing without it.", reader, label, MAX_PICTURE_BYTES)
        return None, "image/jpeg"
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        log.warning("%s: could not decode the picture of %r — continuing without it.", reader, label)
        return None, "image/jpeg"
    if not data:
        return None, "image/jpeg"
    if len(data) > MAX_PICTURE_BYTES:
        log.warning("%s: picture of %r is over %d bytes — continuing without it.", reader, label, MAX_PICTURE_BYTES)
        return None, "image/jpeg"
    if not budget.admit(len(data), label):
        return None, "image/jpeg"
    return data, picture_type(data)
