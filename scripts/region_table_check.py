"""
scripts/region_table_check.py -- list what the food table still needs a person for (regional ingredients
slice 2, *Checking the table*).

    python scripts/region_table_check.py [--table PATH] [--decide]

Prints one line each:

    UNCONFIRMED <concept> <country>        a country entry no person has confirmed
    UNCONFIRMED family <family>            a family whose tolerances no person has confirmed
    UNCONFIRMED figure <family>.<key>      a family figure no person has confirmed
    UNCONFIRMED evidence <pattern>         an evidence entry no person has confirmed
    MISSING <concept>                      a concept id conversions.py names that the table lacks

With ``--decide`` and GEMINI_API_KEY set, it also asks the Gemini Decisions API one yes/no question per country
entry that sells the product ("Is a cook in DE who buys 'Nitritpökelsalz' getting nitrite curing salt, with
nitrite_pct 0.4–0.6 pct?") and prints

    BELOW <concept> <country> <confidence> <answer>

for every "no", and every "yes" under REGION_MIN_CONFIDENCE, and

    UNANSWERED <concept> <country>

for every entry of a request whose reply chose something other than yes or no. Asking costs the developer, never a
cook, and the lines are a hint for the owner: no answer confirms a cell. The script never writes the table. It exits
0 unless the table fails to load (1), or --decide is asked for without GEMINI_API_KEY (2).
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

# Running this file directly puts scripts/ on sys.path rather than the repository root, so `recipeparser`
# would not import. Make the root importable either way.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from recipeparser.config import REGION_MIN_CONFIDENCE, REGION_TIMEOUT_SECS  # noqa: E402
from recipeparser.core.region import conversions  # noqa: E402
from recipeparser.core.region.convert import target_name  # noqa: E402
from recipeparser.core.region.table import Concept, CountryEntry, Figure, FoodTable, load_table  # noqa: E402
from recipeparser.decisions import DecisionsClient, UnofferedAnswerError, ask, choice_questions  # noqa: E402
from recipeparser.exceptions import FoodTableError  # noqa: E402

# The language a cook in each country is asked about; English for the rest.
_LANGUAGE = {"FR": "fr", "DE": "de", "AT": "de", "CH": "de", "IT": "it", "ES": "es", "NL": "nl", "BE": "fr"}
# Questions per Decisions request.
_BATCH = 20
_INPUT = ("You are checking a food table for home cooks. Each question names a country, the name a product is "
          "bought under there, and what the table says it is. Answer yes only if a cook shopping in that country "
          "who buys a product of that name gets what the table says, with that figure where one is given.")
_CRITERIA = {
    "yes": "Yes: a cook there who buys that name gets this product, with this figure where one is given.",
    "no": "No: a cook there who buys that name gets something else, or the figure is wrong.",
}


def unconfirmed(table: FoodTable) -> Iterator[str]:
    """Every cell no person has confirmed, one line each."""
    for family in table.families.values():
        if family.status != "confirmed":
            yield f"UNCONFIRMED family {family.name}"
        for key, figure in family.figures.items():
            if figure.status != "confirmed":
                yield f"UNCONFIRMED figure {family.name}.{key}"
    for concept in table.concepts.values():
        for country, entry in concept.countries.items():
            if entry.status != "confirmed":
                yield f"UNCONFIRMED {concept.id} {country}"
    for evidence in table.evidence:
        if evidence.status != "confirmed":
            yield f"UNCONFIRMED evidence {evidence.pattern}"


def named_by_code() -> list[str]:
    """The concept ids conversions.py names, in its own text."""
    text = Path(conversions.__file__).read_text(encoding="utf-8")
    return sorted(set(re.findall(r'"(cay:[a-z0-9-]+)"', text)))


def missing(table: FoodTable) -> Iterator[str]:
    for concept_id in named_by_code():
        if concept_id not in table.concepts:
            yield f"MISSING {concept_id}"


def _value(figure: Figure) -> str:
    value = figure.value
    return f"{value[0]:g}–{value[1]:g}" if isinstance(value, tuple) else f"{value:g}"


def question(concept: Concept, country: str, entry: CountryEntry) -> str | None:
    """The rubric for one country entry; ``None`` where it sells nothing or has no name to ask about."""
    if not entry.sold:
        return None
    name = target_name(concept, _LANGUAGE.get(country, "en"), country) or target_name(concept, "en", country)
    if name is None:
        return None
    figures = " and ".join(f"{key} {_value(figure)} {figure.unit}" for key, figure in entry.figures.items())
    return f"Is a cook in {country} who buys '{name}' getting {concept.label}{', with ' + figures if figures else ''}?"


def decide(table: FoodTable, client: Any) -> Iterator[str]:
    """``BELOW`` for every entry the model answers "no", or "yes" under the confidence floor.

    ``UNANSWERED`` for every entry of a batch whose reply chose an option that was not offered.
    """
    asked = [(concept.id, country, text) for concept in table.concepts.values()
             for country, entry in concept.countries.items()
             if (text := question(concept, country, entry)) is not None]
    for start in range(0, len(asked), _BATCH):
        batch = asked[start:start + _BATCH]
        try:
            answers = ask(client, input=_INPUT, questions=choice_questions([text for _, _, text in batch], _CRITERIA),
                          timeout=REGION_TIMEOUT_SECS, step="region_check")
        except UnofferedAnswerError:
            for concept_id, country, _ in batch:
                yield f"UNANSWERED {concept_id} {country}"
            continue
        for (concept_id, country, _), (choice, confidence) in zip(batch, answers):
            if choice != "yes" or confidence < REGION_MIN_CONFIDENCE:
                yield f"BELOW {concept_id} {country} {confidence:.2f} {choice}"


def main(argv: Sequence[str] | None = None, client: Any = None) -> int:
    """``client`` stands in for the Decisions client (a test's script); otherwise one is made from the key."""
    parser = argparse.ArgumentParser(description="List the food table's unconfirmed cells.")
    parser.add_argument("--table", type=Path, default=None, help="the table to check (default: the packaged one)")
    parser.add_argument("--decide", action="store_true", help="also ask the Decisions API about each entry")
    args = parser.parse_args(argv)
    try:
        table = load_table(args.table)
    except FoodTableError as error:
        print(f"TABLE ERROR {error}", file=sys.stderr)
        return 1
    for line in (*unconfirmed(table), *missing(table)):
        print(line)
    if args.decide:
        key = os.environ.get("GEMINI_API_KEY", "")
        if not key:
            print("--decide needs GEMINI_API_KEY: the Decisions questions were not asked.", file=sys.stderr)
            return 2
        for line in decide(table, client if client is not None else DecisionsClient(key)):
            print(line)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
