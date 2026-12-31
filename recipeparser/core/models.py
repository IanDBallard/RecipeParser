"""
core/models.py — Shared data models for the hexagonal pipeline.

This module defines the Chunk dataclass and InputType enum that form the
contract between I/O readers and the RecipePipeline orchestrator.

Design rule: this module imports ONLY from stdlib, recipeparser.models and
recipeparser.core.citation (core→core is allowed). It must never import from
recipeparser.io or recipeparser.adapters.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Dict, List, NamedTuple, Optional, Tuple

from recipeparser.core.citation import Citation
from recipeparser.core.picture_loss import LostPicture
from recipeparser.core.video import StatedVideo

if TYPE_CHECKING:
    # Avoid circular imports at runtime; only used for type hints.
    from recipeparser.core.chunk_recipes import ChunkRecipes
    from recipeparser.models import CayenneRecipe


class StatedIngredients(NamedTuple):
    """The ingredient lines a web page states in its JSON-LD for one recipe, as it writes them."""

    name: str
    lines: Tuple[str, ...]


class InputType(Enum):
    """Identifies the origin of a Chunk so the pipeline can route it correctly."""

    URL = "URL"
    """A single web page fetched via r.jina.ai."""

    PDF = "PDF"
    """One page-group chunk from a PDF document."""

    EPUB = "EPUB"
    """One chapter chunk from an EPUB document."""

    IMAGE = "IMAGE"
    """One photograph of a recipe, transcribed by vision OCR; routed like a book chunk."""

    PAPRIKA_LEGACY = "PAPRIKA_LEGACY"
    """A Paprika recipe entry with no _cayenne_meta key — requires full pipeline."""

    PAPRIKA_CAYENNE = "PAPRIKA_CAYENNE"
    """A Paprika recipe entry with a valid _cayenne_meta key — fast-path restore."""

    MELA = "MELA"
    """One recipe from a Mela export (.melarecipes or .melarecipe) — requires full pipeline."""

    RECIPE_KEEPER = "RECIPE_KEEPER"
    """One recipe from a Recipe Keeper export (.zip) — requires full pipeline."""

    PLAN_TO_EAT = "PLAN_TO_EAT"
    """One recipe from a Plan to Eat export (.csv) — requires full pipeline."""

    JSON_LD = "JSON_LD"
    """One schema.org Recipe from a JSON-LD file (.json or .jsonld) — requires full pipeline."""

    COPY_ME_THAT = "COPY_ME_THAT"
    """One recipe from a Copy Me That export (.zip) — requires full pipeline."""

    CROUTON = "CROUTON"
    """One recipe from a Crouton export (.crumb or a .zip of them) — requires full pipeline."""

    @property
    def plain_text(self) -> bool:
        """True when the chunk is plain typed text, so the extractor reads it in plain-text mode.

        A new format's spec decides whether its type is plain text (§5.2).
        """
        return self in (
            InputType.PAPRIKA_LEGACY,
            InputType.MELA,
            InputType.RECIPE_KEEPER,
            InputType.PLAN_TO_EAT,
            InputType.JSON_LD,
            InputType.COPY_ME_THAT,
            InputType.CROUTON,
        )


@dataclass
class SourceMeta:
    """
    Fields a source supplies directly, rather than the extractor inferring them.

    A Paprika entry fills these in: its JSON carries the recipe's own prep and
    cook times, notes, rating and the rest (its source reaches the citation
    instead, through ``Chunk.citation``), all of which the text
    blob handed to the extractor throws away.  The URL path fills ``description``
    from the page's own meta description (see ``adapters/page_fetch.fetch_page_meta``), which is
    the page's own statement rather than the model's reading of the text.  A
    value here is authoritative and beats the extracted one (see ``assemble()``).

    Normalisation happens once, here, so every construction site gets it.  Paprika
    writes ``""`` for a field the recipe never filled in and ``0`` for an unrated
    recipe; both mean absent, and both become ``None``.  A stored ``0`` would read
    as a real zero-star rating to every client downstream.
    """

    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    notes: Optional[str] = None
    rating: Optional[int] = None
    nutritional_info: Optional[str] = None
    description: Optional[str] = None
    difficulty: Optional[str] = None
    # A page's stated total (its JSON-LD totalTime, Cayenne F-877): feeds the cook span when no cook
    # time is known, as assemble()'s total_time does; never the cook_time text column.
    total_time: Optional[str] = None
    # The source's one video (video links design R1, R2), and the name of the Recipe that says whose
    # it is when one page yields several recipes (R7).
    video: Optional[StatedVideo] = None
    recipe_name: Optional[str] = None

    def __post_init__(self) -> None:
        for name in (
            "prep_time",
            "cook_time",
            "notes",
            "nutritional_info",
            "description",
            "difficulty",
            "total_time",
        ):
            value = getattr(self, name)
            if value is None:
                continue
            stripped = str(value).strip()
            setattr(self, name, stripped or None)

        try:
            rating = int(self.rating) if self.rating is not None else None
        except (TypeError, ValueError):
            rating = None
        self.rating = rating or None


@dataclass(frozen=True)
class RestoreFields:
    """What a Cayenne export carries that a normal ingest never sets (_cayenne_meta v2)."""

    is_favourite: bool = False
    source_uom_system: Optional[str] = None
    roles: Optional[Tuple[str, ...]] = None  # None: the archive states none
    image_source: Optional[str] = None
    stale: bool = False
    # An import's own lists (Recipe Keeper collections): one-level paths below the account's
    # Lists root, made and linked when the recipe is written (Recipe Keeper import design 5.3).
    list_paths: Tuple[Tuple[str, ...], ...] = ()


@dataclass
class Chunk:
    """
    A single unit of work for the RecipePipeline.

    Readers produce List[Chunk]; the pipeline consumes them.  The ``input_type``
    field drives stage routing (see §4.2 of PIPELINE_REFACTOR.md).

    Fields
    ------
    text:
        Raw text for the EXTRACT stage.  May be empty for PAPRIKA_CAYENNE
        chunks where ``pre_parsed`` is set.
    input_type:
        Determines which pipeline stages are executed for this chunk.
    source_url:
        Provenance URL (used to populate CayenneRecipe.source_url).
    image_url:
        Pre-resolved public image URL, if any (e.g. Supabase Storage URL
        already uploaded by the reader).
    image_bytes:
        Raw image bytes for Paprika entries that carry an embedded photo.
        The pipeline uploads these to Supabase Storage before calling the
        ASSEMBLE stage.
    image_content_type:
        MIME type of ``image_bytes``, taken from the source's own filename
        where it gives one.
    images:
        The photographs a book chunk's text marks with ``[IMAGE: filename]``
        (or ``[HERO IMAGE: filename]``), keyed by that filename. The model
        names its pick in ``photo_filename``; the pipeline takes the bytes
        from here. Empty for every source that is not a book.
    pre_parsed:
        The ``CayenneRecipe`` parsed from a Cayenne export's ``_cayenne_meta``.
        Set only for PAPRIKA_CAYENNE chunks.  When present, the pipeline
        skips EXTRACT, REFINE, and CATEGORIZE entirely.
    pre_parsed_embedding:
        The 1536-dim embedding stored in ``_cayenne_meta``.  When present
        alongside ``pre_parsed``, the pipeline also skips EMBED — achieving
        $0 cost for Cayenne-native restores.
    label:
        Human-readable identifier for this chunk, used to name it if it is
        dropped.  A Paprika entry's name, an EPUB chapter title, a PDF page
        range — whatever the source actually provides.  None when the source
        names nothing: what a book chunk contained is unknown until extraction
        succeeds, and a dropped chunk is one where it did not.  No stage reads
        this field; it exists for reporting.
    meta:
        Fields the source stated for itself rather than the extractor inferring
        them.  Set by ``PaprikaReader``; None for every other reader, whose
        sources carry no such metadata.
    skip_reason:
        Set by a reader for an entry it could not turn into a chunk worth running
        (a Cayenne entry whose ``_cayenne_meta`` failed validation). The pipeline
        runs no stage for it and reports the reason as a skipped line.
    restore:
        Row fields a library carries that no stage derives — today an imported
        Favourite (Mela). Handed to ``assemble(restore=…)`` on the full pipeline;
        the Cayenne fast paths take theirs from ``pre_parsed`` instead.
    citation:
        What the reader knows about where the recipe came from: a book's
        metadata, a URL's host, a Paprika entry's source. None when only the
        text can say (pasted text), in which case assemble() takes the model's
        stated source. Books no longer put "Title — Author" in source_url.
    settled_picture_loss:
        Set by the pipeline when a restore's bucket picture was lost and its old
        address dropped: a second pass over the chunk cannot copy it again, but
        its recipe still goes without it, so that attempt notes the same loss
        (Cayenne F-1081). None for every chunk that lost no such picture.
    stated_language:
        The language the source states for itself, as an ISO 639-1 code: a page's
        ``<html lang>`` or its Recipe's ``inLanguage``, an EPUB's ``dc:language``, a
        JSON-LD file's ``inLanguage`` (foreign-language recipes D1). It wins over
        detection (D3). None when the source states none; detection then decides.
    stated_region:
        The region the source states with that language (``de-CH`` gives ``CH``), as
        ISO 3166-1 alpha-2. None when it states none, and always None without a
        stated language.
    second_text:
        A web page's own text: the whole recipes it states in its JSON-LD, else its
        visible text. ``chunk_recipes`` reads it only when ``text`` gave a recipe without
        a method, or none: the page reader can drop a page's steps, or bring back only its
        cookie notice, without a word. None when there is nothing more to read.
    stated_ingredients:
        The ingredient lines of each whole recipe a web page states in its JSON-LD. A recipe
        whose text came without some of them gets them back (``core/lost_ingredients.py``).
        Empty when the page states none.
    own:
        The stretch of ``text`` whose recipes this chunk gives, as (start, end), when the text is one of the
        overlapping parts of a longer one (``io/readers/parts.py``); the rest is its neighbours', there so that a
        recipe near a cut is read whole. None when all of the text is the chunk's.
    carried:
        What the read already took from this chunk's text (``chunk_recipes``). The
        pipeline uses it and does not extract again, on a second pass too, and never
        changes it. None when the read took nothing: the pipeline then extracts.
    """

    text: str
    input_type: InputType
    source_url: Optional[str] = None
    citation: Optional[Citation] = None
    image_url: Optional[str] = None
    image_bytes: Optional[bytes] = None
    image_content_type: str = "image/jpeg"
    images: Dict[str, bytes] = field(default_factory=dict)
    pre_parsed: Optional["CayenneRecipe"] = None
    pre_parsed_embedding: Optional[List[float]] = field(default=None)
    label: Optional[str] = None
    meta: Optional[SourceMeta] = None
    skip_reason: Optional[str] = None
    second_text: Optional[str] = None
    stated_ingredients: Tuple[StatedIngredients, ...] = ()
    restore: Optional[RestoreFields] = None
    settled_picture_loss: Optional[LostPicture] = None
    stated_language: Optional[str] = None
    stated_region: Optional[str] = None
    own: Optional[Tuple[int, int]] = None
    carried: Optional["ChunkRecipes"] = None
