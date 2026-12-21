"""The checks on the AI's measure facts (Cayenne's measure facts design, slice 1)."""

from __future__ import annotations

from typing import Optional

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.count_tokens import measure_value
from recipeparser.core.measure_facts import (
    LineFacts,
    _summed_amount,
    added_amount,
    carry_facts,
    check_facts,
    due,
    fill_dicts,
    held_state,
    line_kind,
    work_out,
)
from recipeparser.core.measure_words import normalise_food
from recipeparser.models import StructuredIngredient

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)


def test_density_kept_on_a_volume_line() -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": 0.53}, _BASE).g_per_ml == 0.53


def test_density_kept_on_a_weight_line() -> None:
    assert check_facts("120 g flour", "g", 120, {"g_per_ml": 0.53}, _BASE).g_per_ml == 0.53


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), "heavy", 9.0, None, True])
def test_a_bad_density_is_no_answer(bad: object) -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": bad}, _BASE).g_per_ml is None


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), "heavy", 20000.1, None, True])
def test_a_bad_weight_of_one_is_no_answer(bad: object) -> None:
    assert check_facts("2 onions", None, 2, {"g_each": bad}, _BASE).g_each is None


@pytest.mark.parametrize("edge", [0.02, 3.0])
def test_a_density_at_the_edge_of_the_range_is_kept(edge: float) -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": edge}, _BASE).g_per_ml == edge


def test_a_fact_of_the_wrong_kind_is_no_answer() -> None:
    assert check_facts("2 onions", None, 2, {"g_per_ml": 1.0, "g_each": 110}, _BASE) == LineFacts(
        food="onions", form=None, g_per_ml=None, g_each=110, also_each=None
    )
    assert check_facts("1 cup flour", "cup", 1, {"g_each": 110}, _BASE).g_each is None


def test_no_amount_no_fact() -> None:
    assert check_facts("salt to taste", None, None, {"g_each": 5}, _BASE).g_each is None
    assert check_facts("salt to taste", None, 0, {"g_each": 5}, _BASE).g_each is None


def test_food_must_be_the_lines_own_words() -> None:
    assert check_facts("1 cup sliced almonds", "cup", 1, {"food": "Almond", "form": "sliced"}, _BASE) == LineFacts(
        "almond", "sliced", None, None, None
    )
    wrong = {"food": "cashew", "form": "ground"}
    assert check_facts("1 cup sliced almonds", "cup", 1, wrong, _BASE).food == "sliced almonds"
    assert check_facts("1 cup sliced almonds", "cup", 1, {"food": "almond", "form": "ground"}, _BASE).form is None


@pytest.mark.parametrize("other", ["ground almonds", "almond meal", "finely sliced almonds", "almond-ish"])
def test_one_word_the_line_does_not_write_is_no_food_and_no_form(other: str) -> None:
    facts = check_facts("1 cup sliced almonds", "cup", 1, {"food": other, "form": other}, _BASE)
    assert (facts.food, facts.form) == ("sliced almonds", None)


@pytest.mark.parametrize(("line", "part"), [("1 cup cornflour", "corn"), ("1 cup buttermilk", "milk")])
def test_part_of_a_word_is_not_a_word_of_the_line(line: str, part: str) -> None:
    facts = check_facts(line, "cup", 1, {"food": part, "form": part}, _BASE)
    assert (facts.food, facts.form) == (line.removeprefix("1 cup "), None)


@pytest.mark.parametrize("line", ["", "  ", "\n\t"])
def test_a_line_with_no_words_has_no_food(line: str) -> None:
    assert check_facts(line, "cup", 1, {"food": None}, _BASE).food is None
    assert check_facts(line, "cup", 1, {"food": "flour"}, _BASE).food is None


@pytest.mark.parametrize("bad", ["", "  ", "--", None, 3, ["almond"]])
def test_a_food_that_is_no_word_falls_back_to_the_line(bad: object) -> None:
    assert check_facts("1 cup sliced almonds", "cup", 1, {"food": bad}, _BASE).food == "sliced almonds"


