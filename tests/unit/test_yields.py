"""core/yields.py - the yield-kind vocabularies and check_yield (Cayenne yield kinds 11.3)."""
import hashlib
import json
from pathlib import Path

import pytest

from recipeparser.core.yields import (
    _AREA_DIAMETER_MM,
    _PIECE_DIAMETER_MM,
    _PIECE_WEIGHT_G,
    MODEL_YIELD_KINDS,
    PASTRY_TYPES,
    SIDES,
    THICKNESSES,
    TOPS,
    YIELD_KINDS,
    check_used_as,
    check_yield,
)
from recipeparser.gemini import _YIELD_RULES_TEXT
from recipeparser.models import StructuredIngredient, YieldAnswer, YieldArea, YieldContainer, YieldPieces
from recipeparser.yield_rules import render_kinds

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "yield_kinds.json"
# The fixture is one file kept in two repositories: this constant also lives in Cayenne
# cayenne-web/tests/unit/domain/yieldKinds.test.ts, and both change together with the fixture.
_FIXTURE_SHA256 = "fa78100cb356a90508a4c790e888ce51902dcea7da9d756eb509a25d61307a3b"


def test_fixture_is_byte_identical_to_the_copy_cayenne_runs():
    assert hashlib.sha256(_FIXTURE.read_bytes()).hexdigest() == _FIXTURE_SHA256


def test_vocabularies_match_the_fixture():
    f = json.loads(_FIXTURE.read_text(encoding="utf-8"))
    assert tuple(f["kinds"]) == YIELD_KINDS and tuple(f["pastry"]) == PASTRY_TYPES
    assert tuple(f["sides"]) == SIDES and tuple(f["tops"]) == TOPS and tuple(f["thicknesses"]) == THICKNESSES


def test_ranges_match_the_fixture():
    r = json.loads(_FIXTURE.read_text(encoding="utf-8"))["ranges"]
    assert tuple(r["piece_weight_g"]) == _PIECE_WEIGHT_G
    assert tuple(r["piece_diameter_mm"]) == _PIECE_DIAMETER_MM
    assert tuple(r["area_diameter_mm"]) == _AREA_DIAMETER_MM


def _ing(i, kind="ingredient"):
    return StructuredIngredient(
        id=f"ing_{i:02d}", kind=kind, amount=None, unit=None, name=f"line {i}",
        fallback_string=f"line {i}", state=None, line_index=i - 1,
    )


ING = [_ing(1, "heading"), _ing(2), _ing(3), _ing(4)]


def test_component_lines_are_positions_mapped_to_ids_and_headings_are_dropped():
    a = YieldAnswer(kind="servings", container=YieldContainer(
        pastry="shortcrust", base=True, sides="full", top="full", thickness="standard",
        component_lines=[1, 2, 9], topping_lines=[3],
    ))
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["component_lines"] == ["ing_02"]
    assert spec["container"]["topping_lines"] == ["ing_03"]
    assert any("position 1" in w for w in warnings) and any("position 9" in w for w in warnings)


def test_unknown_kind_is_none_and_unknown_values_take_defaults():
    assert check_yield(YieldAnswer(kind="crusts"), ING)[0] is None
    choux = YieldContainer(pastry="choux", sides="tall", top="full", thickness="standard", base=True)
    spec, _ = check_yield(YieldAnswer(kind="area", container=choux), ING)
    assert spec["container"]["pastry"] == "shortcrust" and spec["container"]["sides"] == "full"
    assert spec["edited"] is False


def test_a_component_never_carries_pieces_or_a_weight():
    a = YieldAnswer(
        kind="area",
        area={"count": 4, "noun": "round", "diameter_mm": 300},
        pieces={"count": 4, "noun": "round", "weight_g": 250},
    )
    spec, _ = check_yield(a, ING)
    assert spec["area"] == {"count": 4, "noun": "round", "diameter_mm": 300} and spec["pieces"] is None


def test_pieces_keeps_a_count_and_refuses_a_size_outside_range():
    spec, _ = check_yield(YieldAnswer(kind="pieces", pieces={"count": 2, "noun": "loaf", "weight_g": 450000}), ING)
    assert spec["pieces"]["count"] == 2 and spec["pieces"]["weight_g"] is None


