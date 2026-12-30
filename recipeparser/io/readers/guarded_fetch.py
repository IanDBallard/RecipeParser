"""The guarded fetch: the one way a page, a picture or a share link is GET-ed server-side (Cayenne F-1080).

A fetched address is user-submitted, so every hop is checked before it is requested: http(s) only, a
public host, and every address the name resolves to public (``is_unsafe_fetch_target``,
``_resolves_to_public``). ``page_get`` follows redirects by hand, goes through ``PAGE_FETCH_PROXY``
when it is set, caps the body and holds the whole call to a wall-clock budget with the watchdog in
``fetch_watchdog``. ``final_address`` finds where a link ends the same way, without the body.
``resolve_share_link`` follows a share.google link's redirects the same way.
"""

from __future__ import annotations

import http.cookiejar
import io
import ipaddress
import logging
import os
import re
import socket
from typing import Any, Dict, Optional
from urllib.parse import urljoin, urlparse

import requests  # type: ignore[import-untyped]
import urllib3

from recipeparser.io.readers.fetch_watchdog import Watchdog, WatchedAdapter

log = logging.getLogger(__name__)

_MAX_REDIRECTS = 5
_SHARE_LINK_TIMEOUT = 30  # seconds, as the URL reader's

PAGE_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0 Safari/537.36"
)


def page_headers(base_language: str) -> Dict[str, str]:
    """A page fetch's headers: a browser's, asking for the page in ``base_language`` as the cook's own browser would.

    It is that cook's base language (foreign-language recipes D3), so no rule names one.
    """
    return {
        "User-Agent": PAGE_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Accept-Language": base_language,
    }


# An HTTP proxy the page fetches (never Jina's) leave through, e.g. "http://100.70.123.60:8888".
# On the production VM it is the owner's Raspberry Pi on the tailnet, so a page is fetched
# from a home connection: from the VM's Google Cloud address Dotdash Meredith's sites answer
# 402 (pay-per-crawl) to every request (2026-11-15). Unset or blank: no proxy.
PAGE_FETCH_PROXY_ENV = "PAGE_FETCH_PROXY"
_PROXY_CONNECT_TIMEOUT = 10  # seconds: an unreachable proxy is given up on quickly, then skipped


def page_fetch_proxy() -> Optional[str]:
    """The proxy URL page fetches use, or None."""
    value = os.environ.get(PAGE_FETCH_PROXY_ENV, "").strip()
    return value or None


def _is_private_address(addr: "ipaddress.IPv4Address | ipaddress.IPv6Address") -> bool:
    """True for any address that is not a public unicast one.

    ``is_global`` catches what ``is_private`` does not: the shared address space 100.64.0.0/10
    (CGNAT, and the tailnet the page proxy sits on) is neither private nor global (Cayenne F-1080).
    """
    return (
        not addr.is_global
        or addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
    )


def _requested(url: str) -> str:
    """``url`` as requests will send it, which is the address to check.

    ``urlparse`` and requests can read one text as two hosts: in ``http://10.0.0.1\\@public.example/``
    the first sees public.example and the second asks 10.0.0.1. Raises ValueError for an address
    requests refuses, or one the two still read differently.
    """
    requested = requests.Request("GET", url).prepare().url or ""
    if urlparse(requested).hostname != (urllib3.util.parse_url(requested).host or "").strip("[]").lower():
        raise ValueError(f"ambiguous address: {requested!r}")
    return requested


def _requested_host(url: str) -> str:
    """The host requests will ask for ``url``; "" when there is none."""
    return (urlparse(_requested(url)).hostname or "").rstrip(".")


def _check_peer(address: str) -> None:
    """Refuse a connection that reached an address which is not public."""
    from recipeparser.exceptions import UrlFetchError

    if _is_private_address(ipaddress.ip_address(address.split("%")[0])):
        raise UrlFetchError("is not a public web address.")