@pytest.mark.parametrize(
    ("line", "unit", "food"),
    [
        ("2 cups flour", "cup", "flour"),
        ("1½ cups Rice  Flour", "cup", "rice flour"),
        ("1 1/2 tbsp. honey", "tbsp", "honey"),
        ("2 to 3 cloves garlic", "clove", "garlic"),
        ("2–3 onions", None, "onions"),
        ("250g butter", "g", "butter"),
        ("6 fl. oz. cream", "fl oz", "cream"),
        ("two eggs", None, "eggs"),
        ("a pinch of salt", "pinch", "salt"),
        ("1 large onion", "large", "onion"),
        ("12", None, "12"),
        ("10 leaves basil", "leaves", "basil"),
        ("10 leaves basil", "leaf", "basil"),
        ("2 bunches parsley", "bunches", "parsley"),
        ("1 bunch of parsley", "bunches", "parsley"),
        ("2 bay leaves", "bay leaves", "2 bay leaves"),
        ("2 cherries", "cherries", "cherries"),
        # A figure joined to the next word is a size ("10-ounce") or part of the name, never cut in half (F-936).
        ("10-ounce package spinach", "package", "spinach"),
        ("1 10-ounce package spinach", "package", "spinach"),
        ("1 10-ounce package of frozen spinach", "package", "frozen spinach"),
        ("14.5-oz. can tomatoes", "can", "tomatoes"),
        ("1 1/2-pound brisket", None, "brisket"),
        ("5-pound brisket", "pound", "brisket"),
        ("8‑ounce block feta", "block", "feta"),
        ("two 6-ounce salmon fillets", None, "salmon fillets"),
        ("10-ounce", None, "10-ounce"),
        ("7-grain bread", None, "7-grain bread"),
        ("1 7-grain loaf", None, "7-grain loaf"),
        ("2-inch piece ginger", "piece", "2-inch piece ginger"),
        ("one-pot pasta", None, "one-pot pasta"),
        ("100% cocoa powder", None, "100% cocoa powder"),
        ("1 cup 2% milk", "cup", "2% milk"),
        ("2 % milk", None, "2 % milk"),
        ("2 - 3 onions", None, "onions"),
    ],
)
def test_the_fallback_is_the_line_without_its_figures_and_unit(line: str, unit: str | None, food: str) -> None:
    assert check_facts(line, unit, 1, {}, _BASE).food == food


@pytest.mark.parametrize("each", ["each", "total", "unknown"])
def test_each_or_total_is_for_a_counted_line(each: str) -> None:
    assert check_facts("2 (5-pound) chickens", None, 2, {"also_each": each}, _BASE).also_each == each
    assert check_facts("1 cup (120 g) flour", "cup", 1, {"also_each": each}, _BASE).also_each is None


@pytest.mark.parametrize("bad", ["both", "", 1, None])
def test_any_other_word_for_each_or_total_is_no_answer(bad: object) -> None:
    assert check_facts("2 (5-pound) chickens", None, 2, {"also_each": bad}, _BASE).also_each is None


def test_figures_hold_four_significant_figures() -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": 0.5283561}, _BASE).g_per_ml == 0.5284
    assert check_facts("2 onions", None, 2, {"g_each": 1234.56}, _BASE).g_each == 1235


def test_normalise_food_is_cayennes() -> None:
    assert normalise_food("  Crème \t FRAÎCHE ") == "crème fraîche"


@pytest.mark.parametrize(
    ("unit", "kind"), [("cup", "volume"), ("Tbsp.", "volume"), ("g", "weight"), ("clove", None), (None, None)]
)
def test_line_kind(unit: str | None, kind: str | None) -> None:
    assert line_kind(unit) == kind


@pytest.mark.parametrize("huge", [10**400, -(10**400)])
def test_a_figure_too_big_for_a_float_is_no_answer(huge: int) -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": huge}, _BASE).g_per_ml is None
    assert check_facts("2 onions", None, 2, {"g_each": huge}, _BASE).g_each is None


def test_a_figure_just_under_the_ranges_low_end_is_no_answer() -> None:
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": 0.019}, _BASE).g_per_ml is None
    assert check_facts("1 cup flour", "cup", 1, {"g_per_ml": 0.02}, _BASE).g_per_ml == 0.02
    assert check_facts("2 onions", None, 2, {"g_each": 0.009}, _BASE).g_each is None
    assert check_facts("2 onions", None, 2, {"g_each": 0.01}, _BASE).g_each == 0.01


