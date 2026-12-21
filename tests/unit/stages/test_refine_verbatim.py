"""REFINE: the writer's second measure, from the line's own words, and a verified source system (D3, D5).

Since measure facts step 5 the reply carries no old pair (converted_*): a reply that still does has it read past,
and the second measure (also_*) is the words reader's (core.measure_words), whatever the reply said.
"""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.stages.refine import refine
from recipeparser.models import CayenneRefinement, RecipeExtraction, StructuredIngredient, TokenizedDirection

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

_PATCH = "recipeparser.core.stages.refine.refine_recipe_for_cayenne"

RAW = RecipeExtraction(
    name="Spaghetti Carbonara",
    ingredients=[
        "1 ounce (about 1/3 packed cup) grated pecorino Romano, plus additional for serving",
        "1 tablespoon olive oil",
    ],
    directions=["Cook the spaghetti."],
    notes="Measured with US cup measures.",
)


def _pecorino(**over) -> StructuredIngredient:
    fields = dict(
        id="ing_01", amount=1.0, unit="ounce", name="grated pecorino Romano",
        fallback_string=RAW.ingredients[0], line_index=0,
    )
    fields.update(over)
    fields.setdefault("kind", "ingredient")
    return StructuredIngredient(**fields)


def _oil(**over) -> StructuredIngredient:
    fields = dict(
        id="ing_02", amount=1.0, unit="tablespoon", name="olive oil", fallback_string=RAW.ingredients[1],
        line_index=1,
    )
    fields.update(over)
    fields.setdefault("kind", "ingredient")
    return StructuredIngredient(**fields)


def _refinement(*ingredients, detected=None, evidence=None) -> CayenneRefinement:
    return CayenneRefinement(
        title="Spaghetti Carbonara", base_servings=4, structured_ingredients=list(ingredients),
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Cook the spaghetti.")],
        source_uom_system_detected=detected, source_uom_system_evidence=evidence,
    )


def _refine(refinement, source_host=None, raw=RAW):
    with patch(_PATCH, return_value=refinement) as fn:
        return refine(raw, client=MagicMock(), source_host=source_host, conv=_BASE), fn


def _also(ing: StructuredIngredient):
    return ing.also_amount, ing.also_unit


#: A reply's old pair, as a recorded reply from before step 5 still carries it.
OLD_WRITERS = {"converted_amount": 0.25, "converted_unit": "cup", "is_ai_converted": False}
OLD_AIS = {"converted_amount": 13.5, "converted_unit": "g", "is_ai_converted": True}


class TestTheWritersSecondMeasure:
    def test_the_second_measure_is_the_one_the_line_writes(self):
        result, _ = _refine(_refinement(_pecorino()))
        assert _also(result.structured_ingredients[0]) == (pytest.approx(1 / 3), "cup")

    def test_a_replys_old_pair_is_read_past(self):
        result, _ = _refine(_refinement(StructuredIngredient.model_validate(
            {**_pecorino().model_dump(), **OLD_WRITERS})))
        ing = result.structured_ingredients[0]
        assert _also(ing) == (pytest.approx(1 / 3), "cup")
        assert not set(OLD_WRITERS) & set(ing.model_dump())

    # Fix Roadmap F-011 (RecipeParser#59's final review, ruling 7): a number the line writes under another
    # unit is not the writer's second measure.
    def test_a_number_the_line_writes_under_another_unit_is_not_the_writers(self):
        line = "1 lb (450 g) potatoes, cut into 2 cm cubes"
        result, _ = _refine(_refinement(_pecorino(unit="lb", fallback_string=line)))
        assert _also(result.structured_ingredients[0]) == (450.0, "g")

    def test_a_metric_figure_under_another_unit_is_no_second_measure(self):
        line = "1 cup flour, baked at 180 C"
        result, _ = _refine(_refinement(_pecorino(unit="cup", fallback_string=line)))
        assert _also(result.structured_ingredients[0]) == (None, None)

    @pytest.mark.parametrize("line,amount,unit,also", [
        ("1 cup (240 mL) milk", 1.0, "cup", (240.0, "mL")),
        ("250g/2 cups flour", 250.0, "g", (2.0, "cups")),
        ("4 oz. (1/2 cup) sugar", 4.0, "oz.", (0.5, "cup")),
        ("1 cup (4.5 oz) flour", 1.0, "cup", (4.5, "oz")),
    ])
    def test_the_writers_unit_is_kept_as_the_line_writes_it(self, line, amount, unit, also):
        result, _ = _refine(_refinement(_pecorino(fallback_string=line, amount=amount, unit=unit)))
        assert _also(result.structured_ingredients[0]) == also


