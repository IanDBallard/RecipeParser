"""
recipeparser/adapters/delivery_worker.py — translates the recipes that wait for their cook's language
(Cayenne's foreign-language recipes design, D3).

The queue is recipe_originals: a row whose delivery is pending holds a recipe's text as it was found or
received. claim_deliveries leases such rows; each is translated by one Gemini call, its numbers are
checked, and deliver_recipe lands it. The database owns the rest: which rows wait, the states, the
three tries, and the slot, which it spends only on a translation that lands. Every function takes the
claim's own claimed_at, exactly as the claim returned it, and changes nothing once the lease is another's.

A try is counted when it was, or may have been, paid for: a failed call, a refused translation or an
error on landing it. Without that the same call would be paid for again at every lease. A used-up quota,
a cancel and a paused AI count none. Nor does a service that still would not answer when the back-off
gave up (a 5xx, a rate limit), or a few minutes' outage would stop every waiting delivery: the lease is
left to lapse, and the next one tries again. Nor does a database that cannot be reached: that error
propagates, run_workers logs it, and the lease brings the row back. Nor does a translation, though paid
for, whose master awaits regeneration by the time it lands: the cook corrected the region, so the original
was read under the wrong one. deliver_recipe drops the text and clears the lease, and the row is
translated anew once it is regenerated.

An amount in an old measure of one agreed size ("1 pond", "3 ons") is written in grams before the call and the check
(core/fixed_measures.py).

An original the numbers check cannot read, or holds a phrase it doubts, stops its delivery as not
translatable before any call: the check would refuse every translation of it.

Once every row of a poll is settled, the recipes deliver_recipe answered "done" for are handed to ``landed``, one
cook after another, so that questions can be asked about the new text. A failure there is logged and changes nothing
about a delivery or the poll.

No log line here holds a recipe's text. The database's errors, and pydantic's, can quote it, so an error
is logged as its type, its SQLSTATE and where it was raised.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import httpx
from postgrest.exceptions import APIError

from recipeparser import usage
from recipeparser.adapters.ai_gate import Allowance
from recipeparser.adapters.error_log import error_name, error_name_and_frames
from recipeparser.config import HTTP_TIMEOUT_SECS, REFERENCES_AFTER_DELIVERY_SECS
from recipeparser.core.convention import Convention
from recipeparser.core.db_text import storable_text
from recipeparser.core.fixed_measures import restate_fixed_measures
from recipeparser.core.numbers_check import numbers_refused, read_side, translatable
from recipeparser.core.translation import translate_recipe
from recipeparser.exceptions import (
    DailyQuotaExhaustedError,
    JobCancelledError,
    ModelCallError,
    ModelUnavailableError,
    TranslationShapeError,
)

log = logging.getLogger(__name__)

# claim_deliveries treats a claim older than five minutes as abandoned and hands the row to the next
# poll (Cayenne migration recipe_originals). The two must agree.
CLAIM_LEASE_SECONDS = 300.0
# How long before the lease runs out this worker stops treating a claim as its own: FactsWorker's margin,
# which covers the answer's own round trip.
CLAIM_MARGIN_SECONDS = 60.0
CLAIM_USABLE_SECONDS = CLAIM_LEASE_SECONDS - CLAIM_MARGIN_SECONDS
# The oldest a claim may be when its translation starts: the call may take the whole of the Gemini client's
# timeout, and its answer must still be recorded within the lease, or another poll would pay for it again.
LAST_START_SECONDS = CLAIM_USABLE_SECONDS - HTTP_TIMEOUT_SECS


class DeliveryWorker:
    # Like RegenWorker, a backlog keeps its pause between polls (see run_workers).
    keeps_loop_busy = False

    def __init__(
        self,
        supabase: Any,
        gemini_client: Any,
        *,
        translate: Callable[..., Dict[str, Any]] = translate_recipe,
        batch: int = 5,
        concurrency: int = 2,
        clock: Callable[[], float] = time.monotonic,
        ai_allowed: Callable[[str], bool] = lambda _u: True,
        allowance: Callable[[str], Optional[Allowance]] = lambda _u: Allowance(0, True, None),
        usage_client: Callable[[], Any] = lambda: None,
        landed: Optional[Callable[[str, Sequence[str], float], None]] = None,
        landed_seconds: float = REFERENCES_AFTER_DELIVERY_SECS,
    ) -> None:
        """``landed`` is called with a cook, the recipes a poll delivered to them and the seconds left for it, of the
        ``landed_seconds`` a poll's cooks share."""
        self._sb = supabase
        self._client = gemini_client
        self._translate = translate
        self._batch = max(1, batch)
        self._concurrency = max(1, concurrency)
        self._clock = clock
        self._ai_allowed = ai_allowed
        self._allowance = allowance
        self._usage_client = usage_client
        self._landed = landed
        self._landed_seconds = landed_seconds

    def run_once(self) -> int:
        from recipeparser.adapters.heavy_slot import run_holding_slot
        return run_holding_slot(self._run_once_body, 0)

    def _run_once_body(self) -> int:
        """One poll; how many rows it claimed."""
        # Read before the claim is asked for, so the age measured from it is never less than the claim's.
        claimed = self._clock()
        rows = self._sb.rpc("claim_deliveries", {"p_limit": self._batch}).execute().data or []
        if not rows:
            return 0
        log.info("delivery: claimed %d recipe(s).", len(rows))
        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            # Not pool.map: once one row raises, it cancels the rows no thread has started, and they would sit
            # out their leases. Leaving the block waits for every row.
            tries = [pool.submit(self._process, row, claimed) for row in rows]
        errors = {row["id"]: exc for row, t in zip(rows, tries) if (exc := t.exception()) is not None}
        for rid, exc in errors.items():
            if isinstance(exc, (DailyQuotaExhaustedError, JobCancelledError)):
                # No fault, and a used-up quota says it at every poll until it resets.
                log.info("delivery: %s ended the poll: %s.", rid, error_name(exc))
            else:
                log.error("delivery: %s ended the poll: %s", rid, error_name_and_frames(exc))
        self._hand_on([row for row, t in zip(rows, tries) if t.exception() is None and t.result() == "done"])
        for exc in errors.values():
            raise exc  # the first; run_workers counts the poll as failed
        return len(rows)

    def _hand_on(self, delivered: Sequence[Dict[str, Any]]) -> None:
        """Call ``landed`` for each cook of the *delivered* rows, in the order of the claim, while seconds are left."""
        if self._landed is None or not delivered:
            return
        by_cook: Dict[str, List[str]] = {}
        for row in delivered:
            by_cook.setdefault(row["user_id"], []).append(row["id"])
        started = self._clock()
        for owner, rids in by_cook.items():
            left = self._landed_seconds - (self._clock() - started)
            if left <= 0:
                log.info("delivery: no time left to ask about %s, delivered to %s.", ", ".join(rids), owner)
                continue
            try:
                self._landed(owner, rids, left)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the deliveries are settled and stay as they are, logged  # fail-loud.quota-cancel-ok: the questions raise neither (Decisions client, no Gemini call or job)
                log.error("delivery: asking about the recipes delivered to %s failed: %s", owner,
                          error_name_and_frames(exc))

    # ── one recipe ───────────────────────────────────────────────────────

    def _process(self, row: Dict[str, Any], claimed: float) -> Optional[str]:
        """The steps that cost nothing, then the paid try; deliver_recipe's answer, or None where it gave none.
        A database error in the first is an outage: it propagates."""
        rid, claimed_at, owner = row["id"], row["claimed_at"], row["user_id"]
        if not row["master_unchanged"]:
            return self._deliver(rid, claimed_at, None)
        if not translatable(row["original_language"]):
            self._fail(rid, claimed_at, "not_translatable")
            return None
        # A pond is 500 g and a pound 454: such an amount is translated, and checked, in grams. The stored original
        # is not touched.
        original = restate_fixed_measures(row["original"], row["original_language"], row["region"])
        row = {**row, "original": original}
        try:
            # What the numbers check cannot read or doubts in the original now, it refuses after every paid call.
            doubted = read_side(row["original"], Convention(row["original_language"], row["region"]))
        except (ValueError, TypeError) as exc:
            log.warning("delivery: %s: the numbers check cannot read the original: %s", rid, error_name(exc))
            self._fail(rid, claimed_at, "not_translatable")
            return None
        if doubted:
            log.info("delivery: %s: the numbers check doubts the original's %s.", rid, ", ".join(doubted))
            self._fail(rid, claimed_at, "not_translatable")
            return None
        if not row["delivery_free"]:
            allowance = self._allowance(owner)
            if allowance is None or allowance.left == 0:
                self._fail(rid, claimed_at, "no_allowance")
                return None
        if not self._ai_allowed(owner):
            # Paused (AI caps D5): the cook is told it waits, and the lease is left to lapse, so the row
            # is not claimed again at every poll.
            self._release(rid, claimed_at, clear_lease=False)
            return None
        age = self._clock() - claimed
        if age > LAST_START_SECONDS:  # nothing is paid for yet, so nothing is paid for twice
            log.info("delivery: %s's claim is %.0f s old — left to its lease.", rid, age)
            return None

        # What the try is recorded as, unless it settles itself. An error nobody named, a bug, leaves it
        # "failed": the try is counted, so that the call is not paid for at every lease, and it propagates.
        reason: Optional[str] = "failed"
        answer: Optional[str] = None
        try:
            answer, reason = self._try(row)
        except ModelUnavailableError as exc:
            # No try is counted (see the module's docstring), and the lease is left to lapse.
            reason = None
            log.info("delivery: %s: the AI service did not answer: %s.", rid, error_name(exc))
            self._release(rid, claimed_at, clear_lease=False)
        except (DailyQuotaExhaustedError, JobCancelledError):
            # Not this row's failure: a used-up quota fails every row the same way. The poll ends.
            reason = None
            self._release(rid, claimed_at, clear_lease=True)
            raise
        finally:
            if reason is not None:
                self._fail(rid, claimed_at, reason)
        return answer

    def _try(self, row: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
        """Translate, check and land one recipe: deliver_recipe's answer and None, which settles it, or None and the
        reason to count the try as failed."""
        rid, original = row["id"], row["original"]
        source, target = row["original_language"], row["target_language"]
        try:
            with usage.attributed(row["user_id"], "translate", get_client=self._usage_client):
                translation = self._translate(original, source, target, self._client)
        except ModelUnavailableError:
            raise  # _process releases the claim
        except (ModelCallError, TranslationShapeError) as exc:
            return None, self._failure(rid, "the translation", exc)
        # Before the check, so that the text checked is the text stored.
        translation = storable_text(translation)
        try:
            # The translation is written in its language's usual convention, so it has no region.
            refused = numbers_refused(
                original, translation, Convention(source, row["region"]), Convention(target, None)
            )
        except (ValueError, TypeError) as exc:
            return None, self._failure(rid, "the numbers check", exc)
        if refused:
            log.info("delivery: %s: the numbers differ in %s.", rid, ", ".join(refused))
            return None, "numbers_changed"
        try:
            return self._deliver(rid, row["claimed_at"], translation), None
        except (APIError, httpx.HTTPError) as exc:
            # It may have landed and lost only its reply: delivery_failed then answers lost.
            return None, self._failure(rid, "deliver_recipe", exc)

    @staticmethod
    def _failure(rid: str, what: str, exc: Exception) -> str:
        log.warning("delivery: %s: %s failed: %s", rid, what, error_name_and_frames(exc))
        return "failed"

    # ── the database's functions ─────────────────────────────────────────

    def _deliver(self, rid: str, claimed_at: str, text: Optional[Dict[str, Any]]) -> str:
        """
        Land ``text``, or report a changed master with None; the function's answer, ``done`` where the text landed.
        Every answer ends the row. ``lost`` covers a recipe deleted meanwhile and a lease that is another's by now.
        It also covers two rows that stay pending, their lease cleared, with no try counted and no slot spent: a
        text for a master that now awaits regeneration, and a None for an edit the cook has undone since the claim.
        """
        answer: str = self._sb.rpc(
            "deliver_recipe", {"p_id": rid, "p_claimed_at": claimed_at, "p_text": text}
        ).execute().data
        log.info("delivery: %s: deliver_recipe answered %s.", rid, answer)
        return answer

    def _fail(self, rid: str, claimed_at: str, reason: str) -> None:
        answer = self._sb.rpc(
            "delivery_failed", {"p_id": rid, "p_claimed_at": claimed_at, "p_error": reason}
        ).execute().data
        log.info("delivery: %s: %s, and the delivery is %s.", rid, reason, answer)

    def _release(self, rid: str, claimed_at: str, *, clear_lease: bool) -> None:
        self._sb.rpc(
            "delivery_release", {"p_id": rid, "p_claimed_at": claimed_at, "p_clear_lease": clear_lease}
        ).execute()
        log.info("delivery: %s waits for the AI service.", rid)
