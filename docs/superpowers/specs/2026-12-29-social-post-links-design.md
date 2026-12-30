# Import the recipe a social post links to

**Status:** v4, 2026-12-29. The owner approved the behaviour on 2026-12-29. Built 2026-12-29; the release run passed 2026-12-30.

**Adversarial review:** v4 — 2026-12-29, 4 reviewers on v3, cleared by the owner (repo @ 082e866e)

**Builds on:** RecipeParser#332, merged (a TikTok post is read from its own caption; no made-up steps). Part of
Cayenne F-1091.

## Why

Cooks share posts, and many posts only point at the recipe. In a test of 40 public posts on 2026-12-29, 14 held a
complete recipe and 26 did not. Of the 26, 14 linked to an outside page, and 12 of those pages held the same dish's
full recipe. Following the link takes the 40 from 14 good recipes to 26. The sample is small and 8 of the links were
Pinterest's, so these are not general rates.

## What the cook sees

They import a post's link as they do now. If the post holds the recipe, nothing changes. If it only links to it, the
recipe on that page is imported, with that page as its source and its picture. The import takes longer: one more page
read and usually one more AI extraction.

The owner decided (2026-12-29): this happens automatically, without asking the cook.

## Goals

- A post without a complete recipe, whose author links to one, gives that recipe.
- A post with a complete recipe (rule 5) imports as before.
- When unsure, follow nothing. A recipe's source cannot be changed after import
  (`cy:supabase/migrations/20261223120000_recipe_source_integrity.sql`), so a wrong page can only be deleted.
- A cook who gets no recipe because the link failed is told where the recipe is.

## Non-goals

- Reading the video or its subtitles. "Link in bio" and "comment for the recipe" posts.
- Links in pasted text, or a second hop from the linked page.
- Taking comments out of the text the post's own recipe is extracted from.

## Rules

**1. Which posts.** Instagram, Facebook, YouTube, Pinterest and TikTok, with their short addresses (`youtu.be`,
`pin.it`, `fb.watch`, `vm.tiktok.com`) and Pinterest's country addresses. Every other address imports as now.

**2. The author's own links.** Only links in the author's own text count, never one from a comment or a suggested
post. `2026-12-29-social-post-links-layouts.md` holds the layouts, measured on the 40 posts:

| Platform | Where the author's text is |
|---|---|
| Instagram, Facebook | the `Title:` line of Jina's text, to `URL Source:` |
| YouTube | the full description: from the lines of the likes, the views and the date to `...more`, or to the repeated title |
| Pinterest | the pin's title (`og:title`) and its source address (`pinterestapp:source`, else `og:see_also`), in the pin's own page |
| TikTok | the caption, without the `By <author>` line our reader puts above it when the page names one |

If that place is not found, there is no link and the post imports as now. The log says so, naming the platform, since a
changed page layout would otherwise switch this off unseen. That includes an Instagram, Facebook or YouTube page that
only the direct fetch could read, since these are Jina's layouts. A pin's place does not depend on Jina. Addresses are
taken before `html_to_text`, which drops a Markdown link's address and strips `_` from a bare one. YouTube's are
unwrapped from its redirect address.

**3. Links left out.** Social sites, link-in-bio pages, shops and storefronts, video sites, and a site's home page.
The short addresses of the five platforms count as social sites. Other shorteners (`bit.ly`) do not: they are followed.

