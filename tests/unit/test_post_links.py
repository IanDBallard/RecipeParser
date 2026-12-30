"""core/post_links.py: the author's links in a post, and which one is the recipe's (rules 1 to 4)."""
from __future__ import annotations

import time

import pytest

from recipeparser.core.post_links import (
    PostLink,
    author_text,
    choose,
    pin_text,
    platform_of,
    post_links,
    settled,
)

# The invented layouts of docs/superpowers/specs/2026-12-29-social-post-links-layouts.md.
INSTAGRAM = """Title: A Cook on Instagram: "Lemon lentil soup 🍋

Full recipe: https://example.com/lemon-lentil-soup"

URL Source: https://www.instagram.com/p/EXAMPLE/

Markdown Content:
[a_stranger](https://www.instagram.com/a_stranger/) Mine is better: https://example.org/other-soup
"""
FACEBOOK = """Title: Lemon lentil soup https://example.com/lemon-lentil-soup
So good.

URL Source: https://www.facebook.com/EXAMPLE

Markdown Content:
Mine is better: https://example.org/other-soup
"""
_REDIRECT = (
    "[https://example.com/lemon-len...](https://www.youtube.com/redirect?event=video_description"
    "&q=https%3A%2F%2Fexample.com%2Flemon-lentil-soup)"
)
YOUTUBE = f"""## Lemon Lentil Soup

120 Likes 4,500 Views Dec 1 2026

A bowl for cold days. Recipe: {_REDIRECT} ...more
"""
# As on the saved pages: comments stand before the description, suggested videos after it.
_COMMENTS = """## Comments
Mine is better: https://example.org/other-soup
3 Likes 9 Views Jan 1 2026
https://example.org/spam ...more

"""


def _addresses(text: str) -> list[str]:
    return [link.address for link in post_links(text)]


@pytest.mark.parametrize("url,platform", [
    ("https://www.instagram.com/p/x/", "instagram"), ("https://www.facebook.com/x", "facebook"),
    ("https://m.youtube.com/watch?v=x", "youtube"), ("https://www.tiktok.com/@a/video/1", "tiktok"),
    ("https://youtu.be/abc", "youtube"), ("https://pin.it/abc", "pinterest"),
    ("https://www.pinterest.co.uk/pin/1/", "pinterest"), ("https://de.pinterest.com/pin/1/", "pinterest"),
    ("https://www.pinterest.com.au/pin/1/", "pinterest"), ("https://pinterest.de/pin/1/", "pinterest"),
    ("https://fb.watch/x/", "facebook"), ("https://vm.tiktok.com/x/", "tiktok"),
    ("https://example.com/instagram.com", None), ("https://notpinterest.com/pin/1", None),
    ("https://pinterest.com.example.com/pin/1", None), ("https://x.com/a/status/1", None),
    ("https://[bad/x", None), ("", None),
])
def test_platform_of(url, platform):
    assert platform_of(url) == platform


# --- Rule 2: the author's own text ---


def test_a_strangers_link_in_a_comment_is_not_the_authors():
    author = author_text("instagram", INSTAGRAM)
    assert author.title == "Lemon lentil soup 🍋"
    assert post_links(author.text) == [
        PostLink("https://example.com/lemon-lentil-soup", "Lemon lentil soup 🍋 Full recipe:")]


def test_a_facebook_captions_first_line_without_its_address_is_the_title():
    author = author_text("facebook", FACEBOOK)
    assert author.title == "Lemon lentil soup"
    assert _addresses(author.text) == ["https://example.com/lemon-lentil-soup"]


def test_an_instagram_caption_keeps_its_own_quotation_marks():
    raw = 'Title: A on Instagram: ""Best" soup, she wrote on Instagram: "yes""\n\nURL Source: x'
    author = author_text("instagram", raw)
    assert author.text == '"Best" soup, she wrote on Instagram: "yes"'


@pytest.mark.parametrize("before", ["", _COMMENTS])
def test_youtubes_redirect_is_unwrapped_and_its_cut_label_is_no_link(before):
    author = author_text("youtube", before + YOUTUBE + "\nSuggested https://example.org/z ...more")
    assert author.title == "Lemon Lentil Soup"
    [link] = post_links(author.text)
    assert link.address == "https://example.com/lemon-lentil-soup"
    assert link.before.endswith("Recipe:")


@pytest.mark.parametrize("counts", ["120 Likes 4,500 Views Dec 1 2026", "1.2K Likes 3M Views Dec 1 2026"])
def test_the_description_is_found_under_either_kind_of_count(counts):
    author = author_text("youtube", f"## Soup\n\n{counts}\n\nA bowl. ...more")
    assert author == ("Soup", "A bowl.")


