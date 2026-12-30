from recipeparser.adapters.ai_search.find import (
    SITES_MAX,
    WEB_MAX,
    Pick,
    row_note,
    row_title,
    settle,
    shortlist,
    site_names,
    sites_query,
    strip_amp,
    to_check,
    web_query,
)
from recipeparser.adapters.ai_search.look import MAX_NOTE_CHARS, MAX_TITLE_CHARS, RawCandidate, normalise_url
from recipeparser.adapters.brave import BraveResult
from recipeparser.core.sites import VIDEO_SOCIAL_HOSTS


def _r(url="https://a.com/r", title="Title", **kw):
    return BraveResult(url=url, title=title, **kw)


def _urls(rows):
    return [row.url for row in rows]


def _short(results, *, hosts=None, exclude=frozenset(), limit=5, **kw):
    """The shortlisted addresses."""
    return [p.row.url for p in shortlist(results, hosts=hosts, exclude=set(exclude), limit=limit, **kw).picks]


def _p(n, marked=False):
    url = f"https://a.com/{n}"
    return Pick(row=RawCandidate(gap=0, url=url, title="T", note=""), key=normalise_url(url), marked=marked)


def test_constants():
    assert (SITES_MAX, WEB_MAX) == (3, 5)
    assert VIDEO_SOCIAL_HOSTS == {
        "youtube.com",
        "tiktok.com",
        "instagram.com",
        "pinterest.com",
        "facebook.com",
        "x.com",
        "reddit.com",
    }


def test_web_query_adds_recipe_once():
    assert web_query("pad thai") == "pad thai recipe"
    assert web_query("cookies Recipe") == "cookies Recipe"


def test_web_query_asks_for_one_recipe():
    assert web_query("best recipes") == "best recipe"
    assert web_query("recipes") == "recipe"
    assert web_query("PIE RECIPES") == "PIE RECIPE"
    assert web_query("recipes for two") == "recipes for two recipe"


def test_sites_query_groups_hosts():
    assert (
        sites_query("pad thai", ["seriouseats.com", "food52.com"])
        == "pad thai recipe (site:seriouseats.com OR site:food52.com)"
    )
    assert sites_query("x", []) is None


def test_shortlist_keeps_brave_order():
    results = [_r(f"https://a.com/r{i}") for i in range(7)]
    picks = shortlist(results, hosts=None, exclude=set(), limit=5).picks
    assert [p.row.url for p in picks] == [f"https://a.com/r{i}" for i in range(7)]  # none marked: no early stop
    assert all(p.row.gap == 0 and not p.marked for p in picks)


def test_shortlist_drops_http_offsite_and_video_social():
    results = [
        _r("http://a.com/r"),
        _r("https://www.youtube.com/watch?v=1"),
        _r("https://m.facebook.com/p"),
        _r("https://pin.pinterest.com/x"),
        _r("https://other.com/r"),
        _r("https://www.food52.com/r"),
    ]
    assert _short(results, hosts={"food52.com"}) == ["https://www.food52.com/r"]
    assert _short(results[:4]) == []


def test_exclude_matches_after_normalising():
    exclude = {normalise_url("https://seriouseats.com/x")}
    assert _short([_r("https://www.seriouseats.com/x/")], exclude=exclude) == []


def test_shortlist_offers_a_page_once_and_leaves_exclude_alone():
    exclude: set[str] = set()
    got = shortlist([_r("https://a.com/r"), _r("https://www.a.com/r/")], hosts=None, exclude=exclude, limit=5)
    assert [p.row.url for p in got.picks] == ["https://a.com/r"]
    assert exclude == set()


def test_shortlist_stops_at_enough_marked_results():
    results = [_r(f"https://a.com/{i}", has_recipe=i in (1, 3)) for i in range(6)]
    assert _short(results, limit=2) == [f"https://a.com/{i}" for i in range(4)]


def test_shortlist_does_not_count_a_page_the_sites_hold():
    results = [_r(f"https://a.com/{i}", has_recipe=True) for i in range(4)]
    assert len(_short(results, limit=2, spoken_for={normalise_url("https://a.com/0")})) == 3


def test_shortlist_drops_roundups_by_either_title_and_counts_them():
    results = [
        _r("https://a.com/1", "24 Simple Leftover Rice Recipes"),
        _r("https://a.com/2", "Leftover rice", recipe_title="The Best 30 Leftover Rice Recipes", has_recipe=True),
        _r("https://a.com/4", "30 <b>Best</b> Rice Recipes", recipe_title="Fried Rice", has_recipe=True),
        _r("https://a.com/3", "Egg Fried Rice"),
    ]
    got = shortlist(results, hosts=None, exclude=set(), limit=5)
    assert [p.row.url for p in got.picks] == ["https://a.com/3"]
    assert got.roundups == 3


def test_to_check_takes_three_sites_and_five_web_once_each():
    sites = [_p(i) for i in range(4)] + [_p(90, marked=True)]
    web = [_p(0), _p(91, marked=True)] + [_p(i) for i in range(10, 17)]
    assert [p.key for p in to_check(sites, web)] == [_p(i).key for i in (0, 1, 2, 10, 11, 12, 13, 14)]


