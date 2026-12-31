"""
UrlReader's direct fallback: when Jina refuses a page, the reader fetches it itself.

Regression for seriouseats.com, 2026-10-02: Jina answered HTTP 451 for the whole
domain, so every Serious Eats URL failed as "could not be fetched (HTTP 451)."
while the site serves the page, with its schema.org Recipe JSON-LD, to an
ordinary browser GET.
"""

from __future__ import annotations

import io
import json
import socket
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest
import requests
import urllib3

from recipeparser.exceptions import SiteRefusedError, UrlFetchError
from recipeparser.io.readers.guarded_fetch import _resolves_to_public
from recipeparser.io.readers.url import (
    SHORT_PAGE_CHARS,
    UrlReader,
    _duration,
    find_json_ld_recipe,
    page_text_from_html,
    recipe_json_ld_to_text,
)
from tests.page_gets import page_gets

SOURCE = "https://www.seriouseats.com/5-ingredient-black-bean-soup-recipe-11888713"


def _jina_refusal(status: int = 451) -> MagicMock:
    response = MagicMock(status_code=status, text="SecurityCompromiseError: domain blocked")
    response.raise_for_status.side_effect = requests.HTTPError(response=response)
    return response


def _page(
    html: str,
    status: int = 200,
    content_type: str = "text/html; charset=utf-8",
    location: Optional[str] = None,
) -> MagicMock:
    headers: Dict[str, str] = {"content-type": content_type}
    if location is not None:
        headers["location"] = location
    raw = urllib3.HTTPResponse(io.BytesIO(html.encode()), preload_content=False)
    return MagicMock(status_code=status, text=html, headers=headers, url=SOURCE, raw=raw)


def _html_with_json_ld(data: Any, body: str = "<p>Some article text.</p>") -> str:
    return (
        "<html><head><title>Black Bean Soup</title>"
        '<script type="application/ld+json">{ not json }</script>'
        f'<script type="application/ld+json">{json.dumps(data)}</script>'
        f"</head><body>{body}</body></html>"
    )


# Shaped like Dotdash Meredith's markup: a top-level list, a multi-valued @type,
# HowToStep instructions and an HTML entity in a string.
_SERIOUS_EATS_LD: List[Dict[str, Any]] = [
    {
        "@context": "http://schema.org",
        "@type": ["Recipe", "NewsArticle"],
        "headline": "5-Ingredient Black Bean Soup",
        "name": "5-Ingredient Black Bean Soup",
        "description": "Smoky &amp; rich, in under an hour.",
        "recipeYield": ["4", "4 servings"],
        "prepTime": "PT10M",
        "cookTime": "PT40M",
        "totalTime": "PT1H30M",
        "recipeIngredient": [
            "2 tablespoons olive oil",
            "1 large onion, diced",
            "3 (15-ounce) cans black beans",
        ],
        "recipeInstructions": [
            {"@type": "HowToStep", "text": "Heat the oil and cook the onion until soft."},
            {
                "@type": "HowToSection",
                "name": "To finish",
                "itemListElement": [{"@type": "HowToStep", "text": "Add the beans and simmer."}],
            },
        ],
    }
]


@pytest.fixture
def public_dns() -> Any:
    """Every hostname resolves to a public address, so no test does a real DNS lookup."""
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", return_value=True) as mock:
        yield mock


def test_a_jina_refusal_falls_back_to_the_pages_own_recipe_json_ld(public_dns: Any) -> None:
    responses = [_jina_refusal(451), _page(_html_with_json_ld(_SERIOUS_EATS_LD))]
    with page_gets(side_effect=responses) as mock_get:
        [chunk] = UrlReader("en").read(SOURCE)

    assert chunk.source_url == SOURCE
    assert chunk.text == (
        "# 5-Ingredient Black Bean Soup\n\n"
        "Smoky & rich, in under an hour.\n\n"
        "Yield: 4, 4 servings\n"
        "Prep time: 10 min\n"
        "Cook time: 40 min\n"
        "Total time: 1 hr 30 min\n\n"
        "Ingredients\n\n"
        "- 2 tablespoons olive oil\n"
        "- 1 large onion, diced\n"
        "- 3 (15-ounce) cans black beans\n\n"
        "Directions\n\n"
        "1. Heat the oil and cook the onion until soft.\n"
        "To finish:\n"
        "2. Add the beans and simmer."
    )
    direct_call = mock_get.call_args_list[1]
    assert direct_call.args == (SOURCE,)
    assert "Chrome" in direct_call.kwargs["headers"]["User-Agent"]
    assert direct_call.kwargs["allow_redirects"] is False


