"""A scripted Gemini Decisions client for the Role judge: the network edge, so the real judge runs."""
from __future__ import annotations

import json
from typing import Any, Collection, Dict, List, Mapping, Optional


class RoleDecisions:
    """Answers each yes/no Role question from ``roles`` (title -> its roles; an unlisted title is a dish).

    ``errors`` are raised by the first calls, one each (None lets a call answer); ``log`` gets ``"judge"`` per request.
    """

    def __init__(
        self,
        roles: Optional[Mapping[str, Collection[str]]] = None,
        errors: Collection[Optional[BaseException]] = (),
        log: Optional[List[str]] = None,
    ) -> None:
        self.roles = dict(roles or {})
        self.errors = list(errors)
        self.log = log
        self.calls = 0
        self.asked: List[List[str]] = []  # the titles of each request

    def create(self, *, model: str, input: Any, questions: Mapping[str, Any], timeout: float) -> Dict[str, Any]:  # noqa: A002
        self.calls += 1
        if self.log is not None:
            self.log.append("judge")
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error
        answers: Dict[str, Any] = {}
        titles: List[str] = []
        for key, question in questions.items():
            text = question["instructions"]
            title = json.loads(text.split("\nRecipe: ", 1)[1])["title"]
            role = "dish" if text.startswith("Do people sit down") else "component"
            if role == "dish":
                titles.append(title)
            choice = "yes" if role in self.roles.get(title, ("dish",)) else "no"
            answers[key] = {"choice": choice, "confidence": 0.9}
        self.asked.append(titles)
        return {"answers": answers}
