"""A scripted Gemini Decisions client for the variation finder: the network edge, so the real questions run."""
from __future__ import annotations

import json
from typing import Any, Collection, Dict, List, Mapping, Optional


class VariationDecisions:
    """Answers both questions from ``originals`` (a variation's title -> its original's title).

    An unlisted title is no variation; one listed with None is a variation of nothing offered, and so
    is one whose original is not among the options. ``errors`` are raised by the first calls, one
    each (None lets a call answer).
    """

    def __init__(
        self,
        originals: Optional[Mapping[str, Optional[str]]] = None,
        errors: Collection[Optional[BaseException]] = (),
    ) -> None:
        self.originals = dict(originals or {})
        self.errors = list(errors)
        self.calls: List[Dict[str, Any]] = []
        self.judged: List[List[str]] = []  # the titles of each request that asks whether
        self.picked: List[str] = []  # the title of each request that asks of which

    def create(self, *, model: str, input: Any, questions: Mapping[str, Any], timeout: float) -> Dict[str, Any]:  # noqa: A002
        self.calls.append({"input": input, "questions": questions, "timeout": timeout})
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error
        titles = [json.loads(q["instructions"].split("\nRecipe: ", 1)[1])["title"] for q in questions.values()]
        if all(set(q["criteria"]) == {"yes", "no"} for q in questions.values()):
            self.judged.append(titles)
            choices = ["yes" if title in self.originals else "no" for title in titles]
        else:
            self.picked.extend(titles)
            choices = [self._option(title, q["criteria"]) for title, q in zip(titles, questions.values())]
        return {"answers": {key: {"choice": c, "confidence": 0.9} for key, c in zip(questions, choices)}}

    def _option(self, title: str, criteria: Mapping[str, str]) -> str:
        original = self.originals.get(title)
        if original is None:
            return "none"
        # An option reads "[2 before] Title \u2014 ingredients".
        return next((key for key, text in criteria.items() if f"] {original} \u2014 " in text), "none")
