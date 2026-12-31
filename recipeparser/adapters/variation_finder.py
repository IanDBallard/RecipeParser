"""
recipeparser/adapters/variation_finder.py — after an import, suggests which of its recipes are variations.

A variation gives only what changes from another recipe of the same cook and source (core/variations.py
says what is asked). ``IngestJobs`` runs the finder once the import's row is finished, while it still holds
``heavy_slot``: nothing here can change the import's result, but the next import waits, so the run ends at
``VARIATIONS_TIME_SECS``.

It writes one kind of row, a ``recipe_variations`` row in state ``suggested``, and only where the recipe has
none: a suggestion never replaces an answer. A failure is logged and not tried again. A recipe the run did
not reach has no row, and the operator's pass over the library asks about it.

Logs hold ids, counts and error names, never a message: that can hold a recipe's text.
"""
from __future__ import annotations

import contextvars
import logging
import queue
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Union

import httpx
from postgrest.exceptions import APIError

from recipeparser import decisions, usage
from recipeparser.adapters import error_log
from recipeparser.config import VARIATIONS_TIME_SECS, VARIATIONS_TIMEOUT_SECS, VARIATIONS_WORKERS
from recipeparser.core.derived_id import derived_id
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE, candidates, has_ingredients, judge, pick

log = logging.getLogger(__name__)

#: The names of the finder's threads start with this.
WORKER_NAME = "variations"

#: What ``judge`` and ``pick`` raise when the service refuses, answers what cannot be read, or does not answer.
_MODEL_ERRORS = (RuntimeError, ValueError, httpx.HTTPError)
#: The database refusing or failing, and no answer from it at all.
_DATABASE_ERRORS = (APIError, httpx.HTTPError)

#: Ids named in one read: they travel in the request's address, which has a limit.
_IDS_PER_READ = 100
#: Rows asked for in one page. The server may return fewer: it has a limit of its own and says nothing.
_PAGE = 500

_IMPORTED_COLUMNS = (
    "id,title,ingredient_lines,direction_steps,notes,created_at,source_key,copied_from_recipe_id"
)
_SAME_SOURCE_COLUMNS = "id,title,ingredient_lines,created_at"

_Row = Mapping[str, Any]


def insert_suggestion(sb: Any, user_id: str, recipe_id: str, original_id: str) -> bool:
    """Suggest that *recipe_id* is a variation of *original_id*; whether a row was added.

    False where the recipe already has a row, whatever its state: that row is left as it is. Raises the
    database's own error, as for a recipe deleted meanwhile.
    """
    row = {
        "id": derived_id(user_id, recipe_id),
        "user_id": user_id,
        "recipe_id": recipe_id,
        "original_id": original_id,
        "state": "suggested",
    }
    added = (
        sb.table("recipe_variations")
        .upsert([row], on_conflict="user_id,recipe_id", ignore_duplicates=True)
        .execute()
        .data
    )
    return bool(added)


class _Settled(NamedTuple):
    """What a thread found out about some recipes of its ten. A recipe is settled once, or not reached."""

    recipes: int
    variations: int = 0
    failed: int = 0
    #: ``(recipe id, original id)``, where an original was found.
    pair: Optional[tuple[str, str]] = None


#: What the threads hand to the calling one: findings, and each ten's future once it has ended.
_Answers = queue.SimpleQueue[Union[_Settled, "Future[None]"]]


def is_usable(row: _Row, *columns: str) -> bool:
    """Whether ``candidates`` can read the row: the body columns hold lists (a double-encoded one arrives as a
    string), and it says when it was imported (the column has a default, but may be null)."""
    return row["created_at"] is not None and all(isinstance(row.get(column), list) for column in columns)


def to_ask(row: _Row) -> bool:
    """Whether a recipe is asked about: it has a source and ingredients, and was not received from another cook."""
    return (
        bool(row["source_key"])
        and row["copied_from_recipe_id"] is None
        and is_usable(row, "ingredient_lines", "direction_steps")
        and has_ingredients(row)
    )