def test_none_answer_is_none():
    assert check_yield(None, ING) == (None, [])


def test_area_is_dropped_off_a_component_and_when_out_of_range():
    area = {"count": 2, "noun": "round", "diameter_mm": 300}
    spec, warnings = check_yield(YieldAnswer(kind="servings", area=area), ING)
    assert spec["area"] is None and warnings
    too_wide = {"count": 2, "noun": "round", "diameter_mm": 700}
    spec, warnings = check_yield(YieldAnswer(kind="area", area=too_wide), ING)
    assert spec["area"] is None and warnings
    spec, _ = check_yield(YieldAnswer(kind="area", area={"count": 0, "noun": "round", "diameter_mm": 300}), ING)
    assert spec["area"] is None


def test_pieces_is_dropped_without_a_count_or_off_a_pieces_kind():
    spec, _ = check_yield(YieldAnswer(kind="pieces", pieces={"count": 0, "noun": "roll"}), ING)
    assert spec["pieces"] is None
    spec, _ = check_yield(YieldAnswer(kind="servings", pieces={"count": 2, "noun": "roll"}), ING)
    assert spec["pieces"] is None


def test_a_servings_container_with_null_pastry_is_kept_with_the_default():
    a = YieldAnswer(kind="servings", container=YieldContainer(pastry=None, base=False, top="full"))
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["pastry"] == "shortcrust" and spec["container"]["top"] == "full"
    assert any("pastry" in w for w in warnings)


def test_a_container_with_no_base_and_no_top_is_dropped():
    a = YieldAnswer(kind="servings", container=YieldContainer(pastry="puff", base=False, top="none"))
    spec, warnings = check_yield(a, ING)
    assert spec["container"] is None and warnings


def test_bad_numbers_validate_and_are_dropped_by_the_check():
    for area in (
        {"count": None, "diameter_mm": 300}, {"count": 2.5, "diameter_mm": 300}, {"count": 2, "diameter_mm": None}
    ):
        spec, warnings = check_yield(YieldAnswer(kind="area", area=YieldArea(**area)), ING)
        assert spec["area"] is None and warnings
    spec, _ = check_yield(YieldAnswer(kind="area", area={"count": 2.0, "diameter_mm": 300}), ING)
    assert spec["area"]["count"] == 2
    for pieces in ({"count": None}, {"count": 1.5}):
        spec, warnings = check_yield(YieldAnswer(kind="pieces", pieces=YieldPieces(**pieces)), ING)
        assert spec["pieces"] is None and warnings
    assert check_yield(YieldAnswer(), ING)[0] is None


def test_position_zero_and_negative_are_dropped():
    a = YieldAnswer(kind="area", container=YieldContainer(component_lines=[0, -1, 2.0, "x"]))
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["component_lines"] == ["ing_02"]
    assert any("position 0" in w for w in warnings) and any("position -1" in w for w in warnings)


def test_a_line_in_both_lists_is_component_and_defaults_fill_missing_fields():
    a = YieldAnswer(kind="area", container=YieldContainer(pastry="puff", component_lines=[2], topping_lines=[2, 3]))
    spec, _ = check_yield(a, ING)
    c = spec["container"]
    assert c["component_lines"] == ["ing_02"] and c["topping_lines"] == ["ing_03"]
    assert (c["base"], c["sides"], c["top"], c["thickness"], c["pastry"]) == (True, "full", "none", "standard", "puff")


def test_a_component_with_a_pie_plate_stays_a_component():
    spec, warnings = check_yield(YieldAnswer(kind="area", container=YieldContainer(pastry="shortcrust")), ING)
    assert spec["kind"] == "component" and not any("tin" in w for w in warnings)


