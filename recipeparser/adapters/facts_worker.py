"""
recipeparser/adapters/facts_worker.py — asks the AI's measure facts of recipes' lines, new and restored
(Cayenne's measure facts design, *A facts queue*).

REFINE asks none, so every writer of a recipe's lines marks it facts_due when one has an amount and no
answer. The queue is the recipes table: claim_due_facts hands back marked rows whose derived data is current,
with their lines as stored and the language and region those are read under. The lines that have an amount
and no answer yet are asked through
core.stored_facts, and what core.measure_facts keeps of the answers is written into the null fields of
those lines alone, with the state its reply gives a weight or volume line that has none.
The write is guarded by body_rev, derived_rev, facts_due and the claim's own
facts_claimed_at, so an edit, a regeneration or a newer claim is never overwritten. It touches no body
column, so nothing regenerates or re-embeds.

A line is left out of a reply that reads when no row repeats its text, so by one with no rows too. A line two
such replies leave out is given up: settled with no AI facts, as a line whose answer names no food is settled
with none, and not asked again. A line a reply that could not be read leaves without an answer holds the claim
for a day, as a failure does through facts_failed. No second measure is added: code settled it before the line
was stored, and an answer says each or total only of a stored one that does not say it.

So the lines the model skips cost a recipe at most two calls for each batch of twenty, once, and a batch whose
call fails or whose reply cannot be read costs at most two calls a day while that lasts. Only the AI pause
stops the calls: the import cap counts recipes, and a restore or a regeneration is under none. run_workers
drives run_once exactly as it drives RegenWorker.
"""
from __future__ import annotations

import datetime
import functools
import logging
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, Optional

from recipeparser import gemini, usage
from recipeparser.core.convention import claimed_convention
from recipeparser.core.measure_facts import due_dicts, fill_dicts
from recipeparser.core.stored_facts import BATCH, StoredLine, ask_lines, batches
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError

log = logging.getLogger(__name__)

