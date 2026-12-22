"""Pure regen helpers (spec 5.2, 5.7)."""
import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.fat_tokens import strip_fat_tokens
from recipeparser.core.measure_facts import dump_lines
from recipeparser.core.regen import build_extraction, build_update, raw_lines_from_derived
from recipeparser.exceptions import MeasureFactsError
from recipeparser.models import CayenneRefinement, RecipePan, StructuredIngredient, TokenizedDirection

EN = Convention("en", None)


def test_strip_fat_tokens_replaces_with_fallback():
    assert strip_fat_tokens("Mix {{ing_01|1.5 cups flour}} into {{ing_02|the eggs}}.") == \
        "Mix 1.5 cups flour into the eggs."


def test_strip_fat_tokens_leaves_plain_text():
    assert strip_fat_tokens("Bake for 20 minutes.") == "Bake for 20 minutes."


def test_raw_lines_from_derived():
    structured = [
        StructuredIngredient(id="ing_01", kind="ingredient", name="flour", fallback_string="1 1/2 cups flour"),
        StructuredIngredient(id="ing_02", kind="ingredient", name="egg", fallback_string="2 eggs"),
    ]
    tokenized = [
        TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|flour}} and {{ing_02|eggs}}."),
        TokenizedDirection(step=2, kind="step", text="Bake."),
    ]
    lines, steps = raw_lines_from_derived(structured, tokenized)
    assert lines == ["1 1/2 cups flour", "2 eggs"]
    assert steps == ["Mix flour and eggs.", "Bake."]


def test_build_extraction_from_row():
    row = {"title": "Cake", "ingredient_lines": ["1 cup flour", "2 eggs"], "direction_steps": ["Mix."]}
    ex = build_extraction(row)
    assert ex.name == "Cake"
    assert ex.ingredients == ["1 cup flour", "2 eggs"]
    assert ex.directions == ["Mix."]
    assert ex.servings is None


def test_build_extraction_keeps_empty_lists():
    # An empty list is a real body: the cook deleted every line. Regenerating it
    # to empty derived data is correct, unlike a null (below).
    ex = build_extraction({"title": "Cake", "ingredient_lines": [], "direction_steps": []})
    assert ex.ingredients == [] and ex.directions == []


@pytest.mark.parametrize("column", ["ingredient_lines", "direction_steps"])
def test_build_extraction_rejects_a_null_body_column(column):
    # Fix Roadmap F-005. Null used to read as [], so REFINE got nothing, succeeded,
    # and the worker wrote empty derived data back as fresh: the recipe's
    # ingredients (or method) silently vanished. The columns are NOT NULL
    # default '[]' (Cayenne migration 013), so a null is a row this code does not
    # understand; it must fail and be recorded, not regenerate to nothing.
    row = {"title": "Cake", "ingredient_lines": ["1 cup flour"], "direction_steps": ["Mix."]}
    row[column] = None
    with pytest.raises(ValueError, match=f"{column} is null"):
        build_extraction(row)


def test_build_extraction_rejects_a_missing_body_column():
    # A claim result without the column is the same hazard, for every row at once.
    with pytest.raises(ValueError, match="ingredient_lines is null"):
        build_extraction({"title": "Cake", "direction_steps": ["Mix."]})


def test_build_extraction_rejects_a_double_encoded_ingredient_column():
    # A double-encoded jsonb column arrives as a str. Iterating it yields
    # characters, so REFINE would get one "ingredient" per character, succeed,
    # and the worker would write the garbage back under the body_rev guard with
    # no error and no attempt counted. Fail loudly instead: the worker records
    # it via regen_failed and the attempt cap stops the row.
    row = {"title": "Cake", "ingredient_lines": '["1 cup flour", "2 eggs"]', "direction_steps": []}
    with pytest.raises(TypeError, match="ingredient_lines must be a list, got str"):
        build_extraction(row)


def test_build_extraction_rejects_a_double_encoded_direction_column():
    row = {"title": "Cake", "ingredient_lines": [], "direction_steps": '["Mix."]'}
    with pytest.raises(TypeError, match="direction_steps must be a list, got str"):
        build_extraction(row)


