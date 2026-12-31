"""A scripted Gemini Decisions client for the suggestion passes: the network edge, so the real questions run."""
from __future__ import annotations

import json
from typing import Any, Collection, Dict, List, Mapping, Optional, Tuple

#: How each question begins, and the step its request is recorded as.
_STEPS = {
    "Is this recipe written as a VARIATION": "variation",
    "This recipe is written as changes": "variation_original",
    "Does an ingredient line of this recipe": "uses_judge",
    "Does this ingredient line": "uses_lines",
    "An ingredient line of this recipe means": "uses_recipe",
}


class VariationDecisions:
    """Answers the variations' questions from ``originals`` (a variation's title -> its original's title), and
    the place references' from ``references`` (a recipe's title -> each line that means a result -> the title of
    the recipe it means).

    An unlisted title is no variation, or has no such line; an unlisted line means no result. One listed with
    None means nothing offered, and so does one whose recipe is not among the options. ``errors`` are raised by
    the first calls, one each (None lets a call answer).
    """

    def __init__(
        self,
        originals: Optional[Mapping[str, Optional[str]]] = None,
        errors: Collection[Optional[BaseException]] = (),
        references: Optional[Mapping[str, Mapping[str, Optional[str]]]] = None,
    ) -> None:
        self.originals = dict(originals or {})
        self.references = dict(references or {})
        self.errors = list(errors)
        self.calls: List[Dict[str, Any]] = []
        #: Each answered request's step, and what it asked about: titles, or lines for the last two questions
        #: of the place references.
        self.asked: List[Tuple[str, List[str]]] = []

    @property
    def judged(self) -> List[List[str]]:
        """The titles of each request that asks whether they are variations."""
        return [titles for step, titles in self.asked if step == "variation"]

    @property
    def picked(self) -> List[str]:
        """The title of each request that asks of which recipe it is a variation."""
        return [title for step, titles in self.asked if step == "variation_original" for title in titles]

    def create(self, *, model: str, input: Any, questions: Mapping[str, Any], timeout: float) -> Dict[str, Any]:  # noqa: A002
        self.calls.append({"input": input, "questions": questions, "timeout": timeout})
        error = self.errors.pop(0) if self.errors else None
        if error is not None:
            raise error
        texts = [q["instructions"] for q in questions.values()]
        step = next(step for start, step in _STEPS.items() if texts[0].startswith(start))
        # The second question about lines gives the recipe once, in the input.
        titles = [_json_after("\nRecipe: ", input if step == "uses_lines" else text)["title"] for text in texts]
        about = [_json_after("\nIngredient line: ", text) for text in texts] if step in (
            "uses_lines", "uses_recipe") else titles
        self.asked.append((step, about))
        choices = [
            self._choice(step, title, subject, q["criteria"])
            for title, subject, q in zip(titles, about, questions.values())
        ]
        return {"answers": {key: {"choice": c, "confidence": 0.9} for key, c in zip(questions, choices)}}

    def _choice(self, step: str, title: str, subject: str, criteria: Mapping[str, str]) -> str:
        if step == "variation":
            return "yes" if title in self.originals else "no"
        if step == "uses_judge":
            return "yes" if title in self.references else "no"
        if step == "uses_lines":
            return "yes" if subject in self.references[title] else "no"
        meant = self.originals.get(title) if step == "variation_original" else self.references[title][subject]
        if meant is None:
            return "none"
        # An option reads "[2 before] Title \u2014 ingredients".
        return next((key for key, text in criteria.items() if f"] {meant} \u2014 " in text), "none")


def _json_after(mark: str, text: str) -> Any:
    """The JSON value that follows *mark* in *text*, whatever stands after it."""
    return json.JSONDecoder().raw_decode(text.split(mark, 1)[1])[0]