def is_unsafe_fetch_target(url: str) -> bool:
    """True when ``url`` must not be GET-ed server-side.

    A recipe URL is user-submitted and fetched server-side, so it is exactly
    the shape of an SSRF vector: refuse anything that is not a plain http(s)
    request to a public host, before the GET. No DNS resolution is performed
    here — a hostname that only resolves to a private address is not caught,
    but a bare IP literal (the common probe, e.g. the cloud metadata address)
    and the obvious hostnames are. ``_resolves_to_public`` adds the DNS check
    for the reader's direct fetch, whose whole body becomes recipe text.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return True
    if not parsed.hostname:
        return True
    try:
        host = _requested_host(url)
    except (ValueError, requests.RequestException, urllib3.exceptions.HTTPError):
        return True
    if not host:
        return True
    if host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return _is_private_address(addr)


def _resolves_to_public(host: str) -> bool:
    """True when every address ``host`` resolves to is public; False if it does not resolve.

    Checked before each hop. requests resolves the name again when it connects,
    so a rebinding DNS server can answer that lookup differently: ``_check_peer``
    checks the address a direct connection reached, and the page proxy refuses
    private addresses itself.
    """
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError, OSError):
        return False
    addrs = {str(info[4][0]) for info in infos}
    try:
        return bool(addrs) and not any(_is_private_address(ipaddress.ip_address(a.split("%")[0])) for a in addrs)
    except ValueError:
        return False


def _is_google(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in ("share.google", "google.com") or host.endswith(".google.com")


def resolve_share_link(url: str, *, base_language: str, timeout: float = _SHARE_LINK_TIMEOUT) -> str:
    """The page a share.google link points to; any other link, or one that leads nowhere usable, as given.

    Android's Google app shares a page as ``https://share.google/<code>``. Jina reads the page
    through it, but the recipe would then name share.google as its source. Google's own redirects
    are followed by hand, each hop checked as the direct fetch's are; the page itself is not fetched.
    """
    if (urlparse(url).hostname or "").lower() != "share.google":
        return url
    target = url
    try:
        for _ in range(_MAX_REDIRECTS):
            if is_unsafe_fetch_target(target):
                break
            if not _is_google(target):
                return target
            if not _resolves_to_public(_requested_host(target)):
                break
            response = requests.get(
                target, headers=page_headers(base_language), timeout=timeout, allow_redirects=False
            )
            location = response.headers.get("location")
            if not location:
                break
            target = urljoin(target, location)
    except (requests.RequestException, ValueError) as exc:
        log.warning("UrlReader: following %s failed: %r", url, exc)
    log.warning("UrlReader: %s led to no page (last: %s) — keeping the share link.", url, target)
    return url


def page_get(
    url: str,
    *,
    timeout: float,
    max_bytes: Optional[int] = None,
    total: Optional[float] = None,
    base_language: str,
) -> requests.Response:
    """One guarded GET of a page, with its body read; the one place a page is fetched (Cayenne F-1080).

    ``timeout`` bounds the connect and each read. ``total`` bounds the whole call, wall clock (three
    read timeouts when None): the proxied attempt, the direct fallback, every redirect hop, the
    headers and the body. It is checked before each hop and between reads of the body, and at the
    deadline a watchdog shuts every socket the call has opened, so a reply sent a byte at a time,
    headers or body, ends the call then with "did not respond in time."; a connection that finishes
    connecting after the deadline is shut as it does. The only wait it cannot cut short is a name
    lookup or a TCP connect already in progress at the deadline (``getaddrinfo`` cannot be interrupted,
    and a socket being connected has nothing yet to shut); the connect timeout caps each, and the call
    ends as soon as it does. With ``PAGE_FETCH_PROXY`` set the GET goes through that proxy; a
    proxy that cannot be reached (or cannot open the tunnel) is skipped and the page is fetched
    without it, so the proxy being down is never worse than no proxy.

    Redirects are followed by hand, at most ``_MAX_REDIRECTS``, so every hop passes the private-address
    checks the first does. The body is streamed; with ``max_bytes`` a body past it is refused. The
    response is returned whatever its status, its content read and its connection closed: checking
    the status, the content type and the body is the caller's job.

    The page is asked for in ``base_language`` (``page_headers``), that of the cook it is fetched for.

    Raises ``UrlFetchError`` (not a public web address, a timeout or the budget spent, a network
    failure, a body past ``max_bytes``, too many redirects).
    """
    return _guarded_get(
        url, timeout=timeout, max_bytes=max_bytes, total=total, base_language=base_language, read_body=True
    )


def final_address(url: str, *, base_language: str, timeout: float = 15, total: float = 30) -> str:
    """The address ``url`` ends at: that of the page that answered without redirecting, whatever its status.

    Fetched as ``page_get`` fetches a page, with the same checks, budget and proxy, but the page's body
    is not downloaded. Raises ``UrlFetchError`` when no page answered: an address that is not public, a
    timeout or the budget spent, a network failure, too many redirects.
    """
    response = _guarded_get(
        url, timeout=timeout, max_bytes=None, total=total, base_language=base_language, read_body=False
    )
    return str(response.url)


class _Session(requests.Session):
    """A session that prepares no redirect of its own, since ``_page_get`` follows them.

    requests does so even with ``allow_redirects=False``: it reads the redirect's whole body, however large,
    and raises UnicodeDecodeError for a Location that holds a raw byte.
    """

    def get_redirect_target(self, resp: requests.Response) -> None:
        return None


_RAW_BYTE = re.compile(r"[\x80-\xff]")


def _location(response: requests.Response) -> Optional[str]:
    """Where a redirect leads, or None for any other answer.

    A header's text holds one character for each byte sent, so one past ASCII ("/caf\\xe9", as some old sites
    send) is the byte to ask for: it is percent-encoded, as a browser does.
    """
    if response.status_code not in (301, 302, 303, 307, 308):
        return None
    return _RAW_BYTE.sub(lambda byte: f"%{ord(byte[0]):02X}", response.headers.get("location") or "") or None


def _guarded_get(
    url: str,
    *,
    timeout: float,
    max_bytes: Optional[int],
    total: Optional[float],
    base_language: str,
    read_body: bool,
) -> requests.Response:
    """``page_get``'s session, deadline and proxy-then-direct attempts; the body is read only with ``read_body``."""
    headers = page_headers(base_language)
    watch = Watchdog(3 * timeout if total is None else total)
    try:
        with _Session() as session:
            # No cookie is kept or sent: a cookie one hop sets is not sent to the next, nor to the
            # direct fallback, as when every hop was its own requests.get.
            session.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
            adapter = WatchedAdapter(watch, _check_peer)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            proxy = page_fetch_proxy()
            if proxy:
                try:
                    return _page_get(session, url, proxy, timeout, max_bytes, watch, headers, read_body)
                except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
                    log.warning("UrlReader: page proxy %s failed (%r) — fetching %s without it.", proxy, exc, url)
            return _page_get(session, url, None, timeout, max_bytes, watch, headers, read_body)
    finally:
        watch.stop()


