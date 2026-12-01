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
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Tuple, TypeVar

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
        unanswered, conflicts = batch, 0
        for _ in range(2):
            texts = [asked.line for asked in unanswered]
            matched, differing = match_rows(texts, ask_batch(texts, client, limiter=limiter) or [])
            conflicts += differing
            for place, row in matched.items():
                found[unanswered[place].index] = gemini.read_measures(row)
            unanswered = [asked for place, asked in enumerate(unanswered) if place not in matched]
            if not unanswered:
                break
        else:
            log.warning("Measures: %d of %d lines have no answer", len(unanswered), len(batch))
        if conflicts:
            log.info("Measures: %d rows of a batch of %d name one line and repeat another", conflicts, len(batch))
    return found


def match_rows(lines: Sequence[str], rows: Sequence[Any]) -> Tuple[Dict[int, Dict[str, Any]], int]:
    """The row of each line, by the line's place in ``lines``, and how many rows name one line and repeat another.

    Rows whose ``line_index`` and ``fallback_string`` agree claim their line first; then the rows that repeat a
    line's text exactly, whatever their index; then the rows whose text is no line's, by their index. The first
    of two counts. A row of a line already claimed is dropped, and a row's own place in the reply says nothing.
    """
    claimed: Dict[int, Dict[str, Any]] = {}
    by_text: List[Tuple[List[int], Dict[str, Any]]] = []
    by_index: List[Tuple[List[int], Dict[str, Any]]] = []
    conflicts = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        n, text = row.get("line_index"), row.get("fallback_string")
        named = n if isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(lines) else None
        repeated = [place for place, line in enumerate(lines) if line == text]
        if named is not None and named in repeated:
            claimed.setdefault(named, row)
        elif repeated:
            conflicts += named is not None
            by_text.append((repeated, row))
        elif named is not None:
            by_index.append(([named], row))
    for places, row in [*by_text, *by_index]:
        place = next((p for p in places if p not in claimed), None)
        if place is not None:
            claimed[place] = row
    return claimed, conflicts
