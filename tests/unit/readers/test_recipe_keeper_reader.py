"""RecipeKeeperReader: each row of the Recipe Keeper import design's §5.1 mapping table."""
from __future__ import annotations

from recipeparser.core.models import InputType
from recipeparser.io.readers.recipe_keeper import RecipeKeeperReader
from tests.goldens.paths import corpus_path
from tests.unit.readers.recipe_keeper_builder import TINY_JPEG, make_export, recipe


def read_one(tmp_path, photos=None, **fields):
    chunks = RecipeKeeperReader().read(make_export(tmp_path, [recipe(**fields)], photos))
    assert len(chunks) == 1
    return chunks[0]


def test_a_recipe_is_one_full_pipeline_chunk(tmp_path):
    c = read_one(tmp_path)
    assert c.input_type == InputType.RECIPE_KEEPER
    assert c.skip_reason is None


def test_the_chunk_text_is_title_servings_ingredients_directions(tmp_path):
    c = read_one(tmp_path, name="Pie ", yield_text="4 servings", ingredients=["1 egg", "", "¼ cup milk"],
                 directions=["1. Mix.", "", "", "2. Bake at 180°C."])
    assert c.text == (
        "Pie\n\nServings: 4 servings\n\nIngredients:\n1 egg\n¼ cup milk\n\nDirections:\n1. Mix.\n2. Bake at 180°C."
    )
    assert c.label == "Pie"


def test_entities_and_raw_utf8_are_decoded(tmp_path):
    c = read_one(tmp_path, name="Baker's Crème", ingredients=["¼ cup it’s — fine"])
    assert c.text.startswith("Baker's Crème\n")
    assert "¼ cup it’s — fine" in c.text


def test_an_empty_title_is_labelled_untitled(tmp_path):
    c = read_one(tmp_path, name="  ")
    assert c.label == "Untitled recipe"


def test_times_prefer_the_display_text_then_iso_words(tmp_path):
    c = read_one(tmp_path, prep=("15 mins", "PT15M"), cook=("", "PT1H30M"))
    assert c.meta.prep_time == "15 mins"
    assert c.meta.cook_time == "1 hr 30 min"


def test_pt0s_is_no_time(tmp_path):
    c = read_one(tmp_path, prep=("", "PT0S"), cook=("", "PT0S"))
    assert c.meta.prep_time is None and c.meta.cook_time is None


def test_notes_are_kept_one_paragraph_per_line(tmp_path):
    c = read_one(tmp_path, notes=["Keeps for a week.", "", "Freezes well."])
    assert c.meta.notes == "Keeps for a week.\nFreezes well."


def test_a_notes_only_recipe_uses_its_notes_as_directions(tmp_path):
    c = read_one(tmp_path, ingredients=[], directions=[], notes=["Mix it all and bake."])
    assert c.skip_reason is None
    assert c.text.endswith("Directions:\nMix it all and bake.")


def test_nutrition_is_the_visible_lines(tmp_path):
    c = read_one(tmp_path, nutrition=[
        ("Serving size", "1 square", "ServingSize", "1 square"),
        ("Calories", "312", "Calories", "312"),
        ("Total Fat", "16.2g", "TotalFat", "16.2"),
    ])
    assert c.meta.nutritional_info == "Serving size: 1 square\nCalories: 312\nTotal Fat: 16.2g"


def test_no_nutrition_is_none(tmp_path):
    assert read_one(tmp_path).meta.nutritional_info is None


def test_favourite_and_rating(tmp_path):
    c = read_one(tmp_path, favourite=True, rating=4)
    assert c.restore is not None and c.restore.is_favourite
    assert c.meta.rating == 4


def test_favourite_in_lower_case(tmp_path):  # Review Focus 5
    assert read_one(tmp_path, favourite="true").restore.is_favourite


def test_not_a_favourite_and_unrated(tmp_path):
    c = read_one(tmp_path, favourite=False, rating=0)
    assert c.restore is None
    assert c.meta.rating is None


def test_a_linked_source_is_the_source_url(tmp_path):
    url = "https://example.com/pie/?ref=share&utm_source=app"
    c = read_one(tmp_path, source_text=url, source_url=url)
    assert c.source_url == url
    assert c.meta.source is None
    assert c.citation.kind == "web"


def test_a_plain_source_is_the_source(tmp_path):
    c = read_one(tmp_path, source_text="Family notebook")
    assert c.source_url is None
    assert c.meta.source == "Family notebook"


def test_no_source(tmp_path):
    c = read_one(tmp_path)
    assert c.source_url is None and c.meta.source is None


def test_collections_become_one_level_list_paths(tmp_path):
    c = read_one(tmp_path, collections=["Weekday Bakes", " ", "Weekday Bakes", "Pâtisserie"])
    assert c.restore.list_paths == (("Weekday Bakes",), ("Pâtisserie",))
    assert c.restore.is_favourite is False


def test_courses_and_categories_are_dropped(tmp_path):
    c = read_one(tmp_path, courses=["Dessert", "Snack"], category="Cake")
    assert "Dessert" not in c.text and "Snack" not in c.text and "Cake" not in c.text
    assert c.restore is None


def test_the_main_photo_is_read_by_its_src(tmp_path):
    c = read_one(tmp_path, photos={"images/a_0.jpg": TINY_JPEG}, photo_src="images/a_0.jpg")
    assert c.image_bytes == TINY_JPEG
    assert c.image_content_type == "image/jpeg"


def test_no_photo(tmp_path):
    assert read_one(tmp_path).image_bytes is None


def test_the_corpus_export(tmp_path):
    chunks = RecipeKeeperReader().read(str(corpus_path("recipe-keeper.zip")))
    assert [c.label for c in chunks] == [
        "Lemon Drizzle Traybake", "Quick Tomato Soup", "Cheese Scones", "Cheese Scones",
    ]
    lemon, soup, scones, scones2 = chunks
    assert lemon.image_bytes and lemon.restore.is_favourite and lemon.restore.list_paths == (("Weekday Bakes",),)
    assert soup.image_bytes is None and soup.meta.prep_time is None and soup.meta.source == "Family notebook"
    assert scones.image_bytes != scones2.image_bytes
    assert scones2.source_url == "https://example.com/cheese-scones/?ref=share&utm_source=app"
