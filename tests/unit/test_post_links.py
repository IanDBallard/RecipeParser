"""core/post_links.py: the author's links in a post, and which one is the recipe's (rules 1 to 4)."""
from __future__ import annotations

import time

import pytest

from recipeparser.core.post_links import (
    _LEFT_OUT,
    _RECIPE_WORDS,
    _SHORTENERS,
    PostLink,
    PostLinks,
    author_text,
    choose,
    is_members_only,
    pin_text,
    platform_of,
    post_links,
    settled,
)
from recipeparser.core.post_recipe import is_same_dish
from tests.social_pages import facebook_page, instagram_page, youtube_page, youtube_tag

SOUP = "https://example.com/lemon-lentil-soup"
INSTAGRAM = instagram_page(f"Lemon lentil soup 🍋\n\nFull recipe: {SOUP}")
FACEBOOK = facebook_page(f"Lemon lentil soup, so good. Print recipe: {SOUP}")
_REDIRECT = (
    "[https://example.com/lemon-len...](https://www.youtube.com/redirect?event=video_description&redir_token=EXAMPLE"
    "&q=https%3A%2F%2Fexample.com%2Flemon-lentil-soup&v=EXAMPLE)"
)
_COUNTS = "1 Likes\n\n2 Views\n\nDec 1 2026\n\n"
YOUTUBE = youtube_page("Lemon Lentil Soup", f"A bowl for cold days. Recipe: {_REDIRECT}")


def _addresses(text: str) -> list[str]:
    return [link.address for link in post_links(text).links]


def _choose(links: list[PostLink], title: str) -> PostLink | None:
    return choose(PostLinks(links), title)


def _settled(links: list[PostLink], ends: list[str | None]) -> list[PostLink]:
    return settled(PostLinks(links), ends).links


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
    assert post_links(author.text) == PostLinks([PostLink(SOUP, "Lemon lentil soup 🍋 Full recipe:")])


def test_a_facebook_captions_first_line_without_its_address_is_the_title():
    author = author_text("facebook", FACEBOOK)
    assert author.title == "Lemon lentil soup, so good. Print recipe: | A Cook"
    assert _addresses(author.text) == [SOUP]


def test_an_instagram_caption_keeps_its_own_quotation_marks():
    raw = 'Title: A on Instagram: ""Best" soup, she wrote on Instagram: "yes""\n\nURL Source: x'
    author = author_text("instagram", raw)
    assert author.text == '"Best" soup, she wrote on Instagram: "yes"'


def test_youtubes_redirect_is_unwrapped_and_its_cut_label_is_no_link():
    author = author_text("youtube", YOUTUBE)
    assert author.title == "Lemon Lentil Soup"
    [link] = post_links(author.text).links
    assert link.address == SOUP
    assert link.before.endswith("Recipe:")


@pytest.mark.parametrize("counts", [
    "120 Likes\n\n4,500 Views\n\nDec 1 2026", "1.2K Likes\n\n3M Views\n\n2026 Dec 1", "1 Like\n\n1 View\n\n1 Dec 2026",
])
def test_the_description_is_found_under_either_kind_of_count(counts):
    assert author_text("youtube", youtube_page("Soup", "A bowl.", counts=counts)) == ("Soup", "A bowl.…...")


def test_a_comment_that_imitates_the_counts_is_not_the_description():
    comment = "## Mine\n\n3 Likes\n\n9 Views\n\nJan 1 2026\n\nhttps://example.org/spam ...more\n\n"
    assert author_text("youtube", comment + YOUTUBE) == author_text("youtube", YOUTUBE)


@pytest.mark.parametrize("title,below,plain", [
    ("Soup (easy)", "Soup (easy)", "Soup (easy)"),
    (f"Soup {youtube_tag('easy')}", "Soup #easy", "Soup #easy"),
    (f"Soup {youtube_tag('easy')}", f"Soup {youtube_tag('easy')}", "Soup #easy"),
])
def test_a_description_without_more_ends_at_the_repeated_title(title, below, plain):
    page = youtube_page(title, "A bowl.", end="\n\n", heading_below=below)
    assert author_text("youtube", page) == (plain, "A bowl.")


def test_an_address_cut_by_more_is_no_link():
    page = youtube_page("Soup", "Recipe: https://example.com/lemon-len", end="...more \n\n")
    assert _addresses(author_text("youtube", page).text) == []


