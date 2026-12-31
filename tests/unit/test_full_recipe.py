"""The rules a full recipe must pass before a cook sees it (recipe variations design, section 6, C1 to C4)."""
import json
from pathlib import Path

import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.full_recipe import FullRecipeUnusable, RawDraft, SourceRecipe, check_draft, numbered

_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "full_recipe_draft.json"
_US = Convention("en", "US")
_FR = Convention("fr", "FR")
_DE = Convention("de", "DE")


def _recipe(ingredients=(), steps=(), *, conv=_US, notes="", servings="", prep_time="", cook_time=""):
    return SourceRecipe("A dish", list(ingredients), list(steps), notes, servings, prep_time, cook_time, conv)


def _line(text="", from_=(), mark="changed", factor="1", was="before"):
    return {"text": text, "from": list(from_), "mark": mark, "factor": factor, "was": was}


def _same(*from_):
    return _line("", from_, "same", was="")


def _raw(ingredients=(), steps=(), left_out=(), gaps=(), servings="", prep_time="", cook_time=""):
    return RawDraft.model_validate({
        "ingredients": list(ingredients), "steps": list(steps),
        "left_out": [{"id": i, "reason": r} for i, r in left_out], "gaps": list(gaps),
        "servings": servings, "prep_time": prep_time, "cook_time": cook_time,
    })


def _amount_checks(original, variation, **raw):
    checks = check_draft(_raw(**raw), original, variation)["checks"]
    return [c["text"] for c in checks if c["kind"] == "amount"]


def test_lines_are_numbered_by_recipe_and_kind_and_a_blank_line_gets_no_id():
    recipe = _recipe(["1 egg", "  ", "salt"], ["Beat.", ""])
    assert numbered(recipe, "O") == {"OI1": "1 egg", "OI3": "salt", "OS1": "Beat."}
    assert list(numbered(recipe, "V")) == ["VI1", "VI3", "VS1"]


# C1


def test_a_line_neither_used_nor_left_out_is_a_not_used_check():
    original = _recipe(["1 egg", "6 egg yolks"], ["Beat.", "Rest."])
    variation = _recipe(["salt", "pepper"], ["Season."])
    raw = _raw([_same("OI1"), _line("salt", ["VI1"], "added")], [_same("OS1")], [("VS1", "Not needed.")])
    assert check_draft(raw, original, variation)["checks"] == [
        {"kind": "not_used", "text": "6 egg yolks"},
        {"kind": "not_used", "text": "Rest."},
        {"kind": "not_used", "text": "pepper"},
    ]


def test_an_ingredient_only_a_step_names_is_a_not_used_check():
    original, variation = _recipe(["1 egg", "salt"], ["Beat."]), _recipe(["pepper", "thyme"])
    step = _line("Beat, and season with pepper and thyme.", ["OS1", "OI2", "VI1", "VI2"])
    raw = _raw([_same("OI1")], [step], [("VI2", "Not needed.")])
    assert check_draft(raw, original, variation)["checks"] == [
        {"kind": "not_used", "text": "salt"},
        {"kind": "not_used", "text": "pepper"},
    ]


def test_a_section_header_is_held_to_the_rule_of_an_ingredient():
    original = _recipe(["For the sauce", "1 cup milk"], ["Warm the milk for the sauce."])
    step = _line("Warm the milk.", ["OS1", "OI1"])
    dropped = check_draft(_raw([_same("OI2")], [step]), original, _recipe())
    assert dropped["checks"] == [{"kind": "not_used", "text": "For the sauce"}]
    kept = check_draft(_raw([_same("OI1"), _same("OI2")], [step]), original, _recipe())
    assert kept["checks"] == []


def test_an_ingredient_a_step_and_an_ingredient_line_name_is_used():
    original, variation = _recipe(["salt"], ["Beat."]), _recipe(["pepper"])
    raw = _raw([_line("salt and pepper", ["OI1", "VI1"])], [_line("Beat and season.", ["OS1", "OI1", "VI1"])])
    assert check_draft(raw, original, variation)["checks"] == []


