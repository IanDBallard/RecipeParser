# Import the recipe a social post links to

**Status:** v3, 2026-12-29. The owner approved the behaviour on 2026-12-29. Not built.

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

**1. Which posts.** Instagram, Facebook, YouTube, Pinterest and TikTok, their short addresses included (`youtu.be`,
`pin.it`, `fb.watch`, `vm.tiktok.com`). Every other address imports as now.

**2. The author's own links.** Only links in the author's own text count, never one from a comment or a suggested
post. `2026-12-29-social-post-links-layouts.md` holds the layouts, measured on the 40 posts:

| Platform | Where the author's text is |
|---|---|
| Instagram, Facebook | the `Title:` line of Jina's text, to `URL Source:` |
| YouTube | the full description: from the likes, views and date line to `...more`, or to the repeated title |
| Pinterest | the pin's source address in its own page (`pinterestapp:source`, else `og:see_also`) |
| TikTok | the caption, without the `By <author>` line our reader puts above it |

If that place is not found, there is no link and the post imports as now. This is so for a page Jina could not read,
since the direct fetch has none of these layouts. Addresses are taken before `html_to_text`, which drops a Markdown
link's address and strips `_` from a bare one. YouTube's are unwrapped from its redirect address.

**3. Links left out.** Social sites, link-in-bio pages, shops and storefronts, video sites, and a site's home page.

**4. Which link.** Of the links left, the first ten are each followed to the address they end at, all at the same
time, ten seconds each. Rule 3 is applied again to that address, and it is the one read and stored. An address that is
not public, or that redirects too many times, gives nothing. One whose last page is slow or refuses still counts: the
address is known, and Jina may read it. If that address is still a link shortener's, it gives nothing. Two links that
`clean_source_url` makes equal count once. Then, in order:
1. The one link labelled as the recipe just before it ("Recipe:", "Full recipe:", and the same in the importer's other
   languages), unless the label says "more", "other", "also" or "related".
2. A lone link.
3. Of several, the one whose address or the eight words before it share the most words with the post's title. A tie or
   no shared word means none.

The title is a YouTube video's title, a pin's title, or a caption's first line without its addresses. Words are
compared as rule 6 compares them.