class TestNoSecondMeasureFromTheModel:
    """The CONVERSION rule went with the old pair: a line with one measure has no second one."""

    @pytest.mark.parametrize("line,amount,unit", [
        ("1 tablespoon olive oil", 1.0, "tablespoon"),
        ("1 lb plain flour", 1.0, "lb"),
        ("1/2 pint milk", 0.5, "pint"),
        ("1 gill cream", 1.0, "gill"),
        ("3 st ägg", 3.0, "st"),
        # Fix Roadmap F-684: "2 limes, juiced, to get 2 1/2 tbsp" was kept as 2 limes ≈ 37.5 ml.
        ("2 limes, juiced, to get 2 1/2 tbsp", 2.0, "limes"),
        ("3 eggs", 3.0, None),
    ])
    def test_an_ais_figure_in_the_reply_stores_nothing(self, line, amount, unit):
        oil = StructuredIngredient.model_validate(
            {**_oil(fallback_string=line, amount=amount, unit=unit).model_dump(), **OLD_AIS})
        result, _ = _refine(_refinement(oil), raw=_raw(line))
        assert _also(result.structured_ingredients[0]) == (None, None)

class TestTheDetectedSystem:
    def test_evidence_the_recipe_writes_is_kept(self):
        result, _ = _refine(_refinement(_oil(), detected="US", evidence="US cup measures"))
        assert (result.source_uom_system_detected, result.source_uom_system_evidence) == ("US", "US cup measures")

    def test_quoted_and_recased_evidence_is_accepted(self):
        # Review Focus 2.
        result, _ = _refine(_refinement(_oil(), detected="US", evidence="“US CUP Measures”"))
        assert result.source_uom_system_detected == "US"

    def test_evidence_the_recipe_never_writes_nulls_both(self):
        result, _ = _refine(_refinement(_oil(), detected="AU", evidence="1 cup (250 ml)"))
        assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (None, None)

    def test_the_host_is_evidence_when_it_was_given(self):
        result, _ = _refine(_refinement(_oil(), detected="AU", evidence="taste.com.au"), source_host="taste.com.au")
        assert result.source_uom_system_detected == "AU"

    def test_a_host_quote_with_no_host_given_nulls_both(self):
        result, _ = _refine(_refinement(_oil(), detected="AU", evidence="taste.com.au"))
        assert result.source_uom_system_detected is None

    def test_an_unknown_system_word_is_dropped_and_the_recipe_kept(self):
        # Review Focus 3: a word outside the five must not fail validation and lose the recipe.
        result, _ = _refine(_refinement(_oil(), detected="Metric", evidence="1 tablespoon olive oil"))
        assert result.title == "Spaghetti Carbonara"
        assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (None, None)

    def test_a_system_without_evidence_is_dropped(self):
        result, _ = _refine(_refinement(_oil(), detected="US", evidence=None))
        assert result.source_uom_system_detected is None

    def test_the_host_reaches_the_model_call(self):
        _, fn = _refine(_refinement(_oil()), source_host="cooking.nytimes.com")
        assert fn.call_args.kwargs["source_host"] == "cooking.nytimes.com"

    def test_a_lower_case_system_is_written_canonically(self):
        # Final review M2.
        result, _ = _refine(_refinement(_oil(), detected=" imperial ", evidence="1 stone"), raw=_EVIDENCE_RAW)
        assert result.source_uom_system_detected == "Imperial"
        result, _ = _refine(_refinement(_oil(), detected="au", evidence="taste.com.au"), source_host="taste.com.au")
        assert result.source_uom_system_detected == "AU"

    def test_a_dot_boundary_suffix_of_the_host_is_evidence(self):
        # Final review M3.
        for quote in (".com.au", "com.au", "taste.com.au", "www.taste.com.au", "TASTE.com.au"):
            result, _ = _refine(_refinement(_oil(), detected="AU", evidence=quote), source_host="www.taste.com.au")
            assert result.source_uom_system_detected == "AU", quote

    def test_a_host_substring_off_a_dot_boundary_is_not_evidence(self):
        for quote in ("aste.com", "aste.com.au", "om.au", "taste", "au."):
            result, _ = _refine(_refinement(_oil(), detected="AU", evidence=quote), source_host="taste.com.au")
            assert result.source_uom_system_detected is None, quote

    def test_a_host_is_evidence_only_for_the_system_the_prompt_gives_it(self):
        # Fix Roadmap F-131: the host verified ANY system, so "taste.com.au" offered for US stuck.
        # The prompt's map: .co.uk is UK, .com.au is AU, .co.nz is UK.
        for host, system in (("taste.com.au", "AU"), ("bbc.co.uk", "UK"), ("stuff.co.nz", "UK")):
            result, _ = _refine(_refinement(_oil(), detected=system, evidence=host), source_host=host)
            assert result.source_uom_system_detected == system, host
        for host, system in (
            ("taste.com.au", "US"), ("taste.com.au", "UK"), ("bbc.co.uk", "Imperial"), ("bbc.co.uk", "US"),
            ("stuff.co.nz", "AU"),
        ):
            result, _ = _refine(_refinement(_oil(), detected=system, evidence=host), source_host=host)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (None, None), (
                host, system)

    def test_a_port_or_a_trailing_dot_on_the_host_does_not_hide_its_system(self):
        # host_of keeps both ("bbc.co.uk:8080", "bbc.co.uk."); the map reads past them.
        for host in ("bbc.co.uk:8080", "bbc.co.uk.", "BBC.co.uk"):
            result, _ = _refine(_refinement(_oil(), detected="UK", evidence="co.uk"), source_host=host)
            assert result.source_uom_system_detected == "UK", host

    def test_a_host_the_prompt_does_not_map_is_evidence_of_nothing(self):
        # F-131: a .com site is read everywhere; the prompt names no system for it.
        for system in ("US", "UK", "EU", "AU", "Imperial"):
            result, _ = _refine(
                _refinement(_oil(), detected=system, evidence="cooking.nytimes.com"), source_host="cooking.nytimes.com"
            )
            assert result.source_uom_system_detected is None, system

    def test_a_quote_from_the_recipe_still_stands_whatever_the_host(self):
        # F-131 narrows the host path only: an American recipe on an Australian site is still US.
        result, _ = _refine(_refinement(_oil(), detected="Imperial", evidence="1 stone"), raw=_EVIDENCE_RAW,
                            source_host="taste.com.au")
        assert result.source_uom_system_detected == "Imperial"


