"""The author's own links in a social post, and which one leads to the recipe: rules 1 to 4 of
docs/superpowers/specs/2026-12-29-social-post-links-design.md. Pure: it is given text and addresses, and
fetches nothing. The text is written by strangers, so no pattern takes more than linear time and no address raises.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, Iterator, List, Literal, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import SplitResult, parse_qs, quote, unquote, urlsplit

from recipeparser import config
from recipeparser.core.citation import clean_source_url, host_of
from recipeparser.core.post_recipe import ADDRESS, telling_words, without_addresses, words_in_post, written
from recipeparser.core.sites import VIDEO_SOCIAL_HOSTS, site_of
from recipeparser.shopping_words import same_word

Platform = Literal["instagram", "facebook", "youtube", "pinterest", "tiktok"]


class AuthorText(NamedTuple):
    title: str
    text: str


class PostLink(NamedTuple):
    address: str
    before: str  # at most eight words, never past the link before it
    reached: bool = True  # False: it never got there, and must not be read


class PostLinks(NamedTuple):
    """The links one may be chosen from, and whether one labelled as the recipe is not among them."""

    links: List[PostLink]
    label_lost: bool = False


_PLATFORMS: Dict[str, Platform] = {
    "instagram.com": "instagram",
    "facebook.com": "facebook",
    "fb.watch": "facebook",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "pinterest.com": "pinterest",
    "pin.it": "pinterest",
    "tiktok.com": "tiktok",
}

# Rule 3's sites, beside VIDEO_SOCIAL_HOSTS, which AI search shares.
_LEFT_OUT = VIDEO_SOCIAL_HOSTS | frozenset(
    # Social
    "youtu.be pin.it fb.watch fb.com fb.me threads.net threads.com twitter.com snapchat.com whatsapp.com wa.me "
    "t.me discord.gg discord.com linkedin.com "
    # Video
    "vimeo.com dailymotion.com twitch.tv "
    # Link in bio
    "linktr.ee beacons.ai bio.link lnk.bio linkin.bio stan.store campsite.bio taplink.cc msha.ke hoo.be solo.to "
    "allmylinks.com linkpop.com snipfeed.co "
    # Shops
    "amzn.to a.co etsy.com payhip.com gumroad.com ko-fi.com patreon.com walmart.com target.com shopify.com "
    "myshopify.com liketk.it shopltk.com ltk.app".split()
)
_SHOP_PATHS = ("/shop/", "/store/")
# A shortener is followed; an end on one is its own page (a warning, a dead link), not the link's.
_SHORTENERS = frozenset(
    "bit.ly tinyurl.com t.co ow.ly buff.ly is.gd rb.gy cutt.ly shorturl.at goo.gl rebrand.ly tiny.cc s.id "
    "bl.ink".split()
)
# Sites with an address of their own in each country: amazon.com, amazon.de, amazon.co.uk, amazon.com.au.
_COUNTRY_SITE = re.compile(r"(?:^|\.)(amazon|ebay|pinterest)\.(?:com|[a-z]{2}|com?\.[a-z]{2})\Z")

# "Recipe" in the importer's languages, without accents.
_RECIPE_WORDS = frozenset({"recipe", "receta", "rezept", "recette", "ricetta", "receita", "recept"})
_NOT_THIS_RECIPE = frozenset({"more", "other", "also", "related"})

_MAX_ADDRESS = 2000  # characters; a longer one is no link
_MAX_TITLE_WORDS = 100  # compared with each link; a caption of one long line is all title

_INSTAGRAM_WRAP = re.compile(r'[^\n]*? on Instagram: "')
# The likes, the views and the date, each on a line of its own with a blank line between.
_YOUTUBE_COUNTS = re.compile(
    r"^[\d.,]+[KMB]?[ \t]+Likes?[ \t]*\n\s*[\d.,]+[KMB]?[ \t]+Views?[ \t]*\n\s*[^\s][^\n]*$", re.MULTILINE
)
_HEADING = re.compile(r"^#{1,6}[ \t]+([^\n]*)$", re.MULTILINE)
_TIKTOK_BY_LINE = re.compile(r"By [^\n]*\n\n")

_RUN_TOGETHER = re.compile(r"(?<!=)(?=https?://)", re.IGNORECASE)
# What a locked Patreon post says in place of its text, on a creator's own domain too. "Join for free" is no sign:
# every page there has that button.
_PATREON_LOCK = re.compile(r"^To access this whole post, join Patreon\b", re.MULTILINE)
_TRAILING = ".,;:!?'\"*"
_ENDS_AN_ADDRESS = re.compile(r"[\s\"“”<>()\[\]{}]")
_WORD = re.compile(r"\w+(?:['’]\w+)*")
_ENDS_IN_A_HASHTAG = re.compile(r"#\w+\W*\Z")


def platform_of(url: str) -> Optional[Platform]:
    """Rule 1: the platform whose post ``url`` may be, or None for every other address."""
    host = _host(url)
    if _country_site(host) == "pinterest":
        return "pinterest"
    site = site_of(host, _PLATFORMS)
    return _PLATFORMS[site] if site else None


# --- Rule 2: the author's own text ---


def author_text(platform: Platform, raw: str) -> Optional[AuthorText]:
    """The author's part of a page's text as it was read, before ``html_to_text``; None when its place was not found.

    A pin's place is not in that text but in the page's own facts: see ``pin_text``.
    """
    if platform == "youtube":
        return _youtube_text(raw)
    if platform == "tiktok":
        by_line = _TIKTOK_BY_LINE.match(raw)
        return _caption(raw[by_line.end():] if by_line else raw)
    if platform == "pinterest":
        return None
    opening = "Title: "
    end = raw.find("\nURL Source:")
    if not raw.startswith(opening) or end == -1:
        return None
    caption = raw[len(opening):end].strip()
    wrap = _INSTAGRAM_WRAP.match(caption) if platform == "instagram" else None
    return _caption(caption[wrap.end():].removesuffix('"') if wrap else caption)


def pin_text(og_title: Optional[str], pin_source: Optional[str]) -> Optional[AuthorText]:
    """A pin's title, and the title with the pin's source address under it; None when the page states neither."""
    title = (og_title or "").strip()
    # A bracket or quote would end the address where the text is read for links.
    source = _ENDS_AN_ADDRESS.sub(lambda m: quote(m[0]), (pin_source or "").strip())
    if not title and not source:
        return None
    return AuthorText(title, "\n".join(part for part in (title, source) if part))


def _caption(text: str) -> AuthorText:
    text = text.strip()
    return AuthorText(_one_line(without_addresses(text.split("\n", 1)[0])), text)


def _youtube_text(raw: str) -> Optional[AuthorText]:
    """The full description under the video's title. Comments stand before it, so the last line of counts is its."""
    counts = None
    for counts in _YOUTUBE_COUNTS.finditer(raw):
        pass
    if counts is None:
        return None
    page = "\n" + raw[:counts.start()]
    heading = page.rfind("\n## ")
    as_written = page[heading + 4:].split("\n", 1)[0].strip() if heading != -1 else ""
    if not as_written:
        return None
    # Jina writes a title's hashtags as links, "[\\#soup](https://…)"; below the description they may be plain.
    title = _one_line(without_addresses(as_written).replace("\\#", "#"))
    headings = _HEADING.finditer(raw, counts.end())
    repeated = next((h.start() for h in headings if h[1].strip() and h[1].strip() in (as_written, title)), -1)
    more = raw.find("...more", counts.end())
    ends = [end for end in (more, repeated) if end != -1]
    if not ends:
        return None  # what follows may be anyone's
    description = raw[counts.end():min(ends)]
    if min(ends) == more and not description[-1:].isspace():
        description += "..."  # the dots may be those of an address cut short
    return AuthorText(title, description.strip())