class _SameSource:
    """One cook's recipes by source, each source read once, by whichever thread needs it first.

    A thread waits only for the source it needs, and each read has a client of its own. A source that could not
    be read is not tried again: the threads that waited for it would each wait for the database in turn.
    """

    def __init__(self, service_client: Callable[[], Any], user_id: str, left: Callable[[], float]) -> None:
        self._service_client = service_client
        self._user_id = user_id
        self._left = left
        self._lock = threading.Lock()  # guards _locks, and is never held during a read
        self._locks: Dict[str, threading.Lock] = {}
        self._rows: Dict[str, List[_Row]] = {}
        self._failed: Dict[str, Exception] = {}

    def of(self, source_key: str) -> Optional[List[_Row]]:
        """Every recipe of the source that can be offered, or None once the time is up. Raises the database's own
        error, and the same one again for whoever asks after that."""
        with self._lock:
            lock = self._locks.setdefault(source_key, threading.Lock())
        with lock:
            if self._left() <= 0:  # it may have run out while this thread waited
                return None
            if source_key in self._failed:
                raise self._failed[source_key]
            if source_key not in self._rows:
                try:
                    rows = self._read(source_key)
                except _DATABASE_ERRORS as exc:
                    self._failed[source_key] = exc
                    raise
                if rows is None:
                    return None
                self._rows[source_key] = [r for r in rows if is_usable(r, "ingredient_lines")]
            return self._rows[source_key]

    def _read(self, source_key: str) -> Optional[List[_Row]]:
        """The source's rows, a page at a time, or None where the time ran out before the last page."""
        sb = self._service_client()
        rows: List[_Row] = []
        while self._left() > 0:
            page = (
                sb.table("recipes").select(_SAME_SOURCE_COLUMNS)
                .eq("user_id", self._user_id).eq("source_key", source_key)
                .order("id").range(len(rows), len(rows) + _PAGE - 1)
                .execute().data or []
            )
            # Only an empty page is surely the last: one shorter than _PAGE may be the server's own limit.
            if not page:
                return rows
            rows.extend(page)
        return None


