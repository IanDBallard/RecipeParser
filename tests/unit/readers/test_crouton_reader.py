"""CroutonReader mapping (Crouton import spec §4, §5.1). Every fixture is synthetic."""
from __future__ import annotations

import base64

import pytest

from recipeparser.core.models import InputType
from recipeparser.io.readers.crouton import CroutonReader, ingredient_line, is_crumb_member
from tests.unit.readers.crouton_builder import TINY_PNG, crumb, write_crumb, write_zip


def _line(name, amount, unit):
    return {"order": 0, "ingredient": {"name": name}, "quantity": {"amount": amount, "quantityType": unit}}


def _read_one(tmp_path, **fields):
    chunks = CroutonReader().read(write_crumb(tmp_path / "Pie.crumb", crumb(**fields)))
    assert len(chunks) == 1
    return chunks[0]


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (_line("olive oil", 2, "TABLESPOON"), "2 tbsp olive oil"),
        (_line("flour", 0.5, "CUP"), "0.5 cup flour"),
        (_line("salt", 1.3333333, "TEASPOON"), "1.333 tsp salt"),
        (_line("eggs", 3, "ITEM"), "3 eggs"),
        (_line("For the sauce", None, "SECTION"), "For the sauce"),
        (_line("thyme", 2, "SPRIG"), "2 sprig thyme"),
        ({"ingredient": {"name": "salt"}}, "salt"),
        (_line("salt", 0, "TEASPOON"), "tsp salt"),
        (_line("thyme", None, "SPRIG"), "sprig thyme"),
        (_line("salt", -1, "ITEM"), "salt"),
        (_line("water", 5, "MILLS"), "5 ml water"),
        (_line("water", 5, "LITRES"), "5 l water"),
        (_line("water", 5, "DECILITER"), "5 dl water"),
        (_line("sugar", 5, "GRAMS"), "5 g sugar"),
        (_line("sugar", 5, "KGS"), "5 kg sugar"),
        (_line("cheese", 5, "OUNCE"), "5 oz cheese"),
        (_line("butter", 5, "POUND"), "5 lb butter"),
        (_line("salt", 1, "PINCH"), "1 pinch salt"),
        (_line("beans", 1, "CAN"), "1 can beans"),
        (_line("wine", 1, "BOTTLE"), "1 bottle wine"),
        (_line("kale", 1, "BUNCH"), "1 bunch kale"),
        (_line("yeast", 1, "PACKET"), "1 packet yeast"),
    ],
)
def test_ingredient_lines(entry, expected):
    assert ingredient_line(entry) == expected


@pytest.mark.parametrize("amount", ["2", None, True])
def test_odd_amounts(amount):
    assert ingredient_line(_line("salt", amount, "ITEM")) == "salt"
    assert ingredient_line(_line("salt", amount, "TEASPOON")) == "tsp salt"


def test_full_mapping(tmp_path):
    chunk = _read_one(
        tmp_path,
        name="Pancakes",
        serves=4,
        duration=15,
        cookingDuration=90,
        webLink="https://example.com/pancakes",
        notes="Best warm.",
        neutritionalInfo="200 kcal",
        steps=[
            {"order": 0, "step": "Batter", "isSection": True},
            {"order": 1, "step": "Mix.", "isSection": False},
        ],
        images=[base64.b64encode(TINY_PNG).decode()],
    )
    assert chunk.text.startswith("Pancakes\n\nServings: 4\n\nIngredients:\n")
    assert chunk.text.endswith("Directions:\nBatter\n\nMix.")
    assert chunk.meta.prep_time == "15 min"
    assert chunk.meta.cook_time == "1 hr 30 min"
    assert chunk.source_url == "https://example.com/pancakes"
    assert chunk.meta.source is None
    assert chunk.meta.notes == "Best warm."
    assert chunk.meta.nutritional_info == "200 kcal"
    assert chunk.image_bytes == TINY_PNG
    assert chunk.image_content_type == "image/png"
    assert chunk.input_type is InputType.CROUTON
    assert chunk.label == "Pancakes"


def test_weblink_text_is_source(tmp_path):
    chunk = _read_one(tmp_path, webLink="Grandma")
    assert chunk.meta.source == "Grandma"
    assert chunk.source_url is None


def test_nutrition_correct_spelling_fallback(tmp_path):
    assert _read_one(tmp_path, nutritionalInfo="9 kcal").meta.nutritional_info == "9 kcal"


def test_zero_serves_and_durations_are_omitted(tmp_path):
    chunk = _read_one(tmp_path, serves=0, duration=0, cookingDuration=0)
    assert "Servings:" not in chunk.text
    assert not chunk.meta.prep_time and not chunk.meta.cook_time


@pytest.mark.parametrize(
    ("minutes", "words"), [(1, "1 min"), (59, "59 min"), (60, "1 hr"), (61, "1 hr 1 min"), (125.4, "2 hr 5 min")]
)
def test_duration_words(tmp_path, minutes, words):
    assert _read_one(tmp_path, duration=minutes).meta.prep_time == words


def test_a_bool_is_not_a_number(tmp_path):
    chunk = _read_one(tmp_path, serves=True, duration=True)
    assert "Servings:" not in chunk.text
    assert not chunk.meta.prep_time


def test_order_sorting_is_stable(tmp_path):
    items = [
        {"order": 2, "ingredient": {"name": "c"}},
        {"ingredient": {"name": "d"}},
        {"order": 1, "ingredient": {"name": "a"}},
        {"order": 1, "ingredient": {"name": "b"}},
    ]
    chunk = _read_one(tmp_path, ingredients=items)
    assert "Ingredients:\na\nb\nc\nd\n\nDirections:" in chunk.text


def test_zip_reads_every_crumb_at_any_depth(tmp_path):
    path = write_zip(
        tmp_path / "Export.zip",
        {
            "a.crumb": crumb(name="A"),
            "folder/B.CRUMB": crumb(name="B"),
            "__MACOSX/._a.crumb": b"junk",
            "folder/._c.crumb": b"junk",
        },
    )
    assert [c.label for c in CroutonReader().read(path)] == ["A", "B"]


def test_zip_ignores_other_members(tmp_path):
    path = write_zip(tmp_path / "Export.zip", {"photo.jpg": b"x", ".DS_Store": b"y", "a.crumb": crumb()})
    assert len(CroutonReader().read(path)) == 1


def test_member_rule():
    assert is_crumb_member("a/B.CRUMB")
    assert not is_crumb_member("__MACOSX/a.crumb")
    assert not is_crumb_member("a/._a.crumb")
    assert not is_crumb_member("a/")
    assert not is_crumb_member("a.txt")


def test_notes_only_is_directions(tmp_path):
    chunk = _read_one(tmp_path, ingredients=[], steps=[], notes="Mix it all.")
    assert chunk.skip_reason is None
    assert chunk.text.endswith("Directions:\nMix it all.")


def test_untitled_label(tmp_path):
    assert _read_one(tmp_path, name="").label == "Untitled recipe"


def test_bom_and_whitespace_parse(tmp_path):
    import json

    raw = b"\xef\xbb\xbf  \n" + json.dumps(crumb(name="Bom")).encode() + b"\n "
    chunks = CroutonReader().read(write_crumb(tmp_path / "Bom.crumb", raw))
    assert chunks[0].label == "Bom"


def test_malformed_lists_are_ignored(tmp_path):
    chunk = _read_one(tmp_path, ingredients="x", steps=[1, "a"], notes="Just notes.")
    assert chunk.skip_reason is None
    assert chunk.text.endswith("Directions:\nJust notes.")