def test_a_description_without_more_ends_at_the_repeated_title():
    page = "## Soup (easy)\n\n1 Like 2 Views Dec 1 2026\n\nA bowl.\n\n# Soup (easy)\n\nhttps://example.org/z ...more"
    assert author_text("youtube", page) == ("Soup (easy)", "A bowl.")


def test_tiktoks_by_line_is_not_the_title():
    assert author_text("tiktok", "By A Cook\n\nLentil soup\nSo good.") == ("Lentil soup", "Lentil soup\nSo good.")
    assert author_text("tiktok", "By the sea stew\nSo good.") == ("By the sea stew", "By the sea stew\nSo good.")


@pytest.mark.parametrize("platform", ["instagram", "facebook", "youtube"])
@pytest.mark.parametrize("raw", [
    "", "Lentil soup\nhttps://example.com/soup", " " + INSTAGRAM, "Title: Soup https://example.com/soup",
    "## Soup\n\nhttps://example.com/soup ...more", "1 Likes 2 Views Dec 1 2026\n\nhttps://example.com/soup ...more",
    # No end: what follows the description may be anyone's.
    "## Soup\n\n1 Likes 2 Views Dec 1 2026\n\nhttps://example.com/soup",
])
def test_a_page_without_its_layout_has_no_author_text(platform, raw):
    assert author_text(platform, raw) is None


def test_a_pins_place_is_not_in_the_text_of_its_page():
    assert author_text("pinterest", INSTAGRAM) is None


def test_a_pins_title_and_source():
    pin = pin_text("Lemon Soup | Dinner ideas", "https://example.com/soup_(easy)")
    assert pin.title == "Lemon Soup | Dinner ideas"
    assert _addresses(pin.text) == ["https://example.com/soup_%28easy%29"]
    assert pin_text("Lemon Soup", None) == ("Lemon Soup", "Lemon Soup")
    assert pin_text(None, "https://example.com/soup") == ("", "https://example.com/soup")
    assert pin_text(None, None) is None


# --- Rule 3: the links, and those left out ---


@pytest.mark.parametrize("text,addresses", [
    ("https://a.com/soup/https://b.com/x", ["https://a.com/soup/", "https://b.com/x"]),
    ("https://a.com/go?u=https://b.com/x", ["https://a.com/go?u=https://b.com/x"]),
    ("https://a.com/lemon-len...", []), ("https://[bad/x and https://a.com/soup.", ["https://a.com/soup"]),
    ("https://a.com/lemon-len…", []),
    ("www.a.com/soup", []), ("https://a.com/x_y_z", ["https://a.com/x_y_z"]),
    ("**https://a.com/soup**, (https://b.com/x)!", ["https://a.com/soup", "https://b.com/x"]),
    ("https://a.com/soup?utm_source=ig https://a.com/soup", ["https://a.com/soup?utm_source=ig"]),
    ("https://a.com/", []), ("https://a.com", []), ("https://a.com/?utm_source=ig#top", []),
    ("https://a.com/?p=812", ["https://a.com/?p=812"]),
    ("https://a.com/shop/pan", []), ("https://a.com/Store/pan", []), ("https://a.com/shop", []),
    ("https://a.com/shopping-list-soup", ["https://a.com/shopping-list-soup"]),
    ("https://linktr.ee/x", []),
    ("https://www.amazon.co.uk/dp/1", []), ("https://amazon.com/dp/1", []), ("https://www.ebay.de/itm/1", []),
    ("https://amazon.example.com/x", ["https://amazon.example.com/x"]),
    ("https://amzn.to/x", []), ("https://vimeo.com/1", []),
    ("https://pin.it/x", []), ("https://threads.net/@x", []), ("https://bit.ly/x", ["https://bit.ly/x"]),
    ("https://t.co/x", ["https://t.co/x"]), ("https://www.pinterest.fr/pin/1", []),
    ("https://www.instagram.com/x", []), ("https://INSTAGRAM.com./x", []),
    ("https://www.youtube.com/redirect?event=x", []), ("https://a.com:port/soup", ["https://a.com:port/soup"]),
    ("https://https://a.com/x", ["https://a.com/x"]), ("https://" + "a" * 3000 + ".com/x", []),
    # An image is no link, though a picture may stand in one.
    ("![Image 3](https://img.com/x.png)", []), ("[![alt](https://img.com/x.png)](https://a.com/soup)", ["https://a.com/soup"]),
    ("[mail](mailto:a@a.com) [Soup](https://a.com/soup)", ["https://a.com/soup"]),
    # An open bracket far before a link does not swallow what stands between.
    ("[ https://a.com/soup and [more](https://b.com/x)", ["https://a.com/soup", "https://b.com/x"]),
])
def test_post_links(text, addresses):
    assert _addresses(text) == addresses


