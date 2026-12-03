"""Compare-and-swap the oldest pending ingestion_jobs row of one kind.

Stale running rows stay in the worker that already knows how to reclaim them.
Ingest does not reclaim a running row: it has no cursor.
"""
from __future__ import annotations

from typing import Any, Optional

from recipeparser.core.clock import utc_timestamp


def claim_pending(
    sb: Any, kind: str, extra: Optional[dict[str, Any]] = None
) -> Optional[dict[str, Any]]:
    jobs = (
        sb.table("ingestion_jobs").select("*")
        .eq("kind", kind).eq("status", "pending")
        .order("created_at").limit(1).execute().data or []
    )
    if not jobs:
        return None
    job = jobs[0]
    fields = {"status": "running", "updated_at": utc_timestamp()}
    if extra:
        fields.update(extra)
    claimed = (
        sb.table("ingestion_jobs").update(fields)
        .eq("id", job["id"]).eq("status", "pending")
        .execute().data
    )
    return job if claimed else None