def test_build_update_payload():
    ref = CayenneRefinement(
        title="Cake", base_servings=99,
        structured_ingredients=[StructuredIngredient(id="ing_01", kind="ingredient", name="flour",
                                                     fallback_string="1 cup flour", line_index=0)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|flour}}.")],
        grid_categories={"Cuisine": ["Italian"]},
        pans=[RecipePan(id="pan_01", raw="a 20 cm tin")],
        bake_type="sponge",
        bake_step=1,
    )
    payload = build_update(ref, [0.1] * 3, read_rev=7, conv=EN)
    assert payload == {
        "structured_ingredients": dump_lines(ref.structured_ingredients),
        "tokenized_directions": [{"step": 1, "kind": "step", "text": "Mix {{ing_01|flour}}."}],
        "embedding": [0.1] * 3,
        "derived_rev": 7,
        "amount_overrides": {},
        "derived_error": None,
        "derived_attempts": 0,
        "claimed_at": None,
        "facts_due": False,
        "facts_claimed_at": None,
        "source_uom_system_detected": None,
        "source_uom_system_evidence": None,
        "used_as_detected": None,
        "pans": [ref.pans[0].model_dump()],
        "bake_type": "sponge",
        "bake_step": 1,
        "yield_spec": None,
    }
    # base_servings, grid_categories and title are user-owned after ingest (D3, 3.6)
    assert "base_servings" not in payload and "title" not in payload
    assert "servings_source" not in payload


def test_build_update_writes_refines_used_as_answer():
    ref = CayenneRefinement(
        title="Bechamel", base_servings=4,
        structured_ingredients=[StructuredIngredient(id="ing_01", kind="ingredient", name="milk",
                                                     fallback_string="500 ml milk", line_index=0)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Heat {{ing_01|the milk}}.")],
        used_as_detected="component",
    )
    payload = build_update(ref, [0.1] * 3, read_rev=1, conv=EN)
    assert payload["used_as_detected"] == "component"
    # The cook's statement is the editor's alone; regen never writes it.
    assert "used_as" not in payload


@pytest.mark.parametrize(
    ("lines", "due"),
    [
        ([("1 cup flour", 1, "cup", "ingredient")], True),
        ([("Day 2", None, None, "heading"), ("2 eggs", 2, None, "ingredient")], True),
        ([("Day 2", 2, None, "heading")], False),
        ([("Salt, to taste", None, None, "ingredient")], False),
        ([], False),
    ],
    ids=["a line", "one of several", "headings", "no amount", "no lines"],
)
def test_build_update_queues_the_lines_it_writes_and_voids_a_claim_on_the_old_ones(lines, due):
    ref = _two_tin_refinement()
    ref.structured_ingredients = [
        StructuredIngredient(id=f"ing_{n:02d}", kind=kind, name="n", amount=amount, unit=unit, fallback_string=text,
                             line_index=n)
        for n, (text, amount, unit, kind) in enumerate(lines)
    ]
    payload = build_update(ref, [0.1] * 3, read_rev=1, conv=EN)
    assert payload["facts_due"] is due
    assert "facts_claimed_at" in payload and payload["facts_claimed_at"] is None


def test_build_update_refuses_a_line_the_serialiser_refuses():
    ref = _two_tin_refinement()
    ref.structured_ingredients = [
        StructuredIngredient(id="ing_01", kind="ingredient", name="flour", amount=1, unit="cup",
                             fallback_string="1 cup flour", line_index=0, g_each=100)
    ]
    with pytest.raises(MeasureFactsError, match="ing_01"):
        build_update(ref, [0.1] * 3, read_rev=1, conv=EN)


def _salt_line(text, amount, unit, name, **facts):
    return StructuredIngredient(id="ing_01", kind="ingredient", name=name, amount=amount, unit=unit,
                                fallback_string=text, line_index=0, **facts)


def _salt_and_flour_refinement(flour_text):
    ref = _two_tin_refinement()
    ref.structured_ingredients = [
        _salt_line("1 tsp kosher salt", 1, "tsp", "kosher salt"),
        _salt_line(flour_text, 1, "cup", "flour").model_copy(update={"id": "ing_02", "line_index": 1}),
    ]
    return ref


def test_build_update_keeps_the_facts_of_unchanged_lines_and_queues_nothing():
    ref = _two_tin_refinement()
    ref.structured_ingredients = [_salt_line("1 tsp kosher salt", 1, "tsp", "kosher salt")]
    stored = [_salt_line("1 tsp kosher salt", 1, "tsp", "kosher salt", measure_food="kosher salt",
                         g_per_ml=0.55).model_dump()]
    payload = build_update(ref, [0.0], 3, stored_lines=stored, conv=EN)
    assert payload["structured_ingredients"][0]["g_per_ml"] == 0.55
    assert payload["facts_due"] is False


def test_build_update_queues_a_reworded_line_alone():
    ref = _salt_and_flour_refinement("1 cup bread flour")
    stored = [
        _salt_line("1 tsp kosher salt", 1, "tsp", "kosher salt", measure_food="kosher salt",
                   g_per_ml=0.55).model_dump(),
        _salt_line("1 cup flour", 1, "cup", "flour", measure_food="flour", g_per_ml=0.5).model_dump(),
    ]
    payload = build_update(ref, [0.0], 3, stored_lines=stored, conv=EN)
    assert payload["facts_due"] is True
    assert [line["measure_food"] for line in payload["structured_ingredients"]] == ["kosher salt", None]


def test_build_update_without_stored_lines_queues_as_before():
    assert build_update(_salt_and_flour_refinement("1 cup flour"), [0.0], 3, conv=EN)["facts_due"] is True


def test_strip_fat_tokens_drops_the_use_field():
    assert strip_fat_tokens("Add about {{ing_02|1/2 cup (60 g)|0.5 cup}} flour; add more {{ing_02|flour|none}}.") == \
        "Add about 1/2 cup (60 g) flour; add more flour."


def _two_tin_refinement():
    return CayenneRefinement(
        title="Cake", base_servings=4,
        structured_ingredients=[],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text="Divide between {{pan_01|two tins}} and {{pan_02|a tray}}."),
        ],
        pans=[RecipePan(id="pan_01", raw="two tins", count=2), RecipePan(id="pan_02", raw="a tray")],
        bake_type="sponge",
        bake_step=0,
    )


