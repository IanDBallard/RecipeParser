"""A foreign recipe keeps its language, and is not lost, from the reader to the stored original."""
from __future__ import annotations

from pathlib import Path
from typing import Any, List, Optional
from unittest.mock import MagicMock, patch

import pytest
from ebooklib import epub

from recipeparser import gemini
from recipeparser.core.convention import Convention
from recipeparser.core.language import ChunkLanguage, chunk_language, is_translated, recipe_language
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.recipe_words import language_by_words, reads_as_foreign_recipe
from recipeparser.core.stages.extract import extract
from recipeparser.core.stages.refine import refine
from recipeparser.io.readers.epub import EpubReader, is_recipe_candidate
from recipeparser.models import (
    CayenneRefinement,
    RecipeExtraction,
    RecipeList,
    StructuredIngredient,
    TokenizedDirection,
)
from tests.unit.test_pipeline_language import _EMBEDDING, _pipeline

RECIPES = {
    "fr": "Crêpes\nIngrédients\n250 g de farine\n3 œufs\n50 cl de lait\nPréparation\nMélanger la farine et les œufs.",
    "de": "Pfannkuchen\nZutaten\n250 g Mehl\n3 Eier\n500 ml Milch\nZubereitung\nMehl und Eier verrühren.",
    "it": "Frittata\nIngredienti\n6 uova\n50 g di parmigiano\n2 cucchiai di olio\nPreparazione\nSbattere le uova.",
    "es": "Tortilla\nIngredientes\n6 huevos\n500 g de patatas\n2 cucharadas de aceite\nPreparación\nBatir los huevos.",
    "nl": "Pannenkoeken\nIngrediënten\n250 g bloem\n3 eieren\n500 ml melk\nBereiding\nMeng de bloem met de melk.",
}
#: The Spanish reel that was stored with no language: too short for the detector.
REEL = ["2 tortillas de trigo 🌾", "25g tomate frito 🥫", "4 lonchas jamón york 🍖", "4 lonchas mozzarella 🧀",
        "200g mix 4 quesos 🧀"]
GERMAN = RecipeExtraction(
    name="Pfannkuchen", ingredients=["250 g Mehl", "3 Eier", "500 ml Milch", "1 Prise Salz"],
    directions=["Mehl und Eier in einer großen Schüssel verrühren und langsam die Milch dazugeben.",
                "Den Teig eine halbe Stunde ruhen lassen und dann in der heißen Pfanne goldbraun backen."])
IN_ENGLISH = RecipeExtraction(
    name="Pancakes", ingredients=["250 g flour", "3 eggs", "500 ml milk", "1 pinch of salt"],
    directions=["Whisk the flour and the eggs together in a large bowl and slowly add the milk.",
                "Let the batter rest for half an hour, then bake in the hot frying pan until golden brown."])


def _text(recipe: RecipeExtraction) -> str:
    return "\n".join([recipe.name, *recipe.ingredients, *recipe.directions])


# ── the EPUB reader ─────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("language", RECIPES)
def test_a_chapter_with_a_foreign_recipe_is_read(language: str):
    assert is_recipe_candidate(RECIPES[language])


def test_an_old_books_amounts_stand_after_their_unit():
    assert reads_as_foreign_recipe("Pasta casalinga. Farina, grammi 200. Burro, grammi 50. Impastare con due uova.")


@pytest.mark.parametrize("text", [
    "Inhalt\nVorspeisen 10\nSuppen 24\nHauptgerichte 45\nKuchen und Torten 98",
    "Alle Rechte vorbehalten. Kein Teil dieses Werkes darf ohne schriftliche Genehmigung des Verlags kopiert werden.",
    "Über die Autorin: Sie lebt mit ihrem Mann und zwei Katzen in Hamburg und schreibt seit zwanzig Jahren.",
    "When I was in France I read the word recette on 4 doors.",
])
def test_a_chapter_with_no_recipe_is_still_left_out(text: str):
    assert not is_recipe_candidate(text, "de")


