"""
recipeparser/core/stages/assemble.py — ASSEMBLE stage.

Pure function that combines the outputs of REFINE, EMBED, and CATEGORIZE
into a final IngestResponse.  Makes zero API calls.

No imports from recipeparser.io or recipeparser.adapters are permitted here.
"""
import logging
from typing import Any, Dict, List, Mapping, Optional, Tuple

from recipeparser.core.citation import Citation, clean_source_url
from recipeparser.core.count_tokens import scalable_counts, yield_numbers
from recipeparser.core.durations import Span
from recipeparser.core.foreign_spans import english_yield, read_time, span_columns
from recipeparser.core.language import settled_system, source_region
from recipeparser.core.models import RestoreFields, SourceMeta
from recipeparser.core.regen import raw_lines_from_derived
from recipeparser.core.servings import Servings, servings_for_recipe
from recipeparser.core.video import settled_video
from recipeparser.models import CayenneRefinement, IngestResponse, RecipeOriginal

log = logging.getLogger(__name__)


def assemble(
    recipe: CayenneRefinement,
    embedding: List[float],
    source_url: Optional[str],
    image_url: Optional[str],
    grid_categories: Dict[str, List[str]],
    prep_time: Optional[str] = None,
    cook_time: Optional[str] = None,
    meta: Optional[SourceMeta] = None,
    ingredient_lines: Optional[List[str]] = None,
    direction_steps: Optional[List[str]] = None,
    servings_text: Optional[str] = None,
    citation: Optional[Citation] = None,
    total_time: Optional[str] = None,
    description: Optional[str] = None,
    nutritional_info: Optional[str] = None,
    notes: Optional[str] = None,
    spans: Optional[Dict[str, Any]] = None,
    restore: Optional[RestoreFields] = None,
    *,
    language: str,
    stated_region: Optional[str],
    region: Optional[Tuple[Optional[str], Optional[str]]] = None,
    text: Optional[Mapping[str, Any]] = None,
    original: Optional[RecipeOriginal] = None,
) -> IngestResponse:
    """
    Assemble the final IngestResponse from stage outputs.

    This is a pure function — it performs no API calls and has no side effects.
    It combines the structured recipe data, embedding vector, and category
    assignments into the canonical output shape that writers (Supabase, ZIP,
    etc.) consume.

    The ``categories`` field on IngestResponse is populated as a flat list of
    tag strings derived from ``grid_categories`` values, for backward
    compatibility with consumers that expect a simple list.

    Args:
        recipe:          A ``CayenneRefinement`` from the REFINE stage.
        embedding:       A 1536-dim float list from the EMBED stage.
        source_url:      The original source URL (or None for file/text input).
        image_url:       The Supabase Storage URL of the hero image (or None).
        grid_categories: The validated axis→tags dict from the CATEGORIZE stage.
        prep_time:       Prep time string from the EXTRACT stage (or None).
        cook_time:       Cook time string from the EXTRACT stage (or None).
        meta:            Fields the source stated for itself. A value
                         here wins over the extracted one; a field absent from meta
                         falls back to the argument rather than blanking it.
        ingredient_lines: Raw ingredient lines from EXTRACT. When None or empty,
                          derived from the refinement's fallback strings.
        direction_steps:  Raw direction steps from EXTRACT. When None or empty,
                          derived from the tokenized text with tokens stripped.
        servings_text:    The extracted servings string ("4", "2-4"). Parsed into
                          servings_min/max/note; with the method, the tins and
                          REFINE's estimate it settles base_servings and
                          servings_source (core.servings.servings_for_recipe).
        citation:         What the reader and the model settled about the source
                          (core.citation.resolve_citation). Fills the four
                          citation columns and, when nothing else supplies
                          `source`, its display form.
        total_time:      The total the text stated, when it stated only a total.
                         Feeds the structured cook span when no cook time is
                         known; never the cook_time text column.
        description:     The headnote the extractor read. A source's own
                         statement (meta) wins over it.
        nutritional_info: The nutrition line the extractor read. As above.
        notes:            The author's notes or headnote the extractor read. A source's own
                          statement (meta) wins over it, as for description.
        spans:            The span columns (the nine span fields plus
                          base_servings and servings_source) as a Cayenne restore
                          settled them. When given they replace the
                          duration_columns() result and the servings composition.
        restore:          What a Cayenne export carries beyond a normal ingest
                          (favourite, chosen measures, picture origin, stale);
                          copied onto the response.
        language:         The chunk's language, stated or detected (core.language), ``und``
                          when undetermined.
        stated_region:    The region the source stated with its language, or None. With none,
                          ``source_region`` is the country the measuring system names: the
                          restore's chosen one, else the one REFINE detected (D1).
        region:           ``source_region`` and ``source_region_from`` as a restore's archive held
                          them with its language (core.language.restored_region), used as they
                          stand. None for every other recipe: then ``stated_region`` decides.
        text:             The ten source-text columns exactly as a restore's archive holds them, when
                          it carries an original. They replace whatever was derived or tidied: the
                          original's delivered_hash is a hash of them, and any change would make an
                          unchanged recipe a changed one, never to be translated again.
        original:         The archive's original, carried to the writer (write_recipe's p_archive).

    Returns:
        A fully-populated ``IngestResponse`` ready for persistence.
    """
    # Flatten grid_categories into a simple list of tag strings for the
    # legacy `categories` field (e.g. ["Italian", "Chicken"])
    flat_categories: List[str] = [
        tag
        for tags in grid_categories.values()
        for tag in tags
    ]

    # The source's own statement beats the extractor's reading of it. A field the
    # source left blank falls through to the extracted value rather than erasing it:
    # a Paprika entry with only a cook time must not cost us the prep time Gemini
    # found in the directions.
    if meta is not None:
        prep_time = meta.prep_time or prep_time
        cook_time = meta.cook_time or cook_time
        total_time = meta.total_time or total_time
        description = meta.description or description
        nutritional_info = meta.nutritional_info or nutritional_info
        notes = meta.notes or notes

    derived_lines, derived_steps = raw_lines_from_derived(
        recipe.structured_ingredients, recipe.tokenized_directions
    )
    lines = list(ingredient_lines) if ingredient_lines else derived_lines
    steps = list(direction_steps) if direction_steps else derived_steps
    # A page that states only a total ("Total Time 8 to 10 hours") gets that
    # as its cook span; the cook_time text stays what the page said for cook.
    # durations.py is untouched, so its rules stay those of the Cayenne twin.
    if spans is not None:
        cols = spans
    else:
        # The source may be in any of the translatable languages, and a translation reads no time or
        # yield again: core/foreign_spans.py.
        cook = read_time(cook_time) if cook_time else _cook_from_total(prep_time, total_time)
        cols = span_columns(read_time(prep_time), cook, servings_text, recipe.base_servings)
    # The recipe's own yield, then its tins, then REFINE's estimate (D44). The estimate is
    # recipe.base_servings, not cols["base_servings"]: for "Makes 1 cake" the latter is the 1.
    # A restore's spans already carry the pair, settled by the pipeline without the model.
    if spans is None:
        sv = servings_for_recipe(
            english_yield(servings_text), steps, recipe.pans, recipe.bake_type, recipe.base_servings
        )
    else:
        sv = Servings(cols["base_servings"], cols.get("servings_source"))
    directions = recipe.tokenized_directions
    if spans is None:
        # The counts the method writes scale (Cayenne scaling text audit 2026-10-24): against the
        # yield just settled. A restore keeps the archive's directions as exported.
        directions = scalable_counts(
            directions, recipe.structured_ingredients,
            yield_numbers(sv.base, cols["servings_min"], cols["servings_max"], cols["servings_note"]),
        )

    detected, evidence = recipe.source_uom_system_detected, recipe.source_uom_system_evidence
    if restore is None:  # an archive keeps the system it was exported with
        detected, evidence = settled_system(detected, evidence, language, stated_region)
    uom_system = (restore.source_uom_system if restore is not None else None) or detected

    region_code, region_from = region if region is not None else source_region(stated_region, uom_system)

    title = recipe.title
    difficulty = meta.difficulty if meta else None
    if text is not None:
        title, notes, description = text["title"], text["notes"], text["description"]
        nutritional_info, difficulty = text["nutritional_info"], text["difficulty"]
        lines, steps = list(text["ingredient_lines"]), list(text["direction_steps"])
        cols = {**cols, **{c: text[c] for c in ("prep_note", "cook_note", "servings_note")}}

    # Every import's link passes the one cleaning rule here (Cayenne F-1109): this is the only
    # IngestResponse built, so the main path and an archive restore are both cleaned. A video the page
    # itself plays takes this very address (video links design R1).
    page = clean_source_url(source_url)
    video_url, video_title = settled_video(meta.video if meta else None, page)

    result = IngestResponse(
        title=title,
        language=language,
        source_region=region_code,
        source_region_from=region_from,
        original=original,
        prep_time=prep_time,
        cook_time=cook_time,
        # Null stays null: the spec's parse failure, picked up by the next backfill. Never the
        # yield's servings_min, which for "1 cake" is the cake.
        base_servings=sv.base,
        servings_source=sv.source,
        source_url=page,
        video_url=video_url,
        video_title=video_title,
        image_url=image_url,
        categories=flat_categories,
        grid_categories=grid_categories,
        structured_ingredients=recipe.structured_ingredients,
        tokenized_directions=directions,
        embedding=embedding,
        # rating and difficulty come only from a Paprika entry: nothing infers them
        # from a book or a web page. description, nutritional_info and notes are the
        # source's statement where it made one, else the extractor's.
        # The four citation facts are the whole citation; `source` is never written (Cayenne F-1109).
        source_kind=citation.kind if citation else None,
        source_key=citation.key if citation else None,
        source_title=citation.title if citation else None,
        source_author=citation.author if citation else None,
        source_uom_system_detected=detected,
        source_uom_system_evidence=evidence,
        pans=recipe.pans,
        bake_type=recipe.bake_type,
        bake_step=recipe.bake_step,
        yield_spec=recipe.yield_checked,
        notes=notes,
        rating=meta.rating if meta else None,
        nutritional_info=nutritional_info,
        description=description,
        difficulty=difficulty,
        ingredient_lines=lines,
        direction_steps=steps,
        prep_min_minutes=cols["prep_min_minutes"],
        prep_max_minutes=cols["prep_max_minutes"],
        prep_note=cols["prep_note"],
        cook_min_minutes=cols["cook_min_minutes"],
        cook_max_minutes=cols["cook_max_minutes"],
        cook_note=cols["cook_note"],
        servings_min=cols["servings_min"],
        servings_max=cols["servings_max"],
        servings_note=cols["servings_note"],
        **({} if restore is None else dict(
            is_favourite=restore.is_favourite,
            source_uom_system=restore.source_uom_system,
            roles=None if restore.roles is None else list(restore.roles),
            image_source=restore.image_source,
            stale=restore.stale,
            list_paths=[list(p) for p in restore.list_paths],
        )),
    )

    log.info(
        "assemble(): '%s' → %d ingredients, %d steps, %d categories, %d-dim embedding.",
        result.title,
        len(result.structured_ingredients),
        len(result.tokenized_directions),
        len(result.categories),
        len(result.embedding),
    )
    return result


def _cook_from_total(prep_text: Optional[str], total_text: Optional[str]) -> Span:
    """
    The cook span a stated total gives when no cook time is known (Cayenne F-877).

    Cayenne adds prep and cook for its total, so with a single prep figure under a single total
    figure the cook span is the difference: "Prep 5 min, Total 35 min" cooks for 30, where the
    whole total read 40. Anything else (a range, a note, a total no longer than the prep) is
    the total itself, as before.
    """
    prep, total = read_time(prep_text), read_time(total_text)
    single = prep.min is not None and prep.min == prep.max and total.min is not None and total.min == total.max
    if single and total.note is None and total.min > prep.min:
        return Span(total.min - prep.min, total.min - prep.min, None)
    return total