# --- Rule 3: the links, and those left out ---


def post_links(text: str) -> PostLinks:
    """The links of the author's text that may lead to a recipe, each address once, the first ten."""
    kept: Dict[str, PostLink] = {}
    label_lost = False
    for address, before in _links(text):
        if address is None or _is_left_out(address):
            label_lost = label_lost or _is_stated(before)
        else:
            _keep(kept, PostLink(address, before))
    links = list(kept.values())
    followed, rest = links[:config.POST_LINKS_MAX], links[config.POST_LINKS_MAX:]
    return PostLinks(followed, label_lost or any(_is_stated(link.before) for link in rest))


def settled(found: PostLinks, ends: Sequence[Optional[str]]) -> PostLinks:
    """The links under the addresses they ended at (None: it never got there), rule 3 applied again.

    One that never got there stays under the address the author wrote, and so does one that ended on a shortener's
    own page or at an address too long to be a recipe's source.
    """
    kept: Dict[str, PostLink] = {}
    label_lost = found.label_lost
    for link, end in zip(found.links, map(_past_sign_in, ends), strict=True):
        if end is None or len(end) > _MAX_ADDRESS or site_of(_host(end), _SHORTENERS):
            link = link._replace(reached=False)
        else:
            link = link._replace(address=end)
        if _is_left_out(link.address):
            label_lost = label_lost or _is_stated(link.before)
        else:
            _keep(kept, link)
    return PostLinks(list(kept.values()), label_lost)


def _past_sign_in(end: Optional[str]) -> Optional[str]:
    """Where Patreon's sign-in hop leads: a page on a creator's own domain sends every new visitor through it, and
    it turns the importer away. A creator's home page, which is no recipe, stays Patreon's. Any other end as given."""
    split = _split(end) if end else None
    if end is None or split is None or split.path != "/login-sync-domains" or not site_of(_host(end), ("patreon.com",)):
        return end
    leads_to = ADDRESS.match(parse_qs(split.query).get("ru", [""])[0])
    page = _split(leads_to[0]) if leads_to else None
    return leads_to[0] if leads_to and page and page.path.strip("/") else end