def test_a_chapter_in_a_language_the_words_do_not_cover_is_read_not_dropped():
    polish = "Naleśniki\nSkładniki\n250 g mąki\n3 jajka\n500 ml mleka\nWymieszać mąkę z jajkami i powoli dodać mleko."
    assert is_recipe_candidate(polish)
    assert is_recipe_candidate("Bliny 3", "pl")
    assert not is_recipe_candidate("Bliny 3", "en")


def test_no_recipe_of_a_german_book_is_dropped_beside_one_that_has_english_looking_words(tmp_path: Path):
    """"Gramm", "ml" and "Methode" passed the English test, so the other chapters were dropped unseen."""
    bread = "Brot\nZutaten\n500 Gramm Mehl\n300 ml Wasser\nMethode\nMehl und Wasser mischen."
    book = epub.EpubBook()
    book.set_identifier("de")
    book.set_title("Kochbuch")
    book.set_language("de")
    items = []
    for i, text in enumerate([RECIPES["de"], RECIPES["de"].replace("Pfannkuchen", "Waffeln"), bread]):
        item = epub.EpubHtml(title=f"c{i}", file_name=f"c{i}.xhtml", lang="de")
        item.content = "".join(f"<p>{line}</p>" for line in text.split("\n"))
        book.add_item(item)
        items.append(item)
    book.toc = tuple(items)
    book.spine = items
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    path = tmp_path / "book.epub"
    epub.write_epub(str(path), book)
    chunks = EpubReader().read(str(path))
    assert [c.text.split("\n")[0] for c in chunks] == ["Pfannkuchen", "Waffeln", "Brot"]
    assert {c.stated_language for c in chunks} == {"de"}


# ── the prompts ─────────────────────────────────────────────────────────────────────────────────────────────────

def test_both_extraction_prompts_say_never_to_translate():
    for prompt in (gemini.build_extract_prompt("x"), gemini.build_plain_text_prompt("x")):
        assert "never translate" in prompt.lower()


# ── EXTRACT ─────────────────────────────────────────────────────────────────────────────────────────────────────

def _extract(*replies: RecipeExtraction) -> Any:
    with patch("recipeparser.core.stages.extract.extract_recipes",
               side_effect=[RecipeList(recipes=[r]) for r in replies]):
        return extract(_text(GERMAN), client=MagicMock(), conv=Convention("de", None))


def test_a_translated_recipe_is_extracted_once_more():
    result = _extract(IN_ENGLISH, GERMAN)
    assert [r.name for r in result.recipes] == ["Pfannkuchen"]
    assert (result.rewritten, result.translated) == ([], ())


def test_a_recipe_translated_twice_is_dropped_by_name():
    result = _extract(IN_ENGLISH, IN_ENGLISH)
    assert (result.recipes, result.rewritten, result.translated) == ([], [], ("Pancakes",))


def test_a_copy_and_one_half_of_a_bilingual_page_are_not_translations():
    assert not is_translated(_text(GERMAN), _text(GERMAN))
    both = _text(GERMAN) + "\n" + _text(IN_ENGLISH)
    assert not is_translated(both, _text(IN_ENGLISH))
    assert not is_translated(both, _text(GERMAN))


# ── each recipe's language ──────────────────────────────────────────────────────────────────────────────────────

def _language(text: str, stated: Optional[str], base: str = "en", region: Optional[str] = None) -> ChunkLanguage:
    chunk = Chunk(text="", input_type=InputType.URL, stated_language=stated, stated_region=region)
    return recipe_language(chunk_language(chunk), chunk, text, base)


def test_a_recipe_too_short_for_the_detector_is_told_by_its_words():
    assert _language("\n".join(["Jamón y Queso", *REEL]), None) == ("es", None)