def test_build_update_keeps_a_cooks_edited_tins():
    current = [{"id": "pan_01", "raw": "two tins", "count": 2, "shape": "round", "edited": True}]
    payload = build_update(_two_tin_refinement(), [0.1] * 3, read_rev=1, current_pans=current, conv=EN)
    assert payload["pans"] == current
    # pan_01 is the cook's and its words are in the step, so its token stays; pan_02 is gone, so it unwraps.
    assert payload["tokenized_directions"][0]["text"] == "Divide between {{pan_01|two tins}} and a tray."


def test_build_update_writes_refines_tins_when_none_is_edited():
    current = [{"id": "pan_01", "raw": "old", "edited": False}]
    ref = _two_tin_refinement()
    for cur in (current, None, []):
        payload = build_update(ref, [0.1] * 3, read_rev=1, current_pans=cur, conv=EN)
        assert payload["pans"] == [p.model_dump() for p in ref.pans]
        assert "{{pan_02|a tray}}" in payload["tokenized_directions"][0]["text"]


def _one_tin_refinement(words):
    return CayenneRefinement(
        title="Cake", base_servings=4, structured_ingredients=[],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Bake in {{pan_01|%s}}." % words)],
        pans=[RecipePan(id="pan_01", raw=words)],
    )


def test_a_renumbered_tin_token_unwraps_but_the_cooks_own_words_stay():
    current = [{"id": "pan_01", "raw": "a  20CM round tin", "edited": True}]
    wrong = build_update(_one_tin_refinement("a 900g loaf tin"), [0.1], read_rev=1, current_pans=current, conv=EN)
    assert wrong["tokenized_directions"][0]["text"] == "Bake in a 900g loaf tin."
    right = build_update(_one_tin_refinement("20cm round tin"), [0.1], read_rev=1, current_pans=current, conv=EN)
    assert right["tokenized_directions"][0]["text"] == "Bake in {{pan_01|20cm round tin}}."


def test_edited_tins_with_no_pan_tokens_leave_the_directions_unchanged():
    ref = _one_tin_refinement("a tin")
    ref.tokenized_directions = [TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|flour}}. Bake.")]
    current = [{"id": "pan_01", "raw": "a tin", "edited": True}]
    payload = build_update(ref, [0.1], read_rev=1, current_pans=current, conv=EN)
    assert payload["pans"] == current
    assert payload["tokenized_directions"] == [{"step": 1, "kind": "step", "text": "Mix {{ing_01|flour}}. Bake."}]


def test_a_non_dict_entry_in_current_pans_does_not_crash():
    current = ["junk", None, {"id": "pan_01", "raw": "two tins", "edited": True}]
    payload = build_update(_two_tin_refinement(), [0.1], read_rev=1, current_pans=current, conv=EN)
    assert payload["pans"] == current
    assert "{{pan_01|two tins}}" in payload["tokenized_directions"][0]["text"]
    assert "{{pan_02" not in payload["tokenized_directions"][0]["text"]
    payload = build_update(_two_tin_refinement(), [0.1], read_rev=1, current_pans=["junk"], conv=EN)
    assert payload["pans"][0]["id"] == "pan_01"