def test_no_more_than_ten_links_and_eight_words_before_each():
    text = "https://a.com/ " + " ".join(
        f"w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 -> https://a.com/{n}" for n in range(12)
    )
    found = post_links(text)
    assert [link.address for link in found] == [f"https://a.com/{n}" for n in range(10)]
    assert {link.before for link in found} == {"w3 w4 w5 w6 w7 w8 w9 w10 ->"}


def test_the_words_before_a_link_never_reach_past_the_link_before_it():
    text = "Recipe: https://instagram.com/x Pan https://a.com/pan... Tin https://a.com/tin/https://b.com/x"
    assert post_links(text) == [PostLink("https://a.com/tin/", "Tin"), PostLink("https://b.com/x", "")]


def test_a_markdown_label_counts_as_words_before_its_link():
    links = post_links("My soup [Full recipe](https://a.com/r/1) and [Lentil soup](https://a.com/lentil-soup)")
    assert links == [
        PostLink("https://a.com/r/1", "My soup Full recipe"), PostLink("https://a.com/lentil-soup", "and Lentil soup")]
    assert choose(links, "Lentil soup") == links[0]


@pytest.mark.parametrize("label", [
    "https://a.com/r/1", "https://a.com/lemon-len...", "https://a.com/lem…", "a.com/lemon-len...", "www.a.com", "a.com",
])
def test_a_label_that_is_itself_an_address_adds_no_words(label):
    assert post_links(f"Recipe: [{label}](https://a.com/r/1)") == [PostLink("https://a.com/r/1", "Recipe:")]


# --- Rule 4: where the links ended, and which is chosen ---


def test_a_link_that_ends_on_a_social_site_is_dropped_and_two_ends_alike_count_once():
    links = [PostLink(f"https://bit.ly/{n}", f"w{n}") for n in range(4)]
    ends = ["https://a.com/soup?utm_source=x", "https://www.instagram.com/a", "https://a.com/soup", "https://b.com/"]
    assert settled(links, ends) == [PostLink("https://a.com/soup?utm_source=x", "w0")]


def test_a_shorteners_own_page_was_never_reached():
    assert settled([PostLink("https://bit.ly/x", "Recipe:")], ["https://bit.ly/warning"]) == [
        PostLink("https://bit.ly/x", "Recipe:", reached=False)]


def test_a_link_that_never_got_there_keeps_the_authors_address():
    links = [PostLink("https://a.com/soup", "Recipe:"), PostLink("https://b.com/x", "Pan")]
    assert settled(links, [None, "https://b.com/y"]) == [
        PostLink("https://a.com/soup", "Recipe:", reached=False), PostLink("https://b.com/y", "Pan")]


def test_an_address_that_answered_for_one_link_is_reached():
    links = [PostLink("https://a.com/soup", "Recipe:"), PostLink("https://bit.ly/x", "Again")]
    assert settled(links, [None, "https://a.com/soup"]) == [PostLink("https://a.com/soup", "Recipe:")]


_CHICKEN, _NAAN = "https://a.com/chicken-curry/", "https://a.com/garlic-naan/"