def _page_get(
    session: requests.Session,
    url: str,
    proxy: Optional[str],
    timeout_s: float,
    max_bytes: Optional[int],
    watch: Watchdog,
    headers: Dict[str, str],
    read_body: bool,
) -> requests.Response:
    """``_guarded_get``'s hop loop on ``session``, through ``proxy`` when one is given, by ``watch``'s deadline.

    With a proxy, a ProxyError or a connect timeout propagates for ``_guarded_get`` to retry without it,
    unless the budget is spent.
    """
    from recipeparser.exceptions import UrlFetchError

    proxies = {"http": proxy, "https": proxy} if proxy else None
    timeout: Any = (min(_PROXY_CONNECT_TIMEOUT, timeout_s), timeout_s) if proxy else timeout_s
    for _ in range(_MAX_REDIRECTS + 1):
        watch.check()
        try:
            # A hop's address that does not parse ("http://[bad/x") is not a public web address either.
            public = not is_unsafe_fetch_target(url) and _resolves_to_public(_requested_host(url))
        except (ValueError, requests.RequestException, urllib3.exceptions.HTTPError):
            public = False
        if not public:
            raise UrlFetchError("is not a public web address.")
        response = None
        try:
            response = session.get(
                url, headers=headers, timeout=timeout, allow_redirects=False, proxies=proxies, stream=True
            )
            location = _location(response)
            if location:
                try:
                    url = urljoin(url, location)
                except ValueError as exc:
                    raise UrlFetchError("is not a public web address.") from exc
                continue
            if read_body:
                _read_body(response, max_bytes, watch)
            else:
                watch.check()  # a socket the watchdog shut may end the headers as if they were whole
            return response
        except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
            watch.check()  # a socket the watchdog shut: the budget is spent, not the proxy down
            if proxy:
                raise
            if isinstance(exc, requests.Timeout):
                raise UrlFetchError("did not respond in time.", kind="timed_out") from exc
            raise UrlFetchError(f"could not be fetched: {exc}") from exc
        except requests.Timeout as exc:
            raise UrlFetchError("did not respond in time.", kind="timed_out") from exc
        except requests.RequestException as exc:
            watch.check()
            raise UrlFetchError(f"could not be fetched: {exc}") from exc
        finally:
            if response is not None:
                response.close()
    raise UrlFetchError("redirected too many times.")