def test_a_step_any_line_names_is_used():
    original, variation = _recipe(["1 egg"], ["Beat.", "Rest."]), _recipe(steps=["Add salt.", "Serve."])
    raw = _raw([_line("1 egg, beaten and salted", ["OI1", "OS1", "VS1"])], [_line("Rest and serve.", ["OS2", "VS2"])])
    assert check_draft(raw, original, variation)["checks"] == []


def test_a_left_out_line_is_shown_with_its_recipe_part_text_and_reason():
    raw = _raw(
        [_line("salt", ["OI1"])], [_line("Season.", mark="added")],
        [("OI1", "Replaced."), ("VS1", "A pointer.")],
    )
    draft = check_draft(raw, _recipe(["1 egg"]), _recipe(steps=["As before."]))
    assert draft["checks"] == []
    assert draft["left_out"] == [
        {"recipe": "original", "part": "ingredient", "text": "1 egg", "reason": "Replaced."},
        {"recipe": "variation", "part": "step", "text": "As before.", "reason": "A pointer."},
    ]


# C2


@pytest.mark.parametrize(
    "source, text, factor, passes",
    [
        ("3 cups milk", "7 cups milk", "1", False),
        ("1 cup milk", "2 cups milk", "2", True),
        ("1 cup milk", "2 cups milk", "1", False),
        ("1/2 teaspoon salt", "1/2 teaspoon salt, heaped", "1", True),
        ("1/2 teaspoon salt", "1/4 teaspoon salt", "1/2", True),
        ("1/3 cup oil", "1 cup oil", "3", True),
        ("1 1/2 cups milk", "3 cups milk", "2", True),
        ("1 1/2 cups milk", "2 cups milk", "2", False),
        ("1 cup milk", "2 cups milk", "double", False),
        ("1 cup milk", "2 cups milk", "2/0", False),
        ("1 cup milk", "2 cups milk", " 2.0 ", True),
        ("1 cup milk", "1000 cups milk", "1e3", False),  # a power could be too large to work out
        ("1 / 2 cup milk", "8 cups milk", "4", False),  # a typeset fraction, its slash spaced
        ("1 1 ⁄ 2 cups milk", "3 cups milk", "2", True),
        ("1 cup milk", "1 cup milk, warm", "double", True),
        ("two eggs", "2 eggs, beaten", "1", True),
        ("1 cup milk or 1/2 cup cream", "1 1/2 cups milk and cream", "1", True),
    ],
)
def test_a_figure_is_in_a_recipe_or_is_a_sum_on_its_source_line(source, text, factor, passes):
    checks = _amount_checks(_recipe([source]), _recipe(), ingredients=[_line(text, ["OI1"], factor=factor)])
    assert checks == ([] if passes else [text])


def test_a_factor_too_large_to_work_out_counts_as_1():
    raw = [_line("2 cups milk", ["OI1"], factor="1e999999999")]
    assert _amount_checks(_recipe(["1 cup milk"]), _recipe(), ingredients=raw) == ["2 cups milk"]


def test_a_figure_too_long_to_be_a_number_is_a_check():
    text = "9" * 400 + " cups milk"
    assert _amount_checks(_recipe(["1 cup milk"]), _recipe(), ingredients=[_line(text, ["OI1"])]) == [text]


def test_a_recipe_whose_language_is_not_known_is_refused_whatever_it_writes():
    with pytest.raises(ValueError, match="language"):
        _recipe(["salt"], conv=Convention(None, None))


def test_a_sum_reads_only_the_lines_it_names():
    original = _recipe(["3 eggs", "1 cup milk"])
    text = "6 cups milk"
    assert _amount_checks(original, _recipe(), ingredients=[_line(text, ["OI2"], factor="2")]) == [text]
    assert _amount_checks(original, _recipe(), ingredients=[_line(text, ["OI1"], factor="2")]) == []


def test_every_figure_of_a_line_must_hold():
    text = "Bake at 190 degrees for 20 minutes."
    original = _recipe(steps=["Bake for 20 minutes."])
    assert _amount_checks(original, _recipe(), steps=[_line(text, ["OS1"])]) == [text]


def test_a_figure_from_the_notes_of_either_recipe_is_found():
    variation = _recipe(notes="Bake for 40 minutes.")
    assert _amount_checks(_recipe(), variation, steps=[_line("Bake for 40 minutes.", mark="added")]) == []