# ---------------------------------------------------------------------------
# What a regeneration keeps (carry_facts)
# ---------------------------------------------------------------------------


def _line(text: str, amount: Optional[float], unit: Optional[str], **facts: object) -> StructuredIngredient:
    return StructuredIngredient(
        id="ing_01", kind="ingredient", amount=amount, unit=unit, name=text, fallback_string=text, **facts
    )


def test_an_unchanged_line_keeps_its_facts_and_state():
    stored = [
        _line("1 tsp kosher salt", 1, "tsp", measure_food="kosher salt", g_per_ml=0.55, state="solid").model_dump()
    ]
    out = carry_facts([_line("1 tsp kosher salt", 1, "tsp")], stored, _BASE)
    assert (out[0].measure_food, out[0].g_per_ml, out[0].state) == ("kosher salt", 0.55, "solid")
    assert not due(out)


def test_the_amount_control_keeps_the_owners_figure():
    stored = [_line("1 tsp kosher salt", 1, "tsp", measure_food="kosher salt", g_per_ml=0.55).model_dump()]
    out = carry_facts([_line("2 tsp kosher salt", 2, "tsp")], stored, _BASE)
    assert out[0].g_per_ml == 0.55


def test_a_new_amount_with_another_unit_is_a_new_line():
    stored = [_line("1 tsp kosher salt", 1, "tsp", measure_food="kosher salt", g_per_ml=0.55).model_dump()]
    out = carry_facts([_line("1 tbsp kosher salt", 1, "tbsp")], stored, _BASE)
    assert out[0].measure_food is None and due(out)


def test_a_reworded_line_keeps_nothing():
    stored = [_line("1 cup flour", 1, "cup", measure_food="flour", g_per_ml=0.53).model_dump()]
    assert carry_facts([_line("1 cup bread flour", 1, "cup")], stored, _BASE)[0].measure_food is None


def test_a_size_joined_to_a_word_is_not_an_amount():
    stored = [_line("2 8-inch tortillas", 2, None, measure_food="tortilla", g_each=40).model_dump()]
    out = carry_facts([_line("2 10-inch tortillas", 2, None)], stored, _BASE)
    assert out[0].measure_food is None and out[0].g_each is None


def test_a_can_of_another_size_carries_nothing():
    stored = [_line("1 14-ounce can tomatoes", 1, "can", measure_food="tomatoes", g_each=400).model_dump()]
    out = carry_facts([_line("1 28-ounce can tomatoes", 1, "can")], stored, _BASE)
    assert out[0].measure_food is None and out[0].g_each is None


def test_a_line_with_a_joined_size_still_carries_on_its_exact_text():
    stored = [_line("1 14-ounce can tomatoes", 1, "can", measure_food="tomatoes", g_each=400).model_dump()]
    out = carry_facts([_line("1 14-ounce can tomatoes", 1, "can")], stored, _BASE)
    assert (out[0].measure_food, out[0].g_each) == ("tomatoes", 400)


@pytest.mark.parametrize(
    ("before", "after", "unit"),
    [
        ("1 14 oz can tomatoes", "1 28 oz can tomatoes", "can"),
        ("2 8 inch tortillas", "2 10 inch tortillas", None),
        ("1 14.5 oz can tomatoes", "1 28 oz can tomatoes", "can"),
        ("1-2 14 oz cans tomatoes", "1-2 28 oz cans tomatoes", "cans"),
        ("2 to 3 8 inch tortillas", "2 to 3 10 inch tortillas", None),
        ("1 1/2 - 2 14 oz cans tomatoes", "1 1/2 - 2 28 oz cans tomatoes", "cans"),
    ],
)
def test_a_size_written_after_the_amount_carries_nothing(before: str, after: str, unit: Optional[str]):
    stored = [_line(before, 1, unit, measure_food="tomatoes", g_each=400).model_dump()]
    out = carry_facts([_line(after, 1, unit)], stored, _BASE)
    assert out[0].measure_food is None and out[0].g_each is None


