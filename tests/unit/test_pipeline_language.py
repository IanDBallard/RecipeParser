"""Each chunk's language is detected before EXTRACT, and its figures are read under it (foreign-language D1, D3).

EXTRACT runs for real here, with the model's reply faked, so its number check reads the source under the
chunk's convention: a German "1.500 g" is fifteen hundred grams, an English "1,500 g" too.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

from recipeparser.core.convention import UNKNOWN, Convention
from recipeparser.core.fsm import PipelineController
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.pipeline import RecipePipeline
from recipeparser.core.ports import CategorySource
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.stages.extract import extract
from recipeparser.models import (
    CayenneRecipe,
    CayenneRefinement,
    RecipeExtraction,
    RecipeList,
    StructuredIngredient,
    TokenizedDirection,
)

GERMAN_RECIPE_WITH_1_500_G = (
    "Apfelkuchen vom Blech\n\nZutaten:\n1.500 g Äpfel\n250 g Zucker\n300 g Mehl\n\n"
    "Zubereitung:\nDie Äpfel schälen, entkernen und in dünne Scheiben schneiden. Mehl und Zucker in einer "
    "großen Schüssel verrühren, die Butter dazugeben und alles zu einem glatten Teig verkneten. Den Teig auf "
    "dem Blech ausrollen, mit den Äpfeln belegen und im vorgeheizten Ofen etwa vierzig Minuten backen."
)
ENGLISH_RECIPE_WITH_1_500_G = (
    "Apple traybake\n\nIngredients:\n1,500 g apples\n250 g sugar\n300 g flour\n\n"
    "Method:\nPeel and core the apples and slice them thinly. Mix the flour and the sugar in a large bowl, "
    "rub in the butter and bring everything together into a smooth dough. Roll the dough out on the tray, "
    "lay the apples over it and bake in the preheated oven for about forty minutes, until golden."
)
_EMBEDDING = [0.1] * 1536


class _NoCategories(CategorySource):
    def load_axes(self, user_id: str = "") -> Dict[str, List[str]]:
        return {}

    def load_category_ids(self, user_id: str = "") -> Dict[str, str]:
        return {}


def _pipeline() -> RecipePipeline:
    GlobalRateLimiter().reset()
    return RecipePipeline(
        client=MagicMock(), controller=PipelineController(), category_source=_NoCategories(), rpm=9999,
        categorize_fn=lambda rows, axes, client, parents=None, limiter=None: {}, concurrency=1,
    )


def _model_reply(text: str, *_: Any, **__: Any) -> RecipeList:
    """The model's extraction: the first line is the title; the 1,500 g line is written plain, as 1500 g."""
    first = "1500 g Äpfel" if "Äpfel" in text else "1500 g apples"
    return RecipeList(recipes=[RecipeExtraction(name=text.splitlines()[0], ingredients=[first], directions=["x"])])


def _refined(raw: RecipeExtraction, **_: Any) -> CayenneRefinement:
    return CayenneRefinement(
        title=raw.name, base_servings=4,
        structured_ingredients=[StructuredIngredient(
            id="ing_01", kind="ingredient", amount=1500.0, unit="g", name="apples", fallback_string=raw.ingredients[0],
        )],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="x")],
        source_uom_system_detected="UK",
    )


def _run(chunks: List[Chunk], base_language: str = "en"):
    skips: List[str] = []
    with patch("recipeparser.core.stages.extract.extract_recipe_from_text", side_effect=_model_reply), \
         patch("recipeparser.core.stages.extract.extract_recipes", side_effect=_model_reply), \
         patch("recipeparser.core.pipeline.refine", side_effect=_refined) as refine, \
         patch("recipeparser.core.pipeline.embed", return_value=_EMBEDDING):
        out = _pipeline().run(
            chunks, base_language=base_language, on_skip=lambda _c, reason, _i: skips.append(reason),
        )
    return sorted(out, key=lambda r: r.title), refine, skips


def test_archive_chunks_detected_separately():
    out, refine, skips = _run([
        Chunk(text=GERMAN_RECIPE_WITH_1_500_G, input_type=InputType.PAPRIKA_LEGACY),
        Chunk(text=ENGLISH_RECIPE_WITH_1_500_G, input_type=InputType.PAPRIKA_LEGACY),
    ])
    # Both kept: the number check read "1.500" as German and "1,500" as English, each as 1500.
    assert skips == []
    assert sorted(r.language for r in out) == ["de", "en"]
    assert all(r.structured_ingredients[0].amount == 1500.0 for r in out)
    convs = sorted((call.kwargs["conv"] for call in refine.call_args_list), key=lambda c: c.language or "")
    assert convs == [Convention("de", None), Convention("en", None)]


