"""recipeparser/io/readers/page_text.py — a page's visible text, as a reader sees it."""
from __future__ import annotations

from bs4 import BeautifulSoup

_NON_CONTENT_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe", "nav", "header", "footer", "aside", "form",
)


def visible_text(html: str) -> str:
    """The text of the page's article, else of its whole content.

    An article is the page's own only when it holds at least half of the content's text: pages also mark their
    teasers for other recipes as articles, and those must not stand in for the recipe.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_NON_CONTENT_TAGS):
        tag.decompose()
    whole = str((soup.find("main") or soup.body or soup).get_text("\n", strip=True))
    articles = [str(article.get_text("\n", strip=True)) for article in soup("article")]
    longest = max(articles, key=len, default="")
    return longest if 2 * len(longest) >= len(whole) else whole
