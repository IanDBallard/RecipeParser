"""
paprika.py — Reader for .paprikarecipes archives.

A .paprikarecipes file is a ZIP archive where each entry is a gzip-compressed
JSON file (extension .paprikarecipe). Each JSON object represents one recipe
in Paprika 3 format.

Cayenne-flavored archives include a ``_cayenne_meta`` key in each entry
containing the full CayenneRecipe JSON plus the 1536-dim embedding, enabling
lossless round-trip restore without calling Gemini (Flow B — Instant Restore).

Legacy Paprika archives have no ``_cayenne_meta`` key and must be processed
through the full Cayenne pipeline (Flow A).

Usage::

    reader = PaprikaReader()
    entries = reader.read_entries("/path/to/export.paprikarecipes")
    for entry in entries:
        if "_cayenne_meta" in entry:
            # Flow B: Instant Restore
        else:
            # Flow A: Legacy Paprika → full pipeline
"""

from __future__ import annotations

import base64
import logging
import math
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Union

from recipeparser.core.citation import source_citation
from recipeparser.core.durations import summed_duration_text
from recipeparser.core.headings import read_archive_direction
from recipeparser.core.measure_facts import drop_bad_facts, read_archive_line
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.exceptions import ArchiveTooLargeError, PaprikaExtractionError
from recipeparser.io.readers import RecipeReader
from recipeparser.io.readers._archive import MAX_EXPANDED_BYTES, KeptText, check_expanded, load_entry, open_zip
from recipeparser.io.readers._pictures import PictureBudget
from recipeparser.io.readers._recipe_text import UNTITLED, recipe_text

log = logging.getLogger(__name__)

LABEL = "Paprika export"

# The most one entry may decompress to: its recipe JSON, embedded photo (base64) included. A
# library export has no size ceiling (it is a whole collection, not one item), so each entry is
# bounded instead; a 12-megapixel photo is about 7 MB of base64. An entry over it is skipped.
_MAX_ENTRY_BYTES = 50_000_000

_GZIP_MAGIC = bytes((0x1F, 0x8B))


def _read_capped(zf: zipfile.ZipFile, name: str) -> Optional[bytes]:
    """One entry's bytes, gunzipped when gzip, or None when it exceeds _MAX_ENTRY_BYTES.

    Neither the zip member nor its gzip layer is ever inflated past the cap, so a malformed or
    hostile archive cannot expand without bound.
    """
    with zf.open(name) as member:
        stored = member.read(_MAX_ENTRY_BYTES + 1)
    if len(stored) > _MAX_ENTRY_BYTES:
        return None
    if not stored.startswith(_GZIP_MAGIC):
        return stored  # some exporters write the JSON uncompressed
    inflater = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = inflater.decompress(stored, _MAX_ENTRY_BYTES + 1)
    if len(raw) > _MAX_ENTRY_BYTES or inflater.unconsumed_tail:
        return None
    return raw


_PHOTO_TYPES = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def _paprika_time(value: Any) -> Any:
    """
    A Paprika prep or cook time, with a time written as steps ("2 minutes (fry baris) + 4 minutes
    (fry onions)") rewritten as its total with the steps kept as the note (Cayenne Fix Roadmap
    F-688); parse_duration read only the first figure. Anything else is passed on as written.
    """
    if not isinstance(value, str):
        return value
    return summed_duration_text(value) or value


def _decode_photo(entry: Dict[str, Any]) -> tuple[Optional[bytes], str]:
    """Decode a Paprika entry's embedded photo.

    ``photo_data`` is base64 text, not bytes — assigning it straight to
    Chunk.image_bytes (typed bytes) is how 466 photographs became unusable. A
    photo that will not decode is dropped: a recipe without a picture, never a
    failed import.
    """
    raw = entry.get("photo_data")
    if not raw:
        return None, "image/jpeg"
    ext = str(entry.get("photo") or "").rsplit(".", 1)[-1].lower()
    content_type = _PHOTO_TYPES.get(ext, "image/jpeg")
    if isinstance(raw, bytes):
        return raw, content_type
    if isinstance(raw, str):
        try:
            # Some exporters wrap base64 at 76 columns (MIME-style); strip the
            # whitespace before validating so a wrapped photo is not dropped.
            return base64.b64decode("".join(raw.split()), validate=True), content_type
        except ValueError:  # binascii.Error, or a non-ASCII string
            pass
    log.warning("PaprikaReader: could not decode photo_data for %r — continuing without it.", entry.get("name"))
    return None, content_type