def test_a_german_chunk_read_under_english_would_drop_its_line():
    """The control: with the source stated English, "1.500 g" reads 1.5 and the model's 1500 matches nothing."""
    out, _refine, skips = _run([
        Chunk(text=GERMAN_RECIPE_WITH_1_500_G, input_type=InputType.PAPRIKA_LEGACY, stated_language="en"),
    ])
    assert out == []
    assert skips == ["ingredient lines did not match the source: Apfelkuchen vom Blech"]


def test_an_english_chunk_read_under_german_would_drop_its_line():
    """The mirror control: stated German, "1,500 g" reads 1.5 and the model's 1500 matches nothing."""
    out, _refine, skips = _run([
        Chunk(text=ENGLISH_RECIPE_WITH_1_500_G, input_type=InputType.PAPRIKA_LEGACY, stated_language="de"),
    ])
    assert out == []
    assert skips == ["ingredient lines did not match the source: Apple traybake"]


def test_a_chunk_stating_a_language_with_no_convention_is_detected_not_dropped():
    """A page's lang="zz" states nothing: the chunk is detected, read and kept."""
    out, refine, skips = _run([
        Chunk(text=ENGLISH_RECIPE_WITH_1_500_G, input_type=InputType.URL, stated_language="zz", stated_region="ZZ"),
    ])
    assert skips == []
    assert [(r.language, r.source_region, r.source_region_from) for r in out] == [("en", "GB", "measures")]
    assert refine.call_args.kwargs["conv"] == Convention("en", None)


def test_a_stated_language_and_region_win_and_ride_the_result():
    out, refine, _skips = _run([
        Chunk(text=ENGLISH_RECIPE_WITH_1_500_G, input_type=InputType.URL, stated_language="en", stated_region="AU"),
    ])
    assert refine.call_args.kwargs["conv"] == Convention("en", "AU")
    assert (out[0].language, out[0].source_region, out[0].source_region_from) == ("en", "AU", "stated")


def test_with_no_stated_region_the_measuring_system_names_it():
    out, _refine, _skips = _run([Chunk(text=ENGLISH_RECIPE_WITH_1_500_G, input_type=InputType.URL)])
    # REFINE detected UK
    assert (out[0].language, out[0].source_region, out[0].source_region_from) == ("en", "GB", "measures")


def test_an_undetermined_chunk_reads_under_the_base_language_and_says_und():
    text = "Kuchen\n\n1,500 g x\n\ny"
    reply = RecipeList(recipes=[RecipeExtraction(name="Kuchen", ingredients=["1500 g x"], directions=["y"])])
    with patch("recipeparser.core.stages.extract.extract_recipes", return_value=reply), \
         patch("recipeparser.core.pipeline.refine", side_effect=_refined) as refine, \
         patch("recipeparser.core.pipeline.embed", return_value=_EMBEDDING), \
         patch("recipeparser.core.chunk_recipes.extract", wraps=extract) as extracting:
        out = _pipeline().run([Chunk(text=text, input_type=InputType.URL)], base_language="en")
    assert extracting.call_args.kwargs["conv"] == UNKNOWN  # extract's check takes both readings (D3)
    assert refine.call_args.kwargs["conv"] == Convention("en", None)
    assert out[0].language == "und"


def _restore(stated_language: Optional[str] = None) -> Chunk:
    pr = CayenneRecipe(
        title="Apple traybake", base_servings=4, structured_ingredients=[], tokenized_directions=[],
        ingredient_lines=ENGLISH_RECIPE_WITH_1_500_G.splitlines()[3:6],
        direction_steps=[ENGLISH_RECIPE_WITH_1_500_G.splitlines()[-1]],
    )
    return Chunk(text="", input_type=InputType.PAPRIKA_CAYENNE, pre_parsed=pr, pre_parsed_embedding=_EMBEDDING,
                 stated_language=stated_language)


def test_a_restore_is_detected_from_its_own_recipe_text():
    [result] = _pipeline().run([_restore()], base_language="en")
    assert result.language == "en"


def test_a_restore_keeps_a_stated_language():
    [result] = _pipeline().run([_restore(stated_language="fr")], base_language="en")
    assert result.language == "fr"