# Fix Roadmap F-010 (RecipeParser#59's final review, ruling 7): the evidence guard took any substring of
# the recipe, so a quote of "cup" verified and a wrong system stuck, resizing every cup and spoon.
_EVIDENCE_RAW = RecipeExtraction(
    name="Pumpkin Scones",
    notes="Uses Australian standard measures.",
    ingredients=[
        "1 cup (250 ml) milk",
        "1 tbsp (20 ml) caster sugar",
        "1 stone potatoes",
        "2 teacups plain flour",
        "½ cup (120 g) butter",
        "1 cup(237ml) cream",
    ],
    directions=["Bake."],
)


class TestWhatCountsAsEvidence:
    def test_a_measure_every_system_writes_is_not_evidence(self):
        for quote in ("cup", "1 cup", "CUP", "1 tablespoon", "tablespoon", "1 ounce", "ounce"):
            result, _ = _refine(_refinement(_oil(), detected="US", evidence=quote))
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (None, None), quote

    def test_grams_beside_a_cup_are_not_evidence(self):
        # The prompt's own rule: American writers print grams beside cups too.
        result, _ = _refine(_refinement(_oil(), detected="UK", evidence="cup (120 g)"), raw=_EVIDENCE_RAW)
        assert result.source_uom_system_detected is None

    def test_a_piece_of_a_word_is_not_evidence(self):
        for quote in ("ted pecorino", "live oil", "packed cu", "e oil"):
            result, _ = _refine(_refinement(_oil(), detected="US", evidence=quote))
            assert result.source_uom_system_detected is None, quote

    def test_the_evidence_the_prompt_names_is_still_kept(self):
        for detected, quote in (
            ("AU", "1 cup (250 ml)"), ("AU", "(250 ml)"), ("AU", "1 tbsp (20 ml)"), ("US", "(237ml)"),
            ("UK", "caster sugar"), ("UK", "plain flour"), ("AU", "Australian standard measures"),
            ("Imperial", "1 stone potatoes"), ("Imperial", "1 stone"), ("Imperial", "teacups"),
        ):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence=quote), raw=_EVIDENCE_RAW)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (detected, quote), quote


