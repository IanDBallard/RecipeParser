"""page_pictures: one chooser of a page's pictures, with sizes of one picture folded (Cayenne F-1080)."""
from recipeparser.adapters.page_fetch import page_pictures
from recipeparser.io.readers.url import PageMeta

_UP = "https://leavenfoods.com/wp-content/uploads/2024/05/"


def test_fold_leavenfoods():
    sizes = [
        "IMG_6726-150x150.jpeg",
        "IMG_6726-768x1024.jpeg",
        "IMG_6726-scaled.jpeg",
        "IMG_6726-scaled-225x225.jpeg",
        "IMG_6726-scaled-260x195.jpeg",
        "IMG_6726-scaled-320x180.jpeg",
    ]
    meta = PageMeta(None, None, tuple(_UP + s for s in sizes))
    assert page_pictures(meta, "", limit=8) == [_UP + "IMG_6726-scaled.jpeg"]


def test_fold_without_scaled_keeps_the_largest_size_at_first_position():
    meta = PageMeta(
        "https://x.test/a-100x100.jpg",
        None,
        ("https://x.test/b.jpg", "https://x.test/a-300x200.jpg", "https://x.test/a-150x150.jpg"),
    )
    assert page_pictures(meta, "", limit=8) == ["https://x.test/a-300x200.jpg", "https://x.test/b.jpg"]


def test_import_order_unchanged_without_sizes():
    meta = PageMeta("https://x.test/og.jpg", None, ("https://x.test/og.jpg", "https://x.test/ld.jpg"))
    markdown = "![a](https://x.test/md1.jpg) ![b](https://x.test/md2.jpg)"
    assert page_pictures(meta, markdown, limit=8) == [
        "https://x.test/og.jpg", "https://x.test/ld.jpg", "https://x.test/md1.jpg", "https://x.test/md2.jpg",
    ]


def test_markdown_meta_line_hero_kept():
    meta = PageMeta(None, None)
    markdown = "og:image: https://x.test/hero.jpg\n![Dish](https://x.test/dish.jpg)"
    assert page_pictures(meta, markdown, limit=8) == ["https://x.test/hero.jpg", "https://x.test/dish.jpg"]


def test_alt_logo_dropped_in_extra():
    extra = [("https://x.test/a.png", "Site logo"), ("https://x.test/dish.jpg", "Dish")]
    assert page_pictures(PageMeta(None, None), "", extra, limit=8) == ["https://x.test/dish.jpg"]


def test_limit():
    meta = PageMeta(None, None, tuple(f"https://x.test/p{i}.jpg" for i in range(5)))
    assert page_pictures(meta, "", limit=2) == ["https://x.test/p0.jpg", "https://x.test/p1.jpg"]


def test_fold_keeps_the_original_over_its_thumbnails():
    for urls in (
        ("https://x.test/a.jpg", "https://x.test/a-300x200.jpg"),
        ("https://x.test/a-300x200.jpg", "https://x.test/a.jpg"),
    ):
        assert page_pictures(PageMeta(None, None, urls), "", limit=8) == ["https://x.test/a.jpg"]


def test_fold_keeps_scaled_over_the_bare_original():
    for urls in (
        ("https://x.test/a.jpg", "https://x.test/a-scaled.jpg"),
        ("https://x.test/a-scaled.jpg", "https://x.test/a.jpg"),
    ):
        assert page_pictures(PageMeta(None, None, urls), "", limit=8) == ["https://x.test/a-scaled.jpg"]