def test_a_tombstoned_tin_is_not_kept_and_its_token_unwraps():
    # Cayenne F-291: a tin the cook removed stays in the list as a tombstone.
    current = [
        {"id": "pan_01", "raw": "two tins", "count": 2, "removed": True, "edited": True},
        {"id": "pan_02", "raw": "a tray", "edited": True},
    ]
    payload = build_update(_two_tin_refinement(), [0.1] * 3, read_rev=1, current_pans=current, conv=EN)
    assert payload["pans"] == current  # written back unchanged, tombstone included
    # pan_01's words match its raw, yet its token unwraps; pan_02's stays.
    assert payload["tokenized_directions"][0]["text"] == "Divide between two tins and {{pan_02|a tray}}."


def test_a_list_with_only_a_tombstone_unwraps_every_pan_token():
    current = [{"id": "pan_01", "raw": "two tins", "removed": True, "edited": True}]
    payload = build_update(_two_tin_refinement(), [0.1] * 3, read_rev=1, current_pans=current, conv=EN)
    assert payload["pans"] == current
    assert "{{pan_" not in payload["tokenized_directions"][0]["text"]


def test_build_update_wraps_the_counts_against_the_rows_own_yield():
    ref = CayenneRefinement(
        title="Brownies",
        base_servings=99,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient", amount=4, unit=None, name="eggs", fallback_string="4 eggs"
            )
        ],
        tokenized_directions=[
            TokenizedDirection(
                step=1, kind="step", text="Beat all four of the {{ing_01|eggs|none}}, then cut into 16 squares."
            )
        ],
    )
    payload = build_update(ref, [0.1] * 3, read_rev=1, yields={16}, conv=EN)
    assert payload["tokenized_directions"][0]["text"] == (
        "Beat all {{ing_01|four|4}} of the {{ing_01|eggs|none}}, then cut into {{yield:16|16}} squares."
    )
    # Without the row's yield (a failed read) only the ingredient count is wrapped.
    payload = build_update(ref, [0.1] * 3, read_rev=1, conv=EN)
    assert payload["tokenized_directions"][0]["text"] == (
        "Beat all {{ing_01|four|4}} of the {{ing_01|eggs|none}}, then cut into 16 squares."
    )


# --- yield_spec (Cayenne yield kinds P6): the cook's kind and pills survive; the line lists are re-derived ---


def _yield_refinement(checked):
    return CayenneRefinement(
        title="Pie", base_servings=4, structured_ingredients=[], tokenized_directions=[], yield_checked=checked,
    )


_REFINE_YIELD = {
    "kind": "servings",
    "container": {"pastry": "puff", "base": True, "sides": "full", "top": "full", "thickness": "thin",
                  "component_lines": ["ing_07"], "topping_lines": ["ing_09"]},
    "area": None, "pieces": None, "edited": False,
}
_COOKS_YIELD = {
    "kind": "component",
    "container": {"pastry": "shortcrust", "base": True, "sides": "short", "top": "none", "thickness": "thick",
                  "component_lines": ["ing_01"], "topping_lines": ["ing_02"]},
    "area": {"count": 2, "noun": "tin", "diameter_mm": 250}, "pieces": None, "edited": True,
}


def test_an_edited_yield_keeps_the_cooks_kind_and_pills_and_takes_refines_line_lists():
    payload = build_update(_yield_refinement(_REFINE_YIELD), [0.1] * 3, 3, current_yield=_COOKS_YIELD, conv=EN)
    spec = payload["yield_spec"]
    assert spec["kind"] == "component" and spec["edited"] is True
    assert spec["area"] == _COOKS_YIELD["area"] and spec["pieces"] is None
    c = spec["container"]
    assert (c["pastry"], c["base"], c["sides"], c["top"], c["thickness"]) == (
        "shortcrust", True, "short", "none", "thick"
    )
    assert c["component_lines"] == ["ing_07"] and c["topping_lines"] == ["ing_09"]


def test_an_edited_yield_with_no_refine_answer_keeps_the_pills_and_empties_the_lists():
    payload = build_update(_yield_refinement(None), [0.1] * 3, 3, current_yield=_COOKS_YIELD, conv=EN)
    c = payload["yield_spec"]["container"]
    assert payload["yield_spec"]["kind"] == "component" and c["thickness"] == "thick"
    assert c["component_lines"] == [] and c["topping_lines"] == []
    assert _COOKS_YIELD["container"]["component_lines"] == ["ing_01"]  # the input is not mutated