def test_a_component_with_neither_tin_nor_area_stays_a_component_with_area_null():
    # D97: the client fits it from its weight (Cayenne yield kinds 7.8).
    a = YieldAnswer(kind="area", container=YieldContainer(pastry="puff", top="full", component_lines=[2]))
    spec, warnings = check_yield(a, ING)
    assert spec["kind"] == "component" and spec["area"] is None
    assert spec["container"]["pastry"] == "puff" and spec["container"]["component_lines"] == ["ing_02"]
    assert not any("stored as servings" in w for w in warnings)

def test_a_pizza_dough_with_an_area_and_no_tin_stays_a_component():
    a = YieldAnswer(kind="area", area={"count": 4, "noun": "round", "diameter_mm": 300})
    spec, _ = check_yield(a, ING)
    assert spec["kind"] == "component" and spec["area"] == {"count": 4, "noun": "round", "diameter_mm": 300}


def test_a_component_with_an_area_and_no_tin_stays_a_component():
    a = YieldAnswer(
        kind="area",
        area=YieldArea(count=4, noun="round", diameter_mm=300),
        container=YieldContainer(pastry="pizza-dough", base=True, sides="none", top="none", component_lines=[2]),
    )
    spec, _ = check_yield(a, ING)
    assert spec["kind"] == "component"
    assert spec["area"] == {"count": 4, "noun": "round", "diameter_mm": 300}
    assert spec["container"]["component_lines"] == ["ing_02"]


def test_a_component_stays_a_component_with_no_area_or_container():
    # D97: the check reads no tins, so a component is never demoted for its tins.
    assert check_yield(YieldAnswer(kind="area"), ING)[0]["kind"] == "component"

def test_a_crumb_crust_is_a_component_like_any_other():
    # D95 (supersedes D84): no crumb demotion; its lines are kept.
    c = YieldContainer(pastry="crumb", base=True, sides="full", top="none", component_lines=[2, 3])
    spec, warnings = check_yield(YieldAnswer(kind="area", container=c), ING)
    assert spec["kind"] == "component" and spec["container"]["pastry"] == "crumb"
    assert spec["container"]["component_lines"] == ["ing_02", "ing_03"]
    assert not any("D84" in w for w in warnings)

def test_a_pieces_kind_with_no_pieces_group_is_stored_as_servings():
    c = YieldContainer(pastry="shortcrust", base=True, component_lines=[2], topping_lines=[3])
    spec, warnings = check_yield(YieldAnswer(kind="pieces", container=c), ING)
    assert spec["kind"] == "servings" and spec["pieces"] is None
    assert spec["container"]["pastry"] == "shortcrust"
    assert spec["container"]["component_lines"] == [] and spec["container"]["topping_lines"] == []
    assert "yield pieces with no count stored as servings" in warnings


def test_a_pieces_kind_whose_count_was_dropped_is_stored_as_servings_with_both_warnings():
    answer = YieldAnswer(kind="pieces", pieces=YieldPieces(count=0, noun="pizza"))
    spec, warnings = check_yield(answer, ING)
    assert spec["kind"] == "servings" and spec["pieces"] is None
    assert "yield pieces needs a whole count of 1 or more; dropped" in warnings
    assert "yield pieces with no count stored as servings" in warnings


def test_a_pieces_kind_with_a_valid_count_stays_pieces():
    spec, warnings = check_yield(YieldAnswer(kind="pieces", pieces=YieldPieces(count=2, noun="pizza")), ING)
    assert spec["kind"] == "pieces" and spec["pieces"]["count"] == 2
    assert "yield pieces with no count stored as servings" not in warnings


# --- hardening (whole-branch review, Minor 1) ---


def test_whole_is_none_for_a_huge_or_non_finite_number():
    from recipeparser.core.yields import _whole

    assert _whole(10**400) is None
    assert _whole(float("inf")) is None and _whole(float("nan")) is None
    assert _whole(2**60) is None
    assert _whole(12) == 12 and _whole(3.0) == 3


def test_a_huge_position_is_dropped_not_raised():
    container = YieldContainer(pastry="shortcrust", base=True, component_lines=[10**400, 2])
    a = YieldAnswer(kind="servings", container=container)
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["component_lines"] == ["ing_02"]
    assert any("out of range" in w for w in warnings)


