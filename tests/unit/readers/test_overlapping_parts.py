"""A long text is read in overlapping parts, and each recipe is taken whole from one of them (#337).

A beef pho was cut inside its headnote: the half with the ingredients had no title, and was named after a link in
the headnote. The books here are laid out in different ways, and no rule under test knows any of them.
"""
from __future__ import annotations

from typing import Callable, Dict, List
from unittest.mock import patch

import pytest

from recipeparser.core import chunk_recipes as chunk_recipes_module
from recipeparser.core.chunk_recipes import ChunkRecipes, chunk_recipes
from recipeparser.core.language import ChunkLanguage
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.placing import owned_recipes
from recipeparser.core.stages.extract import Extraction
from recipeparser.io.readers.parts import Part, overlapping_parts
from recipeparser.io.readers.pdf import _join_pages
from recipeparser.models import RecipeExtraction

_MAX, _MARGIN = 5_000, 1_300
_RECIPES = 24
_HEADNOTE = "A dish for a cold evening, made short here with stock from a shop; the slow way is as good."


def _name(n: int) -> str:
    return f"Stew{chr(97 + n)}{chr(97 + n)}"


def _foods(n: int) -> List[str]:
    return [f"{n + 2} onions {_name(n)}", "salt", "1 tbsp oil", f"{n + 3} cups stock {_name(n)}"]


def _steps(n: int) -> List[str]:
    return [f"Chop the onions of {_name(n)} and fry them slowly in the oil until they are soft and brown.",
            f"Pour in the stock, put the lid on the pan, and leave {_name(n)} on a low heat for an hour.",
            "Season to taste and serve at once with bread, rice or whatever else there is in the house."]


#: One recipe's lines, in the order and with the signs that a book of the kind prints.
_LAYOUTS: Dict[str, Callable[[int], List[str]]] = {
    "yield under the title": lambda n: [_name(n).upper(), "SERVES 4", _HEADNOTE, *_foods(n), *_steps(n)],
    "yield at the end": lambda n: [_name(n), _HEADNOTE, *_foods(n), *_steps(n), "Serves 4."],
    "no yield, headnote first": lambda n: [_HEADNOTE, _name(n), *_foods(n), *_steps(n)],
    "a link in the headnote": lambda n: [_name(n), _HEADNOTE, "See the", "Basic Stock", "too.", *_foods(n), *_steps(n)],
    "foods after the method": lambda n: [_name(n), *_steps(n), *_foods(n)],
    "numbered steps": lambda n: [f"{n}. {_name(n)}", *_foods(n), *[f"{i}. {s}" for i, s in enumerate(_steps(n), 1)]],
    "blank lines between": lambda n: ["", _name(n), "", *_foods(n), "", *_steps(n), ""],
    "German": lambda n: [_name(n), "Für 4 Personen", f"{n + 2} Zwiebeln {_name(n)}", "Salz",
                         "Die Suppe schmeckt am nächsten Tag noch besser, wenn sie über Nacht gezogen hat.",
                         f"Die Zwiebeln für {_name(n)} schälen, hacken und langsam im Öl goldbraun braten.",
                         "Mit Salz abschmecken und sofort mit Brot, Reis oder Kartoffeln auf den Tisch bringen."],
}


def _as_read(text: str, layout: Callable[[int], List[str]]) -> List[RecipeExtraction]:
    """What a model that copies well gives for a part: each recipe as far as the part's text goes."""
    read = []
    for n in range(_RECIPES):
        lines = [line for line in layout(n) if line]
        shown = [line for line in lines if _name(n).lower() in line.lower() and line in text]
        if shown:
            foods = [line for line in shown if line[0].isdigit() and len(line) < 40 and "." not in line]
            read.append(RecipeExtraction(
                name=shown[0], ingredients=foods, directions=[line for line in shown if line not in foods]))
    return read


@pytest.mark.parametrize("layout", _LAYOUTS)
@pytest.mark.parametrize("shift", range(0, 1_400, 100))
def test_every_recipe_is_whole_in_the_one_part_that_keeps_it(layout, shift):
    make = _LAYOUTS[layout]
    recipes = ["\n".join(make(n)) for n in range(_RECIPES)]
    text = "\n".join(["x" * shift, *recipes])
    parts = overlapping_parts(text, _MAX, _MARGIN)
    assert len(parts) > 1
    kept: Dict[int, List[str]] = {}
    for part in parts:
        assert part.own is not None and len(part.text) <= _MAX
        for recipe in owned_recipes(_as_read(part.text, make), [], part.text, part.own)[0]:
            said = " ".join([recipe.name, *recipe.ingredients, *recipe.directions]).lower()
            [n] = [n for n in range(_RECIPES) if _name(n).lower() in said]
            kept.setdefault(n, []).append(part.text)
    assert sorted(kept) == list(range(_RECIPES))
    for n, texts in kept.items():
        assert len(texts) == 1, f"{_name(n)} is kept {len(texts)} times"
        assert recipes[n].strip("\n") in texts[0], f"{_name(n)} is torn"


