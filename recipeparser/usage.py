"""Who an AI call is for (AI caps spec D8).

A ContextVar carries the user, the action and the job. It is set where each
endpoint and worker starts, and every Gemini call records its token counts into
it. Records are written to ai_usage in one insert when the request or job ends.
A thread pool does not inherit a context: a submit that makes Gemini calls must
go through contextvars.copy_context().run (core/pipeline.py does). Writing usage
never fails the user's work.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Literal, Optional

log = logging.getLogger(__name__)

Action = Literal[
    "import", "regen", "recat", "picture", "classify", "search", "embed", "facts", "help", "translate", "region",
    "variation", "full_recipe",
]


@dataclass
class UsageContext:
    user_id: str
    action: Action
    job_id: Optional[str] = None
    records: List[Dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def snapshot(self) -> List[Dict[str, Any]]:
        """A copy of the records buffered so far, taken under the lock."""
        with self._lock:
            return list(self.records)


#: Anthropic server tools billed per use, as (``server_tool_use`` field, step suffix).
_SERVER_TOOLS = (("web_search_requests", "search"), ("web_fetch_requests", "fetch"))

ai_context: ContextVar[Optional[UsageContext]] = ContextVar("ai_context", default=None)


def _tokens(usage_metadata: object | None, name: str) -> Optional[int]:
    value = getattr(usage_metadata, name, None) if usage_metadata is not None else None
    return value if isinstance(value, int) else None


def record(step: str, model: str, usage_metadata: object | None) -> None:
    """Add one call to the current context's buffer; outside one, nothing is kept."""
    ctx = ai_context.get()
    if ctx is None:
        return
    row = {
        "user_id": ctx.user_id,
        "action": ctx.action,
        "step": step,
        "job_id": ctx.job_id,
        "recipe_id": None,
        "model": model,
        "calls": 1,
        "prompt_tokens": _tokens(usage_metadata, "prompt_token_count"),
        "output_tokens": _tokens(usage_metadata, "candidates_token_count"),
        "thought_tokens": _tokens(usage_metadata, "thoughts_token_count"),
    }
    with ctx._lock:
        ctx.records.append(row)


def record_interaction(step: str, model: str, usage: object | None) -> None:
    """Add one Interactions API call to the current context's buffer.

    The Interactions API reports totals (``total_input_tokens``, ``total_output_tokens``,
    ``total_thought_tokens``) where generate_content reports ``*_token_count``; an image's tokens
    are in ``total_output_tokens``.
    """
    ctx = ai_context.get()
    if ctx is None:
        return
    row = {
        "user_id": ctx.user_id,
        "action": ctx.action,
        "step": step,
        "job_id": ctx.job_id,
        "recipe_id": None,
        "model": model,
        "calls": 1,
        "prompt_tokens": _tokens(usage, "total_input_tokens"),
        "output_tokens": _tokens(usage, "total_output_tokens"),
        "thought_tokens": _tokens(usage, "total_thought_tokens"),
    }
    with ctx._lock:
        ctx.records.append(row)


def record_claude(step: str, model: str, usage: object | None) -> None:
    """Add one Anthropic call to the current context's buffer.

    ``prompt_tokens`` counts every input token, cached or not: uncached input, cache writes and
    cache reads. Claude reports no separate thinking count, so ``thought_tokens`` stays empty.

    Server tools are billed per use, apart from tokens: when ``usage.server_tool_use`` reports web
    searches or web fetches, each kind adds a row of its own, step ``<step>_search`` or
    ``<step>_fetch``, with ``calls`` the number of uses and no token counts.
    """
    ctx = ai_context.get()
    if ctx is None:
        return
    uncached = _tokens(usage, "input_tokens")
    prompt = None
    if uncached is not None:
        prompt = (
            uncached
            + (_tokens(usage, "cache_creation_input_tokens") or 0)
            + (_tokens(usage, "cache_read_input_tokens") or 0)
        )
    row = {
        "user_id": ctx.user_id,
        "action": ctx.action,
        "step": step,
        "job_id": ctx.job_id,
        "recipe_id": None,
        "model": model,
        "calls": 1,
        "prompt_tokens": prompt,
        "output_tokens": _tokens(usage, "output_tokens"),
        "thought_tokens": None,
    }
    rows = [row]
    tools = getattr(usage, "server_tool_use", None) if usage is not None else None
    for name, suffix in _SERVER_TOOLS:
        uses = _tokens(tools, name)
        if uses:
            rows.append(
                {**row, "step": f"{step}_{suffix}", "calls": uses, "prompt_tokens": None, "output_tokens": None}
            )
    with ctx._lock:
        ctx.records.extend(rows)


def record_tool(step: str, model: str) -> None:
    """Add one call to a service billed per request (no token counts) to the current context's buffer."""
    ctx = ai_context.get()
    if ctx is None:
        return
    row = {
        "user_id": ctx.user_id,
        "action": ctx.action,
        "step": step,
        "job_id": ctx.job_id,
        "recipe_id": None,
        "model": model,
        "calls": 1,
        "prompt_tokens": None,
        "output_tokens": None,
        "thought_tokens": None,
    }
    with ctx._lock:
        ctx.records.append(row)


def flush(ctx: UsageContext, get_client: Callable[[], Any]) -> None:
    """Write the buffer to ai_usage in one insert, never raising."""
    with ctx._lock:
        rows, ctx.records = ctx.records, []
    if not rows:
        return
    try:
        sb = get_client()
        if sb is None:
            log.warning("usage: no database configured; %d call record(s) not written.", len(rows))
            return
        sb.table("ai_usage").insert(rows).execute()
    except Exception:  # noqa: BLE001  # fail-loud.bare-except-ok: usage never fails the user's work
        log.exception("usage: could not write %d call record(s) for %s/%s.", len(rows), ctx.action, ctx.user_id)


@contextmanager
def attributed(
    user_id: str,
    action: Action,
    job_id: Optional[str] = None,
    *,
    get_client: Callable[[], Any],
) -> Iterator[UsageContext]:
    ctx = UsageContext(user_id=user_id, action=action, job_id=job_id)
    token = ai_context.set(ctx)
    try:
        yield ctx
    finally:
        try:
            flush(ctx, get_client)
        finally:
            ai_context.reset(token)