def test_a_step_may_give_an_amount_of_the_full_recipes_own_ingredient_list():
    """The step's sources are steps, so its own sum cannot explain the halved butter it names."""
    original = _recipe(["1 1/2 Tb butter"], ["Melt the butter."])
    butter = _line("3/4 Tb butter", ["OI1"], factor="1/2")
    step = "Melt the 3/4 Tb butter."
    assert _amount_checks(original, _recipe(), ingredients=[butter], steps=[_line(step, ["OS1"])]) == []
    wrong = "Melt the 5/8 Tb butter."
    assert _amount_checks(original, _recipe(), ingredients=[butter], steps=[_line(wrong, ["OS1"])]) == [wrong]


def test_an_ingredient_line_that_is_a_check_explains_no_step():
    original = _recipe(["1 1/2 Tb butter"], ["Melt the butter."])
    butter, step = "5/8 Tb butter", "Melt the 5/8 Tb butter."
    assert _amount_checks(
        original, _recipe(), ingredients=[_line(butter, ["OI1"], factor="1/2")], steps=[_line(step, ["OS1"])],
    ) == [butter, step]


def test_an_ingredient_line_explains_no_other_ingredient_line():
    original = _recipe(["1 1/2 Tb butter", "1 Tb oil"], ["Melt."])
    oil = "3/4 Tb oil"
    lines = [_line("3/4 Tb butter", ["OI1"], factor="1/2"), _line(oil, ["OI2"])]
    assert _amount_checks(original, _recipe(), ingredients=lines, steps=[_same("OS1")]) == [oil]


def _steps_doubted(original, variation, ingredients, *steps):
    """The amount checks of steps that name no source, beside ingredient lines that must all hold."""
    return _amount_checks(original, variation, ingredients=ingredients, steps=[_line(s, mark="added") for s in steps])


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize(
    "listed, letter, factor, right, wrong",
    [
        ("3,000 g flour", "O", "2", "Sift the 3000 g flour.", "Sift the 3 g flour."),
        ("1,500 g flour", "O", "1", "Sift the 1500 g flour.", "Sift the 1.5 g flour."),
        ("2,500 kg potatoes", "V", "2", "Peel the 2.5 kg potatoes.", "Peel the 2500 kg potatoes."),
        ("1,250 kg potatoes", "V", "1", "Peel the 1.25 kg potatoes.", "Peel the 1250 kg potatoes."),
    ],
)
def test_a_step_repeats_a_listed_amount_as_the_convention_that_made_it_hold_reads_it(
    listed, letter, factor, right, wrong, swapped,
):
    """A thousand under one recipe's convention is a one under the other's: the list gives one of them alone."""
    pair = [_recipe(["1,500 g flour"]), _recipe(["1,250 kg potatoes"], conv=_DE)]
    if swapped:
        pair.reverse()
        letter = {"O": "V", "V": "O"}[letter]
    lines = [_line(listed, [f"{letter}I1"], factor=factor)]
    assert _steps_doubted(*pair, lines, right) == []
    assert _steps_doubted(*pair, lines, wrong) == [wrong]


def test_a_same_line_gives_a_step_its_amount_by_the_originals_convention_alone():
    original, variation = _recipe(["1,500 g flour"]), _recipe(["2 Eier"], conv=_DE)
    right, wrong = "Sift the 1500 g flour.", "Sift the 1.5 g flour."
    assert _steps_doubted(original, variation, [_same("OI1")], right, wrong) == [wrong]


def test_a_step_may_repeat_a_same_line_beside_an_amount_of_the_variation():
    """No one convention reads both figures, so the step holds only because the line kept as it was is listed."""
    original, variation = _recipe(["1,500 g flour"]), _recipe(steps=["Mix in 1,250 kg potatoes."], conv=_DE)
    right = "Mix the 1,500 g flour with the 1,250 kg potatoes."
    wrong = "Mix the 1,750 g flour with the 1,250 kg potatoes."
    assert _steps_doubted(original, variation, [_same("OI1")], right, wrong) == [wrong]