class VariationFinder:
    """Asks about the recipes an import wrote and inserts the suggestions."""

    def __init__(
        self,
        *,
        service_client: Callable[[], Any],
        decisions_client: Callable[[], Optional[Any]],
        ai_allowed: Callable[[str], bool],
        clock: Callable[[], float] = time.monotonic,
        seconds: float = VARIATIONS_TIME_SECS,
    ) -> None:
        """``service_client`` returns a service-role client or None; ``decisions_client`` returns the client
        the questions go to, or None to ask nothing; ``ai_allowed`` says whether AI may work for a user;
        ``seconds`` bounds one ``run`` by ``clock``."""
        self._service_client = service_client
        self._decisions_client = decisions_client
        self._ai_allowed = ai_allowed
        self._clock = clock
        self._seconds = seconds

    def run(self, user_id: str, job_id: str, recipe_ids: Sequence[str]) -> None:
        """Ask about *recipe_ids*, the recipes the job wrote, and suggest an original for each variation.

        Returns once all are asked about or the time is up, whichever is first. A request still under way
        then is left to end by itself: its answer is dropped, its usage is still recorded. The time does not
        cut short a database call of this thread, and none but the usage's is begun after it.

        The model's and the database's errors are logged and cost only what they were about; any other is
        a fault here and is raised.
        """
        if not recipe_ids:
            return
        started = self._clock()

        def left() -> float:
            return self._seconds - (self._clock() - started)

        sb, model = self._service_client(), self._decisions_client()
        if sb is None or model is None:
            missing = "database" if sb is None else "model"
            log.warning("Job %s: variations: no %s client, nothing asked.", job_id, missing)
            return
        if not self._ai_allowed(user_id):
            log.info("Job %s: variations: AI is not allowed for the account, nothing asked.", job_id)
            return

        tally: Counter[str] = Counter()
        recipes = [row for row in self._imported(sb, user_id, job_id, recipe_ids, left, tally) if to_ask(row)]
        with usage.attributed(user_id, "variation", job_id, get_client=self._service_client):
            self._ask_and_write(sb, model, user_id, job_id, recipes, left, tally)
        log.info(
            "Job %s: variations: %d to ask, %d judged variations, %d suggested, %d not reached, %d failed, %.0f s.",
            job_id, len(recipes), tally["variations"], tally["suggested"], tally["not reached"], tally["failed"],
            self._clock() - started,
        )

    def _imported(
        self, sb: Any, user_id: str, job_id: str, recipe_ids: Sequence[str], left: Callable[[], float],
        tally: Counter[str],
    ) -> List[_Row]:
        """The job's recipes as they are stored, the cook's own only. A read that fails costs its ids."""
        rows: List[_Row] = []
        for start in range(0, len(recipe_ids), _IDS_PER_READ):
            ids = list(recipe_ids[start:start + _IDS_PER_READ])
            if left() <= 0:
                tally["not reached"] += len(recipe_ids) - start
                break
            try:
                rows += (
                    sb.table("recipes").select(_IMPORTED_COLUMNS).eq("user_id", user_id).in_("id", ids)
                    .execute().data or []
                )
            except _DATABASE_ERRORS as exc:
                tally["failed"] += len(ids)
                log.warning("Job %s: variations: %d recipe(s) could not be read: %s", job_id, len(ids),
                            error_log.error_name(exc))
        return rows

    def _ask_and_write(
        self, sb: Any, model: Any, user_id: str, job_id: str, recipes: Sequence[_Row], left: Callable[[], float],
        tally: Counter[str],
    ) -> None:
        """Ask about ten recipes at a time, several tens at once, and write each suggestion as it is found.

        Only this thread writes, so nothing is written once it has stopped waiting.
        """
        answers: _Answers = queue.SimpleQueue()
        ended = threading.Event()

        def left_to_threads() -> float:
            # The wait below can end a few milliseconds early: a thread must not take those for time left.
            return 0.0 if ended.is_set() else left()

        same_source = _SameSource(self._service_client, user_id, left_to_threads)
        batches = [recipes[i:i + VARIATIONS_BATCH_SIZE] for i in range(0, len(recipes), VARIATIONS_BATCH_SIZE)]
        under_way, settled = len(batches), 0
        # Not a ``with`` block: leaving one waits for every thread.
        pool = ThreadPoolExecutor(max_workers=VARIATIONS_WORKERS, thread_name_prefix=WORKER_NAME)
        try:
            for batch in batches:
                # A pool does not hand its threads the caller's context, and usage is recorded by it.
                pool.submit(
                    contextvars.copy_context().run,
                    self._ask_ten, model, job_id, batch, same_source, left_to_threads, answers, ended,
                ).add_done_callback(answers.put)
            while under_way:
                answer = answers.get(timeout=max(left(), 0))
                if isinstance(answer, Future):
                    answer.result()  # raises what the thread did not foresee
                    under_way -= 1
                    continue
                settled += answer.recipes
                tally["variations"] += answer.variations
                tally["failed"] += answer.failed
                if answer.pair is not None:
                    self._write(sb, user_id, job_id, *answer.pair, left, tally)
        except queue.Empty:
            log.info("Job %s: variations: the time is up, %d ten(s) not finished.", job_id, under_way)
        finally:
            # Before the usage is written: a thread that records after that sees it, and writes its own.
            ended.set()
            pool.shutdown(wait=False, cancel_futures=True)
        tally["not reached"] += len(recipes) - settled

    def _write(
        self, sb: Any, user_id: str, job_id: str, recipe_id: str, original_id: str, left: Callable[[], float],
        tally: Counter[str],
    ) -> None:
        """Insert one suggestion. One row at a time: an original deleted meanwhile would refuse a whole batch."""
        if left() <= 0:
            tally["not reached"] += 1
            return
        try:
            tally["suggested"] += insert_suggestion(sb, user_id, recipe_id, original_id)
        except _DATABASE_ERRORS as exc:
            tally["failed"] += 1
            log.warning("Job %s: variations: the suggestion for recipe %s was not written: %s", job_id, recipe_id,
                        error_log.error_name(exc))

    def _ask_ten(
        self, model: Any, job_id: str, batch: Sequence[_Row], same_source: _SameSource, left: Callable[[], float],
        answers: _Answers, ended: threading.Event,
    ) -> None:
        """Ask about one ten, in a thread, and record its usage even where the run has ended meanwhile."""
        try:
            self._judge_and_pick(model, job_id, batch, same_source, left, answers)
        finally:
            context = usage.ai_context.get()
            if ended.is_set() and context is not None:
                usage.flush(context, self._service_client)

    def _judge_and_pick(
        self, model: Any, job_id: str, batch: Sequence[_Row], same_source: _SameSource, left: Callable[[], float],
        answers: _Answers,
    ) -> None:
        """Judge up to ten recipes in one request, then ask of which recipe each variation is one.

        Puts what it finds out in *answers* as it goes, and nothing for a recipe the time did not reach. Each
        request is tried once; one that fails costs the recipes it was about.
        """
        seconds = min(VARIATIONS_TIMEOUT_SECS, left())
        if seconds <= 0:
            return
        try:
            judged = judge(model, batch, timeout=seconds)
        except _MODEL_ERRORS as exc:
            log.warning("Job %s: variations: %d recipe(s) could not be judged: %s", job_id, len(batch),
                        decisions.error_name(exc))
            answers.put(_Settled(len(batch), failed=len(batch)))
            return
        variations = [recipe for recipe, (is_variation, _) in zip(batch, judged) if is_variation]
        answers.put(_Settled(len(batch) - len(variations), variations=len(variations)))
        for recipe in variations:
            try:
                others = same_source.of(recipe["source_key"])
            except _DATABASE_ERRORS as exc:
                log.warning("Job %s: variations: the recipes beside %s could not be read: %s", job_id, recipe["id"],
                            error_log.error_name(exc))
                answers.put(_Settled(1, failed=1))
                continue
            if others is None:
                return
            offered = candidates(recipe, others)
            seconds = min(VARIATIONS_TIMEOUT_SECS, left())
            if seconds <= 0:
                return
            try:
                original_id, _ = pick(model, recipe, offered, others, timeout=seconds)
            except _MODEL_ERRORS as exc:
                log.warning("Job %s: variations: the original of recipe %s could not be asked for: %s", job_id,
                            recipe["id"], decisions.error_name(exc))
                answers.put(_Settled(1, failed=1))
                continue
            answers.put(_Settled(1, pair=None if original_id is None else (recipe["id"], original_id)))