def test_a_title_keeps_its_hashtags_and_not_their_addresses():
    author = author_text("youtube", youtube_page(f"My dinner {youtube_tag('food')}{youtube_tag('soup')}", "A bowl."))
    assert author.title == "My dinner #food #soup"


@pytest.mark.parametrize("title,description,address", [
    ("My dinner", "https://stew.example/beef-stew and https://www.knives.com/chef", None),
    ("Lentil soup", "https://soup.example/lentil and https://www.pans.com/deep-soup-pan", "https://soup.example/lentil"),
])
def test_a_title_hashtags_address_scores_for_no_link(title, description, address):
    author = author_text("youtube", youtube_page(f"{title} {youtube_tag('food')}", description + " enjoy"))
    chosen = choose(post_links(author.text), author.title)
    assert (chosen and chosen.address) == address


def test_tiktoks_by_line_is_not_the_title():
    assert author_text("tiktok", "By A Cook\n\nLentil soup\nSo good.") == ("Lentil soup", "Lentil soup\nSo good.")
    assert author_text("tiktok", "By the sea stew\nSo good.") == ("By the sea stew", "By the sea stew\nSo good.")


@pytest.mark.parametrize("platform", ["instagram", "facebook", "youtube"])
@pytest.mark.parametrize("raw", [
    "", "Lentil soup\nhttps://example.com/soup", " " + INSTAGRAM, "Title: Soup https://example.com/soup",
    "## Soup\n\nhttps://example.com/soup ...more", f"{_COUNTS}https://example.com/soup ...more",
    # No end: what follows the description may be anyone's.
    f"## Soup\n\n{_COUNTS}https://example.com/soup",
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
    # Balanced round brackets belong to the address, in a Markdown target too; any other bracket ends it.
    ("https://a.com/soup_(easy)", ["https://a.com/soup_(easy)"]), ("https://a.com/(a)-(b)/x.", ["https://a.com/(a)-(b)/x"]),
    ("Soup (https://a.com/soup_(easy))", ["https://a.com/soup_(easy)"]), ("(https://a.com/soup)", ["https://a.com/soup"]),
    ("https://a.com/soup_(so easy)", ["https://a.com/soup_"]), ("https://a.com/soup_[easy]", ["https://a.com/soup_"]),
    ("[Soup](https://a.com/soup_(easy)) (b)", ["https://a.com/soup_(easy)"]),
    ('[Soup](https://a.com/soup_(easy) "My soup")', ["https://a.com/soup_(easy)"]),
    ("https://a.com/x(https://b.com/y)", ["https://a.com/x", "https://b.com/y"]),
    ("https://a.com/x_(https://b.com/y_(z))", ["https://a.com/x_", "https://b.com/y_(z)"]),
    ("https://a.com/lemon...(more)", []),
    # Where YouTube's redirect leads is read as an address in the text is: nothing past it, and nothing else.
    ("https://www.youtube.com/redirect?q=https%3A%2F%2Fa.com%2Fsoup%0A%0ASupport%3A%20log%20in", ["https://a.com/soup"]),
    ("https://www.youtube.com/redirect?q=https%3A%2F%2Fa.com%2Fsoup%20now", ["https://a.com/soup"]),
    ("https://www.youtube.com/redirect?q=ftp%3A%2F%2Fa.com%2Fsoup", []),
    ("https://www.youtube.com/redirect?q=see%20https%3A%2F%2Fa.com%2Fsoup", []),
    # An open bracket far before a link does not swallow what stands between.
    ("[ https://a.com/soup and [more](https://b.com/x)", ["https://a.com/soup", "https://b.com/x"]),
])
def test_post_links(text, addresses):
    assert _addresses(text) == addresses


def test_no_more_than_ten_links_and_eight_words_before_each():
    text = "https://a.com/ " + " ".join(
        f"w1 w2 w3 w4 w5 w6 w7 w8 w9 w10 -> https://a.com/{n}" for n in range(12)
    )
    found = post_links(text).links
    assert [link.address for link in found] == [f"https://a.com/{n}" for n in range(10)]
    assert {link.before for link in found} == {"w3 w4 w5 w6 w7 w8 w9 w10 ->"}


def test_the_words_before_a_link_never_reach_past_the_link_before_it():
    text = "Recipe: https://instagram.com/x Pan https://a.com/pan... Tin https://a.com/tin/https://b.com/x"
    assert post_links(text).links == [PostLink("https://a.com/tin/", "Tin"), PostLink("https://b.com/x", "")]