def test_a_listed_line_that_holds_under_both_conventions_gives_both_its_readings():
    original, variation = _recipe(["1,500 g flour"]), _recipe(["1,500 kg potatoes"], conv=_DE)
    both = [_line("3,000 g flour, or as many kg potatoes", ["OI1", "VI1"], factor="2")]
    wrong = "Weigh out 30 g."
    assert _steps_doubted(original, variation, both, "Weigh out 3000 g.", "Weigh out 3 kg.", wrong) == [wrong]


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize("factor, flour, potatoes", [("1", "1,500", "1,250"), ("2", "3,000", "2,500")])
def test_a_step_may_repeat_two_listed_lines_of_two_conventions(factor, flour, potatoes, swapped):
    """Each figure is read as the line it repeats is, for no one convention reads both."""
    pair, ids = [_recipe(["1,500 g flour"]), _recipe(["1,250 kg potatoes"], conv=_DE)], ["OI1", "VI1"]
    if swapped:
        pair.reverse()
        ids.reverse()
    lines = [
        _line(f"{flour} g flour", [ids[0]], factor=factor),
        _line(f"{potatoes} kg potatoes", [ids[1]], factor=factor),
    ]
    assert _steps_doubted(*pair, lines, f"Mix the {flour} g flour with the {potatoes} kg potatoes.") == []
    wrong = f"Mix the {flour} g flour with the 9,750 kg potatoes."
    assert _steps_doubted(*pair, lines, wrong) == [wrong]


def test_a_step_may_write_a_listed_amount_in_the_other_recipes_way():
    original, variation = _recipe(["1,500 g flour"]), _recipe(["2 Eier"], conv=_DE)
    lines = [_line("3,000 g flour", ["OI1"], factor="2")]
    wrong = "Sift the 4.000 g flour."
    assert _steps_doubted(original, variation, lines, "Sift the 3.000 g flour.", wrong) == [wrong]


@pytest.mark.parametrize("step, passes", [
    ("Boil the 1.25 l water.", True),
    ("Boil the 1,250 l water.", True),  # word for word, though the step alone writes no decimal comma
    ("Boil the 1250 l water.", False),
])
def test_a_decimal_comma_in_a_listed_line_settles_what_a_step_may_repeat(step, passes):
    """With no region, "1,250" beside "1,5" is one and a quarter, in the list as in the line's own check."""
    original = _recipe(["2.5 l water and 3 l milk"], conv=Convention("en", None))
    lines = [_line("1,250 l water and 1,5 l milk", ["OI1"], factor="1/2")]
    assert _steps_doubted(original, _recipe(), lines, step) == ([] if passes else [step])


def test_a_listed_line_written_as_a_check_is_explains_no_step():
    """Lines are told apart by their words: one doubted line takes its twin with it, which can add a doubt only."""
    original = _recipe(["1 1/2 Tb butter", "1 Tb butter"])
    butter, step = "3/4 Tb butter", "Melt the 3/4 Tb butter."
    lines = [_line(butter, ["OI1"], factor="1/2"), _line(butter, ["OI2"])]
    assert _steps_doubted(original, _recipe(), lines[:1], step) == []
    assert _steps_doubted(original, _recipe(), lines, step) == [butter, step]
    assert _steps_doubted(original, _recipe(), lines[::-1], step) == [butter, step]


def test_servings_and_times_do_not_repeat_the_ingredient_list():
    original = _recipe(["4 eggs"], servings="6")
    doubled = [_line("8 eggs", ["OI1"], factor="2")]
    wrong = {"servings": "8", "prep_time": "8 minutes", "cook_time": "8 hours"}
    assert _amount_checks(original, _recipe(), ingredients=doubled, **wrong) == ["8", "8 minutes", "8 hours"]


def test_servings_and_times_are_checked_against_both_recipes():
    original, variation = _recipe(servings="4", cook_time="35 minutes"), _recipe(prep_time="10 minutes")
    good = {"servings": "4", "prep_time": "10 minutes", "cook_time": "35 minutes"}
    assert _amount_checks(original, variation, **good) == []
    bad = {"servings": "7", "prep_time": "11 minutes", "cook_time": "36 minutes"}
    assert _amount_checks(original, variation, **bad) == ["7", "11 minutes", "36 minutes"]