def test_a_direct_read_does_not_take_a_pages_menu_for_its_text() -> None:
    menu = "".join(f"<a>Menu entry {n}</a>" for n in range(60))
    assert page_text_from_html(f"<body><header>{menu}</header><main id=app></main></body>") == ""


def test_a_page_without_json_ld_falls_back_to_its_article_text(public_dns: Any) -> None:
    html = (
        "<html><head><title>Soup</title><style>p{}</style></head><body>"
        "<nav>Home | Recipes | Shop</nav>"
        "<article><h1>Black Bean Soup</h1><p>2 cans black beans</p>"
        "<script>track()</script></article>"
        "<footer>Copyright</footer></body></html>"
    )
    with page_gets(side_effect=[_jina_refusal(), _page(html)]):
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text == "Black Bean Soup\n2 cans black beans"


def test_a_json_ld_recipe_inside_a_graph_is_found() -> None:
    graph = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {"@type": "Recipe", "name": "Toast"}]}
    recipe = find_json_ld_recipe(_html_with_json_ld(graph))
    assert recipe is not None and recipe["name"] == "Toast"


def test_instructions_given_as_one_string_become_numbered_steps() -> None:
    text = recipe_json_ld_to_text({"name": "Toast", "recipeInstructions": "Toast the bread.\nButter it."})
    assert text == "# Toast\n\nDirections\n\n1. Toast the bread.\n2. Butter it."


def test_redirects_are_followed_by_hand(public_dns: Any) -> None:
    final = _page(_html_with_json_ld(_SERIOUS_EATS_LD))
    hop = _page("", status=301, location="/recipes/black-bean-soup")
    with page_gets(side_effect=[_jina_refusal(), hop, final]) as mock_get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text.startswith("# 5-Ingredient Black Bean Soup")
    assert mock_get.call_args_list[2].args == ("https://www.seriouseats.com/recipes/black-bean-soup",)


_PASTE = "Open it in your browser, copy the recipe and paste its text in place of the link."


@pytest.mark.parametrize("status", [401, 402, 403, 451])
def test_a_site_that_refuses_the_direct_fetch_is_named_with_what_to_do(public_dns: Any, status: int) -> None:
    """The site's own refusal, not Jina's status: seriouseats.com answered 402 to the server, 2026-10-02."""
    with page_gets(
        side_effect=[_jina_refusal(451), _page("Payment Required", status=status, content_type="text/plain")],
    ):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert isinstance(excinfo.value, UrlFetchError)
    assert str(excinfo.value) == f"refuses automated readers (HTTP {status}). {_PASTE}"


