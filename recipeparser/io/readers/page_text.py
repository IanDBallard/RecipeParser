"""recipeparser/io/readers/page_text.py — a page's visible text, as a reader sees it."""
from __future__ import annotations

from bs4 import BeautifulSoup

# No ``header``, which can hold the recipe's own name, and no ``form``, which can hold the whole page.
_NON_CONTENT_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe", "nav", "footer", "aside",
    "button", "select", "textarea",
)


def visible_text(html: str) -> str:
    """The text of the whole page, without its menus and controls.

    Not that of its ``<article>`` or ``<main>`` alone: a page also marks its teasers for other recipes as
    articles, and can set the recipe beside the article or outside the main part.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_NON_CONTENT_TAGS):
        tag.decompose()
    return str((soup.body or soup).get_text("\n", strip=True))
