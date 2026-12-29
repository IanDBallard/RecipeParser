"""tests/unit/stages/test_assemble.py — ASSEMBLE resolves the citation into the four columns."""
import pytest

from recipeparser.core.citation import book_citation, web_citation
from recipeparser.core.models import SourceMeta
from recipeparser.core.stages.assemble import assemble
from recipeparser.core.video import StatedVideo
from recipeparser.models import CayenneRefinement, RecipePan, StructuredIngredient, TokenizedDirection


def _refined() -> CayenneRefinement:
    return CayenneRefinement(
        title="Cake",
        base_servings=2,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient", name="flour", fallback_string="1 cup flour", line_index=0
            )
        ],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|flour}}.")],
    )


def _assemble(**kwargs):
    kwargs.setdefault("source_url", None)
    return assemble(
        recipe=_refined(), embedding=[0.0] * 1536, image_url=None, grid_categories={}, **kwargs,
            language="en", stated_region=None
    )


def test_assemble_writes_the_four_columns():
    r = _assemble(citation=book_citation("Italian Food", "Elizabeth David"))
    assert (r.source_kind, r.source_key, r.source_title, r.source_author) == (
        "book", "italian food", "Italian Food", "Elizabeth David")


def test_assemble_without_a_citation_leaves_all_four_null():
    r = _assemble()
    assert (r.source_kind, r.source_key, r.source_title, r.source_author) == (None, None, None, None)


def test_assemble_an_untitled_book_has_no_key():
    r = _assemble(citation=book_citation(None, None))
    assert (r.source_kind, r.source_key, r.source_title) == ("unknown", None, None)


def test_assemble_writes_no_source():
    # Cayenne F-1109: the free-text `source` column is going; the four facts are the citation. A Paprika
    # entry's own statement no longer reaches the row as `source`: its citation already holds it.
    r = _assemble(citation=book_citation("Italian Food", "Elizabeth David"))
    assert r.source is None
    assert "source" not in r.model_fields_set
    r = _assemble(citation=web_citation("https://cooking.nytimes.com/r/1"), meta=SourceMeta(notes="Good"))
    assert r.source is None
    assert r.source_key == "cooking.nytimes.com"


def test_assemble_cleans_the_source_url():
    r = _assemble(source_url="https://a.com/r?utm_source=x&p=123#top")
    assert r.source_url == "https://a.com/r?p=123"
    assert _assemble(source_url="The Food of Sichuan — Fuchsia Dunlop").source_url is None
    assert _assemble(source_url=None).source_url is None


def test_a_stated_total_fills_the_cook_span_when_cook_is_absent():
    r = _assemble(total_time="8 to 10 hours, plus refrigeration")
    assert (r.cook_min_minutes, r.cook_max_minutes, r.cook_note) == (480, 600, "plus refrigeration")
    assert r.cook_time is None            # the text column is what the page said for cook: nothing


def test_a_stated_total_less_the_prep_fills_the_cook_span_so_prep_and_cook_add_to_it():
    # Cayenne F-877: The Best Yorkshire Pudding stated prep 5 min and a total, no cook; Cayenne adds
    # prep and cook, so the cook span is the total less the prep.
    r = _assemble(prep_time="5 min", total_time="35 min")
    assert (r.prep_min_minutes, r.cook_min_minutes, r.cook_max_minutes) == (5, 30, 30)
    assert r.cook_time is None


def test_a_total_with_a_range_or_no_more_than_the_prep_is_the_cook_span_as_before():
    r = _assemble(prep_time="10 to 15 min", total_time="45 min")
    assert (r.cook_min_minutes, r.cook_max_minutes) == (45, 45)
    r = _assemble(prep_time="40 min", total_time="30 min")
    assert (r.cook_min_minutes, r.cook_max_minutes) == (30, 30)


def test_the_pages_own_times_beat_the_models_reading():
    meta = SourceMeta(prep_time="5 min", total_time="1 hr 35 min")
    r = _assemble(prep_time="5 mins", meta=meta)
    assert (r.prep_min_minutes, r.cook_min_minutes, r.cook_max_minutes) == (5, 90, 90)


