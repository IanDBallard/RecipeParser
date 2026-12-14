import pytest

from recipeparser.adapters.ai_search.roundups import is_roundup_title


@pytest.mark.parametrize(
    "title",
    [
        "36 Delicious Ways To Use Up Leftover Rice",
        "8 Leftover Rice Recipes: What to Make With Extra Cooked Rice",
        "16 Things You Can Make With Leftover Rice",
        "Leftover Rice Recipes | 23 recipes with leftover rice",
        "The Best 30 Leftover Rice Recipes",
        "13 Crowd-Pleasing Christmas Dinner Sides",
        "20 Best-Ever Christmas Eve Side Dishes",
        "Our 50 Best Christmas Side Dish Recipes Because Your Roast Shouldn't Get All The Glory",
        "25+ Easy Weeknight Dinners",
    ],
)
def test_a_numbered_roundup_is_one(title: str) -> None:
    assert is_roundup_title(title)


@pytest.mark.parametrize(
    "title",
    [
        "",
        "Chicken Tikka Masala",
        "7-Layer Dip Recipe",
        "30-Minute Chicken Curry",
        "15 Bean Soup",
        "Hummus 3 Ways",
        "40 Cloves of Garlic Chicken",
        "5 Minute Hummus | Simple Recipes",
        "20 Minute Garlic Shrimp - Easy Weeknight Recipes",
        "20 Minute Garlic Shrimp – Easy Weeknight Recipes",
        "Chicken Tikka Masala - Swasthi's Recipes",
        "leftover rice recipes",  # no number: the page check decides
    ],
)
def test_a_recipe_or_an_unnumbered_title_is_not(title: str) -> None:
    assert not is_roundup_title(title)
