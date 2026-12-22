"""The Fat Token grammar and the checks on what REFINE says (Cayenne's direction amounts design)."""
import logging

import pytest

from recipeparser.core.fat_tokens import (
    TempValue,
    Use,
    check_mentions,
    is_pan_id,
    is_quantity,
    is_special_id,
    is_tagged,
    is_temp_id,
    pan_token,
    parse_temp_value,
    parse_use,
    splice_mentions,
    strip_fat_tokens,
    temp_token,
)
from recipeparser.models import DirectionMention, StructuredIngredient, TokenizedDirection

FLOUR = StructuredIngredient(id="ing_02", kind="ingredient", amount=0.75, unit="cup", name="all-purpose flour",
                             fallback_string="3/4 cup (90 g) all-purpose flour",
                             also_amount=90, also_unit="g")
RICOTTA = StructuredIngredient(id="ing_01", kind="ingredient", amount=425, unit="g",
                               name="ricotta cheese, preferably whole milk",
                               fallback_string="425 g ricotta cheese, preferably whole milk")
SALT = StructuredIngredient(id="ing_03", kind="ingredient", name="Kosher salt", fallback_string="Kosher salt")
GNOCCHI = [RICOTTA, FLOUR, SALT]
GNOCCHI_STEPS = [
    "Drain the ricotta overnight.",
    "Add about 1/2 cup (60 g) flour and stir; add more flour until the mixture forms a very sticky dough.",
    "Salt the water.",
]


def _d(*texts):
    return [TokenizedDirection(step=i + 1, kind="step", text=t) for i, t in enumerate(texts)]


@pytest.mark.parametrize("raw, expected", [
    (None, Use("legacy")),
    ("all", Use("all")),
    (" REST ", Use("rest")),
    ("none", Use("none")),
    ("0.5 cup", Use("part", 0.5, "cup")),
    ("60 g", Use("part", 60.0, "g")),
    ("2", Use("part", 2.0, None)),
    ("50ml", Use("part", 50.0, "ml")),
    ("0.5cup", Use("part", 0.5, "cup")),
    ("1/2 cup", Use("invalid")),
    ("0 cup", Use("invalid")),
    ("some", Use("invalid")),
])
def test_parse_use(raw, expected):
    assert parse_use(raw) == expected


def test_strip_gives_the_words_back_for_both_forms():
    text = "Mix {{ing_01|flour}} and {{ing_02|1/2 cup|0.5 cup}} sugar."
    assert strip_fat_tokens(text) == "Mix flour and 1/2 cup sugar."


def test_is_tagged():
    assert is_tagged(_d("Mix {{ing_01|flour|all}}.", "Bake."))
    assert not is_tagged(_d("Mix {{ing_01|flour|all}} and {{ing_02|eggs}}."))
    assert not is_tagged(_d("Bake."))


class TestCheckMentions:
    def test_a_consistent_recipe_is_unchanged(self):
        directions = _d(
            "Drain the {{ing_01|ricotta|all}} overnight.",
            "Add about {{ing_02|1/2 cup (60 g)|0.5 cup}} flour; add more {{ing_02|flour|none}}.",
        )
        assert check_mentions(GNOCCHI, directions) == (directions, [])

    def test_demotes_an_unparseable_amount(self):
        checked, demotions = check_mentions(GNOCCHI, _d("Add {{ing_02|half a cup|half a cup}} flour."))
        assert checked[0].text == "Add {{ing_02|half a cup|none}} flour."
        assert len(demotions) == 1

    def test_demotes_every_part_and_the_rest_when_parts_exceed_the_line(self):
        checked, _ = check_mentions(GNOCCHI, _d(
            "Add {{ing_02|1/2 cup|0.5 cup}} flour, then {{ing_02|1/2 cup|0.5 cup}} more.",
            "Dust with the remaining {{ing_02|flour|rest}}.",
        ))
        assert [d.text for d in checked] == [
            "Add {{ing_02|1/2 cup|none}} flour, then {{ing_02|1/2 cup|none}} more.",
            "Dust with the remaining {{ing_02|flour|none}}.",
        ]

    def test_allows_about_five_percent_over_and_skips_units_it_cannot_compare(self):
        within = _d("Add {{ing_02|3/4 cup|0.78 cups}} flour.")
        assert check_mentions(GNOCCHI, within)[1] == []
        other_unit = _d("Add {{ing_02|200 g|200 g}} flour.")
        assert check_mentions(GNOCCHI, other_unit)[1] == []

    def test_demotes_all_beside_a_part(self):
        directions = _d("Add {{ing_02|1/2 cup|0.5 cup}} flour.", "Knead in {{ing_02|the flour|all}}.")
        checked, _ = check_mentions(GNOCCHI, directions)
        assert checked[1].text == "Knead in {{ing_02|the flour|none}}."

    def test_leaves_legacy_tokens_alone(self):
        directions = _d("Mix {{ing_02|flour}} and more {{ing_02|flour}}.")
        assert check_mentions(GNOCCHI, directions) == (directions, [])


