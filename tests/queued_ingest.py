"""Run a submitted ingest the way the dispatcher does once it has claimed the row.

A submit only inserts a pending row. ``QueuedIngests.create`` stands in for ``JobRecords.create``
and keeps each row; ``run`` hands the row to ``IngestJobs.run_claimed``, the production code
``IngestJobs.serve`` calls after a successful claim. No database is involved.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Optional

import recipeparser.adapters.api as api


class QueuedIngests:
    """The ingest rows the submit endpoints inserted, by job id."""

    def __init__(self) -> None:
        self.rows: Dict[str, Dict[str, Any]] = {}

    def create(
        self, job_id: str, user_id: str, source_hint: Optional[str] = None, *, params: Optional[dict] = None,
    ) -> None:
        self.rows[job_id] = {
            "id": job_id, "user_id": user_id, "kind": "ingest", "status": "pending",
            "source_hint": source_hint, "params": dict(params or {}),
        }

    def run(self, job_id: str, tc: Any = None) -> None:
        """Run the row to its end: on the test client's event loop when it is open, else on a new one."""
        row = self.rows[job_id]
        portal = getattr(tc, "portal", None)
        if portal is not None:
            portal.call(api._ingest.run_claimed, row)
        else:
            asyncio.run(api._ingest.run_claimed(row))
