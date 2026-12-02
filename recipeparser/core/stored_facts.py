"""The one way the measure facts are asked, by a call of their own (Cayenne's measure facts design, *One ask*).

REFINE itself asks none. Stored lines are asked in REFINE's frame: they go as the ingredients of a recipe with
one throwaway direction, with REFINE's prompt and schema and the measure rules added, and only the measure facts
of the reply are read. ``scripts/measure_benchmark.py`` asks by the same code, so what is asked is what was
scored. The facts pass through under the names ``gemini.read_measures`` gives them:
``core.measure_facts`` checks them.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Optional, Sequence, TypeVar, Union, overload

from recipeparser import gemini
from recipeparser.config import GEMINI_MODEL
from recipeparser.models import RecipeExtraction, measure_number, measure_text

if TYPE_CHECKING:
    from recipeparser.core.rate_limiter import GlobalRateLimiter

log = logging.getLogger(__name__)

T = TypeVar("T")
#: What a line given up has in place of what ``read`` makes of a row: an empty dict, whatever ``read`` is.
GivenUp = Dict[str, object]

#: Lines in one call, and which of them share one, as config/architecture/measure_benchmark.json records:
#: a change to either needs a new score.
BATCH = 20
PACKING = "mixed"  # every kind of line in the same calls, as REFINE's recipes are


@dataclass(frozen=True)
class StoredLine:
    """One stored line to ask about. ``index`` is the caller's own, and any number."""

    index: int
    line: str
    unit: Optional[str]
    amount: Optional[float]


@dataclass(frozen=True)
class Reply:
    """What one line's row said: its answer, as ``gemini.read_measures`` reads it, and the row's own unit and
    amount, each null when it is no text or no number."""

    answer: Mapping[str, object]
    unit: Optional[str]
    amount: Optional[float]

    def __post_init__(self) -> None:
        number = measure_number(self.amount)
        object.__setattr__(self, "unit", measure_text(self.unit))
        object.__setattr__(self, "amount", None if number is None else float(number))


def read_reply(row: Dict[str, Any]) -> Reply:
    """A row as a ``Reply``, for ``ask_lines``; a value of any JSON type is read and none raises."""
    return Reply(gemini.read_measures(row), row.get("unit"), row.get("amount"))


def batches(asked: Sequence[T], size: int) -> List[List[T]]:
    """``asked`` in groups of at most ``size``, neighbours (the same food in two forms) kept apart."""
    count = -(-len(asked) // size)
    return [list(asked[n::count]) for n in range(count)]


def ask_batch(
    lines: Sequence[str],
    client: Any,
    *,
    measures: bool = True,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Optional[List[Any]]:
    """One call's rows as the model gave them, or None when the reply is unreadable.

    ``measures=False`` is the benchmark's "today": REFINE's own ask. A call that fails raises
    whatever ``gemini._call_with_retry`` raises.
    """
    recipe = RecipeExtraction(name="Pantry", ingredients=list(lines), directions=["Put everything away."])
    schema = gemini.refine_measures_schema() if measures else gemini.refine_json_schema()
    if limiter is not None:
        limiter.wait_then_record_start()
    response: Any = gemini._call_with_retry(
        client,
        model=GEMINI_MODEL,
        contents=gemini.build_refine_prompt(recipe, None, measures=measures),
        config={"response_mime_type": "application/json", "response_json_schema": schema},
        what="Measures",
        limiter=limiter,
    )
    try:
        rows = json.loads(response.text or "")["structured_ingredients"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:  # not JSON, or not the shape asked for
        log.warning("Measures: unreadable reply: %s: %s", type(exc).__name__, exc)
        return None
    if not isinstance(rows, list):
        log.warning("Measures: unreadable reply: the rows are not a list")
        return None
    return rows


@overload
def ask_lines(
    lines: Sequence[StoredLine], client: Any, *, limiter: Optional["GlobalRateLimiter"] = None
) -> Dict[int, Dict[str, object]]: ...


@overload
def ask_lines(
    lines: Sequence[StoredLine],
    client: Any,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    read: Callable[[Dict[str, Any]], T],
) -> Dict[int, Union[T, GivenUp]]: ...


def ask_lines(
    lines: Sequence[StoredLine],
    client: Any,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
    read: Callable[[Dict[str, Any]], Any] = gemini.read_measures,
) -> Dict[int, Any]:
    """Each line's answer by its ``index``, as ``read`` reads its row; an empty dict (``GivenUp``) for a line given up.

    ``read`` decides what is kept of a row and nothing else: which row is a line's, the re-ask and the
    give-up do not depend on it. It should read any row: a ``read`` that raises loses that call's answers, paid
    for, because it raises out of here, and with them any of the batches asked before it here.

    The lines of a call that come back with no row are asked once more, in one call of their own. A line that
    two replies could be read and both left out is given up: its answer is empty. It is left out when no row
    repeats its text, so also by a reply that reads and has no rows. One with no answer because a reply could
    not be read is absent. A bad reply never raises; a call that fails does. Two lines of one ``index`` are a
    ValueError before anything is asked.
    """
    if len({asked.index for asked in lines}) < len(lines):
        raise ValueError("two stored lines have the same index")
    found: Dict[int, Any] = {}
    for batch in batches(lines, BATCH):
        unanswered, dropped, readable = batch, 0, True
        for _ in range(2):
            texts = [asked.line for asked in unanswered]
            reply = ask_batch(texts, client, limiter=limiter)
            readable = readable and reply is not None
            rows = reply or []
            matched = match_rows(texts, rows)
            dropped += len(rows) - len(matched)
            for place, row in matched.items():
                found[unanswered[place].index] = read(row)
            unanswered = [asked for place, asked in enumerate(unanswered) if place not in matched]
            if not unanswered:
                break
        else:
            if readable:
                found.update({asked.index: {} for asked in unanswered})
            log.warning(
                "Measures: %d of %d lines %s", len(unanswered), len(batch),
                "left out of both replies, given up" if readable else "have no answer",
            )
        if dropped:
            log.info("Measures: %d rows dropped from a batch of %d lines", dropped, len(batch))
    return found


def match_rows(lines: Sequence[str], rows: Sequence[Any]) -> Dict[int, Dict[str, Any]]:
    """The first row of each line, by the line's place in ``lines``.

    A row is the line's whose text it repeats, and no line's where it repeats none: an index alone can count
    wrong. ``line_index`` only chooses between lines of one text.
    """
    places: Dict[str, List[int]] = {}
    for place, line in enumerate(lines):
        places.setdefault(_normalised(line), []).append(place)
    claimed: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        text = row.get("fallback_string") if isinstance(row, dict) else None
        if not isinstance(text, str):
            continue
        same = places.get(_normalised(text), [])
        n = row.get("line_index")
        if isinstance(n, int) and not isinstance(n, bool) and n in same:
            claimed.setdefault(n, row)
        else:
            free = next((place for place in same if place not in claimed), None)
            if free is not None:
                claimed[free] = row
    return claimed


def _normalised(text: str) -> str:
    """``text`` as it is compared: NFKC, one space for a run of them, trimmed, case-folded."""
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()