# Rule 4's table in docs/superpowers/specs/2026-12-29-social-post-links-pairs.md. Three rows come out
# otherwise than its "Right link", as that file says: two ties, and a lone knife link that rule 6 refuses later.
@pytest.mark.parametrize("title,text,address", [
    ("Chicken Curry", f"Recipe: {_CHICKEN} Naan: {_NAAN}", _CHICKEN),
    ("Chicken Curry", f"Pan I use: https://pans.com/deep-pan Recipe: {_CHICKEN}", _CHICKEN),
    ("Chicken Curry", "My curry spice mix: https://a.com/curry-powder/ Full recipe: https://a.com/r/112",
     "https://a.com/r/112"),
    ("The Best Weeknight Dinner", "Recipe: https://a.com/beef-stroganoff/ Newsletter: https://a.com/newsletter/",
     "https://a.com/beef-stroganoff/"),
    ("Easy Pasta Recipe", "Recipe: https://a.com/r/9 More easy recipe ideas: https://a.com/recipes/",
     "https://a.com/r/9"),
    ("Lentil Soup in Bread Bowls", "Soup: https://a.com/lentil-soup/ Bread bowls: https://a.com/bread-bowls/", None),
    ("Creamy Chicken Pasta", "Creamy chicken pasta: https://bit.ly/a1 Creamy chicken soup: https://bit.ly/a2",
     "https://bit.ly/a1"),
    ("Banana Muffins",
     "Full recipe: https://a.com/banana-muffin/ Try also https://a.com/banana-muffins-chocolate/",
     "https://a.com/banana-muffin/"),
    ("Banana Muffins", "Tin: https://kit.co/tin Recipe https://a.com/banana-muffin/",
     "https://a.com/banana-muffin/"),
    ("How to make sourdough",
     "Starter https://a.com/sourdough-starter Loaf recipe https://a.com/sourdough-loaf",
     "https://a.com/sourdough-loaf"),
    ("Chicken Tacos",
     "https://a.com/chicken-tacos/ and the print version https://a.com/chicken-tacos/print/", None),
    ("My family begs for this!", "RECIPE https://a.com/tater-tot-casserole/ Join my club https://club.com/join",
     "https://a.com/tater-tot-casserole/"),
    ("Pollo al curry", "Receta: https://a.com/chicken-curry Libro: https://libro.com/x",
     "https://a.com/chicken-curry"),
    ("Shrimp Curry", "Knife set: https://a.com/knife", "https://a.com/knife"),
])
def test_which_link(title, text, address):
    chosen = choose(post_links(text), title)
    assert (chosen and chosen.address) == address


_OTHER = PostLink("https://a.com/lentil-soup", "Lentil soup")


@pytest.mark.parametrize("before", ["Full recipe", "RECIPE 👇", "Receta:", "Loaf recipe ->", "𝗥𝗲𝗰𝗶𝗽𝗲", "la recette"])
def test_the_one_labelled_link_wins(before):
    labelled = PostLink("https://a.com/r/1", before)
    assert choose([_OTHER, labelled], "Lentil soup") == labelled


@pytest.mark.parametrize("before", [
    "More easy recipe", "another recipes", "Recipe book here", "Other recipe", "Also a recipe", "Related recipe", "",
])
def test_what_is_no_label(before):
    assert choose([_OTHER, PostLink("https://a.com/r/1", before)], "Lentil soup") == _OTHER


def test_two_labelled_links_are_judged_with_all_the_others():
    links = [PostLink("https://a.com/r/1", "Recipe"), PostLink("https://a.com/r/2", "Recipe"), _OTHER]
    assert choose(links, "Lentil soup") == _OTHER


def test_the_hosts_and_the_decoded_paths_words_count():
    host, path = PostLink("https://soup.com/1", ""), PostLink("https://a.com/cr%C3%A8me-br%C3%BBl%C3%A9e", "")
    assert choose([host, path], "Soups") == host
    assert choose([host, path], "Creme brulee") == path


def test_no_link_or_no_shared_word_means_none():
    assert choose([], "Soup") is None
    assert choose([_OTHER, PostLink("https://a.com/r/1", "")], "Tacos") is None


# --- Text written by strangers ---

_N = 1_000_000


@pytest.mark.parametrize("text", [
    "https://" * (_N // 8), "https://a.com/x " * (_N // 16), "https://instagram.com/x " * (_N // 24),
    "[" * _N, "[a](" * (_N // 4), "[a](https://a.com/x)" * (_N // 20), "[" + "a." * (_N // 2) + "!](https://a.com/x)",
    "a." * (_N // 2) + " https://a.com/x https://a.com/y", "https://a.com/x" + "." * _N + "x",
    "https://é" + "é" * _N, " " * _N + "https://a.com/x", "1" * _N, "1 Likes " * (_N // 8), "#" * _N,
    "\n## a" * (_N // 5), "By " * (_N // 3),
], ids=lambda text: repr(text[:12]))
def test_a_megabyte_is_read_quickly(text):
    pages = [f"Title: {text}\nURL Source:", f"## {text}\n1 Likes 2 Views Dec 1 2026\n{text} ...more"]
    for platform in ("instagram", "facebook", "youtube", "tiktok"):
        for page in (text, *pages):
            began = time.perf_counter()
            author = author_text(platform, page)
            if author is not None:
                choose(post_links(author.text), author.title)
            assert time.perf_counter() - began < 10  # about a second, and it grows with the length


def test_no_address_raises():
    for address in ("https://[bad/x", "https://a]b/x", "https://a\u2100b.com/x", "https://a.com:99999/x", "https://%zz/%"):
        links = [PostLink(address, ""), _OTHER]
        platform_of(address)
        post_links(f"[x]({address}) https://www.youtube.com/redirect?q={address}")
        choose(settled(links, [address, None]), "Lentil soup")