@pytest.mark.parametrize(
    ("before", "after", "unit_before", "unit_after"),
    [
        ("1 1/2 cups milk", "1 cup milk", "cups", "cup"),
        ("1 ½ cups milk", "2 cups milk", "cups", "cups"),
        ("2-3 tbsp oil", "4 tbsp oil", "tbsp", "tbsp"),
        ("2 - 3 tbsp oil", "4 tbsp oil", "tbsp", "tbsp"),
        ("100g flour", "200g flour", "g", "g"),
    ],
)
def test_a_fraction_or_a_range_is_still_the_amount(before: str, after: str, unit_before: str, unit_after: str):
    stored = [_line(before, 1, unit_before, measure_food="milk", g_per_ml=1.03).model_dump()]
    out = carry_facts([_line(after, 1, unit_after)], stored, _BASE)
    assert (out[0].measure_food, out[0].g_per_ml) == ("milk", 1.03)


def test_a_range_of_eggs_made_one_amount_keeps_its_weight():
    stored = [_line("1 or 2 eggs", 1, None, measure_food="egg", g_each=50).model_dump()]
    assert carry_facts([_line("3 eggs", 3, None)], stored, _BASE)[0].g_each == 50


def test_one_onion_written_out_made_two_keeps_its_weight():
    stored = [_line("one onion", 1, None, measure_food="onion", g_each=150).model_dump()]
    assert carry_facts([_line("two onions", 2, None)], stored, _BASE)[0].g_each == 150


def test_the_amount_control_pluralising_the_unit_keeps_the_facts():
    stored = [_line("1 cup kosher salt", 1, "cup", measure_food="kosher salt", g_per_ml=0.55).model_dump()]
    out = carry_facts([_line("2 cups kosher salt", 2, "cups")], stored, _BASE)
    assert out[0].g_per_ml == 0.55


def test_a_pound_made_pounds_keeps_its_facts():
    stored = [_line("1 pound beef", 1, "pound", measure_food="beef", g_per_ml=1.0).model_dump()]
    out = carry_facts([_line("2 pounds beef", 2, "pounds")], stored, _BASE)
    assert (out[0].measure_food, out[0].g_per_ml) == ("beef", 1.0)


def test_one_onion_made_two_keeps_its_weight():
    stored = [_line("1 onion", 1, None, measure_food="onion", g_each=150).model_dump()]
    out = carry_facts([_line("2 onions", 2, None)], stored, _BASE)
    assert out[0].g_each == 150


def test_a_reworded_line_with_a_pluralised_unit_keeps_nothing():
    stored = [_line("1 cup flour", 1, "cup", measure_food="flour", g_per_ml=0.53).model_dump()]
    assert carry_facts([_line("2 cups bread flour", 2, "cups")], stored, _BASE)[0].measure_food is None


def test_an_amount_only_match_carries_each_beside_the_fresh_second_measure():
    stored = [
        _line(
            "2 cans (14 oz) beans",
            2,
            "cans",
            also_amount=14.0,
            also_unit="oz",
            also_each="each",
            measure_food="beans",
            g_each=400,
        ).model_dump()
    ]
    fresh = _line("3 cans (14 oz) beans", 3, "cans")
    work_out(fresh, _BASE)
    out = carry_facts([fresh], stored, _BASE)
    assert fresh.also_amount is not None and fresh.also_unit is not None and fresh.also_each is None
    assert (out[0].also_amount, out[0].also_unit) == (fresh.also_amount, fresh.also_unit)
    assert (out[0].also_each, out[0].g_each) == ("each", 400)


def test_the_same_text_twice_matches_in_order():
    a = _line("1 tsp salt", 1, "tsp", measure_food="salt", g_per_ml=1.2).model_dump()
    b = _line("1 tsp salt", 1, "tsp", measure_food="").model_dump()
    out = carry_facts([_line("1 tsp salt", 1, "tsp"), _line("1 tsp salt", 1, "tsp")], [a, b], _BASE)
    assert [x.measure_food for x in out] == ["salt", ""]


def test_a_line_read_with_another_kind_of_unit_is_asked_again():
    stored = [_line("1 cup onion", 1, "cup", measure_food="onion", g_per_ml=0.6).model_dump()]
    out = carry_facts([_line("1 cup onion", 1, None)], stored, _BASE)
    assert out[0].measure_food is None and out[0].g_per_ml is None