def test_the_stretches_meet_and_cover_the_text():
    text = "\n".join("\n".join(_LAYOUTS["yield at the end"](n)) for n in range(_RECIPES))
    parts = overlapping_parts(text, _MAX, _MARGIN)
    assert "".join(part.text[part.own[0]:part.own[1]] for part in parts) == text


def test_a_text_that_fits_is_one_part():
    assert overlapping_parts("Soup\n1 onion", _MAX, _MARGIN) == [Part("Soup\n1 onion", None)]


@pytest.mark.parametrize("text", ["word " * 4_000, "a\n" * 9_000, "\n\n".join(["b" * 2_000] * 9), "c" * 9_000 + "\nd"])
def test_a_text_with_few_places_to_cut_loses_nothing(text):
    parts = overlapping_parts(text, _MAX, _MARGIN)
    owned = "".join(part.text[slice(*part.own)] if part.own else part.text for part in parts)
    assert owned.split() == text.split()


# --- Whose a recipe is ---

_TEXT = "Soup\n1 onion\nsalt\nBoil the onion.\nStew\n2 carrots\nsalt\nFry the carrots.\nPie\nsalt"
_AT_STEW = _TEXT.index("Stew")


def _recipe(name, ingredients=(), steps=()):
    return RecipeExtraction(name=name, ingredients=list(ingredients), directions=list(steps))


@pytest.mark.parametrize("recipe,first", [
    (_recipe("Soup", ["1 onion", "salt"], ["Boil the onion."]), True),
    (_recipe("Stew", ["2 Carrots,", "salt"]), False),
    (_recipe("A name of the model's", ["2 carrots"]), False),
    (_recipe("Stew", [], ["Fry the carrots."]), False),
    (_recipe("Stew", ["2 carrots, salt, fry the carrots, pie, salt, and a pinch more"]), False),
    (_recipe("Nowhere", ["salt", "2 carrots"]), False),
    (_recipe("Soup"), True),
])
def test_a_recipe_is_the_parts_it_stands_in(recipe, first):
    assert owned_recipes([recipe], [], _TEXT, (0, _AT_STEW))[0] == ([recipe] if first else [])
    assert owned_recipes([recipe], [], _TEXT, (_AT_STEW, len(_TEXT)))[0] == ([] if first else [recipe])


def test_a_recipe_that_may_stand_in_the_part_is_kept():
    for unsure in (_recipe("Nowhere", ["9 quinces"]), _recipe("Nowhere", ["salt"])):
        for own in ((0, _AT_STEW), (_AT_STEW, len(_TEXT))):
            assert owned_recipes([unsure], [], _TEXT, own)[0] == [unsure]


def test_a_recipe_whose_every_line_stands_elsewhere_is_not_kept():
    assert owned_recipes([_recipe("Nowhere", ["salt"])], [], _TEXT, (0, 10))[0] == []


# --- The parts are read apart, and must still agree on whose a recipe is ---


