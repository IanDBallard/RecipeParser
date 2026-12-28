"""
The Cayenne side of the Paprika export contract, as the rows Cayenne stores.

Transcribed (asserted fields only) from Cayenne's
cayenne-web/tests/fixtures/paprika/contractRows.ts (plan A). The archive
tests/fixtures/cayenne-export-contract.paprikarecipes is the export of these
nine rows; a restore of it must give them back. JSON columns are written here
as the parsed values the row carries, not as JSON text. The rev counters are what
a restore writes: 0 and 0, or 1 and 0 for a row whose body is ahead of its derived data.
``roles`` is not a column: it is what the recipe's Role links say, restored as links.
"""
from typing import Any, Dict


def _ing(id, kind, line_index, name, amount, unit, fallback, state=None, **over):
    """A line as RecipeParser writes it. The archive's first three recipes are from before the measure
    facts and lack their keys; a restore writes each as null."""
    return {
        "id": id, "kind": kind, "amount": amount, "unit": unit, "name": name,
        "fallback_string": fallback, "line_index": line_index, "state": state,
        "also_amount": None, "also_unit": None, "also_each": None, "g_per_ml": None, "g_each": None,
        "measure_food": None, "measure_form": None, **over,
    }


def _pan(id, raw, **over):
    return {
        "id": id, "raw": raw, "count": 1, "shape": "round", "family": "round-cake",
        "dims_mm": {"d": 200}, "capacity_ml": None, "catalog_hint": None, "edited": False, **over,
    }


_NO_SPANS = {
    "prep_min_minutes": None, "prep_max_minutes": None, "prep_note": None,
    "cook_min_minutes": None, "cook_max_minutes": None, "cook_note": None,
    "servings_min": None, "servings_max": None, "servings_note": None,
    "servings_source": None,
    "yield_spec": None,
}

# The four citation facts; no row carries the free-text `source` (Cayenne F-1109).
_NO_CITATION = {"source_kind": None, "source_key": None, "source_title": None, "source_author": None}

# A recipe's video: one link and its title.
_NO_VIDEO = {"video_url": None, "video_title": None}

# What every row below states the same way.
_PLAIN: Dict[str, Any] = {
    **_NO_SPANS, **_NO_CITATION, **_NO_VIDEO,
    "base_servings": 8,
    "rating": None, "is_favourite": False,
    "source_uom_system": None, "source_uom_system_detected": None,
    "roles": [],
    "image_source": None,
    "pans": [],
    "embedding_length": 1536,
}

LEMON = {
    **_NO_SPANS, **_NO_CITATION,
    "title": "Lemon Drizzle Cake",
    "video_url": "https://www.youtube.com/watch?v=TZaWrYq2IAI", "video_title": "Beef Stew",
    "base_servings": 8,
    "cook_min_minutes": 45, "cook_max_minutes": 45,
    "rating": None, "is_favourite": False,
    "source_uom_system": None, "source_uom_system_detected": None,
    "roles": [],
    "image_source": None,
    "pans": [
        _pan("pan_01", "a 20 cm tin", edited=True),
        _pan("pan_02", "a 23 cm tin", dims_mm={"d": 230}, removed=True, edited=True),
    ],
    "ingredient_lines": ["CAKE", "200 g plain flour", "50 ml lemon juice", "SYRUP", "100 g caster sugar"],
    "direction_steps": [
        "Heat the oven to 180C and line a 20 cm tin.",
        "Mix the flour and the lemon juice.",
        "Bake, then pour over the syrup.",
    ],
    "structured_ingredients": [
        _ing("ing_01", "heading", 0, "CAKE", None, None, "CAKE"),
        _ing("ing_02", "ingredient", 1, "plain flour", 200, "g", "200 g plain flour", "solid"),
        _ing("ing_03", "ingredient", 2, "lemon juice", 50, "ml", "50 ml lemon juice", "liquid"),
        _ing("ing_04", "heading", 3, "SYRUP", None, None, "SYRUP"),
        _ing("ing_05", "ingredient", 4, "caster sugar", 100, "g", "100 g caster sugar"),
    ],
    "tokenized_directions": [
        {
            "step": 1,
            "kind": "step",
            "text": "Heat the oven to {{temp:180C,oven|180C}} and line {{pan_01|a 20 cm tin}}.",
        },
        {"step": 2, "kind": "step", "text": "Mix {{ing_02|the flour}} and {{ing_03|the lemon juice}}."},
        {"step": 3, "kind": "step", "text": "Bake, then pour over {{ing_05|the syrup}}."},
    ],
    "body_rev": 0, "derived_rev": 0,
    "embedding_length": 1536,
}