def test_a_stated_cook_time_beats_the_total():
    r = _assemble(cook_time="30 mins", total_time="8 hours")
    assert (r.cook_min_minutes, r.cook_max_minutes) == (30, 30)
    assert r.cook_time == "30 mins"


def test_a_paprika_cook_time_still_beats_both():
    r = _assemble(cook_time="30 mins", total_time="8 hours", meta=SourceMeta(cook_time="45 mins"))
    assert (r.cook_min_minutes, r.cook_max_minutes, r.cook_time) == (45, 45, "45 mins")


def test_the_extracted_description_and_nutrition_are_kept_when_no_source_states_them():
    r = _assemble(description="A weeknight noodle dish.", nutritional_info="572 calories; 19 grams fat")
    assert r.description == "A weeknight noodle dish."
    assert r.nutritional_info == "572 calories; 19 grams fat"


def test_a_source_statement_beats_the_extracted_description_and_nutrition():
    meta = SourceMeta(description="The page's own blurb.", nutritional_info="Per serving: 600 kcal")
    r = _assemble(description="model's blurb", nutritional_info="model's nutrition", meta=meta)
    assert r.description == "The page's own blurb."
    assert r.nutritional_info == "Per serving: 600 kcal"


def test_a_source_that_states_only_one_of_them_does_not_blank_the_other():
    meta = SourceMeta(description="The page's own blurb.")
    r = _assemble(description="model's blurb", nutritional_info="572 calories", meta=meta)
    assert r.description == "The page's own blurb."
    assert r.nutritional_info == "572 calories"


def test_nothing_stated_anywhere_stays_null():
    r = _assemble()
    assert (r.description, r.nutritional_info, r.cook_min_minutes) == (None, None, None)


def test_the_extracted_notes_are_kept_when_no_source_states_them():
    r = _assemble(notes="Best the next day.")
    assert r.notes == "Best the next day."


def test_a_source_statement_beats_the_extracted_notes():
    r = _assemble(notes="model's note", meta=SourceMeta(notes="The cook's own note."))
    assert r.notes == "The cook's own note."


def test_a_source_with_no_notes_does_not_blank_the_extracted_ones():
    r = _assemble(notes="Best the next day.", meta=SourceMeta(description="A blurb."))
    assert r.notes == "Best the next day."


def test_the_full_pipeline_hands_assemble_the_four_extracted_fields(monkeypatch):
    """The call site in RecipePipeline._process_chunk passes total_time, description, nutritional_info and notes."""
    import inspect

    from recipeparser.core import pipeline as pipeline_mod

    src = inspect.getsource(pipeline_mod.RecipePipeline._process_chunk)
    for name in ("total_time", "description", "nutritional_info", "notes"):
        assert f"{name}=raw.{name}," in src, name


def test_assemble_carries_the_tins_bake_type_and_bake_step():
    refined = _refined()
    refined.pans = [RecipePan(id="pan_01", raw="a 20 cm tin", shape="round", family="round-cake")]
    refined.bake_type = "sponge"
    refined.bake_step = 0
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
        language="en", stated_region=None)
    assert r.pans == refined.pans
    assert (r.bake_type, r.bake_step) == ("sponge", 0)


# --- Cayenne restore (plan B task 3) -----------------------------------------

_SPANS = {
    "servings_min": 10, "servings_max": 12, "servings_note": "cakes",
    "prep_min_minutes": 30, "prep_max_minutes": 45, "prep_note": "overnight",
    "cook_min_minutes": 60, "cook_max_minutes": 90, "cook_note": "slow",
    "base_servings": 10,
}


def test_assemble_uses_given_spans():
    r = _assemble(spans=_SPANS, servings_text=None, prep_time="1 hr", cook_time="2 hr")
    for key, value in _SPANS.items():
        assert getattr(r, key) == value, key


