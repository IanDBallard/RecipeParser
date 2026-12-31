"""visible_text: the text of a page as a reader sees it, whatever the page is built from."""
from __future__ import annotations

import pytest

from recipeparser.io.readers.page_text import visible_text

_RECIPE = "<h1>Lentil Soup</h1><p>200 g red lentils</p><p>Simmer the lentils with the onion until soft.</p>"
_TEXT = "Lentil Soup\n200 g red lentils\nSimmer the lentils with the onion until soft."


@pytest.mark.parametrize("html", [
    f"<body>{_RECIPE}</body>",
    f"<body><nav>Shop</nav><main>{_RECIPE}</main><footer>Contact</footer></body>",
    f"<body><p>Advert</p><article>{_RECIPE}</article></body>",
    f"<body><article>Plum Cake</article><article>{_RECIPE}</article></body>",
], ids=["body", "main", "article", "a teaser before the article"])
def test_the_recipe_is_read_wherever_the_page_holds_it(html):
    assert visible_text(html) == _TEXT


def test_a_page_whose_articles_are_only_teasers_is_read_whole():
    html = f"<body><div>{_RECIPE}</div><article>Plum Cake</article><article>Pea Soup</article></body>"
    assert visible_text(html) == f"{_TEXT}\nPlum Cake\nPea Soup"


def test_what_no_reader_sees_is_left_out():
    assert visible_text("<body><script>track()</script><style>p{}</style><p>Soup</p></body>") == "Soup"
