"""adapters/post_follow.py: a post's link followed and the recipe of its dish taken (rules 7 and 8 of
docs/superpowers/specs/2026-12-29-social-post-links-design.md). Every fetch and AI call is faked."""
from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import nullcontext
from dataclasses import replace

import pytest

from recipeparser import config
from recipeparser.adapters import post_follow
from recipeparser.adapters.page_fetch import ReadPage
from recipeparser.core import job_signal
from recipeparser.core.chunk_recipes import ChunkRecipes
from recipeparser.core.models import Chunk, InputType, SourceMeta
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.video import StatedVideo
from recipeparser.exceptions import (
    AiPaymentRequiredError,
    DailyQuotaExhaustedError,
    JobCancelledError,
    PostLinkError,
    RecipeParserError,
    SiteRefusedError,
    UrlFetchError,
)
from recipeparser.io.readers.url import PageMeta
from recipeparser.models import RecipeExtraction
from tests.social_pages import instagram_page, pin_html, youtube_page, youtube_tag

POST = "https://www.instagram.com/p/EXAMPLE/"
PIN = "https://www.pinterest.com/pin/123/"
VIDEO = "https://www.youtube.com/watch?v=abcdefghijk"
SOUP = "https://example.com/lemon-lentil-soup"
CLIENT = object()


def _recipe(name="Lemon Lentil Soup", ingredients=("1 onion", "2 lemons", "salt"), steps=("Boil.", "Serve.")):
    return RecipeExtraction(name=name, ingredients=list(ingredients), directions=list(steps))


PARTIAL = _recipe(ingredients=("lentils", "lemon"), steps=())


def _took(*recipes, skipped=(), found=None):
    return ChunkRecipes(list(recipes), list(skipped), len(recipes) + len(skipped) if found is None else found)


def _page(url, text="the page's text", raw=None, meta=None):
    return ReadPage(
        chunk=Chunk(text=text, input_type=InputType.URL, source_url=url, meta=meta),
        raw=text if raw is None else raw,
        meta=PageMeta(None, None),
    )


def _instagram(caption=f"Lemon lentil soup\n\nFull recipe: {SOUP}"):
    return _page(POST, text="the post's text", raw=instagram_page(caption))


def _youtube(link=SOUP, url=VIDEO, tag=""):
    raw = youtube_page(f"Lemon Lentil Soup{tag}", f"A bowl for cold days. RECIPE: {link}{youtube_tag('soup')}")
    return _page(url, text="the post's text", raw=raw)


def _pin_html(title="Lemon Lentil Soup | Dinner ideas", source=SOUP):
    return pin_html(title, source)


class World:
    """The web and the AI: what each address answers, and what was asked of them."""

    def __init__(self):
        self.ends = {}      # written address -> final address, an exception, or a callable
        self.pages = {}     # address -> ReadPage, an exception, or a callable
        self.html = {}      # address -> HTML or an exception
        self.recipes = {}   # address -> ChunkRecipes, an exception, or a callable
        self.followed, self.read, self.fetched, self.extracted, self.refusals = [], [], [], [], []
        self.extract_calls = []

    @staticmethod
    def _answer(given):
        if callable(given):
            given = given()
        if isinstance(given, BaseException):
            raise given
        return given

    def final_address(self, url, *, base_language, timeout, total):
        assert (base_language, timeout, total) == ("de", config.POST_LINK_TIMEOUT_S, config.POST_LINKS_TOTAL_S)
        self.followed.append(url)
        return self._answer(self.ends.get(url, url))

    async def read_page(self, url, *, base_language):
        assert base_language == "de"
        self.read.append(url)
        return self._answer(self.pages.get(url, _page(url)))

    def fetch_page_html(self, url, timeout, *, base_language):
        assert (timeout, base_language) == (config.POST_LINK_TIMEOUT_S, "de")
        self.fetched.append(url)
        return self._answer(self.html[url])

    def chunk_recipes(self, chunk, said, base_language, *, client, limiter):
        assert client is CLIENT and limiter is GlobalRateLimiter() and base_language == "de"
        self.extracted.append(chunk.source_url)
        self.extract_calls.append((chunk, said))
        return self._answer(self.recipes[chunk.source_url])

    def follow(self, post, signal=None):
        async def main():
            with job_signal.active(signal) if signal else nullcontext():
                return await post_follow.follow_post(
                    post, client=CLIENT, base_language="de",
                    note_refusal=lambda host, refused: self.refusals.append(
                        (host, refused, threading.current_thread() is threading.main_thread())
                    ),
                )
        return asyncio.run(main())


