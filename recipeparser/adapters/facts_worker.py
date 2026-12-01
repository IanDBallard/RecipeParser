"""
recipeparser/adapters/facts_worker.py — fills the measure facts of restored recipes' lines
(Cayenne's measure facts design, *A facts queue*).

The queue is the recipes table: claim_due_facts hands back rows marked facts_due whose derived data is
current, with their lines as stored. The lines that have an amount and no answer yet are asked through
core.stored_facts, and what core.measure_facts keeps of the answers is written into the null fields of
those lines alone. The write is guarded by body_rev, derived_rev, facts_due and the claim's own
facts_claimed_at, so an edit, a regeneration or a newer claim is never overwritten. It touches no body
column, so nothing regenerates or re-embeds. A line still unanswered holds the claim for a day, as a
failure does through facts_failed. run_workers drives run_once exactly as it drives RegenWorker.
"""
from __future__ import annotations

import datetime
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

from recipeparser import usage
from recipeparser.core.measure_facts import due_dicts, fill_dicts
from recipeparser.core.stored_facts import StoredLine, ask_lines
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError

log = logging.getLogger(__name__)

# claim_due_facts treats a claim older than five minutes as abandoned and hands the row to the next
# poll (Cayenne migration measure_facts_queue). The two must agree.
CLAIM_LEASE_SECONDS = 300.0
# How long before the lease runs out this worker stops treating a claim as its own: RegenWorker's margin,
# which covers the write's or the release's own round trip.
CLAIM_MARGIN_SECONDS = 60.0
# What facts_failed adds to now: a day, less the lease, so that the one lease rule frees the claim a day on.
RETRY_HOLD = datetime.timedelta(days=1) - datetime.timedelta(seconds=CLAIM_LEASE_SECONDS)


