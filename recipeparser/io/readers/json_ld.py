"""
json_ld.py — Reader for schema.org Recipe JSON-LD files.

A ``.json`` or ``.jsonld`` file holds one Recipe object, an array of them, or a
document whose ``@graph`` (or nesting) carries Recipe nodes beside other types, either
as plain JSON or inside the ``<script type="application/ld+json">`` tags it was copied
from. Each
Recipe node is read as the page reader reads one, through ``recipe_json_ld_to_text``,
and goes through the full pipeline as InputType.JSON_LD.

Written from the schema.org vocabulary and Google's recipe structured-data guidance.
No code from Tandoor, Mealie or RecipeSage (AGPL).
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from recipeparser.config import MAX_UPLOAD_BYTES
from recipeparser.core.citation import source_citation
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.core.video import StatedVideo
from recipeparser.exceptions import JsonLdExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers.page_video import NodesById, named_video
from recipeparser.io.readers.url import (
    has_recipe_text,
    iter_json_ld_nodes,
    json_ld_language,
    json_ld_recipes,
    json_ld_script_documents,
    json_ld_times,
    recipe_json_ld_to_text,
    recipe_name,
)

log = logging.getLogger(__name__)

LABEL = "Recipe file (JSON-LD)"

# The upload ceiling applies at POST /jobs/file; the reader holds any other caller to the same number.
_MAX_BYTES = MAX_UPLOAD_BYTES


def _skipped(label: str) -> Chunk:
    """A line under "What was missed": no stage runs for it (D6)."""
    return Chunk(text="", input_type=InputType.JSON_LD, skip_reason=f"{label}: has no recipe text", label=label)


def _node_video(node: Dict[str, Any], by_id: NodesById) -> Optional[StatedVideo]:
    """The video ``node`` names (video links design R6); guarded on its own, so it never costs the recipe."""
    try:
        return named_video(node, by_id)
    except Exception:  # fail-loud.bare-except-ok: a video never fails the file; logged  # noqa: BLE001  # fail-loud.quota-cancel-ok: reads parsed JSON, raises neither
        log.warning("Could not read a recipe's video — offering none.", exc_info=True)
        return None


def _node_chunk(node: Dict[str, Any], by_id: NodesById) -> Chunk:
    """One schema.org Recipe node as a full-pipeline chunk; ``by_id`` holds its file's objects."""
    name = recipe_name(node)
    label = name or "Untitled recipe"
    if not has_recipe_text(node):
        return _skipped(label)  # a name alone is not a recipe
    url = node.get("url")
    url = url.strip() if isinstance(url, str) else ""
    source_url = url if url.lower().startswith(("http://", "https://")) else None
    prep, cook, total = json_ld_times(node)
    language, region = json_ld_language(node)  # the node's inLanguage, when it states one (D1)
    return Chunk(
        text=recipe_json_ld_to_text(node),
        input_type=InputType.JSON_LD,
        source_url=source_url,
        citation=source_citation(None, source_url),
        label=label,
        meta=SourceMeta(
            prep_time=prep, cook_time=cook, total_time=total,
            video=_node_video(node, by_id), recipe_name=name or None,
        ),
        stated_language=language,
        stated_region=region,
    )


def _document(text: str) -> Any:
    """The file's JSON-LD: the JSON itself, or the JSON-LD scripts of markup copied from a page.

    A cook who copies a recipe's JSON-LD from a page's source often takes its
    ``<script type="application/ld+json">`` tag with it (owner ruling 2026-12-20), so a file
    that opens with ``<`` is read as the page reader reads a page: every JSON-LD script, a
    broken one skipped. Markup with no readable JSON-LD script is not readable JSON.
    """
    if not text.lstrip().startswith("<"):
        return json.loads(text)
    documents = list(json_ld_script_documents(text))
    if not documents:
        raise json.JSONDecodeError("no readable JSON-LD script", text, 0)
    return documents


class JsonLdReader(RecipeReader):
    """Reads a schema.org Recipe JSON-LD file into one chunk per Recipe node."""

    def read(self, source: str) -> List[Chunk]:
        path = Path(source)
        with path.open("rb") as fh:
            data = fh.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise JsonLdExtractionError(f"is larger than {_MAX_BYTES // 1_000_000} MB.")
        try:
            document = _document(data.decode("utf-8-sig"))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
            raise JsonLdExtractionError("is not readable JSON.") from exc

        by_id = NodesById(iter_json_ld_nodes(document))  # one for the file, so it is indexed once
        try:
            chunks = [_node_chunk(node, by_id) for node in json_ld_recipes(document)]
        except RecursionError as exc:  # a file nested past the interpreter's depth parses but cannot be walked
            raise JsonLdExtractionError("is not readable JSON.") from exc
        if not chunks:
            raise JsonLdExtractionError("holds no schema.org recipe.")
        if not any(chunk.skip_reason is None for chunk in chunks):
            raise JsonLdExtractionError("contains no recipes.")
        log.info("JsonLdReader.read: produced %d chunks from %s", len(chunks), path.name)
        return chunks