@pytest.fixture
def world(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=post_follow.__name__)
    fake = World()
    for name in ("final_address", "read_page", "fetch_page_html", "chunk_recipes"):
        monkeypatch.setattr(post_follow, name, getattr(fake, name))
    return fake


def _is_post(result, post, carried=None):
    return result == replace(post, chunk=replace(post.chunk, carried=carried))


# --- Nothing to follow ---


def test_not_a_social_post(world):
    post = _page("https://example.com/x", raw=f"Title: Soup {SOUP}\nURL Source: x")
    assert world.follow(post) is post
    assert not (world.fetched or world.followed or world.read or world.extracted)


def test_no_links(world):
    post = _instagram("Lemon lentil soup, link in bio")
    assert world.follow(post) is post
    assert not (world.followed or world.read or world.extracted)


def test_layout_not_found(world, caplog):
    post = _page(POST, raw=f"Lemon lentil soup {SOUP}")
    assert world.follow(post) is post
    assert not (world.followed or world.extracted)
    assert "instagram" in caplog.text


def test_complete_post(world):
    post = _instagram()
    own = _took(PARTIAL, _recipe(), skipped=["one more"])
    world.recipes[POST] = own
    assert _is_post(world.follow(post), post, own)
    assert not (world.followed or world.read)


# --- The linked recipe is taken ---


def test_linked_recipe(world, caplog):
    taken = _recipe()
    page = _page(SOUP, meta=SourceMeta(description="Its own words"))
    world.pages[SOUP] = page
    world.recipes = {POST: _took(), SOUP: _took(taken, skipped=["it was translated: Bread"])}
    result = world.follow(_instagram())
    assert result == replace(page, chunk=replace(page.chunk, carried=ChunkRecipes([taken], [], 2)))
    assert world.extracted == [POST, SOUP]
    assert "it was translated: Bread" in caplog.text


def test_the_extraction_is_given_the_pages_language(world):
    page = _page(SOUP)
    world.pages[SOUP] = replace(page, chunk=replace(page.chunk, stated_language="fr", stated_region="CA"))
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    world.follow(_instagram())
    said = world.extract_calls[1][1]
    assert (said.language, said.region) == ("fr", "CA")


def test_source_is_where_the_link_ended(world):
    world.ends["https://bit.ly/soup"] = SOUP
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    result = world.follow(_instagram("Lemon lentil soup\nhttps://bit.ly/soup"))
    assert world.read == [SOUP]
    assert result.chunk.source_url == SOUP


def test_several_on_the_page(world, caplog):
    taken = _recipe()
    world.recipes = {POST: _took(), SOUP: _took(_recipe("Garlic Bread"), taken, _recipe("Plum Cake"))}
    carried = world.follow(_instagram()).chunk.carried
    assert carried == ChunkRecipes([taken], [], 3)
    assert "Garlic Bread" in caplog.text and "Plum Cake" in caplog.text


def test_the_dish_may_be_named_below_the_title(world):
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    result = world.follow(_instagram(f"Dinner tonight!\nLemon lentil soup: {SOUP}"))
    assert result.chunk.source_url == SOUP


def test_none_chosen(world):
    post = _instagram("Dinner\nOne two three four five six seven eight https://example.com/a1 and https://example.com/b2")
    world.recipes[POST] = own = _took(PARTIAL)
    assert _is_post(world.follow(post), post, own)
    assert not world.read


@pytest.mark.parametrize("link,end", [
    ("https://a.com/chicken-curry", "https://a.com/"), ("https://linktr.ee/cook", None),
    ("https://a.com/chicken-cu...", None),
    ("https://a.com/chicken-curry", "https://a.com/" + "x" * 2000),
])
def test_a_side_dish_is_not_taken_when_the_link_to_the_recipe_is_dropped(world, link, end):
    """An end too long to be a source is no drop: the link never got there, and is what the cook is told of."""
    naan = "https://a.com/garlic-naan"
    post = _instagram(f"Chicken curry\nFull recipe: {link}\nGarlic naan: {naan}")
    world.ends[link] = end
    own = _took(_recipe("Chicken curry", steps=()))
    world.recipes = {POST: own, naan: _took(_recipe("Garlic Naan"))}
    assert _is_post(world.follow(post), post, own)
    assert not world.read


# --- Pins ---


def test_pin_first(world):
    world.html[PIN] = _pin_html()
    world.recipes[SOUP] = _took(_recipe())
    result = world.follow(_page(PIN))
    assert result.chunk.source_url == SOUP
    assert world.extracted == [SOUP]