def test_a_piece_diameter_outside_10_to_1000_mm_is_dropped():
    for bad in (float("inf"), json.loads("1e999"), 5, 1001, float("nan")):
        answer = YieldAnswer(kind="pieces", pieces={"count": 4, "noun": "roll", "diameter_mm": bad})
        spec, warnings = check_yield(answer, ING)
        assert spec["pieces"]["diameter_mm"] is None, bad
        assert any("diameter" in w for w in warnings), bad
    spec, _ = check_yield(YieldAnswer(kind="pieces", pieces={"count": 4, "noun": "pizza", "diameter_mm": 300}), ING)
    assert spec["pieces"]["diameter_mm"] == 300
    assert json.dumps(spec, allow_nan=False)


def test_only_a_count_less_pieces_kind_is_demoted_and_its_line_lists_emptied():
    c = YieldContainer(pastry="shortcrust", component_lines=[2, 3], topping_lines=[4])
    tinless, _ = check_yield(YieldAnswer(kind="area", container=c), ING)
    assert tinless["kind"] == "component" and tinless["container"]["component_lines"] == ["ing_02", "ing_03"]
    pieces, _ = check_yield(YieldAnswer(kind="pieces", container=c), ING)
    assert pieces["kind"] == "servings"
    assert pieces["container"]["component_lines"] == [] and pieces["container"]["topping_lines"] == []


def test_a_crumb_container_with_no_base_is_a_crumble_top_and_keeps_its_lines_as_topping():
    # D96: the model read a crumble's topping as a crumb crust with no base and no top; it was dropped.
    c = YieldContainer(pastry="crumb", base=False, sides="none", top="none", component_lines=[3, 4])
    spec, warnings = check_yield(YieldAnswer(kind="servings", container=c), ING)
    assert spec["container"] is not None
    assert spec["container"]["top"] == "crumble"
    assert spec["container"]["component_lines"] == [] and spec["container"]["topping_lines"] == ["ing_03", "ing_04"]
    assert any("crumb container with no base read as a crumble top (D96)" in w for w in warnings)
    assert not any("no base and no top" in w for w in warnings)


def test_a_crumb_container_with_no_base_and_a_full_top_is_a_crumble_too_on_any_kind():
    c = YieldContainer(pastry="crumb", base=False, top="full", component_lines=[2])
    for kind, stored in (("servings", "servings"), ("area", "component")):
        spec, _ = check_yield(YieldAnswer(kind=kind, container=c), ING)
        assert spec["container"]["top"] == "crumble" and spec["container"]["topping_lines"] == ["ing_02"]
        assert spec["kind"] == stored


def test_a_crumb_crust_with_a_base_is_not_a_crumble():
    c = YieldContainer(pastry="crumb", base=True, top="none", component_lines=[2])
    spec, warnings = check_yield(YieldAnswer(kind="servings", container=c), ING)
    assert spec["container"]["top"] == "none" and spec["container"]["component_lines"] == ["ing_02"]
    assert not any("D96" in w for w in warnings)


def test_a_puff_container_with_no_base_and_no_top_is_still_dropped():
    no_piece = YieldContainer(pastry="puff", base=False, top="none")
    spec, _ = check_yield(YieldAnswer(kind="servings", container=no_piece), ING)
    assert spec["container"] is None

def test_a_crumble_with_no_rolled_piece_moves_its_component_lines_to_the_topping():
    c = YieldContainer(
        pastry="crumb", base=False, sides="none", top="crumble", component_lines=[2, 3], topping_lines=[4, 3]
    )
    spec, warnings = check_yield(YieldAnswer(kind="servings", container=c), ING)
    assert spec["container"]["component_lines"] == []
    assert spec["container"]["topping_lines"] == ["ing_04", "ing_02", "ing_03"]
    assert any("topping_lines" in w and "moved" in w for w in warnings)
    rolled = YieldContainer(base=True, top="crumble", component_lines=[2], topping_lines=[3])
    spec, _ = check_yield(YieldAnswer(kind="servings", container=rolled), ING)
    assert spec["container"]["component_lines"] == ["ing_02"] and spec["container"]["topping_lines"] == ["ing_03"]


