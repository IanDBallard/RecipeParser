"""The page's own <meta> tags, and what an image URL says about itself."""
from __future__ import annotations

from recipeparser.io.readers.url import PageMeta, looks_like_badge, page_meta_from_html

NYT = """<html><head>
<meta name="description" content="In this quick and spicy weeknight noodle dish, sizzling \
hot oil is poured over red-pepper flakes." data-next-head=""/>
<meta property="og:image" content="https://static01.nyt.com/images/2019/12/18/dining/as-sesame-noodles/merlin_16576961\
7-facebookJumbo.jpg" data-next-head=""/>
<meta property="og:description" content="Should not win over name=description."/>
<meta name="twitter:image" content="https://static01.nyt.com/other.jpg"/>
</head><body>...</body></html>"""


def test_og_image_and_the_description_are_read():
    meta = page_meta_from_html(NYT)
    assert meta == PageMeta(
        image_url="https://static01.nyt.com/images/2019/12/18/dining/as-sesame-noodles/merlin_165769617-facebookJumbo.jpg",
        description="In this quick and spicy weeknight noodle dish, sizzling hot oil is poured over red-pepper flakes.",
    )


def test_twitter_image_and_og_description_are_the_fallbacks():
    html = (
        '<meta name="twitter:image" content="https://x.test/t.jpg">'
        '<meta property="og:description" content="Blurb &amp; more">'
    )
    assert page_meta_from_html(html) == PageMeta(image_url="https://x.test/t.jpg", description="Blurb & more")


def test_single_quotes_and_attribute_order_do_not_matter():
    html = "<META content='https://x.test/p.png' property='og:image'>"
    assert page_meta_from_html(html).image_url == "https://x.test/p.png"


def test_a_relative_or_empty_image_is_no_image():
    assert page_meta_from_html('<meta property="og:image" content="/assets/hero.jpg">').image_url is None
    assert page_meta_from_html('<meta property="og:image" content="">').image_url is None
    assert page_meta_from_html("<html><body>no head</body></html>") == PageMeta(None, None)


def test_an_image_address_that_does_not_parse_or_names_no_host_is_no_image():
    # Fix Roadmap F-110: the "absolute http(s)" check was a prefix test, so "http://[bad/…" (which
    # urlparse refuses) and "https://" (no host) passed as an image address.
    for bad in ("http://[bad/hero.jpg", "https://", "https:///hero.jpg", "http://:80/hero.jpg"):
        html = f'<meta property="og:image" content="{bad}">'
        assert page_meta_from_html(html).image_url is None, bad
    html = '<meta property="og:image" content="HTTPS://X.test/p.jpg">'
    assert page_meta_from_html(html).image_url == "HTTPS://X.test/p.jpg"


def test_the_first_occurrence_of_a_tag_wins():
    html = '<meta property="og:image" content="https://x.test/1.jpg"><meta property="og:image" content="https://x.test/2.jpg">'
    assert page_meta_from_html(html).image_url == "https://x.test/1.jpg"


def test_a_pins_title_and_source_are_found_past_the_first_million_characters():
    html = "<html><body>" + "x" * 1_200_000 + (
        '<meta property="og:title" content="Lemon &amp; Lentil Soup">'
        '<meta name="pinterestapp:source" content="https://example.com/lemon-lentil-soup">'
    )
    meta = page_meta_from_html(html)
    assert (meta.og_title, meta.pin_source) == ("Lemon & Lentil Soup", "https://example.com/lemon-lentil-soup")


def test_a_pins_source_falls_back_to_see_also_and_refuses_what_is_no_web_address():
    see_also = '<meta property="og:see_also" content="https://example.com/see-also">'
    source = '<meta name="pinterestapp:source" content="https://example.com/source">'
    assert page_meta_from_html(see_also).pin_source == "https://example.com/see-also"
    assert page_meta_from_html(see_also + source).pin_source == "https://example.com/source"
    for bad in ("/pin/1", "example.com/soup", "ftp://example.com/soup", "http://[bad/soup", "https://"):
        assert page_meta_from_html(f'<meta name="pinterestapp:source" content="{bad}">').pin_source is None, bad
        assert page_meta_from_html(source.replace("https://example.com/source", bad) + see_also).pin_source is None, bad
    bare = page_meta_from_html("<html><body>no head</body></html>")
    assert (bare.og_title, bare.pin_source) == (None, None)


class TestLooksLikeBadge:
    def test_the_edamam_badge_through_a_next_image_wrapper(self):
        assert looks_like_badge(
            "https://cooking.nytimes.com/_next/image?url=%2Fassets%2Fedamam-logo.png&w=768&q=75", "Image 1"
        )

    def test_logo_in_the_path(self):
        assert looks_like_badge("https://cdn.site.test/img/site-logo.png")

    def test_logo_in_the_alt_only(self):
        assert looks_like_badge("https://cdn.site.test/img/a1b2c3.png", "Site logo")

    def test_svg_is_furniture(self):
        assert looks_like_badge("https://cdn.site.test/icons/share.svg")

    def test_a_photograph_is_not(self):
        assert not looks_like_badge(
            "https://static01.nyt.com/images/2019/12/18/dining/as-sesame-noodles/merlin_165769617-facebookJumbo.jpg",
            "Spicy sesame noodles",
        )
        assert not looks_like_badge("https://cdn.site.test/uploads/2024/dish.jpg", "")

    def test_button_and_avatar_are_photographs_not_furniture(self):
        # button-mushroom-soup.jpg and avatar-cake.jpg are dishes, not site chrome.
        assert not looks_like_badge("https://cdn.site.test/recipes/button-mushroom-soup.jpg")
        assert not looks_like_badge("https://cdn.site.test/recipes/avatar-cake.jpg")

    def test_badge_words_match_whole_tokens_not_substrings(self):
        assert not looks_like_badge("https://cdn.site.test/recipes/iconic-lasagna.jpg")
        assert not looks_like_badge("https://cdn.site.test/uploads/silicone-mold-cookies.jpg")

    def test_the_wrapper_is_parsed_before_the_whole_url_is_unquoted(self):
        # The inner url= value carries its own encoded ?/&/= — decoding the
        # whole URL before urlparse would split it into bogus query params.
        assert not looks_like_badge(
            "https://x.test/_next/image?url=%2Fuploads%2Fdish.jpg%3Fa%3D1%26b%3D2&w=640"
        )

    def test_an_address_that_does_not_parse_is_not_a_photograph(self):
        # Fix Roadmap F-013: urlparse raises ValueError on "http://[bad/…", and this was called outside
        # every guard, so a malformed og:image (it passes page_meta_from_html's scheme check) failed the
        # whole URL ingest instead of being no image.
        assert looks_like_badge("http://[bad/hero.jpg")
        assert looks_like_badge("https://[::1/hero.jpg", "Hero")
