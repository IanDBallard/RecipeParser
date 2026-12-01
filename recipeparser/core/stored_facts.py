"""The one way REFINE's frame is asked about stored ingredient lines (Cayenne's measure facts design, *One ask*).

Lines go as the ingredients of a recipe with one throwaway direction, with REFINE's own prompt and schema,
and only the measure facts of the reply are read. ``scripts/measure_benchmark.py`` asks by the same code, so
what is asked is what was scored. The facts pass through under the names ``gemini.read_measures`` gives them:
``core.measure_facts`` checks them.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Sequence, TypeVar

from recipeparser import gemini
from recipeparser.config import GEMINI_MODEL
from recipeparser.models import RecipeExtraction

if TYPE_CHECKING:
    from recipeparser.core.rate_limiter import GlobalRateLimiter

log = logging.getLogger(__name__)

T = TypeVar("T")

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

    ``measures=False`` is the benchmark's "today": REFINE without the measure rules. A call that fails raises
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


def ask_lines(
    lines: Sequence[StoredLine],
    client: Any,
    *,
    limiter: Optional["GlobalRateLimiter"] = None,
) -> Dict[int, Dict[str, object]]:
    """Each line's answer by its ``index``, as ``gemini.read_measures`` reads it; a line with none is absent.

    The lines of a call that come back with no row are asked once more, in one call of their own. A bad reply
    never raises; a call that fails does.
    """
    found: Dict[int, Dict[str, object]] = {}
    for batch in batches(lines, BATCH):
        unanswered = batch
        for _ in range(2):
            rows = ask_batch([asked.line for asked in unanswered], client, limiter=limiter)
            matched = _matched(unanswered, rows or [])
            for place, row in matched.items():
                found[unanswered[place].index] = gemini.read_measures(row)
            unanswered = [asked for place, asked in enumerate(unanswered) if place not in matched]
            if not unanswered:
                break
        else:
            log.warning("Measures: %d of %d lines have no answer", len(unanswered), len(batch))
    return found


def _matched(batch: Sequence[StoredLine], rows: Sequence[Any]) -> Dict[int, Dict[str, Any]]:
    """The first row of each line, by the line's place in ``batch``. A row's own place says nothing."""
    claimed: Dict[int, Dict[str, Any]] = {}
    for row in rows:
        if isinstance(row, dict):
            place = _place(row, batch, claimed)
            if place is not None:
                claimed[place] = row
    return claimed


def _place(row: Mapping[str, Any], batch: Sequence[StoredLine], claimed: Mapping[int, object]) -> Optional[int]:
    """The unclaimed line a row is of: its ``line_index``, else the first whose text it repeats exactly."""
    n = row.get("line_index")
    if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(batch) and n not in claimed:
        return n
    text = row.get("fallback_string")
    return next((p for p, asked in enumerate(batch) if p not in claimed and asked.line == text), None)
