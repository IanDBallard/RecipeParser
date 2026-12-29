# Import the recipe a social post links to

**Status:** v1, 2026-12-29, awaiting the owner's approval. Not built.
**Builds on:** RecipeParser#332 (a TikTok post is read from its own caption; no made-up steps). Part of Cayenne F-1091.

## Why

Cooks share posts, and many posts only point at the recipe. In a test of 40 public posts on 2026-12-29, 23 held no
complete recipe. Of those, 14 linked to an outside page and 12 of the 14 pages held the same dish's full recipe.
Following the link takes the 40 from about 15 good recipes to about 27. The sample is small and 8 of the links were
Pinterest's, so these are not general rates.

## What the cook sees

They import a post's link as they do now. If the post holds the recipe, nothing changes. If it only links to it, the
recipe on that page is imported, with that page as its source and its picture. The import takes longer: one more page read
and one more AI extraction.

The owner decided (2026-12-29): this happens automatically, without asking the cook.

## Goals

- A post without a complete recipe, whose author links to one, gives that recipe.
- A post with a complete recipe imports exactly as before.
- When unsure, follow nothing. A recipe's source cannot be changed after import, so a wrong page can only be deleted.
- A cook who gets no recipe is told where the recipe is.

## Non-goals

- Reading the video or its subtitles. "Link in bio" and "comment for the recipe" posts.
- Links in pasted text, or a second hop from the linked page.
- Taking comments out of the text the post's own recipe is extracted from.

## Rules

**1. Which posts.** Instagram, Facebook, YouTube, Pinterest and TikTok, their short addresses included (`youtu.be`, `pin.it`,
`fb.watch`, `vm.tiktok.com`). Every other address imports as now.

**2. The author's own links.** Only links in the author's own text count, never one from a comment or a suggested post:

| Platform | Where the author's text is |
|---|---|
| Instagram, Facebook | the `Title:` line of Jina's text; comments follow only in the body |
| YouTube | the full description: from the likes, views and date block to `...more`, or to the repeated title. It comes after the comments |
| Pinterest | the pin's source address in its own page (`pinterestapp:source`, else `og:see_also`) |
| TikTok | the caption, as #332 reads it |

If that place is not found, there is no link. Addresses are taken before `html_to_text`, which drops them. YouTube's are
unwrapped from its redirect address, since the visible text is cut short.

**3. Links left out.** Social sites, link-in-bio pages, shops and storefronts, video sites, and a site's home page.

**4. Which link.** One left: that one. Several: the one whose address, or the words just before it, shares the most words with the
post's title. A tie, or no shared word, means none.

**5. Is the post's recipe complete?** Yes when any recipe in it has at least three ingredients, a third of them with an amount,
and at least one step. The post is extracted first to find out. A pin is not: its text never held a recipe in the test, so
its link is tried first.

**6. Is it the same dish?** The linked page is extracted, and a recipe is taken only if it is complete by rule 5 and at least half the words
of its name, filler such as "easy" and "recipe" aside, stand in the author's text or the pin's title. A page with several takes the
best match alone. This also turns away expired sites, which answer with a page of adverts.

**7. When the link gives nothing** (unreadable, no recipe, another dish), the post's own result stands. If that is a partial recipe, it is imported as
today. If it is nothing, the job fails with a sentence naming the page: "The post links to its recipe at https://…, which could not be
read. Open that page and paste the recipe's text." It uses the existing `error_message`; there is no new error code.

**8. What the recipe takes from the linked page.** Everything: source address, citation, picture, description, times, language and measuring
evidence. The address is the final one after redirects, so a shortener is never a recipe's source. The one thing kept from the post is the video, for a
YouTube post whose linked page names none.

**9. An Instagram login page is not a post.** Instagram sometimes answers with its login page, which today passes as a post with no
recipe. It is read once more; if it comes back again, the cook is asked to paste the caption.

## How it is built

- **Where:** in the job's read step, before any picture is stored or recipe written. The photo reader already calls the AI there.
  A hook inside the pipeline was rejected: by then the post's picture is stored and its link addresses are gone.
- **New modules:** one pure module for rules 1 to 4, one pure module for rules 5 and 6, and one that runs the steps. `url.py` and `pipeline.py`
  are close to the 1,000-line limit, so they gain only calls.
- **Paid once:** an extraction made in the read travels on the chunk, and the pipeline uses it instead of asking again. A post
  without a link is not extracted in the read.
- **Busy AI:** if the extraction in the read fails, the post goes to the pipeline as today, which has its own second try. A
  cancel or a spent quota always passes through.
- **Safety:** the linked address goes through the guarded fetch's checks before it is sent to Jina or fetched. One hop only. A cancel is
  checked between the two pages.
- **Refusal record:** a linked site that refuses is recorded under its own host. A successful import clears both hosts, since both were read.
- **No change** to the job API, columns, stages or error codes. Cayenne's `INGESTION_API.md` gains a paragraph.

## Approaches considered

1. **Automatic, only when the post has no complete recipe (chosen by the owner).** No extra step for the cook; rests on rules 4 and 6 to avoid a wrong page.
2. **Ask the cook first.** Safest with several links, but adds a tap, a stored waiting state and app work.
3. **Always prefer the linked page.** Could replace a good caption recipe with another version, and slows every such import.

## Testing

- Pure rules: saved text of the 40 posts, shortened and with captions replaced by invented ones, covering several links, damaged addresses, comments with links and a tie.
- The flow, with every fetch and AI call faked: complete post, partial post, failing link, wrong dish, expired site, several recipes on
  the page, cancel between pages, quota spent, redirect to a private address.
- Before release, the same 40 posts through the real importer, nothing saved. **Pass:** at least 11 of the 12 readable links give the right recipe, no wrong
  dish at all, and every post that was complete is unchanged.

## Afterwards, in Cayenne

A follow-up, not needed for release: Recent imports says "From the link in your Instagram post", which the job row already allows. The
UI standard asks for a label on an automatic choice.