class TestSpliceMentions:
    def test_tags_the_gnocchi_without_changing_a_word(self):
        mentions = [
            DirectionMention(step=1, quote="ricotta", ingredient_id="ing_01", use="all"),
            DirectionMention(step=2, quote="1/2 cup (60 g)", ingredient_id="ing_02", use="0.5 cup"),
            DirectionMention(step=2, quote="flour", context="add more flour until", ingredient_id="ing_02", use="none"),
            DirectionMention(step=3, quote="Salt", ingredient_id="ing_03", use="None"),
        ]
        directions, dropped = splice_mentions(
            GNOCCHI_STEPS, mentions, ["ing_01", "ing_02", "ing_03"], ["step"] * len(GNOCCHI_STEPS)
        )
        assert dropped == []
        assert [d.text for d in directions] == [
            "Drain the {{ing_01|ricotta|all}} overnight.",
            "Add about {{ing_02|1/2 cup (60 g)|0.5 cup}} flour and stir; add more {{ing_02|flour|none}} until the "
            "mixture forms a very sticky dough.",
            "{{ing_03|Salt|none}} the water.",
        ]
        assert [strip_fat_tokens(d.text) for d in directions] == GNOCCHI_STEPS
        assert [d.step for d in directions] == [1, 2, 3]

    def test_places_a_repeated_word_after_the_previous_token(self):
        mentions = [
            DirectionMention(step=1, quote="flour", context="Sift flour,", ingredient_id="ing_02", use="0.5 cup"),
            DirectionMention(step=1, quote="flour", context="rest of the flour.", ingredient_id="ing_02", use="rest"),
        ]
        directions, _ = splice_mentions(["Sift flour, then add the rest of the flour."], mentions, ["ing_02"], ["step"])
        assert directions[0].text == "Sift {{ing_02|flour|0.5 cup}}, then add the rest of the {{ing_02|flour|rest}}."

    def test_without_context_places_only_an_unambiguous_quote(self):
        steps = ["Add 1/2 cup flour; add more flour until sticky."]
        mentions = [
            DirectionMention(step=1, quote="1/2 cup", ingredient_id="ing_02", use="0.5 cup"),
            DirectionMention(step=1, quote="flour", ingredient_id="ing_02", use="none"),
        ]
        directions, dropped = splice_mentions(steps, mentions, ["ing_02"], ["step"] * len(steps))
        assert directions[0].text == "Add {{ing_02|1/2 cup|0.5 cup}} flour; add more flour until sticky."
        assert len(dropped) == 1

    def test_a_context_that_is_not_in_the_step_falls_back_to_the_quote(self):
        mentions = [DirectionMention(step=1, quote="flour", context="stir in flour", ingredient_id="ing_02", use="all")]
        directions, _ = splice_mentions(["Add the flour."], mentions, ["ing_02"], ["step"])
        assert directions[0].text == "Add the {{ing_02|flour|all}}."

    def test_drops_what_it_cannot_place_and_keeps_the_text(self):
        mentions = [
            DirectionMention(step=1, quote="plain flour", ingredient_id="ing_02", use="all"),
            DirectionMention(step=1, quote="flour", ingredient_id="ghost", use="all"),
            DirectionMention(step=1, quote="fl|our", ingredient_id="ing_02", use="all"),
            DirectionMention(step=9, quote="flour", ingredient_id="ing_02", use="all"),
        ]
        directions, dropped = splice_mentions(["Add the flour."], mentions, ["ing_02"], ["step"])
        assert directions[0].text == "Add the flour."
        assert len(dropped) == 4