def test_a_stored_line_the_model_refuses_carries_nothing_and_the_rest_still_match():
    good = _line("2 eggs", 2, None, measure_food="egg", g_each=50).model_dump()
    out = carry_facts([_line("2 eggs", 2, None), _line("1 cup milk", 1, "cup")], [{"kind": 7}, good], _BASE)
    assert out[0].g_each == 50 and out[1].measure_food is None


def test_a_fresh_fact_is_never_overwritten_and_no_second_measure_is_carried():
    stored = [
        _line(
            "1 cup (120 g) flour", 1, "cup", measure_food="flour", also_amount=999, also_unit="kg", also_each="total"
        ).model_dump()
    ]
    fresh = _line("1 cup (120 g) flour", 1, "cup")
    work_out(fresh, _BASE)
    out = carry_facts([fresh], stored, _BASE)
    assert (out[0].also_amount, out[0].also_unit) == (fresh.also_amount, fresh.also_unit)


def test_a_fresh_food_survives_a_different_stored_one():
    stored = [_line("1 tsp salt", 1, "tsp", measure_food="y", g_per_ml=1.2).model_dump()]
    out = carry_facts([_line("1 tsp salt", 1, "tsp", measure_food="x")], stored, _BASE)
    assert out[0].measure_food == "x"


def test_a_heading_takes_no_part():
    stored = [_line("1 tsp salt", 1, "tsp", measure_food="salt").model_dump()]
    heading = _line("1 tsp salt", 1, "tsp").model_copy(update={"kind": "heading"})
    assert carry_facts([heading], stored, _BASE)[0].measure_food is None


def test_no_stored_lines_changes_nothing():
    fresh = [_line("1 tsp salt", 1, "tsp")]
    assert carry_facts(fresh, [], _BASE) == fresh


def test_the_inputs_are_not_changed():
    stored = [_line("1 tsp salt", 1, "tsp", measure_food="salt", g_per_ml=1.2).model_dump()]
    fresh = [_line("1 tsp salt", 1, "tsp")]
    carry_facts(fresh, stored, _BASE)
    assert fresh[0].measure_food is None and stored[0]["measure_food"] == "salt"


def test_held_state_takes_a_reply_on_a_volume_line_with_none():
    assert held_state(_line("1 cup milk", 1, "cup"), "liquid") == "liquid"


def test_held_state_never_on_a_counted_line_a_known_state_or_another_word():
    assert held_state(_line("2 eggs", 2, None), "solid") is None
    assert held_state(_line("1 cup milk", 1, "cup", state="solid"), "liquid") is None
    assert held_state(_line("1 cup milk", 1, "cup"), "gas") is None


def test_fill_dicts_writes_the_replys_state_into_a_due_line_with_none():
    lines = [_line("1 cup milk", 1, "cup").model_dump()]
    out = fill_dicts(lines, {0: {"food": "milk", "g_per_ml": 1.03, "state": "liquid"}}, _BASE)
    assert out[0]["state"] == "liquid"


def test_fill_dicts_leaves_a_given_up_lines_state():
    out = fill_dicts([_line("1 cup milk", 1, "cup").model_dump()], {0: {}}, _BASE)
    assert out[0]["state"] is None and out[0]["measure_food"] == ""


# ---------------------------------------------------------------------------
# A line's lead and its "plus" amount read alike (foreign-language recipes D3). measure_facts has no
# public reader of the pair but ``added_amount``, which REFINE sums through.
# ---------------------------------------------------------------------------



def test_lead_and_plus_read_alike():
    de = Convention("de", None)
    added = added_amount("1,5 dl Milch plus 1,5 dl", "dl", de)
    assert added is not None
    assert measure_value(added[0], de) == 1.5 and measure_value(added[1].group("num"), de) == 1.5
    assert _summed_amount(_line("1,5 dl Milch plus 1,5 dl", 1.5, "dl"), de) == 3.0


@pytest.mark.parametrize(
    "text, amount, unit",
    [("2 cups (1.500 g) flour", 2, "cups"), ("3 lb (1.500 g) flour", 3, "lb"), ("1 can (1.500 g) tomatoes", 1, "can")],
)
def test_a_german_grouped_thousand_in_a_second_measure_is_stored_whole(text, amount, unit):
    # Task 3's finding: REFINE's work_out stored 1.5 g here under German.
    line = _line(text, amount, unit)
    work_out(line, Convention("de", None))
    assert (line.also_amount, line.also_unit) == (1500, "g")
    english = _line(text.replace("1.500", "1,500"), amount, unit)
    work_out(english, _BASE)
    assert (english.also_amount, english.also_unit) == (1500, "g")


