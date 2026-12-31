"""
recipeparser/adapters/suggestion_run.py — asks one cook's recipes the questions of one or more passes, in one time.

A ``Pass`` holds the questions about up to ten recipes and the insert of what they find. A ``SuggestionRun`` holds
what the passes of a run share: the time that is left, the threads that ask, the recipes read from each source, and
the one thread that writes, which is the caller's. adapters/suggestion_finder.py says which recipes are asked about.

A pass begins only when the one before it has ended whole. One that ran out of time, or met a fault, ends the run.

Logs hold ids, counts and error names, never a message: that can hold a recipe's text.
"""
from __future__ import annotations

import contextvars
import logging
import queue
import threading
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

import httpx
from postgrest.exceptions import APIError

from recipeparser import usage
from recipeparser.adapters import error_log
from recipeparser.config import VARIATIONS_WORKERS
from recipeparser.core.variations import VARIATIONS_BATCH_SIZE

log = logging.getLogger(__name__)

#: The names of a run's threads start with this.
WORKER_NAME = "suggestions"

#: What a question raises when the service refuses, answers what cannot be read, or does not answer.
MODEL_ERRORS = (RuntimeError, ValueError, httpx.HTTPError)
#: The database refusing or failing, and no answer from it at all.
DATABASE_ERRORS = (APIError, httpx.HTTPError)

#: Rows asked for in one page. The server may return fewer: it has a limit of its own and says nothing.
_PAGE = 500

_SAME_SOURCE_COLUMNS = "id,title,ingredient_lines,created_at"

Row = Mapping[str, Any]


def is_usable(row: Row, *columns: str) -> bool:
    """Whether ``candidates`` can read the row: the body columns hold lists (a double-encoded one arrives as a
    string), and it says when it was imported (the column has a default, but may be null)."""
    return row["created_at"] is not None and all(isinstance(row.get(column), list) for column in columns)


class SameSource:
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
        self._rows: Dict[str, List[Row]] = {}
        self._failed: Dict[str, Exception] = {}

    def of(self, source_key: str) -> Optional[List[Row]]:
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
                except DATABASE_ERRORS as exc:
                    self._failed[source_key] = exc
                    raise
                if rows is None:
                    return None
                self._rows[source_key] = [r for r in rows if is_usable(r, "ingredient_lines")]
            return self._rows[source_key]

    def _read(self, source_key: str) -> Optional[List[Row]]:
        """The source's rows, a page at a time, or None where the time ran out before the last page."""
        sb = self._service_client()
        rows: List[Row] = []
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


class Settled(NamedTuple):
    """What a thread found out about some recipes of its ten. A recipe is settled once, or not reached."""

    #: How many recipes this answer settles; 0 for a finding of a recipe still being asked about.
    recipes: int
    yes: int = 0
    failed: int = 0
    #: What the pass's insert is given after the user id, the recipe's id first; None where nothing was found.
    found: Optional[Tuple[str, ...]] = None


class Asking(NamedTuple):
    """What a thread asks with."""

    model: Any
    #: "Job <id>" or "Delivery", for the log.
    job: str
    same_source: SameSource
    #: The seconds left, 0 once the run has ended. Checked before every request.
    left: Callable[[], float]
    #: Hands a finding to the thread that writes, which writes it at once.
    put: Callable[[Settled], None]


@dataclass(frozen=True)
class Pass:
    """One kind of suggestion: what is asked about up to ten recipes, and how a finding is stored."""

    #: In the log: "variations".
    name: str
    #: In the summary, what the recipes put as a yes are called: "judged variations". The pass says when a
    #: recipe is one: at the first question's yes, or only once its last question is answered.
    step_yes: str
    #: Whether a recipe, as it is stored, is asked about.
    to_ask: Callable[[Row], bool]
    #: Asks about up to ten recipes, in a thread. It puts what it finds out as it goes, and nothing for a recipe
    #: the time did not reach. It handles the model's and the database's errors; any other is a fault.
    ask_ten: Callable[[Asking, Sequence[Row]], None]
    #: ``insert(sb, user_id, *found)`` stores one finding; whether a row was added.
    insert: Callable[..., bool]
    #: Whether a recipe still to be translated is left out.
    skip_untranslated: bool = False


#: What the threads hand to the calling one: findings, and each ten's future once it has ended.
_Answers = queue.SimpleQueue[Union[Settled, "Future[None]"]]