def test_pin_none_chosen(world):
    """The only link ends on a site that rule 3 leaves out: the pin is as it was read, not extracted here."""
    post = _page(PIN)
    world.html[PIN] = _pin_html(source="https://bit.ly/soup")
    world.ends["https://bit.ly/soup"] = "https://www.instagram.com/p/OTHER/"
    assert _is_post(world.follow(post), post)
    assert not (world.read or world.extracted)


def test_pin_not_fetched(world, caplog):
    post = _page(PIN)
    world.html[PIN] = SiteRefusedError("refuses automated readers.", host="pinterest.com")
    assert world.follow(post) is post
    assert PIN in caplog.text and "refuses automated readers." in caplog.text
    assert not (world.followed or world.extracted or world.refusals)


def test_pin_page_that_cannot_be_read(world, caplog):
    """A character reference of 5,000 digits makes the parser raise ValueError; the post imports as before."""
    post = _page(PIN)
    world.html[PIN] = _pin_html(title=f"Soup &#{'9' * 5000};")
    assert world.follow(post) is post
    assert PIN in caplog.text and "ValueError" in caplog.text
    assert not (world.followed or world.extracted)


def test_pin_states_nothing(world, caplog):
    post = _page(PIN)
    world.html[PIN] = "<html></html>"
    assert world.follow(post) is post
    assert "pinterest" in caplog.text


def test_pin_link_failed(world):
    post = _page(PIN)
    world.html[PIN] = _pin_html()
    world.pages[SOUP] = UrlFetchError("did not respond in time.")
    world.recipes[PIN] = own = _took(PARTIAL)
    assert _is_post(world.follow(post), post, own)


def test_pin_extraction_failed_too(world):
    world.html[PIN] = _pin_html()
    world.pages[SOUP] = UrlFetchError("did not respond in time.")
    world.recipes[PIN] = RuntimeError("no answer")
    with pytest.raises(PostLinkError) as failed:
        world.follow(_page(PIN))
    assert (failed.value.address, failed.value.cause) == (SOUP, "unread")


# --- The link gives nothing ---


def test_post_extraction_failed(world, caplog):
    post = _instagram()
    world.recipes[POST] = RuntimeError("no answer")
    assert _is_post(world.follow(post), post)
    assert not (world.followed or world.read)
    [record] = [r for r in caplog.records if r.exc_info]
    assert POST in record.getMessage()


def test_partial_post_dead_link(world, caplog):
    post = _instagram()
    world.recipes[POST] = own = _took(PARTIAL)
    world.pages[SOUP] = UrlFetchError("could not be fetched (HTTP 404).")
    assert _is_post(world.follow(post), post, own)
    assert f"{SOUP} could not be fetched (HTTP 404)." in caplog.text
    assert not world.refusals


def test_partial_post_refusing_site(world):
    post = _instagram()
    world.recipes[POST] = own = _took(PARTIAL)
    world.pages[SOUP] = SiteRefusedError("refuses automated readers.", host="example.com")
    assert _is_post(world.follow(post), post, own)
    assert world.refusals == [("example.com", True, False)]  # off the event loop's thread


def _fails(world, post, address, cause):
    with pytest.raises(PostLinkError) as failed:
        world.follow(post)
    assert (failed.value.address, failed.value.cause) == (address, cause)


def test_nothing_and_unread(world, caplog):
    world.recipes[POST] = _took(skipped=["ingredient lines did not match the source: Soup"])
    world.pages[SOUP] = UrlFetchError("did not respond in time.")
    _fails(world, _instagram(), SOUP, "unread")
    assert "ingredient lines did not match the source: Soup" in caplog.text


def test_never_got_there(world, caplog):
    world.recipes[POST] = _took()
    world.ends["https://bit.ly/soup"] = UrlFetchError("is not a public web address.")
    _fails(world, _instagram("Lemon lentil soup https://bit.ly/soup"), "https://bit.ly/soup", "unread")
    assert not world.read
    assert "https://bit.ly/soup is not a public web address." in caplog.text


def test_a_bug_while_following_is_logged_with_its_traceback(world, caplog):
    world.recipes[POST] = _took()
    world.ends[SOUP] = ValueError("a bug")
    _fails(world, _instagram(), SOUP, "unread")
    assert any(r.exc_info and SOUP in r.getMessage() for r in caplog.records)