@pytest.mark.parametrize(
    "text, conv",
    [
        ("2 cups (1\u202f500 g) farine", Convention("fr", None)),
        ("2 cups (1 500 g) farine", Convention("fr", None)),
        ("2 cups (1'500 g) flour", Convention("de", "CH")),
        ("2 cups (1\u2019500 g) flour", Convention("de", "CH")),
    ],
)
def test_a_space_or_apostrophe_grouped_thousand_is_stored_whole(text, conv):
    line = _line(text, 2, "cups")
    work_out(line, conv)
    assert (line.also_amount, line.also_unit) == (1500, "g")


@pytest.mark.parametrize(
    ("line", "conv"),
    [
        ("1'500 g Mehl", Convention("de", "CH")),
        ("1\u2019500 g Mehl", Convention("de", "CH")),
        ("1 500 g Mehl", Convention("fr", None)),
        ("1.500 g Mehl", Convention("de", None)),
    ],
)
def test_a_lines_own_food_starts_after_its_whole_figure(line: str, conv: Convention) -> None:
    """The fallback food is the line without its leading figure, as the recipe's convention writes one."""
    assert check_facts(line, "g", 1500, {"food": "butter"}, conv).food == "mehl"


def test_a_line_keeps_its_facts_when_only_its_grouped_amount_changed() -> None:
    swiss, french = Convention("de", "CH"), Convention("fr", None)
    stored = [_line("1'500 g Mehl", 1500, "g", measure_food="mehl", g_per_ml=0.5).model_dump()]
    assert carry_facts([_line("1'600 g Mehl", 1600, "g")], stored, swiss)[0].g_per_ml == 0.5
    stored = [_line("1 500 g farine", 1500, "g", measure_food="farine", g_per_ml=0.5).model_dump()]
    assert carry_facts([_line("1 600 g farine", 1600, "g")], stored, french)[0].g_per_ml == 0.5
    # Under English a space parts two figures, so the second is a size and the line is a new one.
    assert carry_facts([_line("1 600 g farine", 1600, "g")], stored, _BASE)[0].g_per_ml is None


@pytest.mark.parametrize("language", ["fr", "sv", "en"])
def test_a_changed_can_size_does_not_keep_the_old_cans_weight(language: str) -> None:
    """"1 400 g burk" with an amount of 1 is one 400 g can, never 1400 g, whatever groups the convention writes."""
    conv = Convention(language, None)
    stored = [_line("1 400 g burk tomater", 1, "burk", measure_food="tomater", g_each=400).model_dump()]
    (kept,) = carry_facts([_line("1 800 g burk tomater", 1, "burk")], stored, conv)
    assert (kept.g_each, kept.measure_food) == (None, None)
    (same,) = carry_facts([_line("1 400 g burk tomater", 1, "burk")], stored, conv)
    assert same.g_each == 400


@pytest.mark.parametrize("language", ["fr", "sv"])
def test_two_can_sizes_do_not_take_each_others_facts(language: str) -> None:
    stored = [
        _line("1 400 g burk tomater", 1, "burk", measure_food="tomater", g_each=400).model_dump(),
        _line("1 800 g burk tomater", 1, "burk", measure_food="tomater", g_each=800).model_dump(),
    ]
    fresh = [_line("2 800 g burk tomater", 2, "burk"), _line("1 400 g burk tomater", 1, "burk")]
    assert [x.g_each for x in carry_facts(fresh, stored, Convention(language, None))] == [None, 400]


@pytest.mark.parametrize("language", ["fr", "sv", "en"])
def test_a_can_lines_own_food_is_the_same_under_every_convention(language: str) -> None:
    """The fallback food drops the leading figures; a can's size never joins the count."""
    raw = {"food": "zucchini", "g_each": 400}
    facts = check_facts("1 400 g burk tomater", "burk", 1, raw, Convention(language, None))
    assert (facts.food, facts.g_each) == ("g burk tomater", 400)
