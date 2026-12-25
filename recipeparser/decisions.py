"""The Gemini Decisions API, shared by every caller (typed-item aisles, the planning re-tag).

``DecisionsClient`` is shaped like google-genai's ``client.decisions.create`` (same
keyword arguments, same request body) so it can be swapped for the SDK once the SDK's
dependencies fit this service (config.GEMINI_DECISIONS_URL says why it does not yet).
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import httpx

from recipeparser.config import GEMINI_DECISIONS_URL


class DecisionsAPIError(RuntimeError):
    """The Decisions API answered a non-2xx status; ``code`` is that status."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class DecisionsClient:
    """A minimal client for ``POST /v1beta/decisions`` over httpx.

    ``create`` takes google-genai's ``client.decisions.create`` keyword arguments and
    returns the parsed JSON body. A transport timeout surfaces as
    ``httpx.TimeoutException``; any non-2xx status as ``DecisionsAPIError``.
    """

    def __init__(self, api_key: str, url: str = GEMINI_DECISIONS_URL) -> None:
        self._api_key = api_key
        self._url = url

    def create(
        self,
        *,
        model: str,
        input: Any,  # noqa: A002 - the API's own field name
        questions: Mapping[str, Any],
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        response = httpx.post(
            self._url,
            headers={"x-goog-api-key": self._api_key, "content-type": "application/json"},
            json={"model": model, "input": input, "questions": dict(questions)},
            timeout=timeout,
        )
        if response.status_code >= 400:
            # The body names the rule a 400 broke or the safety block; it is for the
            # log, never the shopper.
            raise DecisionsAPIError(response.status_code, response.text[:500])
        return response.json()


def choice_questions(prompts: Sequence[str], criteria: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """One ``choice`` question per prompt, all over the same options, keyed ``q0, q1, ...``.

    Question keys allow [A-Za-z0-9_-]{1,64}, so questions are keyed by position; the
    model never sees the keys.
    """
    return {
        f"q{i}": {"type": "choice", "instructions": prompt, "criteria": criteria}
        for i, prompt in enumerate(prompts)
    }


def usage_of(reply: Mapping[str, Any]) -> SimpleNamespace:
    """The reply's usage block, its fields as attributes for ``usage.record_interaction``.

    Empty where the reply has no block, so the call is recorded with no token counts.
    """
    block = reply.get("usage") if isinstance(reply, Mapping) else None
    return SimpleNamespace(**block) if isinstance(block, Mapping) else SimpleNamespace()


def read_choices(reply: Mapping[str, Any], count: int) -> List[Tuple[str, float]]:
    """``(choice, confidence)`` for ``q0..q{count-1}``, in order.

    Raises ``DecisionsAPIError(0, ...)`` when the reply has no answers or lacks a
    readable answer for any question: a half-read batch must never be used.
    """
    answers = reply.get("answers") if isinstance(reply, Mapping) else None
    if not isinstance(answers, Mapping):
        raise DecisionsAPIError(0, "the decision came back without answers")
    out: List[Tuple[str, float]] = []
    for i in range(count):
        answer = answers.get(f"q{i}")
        choice = answer.get("choice") if isinstance(answer, Mapping) else None
        confidence = answer.get("confidence") if isinstance(answer, Mapping) else None
        if not isinstance(choice, str) or isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise DecisionsAPIError(0, f"the decision came back without an answer for q{i}")
        out.append((choice, float(confidence)))
    return out
