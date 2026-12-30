# Import the recipe a social post links to

**Status:** v2, 2026-12-29, approved by the owner on 2026-12-29. Not built. It goes through the adversarial design review
before a plan: it changes what a job reports to Cayenne, which Cayenne's `AGENTS.md` counts as a contract.

**Builds on:** RecipeParser#332, live since 2026-12-30 (a TikTok post is read from its own caption; no made-up steps). Part of
Cayenne F-1091.

## Why

Cooks share posts, and many posts only point at the recipe. In a test of 40 public posts on 2026-12-29, 23 held no
complete recipe. Of those, 14 linked to an outside page and 12 of the 14 pages held the same dish's full recipe.
Following the link takes the 40 from about 15 good recipes to about 27. The sample is small and 8 of the links were
Pinterest's, so these are not general rates.

## What the cook sees

They import a post's link as they do now. If the post holds the recipe, nothing changes. If it only links to it, the
recipe on that page is imported, with that page as its source and its picture. The import takes longer: one more page
read and one more AI extraction.

The owner decided (2026-12-29): this happens automatically, without asking the cook.

## Goals

- A post without a complete recipe, whose author links to one, gives that recipe.
- A post with a complete recipe (rule 5) imports as before.
- When unsure, follow nothing. A recipe's source cannot be changed after import, so a wrong page can only be deleted.
- A cook who gets no recipe is told where the recipe is.

## Non-goals

- Reading the video or its subtitles. "Link in bio" and "comment for the recipe" posts.
- Links in pasted text, or a second hop from the linked page.
- Taking comments out of the text the post's own recipe is extracted from.

## Rules

**1. Which posts.** Instagram, Facebook, YouTube, Pinterest and TikTok, their short addresses included (`youtu.be`,
`pin.it`, `fb.watch`, `vm.tiktok.com`). Every other address imports as now.

**2. The author's own links.** Only links in the author's own text count, never one from a comment or a suggested
post:

| Platform | Where the author's text is |
|---|---|
| Instagram, Facebook | the `Title:` line of Jina's text; comments follow only in the body |
| YouTube | the full description: from the likes, views and date block to `...more`, or to the repeated title. It comes after the comments |
| Pinterest | the pin's source address in its own page (`pinterestapp:source`, else `og:see_also`) |
| TikTok | the caption, as #332 reads it |

If that place is not found, there is no link. Addresses are taken before `html_to_text`, which drops them. YouTube's
are unwrapped from its redirect address, since the visible text is cut short.

**3. Links left out.** Social sites, link-in-bio pages, shops and storefronts, video sites, and a site's home page.

**4. Which link.** Redirects are followed first, with the guarded fetch's checks at every hop; rule 3 is applied again
to the final address, and that is the one read and stored. An address whose redirects cannot be followed gives
nothing. The same address twice counts once. Then, in order:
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
first to find out. A pin is not: its text never held a recipe in the test, so its link is tried first, and the pin
itself is extracted only if that fails.

**6. Is it the same dish?** The linked page is extracted, and a recipe is taken only if it is complete by rule 5 and
**every** word of its name stands in the post's title or author's text. Addresses in that text are ignored, so a link
cannot vouch for itself. Filler ("easy", "best", "recipe", "the", "no") is ignored too, and case, accents, plurals,
styled letters and joined hashtags are folded. A page with several takes the best match alone. An expired site, which
answers with a page of adverts, fails this.

In the trial this kept all 12 right links. Of 212 pairings of a post without a complete recipe and a page for a
differently named dish, it accepted none; asking for half the words accepted 27.