# Fix Roadmap F-108 (batch 18): a quote of substance verified any of the five systems — "2 cups flour"
# passed as US, UK, EU, AU or Imperial alike, because an ingredient word counted as substance. The
# quote must now carry one of the prompt's kinds of evidence for the system it is offered for.
_SYSTEM_RAW = RecipeExtraction(
    name="Mixed Evidence",
    notes="Let us bake. Written for US cup measures; European metric measures differ.",
    ingredients=[
        "2 cups flour",
        "1 cup (250 ml) milk",
        "1 cup(237ml) cream",
        "1 tbsp (20 ml) caster sugar",
        "1 pint (568 ml) stock",
        "a 20 fl oz pint of beer",
        "2 cups all-purpose flour",
        "1 stone potatoes",
        "1 lb stone fruit",
        "1 gill cream",
    ],
    directions=["Bake."],
)


class TestEvidenceNamesItsSystem:
    def test_an_ingredient_line_is_evidence_of_no_system(self):
        for detected in ("US", "UK", "EU", "AU", "Imperial"):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence="2 cups flour"), raw=_SYSTEM_RAW)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (None, None), detected

    def test_evidence_offered_for_another_system_is_dropped(self):
        for detected, quote in (
            ("AU", "1 cup(237ml) cream"), ("US", "1 cup (250 ml)"), ("EU", "1 tbsp (20 ml)"),
            ("US", "caster sugar"), ("Imperial", "caster sugar"),
            ("UK", "1 stone potatoes"), ("AU", "2 cups all-purpose flour"), ("UK", "1 pint (568 ml)"),
            ("EU", "US cup measures"), ("Imperial", "1 cup (250 ml) milk"),
        ):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence=quote), raw=_SYSTEM_RAW)
            assert result.source_uom_system_detected is None, (detected, quote)

    def test_a_word_that_only_looks_like_evidence_is_not(self):
        for detected, quote in (("US", "let us bake"), ("Imperial", "stone fruit"), ("Imperial", "1 lb stone fruit")):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence=quote), raw=_SYSTEM_RAW)
            assert result.source_uom_system_detected is None, (detected, quote)

    def test_each_systems_own_evidence_is_kept(self):
        for detected, quote in (
            ("US", "(237ml)"), ("US", "2 cups all-purpose flour"), ("US", "US cup measures"),
            ("UK", "1 cup (250 ml)"), ("UK", "caster sugar"), ("EU", "(250 ml)"),
            ("EU", "European metric measures"), ("AU", "1 tbsp (20 ml)"), ("AU", "1 cup (250 ml) milk"),
            ("Imperial", "1 pint (568 ml)"), ("Imperial", "a 20 fl oz pint"), ("Imperial", "1 gill cream"),
            ("Imperial", "1 stone potatoes"),
        ):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence=quote), raw=_SYSTEM_RAW)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == (detected, quote), quote

    def test_the_host_stays_evidence_for_the_system_it_is_offered_for(self):
        result, _ = _refine(_refinement(_oil(), detected="AU", evidence="taste.com.au"), source_host="taste.com.au",
                            raw=_SYSTEM_RAW)
        assert result.source_uom_system_detected == "AU"


# The prompt's fifth kind of evidence: ingredient names only one country uses. The review of batch 18
# widened the closed lists to the common unambiguous British/American pairs.
_NAMES_RAW = RecipeExtraction(
    name="Ratatouille",
    ingredients=[
        "2 courgettes", "1 aubergine", "1 tbsp icing sugar", "1 tsp bicarbonate of soda", "1 tbsp cornflour",
        "3 spring onions", "2 tbsp demerara sugar", "1 tbsp golden syrup",
        "2 zucchini", "1 eggplant", "1 bunch cilantro", "1 tbsp powdered sugar", "1 tsp baking soda",
        "1 tbsp cornstarch", "3 scallions", "1 bunch coriander",
    ],
    directions=["Cook."],
)
_UK_NAMES = ("courgettes", "aubergine", "icing sugar", "bicarbonate of soda", "cornflour", "spring onions",
             "demerara sugar", "golden syrup", "2 COURGETTES")
