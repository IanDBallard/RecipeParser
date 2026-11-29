"""The classify module: prompt layout, structural checks, the one check-retry.

The model itself is proved by the recorded goldens (tests/goldens/
test_classify_golden.py); here every reply is scripted.
"""
from __future__ import annotations

import json
from typing import List, Optional

import pytest

from pydantic import ValidationError

from recipeparser.shopping import (
    AISLES,
    ClassifiedItem,
    ClassifyCheckError,
    ClassifyIngredient,
    build_classify_prompt,
    classify_ingredients,
)

ING = [
    ClassifyIngredient(key="r1:i1", text="2 cups plain flour", name="plain flour", amount=2.0, unit="cup"),
    ClassifyIngredient(key="r1:i2", text="salt to taste", name="salt", amount=None, unit=None),
]


def item(key: str, food: str = "flour", aisle: str = "dry_goods", pantry: bool = True,
         count: Optional[float] = None, count_unit: Optional[str] = None,
         made: bool = False, grams: Optional[float] = None) -> dict:
    return {"key": key, "food": food, "aisle": aisle, "pantry": pantry,
            "count": count, "count_unit": count_unit, "made": made, "grams": grams}


def reply(items: List[dict]) -> str:
    return json.dumps({"items": items})


class ScriptedClient:
    """client.models.generate_content answering from a list of texts, in order."""

    def __init__(self, texts: List[str]) -> None:
        self._texts = list(texts)
        self.calls: List[dict] = []

        outer = self

        class _Models:
            def generate_content(self, *, model, contents, config):
                outer.calls.append({"model": model, "contents": contents, "config": config})

                class _R:
                    text = outer._texts.pop(0)

                return _R()

        self.models = _Models()


GOOD = reply([item("r1:i1"), item("r1:i2", food="salt", aisle="spices", count=None)])


class TestPrompt:
    def test_the_marker_and_sections_are_present(self):
        prompt = build_classify_prompt(ING, ["flour", "spring onion"])
        head = prompt[:200].lower()
        assert "grocery shopping classifier" in head
        assert "KNOWN FOODS:" in prompt
        assert "INGREDIENTS:" in prompt
        # The body (what the golden client keys on) starts at KNOWN FOODS and
        # carries both lists, so a recording is keyed to its inputs.
        body = prompt[prompt.index("KNOWN FOODS:"):]
        assert "spring onion" in body and "plain flour" in body

    def test_known_foods_are_stripped_and_deduped(self):
        prompt = build_classify_prompt(ING, [" flour ", "flour", "", "  "])
        body = prompt[prompt.index("KNOWN FOODS:"):prompt.index("INGREDIENTS:")]
        assert body.count('"flour"') == 1
        assert '""' not in body

    def test_the_twelve_aisles_in_order(self):
        assert AISLES == ("produce", "meat_fish", "dairy_eggs", "bakery", "dry_goods",
                          "spices", "condiments", "tins_jars", "frozen", "drinks",
                          "household", "other")