def test_a_refusal_carries_the_host_that_refused(public_dns: Any) -> None:
    """Cayenne F-480: the client names the site from a typed reason, never by parsing the sentence."""
    cookies = "https://www.allrecipes.com/recipe/10813/best-chocolate-chip-cookies/"
    refusal = _page("Forbidden", status=403, content_type="text/html")
    refusal.url = cookies
    with page_gets(side_effect=[_jina_refusal(451), refusal]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(cookies)
    assert excinfo.value.host == "allrecipes.com"


def test_a_challenge_page_jina_rendered_is_a_refusal_too(public_dns: Any) -> None:
    """Jina challenged by the site's bot protection, the direct fetch failing otherwise: still a block (F-480)."""
    challenge = MagicMock(status_code=200, text="Title: Just a moment...\n\nRay ID: a4030a307d38d990")
    challenge.raise_for_status.return_value = None
    with page_gets(
        side_effect=[challenge, _page("Not Found", status=404)],
    ):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert excinfo.value.host == "seriouseats.com"
    assert str(excinfo.value) == f"is blocked by the site's bot-protection challenge page. {_PASTE}"


AH_SOUP = "https://www.ah.nl/allerhande/recepten/erwtensoep"
# What Jina answered for ah.nl on 2026-12-22 (Akamai's wall, a 403 to Jina): its header says so.
AH_WALL = (
    "Title: Access blocked | Ahold Delhaize\n\nURL Source: https://www.ah.nl/allerhande/recepten/erwtensoep\n\n"
    "Warning: Target URL returned error 403: Forbidden\n\nMarkdown Content:\n## Your request has been blocked\n\n"
    "## What can you do?\n\nTry again in a few minutes.\n\nReference number`0.d5ddc017.1797952302.1ebd4a38`\n"
)


def _jina_page(text: str) -> MagicMock:
    page = MagicMock(status_code=200, text=text)
    page.raise_for_status.return_value = None
    return page


def _ah_page(html: str, status: int) -> MagicMock:
    page = _page(html, status=status)
    page.url = AH_SOUP
    return page


def test_a_short_page_jina_got_with_a_refusal_status_is_the_sites_refusal(public_dns: Any) -> None:
    """
    Cayenne bug reports ca7e047b and d01ee4ea (2026-12-22): ah.nl answered Jina and the direct fetch 403,
    the job said "came back almost empty" with no typed reason, and the cook tried again.
    """
    with page_gets(side_effect=[_jina_page(AH_WALL), _ah_page("Access blocked", status=403)]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("nl").read(AH_SOUP)
    assert excinfo.value.host == "ah.nl"
    assert str(excinfo.value) == f"refuses automated readers (HTTP 403). {_PASTE}"


def test_jinas_refusal_stands_when_the_direct_fetch_fails_otherwise(public_dns: Any) -> None:
    with page_gets(side_effect=[_jina_page(AH_WALL), _ah_page("Not Found", status=404)]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("nl").read(AH_SOUP)
    assert excinfo.value.host == "ah.nl"
    assert str(excinfo.value) == f"refuses automated readers (HTTP 403). {_PASTE}"


IAMBAKER = "https://iambaker.net/pfeffernusse-cookies/"
# What Jina answered for iambaker.net on 2026-12-23: Cloudflare's wall, a 403, over SHORT_PAGE_CHARS and no Ray ID.
IAMBAKER_WALL = (
    "Title: Just a moment...\n\nURL Source: https://iambaker.net/pfeffernusse-cookies/\n\n"
    "Warning: Target URL returned error 403: Forbidden\n\nMarkdown Content:\n## iambaker.net\n\n"
    "## Performing security verification\n\nThis website uses a security service to protect against malicious bots. "
    + "Your browser extensions or network settings have blocked the security verification process. " * 14
)


@pytest.mark.parametrize("title", ["Just a moment...", "Access blocked | Ahold Delhaize", "Attention Required!"])
def test_a_wall_titled_page_jina_got_with_a_refusal_status_is_a_refusal_at_any_length(
    public_dns: Any, title: str
) -> None:
    """Cayenne job of 2026-12-17: iambaker.net's 1,577-character wall was read as the recipe's page."""
    wall = IAMBAKER_WALL.replace("Just a moment...", title, 1)
    assert len(wall) > SHORT_PAGE_CHARS
    page = _page("Just a moment...", status=403)
    page.url = IAMBAKER
    with page_gets(side_effect=[_jina_page(wall), page]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(IAMBAKER)
    assert excinfo.value.host == "iambaker.net"


def test_a_wall_title_without_a_refusal_status_is_still_read(public_dns: Any) -> None:
    """A recipe called "Just a moment" is a recipe: only Jina's refusal status makes the title a wall."""
    page = IAMBAKER_WALL.replace("Warning: Target URL returned error 403: Forbidden\n\n", "")
    with page_gets(side_effect=[_jina_page(page)]):
        [chunk] = UrlReader("en").read(IAMBAKER)
    assert "Performing security verification" in chunk.text


def test_a_full_page_jina_got_with_a_refusal_status_is_still_read(public_dns: Any) -> None:
    """Some sites send the article with a 403; a page that long is content, not a wall."""
    full = AH_WALL.replace("Access blocked | Ahold Delhaize", "Erwtensoep | Allerhande").replace(
        "## Your request has been blocked", "# Erwtensoep\n\n" + "Kook de erwten. " * 60
    )
    with page_gets(side_effect=[_jina_page(full)]):
        [chunk] = UrlReader("nl").read(AH_SOUP)
    assert "Kook de erwten." in chunk.text


def test_any_other_direct_failure_reports_jinas_failure(public_dns: Any) -> None:
    with page_gets(
        side_effect=[_jina_refusal(451), _page("Not Found", status=404)],
    ):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert not isinstance(excinfo.value, SiteRefusedError)
    assert str(excinfo.value) == "could not be fetched (HTTP 451)."


def test_a_bug_in_the_fallback_still_reports_jinas_failure(public_dns: Any) -> None:
    with page_gets(side_effect=[_jina_refusal(451), _page("<html>")]), \
         patch("recipeparser.io.readers.url.page_text_from_html", side_effect=RuntimeError("parser bug")):
        with pytest.raises(UrlFetchError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert str(excinfo.value) == "could not be fetched (HTTP 451)."


def test_a_direct_challenge_page_is_not_read_as_a_recipe(public_dns: Any) -> None:
    challenge = "<html><head><title>Just a moment...</title></head><body>Checking your browser</body></html>"
    with page_gets(side_effect=[_jina_refusal(), _page(challenge)]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert str(excinfo.value) == f"is blocked by the site's bot-protection challenge page. {_PASTE}"


# PerimeterX (HUMAN) walls, as thekitchn.com serves them (2026-11-08): Jina renders the wall as a
# 200 under "Access to this page has been denied.", with its own CAPTCHA warning; a direct GET gets
# the same page as a 403, which _REFUSING_STATUSES already turns into a refusal. The Jina text is
# the one that slipped through: it was read as a page with no recipe in it.
_PERIMETERX_JINA = (
    "Title: Access to this page has been denied.\n\n"
    "URL Source: https://www.thekitchn.com/french-country-pot-roast-recipe-23847407\n\n"
    "Warning: This page maybe requiring CAPTCHA, please make sure you are authorized to access this page.\n\n"
    "Markdown Content:\n"
    "## Please verify you are a human\n\n"
    "Access to this page has been denied because we believe you are using automation tools to browse the website.\n\n"
    "This may happen as a result of the following:\n\n"
    "*    Javascript is disabled or blocked by an extension (ad blockers for example) \n"
    "*    Your browser does not support cookies \n\n"
    "Please make sure that Javascript and cookies are enabled on your browser and that you are not blocking them "
    "from loading.\n\n"
    "Reference ID: #f1d783db-db8f-11f1-88de-5df1b6d7e854\n"
)

_PERIMETERX_HTML = (
    "<html><head><title>Access to this page has been denied.</title>"
    '<script src="https://captcha.px-cdn.net/PXabc123/captcha.js?a=c&m=0"></script></head>'
    '<body><div id="px-captcha"></div><h1>Please verify you are a human</h1>'
    "<p>Access to this page has been denied because we believe you are using automation tools.</p>"
    "<p>Reference ID: #f1d783db-db8f-11f1-88de-5df1b6d7e854</p></body></html>"
)


def test_a_perimeterx_wall_jina_rendered_is_a_refusal(public_dns: Any) -> None:
    """thekitchn.com, 2026-11-08: the wall came back as a 200 and the job said "no recipes found"."""
    wall = MagicMock(status_code=200, text=_PERIMETERX_JINA)
    wall.raise_for_status.return_value = None
    with page_gets(
        side_effect=[wall, _page("Not Found", status=404)],
    ):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read("https://www.thekitchn.com/french-country-pot-roast-recipe-23847407")
    assert excinfo.value.host == "thekitchn.com"
    assert str(excinfo.value) == f"is blocked by the site's bot-protection challenge page. {_PASTE}"


def test_a_perimeterx_wall_served_as_a_200_is_not_read_as_a_recipe(public_dns: Any) -> None:
    """The same wall fetched directly, should a site ever serve it with a 200."""
    with page_gets(side_effect=[_jina_refusal(), _page(_PERIMETERX_HTML)]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert str(excinfo.value) == f"is blocked by the site's bot-protection challenge page. {_PASTE}"


def test_a_recipe_page_that_mentions_a_captcha_is_still_read(public_dns: Any) -> None:
    """The fingerprint is the wall's title with its reference line, not the word CAPTCHA on its own."""
    article = MagicMock(
        status_code=200,
        headers={},
        raw=urllib3.HTTPResponse(io.BytesIO(b""), preload_content=False),
        text=(
            "Title: French Country Pot Roast\n\nURL Source: https://example.com/pot-roast\n\n"
            "Markdown Content:\n## Ingredients\n* 1 kg beef chuck\n* 2 onions\n\n"
            "## Comments\nPlease verify you are a human to leave a comment.\n"
        ),
    )
    article.raise_for_status.return_value = None
    with page_gets(return_value=article):
        [chunk] = UrlReader("en").read("https://example.com/pot-roast")
    assert "beef chuck" in chunk.text


@pytest.mark.parametrize(
    "url",
    ["http://169.254.169.254/latest/meta-data/", "http://localhost:8000/admin", "file:///etc/passwd"],
)
def test_a_private_address_is_never_fetched_directly(url: str) -> None:
    with page_gets(side_effect=[_jina_refusal()]) as mock_get:
        with pytest.raises(UrlFetchError):
            UrlReader("en").read(url)
    assert mock_get.call_count == 1  # Jina only


def test_a_redirect_to_a_private_address_is_not_followed() -> None:
    hop = _page("", status=302, location="http://10.0.0.5/secrets")
    public = lambda host: host != "10.0.0.5"  # noqa: E731
    with patch("recipeparser.io.readers.guarded_fetch._resolves_to_public", side_effect=public), \
         page_gets(side_effect=[_jina_refusal(), hop]) as mock_get:
        with pytest.raises(UrlFetchError):
            UrlReader("en").read(SOURCE)
    assert mock_get.call_count == 2  # Jina, then the first hop; never 10.0.0.5


def test_a_public_name_that_resolves_to_a_private_address_is_not_public() -> None:
    private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 0))]
    public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=private):
        assert _resolves_to_public("evil.example") is False
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=public + private):
        assert _resolves_to_public("mixed.example") is False
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=public):
        assert _resolves_to_public("example.com") is True
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", side_effect=socket.gaierror()):
        assert _resolves_to_public("nowhere.invalid") is False


@pytest.mark.parametrize(
    "value, words",
    [("PT10M", "10 min"), ("PT1H30M", "1 hr 30 min"), ("PT2H", "2 hr"), ("P1DT0H", "24 hr"), ("PT0M", ""),
     ("about an hour", "about an hour"), (None, "")],
)
def test_iso_durations_read_as_words(value: Any, words: str) -> None:
    assert _duration(value) == words


# ---------------------------------------------------------------------------
# PAGE_FETCH_PROXY: the direct fetch leaves through the owner's home connection
# (2026-11-15). From the VM's Google Cloud address Dotdash Meredith answered 402
# (pay-per-crawl); through the Pi's tinyproxy the same request was served.
# ---------------------------------------------------------------------------

_PROXY = "http://100.70.123.60:8888"


def test_with_no_proxy_set_the_direct_fetch_goes_out_as_before(public_dns: Any, monkeypatch: Any) -> None:
    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    responses = [_jina_refusal(451), _page(_html_with_json_ld(_SERIOUS_EATS_LD))]
    with page_gets(side_effect=responses) as mock_get:
        UrlReader("en").read(SOURCE)
    assert mock_get.call_args_list[1].kwargs.get("proxies") is None


def test_the_direct_fetch_goes_through_the_proxy_and_jina_does_not(public_dns: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    responses = [_jina_refusal(451), _page(_html_with_json_ld(_SERIOUS_EATS_LD))]
    with page_gets(side_effect=responses) as mock_get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text.startswith("# 5-Ingredient Black Bean Soup")
    jina_call, direct_call = mock_get.call_args_list
    assert jina_call.kwargs.get("proxies") is None
    assert direct_call.kwargs["proxies"] == {"http": _PROXY, "https": _PROXY}


def test_every_redirect_hop_goes_through_the_proxy(public_dns: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    hop = _page("", status=301, location="https://www.seriouseats.com/final")
    responses = [_jina_refusal(451), hop, _page(_html_with_json_ld(_SERIOUS_EATS_LD))]
    with page_gets(side_effect=responses) as mock_get:
        UrlReader("en").read(SOURCE)
    assert [c.kwargs["proxies"] for c in mock_get.call_args_list[1:]] == [{"http": _PROXY, "https": _PROXY}] * 2


def test_a_proxy_that_cannot_be_reached_falls_back_to_fetching_without_it(public_dns: Any, monkeypatch: Any) -> None:
    """The Pi offline is no worse than no proxy: the VM fetches the page itself."""
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    responses = [
        _jina_refusal(451),
        requests.exceptions.ProxyError("Unable to connect to proxy"),
        _page(_html_with_json_ld(_SERIOUS_EATS_LD)),
    ]
    with page_gets(side_effect=responses) as mock_get:
        [chunk] = UrlReader("en").read(SOURCE)
    assert chunk.text.startswith("# 5-Ingredient Black Bean Soup")
    assert mock_get.call_args_list[2].kwargs.get("proxies") is None


def test_a_dead_proxy_and_a_refusing_site_still_name_the_site(public_dns: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    responses = [_jina_refusal(451), requests.exceptions.ProxyError("down"), _page("Payment Required", status=402)]
    with page_gets(side_effect=responses):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert str(excinfo.value) == f"refuses automated readers (HTTP 402). {_PASTE}"


def test_a_blank_proxy_setting_is_no_proxy(public_dns: Any, monkeypatch: Any) -> None:
    monkeypatch.setenv("PAGE_FETCH_PROXY", "   ")
    responses = [_jina_refusal(451), _page(_html_with_json_ld(_SERIOUS_EATS_LD))]
    with page_gets(side_effect=responses) as mock_get:
        UrlReader("en").read(SOURCE)
    assert mock_get.call_args_list[1].kwargs.get("proxies") is None


def test_a_cloudflare_challenge_header_is_a_challenge_whatever_the_page_is_titled(public_dns: Any) -> None:
    """Dotdash Meredith's challenge is titled "Simple Page", which the title check never knew."""
    page = _page("<html><head><title>Simple Page</title></head><body></body></html>", status=403)
    page.headers["cf-mitigated"] = "challenge"
    with page_gets(side_effect=[_jina_refusal(451), page]):
        with pytest.raises(SiteRefusedError) as excinfo:
            UrlReader("en").read(SOURCE)
    assert str(excinfo.value) == f"is blocked by the site's bot-protection challenge page. {_PASTE}"


def test_a_challenge_header_on_a_200_is_never_read_as_a_recipe(public_dns: Any) -> None:
    page = _page("<html><head><title>Simple Page</title></head><body><article>Loading</article></body></html>")
    page.headers["cf-mitigated"] = "challenge"
    with page_gets(side_effect=[_jina_refusal(451), page]):
        with pytest.raises(SiteRefusedError):
            UrlReader("en").read(SOURCE)


# ---------------------------------------------------------------------------
# fetch_page_html: the direct fetch on its own, shared with the search look's recipe check (F-866)
# ---------------------------------------------------------------------------


def test_fetch_page_html_returns_the_page_and_uses_the_given_timeout(public_dns: Any, monkeypatch: Any) -> None:
    from recipeparser.io.readers.url import fetch_page_html

    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    html = _html_with_json_ld(_SERIOUS_EATS_LD)
    with page_gets(side_effect=[_page(html)]) as mock_get:
        assert fetch_page_html(SOURCE, 3.0, base_language="en") == html
    call = mock_get.call_args
    assert call.args == (SOURCE,)
    assert call.kwargs["timeout"] == 3.0
    assert "Chrome" in call.kwargs["headers"]["User-Agent"]


def test_fetch_page_html_refuses_a_page_over_10_mb(public_dns: Any, monkeypatch: Any) -> None:
    from recipeparser.io.readers.url import fetch_page_html

    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    huge = _page("x" * 11_000_000)
    with page_gets(side_effect=[huge]):
        with pytest.raises(UrlFetchError) as excinfo:
            fetch_page_html(SOURCE, 3.0, base_language="en")
    assert str(excinfo.value) == "is larger than 10 MB."


def test_fetch_page_html_through_the_proxy_caps_the_connect_timeout(public_dns: Any, monkeypatch: Any) -> None:
    from recipeparser.io.readers.url import fetch_page_html

    monkeypatch.setenv("PAGE_FETCH_PROXY", _PROXY)
    with page_gets(side_effect=[_page("<html></html>")]) as mock_get:
        fetch_page_html(SOURCE, 3.0, base_language="en")
    assert mock_get.call_args.kwargs["timeout"] == (3.0, 3.0)
    assert mock_get.call_args.kwargs["proxies"] == {"http": _PROXY, "https": _PROXY}


def test_fetch_page_html_raises_for_a_refusal_and_an_error_status(public_dns: Any, monkeypatch: Any) -> None:
    from recipeparser.io.readers.url import fetch_page_html

    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    with page_gets(side_effect=[_page("x", status=402)]):
        with pytest.raises(SiteRefusedError):
            fetch_page_html(SOURCE, 3.0, base_language="en")
    with page_gets(side_effect=[_page("x", status=500)]):
        with pytest.raises(UrlFetchError):
            fetch_page_html(SOURCE, 3.0, base_language="en")


# ── shared address space (100.64/10: CGNAT, the tailnet) is not public (Cayenne F-1080) ────────


@pytest.mark.parametrize("address", ["100.70.123.60", "100.99.180.2", "100.100.100.100"])
def test_a_tailnet_address_is_not_public(address: str) -> None:
    from recipeparser.io.readers.guarded_fetch import is_unsafe_fetch_target

    assert is_unsafe_fetch_target(f"http://{address}/") is True
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=answer):
        assert _resolves_to_public("pi.example") is False


def test_a_name_that_resolves_to_the_tailnet_is_refused_before_any_get(monkeypatch: Any) -> None:
    from recipeparser.io.readers.guarded_fetch import page_get

    monkeypatch.delenv("PAGE_FETCH_PROXY", raising=False)
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("100.70.123.60", 0))]
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=answer), \
         page_gets() as get:
        with pytest.raises(UrlFetchError) as excinfo:
            page_get("https://pi.example/a.jpg", timeout=5, base_language="en")
    assert str(excinfo.value) == "is not a public web address."
    get.assert_not_called()


def test_a_public_address_is_still_public() -> None:
    from recipeparser.io.readers.guarded_fetch import is_unsafe_fetch_target

    assert is_unsafe_fetch_target("http://93.184.215.14/") is False
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0))]
    with patch("recipeparser.io.readers.guarded_fetch.socket.getaddrinfo", return_value=answer):
        assert _resolves_to_public("example.com") is True