class FactsWorker:
    # Like RegenWorker, a backlog keeps its pause between polls (see run_workers).
    keeps_loop_busy = False

    def __init__(
        self,
        supabase: Any,
        gemini_client: Any,
        *,
        ask_fn: Callable[..., Dict[int, Dict[str, object]]] = ask_lines,
        batch: int = 5,
        concurrency: int = 1,
        clock: Callable[[], float] = time.monotonic,
        ai_allowed: Callable[[str], bool] = lambda _u: True,
        usage_client: Callable[[], Any] = lambda: None,
    ) -> None:
        self._sb = supabase
        self._client = gemini_client
        self._ask = ask_fn
        self._batch = max(1, batch)
        self._concurrency = max(1, concurrency)
        self._clock = clock
        self._ai_allowed = ai_allowed
        self._usage_client = usage_client

    def run_once(self) -> bool:
        """One poll; whether it wrote a row."""
        # Read before the claim is asked for, so the age measured from it is never less than the claim's.
        claimed = self._clock()
        rows = self._sb.rpc("claim_due_facts", {"p_limit": self._batch}).execute().data or []
        if not rows:
            return False
        log.info("facts: claimed %d recipe(s).", len(rows))
        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            return any(list(pool.map(lambda row: self._process(row, claimed), rows)))

    def _process(self, row: Dict[str, Any], claimed: float) -> bool:
        rid, claimed_at = row.get("id", "?"), row.get("facts_claimed_at")
        owner = str(row.get("user_id") or "")
        if not self._ai_allowed(owner):
            # Paused (AI caps D5): leave the claim to lapse so the queue moves on to
            # other owners' rows; it is re-checked when the lease expires.
            return False
        with usage.attributed(owner, "facts", get_client=self._usage_client):
            try:
                return self._fill(row, claimed)
            except (DailyQuotaExhaustedError, JobCancelledError):
                # Not this row's failure: a used-up quota fails every row the same way, and facts_failed
                # would hold each for a day. Release the claim and end the poll (run_workers logs the
                # raise and sleeps).
                self._release_claim(rid, claimed_at, claimed)
                raise
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: every failure is recorded, never fatal
                # The type and where it was raised, never its message: that can hold a recipe's text.
                log.warning("facts: %s failed: %s\n%s", rid, type(exc).__name__,
                            "".join(traceback.format_tb(exc.__traceback__)))
                self._record_failure(rid, claimed_at)
                return False

    def _fill(self, row: Dict[str, Any], claimed: float) -> bool:
        """Ask for a row's due lines and write the answers; whether the row was still this claim's to write."""
        lines = row["structured_ingredients"]
        if not isinstance(lines, list):
            raise TypeError(f"structured_ingredients must be a list, got {type(lines).__name__}")
        due = due_dicts(lines)
        if not due:  # the recipe changed while it was queued
            return self._write(row, claimed, {"facts_due": False, "facts_claimed_at": None})
        if self._lapsing(row["id"], claimed):
            return False
        asked = [StoredLine(i, line.fallback_string, line.unit, line.amount) for i, line in due.items()]
        answers = self._ask(asked, self._client)
        filled = fill_dicts(lines, answers)
        left = len(due_dicts(filled))
        held = datetime.datetime.now(datetime.timezone.utc) + RETRY_HOLD
        wrote = self._write(
            row,
            claimed,
            {
                "structured_ingredients": filled,
                "facts_due": left > 0,
                "facts_claimed_at": held.isoformat() if left else None,
            },
        )
        if wrote:
            log.info("facts: %s: %d lines asked, %d answered, %d still due.",
                     row["id"], len(asked), len(answers), left)
        return wrote

    def _write(self, row: Dict[str, Any], claimed: float, payload: Dict[str, Any]) -> bool:
        """The guarded update. A row that is no longer this claim's is left alone: whoever moved it has it."""
        rid, body_rev, derived_rev = row["id"], row["body_rev"], row["derived_rev"]
        if self._lapsing(rid, claimed):
            return False
        res = (
            self._sb.table("recipes")
            .update(payload)
            .eq("id", rid)
            .eq("body_rev", body_rev)
            .eq("derived_rev", derived_rev)
            .eq("facts_due", True)
            .eq("facts_claimed_at", row["facts_claimed_at"])
            .execute()
        )
        if not res.data:
            log.info("facts: %s changed during the run (rev %s) — result dropped.", rid, body_rev)
        return bool(res.data)

    def _lapsing(self, rid: str, claimed: float) -> bool:
        """
        Whether the lease may have gone, so the claim is no longer certainly ours. The age is read on this
        process's monotonic clock from before the claim RPC was sent, so database clock skew cannot make it
        look young. Such a row is left as it is: it is claimable again when the lease runs out.
        """
        age = self._clock() - claimed
        if age < CLAIM_LEASE_SECONDS - CLAIM_MARGIN_SECONDS:
            return False
        log.info("facts: %s's claim is %.0f s old — left to its lease.", rid, age)
        return True

    def _release_claim(self, rid: str, claimed_at: Optional[str], claimed: float) -> None:
        """Clear this run's own claim, never a newer one and never raising: a claim left waits out its lease."""
        if self._lapsing(rid, claimed):
            return
        try:
            (
                self._sb.table("recipes")
                .update({"facts_claimed_at": None})
                .eq("id", rid)
                .eq("facts_claimed_at", claimed_at)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the raise that ends the poll must stand  # fail-loud.quota-cancel-ok: a database call raises neither
            log.warning("facts: could not release the claim on %s (%s) — it waits out its lease.",
                        rid, type(exc).__name__)

    def _record_failure(self, rid: str, claimed_at: Optional[str]) -> None:
        """Hold the row for a day, never raising: an escape would abandon the batch's other rows."""
        try:
            self._sb.rpc("facts_failed", {"p_id": rid, "p_claimed_at": claimed_at}).execute()
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: recording is best-effort and logged  # fail-loud.quota-cancel-ok: a database call raises neither
            log.error("facts: could not record the failure for %s (facts_failed: %s) — the row "
                      "keeps its claim until the lease expires.", rid, type(exc).__name__)
