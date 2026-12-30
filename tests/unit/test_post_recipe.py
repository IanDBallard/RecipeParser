"""core/post_recipe.py: is a post's recipe complete, and is a page's recipe the post's dish (rules 5 and 6)."""
from __future__ import annotations

import pytest

from recipeparser.core.post_recipe import (
    ADDRESS,
    best_match,
    is_complete,
    is_same_dish,
    telling_words,
    without_addresses,
    words_in_post,
)
from recipeparser.models import RecipeExtraction


def _recipe(name="Soup", ingredients=("1 onion", "salt", "lemon"), steps=("Boil.", "Serve.")):
    return RecipeExtraction(name=name, ingredients=list(ingredients), directions=list(steps))


# Every row of rule 6 in docs/superpowers/specs/2026-12-29-social-post-links-pairs.md, with the answer of its
# "Rule" column: some are known misses, which a person would answer the other way.
_PAIRS = [
    ("The coziest chicken curry 😍 Recipe: https://ablog.com/chicken-curry/", "Easy Chicken Curry", True),
    ("My 20-minute chicken curry! Full recipe https://ablog.com/r/1182", "Vegetable Curry", False),
    (
        "Creamy mushroom pasta for busy nights. Recipe on the blog: https://ablog.com/?p=812",
        "Creamy Chicken Pasta", False,
    ),
    (
        "Creamy mushroom pasta. Also love my https://ablog.com/creamy-tuscan-chicken-pasta/",
        "Creamy Tuscan Chicken Pasta", False,
    ),
    ("Lemon garlic salmon in the air fryer. Get it here https://bit.ly/3xYz", "Lemon Garlic Shrimp", False),
    (
        "Lemon garlic salmon in the air fryer. Get it here https://bit.ly/3xYz",
        "Air Fryer Salmon with Lemon and Garlic", True,
    ),
    ("Strawberry cheesecakes in a jar! https://ablog.com/p/77", "No-Bake Strawberry Cheesecake", False),
    ("Blueberry muffins, bakery style https://bit.ly/mfn", "Bakery Style Blueberry Muffin", True),
    ("Crispy smashed potatoes 🥔 https://bit.ly/spud", "Smashed Potato", True),
    ("Roast tomatoes and feta, done. https://bit.ly/tf", "Tomato Feta Bake", False),
    ("Ultimate mac and cheese 🧀 https://bit.ly/mac1", "Macaroni Cheese", False),
    ("Mac n cheese like my nan made https://ablog.co.uk/macaroni-cheese", "Macaroni Cheese", False),
    ("Pollo al curry facilísimo 🍛 Receta: https://ablog.com/r/55", "Chicken Curry", False),
    ("Gâteau au chocolat fondant 🍫 la recette https://bit.ly/gat", "Molten Chocolate Cake", False),
    ("Bananenbrot, super saftig! Rezept: https://ablog.com/banana-bread", "Banana Bread", False),
    ("Linsensuppe wie bei Oma. Rezept https://bit.ly/lins", "Lentil Soup", False),
    ("Crème brûlée at home https://bit.ly/cb", "Creme Brulee", True),
    ("𝗕𝗿𝗼𝘄𝗻 𝗕𝘂𝘁𝘁𝗲𝗿 𝗖𝗼𝗼𝗸𝗶𝗲𝘀 🍪 https://bit.ly/bbc", "Brown Butter Cookies", True),
    ("🍝🔥 You NEED this. Link: https://ablog.com/spicy-vodka-pasta", "Spicy Vodka Pasta", False),
    ("🍝🔥 You NEED this. Link: https://bit.ly/svp", "Spicy Vodka Pasta", False),
    ("New on the blog! https://ablog.com/thai-green-curry", "Thai Green Curry", False),
    ("This dish changed my life. Recipe: https://bit.ly/life", "Baked Feta Pasta", False),
    ("#pecanpiecobbler #thanksgiving is sorted https://bit.ly/ppc", "Pecan Pie Cobbler", True),
    ("Chocolate chip cookies! Mix butter, sugar, flour and bake. https://bit.ly/ccc", "Butter Chicken", False),
    ("Chicken fajita bowls with peppers, onions, rice and lime. https://bit.ly/faj", "Lime Chicken Rice Soup", False),
    ("Beef stew. Serve with crusty garlic bread: https://ablog.com/garlic-bread", "Garlic Bread", True),
    ("Banana pancakes today. My banana bread is here https://bit.ly/bb", "Banana Bread", True),
    ("Vegan chocolate cake. https://bit.ly/vcc", "Chocolate Cake", True),
    ("Red lentil soup 🥣 https://bit.ly/rls", "Tomato Soup", False),
    ("One pot chicken and rice https://bit.ly/ocr", "One Pot Pasta", False),
    ("Slow cooker pulled pork https://bit.ly/pp", "Slow Cooker Beef Stew", False),
    ("Grilled chicken with chimichurri https://bit.ly/chim", "Chimichurri Sauce", False),
    ("Creamy Chicken Pasta | Dinner ideas", "Pasta with Chicken in a Creamy Sauce", False),
    ("Creamy Chicken Pasta | Dinner ideas, Bacon recipes, Soup", "Bacon Soup", True),
    ("Mississippi Pot Roast | Slow cooker recipes", "Slow Cooker Mississippi Roast", True),
    ("Taco Soup | Easy soup recipes", "Easy Taco Casserole", False),
    ("Marry Me Chicken", "Creamy Sun-Dried Tomato Chicken", False),
    ("Betty Crocker | Dinner", "Betty Crocker Pancakes", False),
    ("Kladdkaka | Swedish sticky chocolate cake", "Swedish Sticky Chocolate Cake (Kladdkaka)", True),
    ("Apple Crumble | Desserts", "Apple Pie", False),
]