class TestChecks:
    def test_a_good_reply_comes_back_as_items(self):
        client = ScriptedClient([GOOD])
        items = classify_ingredients(client, ING, [])
        assert [i.key for i in items] == ["r1:i1", "r1:i2"]
        assert len(client.calls) == 1

    def test_the_call_uses_the_model_and_schema(self):
        client = ScriptedClient([GOOD])
        classify_ingredients(client, ING, [])
        call = client.calls[0]
        from recipeparser.config import GEMINI_MODEL
        assert call["model"] == GEMINI_MODEL
        assert "temperature" not in call["config"]
        assert call["config"]["response_mime_type"] == "application/json"
        assert "response_json_schema" in call["config"]
        assert call["config"]["http_options"] == {"timeout": 60_000}

    @pytest.mark.parametrize("bad, reason_word", [
        (reply([item("r1:i1")]), "key"),                                     # missing key
        (reply([item("r1:i1"), item("r1:i2"), item("r1:i3")]), "key"),       # extra key
        (reply([item("r1:i1"), item("r1:i1")]), "key"),                      # repeated key
        (reply([item("r1:i1"), item("r1:i2", count=-1, count_unit="x")]), "count"),
        (reply([item("r1:i1"), item("r1:i2", count=float("nan"), count_unit="x")]), "count"),
        (reply([item("r1:i1"), item("r1:i2", count=2.0, count_unit=None)]), "count_unit"),
        (reply([item("r1:i1"), item("r1:i2", count=None, count_unit="tin")]), "count_unit"),
        (reply([item("r1:i1"), item("r1:i2", food="  ")]), "food"),
        # Not "aisle": ClassifiedItem.aisle is the Literal[Aisle] the schema
        # constrains the model to (AISLES's own comment), so Pydantic rejects
        # an out-of-enum value at model_validate() — before _check() ever
        # runs its own `item.aisle not in AISLES` line. This is the "could
        # not be read" branch, same as unparseable JSON.
        (reply([item("r1:i1"), item("r1:i2", aisle="pet_food")]), "read"),
        ("not json at all", "read"),
    ])
    def test_a_failed_check_retries_once_then_raises_the_reason(self, bad, reason_word):
        client = ScriptedClient([bad, bad])
        with pytest.raises(ClassifyCheckError) as err:
            classify_ingredients(client, ING, [])
        assert len(client.calls) == 2
        assert reason_word in str(err.value).lower()

    @pytest.mark.parametrize("food", ["other", "Other", " spices ", "dry_goods"])
    def test_an_aisle_key_answered_as_the_food_is_asked_again(self, food):
        """Cayenne F-911: mayonnaise and star anise came back as the food "other"."""
        client = ScriptedClient([reply([item("r1:i1"), item("r1:i2", food=food, aisle="spices")]), GOOD])
        assert [i.food for i in classify_ingredients(client, ING, [])] == ["flour", "salt"]
        assert len(client.calls) == 2

    def test_an_aisle_key_twice_takes_the_ingredients_own_name(self):
        """The add never fails for it, and "other" never reaches the list."""
        bad = reply([item("r1:i1"), item("r1:i2", food="other", aisle="other")])
        client = ScriptedClient([bad, bad])
        assert [i.food for i in classify_ingredients(client, ING, [])] == ["flour", "salt"]
        assert len(client.calls) == 2

    def test_an_aisle_key_beside_a_worse_fault_still_fails(self):
        bad = reply([item("r1:i1", food="other")])
        with pytest.raises(ClassifyCheckError):
            classify_ingredients(ScriptedClient([bad, bad]), ING, [])

    def test_an_ingredient_named_like_an_aisle_keeps_its_name(self):
        ing = [ClassifyIngredient(key="k", text="mixed spices", name="Spices")]
        client = ScriptedClient([reply([item("k", food="spices", aisle="spices")])])
        assert classify_ingredients(client, ing, [])[0].food == "spices"
        assert len(client.calls) == 1

    def test_a_remembered_aisle_key_is_not_offered_as_a_known_food(self):
        prompt = build_classify_prompt(ING, ["flour", "other", " Other "])
        body = prompt[prompt.index("KNOWN FOODS:"):prompt.index("INGREDIENTS:")]
        assert '"flour"' in body and "ther" not in body

    def test_check_accepts_null_or_positive_grams(self):
        good = reply([item("r1:i1", grams=None), item("r1:i2", grams=12.0)])
        client = ScriptedClient([good])
        items = classify_ingredients(client, ING, [])
        assert [i.grams for i in items] == [None, 12.0]
        assert len(client.calls) == 1

    @pytest.mark.parametrize("bad_grams", [0, -1, float("nan"), float("inf")])
    def test_check_refuses_bad_grams(self, bad_grams):
        bad = reply([item("r1:i1"), item("r1:i2", grams=bad_grams)])
        client = ScriptedClient([bad, bad])
        with pytest.raises(ClassifyCheckError) as err:
            classify_ingredients(client, ING, [])
        assert len(client.calls) == 2
        assert "grams" in str(err.value).lower()
        assert "r1:i2" in str(err.value)

    def test_a_failed_check_then_a_good_reply_succeeds(self):
        client = ScriptedClient([reply([item("r1:i1")]), GOOD])
        items = classify_ingredients(client, ING, [])
        assert len(items) == 2
        assert len(client.calls) == 2

    def test_unicode_survives(self):
        ing = [ClassifyIngredient(key="k", text="200ml crème fraîche", name="crème fraîche")]
        client = ScriptedClient([reply([item("k", food="crème fraîche", aisle="dairy_eggs",
                                             pantry=False)])])
        assert "crème fraîche" in build_classify_prompt(ing, [])
        assert classify_ingredients(client, ing, [])[0].food == "crème fraîche"