class SuggestionRun:
    """The passes over one cook's recipes. One thread calls it, and only that thread writes suggestions."""

    def __init__(
        self,
        *,
        sb: Any,
        model: Any,
        service_client: Callable[[], Any],
        user_id: str,
        job: str,
        left: Callable[[], float],
    ) -> None:
        """``sb`` is the calling thread's database client and ``service_client`` makes the other threads' own;
        ``model`` is what the questions go to; ``left`` returns the seconds left for the whole run."""
        self._sb = sb
        self._model = model
        self._service_client = service_client
        self._user_id = user_id
        self._job = job
        self._left = left
        #: Set once no thread's answer is waited for any more.
        self._ended = threading.Event()
        self._same_source = SameSource(service_client, user_id, self.time_left)

    def time_left(self) -> float:
        """The seconds left, 0 once the run has ended. The wait in ``ask`` can end a few milliseconds early: those
        must not be taken for time left."""
        return 0.0 if self._ended.is_set() else self._left()

    def ask(self, questions: Pass, recipes: Sequence[Row]) -> Counter[str]:
        """Ask about ten recipes at a time, several tens at once, and write each suggestion as it is found.

        Returns once all are asked about or the time is up. "yes", "failed" and "not reached" count recipes, and
        the last two never the same one; "suggested" counts rows added. A finding that comes with its recipe's
        settling and is not written makes the recipe "failed" or "not reached". One of a recipe still being asked
        about is counted as "not written", refused or too late: its recipe is counted when it is settled. One that
        arrives when this no longer waits is dropped and not counted, and its recipe is "not reached".

        A request still under way when the time is up is left to end by itself, and its answer is dropped. Asks
        nothing after a pass that did not end whole. A fault in a thread is raised.
        """
        tally: Counter[str] = Counter()
        if self._ended.is_set():
            tally["not reached"] += len(recipes)
            return tally
        # A queue for each pass: a late answer of one is never read by the next.
        answers: _Answers = queue.SimpleQueue()
        asking = Asking(self._model, self._job, self._same_source, self.time_left, answers.put)
        batches = [recipes[i:i + VARIATIONS_BATCH_SIZE] for i in range(0, len(recipes), VARIATIONS_BATCH_SIZE)]
        under_way, settled, whole = len(batches), 0, False
        # Not a ``with`` block: leaving one waits for every thread.
        pool = ThreadPoolExecutor(max_workers=VARIATIONS_WORKERS, thread_name_prefix=WORKER_NAME)
        try:
            for batch in batches:
                # A pool does not hand its threads the caller's context, and usage is recorded by it.
                pool.submit(
                    contextvars.copy_context().run, self._in_thread, questions, asking, batch,
                ).add_done_callback(answers.put)
            while under_way:
                answer = answers.get(timeout=max(self._left(), 0))
                if isinstance(answer, Future):
                    answer.result()  # raises what the thread did not foresee
                    under_way -= 1
                    continue
                settled += answer.recipes
                tally["yes"] += answer.yes
                tally["failed"] += answer.failed
                if answer.found is not None:
                    self._write(questions, answer.found, tally, settles=answer.recipes > 0)
            whole = settled == len(recipes)
        except queue.Empty:
            log.info("%s: %s: the time is up, %d ten(s) not finished.", self._job, questions.name, under_way)
        finally:
            if not whole:
                self.end()
            pool.shutdown(wait=False, cancel_futures=True)
        tally["not reached"] += len(recipes) - settled
        return tally

    def end(self) -> None:
        """Nothing more is asked. Called before the usage is written: a thread that records after that sees it,
        and writes its own."""
        self._ended.set()

    def _write(self, questions: Pass, found: Tuple[str, ...], tally: Counter[str], *, settles: bool) -> None:
        """Insert one suggestion. One row at a time: a recipe deleted meanwhile would refuse a whole batch.
        *settles* says whether the finding came with its recipe's settling, and so decides its count."""
        if self._left() <= 0:
            tally["not reached" if settles else "not written"] += 1
            return
        try:
            tally["suggested"] += questions.insert(self._sb, self._user_id, *found)
        except DATABASE_ERRORS as exc:
            tally["failed" if settles else "not written"] += 1
            log.warning("%s: %s: the suggestion for recipe %s was not written: %s", self._job, questions.name,
                        found[0], error_log.error_name(exc))

    def _in_thread(self, questions: Pass, asking: Asking, ten: Sequence[Row]) -> None:
        """Ask about one ten, and record its usage even where the run has ended meanwhile."""
        try:
            questions.ask_ten(asking, ten)
        finally:
            context = usage.ai_context.get()
            if self._ended.is_set() and context is not None:
                usage.flush(context, self._service_client)
