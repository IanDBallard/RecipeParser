"""Every column ``_recipe_row`` writes has one disposition (foreign-language recipes D2).

Cayenne's ``recipe_text_columns()`` names the ten source-text columns and the two arrival-text ones, and
``write_recipe`` copies those twelve into the recipe's original. A column added to the row later must be
placed here before it ships: it fails this test until it has a disposition, so nobody forgets to ask
whether it is text the original must keep.
"""
from __future__ import annotations

from recipeparser.io.writers.supabase import _recipe_row
from recipeparser.models import ARRIVAL_TEXT_COLUMNS, SOURCE_TEXT_COLUMNS, RecipeOriginal
from tests.unit.writers.test_supabase_row import _recipe

SOURCE = "source"      # kept in the original, translated in a delivery
ARRIVAL = "arrival"    # kept in the original; no delivery writes it
DERIVED = "derived"    # rewritten by regeneration after the text changes
CITATION = "citation"  # names, kept as written
VALUES = "values"      # copied as they are, and bookkeeping

DISPOSITIONS = {
    "title": SOURCE,
    "ingredient_lines": SOURCE,
    "direction_steps": SOURCE,
    "notes": SOURCE,
    "description": SOURCE,
    "prep_note": SOURCE,
    "cook_note": SOURCE,
    "servings_note": SOURCE,
    "nutritional_info": SOURCE,
    "difficulty": SOURCE,
    "prep_time": ARRIVAL,
    "cook_time": ARRIVAL,
    "structured_ingredients": DERIVED,
    "tokenized_directions": DERIVED,
    "embedding": DERIVED,
    "facts_due": DERIVED,
    "yield_spec": DERIVED,
    "used_as_detected": DERIVED,
    "pans": DERIVED,
    "bake_type": DERIVED,
    "bake_step": DERIVED,
    "source_uom_system_detected": DERIVED,
    "source_uom_system_evidence": DERIVED,
    "source": CITATION,
    "source_title": CITATION,
    "source_author": CITATION,
    "id": VALUES,
    "user_id": VALUES,
    "ingestion_job_id": VALUES,
    "base_servings": VALUES,
    "servings_source": VALUES,
    "source_url": VALUES,
    "image_url": VALUES,
    "rating": VALUES,
    "source_kind": VALUES,
    "source_key": VALUES,
    "is_favourite": VALUES,
    "source_uom_system": VALUES,
    "used_as": VALUES,
    "image_source": VALUES,
    "body_rev": VALUES,
    "derived_rev": VALUES,
    "amount_overrides": VALUES,
    "prep_min_minutes": VALUES,
    "prep_max_minutes": VALUES,
    "cook_min_minutes": VALUES,
    "cook_max_minutes": VALUES,
    "servings_min": VALUES,
    "servings_max": VALUES,
}


def test_every_column_the_row_writes_has_exactly_one_disposition():
    keys = set(_recipe_row(_recipe(), "u1", "r1"))
    assert keys == set(DISPOSITIONS), (
        f"no disposition: {sorted(keys - set(DISPOSITIONS))}; named but not written: {sorted(set(DISPOSITIONS) - keys)}"
    )


def test_the_source_and_arrival_text_columns_are_the_ones_the_original_keeps():
    assert [k for k, d in DISPOSITIONS.items() if d == SOURCE] == [
        "title", "ingredient_lines", "direction_steps", "notes", "description",
        "prep_note", "cook_note", "servings_note", "nutritional_info", "difficulty",
    ]
    assert [k for k, d in DISPOSITIONS.items() if d == ARRIVAL] == ["prep_time", "cook_time"]


def test_the_row_never_holds_what_the_function_takes_as_an_argument():
    # write_recipe raises when p_row names one of these; they travel as arguments (D1).
    assert not {"language", "source_region", "source_region_from"} & set(_recipe_row(_recipe(), "u1", "r1"))


def test_the_originals_text_fields_are_exactly_the_source_and_arrival_columns():
    # RecipeOriginal is an archived recipe_originals row (D12); its text is the table's twelve text columns, in order.
    state = {"language", "kind", "delivered_hash", "delivery", "delivery_error"}
    text = [f for f in RecipeOriginal.model_fields if f not in state]
    assert text == [k for k, d in DISPOSITIONS.items() if d in (SOURCE, ARRIVAL)]
    assert list(SOURCE_TEXT_COLUMNS) == [k for k, d in DISPOSITIONS.items() if d == SOURCE]
    assert list(ARRIVAL_TEXT_COLUMNS) == [k for k, d in DISPOSITIONS.items() if d == ARRIVAL]