def test_refine_demotes_and_logs(caplog):
    from recipeparser.core.stages.refine import _check_mentions
    from recipeparser.models import CayenneRefinement
    refinement = CayenneRefinement(
        title="Gnocchi", base_servings=4, structured_ingredients=GNOCCHI,
        tokenized_directions=_d("Add {{ing_02|1/2 cup|0.5 cup}} flour.", "Knead in {{ing_02|the flour|all}}."),
    )
    with caplog.at_level(logging.WARNING):
        _check_mentions(refinement)
    assert refinement.tokenized_directions[1].text == "Knead in {{ing_02|the flour|none}}."
    assert "Gnocchi" in caplog.text


# The first live sample (2026-10-02, 20 recipes) showed the model putting amounts on names, the whole
# amount at every mention, and mentions out of order. Each case below is from that sample.
class TestTheFirstSample:
    BUTTER = StructuredIngredient(id="ing_01", kind="ingredient", amount=175, unit="g", name="butter",
                                  fallback_string="175 g butter")
    SUGAR = StructuredIngredient(id="ing_02", kind="ingredient", amount=50, unit="g", name="confectioners' sugar",
                                 fallback_string="50 g confectioners' sugar")
    PEEL = StructuredIngredient(id="ing_05", kind="ingredient", amount=1, name="lemon peel",
                                fallback_string="grated peel of 1 lemon")
    OIL = StructuredIngredient(id="ing_09", kind="ingredient", amount=2, unit="tablespoons", name="canola oil",
                               fallback_string="2 tablespoons canola oil")
    PEAS = StructuredIngredient(id="ing_10", kind="ingredient", amount=1, unit="cup", name="peas",
                                fallback_string="1 cup peas")
    BUTTERMILK = StructuredIngredient(id="ing_11", kind="ingredient", amount=400, unit="ml", name="buttermilk",
                                      fallback_string="400 ml buttermilk")
    RICE = StructuredIngredient(id="ing_12", kind="ingredient", amount=1.5, unit="cups", name="rice",
                                fallback_string="1 1/2 cups rice")
    ALL = [BUTTER, SUGAR, PEEL, OIL, PEAS, BUTTERMILK, RICE]

    def _check(self, *texts):
        return [d.text for d in check_mentions(self.ALL, _d(*texts))[0]]

    def test_an_amount_on_the_name_that_is_the_whole_line_becomes_all(self):
        assert self._check(
            "Place the {{ing_01|butter|175 g}} and {{ing_02|confectioners’ sugar|50 g}} in the bowl; "
            "add grated {{ing_05|lemon peel|1}}."
        ) == [
            "Place the {{ing_01|butter|all}} and {{ing_02|confectioners’ sugar|all}} in the bowl; "
            "add grated {{ing_05|lemon peel|all}}."
        ]

    def test_an_amount_on_the_name_after_a_written_quantity_becomes_none(self):
        assert self._check(
            "Heat 1 tablespoon of the {{ing_09|canola oil|1 tablespoon}}.",
            "Add 1 cup {{ing_10|freshly shelled (or frozen) peas|1 cup}} to it.",
        ) == [
            "Heat 1 tablespoon of the {{ing_09|canola oil|none}}.",
            "Add 1 cup {{ing_10|freshly shelled (or frozen) peas|none}} to it.",
        ]

    def test_an_amount_on_the_name_that_is_a_share_becomes_none(self):
        assert self._check("Pour in half the {{ing_11|buttermilk|200 ml}}.") == [
            "Pour in half the {{ing_11|buttermilk|none}}."
        ]

    def test_a_quantity_in_words_keeps_its_amount(self):
        assert self._check("Immerse in water with {{ing_09|two tablespoons|2 tablespoons}} of the oil.") == [
            "Immerse in water with {{ing_09|two tablespoons|2 tablespoons}} of the oil."
        ]

    def test_only_the_first_all_keeps_it(self):
        assert self._check(
            "Wash the {{ing_12|rice|all}} well.",
            "Add the {{ing_12|rice|all}}, then drain the {{ing_12|rice|all}}.",
        ) == [
            "Wash the {{ing_12|rice|all}} well.",
            "Add the {{ing_12|rice|none}}, then drain the {{ing_12|rice|none}}.",
        ]

    def test_the_soda_bread_mentions_out_of_order_and_twice_are_all_placed(self):
        step = ("Put the flours, salt into a bowl. Draw the flour into the buttermilk. "
                "You may not need all the buttermilk, it depends on the flour you use.")
        mentions = [
            DirectionMention(step=1, quote="flours", context="Put the flours, salt", ingredient_id="ing_01",
                             use="none"),
            DirectionMention(step=1, quote="flour", context="depends on the flour you use", ingredient_id="ing_02",
                             use="none"),
            DirectionMention(step=1, quote="flour", context="Draw the flour into", ingredient_id="ing_01", use="none"),
            DirectionMention(step=1, quote="buttermilk", context="not need all the buttermilk,",
                             ingredient_id="ing_05", use="none"),
            DirectionMention(step=1, quote="flours", context="Put the flours, salt", ingredient_id="ing_01",
                             use="none"),
        ]
        directions, dropped = splice_mentions([step], mentions, ["ing_01", "ing_02", "ing_05"], ["step"])
        assert dropped == []
        assert directions[0].text == (
            "Put the {{ing_01|flours|none}}, salt into a bowl. Draw the {{ing_01|flour|none}} into the buttermilk. "
            "You may not need all the {{ing_05|buttermilk|none}}, it depends on the {{ing_02|flour|none}} you use."
        )

    def test_a_curly_apostrophe_in_the_step_matches_a_straight_one_in_the_context(self):
        step = "Stir the pepper; they’ll smoke. Grind the pepper."
        mentions = [DirectionMention(step=1, quote="pepper", context="Grind the pepper.", ingredient_id="ing_01",
                                     use="none"),
                    DirectionMention(step=1, quote="pepper", context="the pepper; they'll smoke",
                                     ingredient_id="ing_01", use="all")]
        directions, dropped = splice_mentions([step], mentions, ["ing_01"], ["step"])
        assert dropped == []
        assert directions[0].text == "Stir the {{ing_01|pepper|all}}; they’ll smoke. Grind the {{ing_01|pepper|none}}."

    def test_places_nothing_in_a_heading(self):
        mentions = [DirectionMention(step=1, quote="flour", context="For the flour", ingredient_id="ing_02",
                                     use="none"),
                    DirectionMention(step=2, quote="flour", context="Add the flour", ingredient_id="ing_02",
                                     use="none")]
        directions, dropped = splice_mentions(["For the flour", "Add the flour."], mentions, ["ing_02"],
                                              ["heading", "step"])
        assert dropped == ["step 1: mention in a heading"]
        assert directions[0].text == "For the flour" and directions[0].kind == "heading"
        assert directions[1].text == "Add the {{ing_02|flour|none}}." and directions[1].kind == "step"

    def test_requires_kinds(self):
        with pytest.raises(TypeError):
            splice_mentions(["Add the flour."], [], ["ing_02"])

    def test_kinds_must_be_one_per_step(self):
        with pytest.raises(ValueError, match="kinds"):
            splice_mentions(["Mix.", "Bake."], [], [], ["step"])

    def test_keeps_the_recipes_own_step_numbers(self):
        directions, _ = splice_mentions(["Mix.", "Bake."], [], [], ["step", "step"], [3, 4])
        assert [d.step for d in directions] == [3, 4]


