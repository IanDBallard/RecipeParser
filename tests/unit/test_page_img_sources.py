"""page_img_sources: a page's <img> addresses with their alt, in document order (Cayenne picture ways in, 2)."""
from recipeparser.io.readers.url import page_img_sources


def test_page_img_sources_resolves_relative_and_lazy() -> None:
    html = (
        '<img src="/a.jpg" alt="Soup">'
        '<img src="placeholder.gif" data-src="//cdn.x/b.jpg">'
        '<img srcset="c-300.jpg 300w, c-1200.jpg 1200w">'
    )
    assert page_img_sources(html, "https://site.test/r/") == [
        ("https://site.test/a.jpg", "Soup"),
        ("https://cdn.x/b.jpg", ""),
        ("https://site.test/r/c-1200.jpg", ""),
    ]


def test_page_img_sources_honours_base_href() -> None:
    html = (
        '<head><base href="https://media.site.test/img/"></head>'
        '<img src="a.jpg"><img data-lazy-src="b.jpg"><img data-srcset="c-2.jpg 2000w, c-1.jpg 100w">'
    )
    assert [url for url, _ in page_img_sources(html, "https://site.test/r/")] == [
        "https://media.site.test/img/a.jpg",
        "https://media.site.test/img/b.jpg",
        "https://media.site.test/img/c-2.jpg",
    ]


def test_page_img_sources_drops_data_addresses_and_empty_tags() -> None:
    html = '<img src="data:image/gif;base64,R0lGOD"><img><img src="  "><img src="/d.jpg">'
    assert page_img_sources(html, "https://site.test/r/") == [("https://site.test/d.jpg", "")]