_US_NAMES = ("zucchini", "eggplant", "cilantro", "powdered sugar", "baking soda", "cornstarch", "scallions")


class TestRegionalIngredientNames:
    def test_a_british_name_is_uk_evidence(self):
        for quote in _UK_NAMES:
            result, _ = _refine(_refinement(_oil(), detected="UK", evidence=quote), raw=_NAMES_RAW)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == ("UK", quote), quote

    def test_an_american_name_is_us_evidence(self):
        for quote in _US_NAMES:
            result, _ = _refine(_refinement(_oil(), detected="US", evidence=quote), raw=_NAMES_RAW)
            assert (result.source_uom_system_detected, result.source_uom_system_evidence) == ("US", quote), quote

    def test_a_name_is_evidence_of_its_own_country_only(self):
        for detected, names in (("US", _UK_NAMES), ("AU", _UK_NAMES), ("Imperial", _UK_NAMES),
                                ("UK", _US_NAMES), ("EU", _US_NAMES)):
            for quote in names:
                result, _ = _refine(_refinement(_oil(), detected=detected, evidence=quote), raw=_NAMES_RAW)
                assert result.source_uom_system_detected is None, (detected, quote)

    def test_a_shared_name_is_evidence_of_neither(self):
        for detected in ("UK", "US"):
            result, _ = _refine(_refinement(_oil(), detected=detected, evidence="1 bunch coriander"), raw=_NAMES_RAW)
            assert result.source_uom_system_detected is None, detected



def _line(id_, line, amount, unit, name, line_index=0, **over) -> StructuredIngredient:
    fields = dict(id=id_, amount=amount, unit=unit, name=name, fallback_string=line,
                  line_index=line_index, kind="ingredient")
    fields.update(over)
    return StructuredIngredient(**fields)


def _raw(*lines) -> RecipeExtraction:
    return RecipeExtraction(name="Spaghetti Carbonara", ingredients=list(lines), directions=["Cook."])


def _first(line, amount, unit, **over) -> StructuredIngredient:
    result, _ = _refine(_refinement(_line("ing_01", line, amount, unit, "thing", **over)), raw=_raw(line))
    return result.structured_ingredients[0]


class TestASizeOnACount:
    def test_a_writers_size_on_a_count_is_each_items(self):
        got = _first("1 (14-ounce) can coconut milk", 1.0, "can")
        assert (got.also_amount, got.also_unit, got.also_each) == (14.0, "ounce", "each")


class TestABracketedSizeAfterACount:
    """Fix Roadmap F-686: "1 (4- to 5-pound) brisket" was stored as 1, no unit: "Beef · 1"."""

    @pytest.mark.parametrize("line,amount,unit", [
        ("1 (4- to 5-pound) brisket", 5.0, "pound"),
        ("1 (4 to 5 lb) brisket", 5.0, "lb"),
        ("2 (14-ounce) cans chickpeas, drained", 14.0, "ounce"),
        ("1 (400g) tin chopped tomatoes", 400.0, "g"),
        ("1 (2 1/2-pound) chicken", 2.5, "pound"),
        ("1 (750 ml) bottle red wine", 750.0, "ml"),
    ])
    def test_the_bracketed_size_becomes_the_writers_second_measure(self, line, amount, unit):
        got = _first(line, float(line.split()[0]), None)
        assert (got.also_amount, got.also_unit, got.also_each) == (amount, unit, "each")

    def test_a_size_the_model_gave_is_replaced_by_the_lines_own(self):
        line = "1 (14-ounce) can coconut milk"
        can = StructuredIngredient.model_validate(
            {**_line("ing_01", line, 1.0, "can", "coconut milk").model_dump(),
             "converted_amount": 400.0, "converted_unit": "ml", "is_ai_converted": True})
        result, _ = _refine(_refinement(can), raw=_raw(line))
        assert _also(result.structured_ingredients[0]) == (14.0, "ounce")

    @pytest.mark.parametrize("line,unit", [
        ("1 (optional) bay leaf", None),
        ("2 cups (about 3 medium) onions", "cups"),
        ("1 (2-inch) piece ginger", None),
        ("3 (about) eggs", None),
    ])
    def test_a_bracket_that_is_not_a_size_after_a_count_is_ignored(self, line, unit):
        assert _also(_first(line, float(line.split()[0]), unit)) == (None, None)