def test_ai_failed_on_the_page(world, caplog):
    world.recipes = {POST: _took(), SOUP: RuntimeError("no answer")}
    _fails(world, _instagram(), SOUP, "ai_failed")
    assert any(r.exc_info and SOUP in r.getMessage() for r in caplog.records)


def test_partial_post_ai_failed_on_the_page(world):
    post = _instagram()
    own = _took(PARTIAL)
    world.recipes = {POST: own, SOUP: RuntimeError("no answer")}
    assert _is_post(world.follow(post), post, own)


def test_wrong_dish(world, caplog):
    world.recipes = {POST: _took(), SOUP: _took(_recipe("Beef Stew"), skipped=["it was translated: Pie"])}
    _fails(world, _instagram(), SOUP, "no_recipe")
    assert "Beef Stew" in caplog.text and "it was translated: Pie" in caplog.text


def test_incomplete_recipe_of_the_dish(world):
    world.recipes = {POST: _took(), SOUP: _took(PARTIAL)}
    _fails(world, _instagram(), SOUP, "no_recipe")


def test_expired_site(world):
    world.recipes = {POST: _took(), SOUP: _took()}
    _fails(world, _instagram(), SOUP, "no_recipe")


def test_page_of_pictures(world):
    world.recipes[POST] = _took()
    world.pages[SOUP] = _page(SOUP, text="", raw="![a](https://example.com/a.jpg)")
    _fails(world, _instagram(), SOUP, "no_recipe")
    assert world.extracted == [POST]


_LOCKED = (
    "Title: Lemon Lentil Soup\n\n[Log in](https://www.patreon.com/login)\n\nJoin for free\n\n"
    "# Lemon Lentil Soup\n\nLocked\n\nTo access this whole post, join Patreon today."
)


def test_a_page_for_members(world):
    world.recipes = {POST: _took(), SOUP: _took()}
    world.pages[SOUP] = _page(SOUP, raw=_LOCKED)
    _fails(world, _instagram(), SOUP, "members_only")


def test_a_page_for_members_that_shows_its_recipe(world):
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    world.pages[SOUP] = _page(SOUP, raw=_LOCKED)
    assert world.follow(_instagram()).chunk.source_url == SOUP


def test_past_patreons_sign_in(world):
    """A creator's own domain sends a new visitor through Patreon, which turns the importer away."""
    world.ends[SOUP] = (
        "https://www.patreon.com/login-sync-domains?ru=https%3A%2F%2Fexample.com%2Flemon-lentil-soup%3Fsynced%3D1")
    end = f"{SOUP}?synced=1"
    world.recipes = {POST: _took(), end: _took(_recipe())}
    other = "https://example.org/lemon-books"
    result = world.follow(_instagram(f"Lemon lentil soup\n{SOUP}\nMy book: {other}"))
    assert (world.read, result.chunk.source_url) == ([end], end)


# --- The post's own video ---


@pytest.mark.parametrize("url", [VIDEO, "https://youtu.be/abcdefghijk?si=x", "https://m.youtube.com/shorts/abcdefghijk"])
@pytest.mark.parametrize("meta", [None, SourceMeta(description="Its own words", recipe_name="The page's name")])
def test_youtube_video_kept(world, url, meta):
    world.pages[SOUP] = _page(SOUP, meta=meta)
    world.recipes = {url: _took(), SOUP: _took(_recipe(), _recipe("Plum Cake"))}
    chunk = world.follow(_youtube(url=url)).chunk
    assert chunk.source_url == SOUP
    assert chunk.meta.video == StatedVideo(VIDEO, "Lemon Lentil Soup")
    assert chunk.meta.recipe_name == "Lemon Lentil Soup"
    assert chunk.meta.description == (meta.description if meta else None)


@pytest.mark.parametrize("video", [StatedVideo("https://vimeo.com/1", "Theirs"), StatedVideo(None)])
def test_the_imported_video_wins_over_one_the_linked_page_plays(world, video):
    """The cook imported this video, so it is what the recipe is of."""
    world.pages[SOUP] = _page(SOUP, meta=SourceMeta(video=video, recipe_name="The page's name"))
    world.recipes = {VIDEO: _took(), SOUP: _took(_recipe())}
    meta = world.follow(_youtube()).chunk.meta
    assert (meta.video, meta.recipe_name) == (StatedVideo(VIDEO, "Lemon Lentil Soup"), "Lemon Lentil Soup")


def test_a_video_titles_hashtag_is_stored_without_its_address(world):
    world.recipes = {VIDEO: _took(), SOUP: _took(_recipe())}
    chunk = world.follow(_youtube(tag=f" {youtube_tag('soup')}")).chunk
    assert chunk.meta.video == StatedVideo(VIDEO, "Lemon Lentil Soup #soup")