# The second live sample (after 9.5.1): the model wrapped a quantity and the name together.
class TestTheSecondSample:
    PEAS = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit="cup", name="peas",
                                fallback_string="1 cup freshly shelled (or frozen) peas")

    def test_an_amount_on_a_quantity_and_the_name_together_becomes_none(self):
        directions = _d("Add {{ing_01|1 cup freshly shelled (or frozen) peas|1 cup}} to it.")
        checked, changes = check_mentions([self.PEAS], directions)
        assert checked[0].text == "Add {{ing_01|1 cup freshly shelled (or frozen) peas|none}} to it."
        assert len(changes) == 1

    @pytest.mark.parametrize("words", [
        "1/2 cup (60 g)", "two tablespoons", "120ml", "40 grams", "1 packet", "about ½ cup",
        "2 heaped tablespoons", "1 1/2 cups", "3", "half a cup", "2 to 3 tbsp",
    ])
    def test_is_a_quantity(self, words):
        assert is_quantity(words)

    @pytest.mark.parametrize("words", [
        "1 cup freshly shelled (or frozen) peas", "2 large eggs", "butter", "175 g butter", "lemon peel",
    ])
    def test_is_not_a_quantity(self, words):
        assert not is_quantity(words)


# The third live sample (after 9.6.1): a whole-amount token right after a quantity the text writes.
class TestTheThirdSample:
    BANANAS = StructuredIngredient(id="ing_04", kind="ingredient", amount=4, name="bananas",
                                   fallback_string="4 ripe bananas")
    WHITES = StructuredIngredient(id="ing_09", kind="ingredient", amount=2, name="eggs", fallback_string="2 eggs")
    FLOUR = StructuredIngredient(id="ing_01", kind="ingredient", amount=2, unit="cups", name="flour",
                                 fallback_string="2 cups flour")

    def _check(self, *texts):
        return [d.text for d in check_mentions([self.BANANAS, self.WHITES, self.FLOUR], _d(*texts))[0]]

    def test_a_whole_amount_right_after_a_written_quantity_becomes_none(self):
        assert self._check(
            "Peel approximately 3 {{ing_04|bananas|all}} (325 grams peeled).",
            "Pour in the {{ing_04|bananas|all}}.",
        ) == [
            "Peel approximately 3 {{ing_04|bananas|none}} (325 grams peeled).",
            "Pour in the {{ing_04|bananas|none}}.",
        ]

    def test_a_remainder_right_after_a_number_word_becomes_none(self):
        assert self._check("Add one of the {{ing_09|whites|rest}}.") == ["Add one of the {{ing_09|whites|none}}."]

    @pytest.mark.parametrize("before", [
        "Preheat the oven to 350. Add the ", "Bake for 20 minutes, then add the ", "Cook 2 minutes then add the ",
    ])
    def test_a_number_in_an_earlier_clause_does_not_count(self, before):
        assert self._check(before + "{{ing_01|flour|all}}.") == [before + "{{ing_01|flour|all}}."]