class TestABracketedSizeAfterTheFood:
    """Fix Roadmap F-858: "1 standing rib roast (about 8 lb)" had no second measure: "≈ 1 roast"."""

    @pytest.mark.parametrize("line,amount,unit", [
        ("1 standing rib roast (about 8 lb)", 8.0, "lb"),
        ("1 bone-in ham (7 pounds), rind on", 7.0, "pounds"),
        ("1 whole chicken (about 1.5 kg)", 1.5, "kg"),
        ("1 boneless pork shoulder (4 to 5 lb), tied", 5.0, "lb"),
        ("2 cans chickpeas (400g each)", 400.0, "g"),
        ("1 turkey (12-pound)", 12.0, "pound"),
    ])
    def test_the_bracketed_size_becomes_the_writers_second_measure(self, line, amount, unit):
        got = _first(line, float(line.split()[0]), None)
        assert (got.also_amount, got.also_unit, got.also_each) == (amount, unit, "each")

    def test_a_count_unit_keeps_the_size_too(self):
        assert _also(_first("1 standing rib roast (about 8 lb)", 1.0, "roast")) == (8.0, "lb")

    @pytest.mark.parametrize("line,unit", [
        ("1 onion (or 2 shallots)", None),
        ("1 piece ginger (2 inches)", None),
        ("1 lemon (see note)", None),
        ("1 ham (about 7 lb) or 2 small (3 lb) hams", None),
    ])
    def test_a_bracket_that_is_not_a_lone_size_is_ignored(self, line, unit):
        assert _also(_first(line, float(line.split()[0]), unit)) == (None, None)

    def test_a_bracket_of_the_other_kind_after_a_measured_food_is_its_second_measure(self):
        # Measure facts step 5: "½ lb mushrooms (about 2 cups)", a census shape the words reader reads.
        got = _first("2 cups onions (about 300 g)", 2.0, "cups")
        assert (got.also_amount, got.also_unit, got.also_each) == (300.0, "g", None)

    @pytest.mark.parametrize("line,amount,unit,also", [
        ("3 ripe Bosc pears (about 1 pound)", 3.0, None, (1.0, "pound")),
        ("4 cloves garlic, minced (1 tablespoon)", 4.0, "cloves", (1.0, "tablespoon")),
        ("1/2 small head napa cabbage, cored and shredded (about 3 1/2 cups)", 0.5, "head", (3.5, "cups")),
        ("2 medium butternut squashes (about 4 pounds), peeled", 2.0, None, (4.0, "pounds")),
        ("2 cans (14.5 oz) diced tomatoes", 2.0, "cans", (14.5, "oz")),
    ])
    def test_a_size_after_the_name_with_a_count_other_than_one_is_never_each_items(self, line, amount, unit, also):
        # Cayenne F-892: "9 large egg whites (about 280-300 gms)" stored 300 g per egg white. The words leave
        # each or total open, and the facts worker settles it.
        got = _first(line, amount, unit)
        assert (got.also_amount, got.also_unit, got.also_each) == (*also, None)

    def test_a_range_after_the_name_on_a_count_is_no_second_measure(self):
        assert _also(_first("9 large egg whites (about 280-300 gms)", 9.0, None)) == (None, None)

    def test_each_still_gives_the_size_of_each(self):
        got = _first("4 bone-in pork chops (about 8 ounces each)", 4.0, None)
        assert (got.also_amount, got.also_unit, got.also_each) == (8.0, "ounces", "each")