def test_a_markdown_label_counts_as_words_before_its_link():
    links = post_links("My soup [Full recipe](https://a.com/r/1) and [Lentil soup](https://a.com/lentil-soup)").links
    assert links == [
        PostLink("https://a.com/r/1", "My soup Full recipe"), PostLink("https://a.com/lentil-soup", "and Lentil soup")]
    assert _choose(links, "Lentil soup") == links[0]


@pytest.mark.parametrize("label", [
    "https://a.com/r/1", "https://a.com/lemon-len...", "https://a.com/lem…", "a.com/lemon-len...", "www.a.com", "a.com",
])
def test_a_label_that_is_itself_an_address_adds_no_words(label):
    assert post_links(f"Recipe: [{label}](https://a.com/r/1)").links == [PostLink("https://a.com/r/1", "Recipe:")]


def test_the_words_that_label_an_address_as_the_recipe_win_over_its_first_ones():
    many = " ".join(f"https://a.com/{n}" for n in range(12))
    text = f"Lentil soup https://a.com/r Pan https://a.com/pan {many} Full recipe: https://a.com/r?utm_source=x"
    links = post_links(text).links
    assert links[:2] == [PostLink("https://a.com/r", "Full recipe:"), PostLink("https://a.com/pan", "Pan")]


def test_every_listed_site_is_left_out_and_every_shortener_is_followed():
    for host in _LEFT_OUT:
        assert _addresses(f"https://{host}/x/1 https://www.{host}/x/1") == [], host
    for host in _SHORTENERS:
        assert _addresses(f"https://{host}/x") == [f"https://{host}/x"], host
        assert _settled([PostLink(f"https://{host}/x", "")], [f"https://{host}/x"])[0].reached is False, host


# --- Rule 4: where the links ended, and which is chosen ---


def test_a_link_that_ends_on_a_social_site_is_dropped_and_two_ends_alike_count_once():
    links = [PostLink(f"https://bit.ly/{n}", f"w{n}") for n in range(4)]
    ends = ["https://a.com/soup?utm_source=x", "https://www.instagram.com/a", "https://a.com/soup", "https://b.com/"]
    assert _settled(links, ends) == [PostLink("https://a.com/soup?utm_source=x", "w0")]


def test_a_shorteners_own_page_was_never_reached():
    assert _settled([PostLink("https://bit.ly/x", "Recipe:")], ["https://bit.ly/warning"]) == [
        PostLink("https://bit.ly/x", "Recipe:", reached=False)]


def test_a_link_that_never_got_there_keeps_the_authors_address():
    links = [PostLink("https://a.com/soup", "Recipe:"), PostLink("https://b.com/x", "Pan")]
    assert _settled(links, [None, "https://b.com/y"]) == [
        PostLink("https://a.com/soup", "Recipe:", reached=False), PostLink("https://b.com/y", "Pan")]


def test_an_address_that_answered_for_one_link_is_reached():
    links = [PostLink("https://a.com/soup", "Recipe:"), PostLink("https://bit.ly/x", "Again")]
    assert _settled(links, [None, "https://a.com/soup"]) == [PostLink("https://a.com/soup", "Recipe:")]


def test_two_links_that_end_at_one_address_keep_the_words_that_label_it():
    links = [PostLink("https://bit.ly/1", "Soup"), PostLink("https://bit.ly/2", "Recipe:")]
    assert _settled(links, ["https://a.com/r", "https://a.com/r"]) == [PostLink("https://a.com/r", "Recipe:")]
    assert _settled(links, ["https://a.com/r", None])[1] == PostLink("https://bit.ly/2", "Recipe:", reached=False)


_SIGN_IN = "https://www.patreon.com/login-sync-domains"


@pytest.mark.parametrize("end,left", [
    (f"{_SIGN_IN}?ru=https%3A%2F%2Fcook.example.com%2Fposts%2Fsoup%3Fsynced%3D1",
     ["https://cook.example.com/posts/soup?synced=1"]),
    (f"{_SIGN_IN}?ru=https%3A%2F%2Fwww.patreon.com%2Fposts%2Fsoup", []),  # rule 3 still holds
    (f"{_SIGN_IN}?ru=javascript%3Aalert(1)", []),
    (f"{_SIGN_IN}?ru=https%3A%2F%2Fcook.example.com%2F%3Fsynced%3D1", []),  # a creator's home page is no recipe
    (_SIGN_IN, []),
    ("https://example.com/login-sync-domains?ru=https%3A%2F%2Fa.com%2Fsoup",
     ["https://example.com/login-sync-domains?ru=https%3A%2F%2Fa.com%2Fsoup"]),
])
def test_patreons_sign_in_hop_is_passed(end, left):
    assert [link.address for link in _settled([PostLink("https://bit.ly/soup", "")], [end])] == left