def test_assemble_carries_restore_fields():
    from recipeparser.core.models import RestoreFields

    r = _assemble(
        restore=RestoreFields(is_favourite=True, source_uom_system="UK", image_source="generated", stale=True)
    )
    assert (r.is_favourite, r.source_uom_system, r.image_source, r.stale) == (True, "UK", "generated", True)


@pytest.mark.parametrize("stated,kept", [(("dish", "component"), ["dish", "component"]), ((), []), (None, None)])
def test_assemble_carries_a_restores_roles(stated, kept):
    from recipeparser.core.models import RestoreFields

    assert _assemble(restore=RestoreFields(roles=stated)).roles == kept
    assert _assemble().roles is None


# --- servings_source (servings at ingest, D44) --------------------------------


def test_assemble_sets_servings_source():
    r = _assemble(servings_text="Serves 2")
    assert (r.base_servings, r.servings_source) == (2, "stated")
    r = _assemble(servings_text=None)
    assert (r.base_servings, r.servings_source) == (2, "estimated")


def test_assemble_a_bake_with_a_tin_takes_the_tin():
    refined = _refined()
    refined.pans = [RecipePan(id="pan_01", raw="two 20 cm tins", count=2, family="round-cake", dims_mm={"d": 200})]
    refined.bake_type = "butter-cake"
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
                 servings_text="Makes one cake", language="en", stated_region=None)
    assert (r.base_servings, r.servings_source) == (8, "tin")


def test_assemble_a_bake_of_one_without_a_tin_takes_the_models_estimate_not_the_one():
    # "Makes 1 cake" parses to servings_min 1; the estimate is REFINE's, not the yield's count.
    refined = _refined()
    refined.base_servings = 10
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
                 servings_text="1 cake", language="en", stated_region=None)
    assert (r.base_servings, r.servings_source) == (10, "estimated")
    assert r.servings_min == 1


def test_assemble_a_bake_of_one_with_no_tin_and_no_estimate_leaves_base_servings_null():
    # The yield's "1" counts the cake: with nothing else, base_servings stays null (the spec's parse
    # failure) for the next backfill, never the servings_min fallback.
    refined = _refined()
    refined.base_servings = None
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
                 servings_text="1 cake", language="en", stated_region=None)
    assert (r.base_servings, r.servings_source) == (None, None)
    assert r.servings_min == 1


def test_assemble_given_spans_carries_their_servings_source():
    r = _assemble(spans={**_SPANS, "servings_source": "tin"})
    assert (r.base_servings, r.servings_source) == (10, "tin")
    assert _assemble(spans=_SPANS).servings_source is None


def test_assemble_wraps_the_counts_the_method_writes():
    # Cayenne scaling text audit (2026-10-24): "all four of the eggs" and "Cut into 16 squares" scale.
    recipe = CayenneRefinement(
        title="Brownies",
        base_servings=16,
        structured_ingredients=[
            StructuredIngredient(
                id="ing_01", kind="ingredient", amount=4, unit="large", name="eggs",
                fallback_string="4 large eggs", line_index=0,
            )
        ],
        tokenized_directions=[
            TokenizedDirection(step=1, kind="step", text="Stir in all four of the {{ing_01|eggs|none}}."),
            TokenizedDirection(step=2, kind="step", text="Cut into 16 squares."),
        ],
    )
    r = assemble(recipe=recipe, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
                 servings_text="Yields one 9-inch-square pan of brownies",
                 direction_steps=["Stir in all four of the eggs.", "Cut into 16 squares."],
                 language="en", stated_region=None)
    assert [d.text for d in r.tokenized_directions] == [
        "Stir in all {{ing_01|four|4}} of the {{ing_01|eggs|none}}.",
        "Cut into {{yield:16|16}} squares.",
    ]


def test_assemble_carries_the_checked_yield_to_the_row():
    refined = _refined()
    refined.yield_checked = {
        "kind": "pieces", "container": None, "area": None,
        "pieces": {"count": 8, "noun": "roll", "weight_g": 90, "diameter_mm": None}, "edited": False,
    }
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
        language="en", stated_region=None)
    assert r.yield_spec == refined.yield_checked