def _valid_embedding(value: Any) -> bool:
    """True for a list of exactly 1536 finite numbers (bools excluded)."""
    return (
        isinstance(value, list)
        and len(value) == 1536
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in value)
    )


def _unreadable_cayenne_chunk(entry: Dict[str, Any]) -> Chunk:
    """The skipped line for an entry whose ``_cayenne_meta`` could not be read (D6)."""
    name = str(entry.get("name") or "").strip()
    return Chunk(
        text="",
        input_type=InputType.PAPRIKA_CAYENNE,
        pre_parsed=None,
        skip_reason=f"{name or UNTITLED}: the Cayenne data in this entry could not be read",
        label=name or None,
    )


_UNREADABLE = "could not be read"


@dataclass(frozen=True)
class _UnreadableEntry:
    """An archive member that could not be decoded into a recipe entry, and why."""

    member: str
    reason: str

    def chunk(self) -> Chunk:
        """The skipped line ("What was missed") for this member, named after its file (D6)."""
        label = self.member.rsplit("/", 1)[-1]
        if label.lower().endswith(".paprikarecipe"):
            label = label[: -len(".paprikarecipe")]
        return Chunk(
            text="",
            input_type=InputType.PAPRIKA_LEGACY,
            skip_reason=f"{label}: {self.reason}",
            label=label or None,
        )


