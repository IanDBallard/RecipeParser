import pytest

from recipeparser.adapters.ai_search.links import MAX_LINKS, links_sites, to_links
from recipeparser.adapters.ai_search.look import MAX_NOTE_CHARS, MAX_TITLE_CHARS, UNSEARCHABLE
from recipeparser.adapters.brave import BraveResult

SITES = ["seriouseats.com"]


@pytest.fixture(autouse=True)
def _clean_unsearchable():
    UNSEARCHABLE.clear()
    yield
    UNSEARCHABLE.clear()


def _r(url, title="Title"):
    return BraveResult(url=url, title=title)


def _kw(**over):
    return {"sites": SITES, "exclude": [], "offered": [], **over}


def test_web_scope_asks_the_whole_refused_set():
    UNSEARCHABLE.add(["example-refused.com"])
    sites = links_sites("web", [])
    assert "example-refused.com" in sites
    assert "seriouseats.com" in sites


def test_web_scope_lists_known_sites_first_then_learned():
    UNSEARCHABLE.add(["aaa-learned.com"])
    sites = links_sites("web", [])
    assert sites[-1] == "aaa-learned.com"
    assert sites[:-1] == sorted(sites[:-1])


def test_titles_are_unescaped():
    got = to_links([_r("https://seriouseats.com/a", "Mac &amp; Cheese&#x27;s <strong>best</strong>")], **_kw())
    assert got[0].title == "Mac & Cheese's best"


def test_sites_scope_asks_only_the_cooks_refused_sites():
    got = links_sites("sites", ["food52.com", "seriouseats.com", "epicurious.com"])
    assert got == ["seriouseats.com", "epicurious.com"]


def test_sites_scope_with_no_refused_sites_is_empty():
    assert links_sites("sites", ["food52.com", "cooking.nytimes.com"]) == []


def test_links_keep_three_in_order():
    results = [_r(f"https://seriouseats.com/{i}") for i in range(5)]
    got = to_links(results, **_kw())
    assert MAX_LINKS == 3
    assert [c.url for c in got] == [f"https://seriouseats.com/{i}" for i in range(3)]


def test_a_numbered_roundup_never_takes_one_of_the_three_places():
    results = [_r("https://seriouseats.com/sides", "13 <b>Christmas</b> Dinner Sides")]
    results += [_r(f"https://seriouseats.com/{i}") for i in range(3)]
    assert [c.url for c in to_links(results, **_kw())] == [f"https://seriouseats.com/{i}" for i in range(3)]


def test_links_drop_http_and_off_site():
    results = [
        _r("http://www.seriouseats.com/a"),
        _r("https://other.com/b"),
        _r("https://www.seriouseats.com/c"),
    ]
    assert [c.url for c in to_links(results, **_kw())] == ["https://www.seriouseats.com/c"]


def test_links_drop_excluded_and_offered():
    results = [
        _r("https://www.seriouseats.com/a/"),
        _r("https://seriouseats.com/b"),
        _r("https://seriouseats.com/c"),
    ]
    got = to_links(
        results,
        **_kw(exclude=["https://seriouseats.com/a"], offered=["https://www.seriouseats.com/b/"]),
    )
    assert [c.url for c in got] == ["https://seriouseats.com/c"]


def test_link_title_is_plain_and_clipped():
    long = "x" * (MAX_TITLE_CHARS + 50)
    results = [
        _r("https://seriouseats.com/a", "<strong>Shakshuka</strong>  Recipe"),
        _r("https://seriouseats.com/b", long),
        _r("https://seriouseats.com/c", " <b></b> "),
    ]
    got = to_links(results, **_kw())
    assert len(got) == 2
    assert got[0].title == "Shakshuka Recipe"
    assert len(got[1].title) == MAX_TITLE_CHARS and got[1].title.endswith("…")


def test_unreadable_address_is_skipped():
    got = to_links([_r("https://[bad/x"), _r("https://seriouseats.com/ok")], **_kw())
    assert [c.url for c in got] == ["https://seriouseats.com/ok"]


def test_links_have_gap_zero_and_empty_note():
    (c,) = to_links([_r("https://seriouseats.com/a")], **_kw())
    assert c.gap == 0 and c.note == ""


def test_note_is_brave_description_plain_and_unescaped():
    r = BraveResult("https://seriouseats.com/a", "T", "Shakshuka is <strong>a versatile</strong> dish that&#x27;s")
    assert to_links([r], **_kw())[0].note == "Shakshuka is a versatile dish that's"


def test_long_description_is_clipped():
    r = BraveResult("https://seriouseats.com/a", "T", "d" * (MAX_NOTE_CHARS + 50))
    note = to_links([r], **_kw())[0].note
    assert len(note) == MAX_NOTE_CHARS and note.endswith("…")


def test_no_description_gives_empty_note():
    assert to_links([_r("https://seriouseats.com/a")], **_kw())[0].note == ""


def test_look_links_query_adds_recipe_the_way_find_does():
    from recipeparser.adapters.ai_search.find import sites_query
    from recipeparser.adapters.ai_search.links import look_links_query

    assert look_links_query("christmas dinner sides", ["a.com"]) == "christmas dinner sides recipe (site:a.com)"
    assert look_links_query("christmas dinner sides", ["a.com"]) == sites_query("christmas dinner sides", ["a.com"])
    assert look_links_query("vegan pie recipes", ["a.com"]) == "vegan pie recipe (site:a.com)"


def test_look_links_query_keeps_recipe_when_a_long_question_is_trimmed():
    from recipeparser.adapters.ai_search.links import look_links_query
    from recipeparser.adapters.brave import MAX_QUERY_CHARS, MAX_QUERY_WORDS

    q = look_links_query(" ".join(["vegetarian"] * 100)[:1000], ["a.com", "b.com"])
    assert q is not None and len(q) <= MAX_QUERY_CHARS and len(q.split()) <= MAX_QUERY_WORDS
    assert q.endswith(" recipe (site:a.com OR site:b.com)")