@pytest.mark.parametrize("text", ["Mayo\n3/4 cup avocado oil\n1 egg\nBlend with salt.",
                                  "Greek White Sauce\n8 oz. vinegar\nMix all ingredients and refrigerate",
                                  "Crème Brûlée\n2 cups cream\n5 egg yolks\n1/2 cup sugar"])
def test_a_short_english_recipe_is_never_taken_for_a_foreign_one(text: str):
    assert _language(text, None).language in ("en", "und")


def test_words_that_settle_nothing_leave_the_language_undecided():
    assert language_by_words("Fonds de Cuisine Simple") is None
    assert _language("Fonds de Cuisine Simple", None) == ("und", None)


def test_the_language_of_a_pages_frame_does_not_hide_the_recipes():
    assert _language(_text(GERMAN), "en", region="US") == ("de", None)
    assert _language(_text(IN_ENGLISH), "nl", base="nl") == ("en", None)


def test_any_other_stated_language_stands_and_so_does_one_the_words_agree_with():
    assert _language(_text(GERMAN), "nl") == ("nl", None)
    assert _language(_text(GERMAN), "de", region="CH") == ("de", "CH")
    assert _language("Rührei\n4 Eier", "en", region="GB") == ("en", "GB")


# ── REFINE, and the whole pipeline ──────────────────────────────────────────────────────────────────────────────

def _refinement(title: str, lines: List[str], steps: List[str]) -> CayenneRefinement:
    return CayenneRefinement(
        title=title, base_servings=4,
        structured_ingredients=[
            StructuredIngredient(id=f"ing_{i:02d}", kind="ingredient", name=line, fallback_string=line)
            for i, line in enumerate(lines, 1)],
        tokenized_directions=[TokenizedDirection(step=i, text=step, kind="step") for i, step in enumerate(steps, 1)])


@pytest.mark.parametrize("title, stored", [("Pancakes", "Pfannkuchen"), ("Pfannkuchen", "Pfannkuchen")])
def test_a_title_refine_translated_is_the_sources_again(title: str, stored: str):
    with patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne",
               return_value=_refinement(title, GERMAN.ingredients, GERMAN.directions)):
        assert refine(GERMAN, MagicMock(), conv=Convention("de", None)).title == stored


def _import(chunk: Chunk, raw: RecipeExtraction, title: str) -> Any:
    kind = "extract_recipe_from_text" if chunk.input_type.plain_text else "extract_recipes"
    with patch(f"recipeparser.core.stages.extract.{kind}", return_value=RecipeList(recipes=[raw])), \
         patch("recipeparser.core.stages.refine.refine_recipe_for_cayenne",
               return_value=_refinement(title, raw.ingredients, raw.directions)), \
         patch("recipeparser.core.pipeline.embed", return_value=_EMBEDDING):
        [result] = _pipeline().run([chunk], base_language="en")
    return result


@pytest.mark.parametrize("kind", [InputType.URL, InputType.PDF, InputType.EPUB, InputType.IMAGE,
                                  InputType.PAPRIKA_LEGACY, InputType.MELA, InputType.RECIPE_KEEPER,
                                  InputType.PLAN_TO_EAT, InputType.JSON_LD, InputType.COPY_ME_THAT, InputType.CROUTON])
def test_every_source_stores_the_recipe_in_its_own_language(kind: InputType):
    result = _import(Chunk(text=_text(GERMAN), input_type=kind), GERMAN, "Pancakes")
    assert (result.language, result.title) == ("de", "Pfannkuchen")
    assert result.ingredient_lines == GERMAN.ingredients
    assert result.direction_steps == GERMAN.directions


def test_a_spanish_reel_on_an_english_site_is_stored_as_spanish():
    raw = RecipeExtraction(name="Jamón y Queso", ingredients=REEL, directions=[])
    page = "Instagram\nLog in to like or comment.\nJamón y Queso\n" + "\n".join(REEL)
    assert _import(Chunk(text=page, input_type=InputType.URL), raw, "Jamón y Queso").language == "es"