class PaprikaReader(RecipeReader):
    """
    Reads a .paprikarecipes ZIP archive and returns the decoded recipe entries.

    Each entry is a plain Python dict representing one Paprika recipe JSON
    object. The ``_cayenne_meta`` key, if present, contains the full
    CayenneRecipe JSON (including the 1536-dim embedding) as a nested dict.
    """

    def read(self, source: str) -> List[Chunk]:
        """
        Implement the RecipeReader ABC.

        Reads a .paprikarecipes archive and converts each entry into a Chunk:

        - Entries WITH ``_cayenne_meta`` that deserialize as ``CayenneRecipe`` →
          ``InputType.PAPRIKA_CAYENNE``
          - ``pre_parsed`` is populated from the meta dict
          - ``pre_parsed_embedding`` is extracted if present (enables $0 restore)
          - ``text`` is empty (not needed for the fast-path ASSEMBLE stage)
        - Entries WITH corrupt ``_cayenne_meta`` (validation error) → a skipped
          line: a ``PAPRIKA_CAYENNE`` chunk with ``skip_reason`` set and no
          ``pre_parsed``. It never reaches the AI pipeline (D6).
        - The embedding is kept only as a list of exactly 1536 finite floats.
        - Entries WITHOUT ``_cayenne_meta`` → ``InputType.PAPRIKA_LEGACY``
          - ``text`` is built from name + ingredients + directions
          - Full pipeline (EXTRACT → REFINE → CATEGORIZE → EMBED → ASSEMBLE)
        - Entries that cannot be read at all (corrupt, oversize, not a JSON
          object) → a skipped line named after the entry's file, so the import
          lists it under "What was missed" (D6).

        Args:
            source: File-system path to the .paprikarecipes ZIP archive.

        Returns:
            A list of Chunk objects, one per recipe entry.
        """
        chunks: List[Chunk] = []
        budget = PictureBudget("PaprikaReader")
        kept = KeptText()
        reread = 0  # second measures the archive held that its lines' words changed or opened

        # One entry at a time: each entry's JSON (and its base64 photo) is released once its
        # chunk is built, so a library of any size is never decoded all at once.
        for entry in self._archive_entries(source):
            if isinstance(entry, _UnreadableEntry):
                chunks.append(entry.chunk())
                continue
            meta = entry.get("_cayenne_meta")
            pre_parsed = None
            embedding: Optional[List[float]] = None

            if meta is not None:
                # Flow B — Cayenne Instant Restore (only if meta deserializes)
                # Lazy import to avoid circular dependency at module load time.
                from recipeparser.models import CayenneRecipe  # noqa: PLC0415

                # Extract the embedding separately before constructing the recipe
                # model. CayenneRecipe does not require an embedding field, so
                # this works whether or not the archive was exported with one.
                # IngestResponse *requires* embedding, so we use CayenneRecipe
                # here and carry the vector in pre_parsed_embedding instead.
                try:
                    if not isinstance(meta, dict):
                        raise TypeError(f"_cayenne_meta is a {type(meta).__name__}, not an object")
                    meta_copy = dict(meta)
                    embedding = meta_copy.pop("embedding", None)
                    lines = meta_copy.get("structured_ingredients")
                    changed = 0
                    if isinstance(lines, list):
                        mapped = [read_archive_line(x) if isinstance(x, dict) else (x, False) for x in lines]
                        lines = [x for x, _ in mapped]
                        changed = sum(moved for _, moved in mapped)
                        meta_copy["structured_ingredients"] = lines
                    steps = meta_copy.get("tokenized_directions")
                    if isinstance(steps, list) and all(isinstance(x, dict) for x in steps):
                        meta_copy["tokenized_directions"] = [read_archive_direction(x) for x in steps]
                    pre_parsed = CayenneRecipe(**meta_copy)
                    # It parsed, so every line read was an object, and the model keeps their order.
                    for line, read in zip(pre_parsed.structured_ingredients, lines or [], strict=True):
                        drop_bad_facts(line, read)
                    reread += changed
                except (ValueError, TypeError) as exc:  # pydantic ValidationError is a ValueError
                    log.warning(
                        "PaprikaReader: could not deserialize _cayenne_meta for %r: %s — "
                        "skipping the entry.",
                        entry.get("name"),
                        exc,
                    )
                    chunks.append(_unreadable_cayenne_chunk(entry))
                    continue

                if not _valid_embedding(embedding):
                    embedding = None

            if pre_parsed is not None:
                photo_bytes, photo_type = _decode_photo(entry)
                if photo_bytes and not budget.admit(len(photo_bytes), str(entry.get("name"))):
                    photo_bytes = None
                chunks.append(
                    Chunk(
                        text="",
                        input_type=InputType.PAPRIKA_CAYENNE,
                        pre_parsed=pre_parsed,
                        pre_parsed_embedding=embedding,
                        image_bytes=photo_bytes,
                        image_content_type=photo_type,
                        label=entry.get("name") or None,
                    )
                )
            else:
                # Flow A — Legacy Paprika → full pipeline (no _cayenne_meta;
                # an unreadable one was skipped above).
                name = entry.get("name", "")
                ingredients = entry.get("ingredients", "")
                directions = entry.get("directions", "")

                # Servings is free text in Paprika ("Serves 4", "8 to 12", "1 or 2
                # loaves"), so it goes to the extractor as a line of the recipe, as it
                # does for a book. core/servings.py classifies the extracted yield into
                # base_servings and servings_source; the model's estimate is the last resort.
                servings = str(entry.get("servings") or "").strip()
                text = recipe_text(name, ingredients, directions, facts=(("Servings", servings),))

                photo_bytes, photo_type = _decode_photo(entry)
                if photo_bytes and not budget.admit(len(photo_bytes), str(entry.get("name"))):
                    photo_bytes = None
                # Only when there is no embedded photo: the pipeline uploads bytes in
                # preference, and the uploaded copy is the one the recipe should carry.
                image_url = None
                if photo_bytes is None:
                    image_url = str(entry.get("image_url") or "").strip() or None

                entry_source = str(entry.get("source") or "").strip()
                entry_url = str(entry.get("source_url") or "").strip() or None
                citation = source_citation(entry_source or None, entry_url)

                chunks.append(
                    Chunk(
                        text=text,
                        input_type=InputType.PAPRIKA_LEGACY,
                        source_url=entry_url,
                        citation=citation,
                        image_url=image_url,
                        image_bytes=photo_bytes,
                        image_content_type=photo_type,
                        label=name or None,
                        meta=SourceMeta(
                            prep_time=_paprika_time(entry.get("prep_time")),
                            cook_time=_paprika_time(entry.get("cook_time")),
                            notes=entry.get("notes"),
                            rating=entry.get("rating"),
                            nutritional_info=entry.get("nutritional_info"),
                            description=entry.get("description"),
                            difficulty=entry.get("difficulty"),
                        ),
                    )
                )
            kept.add(chunks[-1])

        if reread:
            log.info("measure_facts: a restore re-read %d second measures from their words.", reread)  # never words
        if not chunks:
            raise PaprikaExtractionError("contains no recipes.")
        log.info(
            "PaprikaReader.read: produced %d chunks from %s", len(chunks), source
        )
        return chunks


    def read_entries(self, path: Union[str, Path]) -> List[Dict[str, Any]]:
        """Every recipe entry of a .paprikarecipes archive, as a list (see ``iter_entries``)."""
        entries = list(self.iter_entries(path))
        log.info("PaprikaReader: parsed %d entries from %s", len(entries), Path(path).name)
        return entries

    def iter_entries(self, path: Union[str, Path]) -> Iterator[Dict[str, Any]]:
        """
        Parse a .paprikarecipes archive and yield its readable recipe entries one at a time.

        Each yielded dict is the decoded JSON of one .paprikarecipe entry. An entry that
        cannot be read is logged and left out; ``read()`` reports it as a skipped line
        instead (``_archive_entries``).

        Raises:
            PaprikaExtractionError: If the file is not a valid ZIP archive.
        """
        for item in self._archive_entries(path):
            if isinstance(item, dict):
                yield item

    def _archive_entries(self, path: Union[str, Path]) -> Iterator[Union[Dict[str, Any], _UnreadableEntry]]:
        """Each .paprikarecipe entry of the archive: its decoded dict, or why it could not be read."""
        path = Path(path)
        if not zipfile.is_zipfile(path):
            raise PaprikaExtractionError(f"is not a {LABEL}: not a ZIP archive.")

        expanded = 0
        with open_zip(path) as zf:
            check_expanded(zf)
            for name in zf.namelist():
                if not name.lower().endswith(".paprikarecipe"):
                    log.debug("Skipping non-recipe entry: %s", name)
                    continue

                try:
                    raw_json = _read_capped(zf, name)
                except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
                    # corrupt (bad CRC, zlib.error), truncated, unsupported compression, encrypted
                    log.warning("Skipping entry %r — could not be opened: %s", name, exc)
                    yield _UnreadableEntry(name, _UNREADABLE)
                    continue
                if raw_json is None:
                    log.warning(
                        "Skipping entry %r — larger than %d MB decompressed.",
                        name, _MAX_ENTRY_BYTES // 1_000_000,
                    )
                    yield _UnreadableEntry(name, f"larger than {_MAX_ENTRY_BYTES // 1_000_000} MB decompressed")
                    continue
                # The members' own sizes are bounded above; this bounds what their gzip layers add.
                expanded += len(raw_json)
                if expanded > MAX_EXPANDED_BYTES:
                    raise ArchiveTooLargeError(f"unpacks to more than {MAX_EXPANDED_BYTES // 1_000_000} MB.")
                try:
                    entry = load_entry(raw_json)
                except ValueError as exc:  # not JSON, not Unicode, or too many values
                    log.warning("Skipping entry %r — JSON decode error: %s", name, exc)
                    yield _UnreadableEntry(name, _UNREADABLE)
                    continue
                if not isinstance(entry, dict):
                    log.warning("Skipping entry %r — its JSON is a %s, not a recipe object", name, type(entry).__name__)
                    yield _UnreadableEntry(name, _UNREADABLE)
                    continue

                # If _cayenne_meta is a JSON string, decode it to a dict now
                # so callers always receive a consistent nested-dict shape.
                meta = entry.get("_cayenne_meta")
                if isinstance(meta, str):
                    try:
                        entry["_cayenne_meta"] = load_entry(meta.encode("utf-8", "surrogatepass"))
                    except ValueError as exc:
                        log.warning(
                            "Entry %r has _cayenne_meta but it is not valid JSON: %s",
                            name,
                            exc,
                        )
                        # Keep the unreadable value: read() turns the entry into
                        # a skipped line (D6), never a legacy AI-pipeline chunk.

                log.debug(
                    "Parsed entry %r: name=%r cayenne=%s",
                    name,
                    entry.get("name"),
                    "_cayenne_meta" in entry,
                )
                yield entry