def test_each_recipe_is_read_by_its_own_region():
    original, variation = _recipe(["1,500 g flour"]), _recipe(["1,500 kg potatoes"], conv=_DE)
    both = "1500 g flour with 1.5 kg potatoes"
    assert _amount_checks(original, variation, ingredients=[_line(both, ["OI1", "VI1"])]) == []
    # The same words in two recipes of one region give one of the two figures only.
    same_region = _recipe(["1,500 kg potatoes"])
    assert _amount_checks(original, same_region, ingredients=[_line(both, ["OI1", "VI1"])]) == [both]


def test_a_sum_reads_a_source_line_by_its_own_recipes_region():
    original, variation = _recipe(["1,500 g flour"]), _recipe(["1,500 kg potatoes"], conv=_DE)
    for text, source in (("3000 g flour", "OI1"), ("3 kg potatoes", "VI1")):
        assert _amount_checks(original, variation, ingredients=[_line(text, [source], factor="2")]) == []
    assert _amount_checks(original, variation, ingredients=[_line("3 g flour", ["OI1"], factor="2")]) == ["3 g flour"]


def test_a_decimal_comma_in_the_line_itself_settles_its_other_figures():
    """As ``unmatched_numbers`` decides it: with no region, "1,500" beside "1,5" is one and a half."""
    text = "1,500 l water and 1,5 l milk"
    original = _recipe(["3 l water and milk"], conv=Convention("en", None))
    assert _amount_checks(original, _recipe(), ingredients=[_line(text, ["OI1"], factor="1/2")]) == []


@pytest.mark.parametrize("swapped", [False, True])
@pytest.mark.parametrize(
    "english, french, passes",
    [
        ("1 egg", "2 oeufs", False),  # one reading misses "500", the other "1 500": no figure in common
        ("1 egg", "1 500 g de farine", True),
        ("1,500 g flour", "2 oeufs", True),
    ],
)
def test_a_figure_two_conventions_split_differently(english, french, passes, swapped):
    pair = [_recipe(steps=[english]), _recipe(steps=[french], conv=_FR)]
    if swapped:
        pair.reverse()
    text = "1 500 g flour"
    assert _amount_checks(*pair, steps=[_line(text, mark="added")]) == ([] if passes else [text])


def test_a_figure_that_ends_one_line_does_not_group_with_the_next():
    original = _recipe(["250 g de farine"], conv=_FR, servings="4")
    text = "250 g de farine de blé"
    assert _amount_checks(original, _recipe(conv=_FR), ingredients=[_line(text, ["OI1"])], servings="4") == []


@pytest.mark.parametrize("mark", ["added", "changed"])
@pytest.mark.parametrize("text", ["1 cup milk", "salt", "7 cups raisins"])
def test_an_ingredient_that_names_no_source_is_one_amount_check_whatever_its_figures(text, mark):
    original = _recipe(["1 cup milk"], ["Stir."])
    assert _amount_checks(original, _recipe(), ingredients=[_line(text, mark=mark)], steps=[_same("OS1")]) == [text]


def test_a_step_that_names_no_source_is_checked_by_its_figures_alone():
    steps = [_line("Stir for 5 minutes.", mark="added"), _line("Stir for 6 minutes.", mark="added")]
    assert _amount_checks(_recipe(steps=["Bake for 5 minutes."]), _recipe(), steps=steps) == ["Stir for 6 minutes."]


# C3


def test_a_same_line_is_the_named_lines_own_text():
    original = _recipe(["1 cup  milk"], ["Stir."])
    variation = _recipe(["milk, as before"])
    raw = _raw([_line("2 cups cream", ["VI1", "OI1"], "same", was="x")], [_same("OS1")])
    draft = check_draft(raw, original, variation)
    assert draft["ingredients"] == [{"text": "1 cup  milk", "mark": "same", "was": ""}]
    assert draft["steps"] == [{"text": "Stir.", "mark": "same", "was": ""}]
    assert draft["checks"] == []


