"""The id a row gets from its owner and what it is about, the same wherever it is worked out.

The twin of ``public.derived_id`` (Cayenne ``supabase/migrations/20261016090000_household_membership.sql``)
and of ``deriveId`` (Cayenne ``cayenne-web/src/lib/domain/derivedId.ts``). The three pin the same
vectors: a change to one alone would give one thing two rows.
"""
from __future__ import annotations

import hashlib
import unicodedata
import uuid


def derived_id(owner_id: str, part: str) -> str:
    """SHA-256 of the owner, a newline and *part* in NFC: its first 16 bytes as a version-8 UUID."""
    text = unicodedata.normalize("NFC", f"{owner_id.lower()}\n{part}")
    raw = bytearray(hashlib.sha256(text.encode("utf-8")).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x80
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))