**4. Which link.** The first ten links left are each followed to the address they end at, all at the same time, within
30 seconds. A link has ended when a page answers without redirecting, whatever its status; the page itself is not
downloaded. Rule 3 is applied again to that address. Two links that `clean_source_url` makes equal count once. A link
that never got there (no answer, too many redirects, an address that is not public, or a known shortener's own page)
stays in the list under the address the author wrote. Then one is chosen, in this order:
1. The one link labelled as the recipe: the last word before it is "recipe" ("Recipe:", "Full recipe", "Loaf recipe
   ->"), or that word in the importer's other languages, in any case and whatever signs follow it. A label that also
   says "more", "other", "also" or "related" does not count.
2. A lone link.
3. Of several, the one whose address and the words before it share the most words with the post's title. A tie or no
   shared word means none.

When a link labelled as the recipe was dropped (by rule 3 before or after it was followed, because its address was cut
short or is over 2,000 characters, or because it came after the first ten) and no other labelled link is left, none is
chosen (added while building, 2026-12-29; the owner is asked to confirm). A hashtag (`#recipe`) before a dropped link is no
such label.

If the chosen link never got there, it is not read, and rule 7 treats it as a page that could not be read. So a
recipe's source is always an address that answered.

The words before a link are at most eight and never reach past the link before it. The title is a YouTube video's title,
a pin's title, or a caption's first line without its addresses. Words are compared as rule 6 compares them.

**5. Is the post's recipe complete?** Yes when a recipe in it has at least three ingredients, a third of them holding a
digit or a fraction sign, and its method is at least two steps, or one of at least 20 words. (One saved post's only step
was an oven temperature.) Rules 5 to 7 judge what `present_recipes` keeps, so a sentence of the model's own never
counts.

**6. Is it the same dish?** The linked page is extracted, and a recipe is taken only if it is complete by rule 5 and
**every** telling word of its name stands in the post's title or author's text.
- Addresses in that text are ignored, so a link cannot vouch for itself.
- Filler is ignored. A name of nothing but filler has no telling word and is refused. The whole list: the, a, an, and,
  of, for, in, on, with, to, is, my, our, your, this, it, i, you, so, or, at, from, by, no, easy, best, quick, simple,
  perfect, homemade, recipe, recipes, video, how, make.
- Case, accents and styled letters are folded, and a word meets its plural.
- A name of two or more telling words also passes when a hashtag contains them all joined in order (`#pecanpiecobbler`,
  `#bestpecanpiecobbler`).
- Of several that pass, the one with the most telling words is taken; of equals, the first on the page.

An expired site, which answers with a page of adverts, fails this.

In the trial over the 40 posts this kept all 12 right links and accepted 18 of 294 wrong pairings; asking for half the
words accepted 53. Its limits, both known:
- It compares names. All 18 were a plainer dish of the same words ("Creamy Chicken Pasta" for a post about creamy
  chicken and bacon pasta), and a side dish the caption names passes too. Rules 2 to 4 make such a link unlikely to be
  tried.
- It refuses a right page when the caption never names the dish, or names it in other words or another language. Of 24
  such invented right pairs, written to be hard, it refused 14. That cook gets rule 7's sentence with the address.

**7. When the link gives nothing**, the post's own result stands. A partial recipe is imported as today, and the log
says which link failed and why. If the post kept no recipe either, the job fails with one sentence:
- The page could not be read: "This post links to its recipe at https://…, but that page could not be read. Open it and
  paste the recipe's text."
- The page was read, but the AI failed on it: "This post links to its recipe at https://…, but the recipe could not be
  taken from that page just now. Try again later, or open it and paste the recipe's text."
- It held no recipe, or another dish: "This post links to https://…, but no recipe for this dish was found there. If you
  can see one, open it and paste the recipe's text."

The sentence replaces what the app says today of such a post, "No recipes found" or "Nothing could be imported".
The reasons for recipes that were dropped go to the log: where the recipe is helps the cook more. When no link was
chosen, there is nothing to report and the post's own result stands as today.

**8. What the recipe takes from the linked page.** Everything: source address, citation, picture, description, times,
language and measuring evidence. The address is the final one after redirects, so a known shortener is never a recipe's
source. The one thing kept from the post is a YouTube post's own video, unless the linked page states one. "States" is
what our reader reports: a page with several players, or whose facts could not be fetched, states none. Recipes the page
held beside the taken one are logged, not reported to the cook as missed.

**9. An Instagram login page is not a post.** Instagram sometimes answers with its login page, titled
`Login • Instagram`, which today passes as a post with no recipe. It is read once more, past Jina's stored copy. If the
login page comes back again, or that read fails, the job says so and asks the cook to paste the caption, as an unread
TikTok post does. When Jina fails and the page is read directly, there is no title to tell a login page by, and the post
imports as today.

## How it is built

**Where.** In the job's read step (`_read_url_or_text`, `recipeparser/adapters/ingest_jobs.py:317`), before any picture
is stored or recipe written. The photo reader already calls the AI in a read, and `run` sets up the usage log, the quota
wait and the cancel signal before the read starts. A hook inside the pipeline was rejected: by then the post's picture
is stored and its Markdown links are gone.

**One way to take recipes from a text.** `_process_chunk` (`recipeparser/core/pipeline.py:603`) now picks the checking
convention, calls `extract`, words the dropped recipes and calls `present_recipes`. That sequence, its exception for
another app's entries included, moves out into one function, `chunk_recipes` in a new
`recipeparser/core/chunk_recipes.py`. The chunk's settled language is passed in, since the pipeline also needs it
afterwards. Its result holds the recipes kept, the skip reasons, and how many the text held. The pipeline and the read
both call it. The read's result travels on a new optional field of `Chunk` (`recipeparser/core/models.py`, its type
imported under `TYPE_CHECKING` as `CayenneRecipe`'s is). The pipeline uses it instead of asking again, on a second pass
too, and copies its skip reasons before adding to them. It still announces its stages as now. Both take their slots from
the process's one `GlobalRateLimiter`.

**New modules.** `recipeparser/core/post_links.py`, pure, for rules 1 to 4: it is given text and addresses and fetches
nothing. `recipeparser/core/post_recipe.py`, pure, for rules 5 and 6. `recipeparser/adapters/post_follow.py` does every
fetch and AI call and hands the results to those two.

**What exists is used or moved, not copied:**

| Need | Existing code | What changes |
|---|---|---|
| Read a page into a chunk | `_read_url_or_text` does it inline: `UrlReader`, `fetch_page_meta`, `html_to_text`, `url_source_meta`, `web_citation`, the stated language | it moves out into one function in `recipeparser/adapters/page_fetch.py`, which also returns the text as read and the page facts. The post and the linked page both go through it. `resolve_share_link` stays with the submitted address |
| A pin's title and source address | `fetch_page_html`, `page_meta_from_html` | two new `PageMeta` fields. `fetch_page_html` keeps the first three million characters, so it holds all that `fetch_page_meta` parses (one million) and more. In the saved pins both stood past the first million |
| Links in Jina's text | `links` in `recipeparser/io/readers/_markdown_links.py`, pure | the module moves to `recipeparser/core/markdown_links.py`, since `core/` may not import `io/`; `page_fetch.py` and `mela.py` import it there. `post_links.py` adds bare addresses and YouTube's redirect |
| The address a link ends at | `page_get` and its hop loop `_page_get` (`recipeparser/io/readers/guarded_fetch.py:244`) | `final_address`, beside `page_get`. The loop gets a switch for reading the body, and the session, deadline and proxy-then-direct block in `page_get` become one helper that both call. It returns the address that answered or raises `UrlFetchError`. Fifteen seconds a wait, 30 in all. A proxy that cannot be reached is given up after ten, which leaves time for the direct try; one that connects and stalls has none, as now, and the link never got there |
| Several fetches at once | `check_pages` (`recipeparser/adapters/ai_search/recipe_pages.py:66`) | the same pattern in `post_follow.py`: a pool, one deadline, an answer for each. Not shared: its answers are whether a page declares a recipe |
| Social hosts, and whether an address is on one | `VIDEO_SOCIAL_HOSTS` (`recipeparser/adapters/ai_search/find.py:31`), `site_of` (`recipeparser/adapters/ai_search/look.py:202`) | both move unchanged to a new `recipeparser/core/sites.py`, and their users import them from there (`scripts/look_goldens.py` too). `is_tiktok` calls `site_of`. `post_links.py` adds its own hosts to that list for rule 3 (the platforms' short addresses, other social and video sites, shops, link-in-bio pages), and keeps the list of known shorteners, so AI search drops what it drops today |
| Words of a name | `_words` and `_same_word` in `recipeparser/shopping_words.py`: accents, and a word against its plural both ways ("cookies", "cookie") | they become public there and `post_recipe.py` uses them, after folding styled letters (NFKC). Filler and hashtags are its own |
| Whose video it is | `_meta_for` (`recipeparser/core/pipeline.py:796`) | nothing: the carried result keeps the page's true count of recipes, so it decides as now. The read adds a YouTube post's video under the taken recipe's name |
| Read again past Jina's copy | `_read_via_jina(fresh=True)` (`recipeparser/io/readers/url.py:793`) | `UrlReader.read` also uses it for the login page, told by its title. This stands after the block that falls back to the direct fetch, so its error reaches the cook |

Four stay apart on purpose:
- `resolve_share_link` stops at the first address that is not Google's; `final_address` must reach the last one.
- `variations._words` belongs to a scoring whose own note says: "Changing any of them needs a new trial."
- `recipe_words.words_in` folds words but has no plural match, and `unit_kinds.singular` does not make "cookies" and
  "cookie" meet.
- `recipeparser/core/video.py` keeps its hosts, which say whose addresses it can parse into one video.

**Order in the read.** A cancel is checked before each extraction and before the linked page is read.
1. Read the post and its page facts, and find its links by rules 1 to 3. With none left, the post is not extracted here:
   go to 6.
2. Extract the post, unless it is a pin. If it is complete, carry its result and go to 6. No link has been followed yet.
   A pin's text held no recipe in the test, so its link is tried first.
3. Follow and choose by rule 4. If none is chosen, carry the post's result (a pin has none yet) and go to 6.
4. Read the linked page and its page facts, extract it, and judge it by rules 5 and 6. If a recipe passes, carry it and
   go to 6.
5. The link gave nothing. Extract a pin now, then apply rule 7, which ends the job or carries the post's result.
6. Try the pictures of the page whose recipe goes on, and hand its chunk to the pipeline.

**When the AI fails.** Each extraction already retries inside `recipeparser/gemini.py`, so the read adds no retry of its
own. The one new broad handler is around the extraction in `post_follow.py`. It re-raises a cancel and a spent quota,
logs the error with the address, and carries the reason on its line. If the post's own extraction fails in step 2, its
link is not tried and the post goes to the pipeline as today, which has its own second pass. If a pin's fails in step 5,
its link has been tried, and rule 7's sentence stands.

**The failure sentence** is a class of its own in `recipeparser/exceptions.py`, added to the classes that
`job_error_message` (`recipeparser/adapters/ingest_jobs.py:80`) shows whole. It sets no `error_reason`. As a
`SiteRefusedError` the app would name the blocked site and hide the sentence. Rule 9's error is a plain
`UrlFetchError`, also when the second read was refused.

**Refusal record.** `note_refusal` stays the only writer. The read calls it for a linked site that refuses, since that
error no longer ends the job. When a web address's job ends with a recipe, `run` clears the host of the address given,
as now, and the host of the recipe's own source. Pasted text still clears none.

**No change** to the job API's fields, columns, stages or error codes. What changes is meaning: a recipe's source can
differ from the submitted address, and some jobs that ended as done with nothing become errors.

**Documents that change with it:** `ARCHITECTURE.md` (the module map, §3's stages, §7's `url.py` row, §12), the import
paragraph in `GEMINI.md`, and `cy:SpecificationDocumentation/INGESTION_API.md`. The release
takes a `CHANGELOG.md` entry and matching versions in `pyproject.toml` and `installer.iss`.

## Doctrine it answers to

`config/architecture/ARCHITECTURE.md`:
- *Fail loud*: "Failures must not disappear." Every link that never got there is logged. A chosen link that failed is
  the job's error when the post gives nothing. A partial recipe is imported as today, with the log alone: the app has no
  words for it yet (see the last section).
- *Fail loud* and *Quota and cancel propagate*, for the one broad handler: it carries its `# fail-loud.bare-except-ok:
  <reason>` and follows a clause that re-raises both errors.
- *Fail-loud ratchet*: "raises that file's count in the baseline itself, so the rise is visible in review." The baseline
  gains one entry, for `post_follow.py`.
- *Module size*: `recipeparser/core/pipeline.py` (991 lines) loses more lines than it gains, and
  `recipeparser/io/readers/url.py` (910) gains a few.
- *No shims*: what moves is imported from its new home; nothing is re-exported from the old one.
- *Layer imports*: everything new in `core/` imports neither `io/` nor `adapters/`.
- *Model SDK owners*: the new modules take the client they are given.
- *State machines*: no status is written here. The pipeline's machine starts after the read, as now.

The numbers in rules 4, 5 and 6 go in `recipeparser/config.py`.

## Approaches considered

1. **Automatic, only when the post has no complete recipe (chosen by the owner).** No extra step for the cook; rests on
   rules 4 and 6 to avoid a wrong page.
2. **Ask the cook first.** Safest with several links, but adds a tap, a stored waiting state and app work.
3. **Always prefer the linked page.** Could replace a good caption recipe with another version, and slows every such
   import.

## Testing

- The 40 posts and the expected answer for each are in `2026-12-29-social-post-links-posts.md`.
- Pure rules: invented text in each measured layout, covering several links, a label, cut and run-together addresses,
  comments with links, a tie, and the invented pairs in `2026-12-29-social-post-links-pairs.md`.
- A pin's page longer than a million characters with its title and address after them.
- `chunk_recipes`: the pipeline's present tests pass with one change, the address at which they replace `extract`
  (`git grep -n "core.pipeline.extract" -- tests` lists them).
- The flow, with every fetch and AI call faked: complete post, partial post, failing link, AI failure on either page,
  wrong dish, expired site, several recipes on the page, a login page once and twice, cancel between pages, quota spent,
  a redirect to a private address, a link that never answers, a page of several players.
- Before release, with the owner's yes since it uses paid AI, the same 40 posts through the real importer, nothing
  saved. **Pass:** at least 11 of the 12 right links give the right recipe, no wrong dish at all, and every post that
  was complete is unchanged.

## Afterwards, in Cayenne

Recent imports should say "From the link in your Instagram post", and say so when a partial recipe's link failed. The
job row already holds the submitted address and the recipe its source. The UI standard asks for this: "Where the app
placed, classified, merged or hid something on the cook's behalf, the thing carries a short **provenance label** saying
why" (`cy:SpecificationDocumentation/UI_UX_INTERACTION_STANDARD.md`, S15). It is filed in
`cy:SpecificationDocumentation/FIX_ROADMAP.md` when this lands. Until then the recipe's own source line shows the site
it came from.