What it does not do: it compares names, not recipes. A page for a plainer dish of the same words passes ("Creamy
Chicken Pasta" for a post about creamy chicken and bacon pasta), and so does a side dish the caption names. Rules 2 to
4 are what make such a link unlikely to be tried. A caption that never names its dish is not followed.

**7. When the link gives nothing**, the post's own result stands. A partial recipe is imported as today. If the post
gives nothing either, the job fails with one sentence and the linked address:
- The page could not be read: "This post links to its recipe at https://…, but that page could not be read. Open it
  and paste the recipe's text."
- It was read, but held no recipe or another dish: "This post links to https://…, but no recipe for this dish was
  found there. If you can see one, open it and paste the recipe's text."

These use the existing `error_message` through an exception of their own, which is shown whole and sets no
`error_reason`. As a `SiteRefusedError` the app would name the blocked site and hide the sentence.

**8. What the recipe takes from the linked page.** Everything: source address, citation, picture, description, times,
language and measuring evidence. The address is the final one after redirects, so a shortener is never a recipe's
source. The one thing kept from the post is the video, for a YouTube post whose linked page names none for the chosen
recipe. This is settled in the read, by the page's own count of recipes, so a page's video of another dish is never
attached.

**9. An Instagram login page is not a post.** Instagram sometimes answers with its login page, which today passes as a
post with no recipe. It is read once more; if it comes back again, the cook is asked to paste the caption.

## How it is built

- **Where:** in the job's read step (`_read_url_or_text`, `recipeparser/adapters/ingest_jobs.py:317`), before any picture
  is stored or recipe written. The photo reader already calls the AI in a read. A hook inside the pipeline was rejected:
  by then the post's picture is stored and its link addresses are gone.
- **New modules:** `recipeparser/core/post_links.py`, pure, for rules 1 to 4; `recipeparser/core/post_recipe.py`, pure, for
  rules 5 and 6; `recipeparser/adapters/post_follow.py`, which runs the steps. `recipeparser/io/readers/url.py` (910 lines) and
  `recipeparser/core/pipeline.py` (991) are close to the 1,000-line limit, so they gain only calls.
- **Reused, not rewritten:** `UrlReader` and `fetch_page_meta` read the linked page as they read any page; `extract` and
  `present_recipes` judge both texts; word folding is `recipe_words.fold` and `words_in`, extended for styled letters,
  plurals and hashtags in `post_recipe.py` only; the host of an address is `citation.host_of`.
- **Paid once:** an extraction made in the read travels on a new optional field of `Chunk`
  (`recipeparser/core/models.py`), and `_process_chunk` (`recipeparser/core/pipeline.py:603`) uses it instead of asking
  again. The read's calls take their slots from the process's one `GlobalRateLimiter`, as the pipeline's do. A post
  without a link is not extracted in the read.
- **Order in the read:** the post's text and page facts, then its extraction from the same text and language the
  pipeline would use, then the decision, then the pictures of whichever page won.
- **Busy AI:** if the post's extraction fails, the post goes to the pipeline as today, which has its own second try.
  If the linked page's fails, it is tried once more, then rule 7 applies. The one broad handler this needs re-raises a
  cancel and a spent quota, and is entered in the fail-loud baseline.
- **Safety:** the linked address goes through the guarded fetch's checks before it is sent to Jina or fetched. One hop
  only. A cancel is checked between the two pages.
- **The failure sentence:** a class of its own in `recipeparser/exceptions.py`, added to the classes that
  `job_error_message` (`recipeparser/adapters/ingest_jobs.py:80`) shows whole.
- **Refusal record:** a linked site that refuses is recorded under its own host. The post's host is cleared on success
  as now; the linked host only when the recipe came from it.
- **No change** to the job API's fields, columns, stages or error codes. What changes is meaning: a recipe's source
  can differ from the submitted address, and some jobs that ended as done with nothing become errors. Cayenne's
  `INGESTION_API.md` gains a paragraph.

## Doctrine it answers to

`config/architecture/ARCHITECTURE.md`: *Fail loud* and *Quota and cancel propagate* (the one broad handler, above), *Fail-loud
ratchet* (its baseline entry), *Module size*, *Layer imports* (the two pure modules are in `core/` and import neither `io/`
nor `adapters/`), *Model SDK owners* (the new modules take the client they are given), *Cross-repository rules*. No job
status is written here: the pipeline's state machine starts after the read, as now. The numbers in rules 5 and 6 go in
`recipeparser/config.py`.

## Approaches considered

1. **Automatic, only when the post has no complete recipe (chosen by the owner).** No extra step for the cook; rests
   on rules 4 and 6 to avoid a wrong page.
2. **Ask the cook first.** Safest with several links, but adds a tap, a stored waiting state and app work.
3. **Always prefer the linked page.** Could replace a good caption recipe with another version, and slows every such
   import.

## Testing

- The 40 posts and the expected answer for each are in `2026-12-29-social-post-links-posts.md`. Their saved text is
  other people's writing and stays out of the repository.
- Pure rules: invented text in each platform's layout, covering several links, a label, cut and run-together
  addresses, comments with links, a tie, and the trial's 40 pairs of post and dish name.
- The flow, with every fetch and AI call faked: complete post, partial post, failing link, wrong dish, expired site,
  several recipes on the page, cancel between pages, quota spent, redirect to a private address.
- Before release, with the owner's yes since it uses paid AI, the same 40 posts through the real importer, nothing
  saved. **Pass:** at least 11 of the 12 readable links give the right recipe, no wrong dish at all, and every post
  that was complete is unchanged.

## Afterwards, in Cayenne

A follow-up, not needed for release: Recent imports says "From the link in your Instagram post", which the job row
already allows. The UI standard asks for a label on an automatic choice.