@pytest.mark.parametrize("factor, checks", [
    ("2", ["1 cup milk"]), ("1/2", ["1 cup milk"]), ("1", []), ("1.0", []), ("", []), ("double", []),
])
def test_a_same_line_with_a_factor_is_the_originals_text_and_an_amount_check(factor, checks):
    raw = _raw([_line("2 cups milk", ["OI1"], "same", factor)])
    draft = check_draft(raw, _recipe(["1 cup milk"]), _recipe())
    assert draft["ingredients"] == [{"text": "1 cup milk", "mark": "same", "was": ""}]
    assert draft["checks"] == [{"kind": "amount", "text": text} for text in checks]


def test_a_same_line_that_names_its_line_twice_names_one_line():
    draft = check_draft(_raw([_same("OI1", "OI1")]), _recipe(["1 egg"]), _recipe())
    assert draft["ingredients"] == [{"text": "1 egg", "mark": "same", "was": ""}]


@pytest.mark.parametrize("from_", [[], ["VI1"], ["OI1", "OI2"], ["OS1"]])
def test_a_same_ingredient_that_does_not_name_one_ingredient_of_the_original_is_unusable(from_):
    raw = _raw([_same(*from_)], [_same("OS1")])
    with pytest.raises(FullRecipeUnusable, match="ingredient 1 is marked same"):
        check_draft(raw, _recipe(["1 egg", "salt"], ["Beat."]), _recipe(["salt"]))


@pytest.mark.parametrize("from_", [["OI1"], ["OS1", "OS2"], ["OS1", "OS2", "OI1"]])
def test_a_same_step_that_does_not_name_one_step_of_the_original_is_unusable(from_):
    with pytest.raises(FullRecipeUnusable, match="step 1 is marked same"):
        check_draft(_raw([_same("OI1")], [_same(*from_)]), _recipe(["1 egg"], ["Beat.", "Rest."]), _recipe())


def test_a_same_step_may_name_ingredients_beside_its_step():
    """An import can put a book's method among its ingredients, so "Drain." is a step and two ingredients."""
    original = _recipe(["2 lbs. peas", "Drain.", "Drain."], ["Boil the peas.", "Drain."])
    raw = _raw([_same("OI1")], [_same("OS1", "OI1"), _same("OS2", "OI2", "OI3")])
    draft = check_draft(raw, original, _recipe())
    assert [step["text"] for step in draft["steps"]] == ["Boil the peas.", "Drain."]
    # What only the step names is still pointed out: the draft's list does not have it.
    assert draft["checks"] == [{"kind": "not_used", "text": "Drain."}] * 2


def test_a_step_that_only_a_same_ingredient_names_is_a_not_used_check():
    """The line's text is the ingredient's own, so the step's words are nowhere in the draft."""
    original = _recipe(["1 egg"], ["Beat the egg.", "Rest."])
    draft = check_draft(_raw([_same("OI1", "OS1")], [_same("OS2")]), original, _recipe())
    assert draft["ingredients"] == [{"text": "1 egg", "mark": "same", "was": ""}]
    assert draft["checks"] == [{"kind": "not_used", "text": "Beat the egg."}]


@pytest.mark.parametrize("mark", ["added", "changed"])
@pytest.mark.parametrize("part", ["ingredients", "steps"])
def test_an_added_or_changed_line_with_no_text_is_unusable(mark, part):
    lines = {"ingredients": [_same("OI1")], part: [_line(" ", ["OI1"], mark)]}
    with pytest.raises(FullRecipeUnusable, match="has no text"):
        check_draft(_raw(**lines), _recipe(["1 egg"]), _recipe())


def test_a_changed_line_that_does_not_say_what_it_was_gets_the_originals_text():
    original = _recipe(["1 egg", "salt"], ["Beat.", "Rest."])
    variation = _recipe(["pepper"])
    raw = _raw(
        [_line("egg, salt and pepper", ["OI1", "VI1", "OI2"], was=" "), _line("pepper", ["VI1"], was="")],
        [_line("Beat and rest.", ["OS1", "OS2"], was="")],
    )
    draft = check_draft(raw, original, variation)
    assert draft["ingredients"] == [
        {"text": "egg, salt and pepper", "mark": "changed", "was": "1 egg; salt"},
        {"text": "pepper", "mark": "added", "was": ""},
    ]
    assert draft["steps"] == [{"text": "Beat and rest.", "mark": "changed", "was": "Beat. Rest."}]


