"""visible_text: the text of a page as a reader sees it, whatever the page is built from."""
from __future__ import annotations

import time

import pytest

from recipeparser.io.readers.page_text import visible_text

_RECIPE = "<h1>Lentil Soup</h1><p>200 g red lentils</p><p>Simmer the lentils with the onion until soft.</p>"
_TEXT = "Lentil Soup\n200 g red lentils\nSimmer the lentils with the onion until soft."
_STORY = "I first ate this soup in a small town by the sea. " * 40


@pytest.mark.parametrize("html", [
    f"<body>{_RECIPE}</body>",
    f"<body><nav>Shop</nav><main>{_RECIPE}</main><footer>Contact</footer></body>",
    f"<body><article>Plum Cake</article><article>{_RECIPE}</article></body>",
    f"<body><main>{_RECIPE}</main><section><article>{_STORY}</article></section></body>",
    f"<body><main><article>{_STORY}</article><div>{_RECIPE}</div></main></body>",
    f"<body><main>{_STORY}</main><div>{_RECIPE}</div></body>",
    f"<body><form action='/'><select><option>EN</option></select>{_RECIPE}</form></body>",
    f"<body><article><header><h1>Lentil Soup</h1></header>{_RECIPE.partition('</h1>')[2]}</article></body>",
], ids=["body", "main", "after a teaser", "beside a longer article", "after a long story", "outside main",
        "inside a form", "its name in a header"])
def test_the_recipe_is_read_wherever_the_page_holds_it(html):
    assert _TEXT in visible_text(html)


def test_what_is_not_the_pages_content_is_left_out():
    html = (
        "<body><nav>Shop</nav><script>track()</script><style>p{}</style><p>Soup</p>"
        "<select><option>EN</option></select><aside>Offers</aside><footer>Contact</footer></body>"
    )
    assert visible_text(html) == "Soup"


def test_an_ingredient_that_is_a_button_is_kept():
    assert visible_text("<p>200 g <button>red lentils</button></p>") == "200 g\nred lentils"


@pytest.mark.parametrize("tag", ["article", "header", "div", "form", "aside"])
def test_unclosed_tags_do_not_hold_the_import(tag):
    start = time.perf_counter()
    visible_text(f"<{tag}>a " * 20_000)
    assert time.perf_counter() - start < 10  # reading each nested article took minutes at this size
