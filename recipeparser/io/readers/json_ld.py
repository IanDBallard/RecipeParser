"""
json_ld.py — Reader for schema.org Recipe JSON-LD files.

A ``.json`` or ``.jsonld`` file holds one Recipe object, an array of them, or a
document whose ``@graph`` (or nesting) carries Recipe nodes beside other types. Each
Recipe node is read as the page reader reads one, through ``recipe_json_ld_to_text``,
and goes through the full pipeline as InputType.JSON_LD.

Written from the schema.org vocabulary and Google's recipe structured-data guidance.
No code from Tandoor, Mealie or RecipeSage (AGPL).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List

from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.exceptions import JsonLdExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._recipe_text import iso_duration_words, source_citation
from recipeparser.io.readers.url import (
    _clean,
    _instruction_lines,
    _strings,
    json_ld_recipes,
    recipe_json_ld_to_text,
)

log = logging.getLogger(__name__)

LABEL = "Recipe file (JSON-LD)"

# The upload ceiling applies at POST /jobs/file; the reader holds any other caller to the same number.
_MAX_BYTES = MAX_UPLOAD_BYTES


def _skipped(label: str) -> Chunk:
    """A line under "What was missed": no stage runs for it (D6)."""
    return Chunk(text="", input_type=InputType.JSON_LD, skip_reason=f"{label}: has no recipe text", label=label)


def _time(value: Any) -> str | None:
    return iso_duration_words(value) if isinstance(value, str) else None


def _node_chunk(node: Dict[str, Any]) -> Chunk:
    """One schema.org Recipe node as a full-pipeline chunk."""
    label = _clean(node.get("name") or node.get("headline")) or "Untitled recipe"
    has_ingredients = bool(_strings(node.get("recipeIngredient") or node.get("ingredients")))
    has_steps = bool(_instruction_lines(node.get("recipeInstructions")))
    if not (has_ingredients or has_steps):
        return _skipped(label)  # a name alone is not a recipe
    url = node.get("url")
    url = url.strip() if isinstance(url, str) else ""
    source_url = url if url.lower().startswith(("http://", "https://")) else None
    return Chunk(
        text=recipe_json_ld_to_text(node),
        input_type=InputType.JSON_LD,
        source_url=source_url,
        citation=source_citation(None, source_url),
        label=label,
        meta=SourceMeta(
            prep_time=_time(node.get("prepTime")),
            cook_time=_time(node.get("cookTime")),
            total_time=_time(node.get("totalTime")),
        ),
    )


class JsonLdReader(RecipeReader):
    """Reads a schema.org Recipe JSON-LD file into one chunk per Recipe node."""

    def read(self, source: str) -> List[Chunk]:
        path = Path(source)
        with path.open("rb") as fh:
            data = fh.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise JsonLdExtractionError(f"is larger than {_MAX_BYTES // 1_000_000} MB.")
        try:
            document = json.loads(data.decode("utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise JsonLdExtractionError("is not readable JSON.") from exc

        chunks = [_node_chunk(node) for node in json_ld_recipes(document)]
        if not chunks:
            raise JsonLdExtractionError("holds no schema.org recipe.")
        if not any(chunk.skip_reason is None for chunk in chunks):
            raise JsonLdExtractionError("contains no recipes.")
        log.info("JsonLdReader.read: produced %d chunks from %s", len(chunks), path.name)
        return chunks