XMAS = {
    **_NO_SPANS, **_NO_CITATION, **_NO_VIDEO,
    "title": "Christmas Cake",
    "base_servings": 8,
    "servings_min": 10, "servings_max": 12, "servings_note": "as a starter",
    "prep_min_minutes": 30, "prep_max_minutes": 45, "prep_note": "overnight",
    "cook_min_minutes": 180, "cook_max_minutes": 180,
    "rating": 4, "is_favourite": True,
    "source_uom_system": "UK", "source_uom_system_detected": "UK",
    "roles": ["dish", "component"],
    "image_source": "generated",
    "pans": [],
    "ingredient_lines": ["500 g mixed fruit", "250 g butter"],
    "direction_steps": ["Soak the fruit overnight.", "Bake slowly."],
    "structured_ingredients": [
        _ing("ing_01", "ingredient", 0, "mixed fruit", 500, "g", "500 g mixed fruit"),
        _ing("ing_02", "ingredient", 1, "butter", 250, "g", "250 g butter"),
    ],
    "tokenized_directions": [
        {"step": 1, "kind": "step", "text": "Soak {{ing_01|the fruit}} overnight."},
        {"step": 2, "kind": "step", "text": "Cream {{ing_02|the butter}}, then bake slowly."},
    ],
    "body_rev": 0, "derived_rev": 0,
    "embedding_length": 1536,
}

# The stale row: Cayenne has no raw lines for it (null), so a restore derives them from
# the structured data. body_rev 1 / derived_rev 0 is what makes the regen worker re-derive it.
SCONES = {
    **_NO_SPANS, **_NO_CITATION, **_NO_VIDEO,
    "title": "grandma's best scones",
    "base_servings": 6,
    "rating": None, "is_favourite": False,
    "source_uom_system": None, "source_uom_system_detected": None,
    "roles": [],
    "image_source": None,
    "pans": [],
    "ingredient_lines": ["225 g self-raising flour"],
    "direction_steps": ["Rub the flour with butter."],
    "structured_ingredients": [
        _ing("ing_01", "ingredient", 0, "self-raising flour", 225, "g", "225 g self-raising flour")
    ],
    "tokenized_directions": [{"step": 1, "kind": "step", "text": "Rub {{ing_01|the flour}} with butter."}],
    "body_rev": 1, "derived_rev": 0,
    "embedding_length": 1536,
}

# The measure facts: a heading with none, an AI fact on a cup line, a writer's second measure on a count line.
CHICKENS = {
    **_NO_SPANS, **_NO_CITATION, **_NO_VIDEO,
    "title": "Floured Roast Chickens",
    "base_servings": 8,
    "rating": None, "is_favourite": False,
    "source_uom_system": None, "source_uom_system_detected": None,
    "roles": [],
    "image_source": None,
    "pans": [],
    "ingredient_lines": ["CHICKENS", "2 cups sifted flour", "2 (5-pound) chickens"],
    "direction_steps": ["Dust the chickens with the flour and roast."],
    "structured_ingredients": [
        _ing("ing_01", "heading", 0, "CHICKENS", None, None, "CHICKENS"),
        _ing(
            "ing_02", "ingredient", 1, "sifted flour", 2, "cups", "2 cups sifted flour", "solid",
            g_per_ml=0.4861, measure_food="flour", measure_form="sifted",
        ),
        _ing(
            "ing_03", "ingredient", 2, "chickens", 2, None, "2 (5-pound) chickens", "solid",
            also_amount=5, also_unit="pound", also_each="each", measure_food="chickens",
        ),
    ],
    "tokenized_directions": [
        {"step": 1, "kind": "step", "text": "Dust {{ing_03|the chickens}} with {{ing_02|the flour}} and roast."},
    ],
    "body_rev": 0, "derived_rev": 0,
    "embedding_length": 1536,
}

