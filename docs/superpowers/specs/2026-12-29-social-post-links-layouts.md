# Where each platform's page holds the author's text

Measured on 2026-12-29 over the saved pages of the 40 posts, by a script that printed counts and positions only. The
pages are other people's writing and stay out of the repository. Invented examples of each layout become test fixtures.

## Instagram and Facebook, as Jina returns them

The text opens with `Title: `, holds the caption (line breaks kept), and the caption ends at `URL Source:`. On
Instagram the caption is wrapped as `<account> on Instagram: "<caption>"`. Comments and suggested posts come after.

| Post | Title characters | Links in the title | Links after it |
|---|---|---|---|
| 1 | 924 | 0 | 14 |
| 2 | 536 | 1 | 15 |
| 3 | 586 | 1 | 25 |
| 4 | 169 | 0 | 24 |
| 5 | 779 | 0 | 23 |
| 6 | 1,580 | 0 | 24 |
| 7 | 131 | 0 | 23 |
| 24 | 1,190 | 0 | 1 |
| 25 | 1,295 | 0 | 1 |
| 26 | 5 ("Video") | 0 | 1 |
| 27 | 1,150 | 0 | 1 |
| 28 | 5 ("Video") | 0 | 1 |
| 29 | 266 | 1 | 1 |
| 30 | 224 | 1 | 1 |
| 31 | 59 | 0 | 1 |

Instagram's login page has the whole title `Login • Instagram`. It came back for post 0 in the import and, in a later
read, for posts 2, 3 and 4, which the import had read. It was 619 and 2,097 characters long, so the short-page limit
(600) does not catch it.

## YouTube, as Jina returns it

A line `<n> Likes <n> Views <date>`, then the description, up to `...more` or to the title repeated as a heading. The
video's title is the last `##` heading before that line. All 8 pages had it (posts 16 to 23). The description began
between character 1,275 and 5,454, after the comments.

| Post | 16 | 17 | 18 | 19 | 20 | 21 | 22 | 23 |
|---|---|---|---|---|---|---|---|---|
| Links in the description | 5 | 0 | 0 | 4 | 0 | 7 | 32 | 10 |
| Left by rule 3 | 0 | 0 | 0 | 1 | 0 | 0 | 2 | 4 |

On posts 22 and 23 links are `youtube.com/redirect?…&q=<address>`, and their visible text is cut short with `...`.

## Pinterest, in the pin's own HTML

All 8 pins (32 to 39) carry `<meta name="pinterestapp:source" content="<address>">` and `og:see_also` with it. They
stand between characters 1,326,005 and 1,362,050, and `og:title` between 1,324,672 and 1,360,585, of pages of 1,438,337 to 1,492,779 characters. `fetch_page_meta`
parses only the first 1,000,000 characters (`recipeparser/adapters/page_fetch.py:332`), so it cannot see them;
`fetch_page_html` keeps 3,000,000 (`recipeparser/io/readers/url.py:80`).

## TikTok

The caption from the page's JSON, as `recipeparser/io/readers/tiktok.py` reads it, under a line `By <author>` and a
blank line that the reader itself adds.

## An invented example of each layout

Instagram (Facebook is the same without the account and quotation marks):

```
Title: A Cook on Instagram: "Lemon lentil soup 🍋

Full recipe: https://example.com/lemon-lentil-soup"

URL Source: https://www.instagram.com/p/EXAMPLE/

Markdown Content:
[a_stranger](https://www.instagram.com/a_stranger/) Mine is better: https://example.org/other-soup
```

YouTube:

```
## Lemon Lentil Soup

120 Likes 4,500 Views Dec 1 2026

A bowl for cold days. Recipe: [https://example.com/lemon-len...](https://www.youtube.com/redirect?event=video_description&q=https%3A%2F%2Fexample.com%2Flemon-lentil-soup) ...more
```

Pinterest: `<meta name="pinterestapp:source" content="https://example.com/lemon-lentil-soup">`

## The word rule's trial

Rule 6 as the design states it (the words and plurals of `recipeparser/shopping_words.py`, styled letters folded, filler,
joined hashtags, at least one telling word) was run over every post without a complete recipe whose author's text was
read, against every linked page's recipe name. A pairing counts as wrong when the page is not the post's own and its
name's words differ from the post's own linked name. The half-the-words row used the same posts with
`unit_kinds.singular` for plurals.

| Rule | Right links kept | Wrong pairings accepted |
|---|---|---|
| Every word of the name | 12 of 12 | 18 of 294 |
| Half the words | 12 of 12 | 53 of 294 |

The 18 are all one kind: the page's name is a plainer dish of the same words ("Creamy Chicken Pasta" for a post about
creamy chicken and bacon pasta).

The pairs in `2026-12-29-social-post-links-pairs.md` are invented and written to be hard. The rule accepted 10 of the 24
right ones and 3 of the 16 wrong ones: a side dish the caption names, twice, and a word from a pin's list of topics.