@pytest.mark.parametrize("raw,members", [
    ("[Log in](https://www.patreon.com/login)\nTo access this whole post, join Patreon today.", True),
    ("Log in\nSoup\nTo access this whole post, join Patreon today.", True),  # a read without the links
    ("[Join my club](https://www.patreon.com/cook)\nLocked\nJoin to unlock more recipes by email", False),
    ("[Log in](https://www.patreon.com/login)\nJoin for free\nSoup\n1 onion", False),
])
def test_is_members_only(raw, members):
    assert is_members_only(raw) is members


def test_an_end_too_long_to_be_a_source_was_never_reached():
    assert _settled([PostLink("https://a.com/r", "Recipe:")], ["https://a.com/" + "x" * 2000]) == [
        PostLink("https://a.com/r", "Recipe:", reached=False)]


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
    assert _choose([_OTHER, labelled], "Lentil soup") == labelled


@pytest.mark.parametrize("before", [
    "More easy recipe", "another recipes", "Recipe book here", "Other recipe", "Also a recipe", "Related recipe", "",
])
def test_what_is_no_label(before):
    assert _choose([_OTHER, PostLink("https://a.com/r/1", before)], "Lentil soup") == _OTHER


def test_two_labelled_links_are_judged_with_all_the_others():
    links = [PostLink("https://a.com/r/1", "Recipe"), PostLink("https://a.com/r/2", "Recipe"), _OTHER]
    assert _choose(links, "Lentil soup") == _OTHER


@pytest.mark.parametrize("lost", [
    "https://linktr.ee/cook", "https://a.com/", "https://a.com/chicken-cu...", "https://a.com/" + "x" * 2000,
    "https://www.youtube.com/redirect?q=ftp%3A%2F%2Fa.com%2Fx",
])
def test_when_the_link_labelled_as_the_recipe_is_dropped_none_is_chosen(lost):
    found = post_links(f"Chicken curry\nFull recipe: {lost}\nGarlic naan: {_NAAN}")
    assert [link.address for link in found.links] == [_NAAN]
    assert choose(settled(found, [_NAAN]), "Chicken curry") is None
    # A link that no label calls the recipe leaves the others as they are.
    other = post_links(f"Chicken curry\nMy shop: {lost}\nGarlic naan: {_NAAN}")
    assert choose(settled(other, [_NAAN]), "Chicken curry") == other.links[0]
    # And another labelled link is still the one.
    again = post_links(f"Recipe: {lost} Garlic naan: {_NAAN} Recipe: {_CHICKEN}")
    assert choose(settled(again, [_NAAN, _CHICKEN]), "Chicken curry").address == _CHICKEN


def test_a_labelled_link_that_ends_where_rule_3_leaves_out_is_dropped_too():
    found = post_links(f"Full recipe: {_CHICKEN} Garlic naan: {_NAAN}")
    assert choose(settled(found, ["https://a.com/", _NAAN]), "Chicken curry") is None


@pytest.mark.parametrize("lost", ["https://linktr.ee/cook", "https://a.com/chicken-cu...", "https://a.com/chicken"])
def test_a_labelled_link_past_the_tenth_is_not_forgotten(lost):
    links = " ".join(f"https://a.com/{n}" for n in range(9))
    found = post_links(f"Chicken naan: {_NAAN} {links} Recipe: {lost}")
    assert len(found.links) == 10
    assert choose(found, "Chicken") is None


@pytest.mark.parametrize("dropped", [
    youtube_tag("recipe"), youtube_tag("Receta"), "#recipe https://www.tiktok.com/@cook", "#recipe 👇 https://linktr.ee/cook",
    "＃recipe https://a.com/", "#lemon_recipe https://a.com/chicken-cu...",
])
def test_a_hashtag_before_a_dropped_link_is_no_lost_label(dropped):
    found = post_links(f"Chicken curry {_CHICKEN} {dropped}")
    assert choose(found, "Chicken curry") == PostLink(_CHICKEN, "Chicken curry")