def test_an_edited_yield_with_no_container_stays_without_one():
    cooks = {"kind": "pieces", "container": None, "area": None,
             "pieces": {"count": 8, "noun": "roll", "weight_g": 90, "diameter_mm": None}, "edited": True}
    spec = build_update(_yield_refinement(_REFINE_YIELD), [0.1] * 3, 3, current_yield=cooks, conv=EN)["yield_spec"]
    assert spec["container"] is None and spec["kind"] == "pieces" and spec["pieces"]["count"] == 8


def test_an_unedited_or_missing_yield_writes_refines_whole_answer():
    for current in ({**_COOKS_YIELD, "edited": False}, None, {}, "junk"):
        payload = build_update(_yield_refinement(_REFINE_YIELD), [0.1] * 3, 3, current_yield=current, conv=EN)
        assert payload["yield_spec"] == _REFINE_YIELD


def test_no_answer_and_no_cook_edit_writes_none():
    assert build_update(_yield_refinement(None), [0.1] * 3, 3, conv=EN)["yield_spec"] is None


# --- the fittable-tin rule runs against the tins actually written (whole-branch review, Minor 2) ---


def _tin_refinement(pans):
    from recipeparser.core.yields import check_yield
    from recipeparser.models import YieldAnswer

    answer = YieldAnswer(kind="area")  # no area: only a tin keeps it a component
    ref = CayenneRefinement(title="Pastry", base_servings=4, structured_ingredients=[], tokenized_directions=[],
                            pans=pans, yield_spec=answer)
    ref.yield_checked, _ = check_yield(answer, [])
    return ref


_PIZZA = RecipePan(id="pan_01", raw="a pizza stone", family="pizza")
_PIE_TIN = RecipePan(id="pan_01", raw="a 23 cm pie dish", family="pie")


def test_a_cook_edited_pie_tin_lets_refines_component_stand():
    ref = _tin_refinement([_PIZZA])
    assert ref.yield_checked["kind"] == "component"  # D97: a component stands whatever the tins
    cooks = [{**_PIE_TIN.model_dump(), "edited": True}]
    spec = build_update(ref, [0.1] * 3, 3, current_pans=cooks, conv=EN)["yield_spec"]
    assert spec["kind"] == "component"


def test_cook_edited_tins_with_no_fittable_one_leave_refines_component_a_component():
    ref = _tin_refinement([_PIE_TIN])
    assert ref.yield_checked["kind"] == "component"
    for cooks in ([{**_PIZZA.model_dump(), "edited": True}],
                  [{**_PIE_TIN.model_dump(), "edited": True, "removed": True}]):
        spec = build_update(ref, [0.1] * 3, 3, current_pans=cooks, conv=EN)["yield_spec"]
        assert spec["kind"] == "component"  # D97


def test_a_component_with_an_area_stays_a_component_on_cook_edited_non_fittable_tins():
    from recipeparser.models import YieldAnswer, YieldArea

    answer = YieldAnswer(kind="area", area=YieldArea(count=2, noun="tin", diameter_mm=230))
    ref = CayenneRefinement(title="Pastry", base_servings=4, structured_ingredients=[], tokenized_directions=[],
                            pans=[], yield_spec=answer)
    cooks = [{**_PIZZA.model_dump(), "edited": True}]
    spec = build_update(ref, [0.1] * 3, 3, current_pans=cooks, conv=EN)["yield_spec"]
    assert spec["kind"] == "component" and spec["area"]["diameter_mm"] == 230


def test_unedited_tins_leave_refines_checked_yield_as_it_is():
    ref = _tin_refinement([_PIE_TIN])
    spec = build_update(ref, [0.1] * 3, 3, current_pans=[_PIZZA.model_dump()], conv=EN)["yield_spec"]
    assert spec == ref.yield_checked


def test_build_update_takes_out_text_the_database_cannot_hold():
    """Cayenne F-1101: one null character, or half a surrogate pair, in REFINE's answer failed the whole write-back."""
    ref = CayenneRefinement(
        title="Cake", base_servings=2,
        structured_ingredients=[StructuredIngredient(id="ing_01", kind="ingredient", name="flour\x00",
                                                     fallback_string="1 cup flour", line_index=0)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Mix\x00 {{ing_01|flour}}.\ud83d")],
        grid_categories={},
    )
    payload = build_update(ref, [0.1] * 3, read_rev=1, conv=EN)
    assert payload["structured_ingredients"][0]["name"] == "flour"
    assert ascii(payload["tokenized_directions"][0]["text"]) == "'Mix {{ing_01|flour}}.'"
    assert payload["embedding"] == [0.1] * 3
