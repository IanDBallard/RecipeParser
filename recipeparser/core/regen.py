"""
recipeparser/core/regen.py — pure helpers for regenerating derived recipe data.

Spec 5.2: no I/O here.  The adapter (recipeparser/adapters/regen_worker.py)
reads rows, calls these, and writes results.

No imports from recipeparser.io or recipeparser.adapters are permitted here.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.count_tokens import scalable_counts
from recipeparser.core.db_text import storable_text
from recipeparser.core.fat_tokens import TOKEN_RE, is_pan_id, strip_fat_tokens
from recipeparser.core.measure_facts import carry_facts, due, dump_lines
from recipeparser.core.pans import check_pan_tokens
from recipeparser.core.yields import check_yield
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection

__all__ = ["raw_lines_from_derived", "raw_body_column", "build_extraction", "build_update"]

log = logging.getLogger(__name__)


def raw_lines_from_derived(
    structured: List[StructuredIngredient],
    tokenized: List[TokenizedDirection],
) -> Tuple[List[str], List[str]]:
    """Raw ingredient lines and direction steps recovered from derived data (spec 5.7)."""
    lines = [ing.fallback_string for ing in structured]
    steps = [strip_fat_tokens(step.text) for step in tokenized]
    return lines, steps


def raw_body_column(row: Mapping[str, Any], column: str) -> List[str]:
    """
    One raw body column (``ingredient_lines`` / ``direction_steps``) as strings.

    Missing or null is an empty list; anything else that is not a list is a hard
    error.  A double-encoded jsonb column arrives as a ``str``, and iterating a
    ``str`` yields characters: REFINE would receive forty single-character
    "ingredients", succeed, and the worker would write that garbage back as
    derived data under the body_rev guard — silent corruption with no error and
    no attempt counter.  This is not hypothetical; ``io/writers/supabase.py``
    records that all 786 rows in the live library once carried exactly this
    double-encoding on ``structured_ingredients``, unnoticed because the client
    compensated for it.  Raising sends the row to ``derived_error`` via the
    ``regen_failed`` RPC, where the attempt cap stops it after three tries.
    """
    value = row.get(column)
    if value is None:
        return []
    if not isinstance(value, list):
        raise TypeError(
            "build_extraction(): {} must be a list, got {} ({:.60}) — the column "
            "is probably double-encoded jsonb.".format(column, type(value).__name__, repr(value))
        )
    return [str(s) for s in value]


def build_extraction(row: Mapping[str, Any]) -> RecipeExtraction:
    """
    A REFINE input from a claimed recipes row (spec 5.4).

    A null (or absent) body column is refused here rather than read as ``[]``
    (Fix Roadmap F-005). Read as empty, REFINE got nothing, succeeded, and the
    worker wrote empty derived ingredients back as fresh — the recipe lost its
    ingredients with no error. An empty list is a real body (the cook deleted
    every line); a null is not. Both columns are ``NOT NULL DEFAULT '[]'`` and
    every pre-existing row was backfilled from its derived data when they were
    added (Cayenne migration 013), so no row written through the schema can be
    null — one that is came from somewhere this code does not understand.
    Falling back to ``raw_lines_from_derived`` is not open to us either: the
    claim RPC returns only the raw columns. So it fails, the worker records it
    through ``regen_failed``, and the attempt cap stops it after three tries
    with the reason in ``derived_error``.

    ``raw_body_column`` keeps its null-as-empty reading because the recategorise
    prompt shares it, and there an empty body only makes a weaker prompt.

    Raises:
        ValueError: if ``ingredient_lines`` or ``direction_steps`` is null or absent.
        TypeError: if ``ingredient_lines`` or ``direction_steps`` is present but
            is not a list — see ``raw_body_column``.
    """
    for column in ("ingredient_lines", "direction_steps"):
        if row.get(column) is None:
            raise ValueError(
                "build_extraction(): {} is null — refusing to regenerate the recipe "
                "from an empty body.".format(column)
            )
    return RecipeExtraction(
        name=str(row.get("title") or ""),
        ingredients=raw_body_column(row, "ingredient_lines"),
        directions=raw_body_column(row, "direction_steps"),
    )


def _fold(text: str) -> str:
    return " ".join(text.lower().split())


def _checked_against(refinement: CayenneRefinement) -> Optional[Dict[str, Any]]:
    """REFINE's yield re-checked when the cook's tins are written back. The check reads no tins (D97), so a
    component keeps its kind (Cayenne fits a size when it has no tin or area). A failed check costs the
    yield."""
    if refinement.yield_spec is None:
        return refinement.yield_checked
    try:
        checked, warnings = check_yield(refinement.yield_spec, refinement.structured_ingredients)
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: any failure here is the field's, not the regeneration's
        log.warning("regen: '%s': yield check failed (%r); no yield_spec", refinement.title, exc)
        return None
    for line in warnings:
        log.warning("regen: '%s': %s", refinement.title, line)
    return checked


def _yield_to_write(checked: Optional[Dict[str, Any]], current: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The yield_spec a regeneration writes (Cayenne yield kinds P6). See ``build_update``."""
    if not isinstance(current, dict) or current.get("edited") is not True:
        return checked
    refined = (checked or {}).get("container") or {}
    kept = dict(current)
    cooks_container = current.get("container")
    if isinstance(cooks_container, dict):
        kept["container"] = {
            **cooks_container,
            "component_lines": list(refined.get("component_lines") or []),
            "topping_lines": list(refined.get("topping_lines") or []),
        }
    return kept