@pytest.mark.parametrize("post,name,same", _PAIRS)
def test_the_invented_pairs_get_the_answer_of_the_rule(post, name, same):
    assert is_same_dish(name, post) is same


@pytest.mark.parametrize("name,post,same", [
    ("Easy Recipe", "easy recipe for soup", False),                        # nothing but filler
    ("Lemon Lentil Soup", "https://a.com/lemon-lentil-soup", False),       # a link cannot vouch for itself
    ("Lemon Lentil Soup", "[Read it](HTTPS://a.com/lemon-lentil-soup)", False),
    ("Lemon Lentil Soup", "https://a.com/#lemonlentilsoup", False),        # nor can a hashtag inside one
    ("Lemon Lentil Soup", "Dinner https://a.com/r_(lemon-lentil-soup)", False),  # nor the brackets it holds
    ("Lemon Lentil Soup", "Dinner https://a.com/r_((lemon-lentil-soup))", False),
    ("Lemon Lentil Soup", "Dinner https://a.com/r[lemon-lentil-soup]", False),
    ("Lemon Lentil Soup", "Dinner https://a.com/r{lemon}-lentil-soup", False),
    ("Lemon Lentil Soup", "Dinner https://a.com/r)lemon-lentil-soup", False),
    ("Lemon Lentil Soup", "Dinner [Read it](https://a.com/r_(lemon-lentil-soup))", False),
    ("Lemon Lentil Soup", "Dinner [Read it](https://a.com/r_((x)lemon-lentil-soup)", False),
    ("Lemon Lentil Soup", "Dinner [a.com/lemon-lentil-soup](https://a.com/lemon-lentil-soup)", False),
    ("Lemon Lentil Soup", "Dinner [www.a.com/lemon-lentil-soup...](https://a.com/r)", False),
    ("Lemon Lentil Soup", "Dinner www.a.com/lemon-lentil-soup https://a.com/r1", False),
    ("Lemon Lentil Soup", "Dinner WWW.a.com/r_(lemon-lentil-soup)", False),
    ("Lemon Lentil Soup", "[Lemon lentil soup](https://a.com/r)", True),  # a label of words is the author's
    ("Lemon Lentil Soup", "Dinner (https://a.com/r)Lemon lentil soup", True),  # words after an address in brackets
    ("Lemon Lentil Soup", r"Dinner https://a.com/r/[\#lemonlentilsoup](https://www.youtube.com/hashtag/x)", True),
    ("Lemon Lentil Soup", "Lemon lentil soup.It is good", True),            # a dot in running text is no address
    ("Lemon Lentil Soup", "Dinner a.com/lemon-lentil-soup", True),          # so nor is this one
    ("Chocolate Chip Cookies", "a chocolate chip cookie", True),
    ("Crème Brûlée", "creme brulee tonight", True),
    ("Pecan Pie Cobbler", "\U0001d5e3\U0001d5f2\U0001d5f0\U0001d5ee\U0001d5fb pie cobbler", True),  # styled letters
    ("Pecan Pie Cobbler", "sorted! #bestpecanpiecobbler", True),
    ("The Best Mac and Cheese", "#maccheese tonight", True),               # the telling words joined
    ("Mac and Cheese", "#easymacandcheese tonight", True),                 # the whole name joined
    ("Pecan Pie Cobbler", "#cobblerpecanpie", False),                      # not in order
    ("Pecan Pie Cobbler", "bestpecanpiecobbler", False),                   # not a hashtag
    ("Brownies", "#browniesandmore", False),                               # one word needs the word itself
    ("The Brownies", "#thebrownies", False),                               # filler does not make it two
    ("Brownies", "#brownies", True),
])
def test_is_same_dish(name, post, same):
    assert is_same_dish(name, post) is same