# claim_due_facts treats a claim older than five minutes as abandoned and hands the row to the next
# poll (Cayenne migration measure_facts_queue). The two must agree.
CLAIM_LEASE_SECONDS = 300.0
# How long before the lease runs out this worker stops treating a claim as its own: RegenWorker's margin,
# which covers the write's or the release's own round trip.
CLAIM_MARGIN_SECONDS = 60.0
CLAIM_USABLE_SECONDS = CLAIM_LEASE_SECONDS - CLAIM_MARGIN_SECONDS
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
        ask_fn: Callable[..., Dict[int, Dict[str, object]]] = functools.partial(
            ask_lines, read=gemini.read_measures_and_state
        ),
        batch: int = 1,  # no row waits in another's lease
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
        # Rows whose day's hold facts_failed could not write, and when each ends on this clock.
        self._held: Dict[str, float] = {}

    def run_once(self) -> bool:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, False)

    def _run_once_body(self) -> bool:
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
        if self._clock() < self._held.get(rid, 0.0):
            return False
        self._held.pop(rid, None)
        with usage.attributed(owner, "facts", get_client=self._usage_client):
            try:
                return self._fill(row, claimed)
            except (DailyQuotaExhaustedError, JobCancelledError):
                # Not this row's failure: a used-up quota fails every row the same way, and facts_failed
                # would hold each for a day. Release the claim and end the poll (run_workers logs the
                # raise and sleeps).
                self._release_claim(rid, claimed_at)
                raise
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: every failure is recorded, never fatal
                # The type and where it was raised, never its message: that can hold a recipe's text.
                log.warning("facts: %s failed: %s\n%s", rid, type(exc).__name__,
                            "".join(traceback.format_tb(exc.__traceback__)))
                self._record_failure(rid, claimed_at)
                return False

    def _fill(self, row: Dict[str, Any], claimed: float) -> bool:
        """
        Ask for a row's due lines and write the answers; whether anything was written. Only a line whose calls
        failed keeps the row due.

        A batch's answers are written before the next is asked for, under the same claim, so a stop part way
        (the quota, a failure, the lease) loses one batch at most. A batch that may not fit in what is left of
        the lease is not started.
        """
        lines = row["structured_ingredients"]
        if not isinstance(lines, list):
            raise TypeError(f"structured_ingredients must be a list, got {type(lines).__name__}")
        rid, conv = row["id"], claimed_convention(row)
        due = due_dicts(lines)
        if self._age(claimed) >= CLAIM_USABLE_SECONDS:  # nothing asked yet, so nothing is paid for twice
            self._release_claim(rid, row["facts_claimed_at"])
            return False
        if not due:  # the recipe changed while it was queued
            return self._write(row, claimed, {"facts_due": False, "facts_claimed_at": None})
        parts = batches([StoredLine(i, x.fallback_string, x.unit, x.amount) for i, x in due.items()], BATCH)
        filled, answered, given_up, slowest, wrote = lines, 0, 0, 0.0, False
        for n, part in enumerate(parts):
            started = self._age(claimed)
            if n and started + slowest >= CLAIM_USABLE_SECONDS:
                log.info("facts: %s: %d of %d batches asked — the rest may not fit the lease.", rid, n, len(parts))
                break
            answers = self._ask(part, self._client)
            slowest = max(slowest, self._age(claimed) - started)
            empty = sum(not answer for answer in answers.values())
            answered, given_up = answered + len(answers) - empty, given_up + empty
            filled = fill_dicts(filled, answers, conv)
            if answers and n + 1 < len(parts):
                if not self._write(row, claimed, {"structured_ingredients": filled}):
                    return wrote
                wrote = True
        left = len(due_dicts(filled))
        # This machine's clock, where facts_failed uses the database's: a skew between them moves the hold.
        held = datetime.datetime.now(datetime.timezone.utc) + RETRY_HOLD
        done = self._write(
            row,
            claimed,
            {
                "structured_ingredients": filled,
                "facts_due": left > 0,
                "facts_claimed_at": held.isoformat() if left else None,
            },
        )
        if done:
            log.info("facts: %s: %d lines due, %d answered, %d given up, %d still due.",
                     rid, len(due), answered, given_up, left)
        return done or wrote

    def _write(self, row: Dict[str, Any], claimed: float, payload: Dict[str, Any]) -> bool:
        """
        The guarded update. A claim past the margin writes nothing: its row is held for a day, as a failure is,
        or its calls would be paid for again at every lease's end. A row that is no longer this claim's is left
        alone: whoever moved it has it.
        """
        rid, age = row["id"], self._age(claimed)
        if age >= CLAIM_USABLE_SECONDS:
            log.warning("facts: %s took %.0f s, too long for its lease — held for a day.", rid, age)
            self._record_failure(rid, row["facts_claimed_at"])
            return False
        res = (
            self._sb.table("recipes")
            .update(payload)
            .eq("id", rid)
            .eq("body_rev", row["body_rev"])
            .eq("derived_rev", row["derived_rev"])
            .eq("facts_due", True)
            .eq("facts_claimed_at", row["facts_claimed_at"])
            .execute()
        )
        if not res.data:
            log.info("facts: %s changed during the run (rev %s) — result dropped.", rid, row["body_rev"])
        return bool(res.data)

    def _age(self, claimed: float) -> float:
        """The claim's age on this process's monotonic clock, from before the claim RPC was sent: database
        clock skew cannot make it look young."""
        return self._clock() - claimed

    def _release_claim(self, rid: str, claimed_at: Optional[str]) -> None:
        """Clear this run's own claim, never a newer one and never raising: a claim left waits out its lease."""
        try:
            (
                self._sb.table("recipes")
                .update({"facts_claimed_at": None})
                .eq("id", rid)
                .eq("facts_claimed_at", claimed_at)
                .execute()
            )
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: a release is best-effort and logged  # fail-loud.quota-cancel-ok: a database call raises neither
            log.warning("facts: could not release the claim on %s (%s) — it waits out its lease.",
                        rid, type(exc).__name__)

    def _record_failure(self, rid: str, claimed_at: Optional[str]) -> None:
        """Hold the row for a day, never raising: an escape would abandon the batch's other rows."""
        try:
            self._sb.rpc("facts_failed", {"p_id": rid, "p_claimed_at": claimed_at}).execute()
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: recording is best-effort and logged  # fail-loud.quota-cancel-ok: a database call raises neither
            log.error("facts: could not record the failure for %s (facts_failed: %s) — the row "
                      "is held for a day by this process alone.", rid, type(exc).__name__)
            self._held[rid] = self._clock() + CLAIM_LEASE_SECONDS + RETRY_HOLD.total_seconds()