def test_another_platforms_post_states_no_video(world):
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    assert world.follow(_instagram()).chunk.meta is None


# --- A cancel, a spent quota and a slow link ---


def _cancels(signal, answer):
    def act():
        signal.cancel()
        return answer
    return act


def test_cancel_before_the_post_is_extracted(world):
    signal = job_signal.JobSignal()
    signal.cancel()
    with pytest.raises(JobCancelledError):
        world.follow(_instagram(), signal)
    assert not world.extracted


def test_cancel_while_following(world):
    signal = job_signal.JobSignal()
    world.recipes[POST] = _took()
    world.ends[SOUP] = _cancels(signal, SOUP)
    with pytest.raises(JobCancelledError):
        world.follow(_instagram(), signal)
    assert not world.read


def test_cancel_while_following_a_link_that_never_got_there(world):
    """With a recipe of its own the post would go on, so only the check right after following can raise."""
    signal = job_signal.JobSignal()
    world.recipes[POST] = _took(PARTIAL)
    world.ends[SOUP] = _cancels(signal, UrlFetchError("did not respond in time."))
    with pytest.raises(JobCancelledError):
        world.follow(_instagram(), signal)


@pytest.mark.parametrize("answer", [_page(SOUP), _page(SOUP, text=""), UrlFetchError("did not respond in time.")])
def test_cancel_before_extraction(world, answer):
    signal = job_signal.JobSignal()
    world.recipes[POST] = _took()
    world.pages[SOUP] = _cancels(signal, answer)
    with pytest.raises(JobCancelledError):
        world.follow(_instagram(), signal)
    assert world.extracted == [POST]


@pytest.mark.parametrize("where", [POST, SOUP])
def test_a_cancel_an_extraction_reports_as_its_failure_still_gets_out(world, where):
    signal = job_signal.JobSignal()
    world.recipes = {POST: _took(), where: _cancels(signal, RuntimeError("stopped"))}
    with pytest.raises(JobCancelledError):
        world.follow(_instagram(), signal)


@pytest.mark.parametrize("error", [DailyQuotaExhaustedError(), AiPaymentRequiredError(), JobCancelledError("x")])
@pytest.mark.parametrize("where", [POST, SOUP, PIN])
def test_quota_spent(world, where, error):
    world.recipes = {POST: _took(), where: error}
    post = _instagram()
    if where == PIN:
        post = _page(PIN)
        world.html[PIN] = _pin_html()
        world.pages[SOUP] = UrlFetchError("did not respond in time.")
    with pytest.raises(type(error)) as raised:
        world.follow(post)
    assert raised.value is error


def test_slow_link(world, monkeypatch, caplog):
    monkeypatch.setattr(config, "POST_LINKS_TOTAL_S", 0.2)
    answers = threading.Event()
    slow = "https://example.org/slow"
    world.ends[slow] = lambda: answers.wait(20) and slow
    world.recipes = {POST: _took(), SOUP: _took(_recipe())}
    try:
        result = world.follow(_instagram(f"Lemon lentil soup {SOUP} or {slow}"))
        assert not answers.is_set()
        assert result.chunk.source_url == SOUP
        assert f"{slow} did not answer in time" in caplog.text
        with pytest.raises(PostLinkError) as failed:
            world.follow(_instagram(f"Lemon lentil soup {slow}"))
        assert (failed.value.address, failed.value.cause) == (slow, "unread")
    finally:
        answers.set()


# --- The sentences ---


def test_the_sentences():
    a = "https://example.com/soup"
    assert str(PostLinkError(a, "unread")) == (
        "This post links to its recipe at https://example.com/soup, but that page could not be read. "
        "Open it and paste the recipe's text.")
    assert str(PostLinkError(a, "ai_failed")) == (
        "This post links to its recipe at https://example.com/soup, but the recipe could not be taken from "
        "that page just now. Try again later, or open it and paste the recipe's text.")
    assert str(PostLinkError(a, "no_recipe")) == (
        "This post links to https://example.com/soup, but no recipe for this dish was found there. "
        "If you can see one, open it and paste the recipe's text.")
    assert str(PostLinkError(a, "members_only")) == (
        "This post links to https://example.com/soup, but that page shows the rest only to its members. "
        "Sign in or join there, then paste the recipe's text.")
    assert isinstance(PostLinkError(a, "unread"), RecipeParserError)
    assert not isinstance(PostLinkError(a, "unread"), UrlFetchError)
