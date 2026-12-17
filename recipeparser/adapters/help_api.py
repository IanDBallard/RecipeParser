"""POST /assist/ask: Cayenne's Help, a question answered from the guide (Help answers, Task 4).

One JSON reply, no stream. Order: validate (422), not configured or no usable guide (503, no slot
spent), the gate (503 paused / 429 with Retry-After; the slot is spent here), the app's facts
filtered against the guide, one model call inside ``usage.attributed(sub, "help")``, the usage row,
one log line, the reply. Refusals are ``{"detail": sentence}``; a failed or timed-out model call is
502 with one sentence.

Privacy: the question, the history and the answer are never logged and never recorded; the
``ai_usage`` step is ``<result>:<screen>`` and nothing more. A value the guide does not list is
dropped, and the log names the field, never the value.

This module imports no model SDK and never imports ``api.py``: every collaborator arrives through
``build_router`` (``get_anthropic`` is a callable).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from recipeparser import usage
from recipeparser.adapters.ai_gate import AiGate
from recipeparser.adapters.ai_search.help import Facts, HelpFailed, ask
from recipeparser.adapters.ai_search.help import Turn as HelpTurn
from recipeparser.adapters.help_corpus import Corpus, HelpCorpus

logger = logging.getLogger(__name__)

MAX_HISTORY = 5
UNAVAILABLE_DETAIL = "Help can't answer questions right now."
FAILED_DETAIL = "Help couldn't answer that just now. Try again."
UNKNOWN_SCREEN = "unknown"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TurnIn(_Strict):
    question: str = Field(min_length=1, max_length=500)
    answer: str = Field(min_length=1, max_length=2000)


class AskRequest(_Strict):
    question: str = Field(min_length=1, max_length=500)
    history: list[TurnIn] = Field(default_factory=list, max_length=MAX_HISTORY)
    screen: str = Field(min_length=1, max_length=40)
    problems: list[Annotated[str, Field(min_length=1, max_length=60)]] = Field(default_factory=list, max_length=5)
    os: str | None = Field(default=None, min_length=1, max_length=40)
    browser: str | None = Field(default=None, min_length=1, max_length=40)
    installed: bool = False


def _filtered(body: AskRequest, corpus: Corpus) -> tuple[Facts, list[str]]:
    """The facts the guide recognises, and the names of the fields that had to be dropped."""
    dropped: list[str] = []
    screen = body.screen if body.screen in corpus.screens else None
    if screen is None:
        dropped.append("screen")
    troubles = corpus.trouble_ids
    problems = tuple(dict.fromkeys(p for p in body.problems if p in troubles))
    if any(p not in troubles for p in body.problems):
        dropped.append("problems")
    os = body.os if body.os in corpus.os else None
    if body.os is not None and os is None:
        dropped.append("os")
    browser = body.browser if body.browser in corpus.browsers else None
    if body.browser is not None and browser is None:
        dropped.append("browser")
    return Facts(screen, problems, os, browser, body.installed), dropped


def _tokens(response_usage: object | None) -> int:
    """The total ``usage.record_claude`` counts: every input token (cached or not) plus the output."""
    if response_usage is None:
        return 0
    return sum(
        int(getattr(response_usage, name, 0) or 0)
        for name in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    )


def build_router(
    verify_jwt: Callable[..., Any],
    gate: AiGate,
    get_anthropic: Callable[[], Any],
    get_corpus: Callable[[], HelpCorpus | None],
    get_service_client: Callable[[], Any],
    *,
    model: str,
    effort: str,
) -> APIRouter:
    router = APIRouter()

    # A plain def: FastAPI runs it on the thread pool, where the guide fetch (blocking) belongs.
    @router.post("/assist/ask")
    def ask_help(body: AskRequest, claims: dict[str, Any] = Depends(verify_jwt)) -> dict[str, Any]:
        client = get_anthropic()
        source = get_corpus()
        corpus = source.get() if client is not None and source is not None else None
        if corpus is None or not corpus.sections:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=UNAVAILABLE_DETAIL)
        sub = str(claims.get("sub", ""))
        gate.check(sub, limit="help")  # 503 paused / 429; the slot is spent here
        facts, dropped = _filtered(body, corpus)
        if dropped:
            logger.info("help ask dropped=%s", ",".join(dropped))
        screen = facts.screen or UNKNOWN_SCREEN
        history = [HelpTurn(t.question, t.answer) for t in body.history]
        started = time.monotonic()
        result: Literal["answer", "not_covered", "failed"] = "failed"
        tokens = 0
        reply = None
        recorded = False
        with usage.attributed(sub, "help", get_client=get_service_client):
            try:
                try:
                    reply, response_usage = ask(
                        client, corpus, facts, history, body.question, model=model, effort=effort
                    )
                except HelpFailed as exc:
                    # No traceback: its cause is the API error, whose text is no business of the log.
                    logger.warning("help ask failed timeout=%s reason=%s", exc.timeout, exc)
                    tokens = _tokens(exc.usage)
                    usage.record_claude(f"failed:{screen}", model, exc.usage)
                    recorded = True
                else:
                    tokens = _tokens(response_usage)
                    usage.record_claude(f"{reply.kind}:{screen}", model, response_usage)
                    recorded = True
                    result = reply.kind
            finally:
                # Any other failure still propagates (a 500), but leaves its row and its one line.
                if not recorded:
                    usage.record_claude(f"failed:{screen}", model, None)
                logger.info(
                    "help ask user=%s result=%s screen=%s tokens=%d duration_ms=%.0f",
                    sub,
                    result,
                    screen,
                    tokens,
                    (time.monotonic() - started) * 1000,
                )
        if reply is None:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=FAILED_DETAIL)
        if reply.kind == "not_covered":
            return {"kind": "not_covered"}
        return {"kind": "answer", "text": reply.text, "sections": list(reply.sections)}

    return router