@pytest.mark.parametrize("raw, expected", [
    ("180C", TempValue(("C", 180.0), None, False)),
    ("350F,oven", TempValue(("F", 350.0), None, True)),
    ("gas4", TempValue(("gas", 4.0), None, True)),
    ("gas0.25", TempValue(("gas", 0.25), None, True)),
    ("180C,oven,fan=160C", TempValue(("C", 180.0), ("C", 160.0), True)),
    ("180C,fan=160C", TempValue(("C", 180.0), ("C", 160.0), True)),
    ("fan=160C", TempValue(None, ("C", 160.0), True)),
    ("-18C", TempValue(("C", -18.0), None, False)),
])
def test_parse_temp_value_reads_the_grammar(raw, expected):
    assert parse_temp_value(raw) == expected


@pytest.mark.parametrize("raw", [
    "", "180", "180K", "gas10", "gas0.75", "oven", "oven,180C", "180C,fan=160C,oven", "400C", "-50C", "700F",
])
def test_parse_temp_value_refuses_what_the_client_refuses(raw):
    assert parse_temp_value(raw) is None


@pytest.mark.parametrize("raw, expected", [
    ("155F-160F", TempValue(("F", 155.0), None, False, False, ("F", 160.0))),
    ("155F-160F,core", TempValue(("F", 155.0), None, False, True, ("F", 160.0))),
    ("180C-200C,oven", TempValue(("C", 180.0), None, True, False, ("C", 200.0))),
])
def test_parse_temp_value_reads_a_range(raw, expected):
    assert parse_temp_value(raw) == expected