@pytest.mark.parametrize(
    "from_, was, shown",
    [
        (["OI1"], "grated cheese", "grated cheese"),
        (["OI1", "VI1"], " ", "1 cup grated cheese"),
    ],
)
def test_an_added_line_that_names_a_line_of_the_original_is_a_changed_one(from_, was, shown):
    raw = _raw([_line("bread crumbs", from_, "added", was=was)], left_out=[("VI1", "Used above.")])
    draft = check_draft(raw, _recipe(["1 cup grated cheese"]), _recipe(["bread crumbs"]))
    assert draft["ingredients"] == [{"text": "bread crumbs", "mark": "changed", "was": shown}]
    assert draft["checks"] == []


@pytest.mark.parametrize("was, mark, shown", [(" ", "added", ""), ("grated cheese", "changed", "grated cheese")])
def test_an_added_line_from_the_variation_alone_is_changed_only_when_the_model_says_what_it_was(was, mark, shown):
    raw = _raw([_line("bread crumbs", ["VI1"], "added", was=was)])
    draft = check_draft(raw, _recipe(), _recipe(["bread crumbs"]))
    assert draft["ingredients"] == [{"text": "bread crumbs", "mark": mark, "was": shown}]


@pytest.mark.parametrize("mark", ["added", "changed"])
@pytest.mark.parametrize(
    "from_, factor, was, shown",
    [
        (["VI1"], "3", "", {"mark": "changed", "was": "1 cup cheese"}),
        (["OI1", "VI1"], "3", " ", {"mark": "changed", "was": "1 cup milk; 1 cup cheese"}),
        (["VI1"], "3", "1 cup", {"mark": "changed", "was": "1 cup"}),
        (["VI1", "VS1"], "3", "", {"mark": "changed", "was": "1 cup cheese"}),
        (["VS1"], "3", "", {"mark": "added", "was": ""}),
        (["VI1"], "1", "", {"mark": "added", "was": ""}),
        (["OI1", "VI1"], "1", "", {"mark": "changed", "was": "1 cup milk"}),
    ],
)
def test_a_multiplied_line_was_every_line_it_names_the_variations_too(mark, from_, factor, was, shown):
    original, variation = _recipe(["1 cup milk"]), _recipe(["1 cup cheese"], ["Grate."])
    raw = _raw([_line("3 cups cheese", from_, mark, factor, was)], [_line("Grate.", ["VS1"], "added")])
    assert check_draft(raw, original, variation)["ingredients"] == [{"text": "3 cups cheese", **shown}]


def test_a_multiplied_step_was_every_step_it_names():
    original, variation = _recipe(steps=["Bake for 10 minutes."]), _recipe(steps=["Rest for 5 minutes."])
    raw = _raw(steps=[_line("Bake for 20 minutes and rest for 10.", ["OS1", "VS1"], factor="2", was="")])
    assert check_draft(raw, original, variation)["steps"][0]["was"] == "Bake for 10 minutes. Rest for 5 minutes."


@pytest.mark.parametrize("mark", ["added", "changed"])
@pytest.mark.parametrize(
    "from_, was, shown",
    [
        (["VS1", "OI1"], "", {"mark": "added", "was": ""}),
        (["VS1", "OI1"], "Stir.", {"mark": "changed", "was": "Stir."}),
        (["VS1", "OI1", "OS1"], "", {"mark": "changed", "was": "Beat."}),
    ],
)
def test_a_step_was_only_a_step(mark, from_, was, shown):
    raw = _raw([_same("OI1")], [_line("Stir in the salt.", from_, mark, was=was)])
    draft = check_draft(raw, _recipe(["1 teaspoon salt"], ["Beat."]), _recipe(steps=["Stir in the salt."]))
    assert draft["steps"] == [{"text": "Stir in the salt.", **shown}]


@pytest.mark.parametrize("mark", ["added", "changed"])
@pytest.mark.parametrize(
    "from_, shown",
    [
        (["OS1"], {"mark": "added", "was": ""}),
        (["OS1", "OI1"], {"mark": "changed", "was": "1 egg"}),
    ],
)
def test_an_ingredient_was_only_an_ingredient(mark, from_, shown):
    raw = _raw([_line("salt", from_, mark, was="")], [_same("OS1")])
    draft = check_draft(raw, _recipe(["1 egg"], ["Season."]), _recipe())
    assert draft["ingredients"] == [{"text": "salt", **shown}]