**5. Is the post's recipe complete?** Yes when a recipe in it has at least three ingredients, a third of them with an
amount, and its method is two steps or one of at least 20 words. (One saved post's only step was an oven temperature.)
Rules 5 to 7 judge what `present_recipes` keeps, so a sentence of the model's own never counts. The post is extracted
first to find out. A pin is not: its text held no recipe in the test, so its link is tried first, and the pin itself is
extracted only if that fails.

**6. Is it the same dish?** The linked page is extracted, and a recipe is taken only if it is complete by rule 5 and
**every** word of its name stands in the post's title or author's text. Addresses in that text are ignored, so a link
cannot vouch for itself. Filler ("easy", "best", "recipe", "the", "no") is ignored too, and case, accents, plurals,
styled letters and joined hashtags are folded. Of several that pass, only the one whose name has the most words is
taken. An expired site, which answers with a page of adverts, fails this.

In the trial this kept all 12 right links and accepted 18 of 294 wrong pairings; asking for half the words accepted 53.
All 18 were one kind, which is the rule's known limit: it compares names, so a page for a plainer dish of the same
words passes ("Creamy Chicken Pasta" for a post about creamy chicken and bacon pasta), and so does a side dish the
caption names. Rules 2 to 4 are what make such a link unlikely to be tried. A caption that never names its dish is not
followed.

**7. When the link gives nothing**, the post's own result stands. A partial recipe is imported as today, and the log
says which link failed and why. If the post kept no recipe either, the job fails with one sentence:
- The page could not be read: "This post links to its recipe at https://…, but that page could not be read. Open it
  and paste the recipe's text."
- The page was read, but the AI failed on it: "This post links to its recipe at https://…, but the recipe could not be
  taken from that page just now. Try again later, or open it and paste the recipe's text."
- It held no recipe, or another dish: "This post links to https://…, but no recipe for this dish was found there. If
  you can see one, open it and paste the recipe's text."

The sentence replaces today's "Nothing could be imported" with its list of what was dropped, which goes to the log:
where the recipe is helps the cook more.

**8. What the recipe takes from the linked page.** Everything: source address, citation, picture, description, times,
language and measuring evidence. The address is the final one after redirects, so a shortener is never a recipe's
source. The one thing kept from the post is the video, for a YouTube post whose linked page has no video at all.

**9. An Instagram login page is not a post.** Instagram sometimes answers with its login page, titled
`Login • Instagram`, which today passes as a post with no recipe. It is read once more, past Jina's stored copy. If
the login page comes back again, the job says so and asks the cook to paste the caption, as an unread TikTok post does.

## How it is built

**Where.** In the job's read step (`_read_url_or_text`, `recipeparser/adapters/ingest_jobs.py:317`), before any picture is
stored or recipe written. The photo reader already calls the AI in a read, and `run` sets up the usage log, the quota
wait and the cancel signal before the read starts. A hook inside the pipeline was rejected: by
then the post's picture is stored and its Markdown links are gone.

**One way to take recipes from a text.** `_process_chunk` (`recipeparser/core/pipeline.py:603`) now settles the
language's convention, calls `extract`, words the dropped recipes and calls `present_recipes`. That sequence moves out
into one function, `chunk_recipes` in a new `recipeparser/core/chunk_recipes.py`, with its result: the recipes kept, the skip
reasons, and how many the text held. The pipeline and the read both call it. The read's result travels on a new optional
field of `Chunk` (`recipeparser/core/models.py`, its type imported under `TYPE_CHECKING` as `CayenneRecipe`'s is), and
the pipeline uses it instead of asking again, on a second pass too. Both take their slots from the process's one
`GlobalRateLimiter`. A post without a followable link is not extracted in the read.

**New modules.** `recipeparser/core/post_links.py`, pure, for rules 1 to 4: it is given text and addresses and fetches
nothing. `recipeparser/core/post_recipe.py`, pure, for rules 5 and 6. `recipeparser/adapters/post_follow.py` does every fetch
and AI call and hands the results to those two.

**What exists is used or moved, not copied:**

| Need | Existing code | What changes |
|---|---|---|
| Read the linked page | `UrlReader`, `fetch_page_meta` | nothing |
| A pin's source address | `fetch_page_html`, `page_meta_from_html` | one new `PageMeta` field. Not `fetch_page_meta`: it parses the first million characters, and the address stands past them |
| The address a link ends at | `_page_get`'s hop loop (`recipeparser/io/readers/guarded_fetch.py:244`), with its proxy, its deadline and its check of every hop | a `final_address` function beside `page_get`, using the same loop without reading the body. It answers the last address asked for, even when that page then fails |
| Social and video hosts | `VIDEO_SOCIAL_HOSTS` (`recipeparser/adapters/ai_search/find.py:31`), `site_of` (`recipeparser/adapters/ai_search/look.py:202`) | both move to a new `recipeparser/core/sites.py`, and their users import them from there. Shops, link-in-bio pages and short addresses are new lists in `post_links.py` |
| Words of a name | `recipe_words.fold` and `words_in`, `unit_kinds.singular` | a `telling_words` function in `recipe_words.py` puts them together, after a compatibility fold for styled letters, with the filler passed in |
| Whose video it is | `_meta_for` (`recipeparser/core/pipeline.py:796`) | nothing: the carried result keeps the page's true count of recipes, so it decides as now. The read adds a YouTube post's video only where the page has none, under the taken recipe's name |
| Read again past Jina's copy | `_read_via_jina(fresh=True)` (`recipeparser/io/readers/url.py:793`) | `UrlReader.read` also uses it once for the login page, told by its title beside `looks_like_bot_challenge` |

Two stay apart on purpose. `resolve_share_link` stops at the first address that is not Google's and never fetches the
page; `final_address` must reach the last one. `variations._words` belongs to a scoring whose own note says: "Changing any
of them needs a new trial."

**Order in the read.** The post's text and page facts, then its extraction, then the decision, then the pictures of
whichever page won. A cancel is checked between the two pages. The linked address passes the guarded fetch's checks
before it is sent to Jina or fetched.

**When the AI fails.** Each extraction already retries inside `recipeparser/gemini.py`, so the read adds no retry of its own.
The one new broad handler is around the extraction in `post_follow.py`. It re-raises a cancel and a spent quota, logs
the error with the address, and carries the reason on its line. If the post's own extraction fails, its link is not
tried and the post goes to the pipeline as today, which has its own second pass. That cook sees what they see today.

**The failure sentence** is a class of its own in `recipeparser/exceptions.py`, added to the classes that
`job_error_message` (`recipeparser/adapters/ingest_jobs.py:80`) shows whole. It sets no `error_reason`. As a
`SiteRefusedError` the app would name the blocked site and hide the sentence.

**Refusal record.** `note_refusal` stays the only writer. The read calls it for a linked site that refuses, since that
error no longer ends the job. When a job ends with a recipe, `run` clears the host of the address given, as now, and
the host of the recipe's own source.

**No change** to the job API's fields, columns, stages or error codes. What changes is meaning: a recipe's source can
differ from the submitted address, and some jobs that ended as done with nothing become errors.

**Documents that change with it:** `ARCHITECTURE.md` (the module map, §3's stages, §7's `url.py` row, §12), the import
paragraph in `GEMINI.md`, and `cy:SpecificationDocumentation/INGESTION_API.md`.

## Doctrine it answers to

`config/architecture/ARCHITECTURE.md`:
- *Fail loud*: "Failures must not disappear." A failed link is logged, and it is the job's error when the post gives
  nothing. A partial recipe is imported as today, with the log alone: the app has no words for it yet (see the last
  section).
- *Fail loud* and *Quota and cancel propagate*, for the one broad handler: it carries its
  `# fail-loud.bare-except-ok: <reason>` and follows a clause that re-raises both errors.
- *Fail-loud ratchet*: "raises that file's count in the baseline itself, so the rise is visible in review." The baseline
  gains one entry, for `post_follow.py`.
- *Module size*: `recipeparser/core/pipeline.py` (991 lines) loses more lines than it gains, and
  `recipeparser/io/readers/url.py` (910) gains a few.
- *Layer imports*: everything new in `core/` imports neither `io/` nor `adapters/`.
- *Model SDK owners*: the new modules take the client they are given.
- *State machines*: no status is written here. The pipeline's machine starts after the read, as now.

The numbers in rules 4, 5 and 6 go in `recipeparser/config.py`.

## Approaches considered

1. **Automatic, only when the post has no complete recipe (chosen by the owner).** No extra step for the cook; rests
   on rules 4 and 6 to avoid a wrong page.
2. **Ask the cook first.** Safest with several links, but adds a tap, a stored waiting state and app work.
3. **Always prefer the linked page.** Could replace a good caption recipe with another version, and slows every such
   import.

## Testing

- The 40 posts and the expected answer for each are in `2026-12-29-social-post-links-posts.md`.
- Pure rules: invented text in each measured layout, covering several links, a label, cut and run-together addresses,
  comments with links, a tie, and the trial's 40 invented pairs of post and dish name.
- A pin's page longer than a million characters with its address after them.
- `chunk_recipes`: the pipeline's present tests pass with one change, the address at which they replace `extract`
  (`git grep -n "core.pipeline.extract" -- tests` lists them).
- The flow, with every fetch and AI call faked: complete post, partial post, failing link, AI failure on either page,
  wrong dish, expired site, several recipes on the page, a login page once and twice, cancel between pages, quota spent,
  a redirect to a private address, a last page that times out.
- Before release, with the owner's yes since it uses paid AI, the same 40 posts through the real importer, nothing
  saved. **Pass:** at least 11 of the 12 right links give the right recipe, no wrong dish at all, and every post that
  was complete is unchanged.

## Afterwards, in Cayenne

Recent imports should say "From the link in your Instagram post", and say so when a partial recipe's link failed. The
job row already holds the submitted address and the recipe its source. The UI standard asks for this: "Where the app
placed, classified, merged or hid something on the cook's behalf, the thing carries a short **provenance label** saying
why" (`cy:SpecificationDocumentation/UI_UX_INTERACTION_STANDARD.md`, S15). It is filed in
`cy:SpecificationDocumentation/FIX_ROADMAP.md` when this lands. Until then the recipe's own source line shows the site it
came from.