def test_to_check_gives_the_web_what_the_sites_leave_of_the_eight():
    web = [_p(i) for i in range(12)]
    assert [p.key for p in to_check([], web)] == [_p(i).key for i in range(8)]
    assert len(to_check([_p(20)], web)) == 8


def test_settle_drops_none_keeps_order_and_puts_unread_last():
    picks = [_p(0), _p(1), _p(2, marked=True), _p(3)]
    verdicts = {_p(0).key: "unread", _p(1).key: "none", _p(3).key: "recipe"}
    assert _urls(settle(picks, verdicts, seen=set(), limit=5)) == [f"https://a.com/{i}" for i in (2, 3, 0)]


def test_settle_never_drops_or_moves_a_marked_page_for_a_verdict():
    picks = [_p(0, marked=True), _p(1, marked=True)]
    assert _urls(settle(picks, {_p(0).key: "none"}, seen=set(), limit=5)) == ["https://a.com/0", "https://a.com/1"]


def test_settle_claims_only_what_it_keeps():
    seen: set[str] = set()
    assert _urls(settle([_p(0), _p(1, marked=True)], {}, seen=seen, limit=1)) == ["https://a.com/1"]
    assert seen == {_p(1).key}
    assert _urls(settle([_p(1, marked=True), _p(0)], {}, seen=seen, limit=5)) == ["https://a.com/0"]


def test_title_prefers_recipe_block():
    r = _r(title="Shakshuka With Feta Recipe - NYT Cooking", recipe_title="Shakshuka With Feta")
    assert row_title(r) == "Shakshuka With Feta"


def test_title_suffix_trimmed_only_for_the_site():
    assert row_title(_r(title="Shakshuka - Love and Lemons", profile_name="Love and Lemons")) == "Shakshuka"
    r = _r("https://www.recipetineats.com/pad-thai/", "Pad Thai | RecipeTin Eats", profile_name="RecipeTin Eats")
    assert row_title(r) == "Pad Thai"
    r = _r("https://food.com/r", "Pasta - Quick and Easy", profile_name="Food.com")
    assert row_title(r) == "Pasta - Quick and Easy"
    assert row_title(_r(title="<strong>Pad</strong> Thai &amp; Co")) == "Pad Thai & Co"


def test_title_suffix_equal_to_host_or_publisher():
    assert row_title(_r("https://www.food.com/r", "Pasta – food.com")) == "Pasta"
    assert row_title(_r("https://www.food.com/r", "Pasta - www.food.com")) == "Pasta"
    assert row_title(_r("https://x.com/r", "Pasta | NYT Cooking", recipe_publisher="NYT Cooking")) == "Pasta"


def test_title_suffix_contained_in_site_name_is_trimmed():
    r = _r(title="Chicken korma recipe | Good Food", profile_name="BBC Good Food")
    assert row_title(r) == "Chicken korma recipe"


def test_title_is_clipped():
    assert len(row_title(_r(title="x" * 500))) == MAX_TITLE_CHARS


def test_amp_copy_is_the_same_page():
    both = [_r("https://food52.com/recipes/1-x"), _r("https://food52.com/recipes/1-x/amp")]
    assert _short(both) == ["https://food52.com/recipes/1-x"]
    assert _short(both[1:]) == ["https://food52.com/recipes/1-x"]


def test_strip_amp():
    assert strip_amp("https://a.com/r/amp") == "https://a.com/r"
    assert strip_amp("https://a.com/r/amp/") == "https://a.com/r"
    assert strip_amp("https://a.com/r/amp?x=1#f") == "https://a.com/r?x=1#f"
    assert strip_amp("https://a.com/r/amp/more") == "https://a.com/r/amp/more"
    assert strip_amp("https://a.com/r/ampersand") == "https://a.com/r/ampersand"
    assert strip_amp("https://amp") == "https://amp"
    assert strip_amp("not a url [") == "not a url ["


def test_recipes_first_orders_sites_stably():
    a, b, c, d = (_r(f"https://a.com/{n}", has_recipe=n in "bd") for n in "abcd")
    assert _short([a, b, c, d], limit=3, recipes_first=True) == [b.url, d.url, a.url, c.url]
    assert _short([a, b, c, d], limit=3) == [a.url, b.url, c.url, d.url]


def test_empty_title_drops_the_row():
    assert _short([_r(title="  <b></b> ")]) == []


def test_note_prefers_recipe_description_then_description():
    assert row_note(_r(description="plain", recipe_description="block")) == "block"
    assert row_note(_r(description="plain")) == "plain"
    assert row_note(_r()) == ""


def test_note_is_clipped_and_plain():
    note = row_note(_r(description="<b>a</b> &amp; " + "y" * 400))
    assert note.startswith("a & y")
    assert len(note) == MAX_NOTE_CHARS


def test_site_names_from_profile():
    results = [
        _r("https://www.a.com/1", profile_name="First"),
        _r("https://a.com/2", profile_name="Second"),
        _r("https://b.com/1"),
    ]
    assert site_names(results) == {"a.com": "First"}


def test_site_names_are_cleaned_and_blank_names_skipped():
    results = [
        _r("https://a.com/1", profile_name="  <b>  </b> "),
        _r("https://a.com/2", profile_name=" Ben &amp; <i>Jerry</i>'s "),
        _r("https://b.com/1", profile_name="&nbsp;"),
    ]
    assert site_names(results) == {"a.com": "Ben & Jerry's"}