def build_update(
    refinement: CayenneRefinement,
    embedding: List[float],
    read_rev: int,
    current_pans: Optional[List[Any]] = None,
    yields: Optional[Set[int]] = None,
    current_yield: Optional[Dict[str, Any]] = None,
    stored_lines: Sequence[Mapping[str, Any]] = (),
) -> Dict[str, Any]:
    """
    The conditional write-back payload (spec 5.5).  Title, base_servings and
    grid_categories are deliberately absent: they are user-owned after ingest.
    amount_overrides is emptied because the new structured entries already
    reflect the rewritten lines. The detected system is derived data, so an edit refreshes it (D5).

    Tins, bake type and step are derived data like the detected system, with one exception
    (pan-aware scaling, parser contract): a tin the cook edited is theirs, so when any current tin
    is edited the cook's tins are written back unchanged and REFINE's pan tokens for other ids unwrap.
    Accepted race, not guarded: a pans edit the cook has made that has not synced when regen reads
    can be overwritten.

    The yield is derived data with the same exception (Cayenne yield kinds P6): when the row's current
    yield_spec is `edited`, the cook's kind, container pills (pastry, base, sides, top, thickness), area
    and pieces are written back unchanged and only component_lines and topping_lines are REFINE's, since
    ingredient ids are re-minted by position on every regeneration; otherwise REFINE's checked yield is
    written (None when it gave none). When the cook's tins are written back (any tin edited), REFINE's
    yield is re-checked against those tins, so a component keeps its kind
    (Cayenne fits a size when there is no tin or area) and the check runs against the tins the row will hold.
    Accepted race, not guarded, for the yield too: a yield edit the cook has made that has not synced
    when regen reads leaves `current_yield` without the cook's edit, and REFINE's yield overwrites it.
    `current_yield` is None only when the stored yield_spec is not a dict; a failed read fails the
    regeneration.

    The row's stored lines (``stored_lines``) keep what was learned about their food: a fresh line that
    matches a stored one (``carry_facts``) is written with that line's facts and state, and ``facts_due``
    queues only the lines left without. Without stored lines every line is queued, as before.
    Accepted race, not guarded: a facts write between the worker's read of the row and this update is
    overwritten by the read's carried facts; the line is the same, so at most it is asked again.

    Raises:
        MeasureFactsError: a line ``dump_lines`` refuses; the worker records it through ``regen_failed``.
    """
    edited = bool(current_pans) and any(isinstance(p, dict) and p.get("edited") is True for p in current_pans or [])
    directions = refinement.tokenized_directions
    pans: List[Any] = [p.model_dump() for p in refinement.pans]
    if edited:
        pans = list(current_pans or [])
        # A tombstone (Cayenne F-291: a tin the cook removed, removed: true) is written back but is not a kept tin.
        live = [
            p for p in pans if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("removed") is not True
        ]
        keep = {p["id"] for p in live}
        # The stripped text is the source: a kept token survives when its words are in the recipe's own text.
        directions, _ = check_pan_tokens(directions, keep, strip_fat_tokens("\n".join(d.text for d in directions)))
        # R-F: REFINE may renumber tins, so a kept id must also still name this tin: its words sit in the cook's raw.
        raws = {
            p["id"]: _fold(str(p.get("raw") or ""))
            for p in live
        }

        def same_tin(m: "re.Match[str]") -> str:
            if is_pan_id(m.group(1)) and _fold(m.group(2)) not in raws.get(m.group(1), ""):
                return m.group(2)
            return m.group(0)

        directions = [d.model_copy(update={"text": TOKEN_RE.sub(same_tin, d.text)}) for d in directions]
    # The counts the method writes scale (Cayenne scaling text audit): yield counts against the row's
    # own yield, which the worker reads; where the servings give none, only the ingredient counts.
    directions = scalable_counts(directions, refinement.structured_ingredients, yields or set())
    # The recipe's language does not reach regeneration yet: its lines are read under the base language.
    carried = carry_facts(refinement.structured_ingredients, stored_lines, Convention(DEFAULT_BASE_LANGUAGE, None))
    # REFINE's text can carry a character the database cannot hold, which would fail the write-back (Cayenne F-1101).
    return storable_text({
        "structured_ingredients": dump_lines(carried),
        "tokenized_directions": [d.model_dump() for d in directions],
        "embedding": list(embedding),
        "derived_rev": read_rev,
        "amount_overrides": {},
        "derived_error": None,
        "derived_attempts": 0,
        "claimed_at": None,
        # REFINE answers no measure fact: lines that kept none are queued; a claim on the old lines is void.
        "facts_due": due(carried),
        "facts_claimed_at": None,
        "source_uom_system_detected": refinement.source_uom_system_detected,
        "source_uom_system_evidence": refinement.source_uom_system_evidence,
        # REFINE's Used as answer (Cayenne Used as design); the cook's used_as is the editor's alone.
        "used_as_detected": refinement.used_as_detected,
        "pans": pans,
        "bake_type": refinement.bake_type,
        "bake_step": refinement.bake_step,
        "yield_spec": _yield_to_write(
            _checked_against(refinement) if edited else refinement.yield_checked, current_yield
        ),
    })
