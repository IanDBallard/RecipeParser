"""
recipeparser/core/picture_loss.py — why a recipe was written without its picture (Cayenne F-1081).

Every picture lost on the way in gets one of these codes, and the job sink writes the list to the
job row's ``pictures_lost`` column. The codes are the column's check constraint's, so a new one is
a migration in Cayenne first. No imports from ``io`` or ``adapters``.
"""
from __future__ import annotations

from typing import Literal, NamedTuple, Optional

PictureLossCode = Literal[
    "refused",
    "not_found",
    "timed_out",
    "too_large",
    "not_a_picture",
    "not_food",
    "not_stored",
    "not_copied",
    "other",
]


class LostPicture(NamedTuple):
    """One recipe's lost picture: its label (None for a single-recipe import), its code, and the reason's words."""

    label: Optional[str]
    code: PictureLossCode
    reason: str


_REFUSED_STATUSES = frozenset({401, 402, 403, 429, 451})
_NOT_FOUND_STATUSES = frozenset({404, 410})


def code_for_status(status: int) -> PictureLossCode:
    """The code for a picture host's error status: it refused us, it has no such picture, or something else."""
    if status in _REFUSED_STATUSES:
        return "refused"
    if status in _NOT_FOUND_STATUSES:
        return "not_found"
    return "other"