def test_a_component_by_area_with_no_container_gets_the_pizza_dough_container_the_client_assumes():
    # F-559: the model sometimes drops a dough's container; Cayenne already reads a component by area with no
    # container as pizza dough, so the parser stores that container, every ingredient line its component.
    a = YieldAnswer(kind="area", area=YieldArea(count=4, noun="round", diameter_mm=203))
    spec, warnings = check_yield(a, ING)
    assert spec["kind"] == "component"
    assert spec["container"] == {
        "pastry": "pizza-dough",
        "base": True,
        "sides": "none",
        "top": "none",
        "thickness": "standard",
        "component_lines": ["ing_02", "ing_03", "ing_04"],
        "topping_lines": [],
    }
    assert any("no container" in w for w in warnings)


def test_a_component_by_area_keeps_the_container_the_model_gave():
    a = YieldAnswer(
        kind="area",
        area=YieldArea(count=2, noun="round", diameter_mm=356),
        container=YieldContainer(
            pastry="pizza-dough", base=True, sides="full", top="none", thickness="thin", component_lines=[2]
        ),
    )
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["sides"] == "full" and spec["container"]["thickness"] == "thin"
    assert spec["container"]["component_lines"] == ["ing_02"]
    assert not any("no container" in w for w in warnings)


def test_a_dropped_container_on_a_component_by_area_is_filled_too():
    a = YieldAnswer(
        kind="area",
        area=YieldArea(count=1, noun="circle", diameter_mm=305),
        container=YieldContainer(pastry="pizza-dough", base=False, top="none"),
    )
    spec, warnings = check_yield(a, ING)
    assert spec["container"]["pastry"] == "pizza-dough" and spec["container"]["base"] is True
    assert any("no base and no top" in w for w in warnings) and any("no container" in w for w in warnings)


def test_no_container_is_filled_on_a_tinned_component_or_any_other_kind():
    assert check_yield(YieldAnswer(kind="area"), ING)[0]["container"] is None
    assert check_yield(YieldAnswer(kind="servings"), ING)[0]["container"] is None
    assert check_yield(YieldAnswer(kind="pieces", pieces=YieldPieces(count=6)), ING)[0]["container"] is None


# --- Area in the model's words; Used as (Cayenne Used as design 2026-12-10, section 7) ---------------


def test_check_yield_stores_area_as_component():
    a = YieldAnswer(kind="area", area=YieldArea(count=2, noun="round", diameter_mm=300))
    spec, _ = check_yield(a, ING)
    assert spec["kind"] == "component"
    assert spec["area"] == {"count": 2, "noun": "round", "diameter_mm": 300}


def test_check_yield_refuses_the_stored_word_from_the_model():
    spec, warnings = check_yield(YieldAnswer(kind="component"), ING)
    assert spec is None and warnings


def test_area_on_a_servings_answer_is_still_dropped():
    area = YieldArea(count=2, noun="round", diameter_mm=300)
    spec, warnings = check_yield(YieldAnswer(kind="servings", area=area), ING)
    assert spec["kind"] == "servings" and spec["area"] is None and warnings


@pytest.mark.parametrize(
    "answer,stored",
    [("dish", "dish"), ("component", "component"), (None, None), ("sauce", None), ("", None),
     (" Component ", "component")],
)
def test_check_used_as_costs_the_field(answer, stored):
    assert check_used_as(answer)[0] == stored


def test_check_used_as_warns_only_on_a_bad_answer():
    assert check_used_as("dish") == ("dish", [])
    assert check_used_as(None) == (None, [])
    value, warnings = check_used_as("sauce")
    assert value is None and len(warnings) == 1


def test_model_yield_kinds_fill_the_prompt():
    # the {kinds} placeholder is rendered from MODEL_YIELD_KINDS, not YIELD_KINDS
    assert MODEL_YIELD_KINDS == ("servings", "pieces", "area")
    assert render_kinds(MODEL_YIELD_KINDS) in _YIELD_RULES_TEXT
    assert render_kinds(YIELD_KINDS) not in _YIELD_RULES_TEXT