@pytest.mark.parametrize("raw", ["160F-155F", "160F-160F", "70C-160F", "180C-200C,oven,fan=160C", "gas4-gas6",
                                 "180C-400C", "155-160F"])
def test_parse_temp_value_refuses_a_bad_range(raw):
    assert parse_temp_value(raw) is None


def test_temp_token_and_is_temp_id():
    assert temp_token("180C,oven", "180°C") == "{{temp:180C,oven|180°C}}"
    assert is_temp_id("temp:180C") and not is_temp_id("ing_01")


def test_pan_ids_are_special_and_never_ingredients():
    assert is_pan_id("pan_01") and is_special_id("pan_01")
    assert is_special_id("temp:180C,oven")
    assert not is_pan_id("ing_pan_01") and not is_special_id("ing_01")
    assert pan_token("pan_01", "two 20cm tins") == "{{pan_01|two 20cm tins}}"


def test_core_flag_parses_after_a_degree_reading_only():
    v = parse_temp_value("93C,core")
    assert v is not None and v.core and not v.oven and v.main == ("C", 93.0)
    assert parse_temp_value("205F,core").core
    assert parse_temp_value("180C,oven").core is False
    for bad in ("gas4,core", "93C,core,oven", "93C,oven,core", "93C,core,fan=80C"):
        assert parse_temp_value(bad) is None, bad


def test_is_tagged_ignores_pan_tokens():
    steps = [TokenizedDirection(step=1, kind="step", text="Grease {{pan_01|two tins}} and add {{ing_01|flour|all}}")]
    assert is_tagged(steps)
    only_pan = [TokenizedDirection(step=1, kind="step", text="Grease {{pan_01|two tins}}")]
    assert not is_tagged(only_pan)


# Spec Acceptance: exports and regeneration show the writer's words (they all strip with this).
def test_strip_fat_tokens_gives_a_temperature_back_as_its_words():
    assert strip_fat_tokens("Bake at {{temp:180C,oven,fan=160C|180°C/160°C fan}}.") == "Bake at 180°C/160°C fan."


# Review focus 3: a temperature token says nothing about whether the ingredient mentions carry a use.
def test_is_tagged_ignores_temperature_tokens():
    tagged = _d("Mix {{ing_01|flour|all}}; bake at {{temp:180C,oven|180°C}}.")
    legacy = _d("Mix {{ing_01|flour}}; bake at {{temp:180C,oven|180°C}}.")
    only_temps = _d("Bake at {{temp:180C,oven|180°C}}.")
    assert is_tagged(tagged) is True
    assert is_tagged(legacy) is False
    assert is_tagged(only_temps) is False


def test_check_mentions_leaves_temperature_tokens_as_they_are():
    flour = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit="cup", name="flour",
                                 fallback_string="1 cup flour")
    text = "Mix {{ing_01|flour|all}}; bake at {{temp:180C,oven|180°C}}."
    out, changes = check_mentions([flour], _d(text))
    assert out[0].text == text
    assert changes == []