_BODY_READ_BYTES = 65536


def _read_body(response: requests.Response, max_bytes: Optional[int], watch: Watchdog) -> None:
    """Read the streamed body into ``response`` by ``watch``'s deadline, refused past ``max_bytes``.

    Each read takes what has arrived (``read1``), at most one read timeout, so a body fed a byte at a
    time cannot hold the call past its budget, as a read that waits to fill its chunk would. The body
    is read as sent and its content-encoding undone afterwards, in memory: urllib3's decoder keeps
    reading while what arrives decodes to nothing, which would let a crafted body do the same.
    """
    from recipeparser.exceptions import UrlFetchError

    sent = bytearray()
    try:
        while True:
            watch.check()
            chunk = response.raw.read1(_BODY_READ_BYTES, decode_content=False)
            if not chunk:
                break
            sent.extend(chunk)
            if max_bytes is not None and len(sent) > max_bytes:
                raise UrlFetchError(f"is larger than {max_bytes // 1_000_000} MB.", kind="too_large")
        watch.check()  # a socket the watchdog shut may end a body with no length as if it were whole
        body = _decoded(bytes(sent), response.headers.get("content-encoding"), max_bytes)
    except urllib3.exceptions.ReadTimeoutError as exc:
        raise UrlFetchError("did not respond in time.", kind="timed_out") from exc
    except urllib3.exceptions.HTTPError as exc:
        watch.check()
        raise UrlFetchError(f"could not be fetched: {exc}") from exc
    response._content = body  # the stream is spent; what was read is the content
    response._content_consumed = True


def _decoded(sent: bytes, encoding: Optional[str], max_bytes: Optional[int]) -> bytes:
    """``sent`` with its content-encoding undone by urllib3's decoders, refused once past ``max_bytes``."""
    from recipeparser.exceptions import UrlFetchError

    if not encoding or encoding.strip().lower() == "identity":
        return sent
    stream = urllib3.HTTPResponse(
        io.BytesIO(sent), headers={"content-encoding": encoding}, preload_content=False, decode_content=True
    )
    body = bytearray()
    while chunk := stream.read(_BODY_READ_BYTES):
        body.extend(chunk)
        if max_bytes is not None and len(body) > max_bytes:
            raise UrlFetchError(f"is larger than {max_bytes // 1_000_000} MB.", kind="too_large")
    return bytes(body)
