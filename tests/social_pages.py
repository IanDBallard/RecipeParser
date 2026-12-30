"""Invented pages in the measured layouts (docs/superpowers/specs/2026-12-29-social-post-links-layouts.md).

No text, name or address here is a real post's.
"""
from __future__ import annotations

COMMENT = "Mine is better: https://example.org/other-soup"


def instagram_page(caption: str) -> str:
    """A post as Jina returns it: the caption in the title, then the menu and the comments."""
    return (
        f'Title: A Cook on Instagram: "{caption}"\n\nURL Source: https://www.instagram.com/p/EXAMPLE/\n\n'
        "Markdown Content:\n[](https://www.instagram.com/)\n\n[Log In](https://www.instagram.com/accounts/login/)\n\n"
        "[![Image 5: a_stranger's profile picture](https://cdn.example/5.jpg)](https://www.instagram.com/a_stranger/)\n\n"
        "[a_stranger](https://www.instagram.com/a_stranger/)[1d](https://www.instagram.com/p/EXAMPLE/c/1/)\n\n"
        f"{COMMENT}\n\nLike\n\nReply\n"
    )


def facebook_page(caption: str) -> str:
    """A post as Jina returns it: the caption in one line, the page's name after it, and nothing below."""
    return (
        f"Title: {caption} | A Cook\n\nURL Source: https://www.facebook.com/acook/videos/1/\n\n"
        "Warning: This page maybe requiring CAPTCHA, please make sure you are authorized to access this page.\n\n"
        "Markdown Content:\n"
    )


def youtube_page(
    title: str, description: str, *, counts: str = "120 Likes\n\n4.5K Views\n\nDec 1 2026",
    end: str = "…...more \n\n...more Show less \n\n![Image 6](https://www.youtube.com/watch?v=EXAMPLE)\n\n",
    heading_below: str = "",
) -> str:
    """A video as Jina returns it: the comments, then the title, the counts and the whole description.

    The page puts "…...more" behind a description it folds up, whole though the text is. One it does not fold up has
    no ``end`` but a blank line.
    """
    return (
        "Title: YouTube\n\nURL Source: https://www.youtube.com/watch?v=EXAMPLE\n\nMarkdown Content:\n"
        "## 1 Comments\n\n### [@a_stranger](https://www.youtube.com/@a_stranger)\n\n"
        f"[7 months ago](https://www.youtube.com/watch?v=EXAMPLE&lc=1)\n\n{COMMENT}\n\nShow less Read more\n\n"
        f"## {title}\n\n"
        "[![Image 5: A Cook](https://www.youtube.com/watch?v=EXAMPLE)](https://www.youtube.com/@acook)\n\n"
        f"A Cook\n\n A Cook \n\n{counts}\n\n{description}{end}"
        f"# {heading_below or title}\n\n## Transcript\n\nSuggested https://example.org/z ...more\n"
    )


def youtube_tag(word: str) -> str:
    """A hashtag in a title or a description."""
    return rf"[\#{word}](https://www.youtube.com/hashtag/{word}/shorts)"


def pin_html(title: str, source: str) -> str:
    """A pin's own page: what it states of itself stands past the first million characters."""
    return (
        f'<html><head>{"<!-- filler -->" * 80_000}'
        f'<meta content="{title}" data-app="true" name="og:title" property="og:title"/>'
        f'<meta content="{source}" data-app="true" name="og:see_also" property="og:see_also"/>'
        f'<meta content="{source}" data-app="true" name="pinterestapp:source" property="pinterestapp:source"/>'
        "</head></html>"
    )