def test_a_hashtag_before_a_link_that_is_dropped_later_is_no_lost_label():
    found = post_links(f"Chicken curry {_CHICKEN} #recipe {_NAAN}")
    assert choose(found, "Chicken curry").address == _NAAN
    assert choose(settled(found, [_CHICKEN, "https://a.com/"]), "Chicken curry").address == _CHICKEN
    links = " ".join(f"https://a.com/{n}" for n in range(9))
    assert choose(post_links(f"{_CHICKEN} {links} #recipe {_NAAN}"), "Chicken curry").address == _CHICKEN


def test_a_hashtag_does_not_take_the_place_of_a_real_label():
    found = post_links(f"Full recipe: {_CHICKEN} Garlic naan: {_NAAN} #recipe {_CHICKEN}")
    assert choose(settled(found, ["https://a.com/", _NAAN]), "Chicken curry") is None


@pytest.mark.parametrize("word", sorted(_RECIPE_WORDS))
def test_recipe_in_each_of_the_seven_languages_is_a_label(word):
    assert len(_RECIPE_WORDS) == 7
    labelled = PostLink("https://a.com/r/1", f"{word.title()}:")
    assert _choose([_OTHER, labelled], "Lentil soup") == labelled


def test_the_hosts_and_the_decoded_paths_words_count():
    host, path = PostLink("https://soup.com/1", ""), PostLink("https://a.com/cr%C3%A8me-br%C3%BBl%C3%A9e", "")
    assert _choose([host, path], "Soups") == host
    assert _choose([host, path], "Creme brulee") == path


def test_no_link_or_no_shared_word_means_none():
    assert _choose([], "Soup") is None
    assert _choose([_OTHER, PostLink("https://a.com/r/1", "")], "Tacos") is None


# --- Text written by strangers ---

_N = 1_000_000


@pytest.mark.parametrize("text", [
    "https://" * (_N // 8), "https://a.com/x " * (_N // 16), "https://instagram.com/x " * (_N // 24),
    "[" * _N, "[a](" * (_N // 4), "[a](https://a.com/x)" * (_N // 20), "[" + "a." * (_N // 2) + "!](https://a.com/x)",
    "a." * (_N // 2) + " https://a.com/x https://a.com/y", "https://a.com/x" + "." * _N + "x",
    "https://é" + "é" * _N, "https://a.com/x" + "(" * _N, "https://a.com/x" + "(a)" * (_N // 3),
    "https://a.com/x(" * (_N // 16), "https://a.com/x](b" * (_N // 18), "[a](https://a.com/x_(b" * (_N // 22) + ")",
    "[a](x(y)" * (_N // 8), "[a](" + "(y)" * (_N // 3), "[a]( " * (_N // 5) + ")", "www." * (_N // 4),
    "Recipe " + "a" * (_N // 2) + " recipe https://a.com/x" + " recipe https://a.com/x" * (_N // 46),
    " " * _N + "https://a.com/x", "1" * _N, "1 Likes " * (_N // 8), "1 Likes\n\n" * (_N // 9),
    "1 Likes\n\n2 Views\n\n" * (_N // 18), "1 Likes" + "\n" * _N + "2 Views", "#" * _N,
    "\n## a" * (_N // 5), "By " * (_N // 3),
], ids=lambda text: repr(text[:24]))
def test_a_megabyte_is_read_quickly(text):
    pages = [f"Title: {text}\nURL Source:", f"## {text}\n{_COUNTS}{text} ...more"]
    for platform in ("instagram", "facebook", "youtube", "tiktok"):
        for page in (text, *pages):
            began = time.perf_counter()
            author = author_text(platform, page)
            if author is not None:
                choose(post_links(author.text), author.title)
                is_same_dish("Lemon Soup", author.text)
            assert time.perf_counter() - began < 10  # about a second, and it grows with the length


def test_no_address_raises():
    for address in ("https://[bad/x", "https://a]b/x", "https://a\u2100b.com/x", "https://a.com:99999/x", "https://%zz/%"):
        links = [PostLink(address, ""), _OTHER]
        platform_of(address)
        post_links(f"[x]({address}) https://www.youtube.com/redirect?q={address}")
        choose(settled(PostLinks(links), [address, None]), "Lentil soup")