class TestADroppedCount:
    """Cayenne F-910: "1 (6- to 8-pound) … city ham" came back with no amount, and Shopping read "as needed"."""

    @pytest.mark.parametrize("line,amount,size,unit", [
        ("1 (6- to 8-pound) boneless, unsliced city ham (brined and cooked)", 1.0, 8.0, "pound"),
        ("2 (14-ounce) cans chickpeas", 2.0, 14.0, "ounce"),
        ("1 1/2 (400g) tins tomatoes", 1.5, 400.0, "g"),
    ])
    def test_a_count_before_its_bracketed_size_is_put_back(self, line, amount, size, unit):
        got = _first(line, None, None)
        assert (got.amount, got.unit) == (amount, None)
        assert (got.also_amount, got.also_unit, got.also_each) == (size, unit, "each")

    @pytest.mark.parametrize("line", [
        "Salt to taste",
        "Ham (6 to 8 pounds), to serve",
        "1 (2-inch) piece ginger",
        "1 (about) handful parsley",
    ])
    def test_a_line_without_a_count_and_a_weighed_or_poured_size_is_left(self, line):
        got = _first(line, None, None)
        assert got.amount is None and got.also_amount is None

    def test_an_amount_the_model_gave_is_kept(self):
        got = _first("1 (6- to 8-pound) ham", 8.0, "pounds")
        assert (got.amount, got.unit) == (8.0, "pounds")


class TestAnExtraAmount:
    """Fix Roadmap F-685: "60g coconut cream, plus 100g extra for the coriander cream" was stored as 60 g."""

    def test_an_extra_amount_in_the_same_unit_is_added_to_the_line(self):
        line = "60g coconut cream, plus 100g extra for the coriander cream"
        assert _first(line, 60.0, "g").amount == 160.0

    def test_the_parts_in_the_method_then_add_up(self):
        line = "60g coconut cream, plus 100g extra for the coriander cream"
        cream = _line("ing_01", line, 60.0, "g", "coconut cream")
        refinement = _refinement(cream)
        refinement.tokenized_directions = [
            TokenizedDirection(step=1, kind="step", text="Stir in {{ing_01|60g|60 g}} coconut cream."),
            TokenizedDirection(
                step=2, kind="step", text="Whisk {{ing_01|100g|100 g}} coconut cream with the coriander."
            ),
        ]
        result, _ = _refine(refinement, raw=_raw(line))
        assert [d.text for d in result.tokenized_directions] == [d.text for d in refinement.tokenized_directions]

    @pytest.mark.parametrize("line,amount,unit,expected", [
        ("2 tbsp olive oil, plus 1 tbsp to serve", 2.0, "tbsp", 3.0),
        ("2 Tb olive oil, plus 1 tbsp to serve", 2.0, "Tb", 3.0),
        ("1 c sugar plus 1 cup more", 1.0, "c", 2.0),
        ("1 cup sugar plus 2 tablespoons", 1.0, "cup", 1.0),
        ("1 1/2 cups flour, plus extra for dusting", 1.5, "cups", 1.5),
        ("100g butter, plus 25 grams more", 100.0, "g", 125.0),
        ("2 lemons, plus 1 to serve", 2.0, None, 3.0),
    ])
    def test_only_a_figure_in_the_lines_own_unit_is_added(self, line, amount, unit, expected):
        assert _first(line, amount, unit).amount == expected

    def test_a_second_measure_that_is_not_each_items_does_not_match_the_total(self):
        got = _first("100g butter (1/2 cup), plus 25 grams more", 100.0, "g")
        assert (got.amount, got.also_amount, got.also_unit) == (125.0, None, None)

    def test_each_items_size_stays_beside_the_total(self):
        got = _first("2 (5-pound) chickens, plus 1 to serve", 2.0, None)
        assert (got.amount, got.also_amount, got.also_unit, got.also_each) == (3.0, 5.0, "pound", "each")

    def test_a_count_plus_another_food_is_not_added(self):
        assert _first("2 eggs, plus 1 yolk", 2.0, None).amount == 2.0


class TestUsedAs:
    """REFINE's Used as answer (Cayenne Used as design 2026-12-10, section 7): kept when it is dish or
    component, otherwise the field is lost and the recipe kept."""

    @pytest.mark.parametrize("answer,stored", [("dish", "dish"), ("component", "component"), ("Dish", "dish"),
                                               ("sauce", None), (None, None)])
    def test_the_answer_is_checked(self, answer, stored):
        refinement = _refinement(_pecorino())
        refinement.used_as_detected = answer
        result, _ = _refine(refinement)
        assert result.used_as_detected == stored
        assert result.title == "Spaghetti Carbonara"
