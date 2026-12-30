"""The author's own links in a social post, and which one leads to the recipe: rules 1 to 4 of
docs/superpowers/specs/2026-12-29-social-post-links-design.md. Pure: it is given text and addresses, and
fetches nothing. The text is written by strangers, so no pattern takes more than linear time and no address raises.
"""
from __future__ import annotations

import re
from itertools import islice
from typing import Dict, Iterable, Iterator, List, Literal, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import SplitResult, parse_qs, quote, unquote, urlsplit

from recipeparser import config
from recipeparser.core.citation import clean_source_url, host_of
from recipeparser.core.markdown_links import links as markdown_links
from recipeparser.core.post_recipe import ADDRESS, telling_words, without_addresses, words_in_post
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
_YOUTUBE_COUNTS = re.compile(
    r"^[\d.,]+[KMB]?[ \t]+Likes?[ \t]+[\d.,]+[KMB]?[ \t]+Views?[ \t]+[^\s][^\n]*$", re.MULTILINE
)
_TIKTOK_BY_LINE = re.compile(r"By [^\n]*\n\n")

_RUN_TOGETHER = re.compile(r"(?<!=)(?=https?://)", re.IGNORECASE)
_TRAILING = ".,;:!?'\"*"
_ENDS_AN_ADDRESS = re.compile(r"[\s\"“”<>()\[\]{}]")
_ADDRESS_LABEL = re.compile(r"(?:https?://|www\.)\S*|[\w-]+(?:\.[\w-]+)+(?:/\S*|\.*|…)", re.IGNORECASE)
_WORD = re.compile(r"\w+(?:['’]\w+)*")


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
    title = page[heading + 4:].split("\n", 1)[0].strip() if heading != -1 else ""
    if not title:
        return None
    repeated = re.compile(rf"^#{{1,6}}[ \t]+{re.escape(title)}[ \t]*$", re.MULTILINE).search(raw, counts.end())
    ends = [end for end in (raw.find("...more", counts.end()), repeated.start() if repeated else -1) if end != -1]
    if not ends:
        return None  # what follows may be anyone's
    return AuthorText(title, raw[counts.end():min(ends)].strip())


# --- Rule 3: the links, and those left out ---


def post_links(text: str) -> List[PostLink]:
    """The links of the author's text that may lead to a recipe, each address once, the first ten."""
    once = (link for link in _each_once(_links(text)) if not _is_left_out(link.address))
    return list(islice(once, config.POST_LINKS_MAX))


def settled(links: Sequence[PostLink], ends: Sequence[Optional[str]]) -> List[PostLink]:
    """The links under the addresses they ended at (None: it never got there), rule 3 applied again.

    One that never got there, or ended on a shortener's own page, stays under the address the author wrote.
    """
    at_ends = [
        link._replace(reached=False) if end is None or site_of(_host(end), _SHORTENERS) else link._replace(address=end)
        for link, end in zip(links, ends, strict=True)
    ]
    kept: Dict[str, PostLink] = {}
    for link in at_ends:
        if _is_left_out(link.address):
            continue
        first = kept.setdefault(_key(link.address), link)
        if link.reached and not first.reached:  # the address did answer, for another link
            kept[_key(link.address)] = first._replace(address=link.address, reached=True)
    return list(kept.values())


def _each_once(links: Iterable[PostLink]) -> Iterator[PostLink]:
    seen = set()
    for link in links:
        key = _key(link.address)
        if key not in seen:
            seen.add(key)
            yield link


def _key(address: str) -> str:
    return clean_source_url(address) or address


def _links(text: str) -> Iterator[PostLink]:
    """Every address of the text that was not cut short, with the words before it."""
    since_last: List[str] = []
    for words, written in _written(text):
        since_last.append(words)
        if written is None:
            continue
        before = _last_words(" ".join(since_last))
        since_last = []
        for part in _parts(written):
            address = _whole_address(part)
            if address is not None:
                yield PostLink(address, before)
            before = ""


def _written(text: str) -> Iterator[Tuple[str, Optional[str]]]:
    """The text in order, as words and the address written after them, if any. A picture's own address is no link."""
    pos = 0
    for link in markdown_links(text):
        # The label starts at the innermost bracket: a stray "[" far before it must not swallow what stands between.
        opened = text.rindex("[", link.start, link.start + 1 + len(link.label))
        yield from _bare(text[pos:opened])
        pos = link.end
        if text[max(opened - 1, 0):opened] == "!":
            continue
        label = text[opened + 1:link.start + 1 + len(link.label)].strip()
        target = ADDRESS.match(link.target.strip())
        yield "" if _ADDRESS_LABEL.fullmatch(label) else without_addresses(label), target[0] if target else None
    yield from _bare(text[pos:])


def _bare(text: str) -> Iterator[Tuple[str, Optional[str]]]:
    pos = 0
    for match in ADDRESS.finditer(text):
        yield text[pos:match.start()], match[0]
        pos = match.end()
    yield text[pos:], None


def _parts(written: str) -> List[str]:
    """The addresses run together in one, each out of YouTube's redirect."""
    return [
        part for outer in _RUN_TOGETHER.split(written) if outer
        for part in _RUN_TOGETHER.split(_unwrapped(outer)) if part
    ]


def _unwrapped(address: str) -> str:
    """Where YouTube's redirect address leads; any other address as given."""
    split = _split(address)
    if split is None or split.path != "/redirect" or site_of(_host(address), ("youtube.com",)) is None:
        return address
    return parse_qs(split.query).get("q", [address])[0]


def _whole_address(part: str) -> Optional[str]:
    """The address without the signs that end its sentence; None when it was cut short."""
    address = part.rstrip(_TRAILING)
    if "…" in part or "..." in part[len(address):]:
        return None
    return address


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


def choose(links: Sequence[PostLink], title: str) -> Optional[PostLink]:
    """The one link labelled as the recipe, else a lone link, else the one that shares the most words with the title."""
    labelled = [link for link in links if _is_labelled(link.before)]
    if len(labelled) == 1:
        return labelled[0]
    if len(links) <= 1:
        return links[0] if links else None
    telling = telling_words(title)[:_MAX_TITLE_WORDS]
    shared = [_shared_words(link, telling) for link in links]
    most = max(shared)
    return links[shared.index(most)] if most and shared.count(most) == 1 else None


def _is_labelled(before: str) -> bool:
    words = words_in_post(before)
    return bool(words) and words[-1] in _RECIPE_WORDS and _NOT_THIS_RECIPE.isdisjoint(words)


def _shared_words(link: PostLink, telling: Sequence[str]) -> int:
    split = _split(link.address)
    path = unquote(split.path) if split else ""
    words = set(words_in_post(f"{_host(link.address)} {path} {link.before}"))
    return sum(any(same_word(word, other) for other in words) for word in telling)