def _talk(chars, about):
    return "".join(f"Notes on {about} number {i} for the cook.\n" for i in range(chars // 38))


_FOODS = ["1 cup flour", "1 cup milk", "1 egg", "salt"]
_BATTER = ["Whisk everything in a large bowl until there are no lumps left, then leave the batter to stand for half "
           "an hour in a cool place.", "Fry spoonfuls in a hot pan.", "Turn them once and serve."]
_TWO_FOOD_LISTS = ["For the base", *_FOODS, *_BATTER, "For the top", "2 eggs", "1 cup sugar", "Beat both and spread."]


@pytest.mark.parametrize("printed,first,second", [
    (["Pancakes", *_FOODS, *_BATTER], None, None),
    (["Pancakes", *_BATTER, *_FOODS], None, None),
    (["Pancakes", "½ cup flour", "¼ cup milk", "1½ eggs", *_BATTER], ["1/2 cup flour", "1/4 cup milk", "1 1/2 eggs"],
     ["½ cup flour", "¼ cup milk", "1½ eggs"]),
    (_TWO_FOOD_LISTS, [*_FOODS, "2 eggs", "1 cup sugar"], [*_FOODS, "2 eggs", "1 cup sugar"]),
    (["Pancakes ２人分", "小麦粉２カップ", "卵１個", "牛乳１カップ", *_BATTER],
     ["小麦粉 2カップ", "卵 1個", "牛乳 1カップ"], ["小麦粉 2カップ", "卵 1個", "牛乳 1カップ"]),
], ids=["foods first", "method first", "fractions", "two food lists", "Japanese"])
@pytest.mark.parametrize("early,late", [(True, False), (False, True), (True, True)])
def test_two_parts_that_hold_a_recipe_whole_agree_on_whose_it_is(printed, first, second, early, late):
    # The same foods in a recipe that only the first part holds, or only the second.
    other = "\n".join(["Yorkshire Puddings", *_FOODS, "2 eggs", "1 cup sugar", "Pour into hot fat and bake."]) + "\n"
    body = "\n".join(printed)
    for before in range(13_000, 17_000, 100):
        text = _talk(3_000, "ovens") + other * early + _talk(before - 3_000, "pans") + body + "\n"
        text += _talk(10_000, "jars") + other * late + _talk(12_000, "tins")
        held = [part for part in overlapping_parts(text) if body in part.text]
        assert len(held) == 2
        keep = [
            bool(owned_recipes([_recipe("Pancakes", foods or _FOODS, _BATTER)], [], part.text, part.own)[0])
            for part, foods in zip(held, (first, second))
        ]
        assert keep.count(True) == 1, before


def test_two_replies_that_differ_by_a_line_still_agree():
    pastry = ["200 g flour", "100 g butter", "1 egg yolk", "2 tbsp water"]
    filling = ["3 lemons", "150 g sugar", "4 eggs", "150 ml cream"]
    steps = ["Rub the butter into the flour, bind it with the yolk and the water, rest it in the cold for an hour, "
             "then roll it out, line the tin and bake it blind.", "Whisk the rest together, pour it in and bake."]
    body = "\n".join(["Lemon Tart", "For the pastry", *pastry, steps[0], "For the filling", *filling, steps[1]])
    full = [*pastry, *filling]
    replies = [full, [*pastry[:2], *pastry[3:], *filling], ["200 g flour, 100 g butter", *full[2:]],
               [*pastry, "For the filling", *filling], full[:-1]]
    for before in range(11_000, 15_000, 100):
        text = _talk(before, "pans") + body + "\n" + _talk(20_000, "jars")
        first, second = [part for part in overlapping_parts(text) if body in part.text]
        for one in replies:
            for other in replies:
                keep = [bool(owned_recipes([_recipe("Lemon Tart", foods, steps)], [], part.text, part.own)[0])
                        for part, foods in ((first, one), (second, other))]
                assert keep.count(True) == 1, (before, one, other)


@pytest.mark.parametrize("headnote", [0, 1_000, 2_000])
def test_a_torn_recipe_at_a_parts_edge_is_not_kept_for_its_name_or_foods_elsewhere(headnote):
    text = "\n".join(["Good with Pancakes.", _talk(4_000, "ovens"), "Puddings", *_FOODS, "Bake."])
    text += "\n" + _talk(4_000, "pans") + "Pancakes"
    text += "\n" + _talk(headnote, "batter")
    text += "\n" + "\n".join(_FOODS[:2])
    torn = _recipe("Pancakes", _FOODS[:2])
    assert owned_recipes([torn], [], text, (0, len(text) - 1_000))[0] == []


def test_a_figure_is_not_found_inside_another():
    text = "Soup\n11 eggs\n21/2 cups milk\nBoil.\nCake\n1 egg\n1/2 cup milk\nBake."
    assert owned_recipes([_recipe("A name of the model's", ["1 egg", "1/2 cup milk"])], [], text, (0, 30))[0] == []


@pytest.mark.parametrize("before", range(9_000, 24_000, 500))
def test_a_long_recipe_is_whole_in_the_part_that_keeps_it(before):
    steps = [f"Step {i}: laminate the dough again, turn it by a quarter, wrap it and let it rest for {i + 20} minutes."
             for i in range(56)]
    foods = ["500 g strong flour", "300 g cold butter", "60 g caster sugar"]
    body = "\n".join(["Croissants", *foods, *steps])
    assert 5_000 < len(body) < 6_000
    kept = []
    for part in overlapping_parts(_talk(before, "pans") + body + "\n" + _talk(30_000, "jars")):
        seen = _recipe("Croissants", [f for f in foods if f in part.text], [s for s in steps if s in part.text])
        if (seen.ingredients or seen.directions) and owned_recipes([seen], [], part.text, part.own)[0]:
            kept.append(body in part.text)
    assert kept == [True]


def test_a_chunk_reports_only_its_own_recipes(monkeypatch):
    soup, stew = _recipe("Soup", ["1 onion"]), _recipe("Stew", ["2 carrots"])
    chunk = Chunk(text=_TEXT, input_type=InputType.EPUB, own=(0, _AT_STEW))
    for given, wanted in (
        (Extraction([soup, stew], []), ChunkRecipes([soup], [], 1)),
        (Extraction([soup], ["Stew"], ("Pie",)), ChunkRecipes([soup], [], 1)),
        (Extraction([stew], ["Soup"]), ChunkRecipes([], ["ingredient lines did not match the source: Soup"], 1)),
    ):
        with patch.object(chunk_recipes_module, "extract", return_value=given):
            assert chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=object(), limiter=None) == wanted


# --- A PDF ---


def test_a_long_pdf_is_read_in_overlapping_parts(monkeypatch):
    monkeypatch.setattr("recipeparser.io.readers.pdf.MAX_CHUNK_CHARS", 20_000)
    page = "\n".join([_HEADNOTE] * 20)
    parts = _join_pages([page] * 20)
    assert len(parts) > 1 and all(part.own for part in parts)
    assert _join_pages([page, page]) == [Part(f"{page}\n\n{page}")]