# Foreign-language recipes (D12): an Italian original, done.
NONNA = {
    **_PLAIN,
    "title": "Grandmother's Cake",
    "ingredient_lines": ["200 g 00 flour", "3 eggs"],
    "direction_steps": ["Mix the flour with the eggs.", "Bake at 180C for 40 minutes."],
    "structured_ingredients": [
        _ing("ing_01", "ingredient", 0, "00 flour", 200, "g", "200 g 00 flour", "solid"),
        _ing("ing_02", "ingredient", 1, "eggs", 3, None, "3 eggs"),
    ],
    "tokenized_directions": [
        {"step": 1, "kind": "step", "text": "Mix {{ing_01|the flour}} with {{ing_02|the eggs}}."},
        {"step": 2, "kind": "step", "text": "Bake at {{temp:180C,oven|180C}} for 40 minutes."},
    ],
    "body_rev": 0, "derived_rev": 0,
}

# Translated, then changed by the cook (body_rev 2, derived_rev 1): a restore writes it stale.
STOPPED = {
    **_PLAIN,
    "title": "Fish Soup",
    "ingredient_lines": ["1 kg fish", "Salt, to taste"],
    "direction_steps": ["Simmer the fish."],
    "structured_ingredients": [
        _ing("ing_01", "ingredient", 0, "fish", 1, "kg", "1 kg fish"),
        _ing("ing_02", "ingredient", 1, "salt", None, None, "Salt, to taste"),
    ],
    "tokenized_directions": [{"step": 1, "kind": "step", "text": "Simmer {{ing_01|the fish}}."}],
    "body_rev": 1, "derived_rev": 0,
}

# Found in German, its translation pending.
PENDING = {
    **_PLAIN,
    "title": "Apfelstrudel",
    "ingredient_lines": ["500 g Äpfel"],
    "direction_steps": ["Die Äpfel schälen."],
    "structured_ingredients": [_ing("ing_01", "ingredient", 0, "Äpfel", 500, "g", "500 g Äpfel")],
    "tokenized_directions": [{"step": 1, "kind": "step", "text": "Die {{ing_01|Äpfel}} schälen."}],
    "body_rev": 0, "derived_rev": 0,
}

# A French original with null notes and no steps: null and [] survive as they are.
BARE = {
    **_PLAIN,
    "title": "Plain Crepes",
    "ingredient_lines": ["250 g flour"],
    "direction_steps": [],
    "structured_ingredients": [_ing("ing_01", "ingredient", 0, "flour", 250, "g", "250 g flour", "solid")],
    "tokenized_directions": [],
    "body_rev": 0, "derived_rev": 0,
}

# A cited book (source integrity): the archive's _cayenne_meta carries the four facts and no `source`.
CITED = {
    **_PLAIN,
    "title": "Spices, Salt and Aromatics",
    "source_kind": "book", "source_key": "italian food",
    "source_title": "Italian Food", "source_author": "Elizabeth David",
    "ingredient_lines": ["2 tbsp olive oil"],
    "direction_steps": ["Warm the oil."],
    "structured_ingredients": [_ing("ing_01", "ingredient", 0, "olive oil", 2, "tbsp", "2 tbsp olive oil")],
    "tokenized_directions": [{"step": 1, "kind": "step", "text": "Warm {{ing_01|the oil}}."}],
    "body_rev": 0, "derived_rev": 0,
}

CONTRACT_ROWS = {r["title"]: r for r in (LEMON, XMAS, SCONES, CHICKENS, NONNA, STOPPED, PENDING, BARE, CITED)}
