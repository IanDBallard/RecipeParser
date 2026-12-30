from recipeparser.core.sites import VIDEO_SOCIAL_HOSTS, site_of


def test_site_of_takes_the_site_and_its_subdomains_only() -> None:
    assert site_of("m.youtube.com", VIDEO_SOCIAL_HOSTS) == "youtube.com"
    assert site_of("tiktok.com", VIDEO_SOCIAL_HOSTS) == "tiktok.com"
    assert site_of("nottiktok.com", VIDEO_SOCIAL_HOSTS) is None
