# ADR response: social post links spec v3

- Spec: `docs/superpowers/specs/2026-12-29-social-post-links-design.md`
- Reviewed commit: `ad18e3b70b725cd391f27e2c5b01a631116b3795`
- Run record: `docs/reviews/adr_runs/2026-12-29-social-post-links-design_v3_2026-12-29.md`
- Declared revision class: **mechanism**. The answer to the one blocking line is a matter of wording, but the absorbed
  suggestions move two pieces of code the reviewed text left where they are.

## Blocking reasons

### C7: where a pin's title and source address stand

**Resolution:** revised so that the design does not rest on it. `fetch_page_html` keeps three times what
`fetch_page_meta` parses, from the same start, so the chosen fetch finds the tags wherever they stand in either. The
measured positions stay as the reason, not the premise.

Command that would falsify: `fetch_page_html` keeps less of the page than `fetch_page_meta` parses.

```
git grep -nE "resp.text\[:1_000_000\]|response.text\[:_MAX_HTML_CHARS\]|^_MAX_HTML_CHARS" -- recipeparser
```

```
recipeparser/adapters/page_fetch.py:332:    return page_meta_from_html(resp.text[:1_000_000])
recipeparser/io/readers/url.py:80:_MAX_HTML_CHARS = 3_000_000
recipeparser/io/readers/url.py:905:    html = response.text[:_MAX_HTML_CHARS]
```

The positions, measured again over the eight saved pins (other people's pages, kept outside the repository):

```
import glob,re,sys
for f in sorted(glob.glob(sys.argv[1]+'/*-pinterest.html')):
    h=open(f,encoding='utf-8').read(); print(re.split(r'[\\/]',f)[-1][:2],len(h),*(f'{n}={h.find(n)}' for n in('og:title','og:see_also','pinterestapp:source')))
```

```
32 1445600 og:title=1333454 og:see_also=1334626 pinterestapp:source=1334747
33 1492779 og:title=1360585 og:see_also=1361948 pinterestapp:source=1362050
34 1469523 og:title=1324978 og:see_also=1326087 pinterestapp:source=1326217
35 1462787 og:title=1326019 og:see_also=1327303 pinterestapp:source=1327443
36 1446182 og:title=1324672 og:see_also=1326005 pinterestapp:source=1326140
37 1449443 og:title=1328725 og:see_also=1329684 pinterestapp:source=1329823
38 1438337 og:title=1333246 og:see_also=1334103 pinterestapp:source=1334254
39 1481680 og:title=1327274 og:see_also=1328157 pinterestapp:source=1328304
```

## Suggestions folded in

One function reads a page into a chunk for both pages. The Markdown-link parser moves to `core/`. `page_get`'s session,
deadline and proxy block becomes one helper. The log says when a platform's layout was not found. The spec says why
`words_in`, `singular` and `check_pages` stay apart, what a stalled proxy means, what a direct read of a login page
does, and that a page whose facts were not fetched states no video. The release files and *No shims* are named.

Not changed: a partial recipe whose link failed is still told only to the log until Cayenne has words for it. The spec
says so, and files it. Cayenne's 2026-11-17 search design says where the host list stood when it was written; it is a
dated record and stays.

## Sentence-type sweep

| Type | Result |
|---|---|
| T1, T7 population claims | The importers of `_markdown_links` come from `git grep -n "_markdown_links" -- recipeparser tests`: `page_fetch.py`, `mela.py` and one test. |
| T2 counts | None added. |
| T3 universals | "Both go through it" is a requirement on the build. |
| T4 tool behaviour | The pin positions are no longer a premise. |
| T5 named functions | `links`, `check_pages`, `url_source_meta` and `web_citation` were each opened. |
| T6 doctrine | *No shims* and *Layer imports* were read in `config/architecture/ARCHITECTURE.md`. |