def is_members_only(raw: str) -> bool:
    """Whether a page's text as it was read is a Patreon post that shows its whole text to members only."""
    return _PATREON_LOCK.search(raw) is not None


def _keep(kept: Dict[str, PostLink], link: PostLink) -> None:
    """Add ``link``, or give what it knows to the one already kept at its address."""
    key = _key(link.address)
    first = kept.setdefault(key, link)
    if link.reached and not first.reached:  # the address did answer, for another link
        first = first._replace(address=link.address, reached=True)
    # A hashtag does not take the place of a label in words, which must be known if the link is dropped later.
    if _is_stated(link.before) or (_is_labelled(link.before) and not _is_stated(first.before)):
        first = first._replace(before=link.before)
    kept[key] = first


def _key(address: str) -> str:
    return clean_source_url(address) or address


def _links(text: str) -> Iterator[Tuple[Optional[str], str]]:
    """Every address of the text (None: it was cut short, or leads to no web address), with the words before it."""
    since_last: List[str] = []
    for words, address in written(text):
        since_last.append(words)
        if address is None:
            continue
        before = _last_words(" ".join(since_last))
        since_last = []
        for part in _parts(address):
            yield _whole_address(part), before
            before = ""


def _parts(address: str) -> List[str]:
    """The addresses run together in one, each out of YouTube's redirect; "" for a redirect to no web address."""
    return [
        part for outer in _RUN_TOGETHER.split(address) if outer
        for part in [part for part in _RUN_TOGETHER.split(_unwrapped(outer)) if part] or [""]
    ]


def _unwrapped(address: str) -> str:
    """Where YouTube's redirect address leads, "" when that is no web address; any other address as given."""
    split = _split(address)
    if split is None or split.path != "/redirect" or site_of(_host(address), ("youtube.com",)) is None:
        return address
    leads_to = parse_qs(split.query).get("q")
    if leads_to is None:
        return address
    # Decoded, it may hold anything: only what would be an address in the text is one.
    match = ADDRESS.match(leads_to[0])
    return match[0] if match else ""


def _whole_address(part: str) -> Optional[str]:
    """The address without the signs that end its sentence; None when there is none, or it was cut short."""
    address = part.rstrip(_TRAILING)
    if "…" in part or "..." in part[len(address):] or "...(" in part:
        return None
    return address or None


def _last_words(text: str) -> str:
    starts = [match.start() for match in _WORD.finditer(text)]
    if len(starts) > config.POST_WORDS_BEFORE_LINK:
        text = text[starts[-config.POST_WORDS_BEFORE_LINK]:]
    return _one_line(text)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _is_left_out(address: str) -> bool:
    """Rule 3: a social or video site, a link-in-bio page, a shop, a site's home page, or no address at all."""
    split = _split(_key(address))
    host = _host(address)
    if split is None or not host or site_of(host, _LEFT_OUT) or _country_site(host):
        return True
    path = split.path.lower().rstrip("/") + "/"
    return path.startswith(_SHOP_PATHS) or (path == "/" and not split.query)


def _split(address: str) -> Optional[SplitResult]:
    if len(address) > _MAX_ADDRESS:
        return None
    try:
        return urlsplit(address)
    except ValueError:
        return None


def _host(address: str) -> str:
    """The address's host, or "" when it has none that can be read."""
    split = _split(address)
    return host_of(address).rstrip(".") if split is not None and split.hostname else ""


def _country_site(host: str) -> Optional[str]:
    match = _COUNTRY_SITE.search(host)
    return match[1] if match else None


# --- Rule 4: which link ---


def choose(found: PostLinks, title: str) -> Optional[PostLink]:
    """The one link labelled as the recipe, else a lone link, else the one that shares the most words with the title.

    None when the link labelled as the recipe was dropped: the label says that the others are not it.
    """
    links = found.links
    labelled = [link for link in links if _is_labelled(link.before)]
    if len(labelled) == 1:
        return labelled[0]
    if found.label_lost and not labelled:
        return None
    if len(links) <= 1:
        return links[0] if links else None
    telling = telling_words(title)[:_MAX_TITLE_WORDS]
    shared = [_shared_words(link, telling) for link in links]
    most = max(shared)
    return links[shared.index(most)] if most and shared.count(most) == 1 else None


def _is_labelled(before: str) -> bool:
    words = words_in_post(before)
    return bool(words) and words[-1] in _RECIPE_WORDS and _NOT_THIS_RECIPE.isdisjoint(words)


def _is_stated(before: str) -> bool:
    """A label in the author's own words. Dropped with its link, a mere #recipe says nothing of the other links."""
    return _is_labelled(before) and not _ENDS_IN_A_HASHTAG.search(unicodedata.normalize("NFKC", before))


def _shared_words(link: PostLink, telling: Sequence[str]) -> int:
    split = _split(link.address)
    path = unquote(split.path) if split else ""
    words = set(words_in_post(f"{_host(link.address)} {path} {link.before}"))
    return sum(any(same_word(word, other) for other in words) for word in telling)
