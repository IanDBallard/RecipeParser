"""The region step's one Decisions call: each candidate line's concept, and the source country.

The client is passed in (``recipeparser.decisions.DecisionsClient`` or a test's script), so this module imports
no model SDK. The call is recorded under the caller's usage context (``recipeparser.usage``).
"""
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from recipeparser import usage
from recipeparser.config import GEMINI_DECISION_MODEL, REGION_MIN_CONFIDENCE, REGION_TIMEOUT_SECS
from recipeparser.core.region.match import Candidate
from recipeparser.core.region.table import FoodTable
from recipeparser.decisions import DecisionsAPIError, read_choices, usage_of
from recipeparser.exceptions import RegionDecisionError

_NONE = "none"
_UNKNOWN = "unknown"

_INPUT = (
    "You are reading one recipe to tell which foods it means and which country it was written in. Food names "
    "differ between countries, so take the rest of the recipe into account. The recipe follows.\n\n"
)

_COUNTRY_PROMPT = "Which country was this recipe written for? Answer unknown if the recipe does not show it."


@dataclass(frozen=True)
class Classification:
    """``lines``: each candidate's ``line_index`` and the concept chosen for it, or ``None``.

    ``country``: the source country chosen, or ``None``.
    """

    lines: dict[int, str | None]
    country: str | None


def classify(
    client: Any,
    recipe_text: str,
    candidates: Sequence[Candidate],
    country_options: Sequence[str],
    table: FoodTable,
) -> Classification:
    """One Decisions request: a question per candidate, then one for the country if there are ``country_options``.

    ``none``, ``unknown`` and any answer under ``REGION_MIN_CONFIDENCE`` are ``None``. A failed request (an
    error status, a transport error, a body that is not JSON), a missing answer or a choice its question did
    not offer raises ``RegionDecisionError``.
    """
    if not candidates:
        raise ValueError("classify needs at least one candidate line")
    questions = [_line_question(candidate, table) for candidate in candidates]
    if country_options:
        questions.append(_country_question(country_options))
    keyed = {f"q{i}": question for i, question in enumerate(questions)}
    try:
        reply = client.create(
            model=GEMINI_DECISION_MODEL, input=_INPUT + recipe_text, questions=keyed, timeout=REGION_TIMEOUT_SECS
        )
        # Before the answers are read: a reply that cannot be read was still billed.
        usage.record_interaction("region", GEMINI_DECISION_MODEL, usage_of(reply))
        answers = read_choices(reply, len(questions))
    # ValueError: a 2xx body that is not JSON.
    except (DecisionsAPIError, httpx.HTTPError, ValueError) as error:
        raise RegionDecisionError(str(error)) from error

    chosen: list[str | None] = []
    for key, (choice, confidence) in zip(keyed, answers):
        if choice not in keyed[key]["criteria"]:
            raise RegionDecisionError(f"the decision chose {choice!r} for {key}, which was not offered")
        declined = choice in (_NONE, _UNKNOWN) or confidence < REGION_MIN_CONFIDENCE
        chosen.append(None if declined else choice)
    return Classification(
        lines={candidate.line_index: concept_id for candidate, concept_id in zip(candidates, chosen)},
        country=chosen[-1] if country_options else None,
    )


def _line_question(candidate: Candidate, table: FoodTable) -> Mapping[str, Any]:
    words = json.dumps(candidate.matched_text, ensure_ascii=False)
    line = json.dumps(candidate.line_text, ensure_ascii=False)
    criteria = {
        concept_id: f"{table.concept(concept_id).label}: what the recipe means by {words}."
        for concept_id in candidate.concept_ids
    }
    criteria[_NONE] = f"None of these: {words} means some other food here."
    return {
        "type": "choice",
        "instructions": f"In the ingredient line {line}, the words {words} mean which food?",
        "criteria": criteria,
    }


def _country_question(country_options: Sequence[str]) -> Mapping[str, Any]:
    criteria = {code: f"The country with the ISO code {code}." for code in country_options}
    criteria[_UNKNOWN] = "Unknown: the recipe does not show which of these countries it is from."
    return {"type": "choice", "instructions": _COUNTRY_PROMPT, "criteria": criteria}
