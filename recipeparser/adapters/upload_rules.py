"""
recipeparser/adapters/upload_rules.py — refusal rules an import upload and a recipe picture share.

The sentences are shown verbatim by Cayenne, which holds the same ones; the two must agree.
"""
from __future__ import annotations

HEIC_EXTENSIONS = (".heic", ".heif")
HEIC_CONTENT_TYPES = ("image/heic", "image/heif")
HEIC_SENTENCE = "Cayenne can't read HEIC photos yet. Share it as a JPEG instead."


def too_large_sentence(size: int, ceiling: int) -> str:
    """The 413 detail: the client shows it verbatim, like the 422 sentences.

    ``ceiling`` is the limit that refused it: ``MAX_UPLOAD_BYTES`` for an import,
    ``MAX_PICTURE_BYTES`` for a picture.
    """
    # Always MB with one decimal; Cayenne's formatBytes agrees at or above 1 MB —
    # the two must stay in step if the ceiling ever drops below that.
    return (
        f"This file is {size / 1_000_000:.1f} MB. "
        f"Cayenne takes files up to {ceiling // 1_000_000} MB."
    )