def test_assemble_carries_restore_list_paths_and_keeps_them_out_of_tags():
    from recipeparser.core.models import RestoreFields

    r = assemble(
        recipe=_refined(), embedding=[0.0] * 1536, source_url=None, image_url=None,
        grid_categories={"Course": ["Dessert"]},
        restore=RestoreFields(list_paths=(("Weekday Bakes",),)), language="en", stated_region=None,
    )
    assert r.list_paths == [["Weekday Bakes"]]
    assert "Weekday Bakes" not in r.categories
    assert r.grid_categories == {"Course": ["Dessert"]}


def test_recipe_keeper_extraction_error_is_an_unreadable_input():
    from recipeparser.exceptions import RecipeKeeperExtractionError, UnreadableInputError

    assert issubclass(RecipeKeeperExtractionError, UnreadableInputError)


def test_a_dutch_recipes_times_and_yield_are_read_and_its_words_kept():
    r = _assemble(prep_time="10 minuten", cook_time="1,5 uur", servings_text="voor 4 personen")
    assert (r.prep_min_minutes, r.cook_min_minutes, r.cook_note) == (10, 90, None)
    assert (r.prep_time, r.cook_time) == ("10 minuten", "1,5 uur")
    assert (r.base_servings, r.servings_source, r.servings_min) == (4, "stated", 4)


def test_a_foreign_total_less_the_prep_is_the_cook_span():
    r = _assemble(prep_time="10 Minuten", total_time="1 Stunde")
    assert (r.prep_min_minutes, r.cook_min_minutes) == (10, 50)


def test_one_foreign_cake_is_estimated_not_one_serving():
    r = _assemble(servings_text="1 taart")
    assert (r.base_servings, r.servings_source, r.servings_note) == (2, "estimated", "taart")


def _in(language, region=None, detected=None, evidence=None):
    refined = _refined()
    refined.source_uom_system_detected, refined.source_uom_system_evidence = detected, evidence
    r = assemble(recipe=refined, embedding=[0.0] * 1536, source_url=None, image_url=None, grid_categories={},
                 language=language, stated_region=region)
    return r.source_uom_system_detected, r.source_uom_system_evidence, r.source_region


def test_a_european_recipe_measures_by_eu_unless_it_says_otherwise():
    assert _in("nl") == ("EU", None, None)
    assert _in("fr", "CA") == ("EU", None, "CA")
    assert _in("es", "US") == ("US", None, "US")
    assert _in("de", None, "UK", "British cups") == ("UK", "British cups", "GB")
    assert _in("de", None, "US", "Zucchini") == _in("nl", None, "UK", "aubergine") == ("EU", None, None)
    assert _in("en", None, "UK", "caster sugar") == ("UK", "caster sugar", "GB")
    assert _in("en") == _in("und") == _in("ja") == (None, None, None)


def test_a_video_the_page_plays_is_the_very_address_saved_as_the_source():
    meta = SourceMeta(video=StatedVideo(None, "Stew"))
    r = _assemble(source_url="https://a.test/stew?utm_source=x#top", meta=meta)
    assert (r.video_url, r.video_title) == ("https://a.test/stew", "Stew")
    assert r.video_url == r.source_url


def test_a_video_the_page_plays_with_no_source_gives_neither_value():
    r = _assemble(meta=SourceMeta(video=StatedVideo(None, "Stew")))
    assert (r.video_url, r.video_title) == (None, None)


def test_a_stated_video_address_is_kept_and_a_refused_one_costs_its_title_too():
    watch = "https://www.youtube.com/watch?v=TZaWrYq2IAI"
    r = _assemble(source_url="https://a.test/stew", meta=SourceMeta(video=StatedVideo(watch)))
    assert (r.video_url, r.video_title) == (watch, None)
    r = _assemble(meta=SourceMeta(video=StatedVideo("https://", "Stew")))
    assert (r.video_url, r.video_title) == (None, None)
