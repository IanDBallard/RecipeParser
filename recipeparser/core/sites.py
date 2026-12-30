"""Which listed site a host is on. Pure: no I/O."""
from __future__ import annotations

from collections.abc import Iterable

VIDEO_SOCIAL_HOSTS: frozenset[str] = frozenset(
    {"youtube.com", "tiktok.com", "instagram.com", "pinterest.com", "facebook.com", "x.com", "reddit.com"}
)


def site_of(host: str, sites: Iterable[str]) -> str | None:
    """The site ``host`` belongs to (itself or a subdomain of it), or None."""
    for site in sites:
        if host == site or host.endswith("." + site):
            return site
    return None