# C4


@pytest.mark.parametrize(
    "raw",
    [
        {"ingredients": [_line("1 egg", ["OI1", "OI9"])]},
        {"ingredients": [_same("OI1")], "steps": [_line("Beat.", ["the beaten egg"], "added")]},
        {"ingredients": [_same("OI1", "VI9")]},
        {"ingredients": [_same("OI1")], "left_out": [("OI2", "Blank.")]},
    ],
)
def test_a_source_that_does_not_exist_is_unusable_and_the_error_holds_no_recipe_text(raw):
    with pytest.raises(FullRecipeUnusable, match="names a source line that does not exist") as raised:
        check_draft(_raw(**raw), _recipe(["1 egg", ""]), _recipe())
    assert "egg" not in str(raised.value)


# An empty answer


@pytest.mark.parametrize("letter", ["O", "V"])
@pytest.mark.parametrize("missing, kind", [("ingredient", "I"), ("step", "S")])
def test_an_answer_without_a_part_that_either_recipe_has_is_unusable(missing, kind, letter):
    lines = {
        "ingredients": [_line("1 egg", [f"{letter}I1"], "added")],
        "steps": [_line("Beat.", [f"{letter}S1"], "added")],
    }
    lines[f"{missing}s"] = []
    pair = [_recipe(["1 egg"], ["Beat."]), _recipe()]
    if letter == "V":
        pair.reverse()
    with pytest.raises(FullRecipeUnusable, match=f"has no {missing}"):
        check_draft(_raw(**lines, left_out=[(f"{letter}{kind}1", "Gone.")]), *pair)


def test_a_part_neither_recipe_has_may_be_missing():
    only_steps = check_draft(_raw(steps=[_same("OS1")]), _recipe([" "], ["Beat."]), _recipe([""]))
    assert (only_steps["ingredients"], len(only_steps["steps"])) == ([], 1)
    only_ingredients = check_draft(_raw([_same("OI1")]), _recipe(["1 egg"], [" "]), _recipe(steps=[""]))
    assert (len(only_ingredients["ingredients"]), only_ingredients["steps"]) == (1, [])


# The wire draft


def test_only_five_gaps_are_sent():
    gaps = [f"Gap {letter}." for letter in "abcdef"]
    assert check_draft(_raw(gaps=gaps), _recipe(), _recipe())["gaps"] == gaps[:5]
    assert check_draft(_raw(gaps=["", *gaps[:3], " \n", *gaps[3:]]), _recipe(), _recipe())["gaps"] == gaps[:5]


def test_the_fixture_has_the_shape_of_a_checked_draft():
    """The fixture is one that Cayenne's tests read too, so it must be what ``check_draft`` really gives."""
    original = _recipe(
        ["1 cup minced onions", "1 teaspoon salt", "1 cup grated cheese", "6 egg yolks"],
        ["Cook the onions gently for 20 minutes.", "Bake for 10 minutes."],
    )
    crumbs = "1/4 cup white bread crumbs"
    variation = _recipe([crumbs], ["Bake for 15 minutes with the crumbs."], cook_time="35 minutes")
    raw = _raw(
        [
            _line("2 cups minced onions", ["OI1"], factor="2",
                  was="1 cup; doubled, 2 cups of sauce are needed and this makes 1"),
            _line(crumbs, ["VI1"], "added", was=""),
            _same("OI2"),
            _line("3 tablespoons butter", mark="added", was=""),
        ],
        [_same("OS1"), _line("Stir in the crumbs and bake for 15 minutes.", ["OS2", "VS1"], was="")],
        [("OI3", "The variation uses bread crumbs instead.")],
        ["Neither recipe gives the oven temperature."],
        cook_time="35 minutes",
    )
    draft = check_draft(raw, original, variation)
    # The fixture's butter is a check alone; a real one is also a line of the draft.
    assert draft["ingredients"].pop() == {"text": "3 tablespoons butter", "mark": "added", "was": ""}
    assert draft == json.loads(_FIXTURE.read_text(encoding="utf-8"))