class TestFinalizeTimeout:
    """Task 1's one change to gemini.py: the HTTP timeout is a ceiling, not an override."""

    def test_tighter_kept_longer_capped_absent_defaulted(self):
        from recipeparser.gemini import _HTTP_TIMEOUT_MS, _finalize_config

        assert _finalize_config({"http_options": {"timeout": 60_000}})["http_options"]["timeout"] == 60_000
        assert _finalize_config({})["http_options"]["timeout"] == _HTTP_TIMEOUT_MS
        assert _finalize_config({"http_options": {"timeout": 999_999_999}})["http_options"]["timeout"] == _HTTP_TIMEOUT_MS

    def test_a_falsy_caller_timeout_becomes_the_default_not_unbounded(self):
        """0 must not reach min() as an unbounded request, and None must not
        reach it as a TypeError against _HTTP_TIMEOUT_MS (the ceiling hole)."""
        from recipeparser.gemini import _HTTP_TIMEOUT_MS, _finalize_config

        assert _finalize_config({"http_options": {"timeout": 0}})["http_options"]["timeout"] == _HTTP_TIMEOUT_MS
        assert _finalize_config({"http_options": {"timeout": None}})["http_options"]["timeout"] == _HTTP_TIMEOUT_MS


def test_made_is_a_required_field():
    bare = {"key": "k", "food": "egg", "aisle": "dairy_eggs", "pantry": False,
            "count": None, "count_unit": None}
    with pytest.raises(ValidationError):
        ClassifiedItem.model_validate(bare)
    assert ClassifiedItem.model_validate({**bare, "made": True}).made is True


def test_the_prompt_defines_made():
    prompt = build_classify_prompt(ING, [])
    assert '"made" is true' in prompt
    for example in ("leftover roast turkey", "chocolate ganache", "homemade pastry"):
        assert example in prompt


def test_the_known_foods_rule_never_answers_a_generic_for_a_specific():
    prompt = build_classify_prompt(ING, [])
    assert "never answer a generic known food" in prompt
    for pair in ("cheddar", "bread flour", "turkey"):
        assert pair in prompt


def test_the_made_rule_counters_a_bought_food_in_a_prepared_state():
    prompt = build_classify_prompt(ING, [])
    assert "is bought and then cooked or prepared" in prompt
    for example in ("cooked rice", "melted butter", "toasted almonds"):
        assert example in prompt
    assert 'when unsure, "made" is false' in prompt


class TestGradeAndOriginWords:
    """F-891: the food drops words that only name a grade, grain, origin or
    brand of one base food, as a rule over that class of words rather than a
    list of foods (Cayenne batch 87's variant classes are the floor). Words
    that make it another purchase stay; the prompt names the ones a word-level
    rule would wrongly fold, so the model is told them outright."""

    def test_the_rule_names_the_class_of_words(self):
        prompt = build_classify_prompt(ING, [])
        assert "grade, grain, origin or brand" in prompt

    @pytest.mark.parametrize("example", [
        '"kosher salt", "Maldon salt" and "flaky sea salt" are "salt"',
        '"granulated sugar" is "sugar"',
        '"freshly ground black pepper" is "black pepper"',
        '"Diamond Crystal kosher salt" is "salt"',
    ])
    def test_the_folds_are_shown(self, example):
        assert example in build_classify_prompt(ING, [])

    @pytest.mark.parametrize("kept", [
        # Another purchase in the same aisle (F-891's own examples).
        "celery salt", "smoked paprika", "caster sugar", "brown sugar", "white pepper",
        # A grade word that names a different food elsewhere: a word-level
        # rule would fold these, and must not.
        "sea bass", "flaky pastry", "granulated garlic", "fine green beans",
        # An origin that names a style sold apart.
        "Dijon mustard", "Greek yogurt", "Thai basil",
    ])
    def test_the_wrong_folds_are_named_as_kept(self, kept):
        prompt = build_classify_prompt(ING, [])
        head = prompt[:prompt.index("KNOWN FOODS:")]
        assert kept in head

    def test_finishing_salt_is_no_longer_a_distinct_product(self):
        # Batch 87 folds flaky sea salt into salt (owner-approved 2026-11-27),
        # and F-891 names Maldon salt; the old guardrail example said otherwise.
        prompt = build_classify_prompt(ING, [])
        assert "flaky finishing salt" not in prompt
        assert "celery salt is not salt" in prompt
