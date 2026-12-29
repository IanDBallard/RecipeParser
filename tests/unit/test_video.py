"""The rules for one video: one form per video, its title, and what may be stored (spec R3, R4, R9)."""
import logging

import pytest

from recipeparser.core.video import StatedVideo, canonical_video, settled_video, video_title

WATCH = "https://www.youtube.com/watch?v=TZaWrYq2IAI"
PAGE = "https://a.test/stew"


@pytest.mark.parametrize("url, want", [
    ("https://youtu.be/TZaWrYq2IAI", WATCH),
    ("http://m.youtube.com/watch?list=PL1&v=TZaWrYq2IAI", WATCH),
    ("https://www.youtube.com/embed/TZaWrYq2IAI?start=TZaWrYq2IAI", WATCH),   # the tester's page
    ("https://www.youtube-nocookie.com/embed/TZaWrYq2IAI?start=90", WATCH + "&t=90"),
    ("https://youtu.be/TZaWrYq2IAI?t=90s", WATCH + "&t=90"),
    ("https://www.youtube.com/shorts/TZaWrYq2IAI", WATCH),
    ("https://www.youtube.com/live/TZaWrYq2IAI", WATCH),
    ("HTTPS://Music.YouTube.com/watch?v=TZaWrYq2IAI", WATCH),
    ("https://vimeo.com/76979871", "https://vimeo.com/76979871"),
    ("https://vimeo.com/76979871/abc123def4", "https://vimeo.com/76979871/abc123def4"),
    ("https://player.vimeo.com/video/76979871?h=abc123def4", "https://vimeo.com/76979871/abc123def4"),
    ("https://player.vimeo.com/video/76979871#t=30s", "https://vimeo.com/76979871#t=30s"),
])
def test_one_form_per_video(url, want):
    assert canonical_video(url) == want


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/embed/videoseries?list=PL1", "https://www.youtube.com/embed/live_stream?channel=UC1",
    "https://www.youtube.com/@kentrollins", "https://www.youtube.com/playlist?list=PL1",
    "https://www.youtube.com/results?search_query=stew", "https://vimeo.com/channels/staffpicks",
    "https://notyoutube.com/watch?v=TZaWrYq2IAI", "https://cdn.test/stew.mp4", "https://[bad/", "",
    "https://youtube.com.evil.test/watch?v=TZaWrYq2IAI", "https://youtube.com@evil.test/watch?v=TZaWrYq2IAI",
    "ftp://youtu.be/TZaWrYq2IAI", "https://youtu.be/TZaWrYq2IA", "https://youtu.be/TZaWrYq2IAI9",
    "https://vimeo.com/76979871/likes",
])
def test_not_a_video(url):
    assert canonical_video(url) is None


@pytest.mark.parametrize("raw, want", [
    ("  Beef \n\t Stew ", "Beef Stew"),
    ("<b>Beef</b> Stew &amp; Dumplings", "Beef Stew & Dumplings"),
    ("&lt;em&gt;Beef&lt;/em&gt; Stew", "Beef Stew"),
    ("Stew < 30 minutes", "Stew < 30 minutes"),
    ("a" * 250, "a" * 200),
    ("a" * 199 + " bcd", "a" * 199),
    ("", None), ("  ", None), ("<br>", None), (None, None), (7, None), (["Stew"], None),
    ("&#" + "1" * 5000 + ";", None),   # more digits than Python will read as a number
])
def test_a_title_is_plain_text(raw, want):
    assert video_title(raw) == want


@pytest.mark.parametrize("address", [
    "https://videos.example/stew?id=1", "HTTP://a.test/v", "https://a.test/my stew.mp4",
    "https://a.test/" + "v" * (2000 - len("https://a.test/")),
])
def test_a_stated_address_and_title_come_back_as_given(address):
    assert settled_video(StatedVideo(address, "Beef Stew"), PAGE) == (address, "Beef Stew")


def test_a_video_with_no_address_of_its_own_is_the_page():
    assert settled_video(StatedVideo(None, "Beef Stew"), PAGE) == (PAGE, "Beef Stew")


@pytest.mark.parametrize("address, page", [
    (None, None),
    ("https:///x", PAGE),
    (None, "https:///x"),
    ("ftp://a.test/v", PAGE),
    ("a.test/v", PAGE),
    (" https://a.test/v", PAGE),
    ("https://a.test:port/v", PAGE),
    ("https://a.test:99999/v", PAGE),
    ("https://[bad/", PAGE),
    ("https://a.test/" + "v" * (2001 - len("https://a.test/")), PAGE),
])
def test_an_address_the_database_would_refuse_is_no_video(address, page, caplog):
    with caplog.at_level(logging.INFO):
        assert settled_video(StatedVideo(address, "Beef Stew"), page) == (None, None)
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "a.test" not in caplog.text and "Beef" not in caplog.text


@pytest.mark.parametrize("title", ["t" * 201, "   ", "\x00"])
def test_a_refused_title_keeps_its_address(title, caplog):
    with caplog.at_level(logging.INFO):
        assert settled_video(StatedVideo(WATCH, title), PAGE) == (WATCH, None)
    assert [r.levelno for r in caplog.records] == [logging.INFO]


def test_characters_the_database_cannot_hold_are_taken_out():
    assert settled_video(StatedVideo(WATCH + "\x00", "Stew\x00"), PAGE) == (WATCH, "Stew")
    assert settled_video(StatedVideo(None, "t" * 200), PAGE + "\x00") == (PAGE, "t" * 200)


def test_no_video_stated_is_no_video():
    assert settled_video(None, PAGE) == (None, None)


@pytest.mark.parametrize("url, want", [
    ("https://vimeo.com/76979871?h=abc123def4", "https://vimeo.com/76979871/abc123def4"),
    ("https://vimeo.com/76979871?h=abc123def4#t=30s", "https://vimeo.com/76979871/abc123def4#t=30s"),
    ("https://vimeo.com/76979871?h=NOT-ONE", "https://vimeo.com/76979871"),
])
def test_an_unlisted_hash_in_the_query_of_vimeo_com(url, want):
    assert canonical_video(url) == want


@pytest.mark.parametrize("url, want", [
    ("https://youtu.be/TZaWrYq2IAI?t=" + "9" * 3000, WATCH),
    ("https://youtu.be/TZaWrYq2IAI?t=1234567890", WATCH),
    ("https://youtu.be/TZaWrYq2IAI?t=123456789", WATCH + "&t=123456789"),
    ("https://vimeo.com/76979871#t=" + "9" * 3000 + "s", "https://vimeo.com/76979871"),
])
def test_an_absurd_start_is_dropped_and_the_video_kept(url, want):
    assert canonical_video(url) == want


def test_an_address_that_cannot_be_parsed_is_logged_without_its_text(caplog):
    with caplog.at_level(logging.INFO):
        assert canonical_video("https://[bad/secret") is None
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "secret" not in caplog.text