@pytest.mark.parametrize("ingredients,steps,complete", [
    (["200 g lentils", "salt", "lemon"], ["Boil.", "Serve."], True),       # a third hold a figure
    (["½ onion", "salt", "lemon"], ["Boil.", "Serve."], True),             # a fraction sign counts
    (["200 g lentils", "salt"], ["Boil.", "Serve."], False),
    (["lentils", "salt", "lemon"], ["Boil.", "Serve."], False),
    (["1 onion", "salt", "lemon", "oil"], ["Boil.", "Serve."], False),     # a quarter
    (["1 onion", "salt", "lemon"], ["Bake at 180C"], False),
    (["1 onion", "salt", "lemon"], [" ".join(["stir"] * 20)], True),
    (["1 onion", "salt", "lemon"], [" ".join(["stir"] * 19)], False),
    (["**Soup**", "1 onion", "salt"], ["Boil.", "Serve."], False),         # a heading is no ingredient
    (["1 onion", "salt", "lemon"], ["**Soup**", "Boil."], False),          # nor a step
    (["1 onion", "salt", " "], ["Boil.", "Serve."], False),                # a blank line is neither
    (["1 onion", "salt", "lemon"], ["Boil.", " "], False),
    ([], [], False),
])
def test_is_complete(ingredients, steps, complete):
    assert is_complete(_recipe(ingredients=ingredients, steps=steps)) is complete


def test_the_match_with_the_most_telling_words_wins_and_an_incomplete_one_never_does():
    plain = _recipe("Chicken Pasta")
    right = _recipe("Creamy Chicken Bacon Pasta")
    no_steps = _recipe("Creamy Chicken and Bacon Pasta", steps=())
    assert best_match([no_steps, plain, right], "creamy chicken and bacon pasta") is right
    assert best_match([no_steps], "creamy chicken and bacon pasta") is None


def test_of_equals_the_first_on_the_page_is_taken():
    first, second = _recipe("Chicken Pasta"), _recipe("Bacon Pasta")
    assert best_match([first, second], "chicken and bacon pasta") is first
    assert best_match([second, first], "chicken and bacon pasta") is second


def test_no_recipe_for_the_dish_gives_none():
    assert best_match([_recipe("Apple Pie")], "chicken and bacon pasta") is None
    assert best_match([], "chicken and bacon pasta") is None


def test_telling_words_leave_out_filler_and_repeats_and_keep_the_order():
    assert telling_words("My Easy Lemon Soup with Lemon and Crème") == ["lemon", "soup", "creme"]


def test_the_designs_whole_filler_list_gives_no_telling_word():
    listed = (
        "the, a, an, and, of, for, in, on, with, to, is, my, our, your, this, it, i, you, so, or, at, from, by, no, "
        "easy, best, quick, simple, perfect, homemade, recipe, recipes, video, how, make"
    )
    assert telling_words(listed) == []
    assert telling_words(f"{listed}, soup") == ["soup"]


def test_words_in_post_reads_styled_letters():
    assert words_in_post("\U0001d5e3\U0001d5f2\U0001d5f0\U0001d5ee\U0001d5fb Pie for 4") == ["pecan", "pie", "for"]


@pytest.mark.parametrize("text,address", [
    ("see https://a.com/soup?x=1#top now", "https://a.com/soup?x=1#top"),
    ("[Soup](https://a.com/soup) now", "https://a.com/soup"),
    ("[https://a.com/soup] now", "https://a.com/soup"),
    ('"http://a.com/soup" now', "http://a.com/soup"),
    ("“https://a.com/soup” now", "https://a.com/soup"),
    ("<https://a.com/soup> now", "https://a.com/soup"),
    ("(https://a.com/soup_(easy)) now", "https://a.com/soup_(easy)"),
    ("https://a.com/soup_(so easy)", "https://a.com/soup_"),
])
def test_an_address_ends_at_a_space_quote_or_bracket_that_is_not_balanced(text, address):
    assert ADDRESS.findall(text) == [address]


def test_without_addresses_keeps_the_words_around_one_apart():
    assert without_addresses("Soup https://a.com/pie\nPasta").split() == ["Soup", "Pasta"]
    assert words_in_post(without_addresses("Soup:https://a.com/pie [Pasta]")) == ["soup", "pasta"]
