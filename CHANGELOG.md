# Changelog

All notable changes to RecipeParser are documented here.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

---

## [9.87.1] — 2027-01-02

A recipe is no longer dropped because its source has a symbol where a fraction belongs.

### 🐛 Fixed
- **A fraction the source gives only as a symbol is flagged, not refused** (`core/unreadable_amounts.py`, #354, #355). Some PDF fonts draw "1/2 c. flour" where the text says "¥ c. flour". The model's fraction there matched no number of the source, so the whole recipe was dropped, a right fraction included; or it matched one written elsewhere, and a wrong fraction passed unseen. Now the recipe is kept, and its notes name each such ingredient line to check against the source. The fraction itself is still the model's reading and may be wrong. The command line ends its run with the recipes that have such lines, and how many. A number that stands for no symbol is refused as before. Amounts in the directions are not checked.

---

## [9.87.0] — 2026-12-31

The API and its image name the contract number they speak, so that the app and Cayenne's deploy can read it. No call is refused for it.

### ✨ Added
- **Answers carry `Cayenne-Contract` and `Cayenne-Api-Version`** (`adapters/contract.py`), except an unhandled 500 and a CORS preflight. The number is 1.
- **`/health` also reports `contract` and `version`.**
- **A browser may send `Cayenne-Contract` and `Cayenne-Build`, and read the two answer headers.** Nothing reads the two request headers yet.
- **The image is labelled `cayenne.contract`.** Its build now needs `--build-arg API_CONTRACT=<number>`, the number `scripts/ci/contract_number.py` prints, and fails without it or with another. `docker-compose.yml` passes it.

---

## [9.86.0] — 2026-12-31

An ingredient line that names another recipe by its place ("the preceding ragout") can be given a suggested link to that recipe.

### ✨ Added
- **The place references** (`core/place_references.py`, `adapters/place_finder.py`), off unless `PLACE_REFERENCES_ENABLED` is set. The Decisions API is asked whether a recipe has such a line, which line it is, and which recipe of the same cook and source it means. Each answer is stored as a suggestion for the cook, whose answers it never touches. The switch is apart from `VARIATION_FINDER_ENABLED`: either works without the other.
- **They are asked for after an import**, once the variations are done, in what is left of the same 60 seconds: the limit on the next import's wait is what it was. A recipe still to be translated is left out, and is asked about once its translation has landed. That takes about 30 seconds, in which imports and the other background workers wait. Neither can change the result of the import or the delivery.
- **`scripts/find_references.py`** makes the same suggestions for the libraries as they are, line by line: `plan`, `apply` and `undo`.
- **A paid check, run by hand:** `scripts/place_goldens.py` asks about the recipes of the trial, with 96 labelled lines and 100 recipes taken at random, and holds the suggestions to three marks.

### 🔄 Changed
- The variation finder's time limit, threads, reads and writing are now shared by both kinds of suggestion (`adapters/suggestion_finder.py`, `adapters/suggestion_run.py`), and so are the two operator scripts' `plan`, `apply` and `undo` (`scripts/suggestion_pass.py`). The variation questions are what they were, and a results file written before this release is still read. Both scripts now refuse to write a plan inside a git checkout, since it holds recipe text.

**Deploy notes:** Cayenne's `20270103120000_recipe_uses_suggested.sql` (Cayenne#953) must be live first, and has been since 2026-12-31. Without it no such suggestion can be stored; imports and deliveries are not affected. Leave `PLACE_REFERENCES_ENABLED` unset until Cayenne shows the suggestions. The paid check passed on 2026-12-31: 28 of the 29 lines whose recipe stands close by got the right one, 41 of 44 suggestions were right, and none of the 100 other recipes got a wrong one.

---

## [9.85.2] — 2026-12-31

A held value of any kind is for the cook's country (the owner's ruling of 2026-12-31 on slice 4a).

This release goes with Cayenne's migration `20270103130000_region_hold_cook_country.sql`, in which `hold_region_step` answers `unconfirmed` to a question, a running value or a failed value whose country is not the cook's, as it already did for a review. Either may merge first: in `shadow` nothing is held, and Adjust is not reachable from the app until slice 4b.

### 🔄 Changed
- **The region step takes `unconfirmed` from any hold as a refusal** (`adapters/region_worker.py`). A question or failed value refused for another country clears what the run holds and ends it; a first run records `refused` with that answer. A review or a write answering `unconfirmed` is still asked again for the cook's country now.
- **"Adjust for <country>" answers 409 `pending`** (`adapters/adjust_api.py`) where a hold is refused `unconfirmed`, the cook's country having changed since Adjust read it; until now that was a 503.

---

## [9.85.1] — 2026-12-31

An ingredient that came without its amount is given the one the page states.

### 🐛 Fixed
- **A lost amount is put back when the recipe still names the food** (`core/lost_ingredients.py`) (Cayenne F-1164, in part). The first real import of the page that 9.84.3 was written for became two recipes, the tapioca pearls and the pudding. Extraction took the pearls' name from a step, so both named them without "1 cup", and 9.84.3 counts a food that is named as not lost. A line that names a food and no amount is now replaced by the page's own line for it. It is done only when one stated line names that food, that line names no other, it says all that the recipe's line does, the page's text has no such line, and no other recipe of the page has an amount of that food. Where a recipe names the food twice, or two parts of one dish both name it, the page does not say whose the amount is, and nothing changes. No model is asked.
- A recipe that is part of the one a page states ("How to Cook Tapioca Pearls", of "… and Tapioca Pudding") is given its amounts too, when at least half of the amounts it has are the page's.
- Checked on the lists that 37 pages of one library state: of 496 amounts taken out one at a time, 86% came back as the page writes them, and none came back wrong. None of the 73 recipes saved from those pages and compared would change.

---

## [9.85.0] — 2026-12-31

The region step holds what it finds for the cook and writes a change only once the cook has kept it (slice 4a).

This release ships in one window with the migration of Cayenne's slice 4a (`20270102120000_region_step_held.sql`, [Cayenne#951](https://github.com/IanDBallard/Cayenne/pull/951)): `REGION_STEP` is set to `off`, the migration is applied, this release is deployed, and the API then returns to `shadow`. It does not work against the database without that migration.

### ✨ Added
- **`POST /region/answers`** (`adapters/region_answers_api.py`). A Keep names a held review and the changes the cook kept, and writes those and every note; a dismiss clears a held question or failure. Its results are `written`, `changed`, `unconfirmed`, `adjusted`, `gone`, `invalid` and `dismissed`. It answers 409 `off` unless `REGION_STEP` is `on`, and asks no model.

### 🔄 Changed
- **The region step holds a question or a review for the cook instead of writing** (`adapters/region_worker.py`). A result of notes alone is still written without a review. In `shadow` nothing is held, as before.
- **"Adjust for <country>" has new answers** (`adapters/adjust_api.py`): 200 `question`, `review`, `unchanged` or `written`; 409 `off`, `no_country`, `adjusted`, `changed`, `not_ready` or `pending`; 404, 429 and 503 as before.
- **`region_step_runs.evidence` is no longer written.** A question's reasons are kept in the held question alone.

---

## [9.84.4] — 2026-12-31

A full recipe is no longer refused because an unchanged step also names an ingredient line.

### 🐛 Fixed
- **A step kept as the original has it may name ingredient lines beside its step** (`core/full_recipe.py`, `check_draft`). An import can put a book's method among its ingredients, so that "Drain." is a step and two ingredients of one recipe. An answer that named all three for the step was refused whole, and the cook was told that the full recipe could not be written. An unchanged line must still name exactly one line of its own part, whose words the program copies.
- An ingredient that only such a step names, and a step that only an unchanged ingredient names, is still pointed out to the cook as not used. The wording the model is given has not changed.

---

## [9.84.3] — 2026-12-31

An ingredient the page reader dropped is put back from the page's own recipe data.

### 🐛 Fixed
- **A recipe no longer loses part of its ingredient list without a word** (`core/lost_ingredients.py`, `Chunk.stated_ingredients`). The page reader left a sub-list out of a tapioca pudding, the tapioca among it, and the recipe looked complete. Where a page states its recipe in JSON-LD, each line it states is now compared with the recipe's, and one the recipe has nothing like is put back in its place, as the page writes it. No model is asked, so it costs nothing. It is done only for the same dish, when the page's text has no such line and the two lists agree on the rest; in doubt nothing is added. A line that the text has was not lost (a tool, a note, another recipe's), nor was one that a recipe of the page holds in other words or in another measure. Lines that are mostly without a figure are not added, so a lost "Kosher salt" does not come back on its own.
- Checked on 37 pages of one library against the ingredient lines their reader returned: the tapioca pudding got its two lines back, and no other page that lost nothing would change. Of the lines cut out of those texts one, two or four at a time, 84% came back, and never one too many.
- Not covered: a page that states no recipe data, about half of them.

---

## [9.84.2] — 2026-12-30

A page that states no recipe data is read from its own visible text when the page reader misses its method, and a recipe imported from a video keeps that video.

### 🐛 Fixed
- **A page whose text came back without its method is read again even when it states no JSON-LD** (`io/readers/page_text.py`, `Chunk.second_text`). A cooking school's page came back from Jina as its cookie notice alone, so the video that linked to it was saved with ingredients and no steps. 9.83.5 read such a page again only from its JSON-LD, and this one has none. Its visible text is now read, under the same rules: only the same dish is given a method, and only what was missing is filled in. It costs one more extraction, for a page whose first reading gave a recipe without a method, or none. The page is read whole, since a recipe can stand outside its article; one over 100,000 characters is not read again.
- **A dish no longer takes the method of another with like ingredients** when the page also holds the dish itself without a method (`core/chunk_recipes.py`).
- **A recipe imported from a YouTube or Vimeo address keeps that video.** It was kept only when the recipe came from a page the video linked to. Every recipe taken from the video itself now has it too.

### 🔧 Changed
- An imported video wins over a video that the page it links to plays.

---

## [9.84.1] — 2026-12-30

A variation is matched to its original with the book's order in view.

### 🐛 Fixed
- **"The master recipe" and "the preceding recipe" are looked for where the book has them.** The question that finds a variation's original listed up to 60 recipes with no word of their order, so a beef stew's variation was given another stew as its original. They are now listed in the order they were imported, usually the book's own, and each says how many recipes before or after the variation it comes (`core/variations.py`). In a trial on 145 variations of one library the right answer rose from 134 to 138, and none that was right became wrong. In sources imported in alphabetical order nothing changed.
- Not covered: a recipe that is not taken for a variation at all, and most of those whose original was never imported, for which another variation can still be suggested. Suggestions already made stay as they are.

---

## [9.84.0] — 2026-12-30

The recipes of a long chapter or PDF are no longer cut in two, whatever the book's layout; one longer than about 6,000 characters still can be.

### 🐛 Fixed
- **A long text is read in overlapping parts** (#337, `io/readers/parts.py`, `core/placing.py`). A chapter over 30,000 characters is read in parts, and a cut could part a recipe from its name: "Easy Beef Pho" became "Asian-Style Meat Stock", after a link in its headnote. Each part now also holds 7,500 characters of the text on either side, and a recipe is taken only from the part in which its own lines stand together, so one near a cut is taken once, whole. Nothing in this knows a title, a yield line or any other sign of a book's layout. In the reported book 9 of the 149 recipes in long chapters were cut in two, and none is now.
- **A long PDF is read the same way.** It was cut at the headings its pages showed, which tore recipes in a book that prints "Method" as large as its titles. `pdf_headings.py` and `pdf_chunks.py` are gone.

### 🔧 Changed
- A long chapter or PDF takes about twice as many tokens to extract, since the text around each cut is read twice. One that fits in one part is read as before.
- A recipe that stands in two places of a long text (a preserving tip given twice, say) can be given twice: neither part can tell which place is meant, and one given twice is seen where one lost is not.
- The replies recorded for `gutenberg-multi.epub` and `text-pages.pdf` were made again for the new parts, and their stage goldens now take a chunk's recipes as the pipeline does (`chunk_recipes`).

---

## [9.83.5] — 2026-12-30

A web page that reaches us without its method is read from the recipe the page states for itself.

### 🐛 Fixed
- **A recipe is no longer saved without its steps when the page has them.** Jina, which reads web pages for the importer, returned a page with an empty Directions section and one ingredient missing. Imported by its own link, that page became a recipe with no steps and no warning; linked from a social post, it was refused as incomplete. When a page's text gives a recipe without a method, or no recipe, the recipe the page states in its JSON-LD is now read too, and a recipe of the same dish is given its method, and its ingredients when the text lost some (`core/chunk_recipes.py`). Everything else the text gave stands, also when the second reading fails. The page was already being fetched for its picture and times, so nothing more is downloaded; such a page costs one more extraction.
- Not covered: a page whose site refuses our own fetch, one whose first stated recipe is not whole, and one that loses only part of its method or its ingredients.

---

## [9.83.4] — 2026-12-30

A step that lost its words to "all" or "rest" gets them back.

### 🐛 Fixed
- **"Combine all, all and all in a bowl"** (Cayenne F-1163). The model sometimes writes a token's use where its words belong, `{{ing_01|all}}` for `{{ing_01|flour|all}}`. The step is now lined up with the recipe's own directions, and what they have there takes the token's place: "all ingredients", a food's name with its token, or nothing (`core/lost_words.py`). "The rest of the water" stays, since the recipe says so. A step that does not line up stays too, and the log says so.

### ✨ Added
- `scripts/backfill_lost_words.py` does the same, once, for stored recipes. It is a dry run unless told otherwise.

---

## [9.83.3] — 2026-12-30

The check on a full recipe's amounts no longer mixes up two recipes that write their numbers differently.

### 🐛 Fixed
- **A step's amount is held to the ingredient list as that list is written.** A step may repeat an amount of the full recipe's own ingredient list. Each line of the list was read by both recipes' number conventions, so where one recipe writes "3,000 g" for three thousand and the other for three, a step that said "3 g" was not doubted. A line is now read by the convention that made it hold. Where a language has no known region, a decimal comma in the line itself ("1,250 l water and 1,5 l milk") now counts too, so a step that repeats "1.25 l" is no longer doubted and one that says "1250 l" is.

---

## [9.83.2] — 2026-12-30

Two foods called by one word keep their amounts.

### 🐛 Fixed
- **"Melt the chocolate and chocolate" keeps its two amounts** (#336). 9.83.1 wrote every phrase that the model repeats for each ingredient once, also where the repeats stand for two foods, and the step lost their amounts. A phrase is now written once only when none of its repeats shows an amount, as in "all ingredients, ingredients, and ingredients", in any of the languages recipes come in.
- **"Mix all and all" is left as it is.** There the model lost the step's words, and "Mix all" hid that.

---

## [9.83.1] — 2026-12-30

A phrase that names every ingredient is written once, and a locked Patreon post says that it is locked.

### 🐛 Fixed
- **"Combine all ingredients, ingredients, ingredients, and ingredients"** (#336). The model wrapped the word once for each line of the recipe. A run of tokens with the same words is now written once, as plain words, unless the recipe's own directions repeat them (`core/fat_tokens.py`, `collapse_repeats`).
- **A link to a Patreon post on its creator's own domain is followed to that post.** Such a domain sends a new visitor through a sign-in page on patreon.com. Where that page turned the importer away, the link was dropped as a shop's, and another of the post's links could be read in its place.
- **A Patreon post for members only is reported as one.** The cook was told that no recipe was found there; now the message says that the page shows the rest only to its members, and to sign in or join there and paste the recipe's text.

---

## [9.83.0] — 2026-12-30

A post that links to its recipe gives that recipe.

### ✨ Added
- **The link in a social post is followed** (`adapters/post_follow.py`), for Instagram, Facebook, YouTube, Pinterest and TikTok. When the post holds no complete recipe and its author links to one, that page's recipe is imported, with that page as its source and its picture. A YouTube post's video is kept, unless the page states its own. In a test of 40 public posts, 14 held a complete recipe and 12 more linked to theirs.
- **A page is taken only for the post's own dish.** The recipe must be complete, and every telling word of its name must be in the post. Links in comments and suggested posts are ignored, and so are shops, link-in-bio pages, video sites and home pages. When it is not clear which link is the recipe's, none is followed, nor is another when the link labelled as the recipe cannot be used.
- **A cook whose post gave nothing is told where the recipe is.** When the link fails too, the job ends with one sentence that names the address and asks for the recipe's text.

### 🔧 Changed
- An import from such a post can take longer: one more page read and usually one more extraction. A post that holds a complete recipe follows no link, and every other address is imported as before.
- **Instagram's login page is not read as a post.** It is asked for once more past Jina's stored copy. If it comes back, the import fails with a message asking the cook to paste the caption; until now it ended as a post with no recipe.
- An import that gives a recipe clears the refusal record of the recipe's own site as well as that of the address given.
- **A redirect's body is no longer downloaded**, for every page fetch (`io/readers/guarded_fetch.py`), and a redirect whose address holds a raw accented letter is followed as a browser would. Until now such a redirect failed the fetch or led to a wrong address.

---

## [9.82.0] — 2026-12-29

The region step writes: a new recipe whose country the cook set can be changed to the cook's country's ingredients.

### ✨ Added
- **`REGION_STEP=on`**, beside `off` and `shadow`. The region worker writes each new recipe whose country the cook set, through Cayenne's `adjust_recipe`, and records what changed in the original's `region_adjustment`. For any other recipe where a line's text would change it writes nothing and records `asked`, with its reasons; the run is taken up again once the cook sets the country. A text that changed since it was read is recorded `changed`, and nothing is written.
- **`POST /recipes/{id}/adjust-region`**, the cook's "Adjust for <country>": the region step on one recipe, at once. It answers only while `REGION_STEP` is `on`, is gated as AI work with its own window, as Translate again is (10 an hour, 30 a day; an exempt cook has none), and costs the cook no allowance. No client calls it yet.
- **A restore is marked.** A Cayenne restore passes `p_restore` to `write_recipe`, so the region step leaves the recipe as filed. An archive's `region_adjustment` is restored with its original; one that does not fit is dropped with a warning that quotes nothing from the archive, and the rest of the original is kept.

### 🔄 Changed
- **The model is no longer asked a recipe's country**, in any mode. The stated region, the measuring system and the words of the text decide it.
- **Shadow runs follow the new rules**: a recipe whose country the cook did not set gets a forecast, recorded `ran`.

**Deploy notes:** apply Cayenne's `20270101120000_region_step_writes.sql` (Cayenne #931) first: a restore passes `p_restore` to `write_recipe`, which fails without it. An import does not pass it, so imports keep working either way. `REGION_STEP` stays `shadow`, so no recipe is changed by this release.

---

## [9.81.3] — 2026-12-29

A TikTok link gives that post's recipe, not other people's.

### 🐛 Fixed
- **A TikTok post is read from its own caption**, in the page TikTok serves (`io/readers/tiktok.py`). Jina leaves the caption out and lists those of the videos TikTok suggests: 6 of 8 links tried gave 42 recipes, none of them the post's. A post whose caption cannot be read fails with a message asking the cook to paste it.
- **A recipe whose text gives no steps gets none.** One was imported with "The text provided does not contain step-by-step cooking instructions." as its step. The extraction prompt forbids it, a sentence that only says the text has none is dropped (`core/present_recipes.py`), and REFINE cannot add steps to a recipe without any.

---

## [9.81.2] — 2026-12-29

An import no longer waits two minutes on a reply in which the model repeats itself.

### 🐛 Fixed
- **The extraction reply has a length limit** (`EXTRACTION_MAX_OUTPUT_TOKENS`, 16,384 tokens). On 2026-12-29 the reply for one short recipe ran to the model's own limit of 65,520 tokens and took two minutes, then failed to parse; the retry took two seconds. The longest good reply of the 4,851 recorded since October was 9,119 tokens. The last of the three tries has no limit, so a chunk that needs a longer reply gets one try at it.

---

## [9.81.1] — 2026-12-29

A recipe a book only names is no longer written as an empty one (issue 328).

### 🐛 Fixed
- **A cross-reference is not a recipe.** From BBQ USA, "Coconut Finadene" was in the archive twice: once in full, and once with "coconut" and "finadene" as its ingredients and "This recipe is not provided in the text." as its only step. The extraction prompt now tells the model to leave out a recipe the text only names, and never to write a placeholder for it.
- **A placeholder the model writes all the same is dropped and named** under what was missed ("the text only names it: …"), in `core/present_recipes.py`. It is one whose ingredients are only words of its title, with no amount, and none of whose steps is in the text. A recipe with either is kept, and so is every entry from another app's export.

---

## [9.81.0] — 2026-12-29

A recipe printed as changes to another can be written out in full, and the variations in a library can be found.

### ✨ Added
- **`POST /recipes/{id}/full-recipe`** (`adapters/full_recipe_api.py`). It writes a variation and its original as one full recipe with Claude (`FULL_RECIPE_MODEL`, `claude-opus-5-5`) and streams it back as a draft. Nothing is stored. It refuses an original that is a variation itself, and a variation whose text changed on another device.
- **The draft is checked in code before it is sent** (`core/full_recipe.py`). Every ingredient and step of both recipes is used or listed as left out, and every figure is in one of them or is a stated sum; a step may also repeat an amount of the new ingredient list. What does not hold is given to the cook as a check, and so is an ingredient that names no source. An answer whose lines cannot be traced to the two recipes is not sent.
- **It spends one of the cook's recipes when the draft is sent**, and none on a failure, a timeout or a cancel noticed before that. It is limited to 10 an hour and 30 a day.
- **The variation finder** (`adapters/variation_finder.py`), off unless `VARIATION_FINDER_ENABLED` is set. After an import it asks the Decisions API which of the new recipes are variations, and of which recipe of the same source, and stores each as a suggestion. It never replaces a cook's answer and cannot change the import's result. The next import waits for it, for about a minute at most.
- **`scripts/find_variations.py`** makes the same suggestions for the libraries as they are: `plan`, `apply` and `undo`.
- **Two paid checks, run by hand:** `scripts/full_recipe_goldens.py` (11 known variations, each written twice) and `scripts/find_goldens.py` (20 known recipes).

### 🔧 Changed
- `/search/ask`, `/search/look` and the new request share one NDJSON stream (`adapters/ndjson.py`), and the picture requests and the new one share the check that a recipe is the caller's (`adapters/owned_recipe.py`). `judge_roles.py` and `find_variations.py` share their results file (`scripts/results_file.py`). None of them behaves differently, but for one thing: a `judge_roles.py plan` whose CSV is open in another program goes on, and at the end names the `.part` file that holds the whole plan.
- **The API logs no request addresses** (`logging_setup.py`). httpx wrote one line for each request, with the whole address, and so user ids and the names of sources. Only its warnings, and those of the HTTP/2 header encoder (`hpack`), are logged now, whatever `LOG_LEVEL` says.

**Deploy notes:** Cayenne's `20261231120000_recipe_variations.sql` (Cayenne#928) must be live first, and has been since 2026-12-29. Without it the new request answers 503 and the finder can store nothing; imports are not affected. Leave `VARIATION_FINDER_ENABLED` unset until Cayenne shows a suggestion. The paid checks were run on 2026-12-29. The finder's passed: 11 of 11 variations with the right original. The writer's failed on the two recipes with multiplied amounts; its wording was corrected, and those two were then written out in full four times out of four, one of them with a correct amount in a step still flagged. The rule that flagged it was corrected after that. The whole check has not been run on the corrected wording and rule: run it, and have it pass, before Cayenne shows the button.

---

## [9.80.1] — 2026-12-28

Two findings from the region step's first two days in shadow (521 runs).

### 🐛 Fixed
- **No note that rests on nothing** (`core/region/convert.py`). A guarded food whose line does not change (baking powder from a US recipe for a Canadian cook) was always given its family's note, "Baking powders differ in strength from country to country", though no cell says how strong either country's product is. It is now left alone unless its cell has a note of its own or either cell has a figure. Twenty of the 47 lines the shadow flagged were this note. Powdered gelatine (a leaf-weight note) and self-raising flour between Britain and Australia are left alone for the same reason; curing salt, which has its nitrite figures, keeps its note.
- **No Decisions call for a recipe from the cook's own country** (`core/region/step.py`). Where the recipe's region is the cook's country, or its text alone points there, the model's answer cannot change a line: it can only agree, or leave the source unknown. The step now settles it without the call. In shadow, 182 runs paid for a call on a US recipe for a US cook.

---

## [9.80.0] — 2026-12-28

An import keeps the link to a recipe's video.

### ✨ Added
- **The page's video, as a link.** A recipe holds one video and its title; nothing is downloaded, and no page is fetched again for it. It is the video the page's own recipe data names; when the page names none, the page's only YouTube or Vimeo player. Several different players and none named give no video. A named video that the site plays itself is kept as the recipe page's address. When one page gives several recipes, only the one the page's recipe data names gets it.
- **A JSON-LD file's video**, where its recipe names one.
- **A Cayenne restore brings the video back.** An archive made before this restores with none.
- A video never fails an import. An address the database would refuse is left off and the recipe is saved.

**Deploy notes:** apply Cayenne's `20261230120000_recipe_video.sql` first: `write_recipe` refuses a row naming a column it lacks, and every INSERT writes `video_url` and `video_title`, so without it every import and restore fails. Then deploy the API, and release the desktop app.

---

## [9.79.3] — 2026-12-28

A refused upload always gets its answer.

### 🐛 Fixed
- **A request refused for its token is told so while it is still sending** (`adapters/auth.py`). The connection closed on it, so a large upload with an expired sign-in could get Caddy's 502 in place of the 401. The answer now goes first and the rest of the body is discarded unstored, for ten seconds at most.

---

## [9.79.2] — 2026-12-28

The food table (`recipeparser/data/foods.yaml`, version `2026-12-27.1`) gains the entries Canadian and US cooks' recipes need most. Every new cell is drafted with its source, and the owner confirms the first of them.

### ✨ Added
- **Canadian cells** for all-purpose flour, bread flour, cornstarch, superfine sugar ("berry sugar"), powdered sugar ("icing sugar"), vanilla extract, whipping cream (35 %) and kosher salt. Canadian law is read from the CFIA Canadian Food Compositional Standards, which the Food and Drug Regulations incorporate (the Regulations' own site refused the request).
- **US cells** for bread flour, cake flour and pastry flour; no US law names them.
- **Cake and pastry flour**, Canada's single soft flour, as a food of its own (owner, 2026-12-27). A line naming it is no longer read as pastry flour.
- **Whole wheat flour**: whole wheat flour in the US and Canada, wholemeal flour in Britain, each from its law.
- **Canadian cells from Health Canada's Canadian Nutrient File**: cilantro (food 2067, which names it "Coriander (cilantro)"; USDA data, so no Canadian name is tagged), cake flour (food 4446, sampled in Canada) and self-rising flour (food 4444, the USDA's salted self-rising flour adjusted to Canadian rules). Self-rising, not self-raising: British self-raising flour still has no Canadian cell. Canada's bread flour (food 4445) and 35 % whipping cream (food 138) cite the same file in place of the makers' labels.
- **US flour cells from US government sources**: bread flour (FDC 168896), cake flour (FDC 169723) and pastry flour (FDC 1104913, a USDA Foundation sample) cite the USDA's FoodData Central in place of the makers' labels; self-rising flour cites its standard, 21 CFR 137.180(a), in place of Wiktionary.

### 🔧 Changed
- **The first confirmed cells.** The owner confirmed batch 1 of the cell list (31 cells: all-purpose flour, cilantro, cornstarch, baking powder, scallion, superfine sugar, heavy and double cream, sour cream, powdered sugar, self-raising flour, ground beef and bell pepper, with the four wheat-flour figures), written in under the owner's name. The owner then confirmed the five Canadian Nutrient File cells (cilantro, bread flour, cake flour, self-rising flour, 35 % whipping cream) the same way, and the four US flour cells from US government sources (bread, cake, pastry and self-rising flour). The renames between them now run in the shadow step. A British self-raising flour line for a US cook still waits: the wheat-flour family itself, and the US salt cell, are not confirmed.
- `test_confirmed_pairs` holds a pair back while the family it converts through is unconfirmed, as `convert_line` does.

---

## [9.79.1] — 2026-12-27

Limits on what an upload, a fetched page or a paused import may cost the server.

### 🔒 Security
- **A request is refused before its body is read when it carries no valid token** (`SignInBeforeBody`, `adapters/auth.py`; Cayenne F-1096). The signing keys are kept between checks.
- **An archive is checked before and while it is read** (`io/readers/_archive.py`): how many files it holds, what they unpack to, and how much text one read keeps. Paprika's photos now have the budget the other libraries' have. A book is checked before it is unpacked.
- **A page's address is checked as `requests` reads it**, and a direct fetch checks the address it reached.
- **A page's tags and Markdown links are read in one pass** (`io/readers/_markdown_links.py`).

### 🔧 Changed
- **An import on the server may stay paused for ten minutes in all** (`config.MAX_PAUSE_SECONDS`), then resumes itself. The desktop app has no limit.

---

## [9.79.0] — 2026-12-27

Dish and Component are two tags a recipe can have both of, or neither. A new recipe is judged when it is imported, and everything that needs to know reads the tags.

### ✨ Added
- **A new recipe is judged Dish, Component or both at import** (`core/roles.py`, in the TAG stage), at most ten recipes to a request. The tags are links to the account's `role.dish` and `role.component` rows. A recipe with no ingredient lines is not judged. A judge that fails leaves the recipe untagged and the import does not fail for it: the failure goes to the server's log and is counted in the job's completion line there, not shown on the job.
- **After three groups of recipes in a row have failed, each tried twice (once when the quota is spent), the judge is asked no more in that import**, so one that hangs cannot hold up the other imports for an hour. The recipes left are untagged and logged the same way.
- **A restored backup gets the tags its `roles` states.** A restore makes no model call.

### 🔧 Changed
- **The recategorise job and the Meal and Course re-tag read the tags.** Meal and Course are kept only from a recipe tagged Component and not Dish: one tagged both, or not tagged, is offered them by recategorise. The re-tag fills them for recipes tagged Dish, those also tagged Component included, and leaves the rest alone. Both use only the owner's own links. The refusal to recategorise by Role now reads "Role is set in the recipe's editor, under Used as."
- **The REFINE prompt asks for `base_servings` outright.** Of 120 test recipes, the previous live prompt left 78 without a count, the prompt without the Used as question 103, and this one none. More imports will show an estimated count.
- The REFINE and facts replies were recorded again.

### 🗑️ Removed
- **`used_as` and `used_as_detected`** are gone from the package, with the question that asked for them in REFINE. There is no reader for them in old archives: a recipe restored from one arrives untagged.

**Deploy notes:** goes live the same day as, and after, Cayenne's Migration 1 (`20261228120000`): the re-tag script and this worker rely on the tags, and Cayenne's guard refuses Role links before it. Nothing to set.

---

## [9.78.4] — 2026-12-27

A scanned PDF is refused in words that say what to do, and a book with blank opening pages is no longer taken for one (#317).

### 🐛 Fixed
- **A PDF is judged a scan by all of its pages, not its first five** (`io/readers/pdf.py`). A scanned book with a text layer often opens with nearly blank pages, and a 1918 cookbook of 812 pages was refused for them. The reverse is caught too: a scan that opens with a typed page was read as that page alone. Reading stops at the page that settles the question.
- **The CLI and the desktop app name the book in a refusal.** A reader's sentence is written to follow the file's name, as the API writes it, but here it stood alone: "ERROR: has little or no extractable text". This covers every unreadable EPUB and PDF, not only scans.

### 🔧 Changed
- **The refusal of a scan says to run it through an OCR program first and use the copy.** It said only that the file "may be a scan without OCR".

**Deploy notes:** the API uses the same test, so it too now reads a book with blank opening pages, and transcribes or refuses a scan that opens with a typed page. Its own sentences do not change.

---

## [9.78.3] — 2026-12-27

A conversion's log lines carry the date and the UTC offset (#312).

### 🔧 Changed
- **The CLI's log and the desktop app's log panel start each line with `2026-12-25 07:07:49 -0800`**, not `07:07:49`. A long cookbook converts over several days, and the time alone did not say on which. The zone is a number because Windows spells the name out. Both take the format from `logging_setup.py`.
- **The message about a used-up daily quota names the day the wait ends**, not only the time.

**Deploy notes:** the API's own log format does not change; only its quota message does. A script that reads the CLI's log by its first eight characters must allow for the longer start. In Docker the log is in UTC unless `TZ` is set.

---

## [9.78.2] — 2026-12-27

The Dish and Component judge reads a cookbook variation as the dish it names.

### 🔧 Changed
- **Both questions of `core/roles.py` now say what a variation is.** A cookbook often writes out only what changes from another recipe ("proceed as for the master recipe"), so the judge saw a sauce or a stuffing and answered Component for *Boeuf au Gingembre*. It is now told to judge the finished food the title names. The Dish question also rules out a raw dough or batter. In a trial of 1,770 doubtful recipes and 400 others, all 23 variations found misjudged in the owner's library came out right, and 2 of the 400 changed.

**Deploy notes:** no deploy effect: no route or worker calls the judge. The library plan made with the old questions must be made again before it is applied.

---

## [9.78.1] — 2026-12-26

A long PDF's running headers no longer become recipe names, and the text is cut between recipes instead of at every page (#311).

### 🐛 Fixed
- **Running headers, footers and page numbers are left out of a PDF's text** (`io/readers/running_heads.py`). In BBQ USA the header "Birds on the Barbecue" became the title of a dozen entries. A running line is one that stands at the edge of the page, at about the same height, on at least three neighbouring pages. A scanned book's misread header is matched to its neighbours' ("Biros on the Barbecue", "2 3 6 C O I N G W H O L e H O G"), and a section's name beside the page number is one though it stands on a single page. On a 1918 cookbook's scan of 790 pages, more than nine in ten of its headers go. A line with a number other than the page's own ("Serves 4"), and a line of over 70 letters, are always kept. Every distance is a share of the page's height, and no word is looked for, so a page of any size and a book in any language are read alike.
- **A long PDF's pages are joined into chunks of up to `MAX_CHUNK_CHARS`**, as a short PDF's have been since 9.3.2. Each page was its own chunk, so a recipe that ran onto the next page reached the model in halves.
- **A chunk ends where a recipe starts** (`io/readers/pdf_headings.py`, `pdf_chunks.py`). A start is told by its shape: a short line, larger than the book's text or with white space above and below it, that does not end like a sentence or break into one. Of the headings near a chunk's end the most prominent is taken. A recipe can still be cut where a page shows no heading, or its columns are read out of order.

**Deploy notes:** none beyond the API deploy. A book already imported keeps its recipes until it is imported again.

---

## [9.78.0] — 2026-12-26

The library can be judged for which recipes are a Dish, a Component or both. An operator script does it; nothing a cook sees changes.

### ✨ Added
- **One judge, `core/roles.py`.** It asks the Decisions API two separate yes/no questions about each recipe: do people eat or drink it as it is, and is it made to be used in or with other dishes (an ingredient or part, or a condiment such as a chutney, a salsa or a pickle). Both can be yes (hummus, naan), and when neither is, the likelier one is given. The import does not use it yet. Two settings: `ROLE_MIN_CHANCE` (0.5), the chance of yes from which a role counts, and `ROLES_TIMEOUT_SECS` (30), the bound on one request.
- **`scripts/judge_roles.py`**, which judges the library and writes the answers as links to each account's Role categories, in separate steps. `sample` judges a list of recipes twice. `plan` writes every proposed change to a file and nothing to the database. `apply` writes exactly that file, and `undo` puts back what it replaced. A cook's own answer in the editor is never judged, and a tag a cook changed after the plan is left alone.
- `apply` and `undo` can be killed at any point and run again. Each recipe is read again just before it is written, so a cook's change made during the run stays. Its tags are recorded on disk before they are changed, and a tag is added before the old one is dropped. An apply that has been undone does not resume.

### 🔧 Changed
- **One function, `decisions.ask`, sends a Decisions request**, records its cost and checks that every answer was one offered. The aisle sorter, the region step, `retag_axis.py` and `region_table_check.py` each had their own copy; the two scripts gain the last check.
- `scripts/category_links.py` holds what the scripts that file recipes share: the client, the paging, and adding and dropping one link.

**Deploy notes:** no deploy effect: no route or worker calls the judge.

---

## [9.77.0] — 2026-12-24

The region step can run in shadow: on new recipes, recording what it would change and changing nothing.

### ✨ Added
- **`REGION_STEP`**, `off` (the default) or `shadow`. Any other value stops start-up, and the start-up log says which state it is in.
- **The region worker, `adapters/region_worker.py`**, built in `shadow` where the background workers run. At each poll it takes at most one recipe of the last 7 days whose lines are settled in its cook's language, runs the region step and records the result in Cayenne's `region_step_runs`. It changes no recipe, retries no run, and reads nothing while the owner's AI pause is on.
- **Its Decisions calls are recorded in `ai_usage`** under the action `region` and cost the cook nothing.
- The step's result now says whether it asked the Decisions API (`decided`).

**Deploy notes:** apply Cayenne's `20261224120000_region_step_runs.sql` first. This release does nothing until `REGION_STEP=shadow` is set beside `REGEN_WORKER_ENABLED`.

---

## [9.76.3] — 2026-12-24

"Apply to existing recipes" asks the model one group at a time.

### 🔧 Changed
- **A recategorise job makes one request per group per batch**, where it offered every chosen group in one request. The import already asks this way, because it measured more accurate (F-246). A job over several groups therefore makes more requests. The job row's `updated_at` is now refreshed after each request, so a longer batch is not taken for an abandoned one.
- A request that still fails on the batch's one retry skips the whole batch, as before. The endpoint, the prompt and the counts are unchanged.
- An accuracy test for the tuned categories (`scripts/measure_per_axis_tagging.py --set tuned`) saves every answer, and `--rescore` prints its report again without a paid call. Its first run, 162 requests on 2026-12-24, is in `scripts/measurements/`: every category the design suggests was found at least 90% of the time, and Gluten-free, Dairy-free, Vegan and Pescatarian were never given wrongly.

**Deploy notes:** none beyond the API deploy.

---

## [9.76.2] — 2026-12-24

A yield given as a weight is no longer read as a number of servings.

### 🐛 Fixed
- **"4 ounces mix, or 1 cocktail" is 1 serving, not 4.** `core/servings.py` knew containers and volumes but not weights, so "5 pounds" was stored as 5 stated servings and "500 g" as 500. A weight is now never a servings figure: the other figure given with it is used ("or 1 cocktail", "(about 20 sausages)", "or about 2 quarts"), and with none the yield goes to the tins and then the model's estimate, as "1 loaf" does. A weight that sizes a container ("1 lb jar") still counts the container.

### 🧪 Tests
- 20 weight cases in the shared fixture `tests/fixtures/servings_source_cases.json`. Cayenne's TypeScript twin takes the same rule and the same fixture.

**Deploy notes:** deploy the API. Stored recipes are not changed by the deploy.

---

## [9.76.0] — 2026-12-23

The food table and the region step, the groundwork for showing a recipe in the cook's country's ingredients.

### ✨ Added
- **A food table, `recipeparser/data/foods.yaml`**, with 49 drafted concepts (cure #2 among them): what each country sells, under which name, and how one product stands in for another. Every cell is `unconfirmed`, and an unconfirmed cell never changes an amount.
- **The region step, `core.region.step.adjust_for_region`**, with its conversions for curing salt, cream, gelatine, flour, raising agents and yeast. No route calls it yet.
- **`scripts/region_table_check.py`** lists the table's cells for the owner to confirm.
- A guarded product its source country does not sell (Prague Powder #1 in a German recipe) is kept as written with a note, never read as the product sold there instead.
- The desktop build ships the table (`recipeparser.spec`).

**Deploy notes:** no deploy effect: nothing calls the step.

---

## [9.75.3] — 2026-12-23

A recipe's picture is made by Nano Banana 3, at half the price per picture.

### 🔧 Changed
- **`GEMINI_IMAGE_MODEL` defaults to `gemini-nano-banana-3`** (stable, released 2026-12-08), in place of `gemini-3.1-flash-image` (Nano Banana 2). A 1K image costs $0.0336 against $0.067. Nano Banana 3 is served by Google's Interactions API, so `core/picture_gen.py` calls `client.interactions.create` instead of `generate_content`. It still asks for one square image, now 1K and JPEG, with a 60 s bound on the whole call (seconds now, not milliseconds). It sends `store=False`, because the API otherwise keeps every interaction, and so the recipe it describes, on Google's side for 55 days. Nano Banana 2 also works through this call, so `GEMINI_IMAGE_MODEL=gemini-3.1-flash-image` still switches back.
- **The Interactions client raises its own errors**, which only private SDK modules export and which are neither `google.genai.errors.APIError` nor httpx's timeout. `picture_gen` turns them into `PictureServiceError` (with `busy` for a 429) and `PictureTimeoutError`, and the generate endpoint answers them as before: 503 "busy" for a rate limit, 503 "unavailable" for any other refusal or no connection, 504 past the timeout. An interaction that is not `completed`, or has no image, is a `NoPictureError` (422) naming its status and errors.
- **`usage.record_interaction`** records an Interactions call's `total_input_tokens`, `total_output_tokens` and `total_thought_tokens` into `ai_usage`, where generate_content's `*_token_count` fields went.

### 🧪 Tests
- `tests/unit/test_picture_gen.py` pins the request (model, square 1K JPEG, `store=False`, timeout in seconds), the base64 image, each error's translation, and the usage record. `tests/unit/test_usage.py` pins `record_interaction`. The generate endpoint's tests raise the new errors.
- Checked by hand on 2026-12-23 with a real key: one Shakshuka picture from each model through the new call, both 1024 × 1024 JPEGs, Nano Banana 3 in 12.2 s and Nano Banana 2 in 7.4 s.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release. A server whose environment sets `GEMINI_IMAGE_MODEL` keeps that model; unset it to take Nano Banana 3.

---

## [9.75.2] — 2026-12-23

A bot wall Jina read with a refusal status is the site's refusal at any length.

### 🐛 Fixed
- **A wall-titled page Jina got with a refusal status names the site, however long** (follow-up to 9.73.1, found in its post-merge check). iambaker.net gives Jina Cloudflare's "Just a moment..." wall with HTTP 403: 1,577 characters, over `SHORT_PAGE_CHARS`, and with no "Ray ID", so neither the short-page rule nor `looks_like_bot_challenge` caught it and a cook's import of 2026-12-17 ended "came back almost empty". A page whose Jina header names a 401, 402, 403 or 451 and whose title is a wall's ("Just a moment", "Attention Required", "Access denied", "Access blocked", "Access to this page has been denied", "Security Verification") now raises `SiteRefusedError` (`site_blocked`, the host named) unless the direct fetch reads the page. A page with a wall's title but no refusal status is still read.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release.

## [9.75.1] — 2026-12-23

Installing the Windows app over an older version removes the old version's program files.

### 🐛 Fixed
- **An upgrade left the old bundle behind.** The installer copied the new files over the old ones and removed nothing, so 9.74.0 installed over 4.0.0 kept 1,187 old files (about 82 MB), and its title bar read "RecipeParser v4.0.0" from the old `recipeparser-4.0.0.dist-info`. `installer.iss` now clears `{app}\_internal` before it copies the new files (`[InstallDelete]`). Settings in `%APPDATA%\RecipeParser` are not touched.

### 🧪 Tests
- `tests/unit/test_installer_cleanup.py` holds the clean-up to `_internal` and nothing wider. `tests/smoke_test_exe.py` fails a release whose bundle puts anything but the exe outside `_internal`, where the clean-up would miss it.

**Deploy notes:** nothing for the API. The fix is in the installer, so it reaches a desktop with the next released installer: a new minor version, or `v9.75.1` tagged by hand. Installing that version also clears what earlier upgrades left.

---

## [9.75.0] — 2026-12-23

A foreign recipe is read, kept and stored in its own language at every stage of an import, so that its translation has an original to start from.

### 🐛 Fixed
- **A foreign EPUB no longer loses chapters.** The test of whether a chapter holds a recipe knew English words only. Where one chapter of a German book passed it by accident ("Gramm", "ml", "Methode"), every other chapter was dropped unseen. It now knows French, German, Italian, Spanish and Dutch too (`core/recipe_words.py`), and reads a chapter in any other language rather than drop it. The log says how many chapters were read.
- **A short foreign recipe gets its language.** The detector cannot decide on a few lines ("25g tomate frito", "4 lonchas jamón york"), so the recipe was stored as `und` and never translated. Each recipe's own words are now read after EXTRACT (`recipe_language`), and where the detector is unsure its cooking words decide.
- **A page's frame no longer names the recipe's language.** A stated language that is only the cook's own, or English, gives way to a recipe whose words are near certainly another language. Any other stated language still wins over detection.

### 🔧 Changed
- **EXTRACT is told never to translate, and is held to it.** A recipe that comes back in another language than its source is extracted once more, then dropped and named ("it was translated instead of copied") as a rewritten one is.
- **A title REFINE translated or made up is the source's own again.**

**Deploy notes:** deploy the API, and release the desktop app. A recipe already stored as `und` or under a wrong language keeps it until it is imported again.

---

## [9.74.1] — 2026-12-23

A recipe that rests "une nuit" is no longer refused as a changed number when its translation says "for one night".

### 🐛 Fixed
- **The numbers check read a one in "for one night"** that no original writes: "une nuit", "eine Nacht" and "una notte" are articles, and "overnight" has no number. A faithful translation was refused as `numbers_changed`. English "one night" now writes no number (`core/number_words.py`). "Two nights" still writes its two, and "one night and a half" its one and a half.

**Deploy notes:** deploy the API, then press Translate again on a recipe that stopped.

---

## [9.74.0] — 2026-12-22

A recipe's link is stored clean, and where it came from is the four citation facts alone (Cayenne F-1109, source integrity design 2026-12-20, Release 1).

### ✨ Added
- **One cleaning rule for every link an import writes** (`core/citation.py`, `clean_source_url`): the fragment goes, and so do the tracking parameters `utm_*`, `fbclid`, `gclid`, `dclid`, `msclkid`, `mc_cid`, `mc_eid`, `igsh`, `igshid`, `sfnsn`, `jplx`, `_ga` and `si`, in any case, and empty ones. Every other parameter stays in order (`?p=123`, `?id=`). Text that is not an `http(s)` address is no link. `assemble()` applies it, so a URL, a file and a restore are all cleaned. `tests/fixtures/source_url_cleaning.json`, kept in both repositories, holds it to Cayenne's `cleanSourceUrl`.
- **A restore of an archive made before the citation columns keeps its citation**: its `_cayenne_meta.source` and link are read by the readers' own rule (`source_citation`, now in `core/citation.py`), so "The Food of Sichuan — Fuchsia Dunlop" restores as the book, not as nothing.

### 🔧 Changed
- **No import writes the free-text `source` column.** The row, a Cayenne archive's `_cayenne_meta` and every reader's `SourceMeta` leave it out. A Paprika export's own `source` field is now the citation's one line ("Title — Author", or the title). `CayenneRecipe.source` stays, read-only, for old archives.
- **An untitled book and an "EPUB/PDF Auto-Import" string have no key**: `unknown-book` is no longer written (`UNKNOWN_BOOK_KEY` is deleted).
- **`host_of` is the one host rule**: lower case, no userinfo, no port, no leading `www.`, and an international name in its ASCII form (`bücher.de` is `xn--bcher-kva.de`). It matches Cayenne's `hostOf` for the shared fixture's cases; Python's IDNA 2003 codec and the browser's UTS #46 differ for some names (`ß`, `ς`, a zero-width joiner), which the fixture does not hold. `tests/fixtures/citation_keys.json` gains its host cases.
- Both archive writers build Paprika's `source` field with one helper, `core.citation.paprika_source`.
- `scripts/restore_source_urls.py` cleans a link before it writes it, and `scripts/backfill_paprika_metadata.py` no longer fills `source`.

### 🧹 Removed
- `scripts/backfill_sources.py` and its test: its work is done, and it wrote `source`.

### 🧪 Tests
- The Paprika contract archive is Cayenne's current one: nine recipes, among them the foreign-language four and a cited book whose `_cayenne_meta` carries the four facts and no `source`. Its Paprika `source` is "Title — Author", and a test reads that entry with its `_cayenne_meta` removed: it restores as the book. `tests/fixtures/cayenne_contract_rows.py` transcribes all nine.

**Deploy notes:** deploy the API, and release the desktop app (a new minor). Merge after Cayenne's source-integrity client pull request. Cayenne's migration that drops `recipes.source` comes two weeks later, once every desktop install is updated (Release 2): an older desktop build fails each import loudly after it.

---

## [9.73.4] — 2026-12-22

The repository has no ruff finding left, and CI now holds all of it to ruff. No change to the package's behaviour.

### 🧹 Cleanup
- Cleared the 134 older ruff findings in `tests/`, `scripts/` and `tools/` (Phase 5 of `docs/architecture/ACF_ROADMAP.md`):
  - 66 long lines are wrapped. Split strings use implicit concatenation, so they are unchanged.
  - 37 import blocks are sorted, and 20 unused imports removed.
  - `tests/test_gemini_cayenne.py`'s mid-file imports moved to the top.
  - `tests/test_cli.py` drops an unused path variable.
- Three `noqa` comments are left:
  - `tests/live_cli_test.py` and `tests/live_gui_e2e.py` import after putting the repository on `sys.path`.
  - `tools/build_golden_corpus.py`'s docstring keeps a shell command on one line so it can be pasted.

### 🔒 CI
- The `ruff` job runs `ruff check .` on the whole repository. `scripts/ci/ruff_changed_lines.py`, which held only changed lines to the rules while the older findings stood, is removed.

**Deploy notes:** nothing to deploy beyond the image a merge rebuilds; tests, scripts and CI only.

## [9.73.3] — 2026-12-22

The service, CI and the lock move from Python 3.11 to 3.14. 3.11 gets security fixes only, and its end of life is October 2027. The deprecation warnings 9.73.2's lock raised are cleared, and CI audits the lock.

### 🔧 Changed
- `.python-version` names 3.14, and the image is `python:3.14-slim-bookworm`. It stays on bookworm (OpenSSL 3.0) for the reason the Dockerfile gives: trixie's OpenSSL 3.5 handshake is challenged by Dotdash Meredith's Cloudflare.
- `pyproject.toml`: `requires-python = ">=3.14"`, ruff's `target-version` is `py314`, and mypy's `python_version` is `3.14`.
- The unit-test matrix is `['3.14']`. 3.15 waits until lxml publishes wheels for it; 6.1.0 has none.
- `requirements.txt` is compiled for 3.14 (`PYTHON_FLOOR = "3.14.0"`). pyyaml moves from 6.0.1 to 6.0.5, the first release with wheels for 3.13 and 3.14. networkx 3.7 and numpy 2.5.5 lose their 3.11 alternatives. Every locked package ships a 3.14 wheel for Linux x86_64 and Windows x86_64.
- `README.md` names 3.14.

### 🧹 Cleanup
- The 20 `status.HTTP_422_UNPROCESSABLE_ENTITY` uses in `ingest_api.py`, `jobs_api.py`, `recipe_images_api.py` and `shares_api.py` become a module `HTTP_422 = 422`, as `household_api.py` already has it: Starlette 1.11 warns that the name is deprecated. The status codes are unchanged.
- PyMuPDF is imported as `pymupdf`, not `fitz`, in `gemini.py`, `io/readers/image.py`, `io/readers/pdf.py` and the tests: PyMuPDF 2.3 warns that the `fitz` name will be removed. Same module, same calls.
- `tests/unit/scripts/test_retag_axis.py` closes the plan file it reads (a `ResourceWarning`).

### 🔒 CI
- The `dependencies` job runs `pip-audit` over every pin in `requirements.txt`. It ignores GHSA-rr9w-vmjp-9cg9 (Pillow `ImageMath`, no fix released), which RecipeParser cannot reach because it never calls `ImageMath`. That was the one finding of the first audit (2026-12-22).

**Deploy notes:** deploy the API; the image is rebuilt on Python 3.14. master's ruleset requires `Unit tests (Python 3.11)` and `Unit tests (Python 3.12)`. Before this merges it must require `Unit tests (Python 3.14)` instead. Server-only: a patch release, no desktop release. The next desktop installer will be built on 3.14.

## [9.73.2] — 2026-12-22

Renovate's Python non-major group (#285), made installable, and EPUB2 books still open under EbookLib 0.21.

### 🐛 Fixed
- **An EPUB2 book opens under EbookLib 0.21.** 0.21 split `ebooklib/epub.py` into modules and no longer re-exports `parse_string` from `ebooklib.epub`, so `_TolerantEpubReader._parse_ncx` raised `AttributeError` and every book with an NCX would have failed as "could not be opened as an EPUB." It now takes `parse_string` from `ebooklib.utils`, where 0.18 had it too. Ten `tests/test_epub.py` tests caught it. 0.21 reads an NCX without a `navMap` as an empty TOC itself, but still fails on one that holds no element or is not XML, so the tolerant reader stays.

### 🔧 Changed
- `requirements.txt`: anthropic 2.14.0 → 2.23.0, google-genai 2.8.0 → 2.34.0, ebooklib 0.18 → 0.21, beautifulsoup4 4.12.2 → 4.15.0, pydantic 2.11.9 → 2.14.4, fastapi 0.165.0 → 0.168.3, starlette 1.10.0 → 1.11.2, uvicorn 0.55.0 → 0.58.0, pymupdf 2.2 → 2.3, supabase 2.34.1 → 2.34.3, and patch releases of the rest. `six` leaves the lock (EbookLib 0.21 dropped it).
- `tenacity` stays at 9.1.4: Renovate's 9.2.1 cannot install beside google-genai, which requires `tenacity<9.2.0` up to its newest release (3.12.0).
- `networkx` 3.7 and `numpy` 2.5.5 need Python 3.12, so the lock keeps 3.6.1 and 2.4.6 for Python 3.11 (the image's) and takes the new ones on 3.12, as `lock_requirements.py` writes it.
- anthropic and google-genai changelogs read across the jump: no change touches RecipeParser's calls. The beta headers RecipeParser sends (`task-budgets-2026-03-13`, `server-side-fallback-2026-07-01`) are not among those anthropic removed; google-genai's raised default HTTP timeouts do not apply, since every RecipeParser call sets its own.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release.

## [9.73.1] — 2026-12-22

A site that refuses automated readers is named as such when Jina read its refusal page, rather than "came back almost empty".

### 🐛 Fixed
- **A short page Jina got with a refusal status is the site's refusal** (Cayenne bug reports `ca7e047b` and `d01ee4ea`). ah.nl (Albert Heijn's Allerhande) answers every automated reader with Akamai's "Access blocked" page and HTTP 403, a browser at the same address excepted: Akamai judges the client, not the IP. Jina rendered that page as 476 characters and noted the 403 in its `Warning: Target URL returned error 403` header; the reader kept those characters, so the job ended "came back almost empty" with no `error_reason`, and one cook tried again. A page shorter than `SHORT_PAGE_CHARS` whose Jina header names a 401, 402, 403 or 451 now raises `SiteRefusedError` (`site_blocked`, the host named) unless the direct fetch reads the page. A page that long with such a status is still read as content. ah.nl still cannot be imported by link; the message asks for the recipe's text.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release.

## [9.73.0] — 2026-12-22

A foreign recipe's old weights and cups keep their size.

### ✨ Added
- **A measure of one agreed size is written in grams before a translation** (`core/fixed_measures.py`): the Dutch pond (500 g) and ons (100 g), the German Pfund (500 g), the Italian etto (100 g), and the French livre (500 g) where the source states a country that uses it. Translated as "pound" and "ounce" they read as 454 g and 28 g, and the numbers check compares no units. The original the cook can open is stored untouched. The AI chooses no size.
- **A Dutch recipe in "ons" is translated.** It stopped as `not_translatable` since 9.72.0. The check still doubts an amount of ons the table does not understand ("2 flinke ons").

### 🔧 Changed
- **A recipe first written in French, German, Italian, Spanish or Dutch measures by EU** unless it, its site or its country names another system, so its cups are 250 ml where Cayenne took them for US ones (237 ml). A cook's own choice still wins.
- **A translation's words are no evidence of a measuring system**: "all-purpose flour" is the translator's. A size the recipe states or its site still is.

**Deploy notes:** none. A recipe already translated keeps its text; its system is settled at its next regeneration. A Dutch recipe that stopped over "ons" is translated when its cook presses Translate again.

---

## [9.72.1] — 2026-12-22

A foreign recipe's times and servings are read.

### 🐛 Fixed
- **Prep, cook and total times in French, German, Italian, Spanish and Dutch become minutes** (`core/foreign_spans.py`): "10 minuten", "1 Std. 20 Min.", "une demi-heure", "2 ore e mezza". They were kept as text only, and "1,5 uur" read as one minute. An abbreviation's full stop ("20 min.") no longer loses the time, in English too.
- **A foreign yield is read as an English one is**: "voor 4 personen" is 4, where its number was lost to an estimate, and "1 taart", "1 Kuchen" or "1 torta" is a bake to estimate, where it counted as one serving.

These are read once, at import, from the source's own words, so a translation did not mend them. The text stored stays the source's. `durations.py` and `servings.py`, the contract with Cayenne's twins, are unchanged.

**Deploy notes:** none. Recipes already imported keep what they have. Server-only.

---

## [9.72.0] — 2026-12-22

Dutch recipes are translated.

### ✨ Added
- **Dutch joins the translatable languages** (`TRANSLATABLE`, now en, fr, de, it, es, nl), with its number words, its phrases and three recipes in the numbers check's corpus. "Anderhalf", "tweeënhalf", "drie kwartier", "een halfuur", "in vieren" and "doormidden" read as the amounts and cuts they are; "zeven" is not a seven where it means to sift.
- **"Één" is a number and "een" the article.** `_fold` keeps the accents of that one word.
- **"In one go" writes no one** in an English text, in any translation: it is how, not how many.
- **A Dutch recipe that measures in "ons" is not translated.** An ons is 100 g and a translation would call it an ounce (28 g), so the check doubts it and the delivery stops as `not_translatable` before any call.

### 🐛 Fixed
- **A whole before a glued part is kept.** "1 dreiviertel Tasse" read as 3/4, so a German recipe's translation could lose the 1 unseen; it reads as 1 3/4.

**Deploy notes:** none. A Dutch recipe that already stopped as `not_translatable` is translated when its cook presses Translate again. Server-only: no desktop release.

---

## [9.71.0] — 2026-12-21

Recipes are translated into the cook's language. The third part of Cayenne's foreign-language recipes work (spec D3, D6, D7, D11, D12).

### ✨ Added
- **The delivery worker** (`DeliveryWorker`) translates every recipe whose original waits for its cook's language (`recipe_originals.delivery = 'pending'`). It claims a batch of five through `claim_deliveries`, translates each with one Gemini call attributed to the owner under `translate`, checks the numbers, and hands the result to `deliver_recipe`, which spends the cook's slot only on a translation that lands. A changed master is reported without an AI call; a language that cannot be translated, an original the numbers check cannot read or doubts, or a cook with no slot left, stops at once; paused AI or a used-up quota releases the claim and counts no try, and so does a Gemini that still will not answer when its back-off gives up (a server error, or a rate limit that is not the daily quota: `ModelUnavailableError`), whose claim is left to lapse and tried again, so an outage of a few minutes stops no delivery. A failed call (a timeout, another refusal), a malformed reply, a refused translation or an error on landing counts a try, so the same call is never paid for at every lease; the third stops the delivery. A translation starts only while its call, up to the Gemini client's own timeout, still fits the claim's lease. It runs under the heavy slot, two at a time, so translations wait while an import runs, and only when `DELIVERY_WORKER_ENABLED` is set beside `REGEN_WORKER_ENABLED` (off by default; the start-up log says which).
- **`translate_recipe`** (`core/translation.py`): one call translates a recipe's source text, and the reply must have the input's shape (the same columns, lists as long, no blank where the original has text), else `TranslationShapeError`.
- **`POST /recipes/{recipe_id}/translate`** (Translate again): `{ result }`, one of `queued`, `changed`, `no_allowance`, `refused`; 404 for a recipe that is not the caller's. It is gated as AI work, with its own window (10 an hour, 30 a day). A caller with no allowance row is answered `no_allowance` before the gate, which would call it paused.
- **`POST /shares/{share_id}/translation-count`** (with the items skipped so far) and **`GET /household/recipes/{recipe_id}/translation-count`**: `{ needs_translation, slots, slots_left }`, at most how many recipes would wait for translation, before Accept or Copy. `slots_left` is `null` for an exempt account and 0 for one with no allowance.
- **A restore brings back the recipe's original.** A Cayenne archive's `_cayenne_meta` may carry the master's `language`, `source_region`, `source_region_from` and `original`; the original is written with the recipe through `write_recipe`'s `p_archive`, with its delivery state and hash, and the master's text is written exactly as archived so it reads as unchanged. A restored translation is never free. An original that does not fit is dropped with a warning that quotes no text, and the recipe is restored without it. Archives written by this version hold the master's language and region.

### 🔧 Changed
- **The numbers check reads recipe phrasing.** "A fuoco medio", "temperatura media", "deux heures et demie", "un uovo", "tagliare in due", "1 h 30", dish names such as "quatre-quarts" and the like no longer refuse a faithful translation, and a cut, a place, the middle and an ordinal are values of their own, so none can stand for an amount. Over a hand-written corpus of twelve recipes in Italian, French, German and Spanish, no faithful line is refused and no corrupted one passes. Other readers of number words are unchanged.
- **The numbers check compares a list column item by item** (ingredient lines, steps), and a text column whole: "1 Ei", "2 Eier" translated as "2 eggs", "1 egg", or two lines' amounts swapped, is refused, where counting the column's values together passed it. Lists of other lengths are refused.
- **A translation into a language whose decimal mark is a point writes a point**: "1,5 kg" or "1,5 hours" into English refuses its column; a thousands group ("1,500 g") never does.
- **A fraction over nought ("3/0") and a figure too long for a float are doubts**, which refuse their column, where they raised.
- **An original the numbers check doubts stops before any call** ("tagliate in mezzo", "un terzo bicchiere", "3/0"): the check would refuse every translation of it, so its delivery stops as `not_translatable`, with no call, no try and no slot, where it took three paid calls and stopped as `numbers_changed`. `read_side` names the columns, never their text. None of the corpus's twelve originals stops.
- **The share worker's picture test asks `recipe_duplicate_of`**, so a recipe shared back to a cook who already has it, through any chain of unchanged copies, stores no second picture.
- **A worker's failed poll, a sharing or household function's error and a failed share item are logged as the error's type, code and frames, never its message**, which can quote a recipe. An error raised while handling another names both.
- **A restore keeps a region only with a known origin**; a region with no origin is the cook's own, and an unknown origin drops both.

**Deploy notes:** Cayenne's migration `20261221200000_recipe_originals_complete` must be live first: without it every share item fails, both counts answer 503, and a restore that carries an original fails; and it needs `scripts/backfill_originals.py --live` to have run to the end, as 9.70.0's notes say. Deploy the API with `DELIVERY_WORKER_ENABLED` unset: nothing is translated yet. Set `DELIVERY_WORKER_ENABLED=1` only when Cayenne's screens for translation (PR F) are ready; the worker also needs `REGEN_WORKER_ENABLED=1`, which runs the worker loop. Once it is set, every delivery left pending since 9.70.0 is translated, and charged a slot of its cook's allowance where it is not free. Server-only: no desktop release.

---

## [9.70.0] — 2026-12-21

Every recipe gets its original, and the AI work learns the cook's language. The second part of Cayenne's foreign-language recipes work (spec D1, D3, D5, D10).

### ✨ Added
- **A recipe and its original are written together** through the database function `write_recipe` (Cayenne migration `20261221120000`), in one transaction, so no recipe is left without its original. `write_recipe_to_supabase` takes `ai_processed`, which marks a queued translation free of charge when the import already spent an allowance on the recipe. `language`, `source_region` and `source_region_from` go in as arguments, never as keys of the row.
- **Where a recipe's region came from is recorded.** `source_region_from` is `stated` when the source named the region and `measures` when its measuring system implied it; it is `None` exactly when there is no region, and `IngestResponse` refuses any other pair.
- **The `translate` action** joins the usage log and the rate windows (10 an hour, 30 a day). Nothing calls it yet: the delivery worker arrives later.
- **`scripts/backfill_originals.py` (D10)** gives every recipe already in the library its original, through `backfill_original`. It detects the language from the recipe's own words with the local model (no AI call), labels the kind (`found` or `received` for a recipe never edited, `as_of_migration` for any other), queues no regeneration, repeats until a pass finds none, and reports a failed recipe by id. A dry run, the default, makes one pass and writes nothing. It prints no recipe title or text.
- **`ClaimContractError` and `ProfileReadError`**: a claim row that lacks what its function promises, and a profile that could not be read, each fail loudly with their own message.

### 🔧 Changed
- **A region counts only when it is a real country code** (ISO 3166-1, from CLDR's territory list). `en-UK` reads as `GB`; `en-XX`, `en-EU` and `es-419` name no country and give none.
- **The workers read under the recipe's language and region.** Regeneration and the facts queue take them from the rows the claim functions return.
- **An import and every page or picture fetch use the cook's own base language** (`profiles.base_language`), no longer `en`.
- **One allowance rule.** The import gate refuses on Cayenne's `allowance_left` alone, the same expression the database spends by.
- **A package size in a line edited under a space-grouping language** (French, Swedish) closes up only a leading figure that is the line's own amount, so "1 400 g burk" with an amount of 1 keeps its 400 g as a size.
- **The correction scripts write the original** through `correct_recipe_text` and skip a recipe that has no original: run `backfill_originals.py` first. `backfill_title_case.py`, `backfill_durations.py` and `backfill_paprika_metadata.py` no longer write a recipe's source text themselves.

**Deploy notes:** Cayenne migration `20261221120000` must be live first (it is). Deploy the API; dry-run `python scripts/backfill_originals.py`; wait for Cayenne's small correction to `backfill_original` (it will imply the region from the detected measuring system too, and leave `body_rev` unchanged), which must be live before `--live`; then run `--live` until a pass finds none; run it again just before Cayenne's next migration, because shared copies get no original until then. The run labels every recipe (`language`, and a region where the measuring system implies one), so every device downloads its recipe rows once more. It makes one request a recipe and takes many minutes. A recipe with a double-encoded body column is reported by id and left: repair it first. Server-only: no desktop release.

---

## [9.69.2] — 2026-12-21

An edited recipe is regenerated again.

### 🐛 Fixed
- **Every regeneration failed since 9.69.0.** `refine()` came to require the convention its figures are read under, and the regeneration worker did not pass one, so an edited recipe kept its old derived data. The worker now passes the language and region `claim_stale_recipes` returns with each recipe. Its tests replaced `refine()` with a mock that took any arguments; they now use one with the real signature.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release. Needs Cayenne migration `20261221120000`, which is live.

---

## [9.69.1] — 2026-12-21

A recipe is no longer lost to one character the database cannot hold.

### 🐛 Fixed
- **A null character in a recipe's text no longer costs the cook the recipe** (Cayenne F-1101). Postgres refuses U+0000 in `text` and `jsonb`, so one in any field failed the recipe's insert and the import counted it as skipped. `write_recipe_to_supabase` now takes it out of the whole row, and `build_update` does the same for a regeneration's write-back (`core/db_text.storable_text`). Nothing else in the recipe's text changes.
- **Half a surrogate pair (a broken emoji) is taken out in the same place.** It cannot be encoded as UTF-8, so the request was never sent. The job row's cleaning (`job_row_text`, F-1098) now drops it too, so it no longer costs the import its ending.

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release.

---

## [9.69.0] — 2026-12-20

A recipe's figures are read under its own language and region, and each chunk's language is detected. The first part of Cayenne's foreign-language recipes work (spec D3).

### ✨ Added
- **Figures read under a convention** — a language and a region, whose decimal mark and digit grouping come from the CLDR locale data through Babel (`recipeparser/core/convention.py`). A comma or point before one or two digits that end the figure is a decimal everywhere; only a three-digit group depends on the convention. Where the language is unknown, extract's check takes both readings of a three-digit group, and where the region is unknown a decimal comma elsewhere in the text makes its three-digit groups decimals.
- **Per-chunk language detection** with py3langid, before extract, so an archive is detected recipe by recipe. A language the source states steers the reading instead: a page's `<html lang>` or its schema.org `inLanguage`, an EPUB's `dc:language`, a JSON-LD file's `inLanguage`. When the detector cannot decide, or a language has no convention to read under, the language is `und`; an `und` chunk's extract check reads under no language, every other reader under the base language.
- **`language` and `source_region` on `IngestResponse`** and so on the API response: the recipe's language as stated or detected (`und` when undetermined) and the region of its original text. Not written to the row yet.
- **The numbers check** (`recipeparser/core/numbers_check.py`): `numbers_refused` compares a translation with its original column by column, both ways and counting each value, each side under its own convention, with an exact reader (one value per figure, number words from the side's language only; a hundred or a thousand reads with its tens, "trois cent cinquante" 350, and only horizontal spaces, or a hyphen between two letters, join number words into one number). A glued number the table does not hold ("hundertundfünfzig") refuses its column, and `translatable` with the list `TRANSLATABLE` (English, French, German, Italian, Spanish). Not yet called: the delivery worker arrives later.
- **Number words for French, German, Italian and Spanish** in the one table keyed by language (`recipeparser/core/number_words.py`): cardinals to ninety-nine with their compounds, the one-word hundreds and thousands ("zweihundertfünfzig", "duecento", "quinientos", "zweitausendfünfhundert", "milleduecento"), the common fractions ("mezz'ora", "zweieinhalb"), and every word also without its accents ("veintidos"). A starting table, tuned later against a corpus of translated recipes. A word that is also an indefinite article ("un", "une", "ein", "eine", "una") is not read as one.

### 🔧 Changed
- **English "1,000" is a thousand in extract's check** (`unmatched_numbers`), no longer 1.0.
- **An English lead "1,500 g" is 1500 g** in `measure_words`, no longer 1.5 g.
- **A German "1.500 g" is 1500 g.**
- **A second measure in brackets, after "x" or with "each", and every later figure** is read under the line's convention, as its lead amount is: a French "(1 500 g)" or a Swiss "(1'500 g)" after the food is 1500 g.
- **`measure_facts` reads a line's lead and its "plus" amount under the convention**: English "1,500" is 1500 and "1,5" is 1.5, where only a point was read before.
- **Extract's check on an `und` chunk reads under no language**: `unmatched_numbers` then takes both readings of a three-digit group and every language's number words, so a French, German, Italian or Spanish word passes as the value it spells. `unmatched_numbers` takes its convention explicitly. Under no language, a second, different mark after a group is the decimal mark: "1,500.500" is 1500.5.
- **Every page fetch asks in the base language**: the URL reader, share links, the picture fetch, the page-meta GET and the look and find checks send `Accept-Language` with the base language (`en`), no longer `en-US,en;q=0.9`.
- **The desktop build bundles py3langid's model and Babel's locale data** (`recipeparser.spec`), which both read by package-relative path, and numpy, which py3langid imports.

**Deploy notes:** deploy the API. A minor release: no desktop release yet (the desktop build is unverified with these changes).

---

## [9.68.2] — 2026-12-20

Two fixes to what an import tells the cook, from 9.68.1's review.

### 🐛 Fixed
- **A book recipe that keeps the chunk's picture reports no lost picture** (Cayenne F-1097). `RecipePictures.book_picture` falls back to the chunk's picture when the recipe's own photo cannot be stored, and now notes the `not_stored` loss only when there is no chunk picture to fall back on.
- **A null character in a recipe's title no longer costs the job its ending** (Cayenne F-1098). Postgres refuses U+0000 in `jsonb` and `text`, so the terminal update failed and the job was ended as interrupted with its counts lost. `JobSink.finalize_payload` now takes every control character but tab, newline and return out of the payload's strings, in one place (`job_row_text`).

**Deploy notes:** deploy the API. Server-only: a patch release, no desktop release.

---

## [9.68.1] — 2026-12-20

An import says why a recipe came in without its picture.

### ✨ Added
- **The job row's `pictures_lost`** — `{count, items: [{label, code}]}`, written with the job's terminal update (Cayenne F-1081). `code` is one of nine reasons a picture was lost; `items` is capped like the other lists, `count` is not. Present only when a recipe was written without its picture.

### 🐛 Fixed
- A lost picture is reported only for a recipe that was written, and once, across retries and second passes. A URL page's picture lost at read time counts only if a recipe of the job was written, and is handed over once on the success, cancel and error paths alike.
- A failed recipe write returns False, never None. A chunk result with recipes but no loss list now fails loud and does not pass as "no losses".

**Deploy notes:** deploy the API only after Cayenne's `20261220120000_ingestion_job_pictures_lost` migration is live in production (it is, since 2026-12-20, Cayenne #847); before that PostgREST refuses the terminal update. A patch release: no desktop release.

---

## [9.68.0] — 2026-12-20

A Plan to Eat recipe's section headings import as headings, and a new desktop release (owner's ruling, 2026-12-20). The minor version cuts a desktop release that brings every importer change since v9.67.0: Crouton import (9.67.1), a JSON-LD file copied with its `<script>` tag (9.67.2), and this fix.

### 🐛 Fixed
- **`PlanToEatReader` reads a line that starts with a comma as a section heading** (owner's yes, 2026-12-20, after a real-looking export showed headings written as ", Heading"). In the Ingredients and Directions cells such a line becomes the heading's name alone on its own line, the way `CroutonReader` writes a section, and REFINE marks it. A line that is only a comma is dropped; a comma inside a line is untouched. New synthetic fixture `tests/fixtures/plan-to-eat-headings-synthetic.csv`.

**Deploy notes:** deploy the API.

---

## [9.67.2] — 2026-12-20

A recipe file copied with its `<script>` tag still on imports.

### 🔧 Changed
- **`JsonLdReader` reads a `.json` or `.jsonld` file that holds the JSON-LD inside its `<script type="application/ld+json">` tag**, as a cook gets when copying it from a page's source (owner ruling 2026-12-20, after a public test file was refused as "is not readable JSON."). A file that opens with `<` is read as the link path reads a page: every JSON-LD script, a broken one skipped, through `url.json_ld_script_documents` (split out of the page walk, which now uses it too). Markup with no readable JSON-LD script still fails with "is not readable JSON." No change to which files are recognised: a `.html` upload is refused as before.

**Deploy notes:** deploy the API.

---

## [9.67.1] — 2026-12-20

RecipeParser reads a Crouton export and a shared Crouton recipe.

### ✨ Added
- **Crouton import** (`.crumb` and the zip export) by `CroutonReader` (`recipeparser/io/readers/crouton.py`): one chunk per recipe through the full pipeline. A `.crumb` is one shared recipe and keeps the upload ceiling; the `.zip` export is a library, exempt from it, and each entry is bounded at 50 MB. The format was learned second-hand, from synthetic fixtures and no real export, so the owner checks one real `.zip` and one shared `.crumb` before merging.

### 🔧 Changed
- **The zip sentence** now names three exports: "Cayenne can read a .zip only when it is a Recipe Keeper, Copy Me That or Crouton export."
- **Mela and Crouton share one picture decoder**, `_pictures.decode_picture`, with no copy left in `mela.py`.

**Deploy notes:** nothing to deploy beyond the usual release. Before merging, check one real Crouton `.zip` and one shared `.crumb`.

---

## [9.67.0] — 2026-12-19

A cook can choose one of the recipe page's own pictures for a recipe (Cayenne F-1080), and every picture is decoded through one bounded path.

### ✨ Added
- **`GET /recipes/{recipe_id}/image/page`** lists the pictures on the recipe's web page as `{ pictures: [{ token, preview }], missed }`: up to 8, each a base64 JPEG preview within 320 pixels and a signed token, fetched four at a time. It stores nothing. 404 when the recipe is not the caller's (before any fetch), 422 when it has no web page, 429 when a GET is already in flight or the rate window is spent, 503 when the token key is not set or the page cannot be read, 502 when pictures were found and none was usable. A page with no pictures is a 200 with none.
- **`POST /recipes/{recipe_id}/image/page`** takes `{ token }` and answers the picked picture as a JPEG within 1600 pixels. It stores nothing and does not read the page again; the cook then stores it with `POST /recipes/{recipe_id}/image`. 422 for a token that fails, has expired (15 minutes) or names another recipe or cook; 502 when the picture cannot be had in time.
- **Two rate limits, `page_pictures` (30 an hour, 100 a day) and `page_picture` (60 an hour, 200 a day)**, spent through the new **`AiGate.spend(kind, user_id)`**, which turns a window wait into the worded 429 with `Retry-After`. It reads no allowance and no pause: it applies to a cook exempt from the AI allowance too, and these two endpoints take no AI allowance. `check()` now calls it for its own kind.
- **`recipeparser/adapters/page_picture_token.py`**: the signed, expiring token, its key derived with HKDF from `SUPABASE_SERVICE_ROLE_KEY` (already required). Every bad token is a `TokenError`, and expiry fails closed.
- **`page_get`** (`io/readers/url.py`) is the one guarded page GET: every hop of a redirect is checked, the body is capped, the direct fallback is kept, and the whole call has a wall-clock budget (`total`, three read timeouts by default). Both page reads and the picture fetch go through it.
- **`bounded_jpeg`, `picture_header` and `PictureDecodeError`** (`core/picture_check.py`) with `MAX_PICTURE_PIXELS` = 40 million.

### 🔧 Changed
- **An import's lost picture is logged with its reason.** `fetch_picture` goes through `page_get` and downloads the picture the way the page was read. When no candidate could be fetched, decoded or stored, the last candidate's reason goes to the server log (`job_sink.on_picture_lost`); it is not stored on the job or the recipe. The page's pictures come from one chooser that folds the sizes of one picture and keeps its original over its thumbnails.
- **The import refuses a picture Pillow cannot identify**, an SVG among them, and one over 40 million pixels by its header. The old path stored whatever the address served.
- **`to_jpeg`, `picture_for_check` and `photo_for_vision` decode through `bounded_jpeg`.** The header is read first, a JPEG is drafted down toward the target edge before it is loaded, and a picture whose claimed (drafted) size is over 40 million pixels is refused as "too large" before any pixel is decoded; Pillow's decompression-bomb error is "too large" too, and any other decoder failure "not a picture". `bounded_jpeg` turns the picture upright, flattens transparency on white and encodes without `optimize`. So `to_jpeg` now turns pictures upright; `photo_for_vision` now flattens on white, refuses a photo over 40 million pixels with the reader's error, and no longer passes `optimize=True`; `picture_for_check` still answers None for what will not decode.
- **One picture decodes at a time** in the process, whichever caller asks, and an opaque picture is converted without an RGBA copy: one 40-megapixel PNG peaked at about 770 MB and four at once at 2.8 GB; now 250 MB (410 MB with transparency), four at once the same.
- **`fetch_page_meta` checks every redirect hop by DNS** (it goes through `page_get`), and caps the page at 10 MB as `fetch_page_html` does.
- **Every page fetch has a wall-clock budget.** A body fed a byte at a time held a fetch for 50 s with a 1 s read timeout, and headers sent the same way for 35 s. The budget is checked between hops and between reads, and at the deadline a watchdog shuts the call's sockets, and any connection that finishes connecting after it; only a name lookup or connect already in progress runs on, to its connect timeout. The picture endpoints pass their deadlines; the import keeps the default.
- **`page_get` makes one session per call.** Its redirect hops to the same host may now reuse one connection. It keeps and sends no cookie, as before: a cookie one hop sets is not sent to the next.
- **The shared address space 100.64.0.0/10 (CGNAT, the tailnet) is refused** as not a public web address, by literal and by DNS, on every hop.
- **`fetch_page_html` caps the page at 10 MB** and refuses a larger one ("is larger than 10 MB.").

### 🐛 Fixed
- **`cryptography` is declared** in `pyproject.toml` (`>=50.0.2`; `requirements.txt` pins it). The token module imports it and it was never declared. `urllib3` (`>=2.3`) is declared too: the page fetch reads a body with its `read1`.
- **A malformed redirect address no longer fails an import.** A `Location` such as `http://[bad/x` is "not a public web address": the import loses the picture, and the page's pictures count it missed.
- **The page's pictures are found off the event loop**; a 3 MB page had held every other request for seconds.

**Deploy notes:** no migration, no new variable. The two endpoints answer 503 until `SUPABASE_SERVICE_ROLE_KEY` is set, as the image upload already needs it. Cayenne's picture chooser needs this release live first.

---

## [9.66.10] — 2026-12-19

RecipeParser reads a Copy Me That export.

### ✨ Added
- **A Copy Me That export (`.zip`) is read** by `CopyMeThatReader` (`recipeparser/io/readers/copy_me_that.py`): one chunk per recipe through the full pipeline, with its categories as lists, starred, rating, photo, notes and description. It is a library, so the upload ceiling does not apply; the reader holds its own `MAX_HTML_BYTES` and too-large sentence, as Recipe Keeper does. The format was learned second-hand, from no real export, so the owner checks one real export before merging.
- **`zip_label`** in `tests/fixtures/import-formats.json`: the joined name of the zip kinds, derived from the registry (`formats.zip_label()`).

### 🔧 Changed
- **Recipe Keeper's zip marker** reads `recipe-details` only as a class attribute, and Copy Me That's marker runs after it.
- **The `zip_unknown` sentence** is now "Cayenne can read a .zip only when it is a Recipe Keeper or Copy Me That export."
- **The zip-of-HTML helpers moved** from `recipe_keeper.py` to `recipeparser/io/readers/_html_library.py`, with no alias left behind; the entry rule (`entry_directions`), `UNTITLED` and `is_web_link` moved to `_recipe_text.py`. Recipe Keeper and Mela read as before.

**Deploy notes:** nothing to deploy beyond the usual release. Before merging, check one real Copy Me That export.

---

## [9.66.9] — 2026-12-19

RecipeParser reads schema.org Recipe JSON-LD files.

### ✨ Added
- **`POST /jobs/file` takes a `.json` or `.jsonld` file of schema.org Recipe JSON-LD** (`io/readers/json_ld.py`, `JsonLdReader`): one object, an array, or a `@graph`, one recipe per Recipe node, each through the full pipeline as the new plain-text `InputType.JSON_LD`. It reuses the link path's public JSON-LD helpers in `io/readers/url.py` (`json_ld_recipes`, `is_whole_recipe`, `has_recipe_text`, `recipe_name`, `json_ld_times`) and its text layout, and passes the stated prep, cook and total times as source facts the way the link path does. A file nested too deeply to read fails with "is not readable JSON.". A node with no ingredient and no step is a skipped line; a file that is not JSON, holds no Recipe, or holds only empty ones fails with `JsonLdExtractionError`. It keeps the upload ceiling, the AI check runs at upload, and pictures named by address are not fetched. The registry's `json_ld` kind claims `.json`, `.jsonld` and `application/ld+json`, with no desktop file association; a nameless `application/json` upload and a `.html` file are refused as before. `tests/fixtures/import-formats.json` is regenerated. The test files are synthetic: there are no real exports in hand.

**Deploy notes:** deploy the API.

---

## [9.66.8] — 2026-12-19

Plan to Eat's recipe export imports.

### ✨ Added
- **A Plan to Eat export (`.csv`) is an import kind.** `recipeparser/io/readers/plan_to_eat.py` reads the CSV that Plan to Eat's website writes from Export My Recipes, one recipe per row, as `InputType.PLAN_TO_EAT`, which is plain text and takes the full pipeline. It keeps the title, description, ingredients, directions, servings and yield, prep, cook and total time (a bare number is minutes), source and link, rating, nutrition and the photo link. A row with no ingredients or directions is named under what was missed; a CSV without Plan to Eat's columns fails with "is not a Plan to Eat export." The registry's new row (`plan_to_eat`, stored tag `plan_to_eat`) is API-only, not a library (the 100 MB ceiling applies) and not a desktop file handler; `tests/fixtures/import-formats.json` is regenerated. Written from Cayenne's design `2026-12-19-plan-to-eat-import-design.md`; the test fixture `tests/fixtures/plan-to-eat-synthetic.csv` is synthetic, since no real export was at hand.

**Deploy notes:** nothing to deploy beyond the image. A real export has not been tried yet (design §9).

---

## [9.66.7] — 2026-12-19

One registry says which files RecipeParser takes in.

### 🔧 Changed
- **`recipeparser/io/formats.py` is the one list of import formats** (link, text, picture, PDF, EPUB, Paprika, Mela, Recipe Keeper), with the files each takes, its reader, whether it is a library, whether the AI check waits until after it is read, and the sentences that refuse HEIC, WebP and other files. The upload endpoint, the AI check, the job reader, the picture refusal, the CLI and the GUI read it, and `_resolve_epub`, `select_reader`, `identify_zip`, the constants in `upload_rules.py` (but `too_large_sentence`), `IMAGE_SUFFIX_BY_TYPE`, `_DEFERRED_GATE_SUFFIX`, `_defers_ai_gate` and `utils.temp_file_from_upload` are deleted. Nothing a user sees changes: every refusal, label and accepted file reads as before, and the stored reader tags stay `pdf`, `epub`, `image`, `paprika`, `mela` and `recipe_keeper`.

### ✨ Added
- **`tests/fixtures/import-formats.json`** is the registry as data, written by `python -m recipeparser.io.formats` and kept LF; `test_formats_file.py` fails when it is stale. Cayenne will keep a copy and its CI will compare the two byte for byte.

**Deploy notes:** nothing to deploy.

---

## [9.66.6] — 2026-12-19

The Help answer test runs weekly from the owner's PC.

### ✨ Added
- **`scripts/help_answers_weekly.ps1`** runs `scripts/help_answers.py` once against the code in production: it moves the worktree `.claude/worktrees/help-weekly` to `origin/master`, imports Help's code from it (and stops if Python loads the main checkout's instead), reads the key from `.env` without printing it, and runs the 62 questions at medium effort against the live guide (about $3.50). `help_answers.py` exits 0 whatever its verdict, so the script reads the report: it exits 0 only for PASSES, 1 for any other verdict, and 2 when a step fails or the report or its summary line is missing. `-DryRun` does everything but spend, and ends with exit 2 by design. The worktree is forced to a clean `origin/master` each run (edits and stray files discarded), and the script works from it, since Python puts the current folder first on its path. A Claude scheduled task on the owner's PC runs it every Monday; it never runs in CI.
- Reports go to `reports/help-answers/<date>.md`, which is git-ignored.

**Deploy notes:** nothing to deploy.

---

## [9.66.5] — 2026-12-19

Renovate keeps the dependencies current.

### 🔧 Changed
- **`renovate.json` configures the Renovate app** (it acts once the app is installed on the repository). Every Monday before 6am UTC it opens at most five pull requests, for releases at least three days old: the lock's minor and patch releases together ("Python non-major"), the actions' and CI tools' together ("CI non-major"), and each major release on its own. The CI tools are the `pip install "x==y"` pins in the workflows (ruff, uv, deptry).
- **`pyproject.toml` is left alone:** its ranges are floors, and versions move in `requirements.txt`, its lock. When a lock bump needs other pins moved, the dependencies job's lock check fails; run `python scripts/ci/lock_requirements.py --upgrade <package>` on the branch.
- **A new Python and a new runner image wait for approval** on the Dependency Dashboard issue, since `test_tool_versions.py` requires several files to move with them.

**Deploy notes:** nothing to set. Install the Renovate app (github.com/apps/renovate) on this repository to start it.

---
## [9.66.4] — 2026-12-19

CI pins its runners and its compliance action.

### 🔧 Changed
- **Every job names its runner image:** `ubuntu-26.04` for the Linux jobs and `windows-2025-vs2026` for the installer build and its smoke test, the images `ubuntu-latest` and `windows-latest` resolve to today. A runner moves in a pull request, not under one.
- **The arch-compliance action moves from v0.6.0 to v0.7.0**, the plugin version the local hooks run. 0.7.0 adds the `derived_documents` detector, which runs only for a mandate that names it; this registry has none.
- **`tests/unit/test_tool_versions.py` holds the pins:** it fails on a `-latest` runner label or on the compliance action taken at anything but a release tag.

**Deploy notes:** nothing to set. The image is unchanged.

---
## [9.66.3] — 2026-12-18

One Python version, named once.

### 🔧 Changed
- **`.python-version` (3.11) names the Python everything runs.** Every `setup-python` step reads it; the unit tests still run on 3.12 too, as the newer release. The arch-compliance jobs and the release-tag job move from 3.12 to it.
- **`requires-python`, ruff's `target-version` and mypy's `python_version` move from 3.10 to 3.11**, the oldest Python anything runs. No new ruff finding.
- **`tests/unit/test_tool_versions.py` holds them together:** it fails when a workflow types a version in, when the matrix's first entry is not the file's, or when the Docker image, `pyproject.toml` or the requirements lock's floor names another.

**Deploy notes:** nothing to set. The image is unchanged.

---

## [9.66.2] — 2026-12-18

The repository root loses scripts that were dead or unsafe to run, and the API image loses `tools/`.

### 🗑️ Removed
- **`test_ingest.py`.** It called `/ingest/url`, which no longer exists, and carried a signed-in user's access token (expired 2026-03-18) that every API image copied in.
- **`cleanup_jobs.py` and its test.** It marked every `pending` or `running` job `error` whatever its `kind`, which would leave a share being accepted in `accepting` for good. The liveness reaper ends a stale ingest; a stale worker job comes back with its lease.
- **`kill_server.py`.** With no argument it killed a fixed process ID. `Stop-Process -Id <pid>` does the job.
- **`baseline_mypy.txt`, `baseline_ruff.txt`, `baseline_violations.txt`.** Snapshots nothing read; CI's ruff job and the ACF ratchets replaced them.

### 🔧 Changed
- **The API image leaves out `tools/`.** `scripts/` and `tests/` stay, because backfills and probes run inside the container and some read `tests/fixtures` or `tests/goldens`; `.dockerignore` now says so.

**Deploy notes:** nothing to set.

---

## [9.66.1] — 2026-12-18

Help turns away a question its guide doesn't answer, and answers at medium effort.

### ⚠️ Changed
- **Help replies `NOT_COVERED` when the guide doesn't answer the question asked, instead of offering related facts.** Before, a question such as how many calories a recipe has drew nearby guide text under "The guide doesn't say…".
- **`HELP_EFFORT` defaults to `medium`** (was `low`): the lowest effort that passes the answer test.
- **`scripts/help_answers.py` passes with an occasional wrong answer** (owner, 2026-12-18): at each effort, at most 1% of the covered answers wrong, no question wrong in more than one run, and a pair missing at most once. The owner still reads every wrong answer for harm. Its label check reads a quote Help shortened with a leading "…" on what follows.

**Deploy notes:** nothing to set. An environment that sets `HELP_EFFORT` keeps its own value.

---

## [9.66.0] — 2026-12-17

A recipe's direction headings are marked as headings, so no step-level token lands in one (Cayenne F-1073; first published here as F-1070, an ID Cayenne had already given to another fix).

### ✨ Added
- **`tokenized_directions` entries carry a `kind`** (`"step"` or `"heading"`). REFINE marks a direction that is a section heading as `heading` and cleans its words; a heading is not a step.
- **The count, temperature, pan and mention token passes skip a heading**, so no token is placed in one.
- **Restoring an archive written before `kind` existed marks its bold lines as headings.**
- **`scripts/backfill_direction_headings.py` marks stored rows.** It is reviewed (before anything is written, the review file lists the plain colon lines to tick, the count of bold lines that become headings, and each bold heading that loses a Fat Token), guarded by each row's revision, and records what it changes so it can restore it.

### ⚠️ Changed
- **Breaking: `kind` is required on every `tokenized_directions` entry.** `TokenizedDirection` has no default for it, so an entry without `kind` is refused (a payload from a client that does not send it, or a stored row read back through the model).

**Deploy notes:** nothing to set or migrate. Cayenne reads `kind` from F-1073 on. Merging deploys (container restart); the backfill is run by hand afterwards. Until it has run, the older backfills and `probe_yield_kinds` report a pre-kind row as malformed, since its entries lack `kind`. The earlier backfills' `--restore` modes write their recorded arrays back unmarked, so they must not be used after this backfill has run, or once Cayenne's constraint requiring `kind` lands.

---

## [9.65.0] — 2026-12-16

Cayenne's Help can answer a cook's question about the app.

### ✨ Added
- **`POST /assist/ask`: Claude Haiku 5.5 answers a question about Cayenne from a guide Cayenne publishes.** The request is `{ question, history, screen, problems, os, browser, installed }` (the question 1–500 characters; up to 5 earlier turns); the reply is `{"kind":"answer","text","sections"}` with the ids of the guide sections it cited, or `{"kind":"not_covered"}`. The server decides which: `NOT_COVERED` in the text, or an answer with no citation, is `not_covered`. The guide is sent as one document per section with citations on. The model is `claude-haiku-5-5` (`HELP_MODEL`), effort `low` (`HELP_EFFORT`), 2,000 tokens, 20 s, no retries.
- **The guide is fetched from `HELP_CORPUS_URL`** at the first question and at most every 300 s after (3 s timeout; 30 s back-off after a failure). When a refresh fails, the held copy is served for up to 24 hours, then the endpoint answers 503. A `screen`, troubleshooting id, `os` or `browser` the guide does not list is dropped (logged by field name only; a dropped screen counts as `unknown`).
- **Help is limited to 20 an hour and 60 a day per cook** (the owner is not limited); the AI pause applies. `rate_limits.WINDOWS` is now one table of limits, with search at 10/30 and find at 30/100 as before.
- **`scripts/help_answers.py` and `scripts/help_answers.yaml`**: a by-hand test of 62 questions against the guide file, run locally with `--corpus`. Its report decides the effort level.
- Each question writes `ai_usage` rows under the action `help`, step `<answer|not_covered|failed>:<screen>`. The log has one line per question (result, screen, tokens, milliseconds); the question, the history and the answer are neither logged nor stored.

**Deploy notes:** `HELP_CORPUS_URL` is already set by Cayenne's compose (#805). Until Cayenne serves the guide file the endpoint answers 503 ("Help can't answer questions right now.") and nothing calls it. `ai_usage` must accept the action `help`: Cayenne's migration in #805 adds it, and it should be applied before the first question. Without it the usage insert is refused. The write never fails the cook's request (`usage.flush` logs `usage: could not write …` and goes on), so the answer still returns, but that question's usage rows are lost. Merging deploys (container restart).

---

## [9.64.1] — 2026-12-14

A cookbook's index no longer turns into recipes.

### 🐛 Fixed
- **An EPUB's back-of-book index is left out of extraction** (#241). The index names every recipe and is full of cooking words, so it passed the recipe filter, and the model made a recipe of the titles it listed: The Food Lab came out with 124 titles twice or three times, the second copy empty or invented ("Roast the prime rib to perfection."). A chapter of at least 20 lines, half or more of them ending in a page reference, is now an index (`is_index_page`); the reader leaves it out and logs that it did. The Food Lab's index runs at 81 to 90%, its other chapters at no more than 32%.

---

## [9.64.0] — 2026-12-14

Add Recipe's web search offers recipes, not round-ups.

### ✨ Changed
- **The web search reads the pages Brave did not mark as recipes before offering them.** `POST /search/find` offered whatever Brave ranked first, so "24 Simple Leftover Rice Recipes" showed as a recipe and its import then failed. Unmarked results are now fetched with the look's own check (`check_pages`, split out of `keep_recipe_pages`): one that declares no schema.org Recipe with both ingredients and steps is dropped, and one that cannot be read is offered after the rest. Both are asked for, in the look too, because BBC Good Food's collection pages declare a Recipe with no steps. At most 8 pages a search, in parallel, within 4 s. The fetch uses `PAGE_FETCH_PROXY`, as the import's does. The request and the reply are unchanged.
- **A numbered round-up is dropped by its title** (`is_roundup_title`), in the web search and in the look. Some declare themselves a Recipe, so neither the page check nor Brave's marker refuses them.
- **A question ending in "recipes" is sent to Brave ending in "recipe"**, and Brave is asked for 20 results instead of 10, to refill what is dropped.
- The find's log line counts round-ups, pages fetched, dropped and unread.

**Deploy notes:** nothing to set or migrate; `PAGE_FETCH_PROXY` is already in the `api` service's environment. Merging deploys (container restart).

---

## [9.63.4] — 2026-12-13

A scan over the page limit is refused in words a cook can act on.

### 🐛 Fixed
- **The refusal of a long scanned PDF says it is a limit, why, and what to do** (Cayenne bug report `c710658a`). "has little or no extractable text and 356 pages; a scan is transcribed page by page, up to 40." was read as a fault and reported as one. It now says how many pages the scan has, that the limit is 40, that AI transcribes every scanned page at far more computing and cost than reading real text, and to import just the pages wanted or a copy whose text can be selected. The limit itself is unchanged.

---

## [9.63.3] — 2026-12-13

A page that came back almost empty is really read again.

### 🐛 Fixed
- **The second read of a short page skips Jina's stored copy** (Cayenne F-914). Jina answers an address it read moments ago from what it stored, so the second read could only return the same short page. On a site that refuses the direct fetch nothing was left: a kitchenfunwithmy3sons.com link ended "came back almost empty" on 2026-12-12, and the same page read in full the next day. That read now sends `x-no-cache`. The first read is unchanged.

---

## [9.63.2] — 2026-12-12

A recipe with nothing in it is no longer saved, and a share.google link is credited to its page.

### 🐛 Fixed
- **A recipe with no ingredients and no steps is missed, not written** (Cayenne F-951). Android's Google app shares a page as its title and a `share.google` link; Cayenne sent that as recipe text, and "Hamburger Stew" was saved empty under "Recipe added". The pipeline now drops such a recipe and reports "no ingredients or steps were found: <title>" under "What was missed", for pasted text, links, photos and books. An entry from another app's export (Paprika, Mela, Recipe Keeper) is still kept as it is: it is the cook's own record.
- **A `share.google` link names the recipe's own site.** The link is followed through Google's redirects before the page is read, each hop checked as the direct fetch's are, so the source is the page and not share.google. A link that leads nowhere usable is read as given.

---

## [9.63.1] — 2026-12-12

A payment error from Gemini stops AI work at once and leaves it queued.

### 🐛 Fixed
- **A 402 is no longer read as a rate limit.** Gemini answers 402 with the status `RESOURCE_EXHAUSTED` when the account needs paying, so each call climbed the back-off ladder for about a minute, and the facts worker then held each recipe for a day. From 07:03 to 11:37 UTC on 2026-12-12 that parked about 250 recipes. `_with_backoff` now raises `AiPaymentRequiredError` on the first 402 and logs Google's reason. It is a `DailyQuotaExhaustedError` by type, so a worker releases its claim, and an import stops, keeps the recipes already made and says "The AI service is unavailable right now. Try again later." Unlike the daily quota it has no reset time, so an import does not wait for it.

### 🔧 Changed
- Reading the reset time out of a quota reply moved from `gemini.py` to `core/quota_wait.py`, beside the wait it feeds; behaviour is unchanged.

## [9.63.0] — 2026-12-11

A Recipe Keeper export (`.zip`) can be imported, with its collections as lists.

**For Cayenne:** pairs with the Cayenne pull request that accepts `.zip` at the intake; RecipeParser ships first.

### ✨ Added
- **`RecipeKeeperReader`** (`io/readers/recipe_keeper.py`). Recipe Keeper publishes no format, so the reader follows Cayenne's Recipe Keeper import design §4: one `recipes.html`, every recipe a `div.recipe-details` with `itemprop` fields, photos under `images/`. It is parsed one recipe at a time (lxml `iterparse`, each recipe freed once read), so a 3,000-recipe library is never one tree. Each recipe is an `InputType.RECIPE_KEEPER` chunk sent through the full pipeline in plain-text mode, like Mela. Kept from the source: title, servings, ingredients, directions, notes (a notes-only recipe's notes become its directions), prep and cook time (the shown words, else the ISO value as words; `PT0S` is none), nutrition lines, rating, favourite, a web source as the source URL or any other text as the source, and the main photo. Courses and categories are dropped; the categoriser chooses.
- **Collections become lists.** Each collection is a one-level `RestoreFields.list_paths` entry, carried to `IngestResponse.list_paths`. `JobSink` makes a list (through `ensure_category_paths`, reusing a name the account already has) the first time a recipe in it is written, then links each recipe to its lists. A list that cannot be made or linked is a refused link; the recipe stays.
- **`.zip` at `POST /jobs/file`.** `select_reader` routes any `.zip` to `identify_zip`, which accepts it only when `recipes.html` sits at the root or in one top-level folder and its first 64 KB holds `recipe-details`; anything else is a 422, "Cayenne can read a .zip only when it is a Recipe Keeper export.", at any size. A Recipe Keeper export is a library, so it is exempt from `MAX_UPLOAD_BYTES`; its `recipes.html` is capped at 100 MB, photos at 15 MB each and 512 MB in all.

### 🔧 Changed
- The picture size checks and `PictureBudget` moved from `mela.py` to `io/readers/_pictures.py`, and the ISO duration words from `url.py` to `_recipe_text.iso_duration_words`, so the readers share them.

### 🧪 Tests
- `tests/goldens/corpus/recipe-keeper.zip`, hand-written (built by `build_recipe_keeper`, no network), joins the corpus with a reader golden; `tests/unit/readers/recipe_keeper_builder.py` builds small exports from the same markup code. Checked against a real 1,367-recipe export (not committed): every recipe read in under a second, none skipped.

## [9.62.0] — 2026-12-10

The import model says *area* for the yield kind that scales by the area it covers, and answers a new question, Used as: is the recipe a dish, or made to go into or onto another dish? Its answer is written to Cayenne's `recipes.used_as_detected`; a restore carries the cook's `used_as` back too (Cayenne's Used as design, 2026-12-10, section 7). Goes live only after Cayenne's Used as database change, which adds both columns: the writers name them.

### ✨ Added
- **Used as at import.** REFINE answers `used_as_detected`, `"dish"` or `"component"`, asked as its own question beside the measuring system. `core/yields.py`'s new `check_used_as(answer)` keeps either word (in any case) and turns anything else into null with a warning: a bad answer costs the field, never the recipe. `USED_AS = ("dish", "component")` is the vocabulary the writer checks against.
- `used_as_detected` travels where `source_uom_system_detected` does: `CayenneRefinement`, `assemble`, `IngestResponse`, the import writer's row and regeneration's `build_update`. `used_as` travels where `source_uom_system` does: `_cayenne_meta`, `RestoreFields`, a restore's `assemble` and the writer's row. Nothing else in RecipeParser writes `used_as`; the writer sends null for any value outside the two words.

### 🔧 Changed
- **Area in the model's words.** `MODEL_YIELD_KINDS = ("servings", "pieces", "area")` fills the yield rules' kinds, and the rules, `YieldAnswer.kind`, `YieldArea` and the area field define area by scaling alone: the recipe covers or fills something else and scales by the area it covers. `check_yield` stores the model's `area` as `component`, so the stored `yield_spec.kind` vocabulary (`YIELD_KINDS`, `tests/fixtures/yield_kinds.json`) and every reader of it are unchanged. A model `component` is no longer one of its words and gives no `yield_spec`. `component_lines` keeps its name.
- The yield rules move out of `gemini.py` into `recipeparser/yield_rules.py` (with `render_kinds`), which REFINE and the yields-only prompt both format. `gemini.py`'s module-size record falls from 1,938 to 1,888 lines.
- `is_component` (`core/taxonomy.py`) now takes `(used_as, used_as_detected, yield_spec)`: the first readable of the cook's statement, the importer's answer and the yield kind's default decides (pinned by Cayenne's `role_cases.json`). The 9.61.0 entry below describes the one-argument form it replaced.
- The contract archive `tests/fixtures/cayenne-export-contract.paprikarecipes` is Cayenne's new export, byte for byte, with `used_as` and `used_as_detected` in each `_cayenne_meta`; the round trip checks both reach the row.
- REFINE's prompt and schema changed, so the facts ask's did too: the six byte pins in `tests/unit/test_measures_prompt.py` are re-pinned. `measure_hash` is unchanged.

### 🧪 Goldens
- Every refine recording (538) and the four facts recordings are re-recorded on `gemini-3.1-flash-lite` against the new prompt (owner-approved paid calls). Three were asked once more: `imperial-measures` (its first reply quoted "1/2 pint milk", which is no evidence of Imperial, so the detected system was dropped), and with it its facts ask; `oven-temperatures` (see below); and one gutenberg recipe whose reply left out `used_as_detected`.
- Used as across the 538 recorded recipes: 380 dish, 158 component (all in `gutenberg-multi.epub`, Apicius's sauces, dressings and stuffings), none missing. No recipe in the corpus is an area recipe; the two gutenberg sauces whose old replies gave the kind `component` ("Sauce for Broiled Mullet", "Sauce for Broiled Tooth Fish") now give no yield and Used as component, which is the design's point.
- `oven-temperatures`: REFINE now marks the pork's "63°C" doneness check `,core`, as the prompt's rule asks, and the stage golden expects it.
- The prompt and schema snapshots, the stage snapshots and the e2e goldens are regenerated; the e2e and stage outputs gain `used_as_detected` and move by model variance.
- Model slips now pinned as expected output (accepted recordings of model variance, not code behaviour): Buttermilk Scones' step 2 token reads "plain flour" where the source step says "flour"; Counted Sizes' step 1 token reads "cans tomatoes" where the source says "tomatoes"; Overnight Country Loaf's step 2 is rewritten from "Mix the levain ingredients" to "Mix the whole wheat flour, water, and ripe starter", and its step 5 token reads "fine salt" where the source says "salt"; and in the same loaf "Add the levain" carries the token `{{ing_02|levain|none}}`, which points at the whole wheat flour line (`ing_02`): a wrong reference, recorded as the model gave it. They sit in `tests/goldens/__snapshots__/test_stages_golden.ambr` and the `phases-bakers.epub` e2e golden.

---

## [9.61.0] — 2026-12-10

Categories are found by their `key`, not by `is_lists_root` or by name: Lists and Role are the app's, Role (Dish / Component) is never an AI axis, and components are not filed under Meal or Course. Goes live straight after Cayenne's planning categories database change (Cayenne PR #756), which adds `categories.key`.

### ✨ Added
- **One subtree decision by key** in `recipeparser/core/taxonomy.py`: `subtree_ids(key, rows)`, `without_app_owned(rows)` (drops the `lists` and `role` subtrees), `component_excluded_axes(rows)` (the top-level rows keyed `meal` and `course`) and `is_component(yield_spec)` (a non-mapping or unknown spec is a dish).
- **`recipeparser/decisions.py`**: `DecisionsClient` and `DecisionsAPIError` moved out of `shopping_aisles.py` (still importable from there), plus `choice_questions` and `read_choices`.
- **`scripts/retag_axis.py --model decisions [--all-users]`**: one Decisions API run fills an empty Meal and Course for each dish that is not on Cayenne's `role_disagreements` list. The CSV plan records each answer's probability; `--apply` writes only Breakfast, Dessert, Dinner and Side at 0.8 or above, and re-checks every line against the live account first (the recipe and category are that account's, the category is the keyed row, the recipe is still a dish with that axis empty and not disputed). Refused lines are logged.

### 🔧 Changed
- Every categories read selects `id,name,parent_id,key`; `without_lists` is replaced by `without_app_owned`.
- The writer's name map (`load_category_ids`) leaves Role out; Lists stay mappable for restored list memberships.
- Recategorise answers 422 for a Dish or Role target: "Role is set from each recipe's yield, not tagged automatically." The worker also drops app-owned rows from a queued job.
- The import TAG stage and the recategorise worker ask a component only over axes other than Meal and Course (`CategorySource.load_component_skip`). Answers stay on their recipe: row ids are the whole batch's.
- Restore finds the Lists root by `key = 'lists'` and drops category paths through Role before creating any level, logging how many.

---

## [9.60.3] — 2026-12-10

On `gemini-3.1-flash-lite`, a prose-only recipe gets its ingredients listed, a keeping tip is not taken for a recipe, and a run of Fat Tokens one id late is read by their words.

### 🐛 Fixed
- **A recipe with no ingredient list gets one.** Old books name a recipe's foods only in its method. Flash-lite copied the whole method sentence of Apicius's "Beets" into one ingredient line, and REFINE gave back no ingredients. The book EXTRACT prompt (`build_extract_prompt`) now says: list each food the method names as its own line, in the method's words, and never put a method sentence in the ingredients. "Beets (Betas)" now lists beets, leeks, coriander, cumin, raisin wine, oil and vinegar.
- **A tip is not a recipe.** The same prompt now says a note that makes nothing (how to keep, choose or clean a food) is not a recipe. "TO PREVENT BIRDS FROM SPOILING" is no longer extracted.
- **Fat Tokens one id late are read by their words.** Flash-lite sometimes gives an ingredient a second id partway through a step, and every token after it is one id late. In "Crane or Duck with Turnips" `{{ing_15|roux}}` named no ingredient, so the recipe failed; in "Crane or Duck" the slip stopped one short of failing, and three chips silently pointed at the wrong ingredient (coriander at laser root). REFINE now reads a token whose words are exactly one other ingredient's name, and not part of its own ingredient's name, as that ingredient (`_reread_shifted_tokens`). Across every recorded refine (6,634 tokens), only those 7 late tokens match.
- `_KNOWN_EMPTY_REFINES` in the stage golden is empty again.

### 🧪 Goldens
- The 33 book-extract recordings the prompt change drifted (`gutenberg-multi.epub` 25, `text-pages.pdf` 4, `dual-units.epub` 2, `phases-bakers.epub` 2) are re-recorded on flash-lite. Almost every gutenberg recipe's extract text changed with them, so its refines were recorded again too (518, of which 11 reused), and the 501 recordings no replay asks for are removed. Some e2e tag and facts replies were recorded for the new extracts.
- `gutenberg-multi.epub` now finds 518 recipes (was 491). `text-pages.pdf` finds "FINE SPICED WINE", which it missed before. The re-recorded `dual-units.epub` refines are the current refine prompt's, so its e2e golden gains bake types, unit systems and states.
- `recipeparser/gemini.py`'s module-size record rises from 1,933 to 1,938 lines: the five are the new prompt rules, which cannot move without changing the prompt the recordings are keyed to.

---

## [9.60.2] — 2026-12-09

A long chapter is split into even parts, and a part never ends on a recipe's heading (#241).

### 🐛 Fixed
- **A recipe is no longer cut off from its heading.** `split_large_chunk` filled each part to `MAX_CHUNK_CHARS` and cut wherever the limit fell. In #241 the cut fell between a small-caps "BREAKFAST TACO RECIPE" heading and its one-paragraph body, so the last part held only the body (310 characters), the model found no recipe in it, and "Barbacoa and Egg Taco" was lost without a word. Parts are now filled to an even share of the text (still never over the limit), so the last part is not a scrap; and the heading lines that would end a part (short, one line, not ending a sentence) go into the next part with the recipe they head. The PDF reader's transcript split uses the same function.
- The `gutenberg-multi.epub` reader golden is regenerated: the same text in the same 25 parts, with the cuts moved (smallest part 18,169 characters, was 2,596).
- Its stage golden is re-recorded, since every chunk's text changed: 516 real replies, now from `gemini-3.1-flash-lite` (the model the pipeline runs; the old set was `gemini-2.5-flash`). Flash-lite finds 491 recipes where 2.5-flash found 503, keeps the book's capitals in ingredient names, and refines two entries to no ingredients: "Beets" (a prose-only recipe whose sentence extract put in one ingredient line) and "TO PREVENT BIRDS FROM SPOILING" (not a recipe). Those two are named in `_KNOWN_EMPTY_REFINES` so every other entry stays asserted; the test fails if the set grows, or if one of them starts refining to ingredients.

## [9.60.1] — 2026-12-08

Recipes that share a title no longer overwrite each other in a `.paprikarecipes` archive (#241).

### 🐛 Fixed
- **Each recipe keeps its own archive entry.** The Paprika, Cayenne and bundle writers named each entry from the recipe's title alone, so two recipes with one title wrote one entry name twice; Python only warned, and a reader opening entries by name saw one of them. A book in #241 had eight recipes the model titled "Breakfast Taco Recipe" and two titled "Migas Taco", so eight recipes were hidden behind the others. All three writers now name entries through `io/writers/entry_names.py`: a repeated name (compared without case) is written as "Title (2)", "Title (3)", and each one is logged as a warning. The recipe's own title inside the entry is unchanged.

## [9.60.0] — 2026-12-05

REFINE runs the deterministic temperature finder after the model (the 2026-12-05 live run, where the model left two of six ranges bare): a clear temperature the model did not tag is tagged by code, as the backfill does, when the recipe writes its words. It also re-tags a token `_check_temperatures` unwrapped, with the value its words state, so a model slip no longer costs the conversion. `,core` stays the model's. F-978: a range written with its unit on both ends, "180C-200C" or "350 degrees to 375 degrees F", is one range; before, only its high end was tagged. A bare letter counts only on three-digit figures ("1C-2C" is cups), and a range across two scales tags neither end. `repair_tokens` unwraps a stored token that was one end of such a range.

**For Cayenne:** no wire change. Stored recipes change only when the owner runs the backfills.

## [9.59.0] — 2026-12-05

A temperature range is a temperature token value (Cayenne's temperature ranges design, F-299): `155F-160F`, in one scale with the low end first, may take `,core` or `,oven` but never a fan figure. `parse_temp_value` reads it, and `TempValue` gains a trailing `high`. The core band check takes both ends, and one converter, `fat_tokens.celsius`, replaces the copies in `pans.py` and `temperatures.py`. The deterministic splice tags the range forms it can read ("155–160°F", "150°F to 155°F", "120-125°F (49-52°C)", with square brackets as well as round). "18 and 21°C", a range with a fan figure and one end of any range stay untagged. REFINE's TEMPERATURES rule and the backfill prompt ask for ranges, and a bare oven range ("bake at 350-375") now goes to the model. `scripts/backfill_temperatures.py` prints how many recipes need the model before it calls it, and `--limit 0` stops there.

**For Cayenne:** pairs with the Cayenne pull request that reads and shows range values (Cayenne ships first; an older Cayenne shows a range token's words as written). No data changes until the owner runs the backfills.

---

## [9.58.0] — 2026-12-04

The old measure pair leaves RecipeParser for good (Cayenne's measure facts, step 7). The backfill script `scripts/backfill_measure_facts.py` and its tests are deleted, as is the doctrine's dated exception for two stored shapes of a recipe line's measure. So are the helpers only the script called: in `measure_facts.py`, `apply_facts`, `OUTCOMES`, `is_asked_again`, `taken_each`, `fact_key`, `TakenEach`, `key_or_why`, `WhyNotTaken`, `_TALLIES`, `_SAME_AMOUNT`, `FactKey`, `_key_form`, `_key_count_word`, `_counts_its_food`, `NoKey`, `_SIZE_PARTS`, `_AFTER_A_FOOD`, `_key_name`, `_key_size`, `_key_text` and `_HYPHENS`; in `stored_facts.py`, `read_reply` and `Reply`; in `unit_kinds.py`, `count_word` and `_last_singular`, whose only caller was the deleted `_key_count_word`. No stored-row fixture holds the old names any more; the archive reader's tests and the model-reply tests keep them on purpose.

**For Cayenne:** pairs with the Cayenne pull request whose migration refuses the old keys (`recipes_structured_ingredients_no_old_pair`); no wire change.

---

## [9.57.0] — 2026-12-04

The backfill script carries the recompute (Cayenne's measure facts recompute design): its class-1 plan settles every stored line's second measure by step 5's words rule, through one settle function in `measure_facts.py` that restore and `apply_facts` call too, and counts lines by outcome. An open count line whose figure moved is asked again (`plan --to-ask`, `ask --keys`), and only its reply's each or total is taken, through the taking rule the full plan now shares. The snapshot reads each row's regeneration attempts, facts claim and read time, so a skipped row says whether it is stale, held or queued, and `plan --listing` names every recipe a plan does not write. Nothing is deployed and no stored line changes until the owner runs the campaign.

**For Cayenne:** no wire or contract change. The owner runs the campaign by hand.

---

## [9.56.0] — 2026-12-03

RecipeParser stops writing the old pair and reads a line's second measure by one rule, the line's own words (Cayenne's measure facts, release step 5). The measure rules in the facts ask change, so the benchmark was re-run and its record rewritten. Stored lines are untouched: bringing the stored library onto the same rule is a design of its own, the recompute.

**For Cayenne:** no wire change. New rows stop carrying `converted_amount`, `converted_unit` and `is_ai_converted`; Cayenne has read none since step 4b. Cayenne's shared-fixture copy follows in its own PR.

### 🔧 Changed
- **One rule for a line's second measure** (`core/measure_words.py`, a new leaf): which written figure is a line's second measure, and whether the words make it each or total. New, regenerated and restored lines are all read by it. `measure_facts.py` calls it and keeps every rule on a fact; a regeneration or restore settles a figure against what the line held (`settle_against_held`), so a stored each or total is carried only beside the same figure.
- **The prompt**: the CONVERSION rule is gone, DUAL MEASURES keeps only that the writer's first measure is `amount` and `unit`, and the STATE rule no longer says to use the state for a conversion. REFINE and the facts ask no longer ask for the old pair. `measure_hash` covers the measure rules, the STATE rule and the shortened DUAL MEASURES rule.
- **The archive reader** (`read_archive_line`, formerly `from_old_pair`) reads an archive's lines by their words and ignores an old file's pair, the writer's and the AI's alike. It stays a permanent reader of a file format.
- The owner's rulings on the rule: the first figure written is the second measure; refusals are tighter; archives are read by words only; the recompute is split into its own design.

### 🗑️ Removed
- The pair (`converted_amount`, `converted_unit`, `is_ai_converted`) leaves `StructuredIngredient`, REFINE (its reset, scaling, `_check_conversions`, `fill_bracketed_size`), the writers and the schema. Stored rows keep their old keys until step 6's cleanup class removes them; nothing reads them. `METRIC_UNITS` goes, and `RUN_KINDS` is `("refine",)`.
- `scripts/backfill_f888.py` and `scripts/backfill_ingredient_headings.py`, with their tests. `scripts/backfill_measure_facts.py` stays, to carry the recompute, and is now deleted at step 7 with the dated exception.

### 📊 Census (private run, counts only)
Over the stored library, the new rule against what lines hold: kept 7,007; figure changed 151 (mostly the first-figure rule); each-or-total changed 29; gained 189; lost 232 (not a weight or volume 183, same kind and system 15, sums 7, other 27); substitutes dropped 24. The census records hold household text, are not committed, and are deleted on 2027-01-02.

### 🧪 Benchmark
The measure rules gain one sentence: for a line measured by volume, the model first works out what that volume of the food weighs, and gives its grams per millilitre from that weight.
Held-out refine accuracy, 3 runs: cup 77% ±5, spoon 69% ±3, weight 64% ±1, item 58% ±1. These pass against today's 50/25/43/0 (`config/architecture/measure_benchmark.json`). Without the sentence the prompt scored cup 72% and spoon 67%. Cups and spoons stay below step 1's prompt, which asked today scores 86% and 77%: removing CONVERSION cost them. A follow-up is filed (F-970): the facts ask writes a working gram figure for a volume line.

### 📥 Also in this release: ingest jobs are queued (#230)
[#230](https://github.com/IanDBallard/RecipeParser/pull/230) merged before this release without a version or an entry of its own; 9.56.0 is the first release that carries it. Spec `docs/superpowers/specs/2026-12-03-ingest-job-queue-design.md`, plan `docs/superpowers/plans/2026-12-03-ingest-job-queue.md`.

**For Cayenne:** `GET /jobs/{id}` now answers from the caller's `ingestion_jobs` row, so a finished job is no longer 404; a missing row still is. Pause and resume are 409 until this process has claimed the job. No migration: `kind` and `params` are Cayenne's migration 013. A follow-up for the app (show a quota wait on a `running` row) is filed in Cayenne's FIX_ROADMAP.

- **Submit queues the row and does not start the pipeline.** `POST /jobs` and `POST /jobs/file` insert `kind=ingest`, `status=pending` with its `params`, and return 202. An insert that fails is 503 instead of a job that never ran.
- **A dispatcher runs one claimed ingest at a time** (`IngestJobs`, a lifespan task). It claims the oldest pending row through one compare-and-swap (`adapters/job_claim.py`, shared with the recategorise worker) and holds the heavy-job lock (`adapters/heavy_slot.py`) for the whole run; other heavy Gemini polls skip while it is held.
- **A used-up daily quota is waited out inside the running ingest.** `QuotaWait` waits only for an import; any other action raises `DailyQuotaExhaustedError` as before. The row stays `running` while it waits, with `error_reason.code` `quota_wait`.
- **A pending ingest is the queue, not a dead process:** the liveness sweep leaves an old pending row queued. Cancelling a pending upload deletes its file only when the cancel wins.

## [9.55.11] — 2026-12-03

The import runner and the two endpoints that start an import leave `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, job handling, last part).

### 🔧 Changed
- `IngestJobs` (`adapters/ingest_jobs.py`) runs an import job from its read to its row's last write (`run`, which was `_run_ingestion_job`), and keeps this process's two job registries (`register`, `liveness_view`). The deferred AI gate for a Paprika upload (`check_ai_after_read`, refusing with `AiRefusal`), the refusal record (`note_refusal`), a restore's categories, the job row's error sentence and reason, and the source key moved with it, as they were. `api.py` holds one, `_ingest`, built with its factories as lambdas; `_active_jobs` and `_job_signals` are its registries, the same dicts.
- `POST /jobs` and `POST /jobs/file` live in `adapters/ingest_api.py`, a router `api.py` includes, with `JobsRequest`. Requests, responses and status codes are unchanged.
- The upload type check is `upload_rules.select_reader`, with its type lists and sentences.
- `api.py` goes from 1,307 to 600 lines, under the 1,000-line limit, so its module-size record is removed.

## [9.55.10] — 2026-12-03

The job status, control and recategorise endpoints leave `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, job handling, second part).

### 🔧 Changed
- `GET /jobs/{id}`, `POST /jobs/{id}/pause`, `/resume`, `/cancel` and `POST /jobs/recategorize` live in `adapters/jobs_api.py`, a router `api.py` includes, with the ownership check (`_owned_controller`, 404 never 403) and the job-row read the cancel makes. The code moved as it was; requests and responses are unchanged. The router is handed `api.py`'s two job registries, shared, not copied.
- `AsyncJobResponse` and `JobStatusResponse` are `jobs_api.py`'s; `api.py`'s submit endpoints import the first.
- `api.py` goes from 1,570 to 1,307 lines, and its recorded size falls with it.

## [9.55.9] — 2026-12-03

An ingest job's row writes leave `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, job handling, first part).

### 🔧 Changed
- `JobRecords` (`adapters/job_records.py`) writes an ingest job's `ingestion_jobs` row: `create`, `stage_callback`, `progress_writer`, `update_total_chunks` and `finalize`. The code moved as it was, each write keeping its rule for a failure (logged, re-raised, or retried once). `api.py` holds one, `_job_rows`, built with the service-client factory and the live-write guard as lambdas.
- `api.py` goes from 1,777 to 1,570 lines, and its recorded size falls with it.

## [9.55.8] — 2026-12-03

Sign-in leaves `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, third part).

### 🔧 Changed
- `adapters/auth.py` holds who a request is: `verify_supabase_jwt` (the dependency every endpoint takes; JWKS, ES256 or RS256, a subject required), `blank_subject`, the test bypass resolved once on import (`resolve_auth_mode`, `DISABLE_AUTH`, `TEST_USER_ID`, with the same refusals for a protected tier, an empty or non-UUID test user), and the service-key name check. The code moved as it was.
- `/health`'s `auth_mode` reads the bypass from `auth` when it answers.
- `api.py` goes from 1,936 to 1,777 lines, and its recorded size falls with it.

## [9.55.7] — 2026-12-03

A URL import's page fetching leaves `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, second part).

### 🔧 Changed
- `adapters/page_fetch.py` holds what a URL import fetches beside the scraper's markdown: the page's own meta (`fetch_page_meta`, still with `requests` and the page proxy), the picture candidates and the fetch, food check and store of one (`url_picture_candidates`, `upload_image_to_storage`), the page's stated description and times (`url_source_meta`) and the markdown's plain text (`html_to_text`). The code moved as it was; `api.py`'s URL job calls it.
- `api.py` goes from 2,117 to 1,936 lines, and its recorded size falls with it.

## [9.55.6] — 2026-12-03

The recipe-picture endpoints leave `api.py` (architecture compliance roadmap, Phase 3c: the `api.py` split, first part).

### 🔧 Changed
- `POST`/`DELETE /recipes/{id}/image` and `POST /recipes/{id}/image/generate` live in `adapters/recipe_images_api.py`, a router `api.py` includes, as shares, shopping, household and search already are. The code moved as it was; requests and responses are unchanged.
- The HEIC refusal and the too-large sentence, which an import upload and a picture share, are `adapters/upload_rules.py`'s.
- `api.py` goes from 2,426 to 2,117 lines, and its recorded size in `module_size_ratchet.json` falls with it. The model-SDK owner list names `recipe_images_api.py` as the module that catches `APIError` for pictures.

## [9.55.5] — 2026-12-03

`RecipePipeline`'s picture work is a collaborator of its own (architecture compliance roadmap, Phase 3c).

### 🔧 Changed
- `RecipePictures` (`core/recipe_pictures.py`) holds the food check, the book-photo choice, storing and the restore copy, and the lost-picture count. `RecipePipeline` calls it once per chunk (`prepare_chunk`) and once per book recipe (`book_picture`), and takes the lost pictures from it for `on_picture_lost`. No behaviour changes; the constructor's arguments are the same.

## [9.55.4] — 2026-12-02

The share and household sweeps run in a worker of their own (architecture compliance roadmap, Phase 3c).

### 🔧 Changed
- `MaintenanceWorker` (`adapters/maintenance_worker.py`) runs the four sweeps on the same timers as before: pending shares and household invites expire every fifteen minutes, resolved ones are purged daily. `ShareWorker` runs `share_accept` jobs only.
- `/health`'s `worker_polls` gains a `MaintenanceWorker` stamp.
- `adapters/api.py`'s recorded size in `config/architecture/module_size_ratchet.json` rises from 2,424 to 2,426 lines, for the new worker's import and its place in the worker list.

## [9.55.3] — 2026-12-02

The AI gate's rate windows are a class of their own (architecture compliance roadmap, Phase 3c). No change to the package's behaviour.

### 🔧 Changed
- `RateLimiter` (`adapters/rate_limits.py`) holds the in-process windows: embeds per minute, searches and finds per hour and per day. `AiGate` keeps the pause, the allowance and the recipe cap read from the database, and its `check()` asks the limiter after them, with the same refusals in the same order. Its constructor takes the same arguments.

## [9.55.2] — 2026-12-02

A module past 1,000 lines may not grow (architecture compliance roadmap, Phase 3c). No change to the package's behaviour.

### ✨ Added
- The `module-size.ratchet` guard: `adapters/api.py` (2,424 lines), `gemini.py` (1,948) and `core/measure_facts.py` (1,115) are recorded in `config/architecture/module_size_ratchet.json` and may not grow; no other module under `recipeparser/` may cross 1,000. It runs on pull requests and before every push, and asks for no split.

## [9.55.1] — 2026-12-02

Test fixtures only (Cayenne's measure facts, step 4b). No code, prompt, schema or import changes.

### ✨ Added
- `tests/fixtures/measure_facts_cases.json`: invented ingredient lines as stored, which Cayenne copies byte for byte. Each side parses every case, and the keys of each line must equal the model's declared fields, so a field added on one side fails on both (rule M8).

### 🔄 Changed
- `tests/fixtures/unit_kinds.json`: `recipeparser_only` is empty, because Cayenne's `units.ts` takes `tbl`, `gr` and `breakfast cupful`. The three stay in their kind lists.

## [9.55.0] — 2026-12-02

A regeneration keeps the facts of the lines it did not change (Cayenne's measure facts, step 4a). No prompt or schema change.

### ✨ Added
- A regeneration keeps the measure facts and the state of a line whose words are the same, and of one whose words are the same but the leading amount, with the same unit, the unit and the words compared singular ("1 cup kosher salt" made "2 cups kosher salt" keeps its facts). A size joined to a word, like "8-inch" or "14-ounce", or written after the amount, like "1 14 oz can", is not an amount: such a line keeps its facts only when its words are all the same. It asks the facts worker about the rest only: the regeneration queues only lines it could not match (Cayenne's measure facts design, step 4, decision 1; `docs/superpowers/specs/2026-12-02-measure-facts-step-4-design.md` in Cayenne). `carry_facts` does the matching, and `build_update` takes the stored lines.
- The backfill script's class 3: a line with a null state takes the state from its text's stored reply. It is built and tested, and has not been run.
- The facts worker keeps a reply's state on a due weight or volume line that has none (`held_state`, `gemini.read_measures_and_state`).

### 🐛 Fixed
- The regeneration worker reads the stored lines and the tins in one read, and that read now fails loud. A failed read is retried through `regen_failed`; before, a failed read of the tins wrote REFINE's tins over the stored ones.

### 🔧 Changed
- `config/architecture/fail_loud_ratchet.json` holds `regen_worker.py` at 4 broad handlers.

## [9.54.0] — 2026-12-02

The measure facts of the stored library (Cayenne's measure facts, slice 3): the rules and a one-off script. No prompt, schema or import changes, and nothing runs by itself.

### ✨ Added
- `scripts/backfill_measure_facts.py`: plans, asks, scores and undoes the backfill of every stored line's measure facts. It writes SQL files and never the database. Its files hold household data and stay outside every repository. It is one-off, and is deleted with `scripts/backfill_f888.py` at release step 5. Its sheet starts a density key from FoodData Central's grams per millilitre where a truth row has the key's food and form, as it does an item key, and never an egg's.
- `core/measure_facts.py`: the key a fact belongs to (a food, its form and what is counted), and the backfill's write. `core/stored_facts.py`: `ask_lines` takes a reader of the rows. The facts worker's calls do not change.

### 🐛 Fixed
- A line that opens with a figure over zero ("1/0 cup cream") and adds nothing in its own unit no longer raises in REFINE's summing of extra amounts. One that does add ("plus 1 cup"), and a size in brackets over zero, still raise (Cayenne Fix Roadmap F-937, open).

### 📝 Corrected
- 9.53.0's note that the facts call "about doubles a recipe's text calls" was an estimate. Measured on one 13-line import (2026-12-01): 16 calls, about 20,400 tokens in and 3,000 out; the facts call about 7,200 in and 2,000 out, so about 35% more in and 69% more out for an import, more for a regeneration.

## [9.53.3] — 2026-12-02

### 🐛 Fixed
- Recipes written in "Tb" (tablespoon) or "c" (cup) now convert: "2 Tb butter" is read as a measure, not as a count of two.

## [9.53.2] — 2026-12-01

### 🐛 Fixed
- A line that opens with a long run of figures and fractions is read at once: the pattern that reads a line's leading amount could match such a run in many ways. What it matches has not changed.

## [9.53.1] — 2026-12-01

### 🐛 Fixed
- A measure food taken from the line's own text no longer keeps the tail of a figure (Cayenne Fix Roadmap F-936): "10-ounce package spinach" gives "spinach", not "-ounce package spinach", and "100% cocoa powder" and "7-grain bread" stay whole. It is the fallback when the model's food is not in the line. No prompt changes, and no screen reads the food yet.

## [9.53.0] — 2026-11-30

RecipeParser asks for each line's measure facts, in a call of their own once the recipe is stored (Cayenne's measure facts, slice 2). REFINE's prompt and schema are byte-identical to 9.52.6's. Cayenne's migration `20261201010000_measure_facts_queue.sql` must be live first: every insert writes `facts_due`, and every regeneration writes `facts_claimed_at` too.

### ✨ Added
- The facts worker (`FactsWorker`, under `REGEN_WORKER_ENABLED`): asks for each line's food, form, grams per millilitre or grams of one, and whether a second measure is each item's, with the prompt the benchmark scored, at most twenty lines to a call, and fills only null facts. It adds no second measure: an answer says each or total only of a stored one that does not say it. Every answer is checked against its own line. It asks for every recipe with a line due: a new import, a restore, a regeneration, and a shared copy of a recipe still due (under the recipient). Each of those writers sets `facts_due` to whether a line is due; a regeneration also clears `facts_claimed_at`, so a claim on the old lines writes nothing.
- REFINE works out the writer's second measure from the line's words and the writer's pair, never from the AI's figure. It stores no AI fact, even one its reply carries: a longer REFINE prompt that asked for them lost the recipe's detected system.
- What it costs: one more AI call for each recipe imported, restored or regenerated, and one for each further twenty lines. The facts call sends REFINE's whole prompt again, about 7,100 tokens in and 1,000 to 1,800 out beside REFINE's own (about 6,500 in and 800 out in the recorded replies), so it about doubles a recipe's text calls and draws on the same daily quota as imports; a title-only edit that regenerates is asked again too. The import cap counts recipes, so it bounds an import's; a regeneration and a restore are under no cap. A line the model leaves out of both the ask and its one re-ask (no row repeats its text, a reply with no rows included) is given up: it is settled with no AI facts (its `measure_food` empty, as when an answer names no food), and only a regeneration, an edit or the later backfill fills it. So the lines the model skips cost a recipe at most two calls for each batch of twenty, once (45 lines are at most 6 calls), and a batch whose call fails or whose reply cannot be read costs at most two calls a day while that lasts. The AI pause stops it. A line that is blank or over 2,000 characters is never asked and keeps null facts. The calls are recorded under the action `facts`.
- How long it takes: one recipe a poll, with ten seconds between polls; that pause alone makes 500 recipes imported together at least about an hour and a half, and longer with each call's own time, the other workers' turns and the 20-second `updated_at` gate. Until then a recipe has its writer's second measures and no AI facts.
- The archive reader: an old archive's line keeps the writer's second measure as the new fields, and the AI's becomes nothing. A fact its line cannot hold is dropped. The restore itself makes no AI call.
- The `measure.fact-owner` gate (BLOCK): the facts are named only in `models.py`, `core/measure_facts.py` and `gemini.py`. Two reviewed rules beside it: no unit sizes, and only two callers that ask a model what a food weighs.

### 🔧 Changed
- `measure_hash` covers REFINE's ingredient rules (the state, dual measures and conversion paragraphs) as well as the measure rules.
- A fact dropped from the model's answer or from an archive is logged by its field's name, with no recipe text.

### ⚠️ Rollback
- A RecipeParser older than 9.52.6 drops the new keys when it regenerates a recipe or restores an archive. 9.52.6 itself writes a regenerated recipe's facts as null, and nothing queues that recipe to be asked again. `backfill_f888.py`, its undo and `backfill_ingredient_headings.py` write the whole array from an earlier read and are not run after this release.

### 🧪 Tests
- A new golden, counted lines with bracketed sizes, and four recorded replies of the facts ask.

## [9.52.6] — 2026-11-30

The stored line gains the fields of Cayenne's measure facts, slice 2. Nothing asks for them yet: REFINE's prompt and schema are byte-identical, and an import or a regeneration writes each field as null.

### ✨ Added
- Seven fields on `StructuredIngredient`, read leniently one by one: `also_amount`, `also_unit`, `also_each`, `g_per_ml`, `g_each`, `measure_food`, `measure_form`. Every row and archive RecipeParser writes now carries the keys. A restore keeps the ones its archive holds.
- `recipeparser/core/measure_facts.py`: the rules of a line's second measure and its facts, and `dump_lines`, the one serialiser of stored lines. The Supabase insert, the regeneration update and `CayenneZipWriter` call it. It refuses a fact a check should have dropped (`MeasureFactsError`): an import skips and lists that recipe, a regeneration counts a failure, and `CayenneZipWriter` raises before it opens its file.

### 🔧 Changed
- The unit words and the singular rule move to `recipeparser/core/unit_kinds.py`, and REFINE's written-measure and bracketed-size checks to `measure_facts.py`. The old pair comes out as before.
- "leaves" and "bunches" are now read as "leaf" and "bunch" when the method's counts are matched to an ingredient counted by the piece.
- The changeover, two stored shapes of a line's measure until release step 7, is a dated exception in the architecture doctrine (`config/architecture/ARCHITECTURE.md`, *No shims*).

### 🧪 Tests
- The export contract has a fourth recipe, "Floured Roast Chickens", whose lines hold the facts; the archive is Cayenne's, byte for byte.

## [9.52.5] — 2026-11-30

The benchmark for Cayenne's measure facts, slice 1. No behaviour changes: REFINE's prompt and schema are byte-identical, and the new rules are reached only by `scripts/measure_benchmark.py`.

### ✨ Added
- `scripts/measure_benchmark.py` scores a prompt's grams per millilitre and grams per item against a frozen file of USDA FoodData Central portions (`tests/fixtures/measure_truth.json`, CC0 1.0), on a half of the foods held out. A run's file holds the rules, batch, packing and truth it was run with, and a run of another is not scored.
- `recipeparser/core/measure_facts.py`: the checks on the AI's measure facts (ranges, the line's own words, the kind of line). Not yet called by an import.
- `_MEASURE_RULES`, behind `build_refine_prompt(measures=True)`, and its recorded score. A change to the rules or to a fact field needs a new score (`config/architecture/measure_benchmark.json`): on the half held out, cups right 90% (today 48%), spoons 80% (22%).

## [9.52.4] — 2026-11-29

The shopping list names what the recipe says (Cayenne batch 94, F-911 and F-912).

### 🐛 Fixed
- A classified food that shares no word with its line, or is an aisle key, is asked about again in one short call of its own, which is not offered the doubtful foods. The second answer stands when it shares a word or both calls agree; else the line takes its own words, without a count or a weight. A failed second call never fails the add, but for a cancel or a spent daily quota. This replaces 9.52.3's whole-call retry for an aisle key (F-911).
- The `made` rule: an ingredient whose line sends the cook to another recipe for it is not made (F-912).

### 🔧 Changed
- Every classify golden is re-recorded. A synonym of a known food may come back in the recipe's own word ("3 scallions" as scallion, Parmigiano-Reggiano as itself). Cayenne joins only the pairs in its `FOOD_ALIASES`.

## [9.52.3] — 2026-11-29

Two rules for what the shopping list loses between a recipe and the shop (Cayenne batch 94, F-910 and F-911). No prompt changes.

### 🐛 Fixed
- REFINE puts back the count a line writes before a bracketed size when the model left the amount out: "1 (6- to 8-pound) boneless … city ham" is 1, at 8 pounds, not a line with no amount (F-910).
- The shopping classifier refuses an aisle key ("other") as a food: it asks once more, then uses the ingredient's own name, so the add never fails for it. A remembered aisle key is no longer offered as a known food (F-911).
## [9.52.2] — 2026-11-29

A page read too short is read again, and is never reported as a page without a recipe (Cayenne F-914).

### 🐛 Fixed
- `UrlReader` doubts a page under 600 characters: it pauses, reads it through Jina once more, then directly, and keeps the longest reading. The start of the short page is logged. On 2026-11-29 umamigirl.com answered 376 characters for a page that gave 7,729 moments later.
- A URL job whose page stayed that short and gave no recipe ends in error, saying the page came back almost empty and to paste its text, where it ended `done` with no recipe and no reason.
- A URL job that wrote no recipe no longer clears its host from `refusing_hosts`.

## [9.52.1] — 2026-11-28

ruff checks the whole package on every pull request, and three dead models are gone (architecture compliance roadmap, Phase 3b). No change to the package's behaviour.

### 🔧 Changed
- The 38 ruff findings under `recipeparser/` are cleared: import order, three unused imports and long lines. Every prompt and schema text is unchanged; the long prompt lines are exempt, since wrapping them would change what the model reads.
- CI runs `ruff check recipeparser`. `scripts/` and `tests/` are still checked on the changed lines only.

### 🗑️ Removed
- `TocEntry`, `TocList` and `TocRecipeClassification` (`models.py`), unused since the table-of-contents code was deleted, with their two schema snapshots.

## [9.52.0] — 2026-11-28

The shopping classifier estimates the grams a shopper buys, counts fresh herbs in bunches and counts whole produce whatever measure the recipe uses (Cayenne batch 90, F-882 and F-883).

### ✨ Added
- The classify prompt gains a `grams` rule: the weight bought at the amount given, set for a solid (spoonfuls included), a herb measure or counted produce or meat, and null for a liquid, a food bought by volume, eggs, an unmeasured line and a container counted whole (a tin).
- Fresh herbs are counted in `bunch`, `count` being the fraction of a supermarket bunch, never `sprig` or `leaf`; dried herbs have no count. Produce sold as separate items is counted whatever measure the recipe uses ("1/2 cup diced shallot" is a shallot count). `count` is null for a food bought by weight or volume, never an invented pack ("1 block" of cheese). `grams` is for the food as bought (not cooked) and never 0.

### 🧪 Tests
- `tests/goldens/test_classify_golden.py` gains goldens for gruyere grams, shallot by the cup, herbs in bunches, dried herbs, no grams for liquid, tin, eggs and a garnish, counted meat, and meat and mince by weight. All classify goldens re-recorded with this prompt (owner approved 2026-11-28).

## [9.51.4] — 2026-11-28

Every package the service imports is declared, and every version it runs is locked (architecture compliance roadmap, Phase 3b). No change to the package's behaviour.

### 🔧 Changed
- `requests` and `postgrest` are declared in `pyproject.toml`; both were imported but arrived only through other packages. `google-genai`'s minimum is 1.60, as `requirements.txt` already had it.
- `requirements.txt` is generated from `pyproject.toml` by `scripts/ci/lock_requirements.py` and pins every package, transitive ones included. The versions are the ones the production image built on 2026-11-28 installed. Until now most moved to the newest release at every image build.
- A `dependencies` CI job fails when the lock is stale, or when `recipeparser/` imports an undeclared package (`deptry`).

### 📝 Docs
- `docs/architecture/ACF_ROADMAP.md`: the item is done, and its proposal to replace `requests` with `httpx` is rejected: Dotdash Meredith's sites refuse `httpx` through the page proxy (Cayenne F-687).
- `README.md`: "Dependency Management" describes the lock.

## [9.51.3] — 2026-11-28

Two more project rules are checked on every pull request, both by ruff (architecture compliance roadmap, Phase 3). No change to the package's behaviour.

### 🔧 Changed
- `layers.model-sdk-owners`: ruff's banned-api (`TID251`) now refuses a `google.genai` or `anthropic` import outside the modules that use one today (`gemini.py`, `core/picture_gen.py`, `adapters/ai_search/**`, the entry points that build a client, and the adapters that type or catch it). Tests and scripts are exempt.
- `layers.one-clock`: ruff `DTZ` is on under `recipeparser/`, so a naive datetime cannot be added. The one existing case, the local resume time in `core/quota_wait.py`'s quota-pause message, is now aware (`datetime.now().astimezone()`); the message reads the same.
- The core layer ban moves from a "everything but core" file ignore in `pyproject.toml` to `recipeparser/core/ruff.toml`, so the two `TID251` bans can have different scopes. ruff's other findings are unchanged (222 before and after).

### 🐛 Fixed
- Host detector files (`config/architecture/detectors/*.py`) check out with LF on every platform (`.gitattributes`). A fresh Windows checkout wrote them with CRLF, so their SHA-256 no longer matched the approved bytes and the pre-push gate refused with a stale approval.

### 📝 Docs
- `config/architecture/ARCHITECTURE.md` gains "Model SDK owners" and "One clock", each with a recount; "Layer imports" names where the ruff ban lives.
- `docs/architecture/ACF_ROADMAP.md`: both rules marked done, with the corrected owner list and scope.

## [9.51.2] — 2026-11-28

A broad exception handler can no longer be added that swallows a job cancellation or an exhausted daily quota (architecture compliance roadmap, Phase 3). No change to the package's behaviour.

### 🔧 Changed
- New mandate `fail-loud.quota-cancel-propagate`, checked on pull requests and before every push by a host detector, `config/architecture/detectors/quota_cancel.py`. On an `except` line a change adds, a bare, `Exception`, `BaseException` or `RecipeParserError` clause must re-raise, or follow a clause of the same `try` that re-raises `JobCancelledError` and `DailyQuotaExhaustedError`. A clause that names either error itself is allowed. Exemption: `# fail-loud.quota-cancel-ok: <reason>`.
- The 88 existing handlers that do not let them through are not flagged until their `except` line is edited.

### 📝 Docs
- `config/architecture/ARCHITECTURE.md` gains "Quota and cancel propagate": the rule, the re-raise pattern, approval, and a recount snippet.
- `docs/architecture/ACF_ROADMAP.md`: status and "What is checked today" brought up to date (Phases 0 to 2 done, Phase 3 started); Phase 0's fix PRs and baseline re-run marked done.

**For developers:** host detectors run locally only after an approval. Run `/acf-approve` once in this repository (it covers every worktree) before your next push; CI needs nothing.

## [9.51.1] — 2026-11-27

The shopping classifier's food leaves out words that only name a grade, grain, origin or brand of one food (Cayenne F-891), so "Maldon salt" or "granulated sugar" no longer reaches the list as its own food.

### 🐛 Fixed
- The classify prompt gains a rule over that class of words, not a list of foods: "kosher salt", "Maldon salt", "flaky sea salt" and "Diamond Crystal kosher salt" are "salt", "granulated sugar" is "sugar", "freshly ground black pepper" is "black pepper", and the rule holds for foods it does not name. Cayenne batch 87's variant classes (`FOOD_VARIANT_CLASSES`, #652) stay the predictable floor for salt and black pepper.
- A word that makes it another purchase stays, and the prompt names the ones a word-level rule would wrongly fold: celery salt, smoked paprika, caster sugar, brown sugar, white pepper; sea bass, flaky pastry, granulated garlic, fine green beans; Dijon mustard, Greek yogurt, Thai basil.
- The functionally-distinct guardrail's third example, "table salt is not flaky finishing salt", becomes "celery salt is not salt": batch 87 folds flaky sea salt into salt (owner-approved 2026-11-27).

### 🧪 Tests
- `tests/goldens/test_classify_golden.py` gains a fold set and a keep set. **Not recorded yet:** both skip until someone with a real key runs `pytest tests/goldens/test_classify_golden.py --record-gemini-missing -n0` (two paid calls). The other classify recordings replay with a prompt-drift warning.
- Labels already stored keep their old food until they are classified again.

## [9.51.0] — 2026-11-27

`scripts/backfill_f888.py` brings recipes stored before 9.48.1 and 9.50.1 in line with the parser fixes new imports have (Cayenne F-888). No change to the package's behaviour.

### ✨ Added
- Four classes, run one at a time. `sources`: a source title that is a web address becomes the page's host (F-878). `sizes`: a size in brackets becomes the line's second measure by `fill_bracketed_size` (F-858, as fixed by F-892). `totals`: a cook time taken whole from a stated total loses the prep (F-877). `fetch-times`: a web recipe with no cook time gets its page's JSON-LD times, one fetch a second, no model, filling only what is empty (F-877).
- The script only reads and plans. `--sql` writes one transaction: a guarded UPDATE per row (every column written must still hold its planned-from value), a verification row, and ROLLBACK, or COMMIT with `--commit`. `--commit` needs `--record`, which writes the before-image and is never overwritten. `restore <record> --sql` writes the reverse transaction. `--skip-record` keeps `totals` from repairing a row twice. No body column is written, so nothing regenerates or re-embeds.

## [9.50.1] — 2026-11-27

A size in brackets after the food's name is the size of each item only when the count is 1 or the bracket says "each" (Cayenne F-892).

### 🐛 Fixed
- 9.48.1 (Cayenne F-858) took a lone size after the food's name as each item's whatever the count, so "9 large egg whites (about 280-300 gms)" stored 300 g per egg white and "3 ripe Bosc pears (about 1 pound)" 1 lb per pear. Such a size is now kept only on a count of exactly 1 ("1 standing rib roast (about 8 lb)") or when it says each ("4 pork chops (about 8 ounces each)"); otherwise the line keeps no second measure, as before 9.48.1. A size straight after the count ("2 (15-ounce) cans") is unchanged.
- `fill_bracketed_size(ing)` is the per-line rule, shared with the F-888 backfill of stored recipes.

## [9.50.0] — 2026-11-27

A batter pudding is its own bake type, `batter-pudding`, chosen by how the batter is made, not by the title (Cayenne F-890). **Deploy note:** needs the Cayenne PR for F-890 deployed first: its migration admits `batter-pudding` to `recipes_bake_type_check`, and without it a recipe typed `batter-pudding` is refused on write.

### ✨ Added
- `BAKE_TYPES` gains `batter-pudding` after `quick-bread` (now 15). Cayenne gives it a quick bread's tins and band but its own doneness cue: risen, deep golden and crisp, with the oven door kept shut. Cayenne #648 had given that cue only to a quick-bread whose title said Yorkshire, popover, toad in the hole or Dutch baby.

### 🔧 Changed
- Bake-type step 6 is `batter-pudding / quick-bread`: `batter-pudding` when a thin pouring batter of eggs, milk and flour with no baking powder or soda is poured into hot fat or a hot tin and puffs in a hot oven (Yorkshire puddings, popovers, toad in the hole, Dutch baby), whatever it is called; otherwise `quick-bread`. The fixed order of D29 is unchanged. Before, popovers, Yorkshire puddings and toad in the hole were `quick-bread` on purpose.
- The bake-type probe set's Toad in the Hole and Perfect Yorkshire Puddings move from `quick-bread` to `batter-pudding`. The live probe (`scripts/probe_bake_types.py --runs 2`) gave both `batter-pudding` in both runs; 76/79 cases as expected, the three misses not batter puddings.
- Stored recipes keep `quick-bread`; Cayenne's F-888 backfill retypes them.

## [9.49.2] — 2026-11-27

A Cayenne restore reads its recipe's fields directly instead of probing for them (architecture review 2026-11-25, `soft.no-shims`). No change to the package's behaviour.

### 🔧 Changed
- `Chunk.pre_parsed` is typed `CayenneRecipe`, the only type a reader puts there (`IngestResponse` subclasses it). The restore fast paths, `_citation_from`, `_pre_parsed_to_refinement` and `_restore_spans` read `ingredient_lines`, `direction_steps`, the four citation columns, `pans`, `bake_type`, `bake_step`, `yield_spec` and the detected measures as fields. An export that predates a column still restores: the column parses with the model's default, as it did before. A rename of one of these fields now fails loudly instead of restoring the recipe without it.
- `check_yield` loses its `pans` argument, which nothing has read since D97; `regen._checked_against` and the yield backfill scripts follow.
- `recipeparser.core.regen` no longer re-exports `strip_fat_tokens`; import it from `recipeparser.core.fat_tokens`.

## [9.49.1] — 2026-11-27

The count of broad exception handlers can only fall, and reasoned handlers carry the architecture gate's exemption marker (architecture compliance roadmap, Phase 2). No change to the package's behaviour.

### 🔧 Changed
- New mandate `fail-loud.ratchet`, checked on pull requests and before every push. `config/architecture/fail_loud_ratchet.json` holds each file's count of bare or broad `except` handlers under `recipeparser/` and `scripts/` (141 in 58 files). A change that raises a file's count is refused unless it raises the baseline too.
- 31 handlers whose `# noqa: BLE001` carried a reason now read `# noqa: BLE001  # fail-loud.bare-except-ok: <reason>`, the marker `fail-loud.bare-except` honours. The 50 with no reason on the line are unchanged.
- `no-shims.hasattr` also runs on Claude Code edits (the `hook` site).
- The `soft.fail-loud` review rule knows the exception base (`RecipeParserError` in `recipeparser/exceptions.py`), so the architecture review checks that raised errors come from it.

### 📝 Docs
- `config/architecture/ARCHITECTURE.md` gains a "Fail-loud ratchet" section: what it holds, how to regenerate the baseline, and why a deliberate new handler raises the baseline. `ACF_ROADMAP.md` marks the Phase 2 items done, including the shim removal in 9.49.0, and corrects its claim that the ratchet would quiet the edit hook. The layer-imports auditor's example no longer names the deleted `recipeparser/epub.py` as present.

## [9.49.0] — 2026-11-27

The package-root compatibility shims are gone: import from the real modules (architecture review 2026-11-25, `soft.no-shims`).

**For Cayenne and other callers:** no wire change, and the server entrypoint is unchanged (`recipeparser.adapters.api:app`, as the Dockerfile and `start_server.py` already use). Six Python import paths no longer exist; anything importing or `patch()`-ing them must move:

| Removed | Import from |
|---|---|
| `recipeparser.api` | `recipeparser.adapters.api` |
| `recipeparser.epub` | `recipeparser.io.readers.epub` |
| `recipeparser.pdf` | `recipeparser.io.readers.pdf` |
| `recipeparser.export` | `recipeparser.io.writers.paprika_zip` |
| `recipeparser.supabase_writer` | `recipeparser.io.writers.supabase` |
| `recipeparser.io.category_sources.base` | `recipeparser.core.ports` (`CategorySource`; still re-exported by `recipeparser.io.category_sources`) |

### 🔧 Changed
- Deleted `recipeparser/api.py` (a `sys.modules` alias), `epub.py`, `pdf.py`, `export.py`, `supabase_writer.py` and `io/category_sources/base.py`. The CLI's `--merge` now imports `merge_exports` from `io.writers.paprika_zip`; `io/category_sources/__init__.py` imports `CategorySource` from `core.ports`; the tests import and patch the real modules.

## [9.48.2] — 2026-11-27

A web page's times come from its own JSON-LD, and a page's source title is never its URL (Cayenne F-877, F-878, fix roadmap batch 88).

**For Cayenne:** no wire change. A URL import's `prep_*`/`cook_*` columns now follow the page's schema.org times; `source_title` is a site name or the host, never an address.

### 🐛 Fixed
- The Best Yorkshire Pudding (Serious Eats, imported 2026-11-26) stored prep 5 min and no cook, so Cayenne's total read "5 min"; the same page imported on 11-22 had cook 30 mins. The page's JSON-LD times reached the model only as text, and it dropped two. `page_meta_from_html` now reads `prepTime`, `cookTime` and `totalTime` from the page's JSON-LD (read once, with its pictures) and the URL job passes them as the source's own statement (`SourceMeta`, which gains `total_time`), which beats the model's reading.
- A stated total with a single prep figure and no cook time now fills the cook span with the total less the prep ("Prep 5 min, Total 35 min" cooks for 30), since Cayenne adds prep and cook; it filled it with the whole total. A range, a note, or a total no longer than the prep is the total, as before.
- `resolve_citation` took the model's stated source for a web page as its site name without checking it was a name: the Chilli Con Carne showed its URL. A URL, a bare host or a host with a path now falls back to the page's own title, its host.

## [9.48.1] — 2026-11-27

A size in brackets after the food's name is kept as the line's second measure (Cayenne F-858, fix roadmap batch 84).

**For Cayenne:** no wire change. `converted_amount`/`converted_unit` are now filled (the writer's, `is_ai_converted` false) for lines like "1 standing rib roast (about 8 lb)".

### 🐛 Fixed
- "1 standing rib roast (about 8 lb)" kept `converted_amount` null, so the list read "≈ 1 roast" (owner's holiday test, 2026-11-26). REFINE's bracketed-size pass (F-686, which took only a bracket straight after the count) now also takes a size bracket after the food's name: "(about 8 lb)", "(7 pounds), rind on", "(4 to 5 lb)" (the larger), "(400g each)". Only when the line's unit is a count or none, nothing holds the second measure yet, and the line has exactly one bracketed size ("1 ham (about 7 lb) or 2 small (3 lb) hams" is left alone).

## [9.48.0] — 2026-11-27

The search look offers recipes only: a round-up or guide page is no longer offered (Cayenne F-866, fix roadmap batch 86).

**For Cayenne:** no wire change. A look's `candidates` line can hold fewer rows than before, and takes up to about 4 s longer. Find (`POST /search/find`) is unchanged.

### 🐛 Fixed
- `POST /search/look` returned roundup and hub pages ("13 Crowd-Pleasing Christmas Dinner Sides", "Roasting Guides"), and adding one failed with "Nothing there looked like a recipe" (owner's holiday test, 2026-11-26). Before the look answers, every candidate page from both lanes (the agent's checked finds and the links lane's links) is fetched in parallel, 3 s per page and 4 s for the whole check, and dropped when its HTML declares no schema.org Recipe in JSON-LD. A page that cannot be fetched (a timeout, an error status, a refusal, a challenge page, or still loading after 4 s) is kept: the import says why. Excluded and unread pages are never fetched.
- The links lane's Brave query adds " recipe" to the question the way find's does (`web_query`), and keeps it whole when a long question is trimmed to Brave's 400-character, 50-word limit.

### 🔧 Changed
- The URL reader's direct fetch is now `fetch_page_html(url, timeout)` in `io/readers/url.py` (same user-agent, page proxy, private-address checks and refusals), used by the reader and by the look's recipe check (`adapters/ai_search/recipe_pages.py`). Through the proxy, the connect timeout is now the smaller of 10 s and the read timeout; the reader's 30 s is unchanged.
- `links_query` takes a `suffix` kept whole beside the `site:` group; `build_router` and `look_stream` take a `fetch_page` (the fetch by default; a fake in tests).

## [9.47.0] — 2026-11-26

A restore's bucket picture that cannot be downloaded is now counted as a lost picture, `PipelineController` loses its unused checkpoint and 429 auto-pause code, and the background workers are driven through a typed protocol (architecture review 2026-11-25: the two blocking findings and the `picture_copy.py` important one).

**For Cayenne:** a restore whose old bucket picture cannot be copied now adds a `{"picture": true, ...}` entry to the job's `refused_links`, as a failed upload already did in 9.45.0. No new columns or fields.

### 🐛 Fixed
- `download_bucket_picture` raises `ImageStoreError` when the download fails or comes back empty instead of returning `None`, the same as "no picture". The restore's `_restore_bucket_picture` catches `ImageStoreError` (not every `Exception`), keeps the recipe without its picture and reports it through `on_picture_lost`. A URL that is not a bucket picture still returns `None`; `JobCancelledError` and `DailyQuotaExhaustedError` pass through untouched.

### 🗑️ Removed
- `PipelineController`'s checkpoint persistence (`save_checkpoint`, `load_checkpoint`, `delete_checkpoint`, `_book_hash`, `_checkpoint_path`, the `output_dir` argument) and 429 auto-pause policy (`record_429`, `reset_429_counter`, `trigger_rate_limit_pause`, the auto-resume timer). Nothing outside their own tests called them. With them go `CHECKPOINT_SUBDIR`, `RATE_LIMIT_PAUSE_THRESHOLD` and `RATE_LIMIT_AUTO_RESUME_SECS` (`config.py`) and `CheckpointError` and `RateLimitPauseError` (`exceptions.py`). The controller is now the transition table plus pause, cancel and progress signalling.

### 🔧 Changed
- `run_workers` takes `Sequence[Worker]`, a protocol with `run_once()` and `keeps_loop_busy`, and reads `keeps_loop_busy` directly instead of probing for it. Every worker declares it: `RegenWorker` and `EmbedWorker` `False`, `RecatWorker` and `ShareWorker` `True`, as before.

## [9.46.2] — 2026-11-26

The architecture rules are checked on every pull request and before every branch push (architecture compliance roadmap, Phase 1). No change to the package's behaviour.

### 🔧 Changed
- `.github/workflows/arch-compliance.yml` runs on pull requests. It has two jobs: the arch-compliance plugin's `check-diff` action at 0.3.4 (the `ci` mandates in `config/architecture/mandates.yml`), and ruff on the lines the pull request changed.
- `scripts/ci/ruff_changed_lines.py` runs ruff on the changed Python files and reports only the findings on added or changed lines. The repository's 236 older ruff findings don't fail a pull request that didn't write them.
- `.githooks/pre-push` runs `acf-check-diff --call-site precommit` against `origin/master` whenever a branch is pushed. A finding or a refusal blocks the push. Without the package, the push is refused unless `ACF_PREPUSH_OPTIONAL=1` is set in that environment.
- ruff's layer ban (`TID251`: no `recipeparser.io` or `recipeparser.adapters` imports) now applies only to `recipeparser/core/`, which is the rule's subject. One negated pattern replaces 33 per-file exemptions, and the ban no longer fires on the package-root entry points.
- `.githooks/*` are kept LF on every checkout.

### 🐛 Fixed
- `adapters/gui.py` names `PipelineController` in an annotation without importing it (ruff `F821`). It is now imported under `TYPE_CHECKING`. Annotations there are strings, so this was never a runtime error.

### 📝 Docs
- README and `.githooks/README.md`: enabling the hooks and installing the arch-compliance package. `ACF_ROADMAP.md`: Phase 0 and Phase 1 items marked done; making the CI job a required check is still the owner's decision.

## [9.46.1] — 2026-11-25

The servings fixture's byte check passes on Windows checkouts (architecture compliance roadmap, Phase 0).

### 🐛 Fixed
- `tests/fixtures/servings_source_cases.json` is kept LF in `.gitattributes`, like the other two fixtures shared with Cayenne. With `core.autocrlf=true` it was checked out as CRLF, so `test_fixture_is_byte_identical_to_the_copy_cayenne_runs` failed its SHA-256 pin on every Windows checkout. The committed file was already LF; nothing in it changes.

## [9.46.0] — 2026-11-25

No Gemini call claims temperature 0 any more, and a call that sets a deprecated sampling parameter is refused instead of silently stripped (architecture review 2026-11-25, `soft.no-shims`). Google has deprecated `temperature`, `top_p`, `top_k` and `thinking_budget`: Gemini 4 and 3.6+ ignore them, and for earlier Gemini 3 models (the pinned `gemini-3.1-flash-lite`) Google says to keep the defaults. Since #100 (2026-10-06) none had reached the model; what was false was the claim. No change to what is sent.

### 🐛 Fixed
- `tag_temperatures`, `tag_pans`, `tag_yield` and `estimate_servings` no longer pass `temperature: 0`, which `_finalize_config` had been dropping: every call runs at the model's default sampling, so none is deterministic.
- `_finalize_config` raises `UnsupportedGenerationParameterError` (a `RecipeParserError`) for any of the four parameters, before the retry ladder and before any request; a test also checks that no call site in `gemini.py` sets one.

### 📝 Docs
- `ARCHITECTURE.md` (tagging section) no longer says the TAG stage samples at 0.0, and `config.py` says the tagging accuracy figures were measured on 2026-10-03, under the old sampling.

## [9.45.1] — 2026-11-25

Typed dispatch instead of attribute probing, and a diagnosable search log (architecture review 2026-11-25, `soft.fail-loud` nits and suggestions). No behaviour change for a real PostgREST answer.

### 🔧 Changed
- The household and sharing endpoints map PostgREST's `APIError` by type instead of probing any exception for `.code`; anything else is the existing 503.
- The search look's links lane stays non-fatal but logs an unexpected failure with its traceback (no secret can reach it: Brave errors are converted with `from None`).
- The book-photo check picks Pillow's pixel API by `PIL.__version__` in one helper instead of probing the image.
- The Supabase writer and the search look read declared fields directly; a field the Anthropic SDK renames now fails instead of reading as absent.

## [9.45.0] — 2026-11-25

An import whose categories cannot be loaded now fails instead of finishing untagged, and a lost picture or tag write is counted instead of only logged (architecture review 2026-11-25, `soft.fail-loud`).

**For Cayenne:** a job whose categories cannot load ends `error` with "Your categories could not be loaded, so nothing was imported. Try again in a moment." No new columns or fields. The counts of lost pictures and tag writes go into `refused_links`, which no `ingestion_jobs` column holds yet, so the app cannot show them until it gets one.

### 🐛 Fixed
- The Supabase, YAML and Paprika category sources raise `CategoryLoadError` on an HTTP or network failure, an unreadable or unparsable file, or a database error, instead of returning no categories. Empty still means none defined, no credentials or path configured, or no Paprika categories table.
- The pipeline no longer catches a failed load of the category axes or parents and carries on: the run fails before any chunk.
- A Cayenne restore chunk with no recipe data is reported as skipped instead of vanishing from the counts.
- A picture that cannot be stored keeps the recipe and is counted on the job; a recipe whose tag links cannot be written is counted the same way.
- A failed finalize of the job row is tried once more; if that fails too, the row is left to the liveness reaper (about 5 minutes), which ends it as interrupted.
- `cleanup_jobs.py` checks the fetch and every update and exits 1 when Supabase refuses one.

### 🔧 Changed
- `ImageStore.put` raises `ImageStoreError` when storing fails; None now means no bytes or no store configured. `RecipePipeline.run` takes `on_picture_lost`.

## [9.44.1] — 2026-11-25

Readers, writers and the category editor stop losing things quietly, and two pieces of dead code go (architecture review 2026-11-25, `soft.fail-loud`).

### 🐛 Fixed
- A Paprika entry that cannot be read (corrupt or truncated member, not JSON, JSON that is not a recipe, larger than the cap) is reported in the import's "What was missed" list instead of being dropped. JSON that is not an object used to crash the read.
- `--merge` reports the entries and archives it left out (and keeps going past a corrupt member instead of abandoning the rest of that archive); it prints the written and duplicate counts.
- The category editor refuses to load an unreadable or malformed `categories.yaml` and disables Save, so a Save can no longer overwrite the cook's file with an empty tree. A missing file still opens empty on first run.
- A PDF image PyMuPDF cannot extract is logged with its page and xref instead of being dropped silently.
- JSON-LD that breaks the URL import's picture lookup is logged with its traceback instead of being swallowed.

### 🗑️ Removed
- `recipeparser/toc.py` and its tests: nothing in production called it.
- `PaprikaReader.read_entries_with_images`: no callers.

### 🔧 Changed
- `merge_exports()` returns `MergeResult(path, written, duplicates, unreadable)` instead of a path.

## [9.44.0] — 2026-11-25

A used-up daily Gemini quota or a cancel now stops the work instead of being recorded as one more failure. `recipeparser/exceptions.py` has always said every `except Exception` must let `JobCancelledError` and `DailyQuotaExhaustedError` through; about a dozen handlers did not (architecture review 2026-11-25, `soft.fail-loud`).

### 🐛 Fixed
- The recategorise worker ends the job as an error with the quota message instead of skipping every remaining batch; a cancel inside a batch ends it as cancelled.
- The regen and embed workers release the claim and stop the poll on a used-up quota, so no row loses an attempt (embed stops offering a row after three) to a quota outage.
- A photographed recipe whose import hits the quota is no longer reported as a photo that could not be opened.
- TAG stops on a used-up quota instead of failing one axis at a time.
- A malformed `categories.yaml` raises `ConfigurationError` instead of silently becoming no categories; a missing file still loads empty. A failed categorise call is no longer turned into the "EPUB Imports" fallback; only an unusable reply is.
- `--recategorize` copies an entry it cannot parse through unchanged instead of leaving it out, and prints how many recipes were recategorised, kept as they were and copied unparsed. Quota and cancel stop it with nothing written.
- `refine_recipe_for_cayenne` keeps the error's own type instead of returning None for every failure; None now means only an empty reply.
- `estimate_servings` returns None (with a warning) only for an API failure past the retries or an unusable reply; anything else raises.
- Vision OCR: a page that fails for a lasting reason fails the read ("Gemini Vision could not read page N of M"); a page lost to a transient failure is still left out, and a warning names the missing pages.

### 🔧 Changed
- `recategorize()` returns `RecategorizeResult(path, recategorized, kept_original, copied_unparsed)` instead of a path.

## [9.43.1] — 2026-11-24

Released with Cayenne's shopping PR 3 (its migration 20261124120000_shopping_recipe_pins), which makes pins per-person: an owner's own pin no longer shares a recipe, and a member may copy one only while it is on the household's plans or shopping list, or they pinned it.

### 🔧 Changed
- `POST /household/copy`'s 404 now reads "This recipe is no longer shared in your household." (was "no longer pinned"), the same sentence as the app's `NOT_COPYABLE`. A recipe its owner still pins can now be refused, so "no longer pinned" would be false.

## [9.43.0] — 2026-11-20

Fixes for what the 2026-11-18 Christmas walkthrough's recipes lost on the way in (Cayenne Fix Roadmap batch 66). Each fix is in code: no prompt changed, so no golden was re-recorded.

### 🐛 Fixed
- REFINE drops an AI conversion on a count: "2 limes, juiced, to get 2 1/2 tbsp" no longer keeps ≈ 37.5 ml, which the app scaled and showed as "≈ 50 ml limes". A unit that is not a measure in Cayenne's registry is a count, the same as "3 eggs" in the prompt. The unit lists now carry every registry alias ("tbsps", "kilo", "gms", "fl. oz"…), so a measure spelt another way keeps its conversion. A writer's own size on a count ("1 (14-ounce) can") stays (F-684).
- REFINE adds a line's extra amount: "60g coconut cream, plus 100g extra for the coriander cream" is 160 g, so the method's 60 g and 100 g parts add up and aren't taken back. This works only for a second figure in the line's own unit, or a bare number for a count ("2 lemons, plus 1 to serve"). "1 cup sugar plus 2 tablespoons" and "2 eggs, plus 1 yolk" are left as they are. An AI conversion grows with the amount (F-685).
- REFINE keeps a bracketed size after a count: "1 (4- to 5-pound) brisket" gets 5 pound as its second measure (the larger end of a range, the figure written beside the unit), so the list no longer reads "Beef · 1". "2 (14-ounce) cans" and "1 (400g) tin" work the same way. A model's guess at the size gives way to the brackets (F-686).
- The Paprika reader stores a time written as steps as its total. "2 minutes (fry baris) + 4 minutes (fry onions) + …" took the first figure (2 minutes). It is now rewritten "38 minutes (2 minutes (fry baris) + …)", which both duration parsers read as 38 minutes with the steps as the note. Steps can be joined by "+", ";", "," or "then", and ranges add up as ranges. An alternative ("2 hours or 30 minutes"), a qualifier ("10 mins, plus making the sauce"), a multiplier ("per batch") or a step with no figure is left as written. `core.durations.summed_duration_text` is not part of the shared `parse_duration` contract. The backfill of the 95 rows already stored is separate (F-688).
- ASSEMBLE and the regeneration worker wrap a measure the method writes for an ingredient, so it scales: "Heat 2 tbsp {{oil|none}}" becomes "Heat {{oil|2 tbsp|2 tbsp}} {{oil|none}}". A mention holding its quantity and name, "{{water|800ml water|none}}", is split into "{{water|800ml|800 ml}} {{water|water|none}}". This applies only to a `none` mention of an ingredient measured in that same unit, and only where the parts, old and new, still add up to the line. A count, a range or a rate ("per serving") is left alone (F-689, RecipeParser half; F-499).
- A yield in two cuts scales: "Cut into 4 strips, then cut each strip into six bars" (yield 24) wraps the 4 as a yield count, so the bars scale with the servings (F-499).

### ✨ Added
- `tests/fixtures/scaling_text_cases.json`: two cases, the curry's measured parts and the two-cut yield. Cayenne keeps an identical copy and should take them in its F-689 follow-up.

## [9.42.1] — 2026-11-20

A URL import from a Dotdash Meredith site (Serious Eats, Allrecipes…) gets its picture again.

### 🐛 Fixed
- The URL import's page-meta GET (`_fetch_page_meta`, which finds the page's og:image) is now made with `requests` and the page fetch's headers, as UrlReader's own fetch is. It still goes through `PAGE_FETCH_PROXY`, and without it when the proxy can't be reached. Through the proxy, Dotdash Meredith answered the httpx GET 403 and the requests GET 200 (checked from the production container on 2026-11-20). The import read the recipe through UrlReader but found no picture candidate, so the recipe was stored with no picture and no error: Roasted Brussels Sprouts and Best Chocolate Chip Cookies, both imported on 2026-11-15. The picture's own fetch was never the problem: both pictures answer 200 without the proxy (F-687).

## [9.42.0] — 2026-11-19

Shopping labels now tell a made ingredient from a bought one, and a known food is reused only when the ingredient really is that product. A cook's leftover roast turkey, a ganache made in the recipe or homemade pastry is something they make rather than buy, but it still gets a food and an aisle. And "cheese", "flour" or "chicken" no longer take the food of a specific "cheddar", "bread flour" or "turkey" the cook already has. One refused food no longer sinks a whole aisle batch.

**Deploy order:** merge and deploy this before Cayenne's batch-59 PR, which refuses labels that come back without `made`.

### 🔧 Changed
- `POST /shopping/classify`: every item now carries a required `made` flag (an ingredient the cook makes, not buys). A made ingredient still gets its food and aisle. A bought food that is cooked or prepared ("cooked rice", "melted butter", "toasted almonds") or may be shop-bought is not made, and when unsure `made` is false.
- The KNOWN FOODS rule in the classify prompt reuses a known food only when the ingredient is exactly that product, and never answers a generic known food ("cheese", "flour", "chicken") for a specific ingredient ("cheddar", "bread flour", "turkey") (F-272, F-663).
- `POST /shopping/aisles`: a batch the Decisions API refuses (HTTP 400) is split in half and retried, up to `AISLES_SPLIT_BUDGET = 20` extra calls. A lone refused food answers `other` when others in the batch sorted. A batch refused in full, or past the budget, still returns 503, now with the API's text logged (F-665).

### ✨ Added
- `tests/goldens/test_classify_golden.py` recordings re-recorded: the old replies lacked `made`, and the recordings' config blocks were refreshed too because master's Gemini config had moved. The onion whole-and-chopped sample was kept after about a dozen re-records, because "1 cup chopped onion" sometimes answers count null.

---

## [9.41.0] — 2026-11-18

Searching more deeply now starts from the cook's own categories. Every deeper-search request carries the cook's category tree, the search tools show which categories each recipe is filed under, and the agent is told to treat a category as everything inside it and to lead a count with the Library's own filter count.

**Deploy precondition:** Cayenne PR #536 (migration `20261118120000_ai_recipe_filed_under.sql`, the view `ai.recipe_filed_under`) must be live in production before this deploys. The deeper search reads that view before the agent starts, so without it every `/search/ask` request fails. If the migration is applied after this version is already running, restart the API: it reads the list of views the agent may query once at start, and until then it refuses `run_sql` on `ai.recipe_filed_under`.

### ✨ Added
- `POST /search/ask`: the request now includes the cook's category tree (names quoted and escaped; long trees cut to the top two levels), built by `cook_categories` and `categories_block`.
- `semantic_search` and `keyword_search` rows carry each recipe's `categories`; `get_recipe` adds `filed_under` (axis and category, direct filings) read from `ai.recipe_filed_under`.
- The agent's instructions gain a "The cook's categories" section: categories first, a category includes everything below it, and counts lead with the Library filter's count and reconcile the rest. `run_sql` names the new view.

### 🔧 Changed
- `scripts/ask_goldens.py` sends the same category block.

---

## [9.40.2] — 2026-11-18

The golden-question report now shows whether each answer used the cook's categories, and the golden set has new category questions. Nothing the app does changes; only the script the owner runs against the library.

### 🔧 Changed
- `scripts/ask_goldens.yaml`: new optional field `expect_categories`, and a Categories group of five questions (a parent count, two axes, a list, a cuisine and meal type, and a mood question that should not use categories); the soup count now expects categories too.
- `scripts/ask_goldens.py`: the report marks each answer's category use against its expectation and totals it as `Category use: N of M`.

## [9.40.1] — 2026-11-18

One shared Mela recipe keeps the upload ceiling (owner ruling on 9.33.0's open question). Before, a single `.melarecipe` was exempt from the ceiling at upload, then refused by the reader past 50 MB with "is not a Mela recipe: larger than 50 MB."; the cook uploaded the whole file only to be told no. Merge and deploy before the Cayenne client PR, which refuses the same file before upload.

### 🔧 Changed
- `POST /jobs/file`: only a library export (`.paprikarecipes`, `.melarecipes`) is exempt from `MAX_UPLOAD_BYTES`; a `.melarecipe` over it is the usual 413, "Cayenne takes files up to 100 MB."
- `MelaReader` holds a single `.melarecipe` to `MAX_UPLOAD_BYTES` (`_MAX_SINGLE_BYTES`) rather than the 50 MB per-entry cap, which still bounds each member of a library; its refusal names the ceiling ("is not a Mela recipe: larger than 100 MB.").

## [9.40.0] — 2026-11-18

A used-up daily Gemini quota no longer loses a run's work (#161). Gemini's free tier allows 500 requests a day per model; on The Food Lab (280 chunks) the quota ran out at chunk 81, Gemini answered 429 RESOURCE_EXHAUSTED with a retry delay of 4 h 44 min, RecipeParser retried after 2, 4, 8 and 16 seconds, and stopping it lost all 81 chunks because nothing is written until the end. 9.36.5's second pass for rate-limited chunks would have made it worse: every remaining chunk would have spent its retries twice before the run gave up.

### ✨ Added
- `core/quota_wait.py`: `QuotaWait`, the CLI's answer to a used-up daily quota. The call waits until Gemini says the quota resets, plus a minute (or 30 minutes when it gives no time, or the quota is still used up after a wait), and tries again, spending no retry attempt. One pause is shared by every worker that meets the quota, and logs once ("Waiting until 20:31 (4 h 45 min)… Press Ctrl-C to stop and save the recipes made so far"). After 24 hours of waiting without a success it gives up; a success starts the next day's 24 hours afresh, so a book needing several days' quota still finishes.
- The CLI saves what it made when a run stops early: the daily quota's give-up, any error, Ctrl-C, or SIGTERM (`docker stop`, which kills ten seconds later) write `<book>-partial.paprikarecipes` from the recipes finished so far. The pipeline runs off the main thread so a signal is heard at once, even mid-wait; a stop by signal exits 130 (Ctrl-C) or 143 (SIGTERM). In the GUI, which runs the pipeline on its own thread, the error path saves too, but no signal handler is installed.
- `DailyQuotaExhaustedError`, with the reset time in its sentence ("Gemini's daily request quota is used up. It resets in about 4 h 44 min.").

### 🐛 Fixed
- `gemini._with_backoff`: a 429 whose QuotaFailure names a per-day quota, or whose retry delay is over 15 minutes, is the daily quota (`daily_quota_retry_after`, read from the typed error's body: `RetryInfo.retryDelay`, else the message's "Please retry in 4h44m41.2s"). Checked against the reporter's own 429, which is a test fixture. It is never climbed on the 2-to-32-second ladder. With no `QuotaWait` installed — the server, where a job asleep for hours looks hung to the liveness check (Cayenne F-426) — it raises `DailyQuotaExhaustedError` at once, and the job ends with that sentence as its error message, keeping the recipes it already wrote. A per-minute 429 is handled as before.
- The pipeline stops the whole run on `DailyQuotaExhaustedError`: no per-recipe retry, no second pass, and a chunk queued behind it never starts. The recipes handed to `on_result` before it stay.
- `refine_recipe_for_cayenne`, table normalisation, vision OCR, the servings guess, EMBED and EXTRACT's retry no longer swallow `DailyQuotaExhaustedError` (refine, normalisation and the servings guess no longer swallow a cancel either, which is half of Cayenne F-647).

---

## [9.39.0] — 2026-11-17

### ✨ Added
- `POST /shopping/aisles`: sorts typed shopping-list foods into the twelve aisles with the Gemini Decisions API (`gemini-decision-1`) for Cayenne's "typed items get a section". Request `{"foods": [...]}` (1–200 unique, non-blank strings of at most 200 characters; 400 otherwise); response `{"items": [{"food", "aisle"}]}`, one per food in request order. One Decisions request per call, one `choice` question per food over the twelve aisles described by Cayenne's labels; a winner under `AISLE_MIN_CONFIDENCE` (0.5) is answered `other`. Same auth, AI gate and error mapping as `/shopping/classify` (missing key, Gemini refusal → 503; 429 → 503 busy; timeout → 504; an unreadable reply → 502). Recorded in `ai_usage` as action `classify`, step `aisles` (the table's action check admits no new action). New environment overrides `GEMINI_DECISION_MODEL`, `GEMINI_DECISIONS_URL`, `AISLE_MIN_CONFIDENCE`. The endpoint is called over httpx, not google-genai's `client.decisions` (google-genai ≥ 3.2 needs pydantic ≥ 2.12.5 and moves onto httpx2).

---

## [9.38.0] — 2026-11-17

### ✨ Added
- `POST /search/find`: Add Recipe's search turn asks Brave Search directly, on the cook's sites and on the web at once, with no model; its own cap of 30 an hour and 100 a day (Cayenne's Brave search turn design, 2026-11-17)

---

## [9.37.0] — 2026-11-17

### ✨ Added
- Looks also show up to 3 plain links from Brave Search on the sites Anthropic's tools refuse; nothing on those pages is read (Cayenne §11, the owner's rulings of 2026-11-16/17). The web look asks Brave about the whole refused set, the sites look about the cook's own sites in it; one request per look, sent alongside the agent and cut at 5 s, and none when no refused site is in scope. The lane caps its site list to fit Brave's query limits (400 characters, 50 words, the question keeping at least 150 characters), the known refused sites first, and logs one warning when it cuts; link titles are unescaped, and a web look's links show the cook's own name for their site. The links follow the agent's finds in the one `candidates` line, each carrying Brave's description of the page as its note (tags stripped, unescaped, clipped like a find's note; empty when Brave gives none), through the same `yours`/`blocked` classification. Brave failing, timing out or finding nothing adds no links and no error; when the agent fails, its error line stands alone. `no_sites` is sent only when neither the agent nor the links lane has a site. Each request is recorded in `ai_usage` as step `look_links`, model `brave-web-search`. New environment variable `BRAVE_SEARCH_API_KEY`: without it a look shows no plain links (one warning per process) and is otherwise unchanged.

---

## [9.36.5] — 2026-11-17

A failure no longer takes a chunk's other recipes with it. RecipeParser #149: a run of The Curry Guy Bible produced 176 recipes where the run before produced 217, while the log said "23/23 chunks succeeded". Four chunks, about forty recipes, were lost whole: two to EXTRACT still getting Gemini's free-tier 503 "high demand" after its retries, one to a single recipe whose REFINE failed after a 503, one to a single recipe whose Fat Token said `ing_1` for `ing_01`.

The per-call retry budget (Cayenne F-426, 180 s for a transient error) is unchanged: no call waits longer. A failure gets another try later instead, when the spike may have passed.

### 🐛 Fixed
- `_process_chunk`: a recipe whose REFINE, EMBED or ASSEMBLE fails is tried once more after the chunk's other recipes, and failing again is skipped with a reason that names it ("Wings: ValueError: …"); the rest of the chunk is kept, in source order. A cancel still stops the chunk: `refine()` reads one as a failure, so the pipeline checks for it before retrying.
- `run()`: a chunk lost to a transient Gemini failure (503, 500, 504) or a rate limit (429) is tried once more after every other chunk is done. It counts once in the progress and is reported as skipped only if the second try fails too. Any other failure is not retried, so a broken key fails no slower.
- The summary says what was lost: "finished. 21/23 chunks succeeded, 2 failed (3 given a second try) → N recipe(s)." (was "23/23 chunks succeeded" whatever happened).
- `refine()`: a Fat Token whose id differs from one ingredient's only by zero-padding (`ing_1`, `ing_001` for `ing_01`) is read as that ingredient, with a warning, instead of failing the recipe. An id that matches no ingredient still fails it.

---

## [9.36.4] — 2026-11-17

A `.paprikarecipes` archive from an EPUB or PDF imports into Paprika 4. Paprika 4.0.10 for Windows refused every recipe with a photo, logging "Refusing Paprika file with an invalid photo p264.jpg" (RecipeParser #149): the writer named each photo after the book's own image. Measured on Paprika 4 on 2026-11-17: the reporter's entry failed as written and with only `photo_hash` added, and imported once the photo was named `<UUID>.jpg`, with or without the hash. Paprika 3 accepts either name, which is why it went unseen.

### 🐛 Fixed
- `PaprikaWriter`: a photo is named `<UUID>.<ext>` as Paprika names its own, fresh on every export, so two recipes sharing one image, or a book imported twice, never bring Paprika a photo it already has (Paprika 3 crashed on one whose name and bytes it held, 2026-11-16). `photo_hash` is the upper-case SHA-256 of the image, as in Paprika's export (was always `""`). A recipe without a photo still has no `photo` key.

### ⚠️ Changed
- `tests/goldens/test_e2e_golden.py` normalises a photo's name to its extension, since it differs per run; the goldens gain `photo_hash`.

---

## [9.36.3] — 2026-11-16

`POST /jobs/file` takes files up to 100 MB (was 50 MB). An illustrated cookbook EPUB runs past 50 MB, and one was refused (Cayenne bug report 63285b5d). Cayenne's intake carries the same number and must ship with it (Cayenne `domain/ingestion.ts`); until it does, the web app still refuses at 50 MB before uploading.

### ⚠️ Changed
- `config.MAX_UPLOAD_BYTES`: 100,000,000 (was 50,000,000). The 413 sentence follows: "Cayenne takes files up to 100 MB." Paprika and Mela exports stay exempt.

### ✨ Added
- `config.MAX_PICTURE_BYTES` = 50,000,000: `POST /recipes/{id}/image` keeps the old ceiling. That endpoint holds the whole picture in memory on a 2 GB VM (F-426), and no recipe photo needs more. `_too_large_sentence` takes the ceiling that refused the file.

---

## [9.36.2] — 2026-11-16

### 🐛 Fixed
- **A refused web look failed for good.** If the API refused some of the web look's `blocked_domains` (HTTP 400, as it does for a site its crawler may not read), 9.36.0 remembered them and returned `failed`, and every later web look listed them again and failed the same way. The look now drops those domains and runs once more, inside the original time limits; the next web look no longer lists them, and a second refusal is a `failed` line.
- **The blocked list's order.** The list is the cook's own sites, then the sites Anthropic's crawler refuses, then the hosts that refused an import in the last 30 days, cut at 64 (9.36.0's entry said 100; the code already used 64), so the recently refusing hosts are cut first and the cook's sites last.

---

## [9.36.1] — 2026-11-16

Two defects in the local CLI and GUI, reported in issue #149.

### 🐛 Fixed
- **Local imports tagged nothing.** `YamlCategorySource` read only an `axes:` file, but the app writes `categories.yaml` as a `categories:` tree (the bundled default, `--sync-categories`, the GUI editor), so every CLI and GUI run logged "missing top-level 'axes' key" and gave every recipe 0 categories. It now reads the tree too: every name is offered on one axis, `Category`, so TAG makes one call per batch (not one per top-level name, which a 5-RPM free key cannot afford), and a child keeps its parent through `load_parents`. Names are stripped and offered once; the first occurrence decides the parent. An `axes:` file reads as before.
- **`--concurrency` defaulted to 4, not 1.** With no `--concurrency`, `run_cli_pipeline` left the pipeline at its server default (`core/pipeline.py`, 4) while `--help`, the README and `config.MAX_CONCURRENT_API_CALLS` all say 1. The CLI now passes `config.MAX_CONCURRENT_API_CALLS`. The server's default is unchanged, and the GUI always passed its own value.

---

## [9.36.0] — 2026-11-15

`POST /search/look` takes `scope`: `"sites"` (the default, today's look on the cook's own sites) or `"web"`, a look on the open web for the gaps in an answer. The web look sends no `allowed_domains`; it sends `blocked_domains` instead (the cook's own sites first, then hosts that refused an import in the last 30 days, then sites Anthropic's crawler refuses, at most 100), and uses its own prompt. It never returns `no_sites`, and a find on any site is checked as before (fetched in this request, `https`, unambiguous). The response stream is unchanged. Request body: `{"question", "answer", "chosen", "measuring", "exclude", "scope"}`.

---

## [9.35.0] — 2026-11-15

A recipe page is fetched from the owner's home connection, and the image is pinned to Debian bookworm, so Dotdash Meredith's sites (Allrecipes, Serious Eats, EatingWell, Simply Recipes, The Spruce Eats) import again. The owner's decision of 2026-11-15 revisits the 9.21.0 ruling ("no evasion of bot protection") for these two changes only. A browser-fingerprint imitation (curl_cffi and the like) is still out. Every URL import from these sites failed: 18 of the 22 URL jobs since 2026-09-01 (the four that succeeded were all NYT Cooking; the other failures were The Woks of Life, which serves the VM again today).

Root cause, measured from the production VM on 2026-11-15 with the reader's own request (same headers, same `requests`):
- From the VM's Google Cloud address (AS396982) every Dotdash page answers **402** (pay-per-crawl), or a 403 challenge, whatever the client.
- From the home address through the Pi, `python:3.11-slim` (now Debian trixie, OpenSSL 3.5, JA4 `t13d1713h1_…`) is still challenged on four of the five sites (403, `cf-mitigated: challenge`).
- From the home address with `python:3.11-slim-bookworm` (OpenSSL 3.0, JA4 `t13d1812h1_…`, the same handshake as the owner's PC), all six test pages came back 200 with their Recipe JSON-LD.

**Deploy notes:** `PAGE_FETCH_PROXY: http://100.70.123.60:8888` is already in the `api` service's `environment:` in Cayenne's `deploy/docker-compose.yml` (Cayenne #511; it is not a secret). That address is the Pi's tinyproxy, which admits only the VM's tailnet address. Without the setting nothing changes but the base image. Merging deploys (container restart); nothing to migrate.

### ✨ Added
- `PAGE_FETCH_PROXY`: an HTTP proxy the page fetches go through: `UrlReader`'s direct fetch (every redirect hop) and `_fetch_page_meta`. Jina, Gemini, Supabase and picture downloads never use it. A proxy that cannot be reached (a `ProxyError` or connect timeout, with a 10 s connect limit) is logged and skipped, so the Pi being off is no worse than no proxy: a refusing site still ends in "refuses automated readers (HTTP 402). Open it in your browser…".
- `is_cloudflare_challenge(headers)`: a `cf-mitigated: challenge` response header is a challenge page, whatever the page is titled. Dotdash Meredith's challenge is titled "Simple Page", which `looks_like_html_challenge` never knew; a 403 already refused, but a challenge served with a 200 would have been read as the recipe.

### ⚠️ Changed
- `Dockerfile`: `FROM python:3.11-slim-bookworm` (was `python:3.11-slim`, which moved to trixie). Bookworm is Debian oldstable with security support. Cloudflare may start challenging OpenSSL 3.0's handshake too; then these sites fail as they did before this release, with the same message.
- A direct fetch that Cloudflare challenges says "is blocked by the site's bot-protection challenge page." (was "refuses automated readers (HTTP 403).").

### 🧪 Tests
- `tests/unit/readers/test_url_direct_fallback.py`: no proxy, the proxy for the direct fetch and never Jina's, every redirect hop through it, a dead proxy falling back to a plain fetch, a dead proxy and a 402 still naming the site, a blank setting, the challenge header on a 403 and on a 200.
- `tests/test_api.py::TestFetchPageMeta`: the page meta fetched without a proxy, through it, and without it when it fails.

## [9.34.2] — 2026-11-14

### 🐛 Fixed

- **"Look on sites you use" found nothing when the cook's sites had the recipe** (Cayenne bug report 5c6f4904's retry). Asked for tomatoes provençal, the look's searches did find Food52's and Food Network's recipes. But the model ran them from the web tools' dynamic-filtering code, couldn't read what came back, used up its 4 searches and offered nothing. Both web tools now set `allowed_callers: ["direct"]`, so the model calls them itself and reads the results.
- The prompt now says to read each page **with web_fetch** before offering it, and that a find it didn't fetch is thrown away. With direct calls, the model offered three finds from search-result text alone, and the server's fetched check dropped every one.
- The look may search 6 times (was 4), so one empty query doesn't end it.
- `thespruceeats.com` and `bbc.co.uk` join `KNOWN_UNSEARCHABLE` (seen refused 2026-11-14).
- `scripts/look_goldens.yaml` adds `tomatoes-provencal`, with the owner's readable sites.

## [9.34.1] — 2026-11-14

### 🐛 Fixed

- **"Look on sites you use" failed when the retry met another crawler-refused site** (Cayenne bug report 5c6f4904, Cayenne F-626). A request naming a site Anthropic's crawler refuses fails with an unbilled 400. The look dropped the refused sites and retried only once, so when the refill brought in another refused site (`epicurious.com`), the cook saw "Couldn't answer that just now." The look now retries up to `MAX_SITE_ATTEMPTS` (4) requests while each refusal names a site it sent. It also skips the sites known to be refused from the start (`KNOWN_UNSEARCHABLE`): `bbcgoodfood.com`, `bonappetit.com`, `epicurious.com`, `nytimes.com`, `seriouseats.com`, `simplyrecipes.com` and `theguardian.com`. `cooking.nytimes.com` is accepted.
- `scripts/look_goldens.yaml` no longer seeds refused sites (Cayenne F-627).

## [9.34.0] — 2026-11-14

Answers report gaps; `POST /search/look` looks for them on the cook's own sites; refusing sites are recorded; pasted text may carry its web address. Cayenne Library AI search Stage 5 (spec `docs/superpowers/specs/2026-11-13-ai-search-stage-5-sites-you-use-design.md` in IanDBallard/Cayenne). **Deploy order:** Cayenne's `refusing_hosts` migration first, then this release, then the Cayenne client.

### ✨ Added
- Answers report gaps: each alternative of a recipes answer carries `gaps` (`{group, missing}`, at most 4; `group` -1 is the alternative as a whole) and a `none` answer carries `gap`. Out-of-range gaps are dropped; the prompt says never to invent one.
- `history[].added`: recipes the cook added from a site to an earlier answer (`{alternative, group, heading, recipe_ids}`, at most 8 per turn); their ids are admitted and named in the request text.
- `POST /search/look`: a look on the cook's own sites (their top 8 recipe hosts, read through `ai_reader` under the cook's claims) for the chosen alternative's gaps, with Anthropic's web search (at most 4) and web fetch (at most 8), 8 rounds, 60 s and a 40k task budget. Request `{question, answer, chosen, measuring, exclude}`; no gaps → 422. Refusals before the stream as `/search/ask` (401, 422, 503, 429); a look spends one search slot. The stream is progress lines, then one `candidates` line (`{gap, url, title, site, note, status: importable|blocked|yours, recipe_id?}`) or one `error` line (`no_sites`, `timeout`, `failed`). A candidate survives only when it is `https`, on one of the cook's sites, and was read by a successful web fetch in that request; titles are cut to 200 characters and notes to 160, as plain text; at most 3 per gap and 8 in all; excluded addresses are dropped. Usage is recorded as step `look`.
- Sites Anthropic's crawler refuses (the whole request fails with a 400 naming them) are remembered for a day in the process, dropped, and the look retried once; with none left the error is `no_sites` ("None of the sites you use can be searched.").
- `scripts/look_goldens.py` and `look_goldens.yaml`: 10 on-demand golden looks with seeded hosts; the report gives each look's cost and time and checks every candidate's host and that it loads. It spends real money; run it only with the owner's OK.
- `public.refusing_hosts` (Cayenne's table, service role only): a URL import refused by a site records its host; a successful URL import from the host clears it. Best effort; never fails an import.
- `POST /jobs` takes `source_url` with pasted `text` (`https`, at most 2,000 characters, never fetched): it becomes the chunk's source address and web citation.

## [9.33.0] — 2026-11-14

Mela import (Cayenne spec `docs/superpowers/specs/2026-11-13-mela-import-design.md` in IanDBallard/Cayenne). Merging deploys (container restart); deploy before the Cayenne client PR merges, since the client starts offering Mela files at Add Recipe.

### ✨ Added
- `MelaReader` (`io/readers/mela.py`): reads a Mela library export (`.melarecipes`, a zip of `.melarecipe` JSON files) or one shared `.melarecipe`. Each recipe becomes one chunk with its picture, times, yield, notes and source link; `favorite` sets `is_favourite` when the row is created (`Chunk.restore` → `RestoreFields`). Mela categories, Want to Cook, `id` and `date` are dropped, as Paprika import drops categories. `#` lines are headings; `mela://` and web links in text are reduced to their labels.
- `InputType.MELA`; `POST /jobs/file` routes `.melarecipes` and `.melarecipe` to it, and exempts both from `MAX_UPLOAD_BYTES`, as Paprika exports are.
- Refusals: "is not a Mela export: not a ZIP archive.", "is not a Mela recipe: not readable JSON.", "is not a Mela recipe: larger than 50 MB.", "contains no recipes." A recipe that cannot be read, is over 50 MB, or has no recipe text is named under "What was missed"; a notes-only recipe sends its notes as the method.
- Pictures are capped at 15 MB each and 512 MB per read; recipes past the cap import without their picture (logged).
- Golden corpus fixture `banana-bread.melarecipes` and its reader golden.

### 🔧 Changed
- `PaprikaReader` and `MelaReader` share the chunk text and citation builders (`io/readers/_recipe_text.py`); Paprika output is unchanged.

## [9.32.0] — 2026-11-13

Cayenne Library AI search becomes a continuing conversation: the phone sends every earlier turn, and the server reads them all.

### ✨ Added
- `/search/ask` takes `history`, every earlier turn of the conversation (0 to 5 turns of `{ question, answer, chosen }`, oldest first; `chosen` is the alternative the cook was looking at). More than 5 turns, or `history` together with `previous`, is a 422. The request text lists each turn, and the answers' recipe ids are admitted from every turn. `previous` and `filters` are still accepted for one release (an old app's `previous` is served as a one-turn history); the next release drops them.
- `ToolBox.admit_answers` replaces `admit_previous`; `scripts/ask_goldens.py` feeds a refinement the whole chain of entries it refines.

## [9.31.0] — 2026-11-11

Cayenne Library AI search, stage 3: `POST /search/ask`, the agent behind a deeper Library search, answered as a stream. Inert until Cayenne's Stage 4 calls it. **Deploy note:** two new secrets, `ANTHROPIC_API_KEY` and `AI_READER_DATABASE_URL` (a Supavisor pooler DSN that logs in as Cayenne's `ai_reader` role, with its password); a Cayenne deploy PR carries them to the VM. Until both are set the endpoint answers 503 and nothing else changes. The owner sets `ai_reader`'s password and creates both secrets.

### ✨ Added
- `POST /search/ask` (`adapters/search_api.py`): `{ text, today, measuring, filters, previous? }`. Refusals before the agent starts are ordinary JSON errors: 401, 422, 503 when not configured or paused, 429 with `Retry-After` past 10 searches an hour or 30 a day per user (exempt users uncapped). After that the response is `application/x-ndjson`: `progress` lines, then exactly one `answer` or `error` (`timeout` or `failed`) line. A cook who leaves stops the agent before its next model call; the search still counts.
- The search agent (`adapters/ai_search/`): a statement gate that admits one `SELECT` over Cayenne's `ai` views (`sql_gate.py`); the `ai_reader` connection, read-only and carrying the cook's token claims so row-level security shows only their recipes (`ai_db.py`); four tools (`tools.py`); the instructions and request context (`prompt.py`); the answer shape and its checks, which keep only recipes a tool returned and the cook owns (`answer.py`); and the loop, at most 10 rounds, 30 seconds and a 40,000-token budget (`agent.py`). Its Claude calls are recorded in `ai_usage` under `search`, step `agent`.
- `config.AI_SEARCH_MODEL` (`claude-opus-5-5`, overridable) and `config.ai_search_secrets()`.
- Hardening: the answer's strings and lists are bounded, so an oversize `previous` answer is a 422 (`finalize` cuts the agent's own answer to the same limits); the 200-row cap is enforced on the server (a server-side cursor, 201 rows fetched), so one huge join cannot exhaust memory; and the 30 seconds cover tool work too (statement timeouts and pool waits cut to the time left, the embedding call at most 8 s with no retry, a round that ends late is a timeout). `gemini.get_embeddings` takes an optional `timeout_secs`.

### ⚠️ Changed
- New dependencies: `pglast>=8.7,<9`, `psycopg[binary]>=3.2`, `psycopg-pool>=3.2`, `anthropic>=2.8.0,<3`.
- `requires-python` raised to `>=3.10` (pglast 8 needs it).
- The AI gate's `check` takes `search=True` for the search rate limit.

---

## [9.30.0] — 2026-11-10

Cayenne Library AI search, stage 1: a recipe's embedding covers its title, its category names, its ingredient lines and the first 400 characters of its directions, and stays current when any of them change. **Deploy note:** deploy after Cayenne's `20261110120000_embedding_rev` migration is applied; before it, `EmbedWorker` logs a missing-function error on every poll and its `ai_usage` rows are rejected.

### ✨ Added
- `build_embedding_text` in `core/stages/embed.py`: the one embedding text, one part per line, empty parts left out. Category names under the Lists root are excluded by the database.
- `EmbedWorker` (`adapters/embed_worker.py`), started with the other workers: claims rows from `claim_stale_embeddings`, embeds them, and writes `embedding` and `embedded_rev` guarded by `embed_rev`; a failure goes to `embed_failed` (three per revision, then the row waits for a change). Body columns are read through `raw_body_column`, so a double-encoded value is a recorded failure. Its Gemini usage is recorded as `embed`.

### ⚠️ Changed
- `embed()` builds its input with `build_embedding_text` and takes an optional `category_names`. Import and regeneration still write an interim vector without categories; `EmbedWorker` replaces it about half a minute later.

---

## [9.29.1] — 2026-11-08

A site behind a PerimeterX (HUMAN) bot wall is reported as refusing automated readers, not as a page with no recipe in it.

### 🐛 Fixed
- `UrlReader` recognises PerimeterX's "Access to this page has been denied." wall, which Jina renders as a 200, and raises `SiteRefusedError` for it: the job now says the site is blocked by its bot-protection page and suggests pasting the recipe's text. Before, the wall's text went to the model and the job said "no recipes found" (thekitchn.com, 2026-11-08). The direct fetch recognises the same wall by its title or its `captcha.px-cdn.net` script, should a site ever serve it with a 200.

---

## [9.29.0] — 2026-11-07

Yield kinds stage 3 (Cayenne D95–D97): a component is kept as one whether or not it names a tin or an area, a crumb crust is a component like any other, and a crumble's crumbs are its topping. **Deploy note:** deploy after Cayenne's stage 3 PR is live (it fits a component with no tin and no area from its weight); the scoped re-run (`yield-scope-3.txt`) runs on this release.

### ⚠️ Changed
- `check_yield` no longer stores a component with neither a fittable tin nor an `area` as servings: it stays a component with `area` null and its line lists kept (D97); Cayenne fits it from its weight. `has_fittable_tin` and `COMPONENT_TIN_FAMILIES` are removed; `check_yield`'s `pans` argument is no longer read.
- `check_yield` no longer stores a crumb crust as servings (D84 superseded by D95).
- `check_yield` reads a `crumb` container with no base as a crumble top, with its component lines moved to topping, so a crumble is no longer dropped as "no base and no top" (D96).
- The yield rules say a crumble, crisp or streusel over fruit is a topping, never a crumb crust, with an apple crumble and a graham cracker crust as examples, and that a crust or dough with no tin and no size is still a component. The prompt snapshots are updated on purpose.
- The probe set flips six stand-alone pastries, doughs and the graham crust to `component`.

## [9.28.1] — 2026-11-06

Yield kinds (Cayenne F-559): a dough by area always carries its container.

### 🐛 Fixed
- `check_yield` stores the pizza-dough container (flat base, no sides, no top, standard thickness, every ingredient line the component) on a component that keeps its `area` but has no container, whether the model gave none or one was dropped, with the warning "yield component by area with no container stored as pizza dough". The model dropped it between runs on two production doughs; the Cayenne client already read such a row as pizza dough, so parser and client now agree in the data.

---

## [9.28.0] — 2026-11-05

Yield kinds stage 2 (Cayenne): pieces and component areas carry the counts and sizes the recipe states. **Deploy note:** deploy after Cayenne's stage 2 PR is live; the stage 2 backfill runs on this release with `--settle-pieces`.

### ⚠️ Changed
- `check_yield` keeps a component that has an `area` (a count and a diameter) even when the recipe names no tin, so a pizza dough sized "4 × 30 cm" stays a component (P21); a component with neither a tin nor an area is still stored as servings.
- `check_yield` stores a `pieces` kind whose `pieces` group was dropped (no whole count of 1 or more) as `servings`, container kept with its line lists emptied, with the warning "yield pieces with no count stored as servings": the Cayenne client scales a pieces recipe by that count and cannot scale a row without it.
- The yield rules name the piece and its stated size: "noun" is the thing itself in the singular, never "serving", "piece" or "slice" when the recipe names it; a galette or free-form tart is usually 1; a topped pizza's count is the pizzas and its size their diameter; "weight_g" and "diameter_mm" only when the recipe states them, never derived from the ingredients; a dough with no tin gives its count and diameter as "area". The prompt snapshots are updated on purpose.
- The probe set (`tests/goldens/yield_kinds/cases.csv`) scores counts and sizes: two optional columns, `expected_count` and `expected_size` (a piece's weight in grams, else its diameter in millimetres; blank is not scored), filled for the stage 1 pieces recipes whose text states them, plus six new pieces cases (60 in all). `scripts/probe_yield_kinds.py` compares them.
- `scripts/backfill_yields.py` takes its second scope (P22: breads, pizza and untinned pastry without a `yield_spec`, the recipes already tagged `pieces`, and servings recipes that carry an `area` or a pizza `container`; run with `--settle-pieces` and `--ids-file`). A tagged pieces recipe whose spec states neither a weight nor a diameter is noted "pieces: no size stated" in the review, and the summary prints `pieces with no size: N`.

---

## [9.27.0] — 2026-11-04

How a recipe's yield is measured (Cayenne yield kinds): servings, pieces, or a component that goes into or onto another recipe, and the pastry or dough container a pie, tart, quiche or crust makes. **Deploy note:** run this release only after Cayenne's `20261103120000_yield_kinds.sql` is live (it adds `recipes.yield_spec`); the stage 1 backfill runs on this release.

### ✨ Added
- `yield_spec` on REFINE's output (`YieldAnswer`: the kind, the container with its pastry, base, sides, top, thickness and the 1-based `component_lines` and `topping_lines`, the area of a component, the pieces of a pieces recipe), asked by one rule block (`_YIELD_RULES`, templated from `core.yields` so the vocabularies cannot drift) whose first test decides the kind and whose second decides the container. After REFINE, `check_yield` runs against the ingredient list REFINE wrote and the stored dict goes on `CayenneRefinement.yield_checked`; the import writes it to `recipes.yield_spec`.
- A yields-only pass: `build_yields_prompt` and `tag_yield`, for the backfill. The ingredients are numbered 1-based over every line, headings included and marked `(heading)`, so the model's positions are the ones `check_yield` maps to ids; the recipe's tins and bake type are given as stored.
- Regeneration writes `yield_spec` too. A yield the cook edited (`edited: true`) keeps the cook's kind, container pills, area and pieces; only `component_lines` and `topping_lines` are re-derived, because ingredient ids are re-minted by position on every regeneration (Cayenne yield kinds P6). The worker reads the row's `yield_spec` with its tins.
- `scripts/backfill_yields.py`: `yield_spec` for existing recipes through the yields-only pass, dry run by default; `--all-users`, `--ids-file PATH`, `--workers N`, `--live --record PATH` (compare-and-set on the revisions, `yield_spec` and every `cook_*` column as read, the record flushed before each write; `--live` refuses without a fresh `--record` and stops before any work if the new columns are missing) and `--restore PATH` (only rows marked written, and only while their `yield_spec` is still the one that run wrote). Each saved kitchen scale is settled once (Cayenne yield kinds D77, D83); `--settle-pieces` is off until stage 2. The stage 1 live run of 2026-11-05 on the 270-recipe scope: 222 servings, 46 pieces, 2 component, 0 failed, one saved scale cleared, one pieces scale left for stage 2, 35 assemblies with no component lines.
- `scripts/probe_yield_kinds.py` and the 54-recipe probe set (`tests/goldens/yield_kinds/cases.csv`): 52/54 on two live runs with the same answers; the two misses are stage 2 kinds.

### ⚠️ Changed
- `check_yield`: a component demoted to servings (no fittable tin, or a crumb crust) has its `component_lines` and `topping_lines` emptied, so the number moves every line; a container with no rolled piece (no base, crumble or no top) has its `component_lines` moved to `topping_lines`. The yield rules say a crumble, streusel or crisp topping's lines are `topping_lines`, never `component_lines` (prompt snapshots updated).
- `check_yield` stores a `component` whose pastry is `crumb` (a pressed graham or biscuit crust) as `servings`, container kept: a pressed crust's thickness differs from rolled pastry's, and stage 3 models it (D84).
- `check_yield` stores `component` only when the recipe has an unremoved tin in the pie tins families (pie, tart, round-cake, square, traybake); a component with none (rough puff, a suet pastry, a pizza dough sized by count and diameter) is stored as `servings` with its container and area kept, because the stage 1 client can only scale a component through a tin. Stage 2 lifts the rule.
- The yield rules, amended after the 54-recipe probe: a crust that makes a double crust, a lid or two rounds (even only in its yield words) is top full, an open shell top none; cookies, biscuits, muffins, cupcakes, scones, brownies, bars and traybakes are servings; galettes, free-form tarts, crostatas, individual pies, hand pies, pasties, turnovers, sausage rolls and pizza baked on a stone, steel, tray or sheet are pieces, only a deep-pan or skillet pizza is servings.
- REFINE's schema gains `yield_spec`; its prompt gains the yield rules under rule 5. The prompt and schema snapshots and the stage and end-to-end goldens are updated on purpose (a `yield_spec` of null throughout).
- Yield hardening after the whole-branch review: a yield check that raises costs the yield, never the recipe; a huge or non-finite count or position is dropped, not raised; a piece's `diameter_mm` is kept only within 10..1000 mm (an infinity can no longer reach jsonb); regeneration re-checks the fittable-tin rule against the cook's tins when it writes them back; an archive whose `yield_spec` is not an object loses only that field on restore.
- Version 9.27.0.

---

## [9.26.0] — 2026-11-01

The owner's second reading of the pie tins backfill dry run: a pie whose filling never bakes can no longer be a crust, a pavlova is never a sponge, a meat pie bound with egg is savoury, and a Gypsy tart is a custard tart (Cayenne pie tins). **Deploy note:** run the scoped pie tins backfill on this release, not on 9.25.0.

### ✨ Added
- `filling_quote` on REFINE's output and the pans pass's answer, asked before `bake_type`: the words of the step that puts a filling or topping into or onto a crust, or null. `check_bake(..., filling_quote=None)` drops `pie-shell` whenever a quote is given, so step 10 can never catch a recipe that makes a filling (Mango Pie). A yes/no field was tried first, and the model answered it to match its own bake type (Banoffee Pie: "no filling", `pie-shell`).

### ⚠️ Changed
- A meringue, pavlova or dacquoise is never `sponge`, even baked in cake tins as layers (Strawberries and Cream Pavlova).
- A filling that is mostly meat is `pie-savoury`, never `pie-custard`, even when eggs bind it or are baked on top (Sweet and Spicy Beef and Pork Pie); bacon pieces in an egg-and-cream quiche stay `pie-custard`.
- Evaporated or condensed milk whisked with sugar and baked until set is `pie-custard` (Gypsy Tart).
- `pie-savoury` is for savoury fillings only: a sweet suet pond pudding had followed the crust-or-lid rule.
- Step 10 says the recipe's whole result is an empty crust for another recipe to fill.
- The probe set gains Strawberries and Cream Pavlova (null) and Sweet and Spicy Beef and Pork Pie (`pie-savoury`).

---

## [9.25.0] — 2026-11-01

Pie plates and pie dishes are their own tin family, a pie or tart crust alone is a bake type, a tray that only carries another tin is not a tin, and a choice of tins is the first (Cayenne pie tins, D57 and D59; bug report 18274a1a). **Deploy note:** needs Cayenne PR #427 first: its migration admits `pie-shell` to `recipes_bake_type_check`. The scoped backfill runs after this deploys, on the owner's OK.

### ✨ Added
- `PAN_FAMILIES` gains `pie` (a pie plate, pie dish, pie pan or pie tin); `BAKE_TYPES` gains `pie-shell` (a pie or tart crust alone, pastry or crumb, baked empty or not baked). The `RecipePan.family` description and the bake-type count (now 14) follow.
- `scripts/backfill_pans.py --ids-file PATH`: restricts a run to the recipe ids listed one per line (blank lines ignored); it combines with `--force`, `--review`, `--record` and `--live` like `--recipe-id`, and the two cannot be given together. The run says how many listed ids were read and how many were not found (Cayenne pie tins D60).

### ⚠️ Changed
- The tin rules REFINE and the pans-only prompt share: a pie plate, pie dish, pie pan or pie tin is `pie`, a tart, flan or quiche tin is `tart`; a pie dish named only by its capacity is `pie`, `round`, with `capacity_ml`; a baking sheet, tray or roasting tin that only holds another tin or dish (a pie plate on a baking sheet, a water bath, a drip tray) is not listed; a choice of tins or a range of sizes ("8-inch square or round", "9- or 10-inch springform") is one tin, the first size and shape named, for every tin rather than dishes only (F-367's first half).
- Bake types: a recipe for a pie or tart crust alone is `pie-shell`, a new last step 10; other pastry or dough alone stays null. A pie whose filling does not bake in its crust (banana cream, chiffon, banoffee) stays null, and step 3 now says that null "stops here". With `pie-shell` inside step 3, as the plan first worded it, the live probe read Banana Cream, Lime Chiffon, Mango and Banoffee Pie as `pie-shell`; as step 10 with the stop, all ten crust and crust-only-pie cases were right in three runs out of three.
- After the owner read the first dry run: `pie-savoury` needs a crust or lid of pastry, suet or mashed potato, and a filling rolled in tortillas, pasta or leaves, or packed into a loaf tin with no crust or lid, is null (Beef Enchiladas and Perfect Nut Roast had been called `pie-savoury`). In step 10, puff pastry baked flat to be stacked with cream and fruit into a torte is not a pie or tart crust, so it is null (Friesentorte). Step 3's crust-only-bake null also says "never pie-shell". The probe set gains Beef and Chicken Enchiladas, Perfect Nut Roast and Friesentorte, all null.
- The bake-type probe set gains the pie crust and Graham Cracker Crust (`pie-shell`); "Good for Almost Everything Pie Dough" and "Hot Water Crust Pastry" move from null to `pie-shell` under the amended rule.

---

## [9.24.0] — 2026-10-30

Lists are hidden from tagging and re-tagging, and a Cayenne restore files a recipe's lists under the account's own Lists root (Cayenne Lists and bulk categories). **Deploy note:** needs Cayenne's `is_lists_root` column (PR A) applied first; the AI-path selects and the restore read it.

### ✨ Added
- `_cayenne_meta.list_paths` (`CayenneRecipe.list_paths: List[List[str]]`, default `[]`): each path starts below the Lists root, e.g. `[["For Sue"], ["Parties", "Birthday"]]`. An older export without the key reads as no lists.
- `ensure_category_paths(..., list_paths=())`: creates the missing list pills under the account's Lists root, found by `is_lists_root` and never by name (the owner may have renamed it "My lists"). A name that exists anywhere in the account is reused, not duplicated (names are unique per user). The restored recipe is linked to each list's deepest placed pill, never to the root itself. An account with no Lists root skips its `list_paths` with a warning.

### ⚠️ Changed
- Lists never reach the tagging prompt or a re-tag; `/jobs/recategorize` refuses a Lists pill with 422 `Lists can't be tagged automatically.` and the AI-path category selects carry `is_lists_root`.
- A restore's category read selects `is_lists_root`. `category_paths` in a new export no longer holds anything under Lists; they come back through `list_paths`.

---

## [9.23.0] — 2026-10-25

A picture an import would store is shown to the model first, and one that is not food is not stored (Cayenne Fix Roadmap F-209). The trigger: a beta tester's "Roast Duck Breasts with Pomegranate-Chile Sauce" (bug report cc9a6210, 2026-10-25), an Epicurious page saved as a PDF and uploaded (`POST /jobs/file`, a one-chunk book job), was stored with the page's stock photo of a family in an SUV: the model named that photo from the page's image markers, and the pixel checks (`photo_check.py`) cannot tell a car from a dish. Merging deploys (container restart); nothing to migrate. Pictures already stored are untouched (F-210 is a later pass, which can reuse the same check).

### ✨ Added
- `core/picture_check.py`: the policy, with the model call injected. `check_picture` downscales the picture to a 512 px JPEG and asks for a typed verdict, `FoodVerdict(kind=...)`, one of `dish`, `ingredients`, `cooking` (kept) or `people`, `vehicle`, `logo`, `advert`, `text`, `drawing`, `blank`, `decorative`, `other` (refused: the recipe goes without a picture and the app shows its placeholder). A check that cannot run (the call fails or times out, the bytes do not decode) keeps the picture, as before, and logs it; it never fails the import. `first_food_picture` tries a page's candidates in order and keeps the first that is food, asking about at most three.
- `gemini.ask_is_food`: one call on `GEMINI_FOOD_CHECK_MODEL` (default `GEMINI_MODEL`, gemini-3.1-flash-lite) at `MEDIA_RESOLUTION_LOW`, bounded by `FOOD_CHECK_TIMEOUT_SECS` (20 s), one retry. Recorded in `ai_usage` under step `Picture food check`, in the import's attribution, like every other call. Measured on synthetic images: 391 prompt tokens and 11 output tokens a check, about $0.0001 at the model's list price.
- `PageMeta.images`: the pictures a page's JSON-LD Recipe declares (a URL, an ImageObject, or a list of either), the candidates after its og:image.

### ⚠️ Changed
- Every import route asks before it stores. A web link tries its og/twitter image, then its JSON-LD images, then the scraper's markdown images (badges dropped by address first), fetching and checking each in turn. A book page (PDF, EPUB) checks the photo the model named; when the chunk holds that recipe alone, the page's other pictures follow it as candidates. A Paprika entry's embedded photo is checked before it is stored. `RecipePipeline` takes the call as `food_check` (none: every picture kept, the CLI's behaviour); each check takes a rate-limiter slot.
- A Cayenne restore's picture is not checked: it is the cook's own library, and may be a picture the cook chose. A photo of a page (`ImageReader`) and pasted text carry no picture, so neither asks.

### Known gaps
- A Paprika entry with no embedded photo keeps its `image_url` address as Paprika recorded it, unfetched and unchecked, as before.
- No golden set of real photographs: the verdicts on the owner's five calibration samples (F-209) are not recorded here, and third-party photographs are not committed. The tests use stubbed verdicts and synthesised images.

---

## [9.22.0] — 2026-10-24

The counts a method writes scale with the recipe (Cayenne scaling text audit 2026-10-24; Cayenne Fix Roadmap F-491, F-492, F-495). The owner's report: "Rich, Fudgy Brownies" at ×1½ still said "all four of the eggs" and "Cut into 16 squares". No prompt changes and no model call: a deterministic pass after REFINE. Merging deploys (container restart); nothing to migrate. Existing recipes take the same pass through `scripts/backfill_count_tokens.py`, which the owner runs (dry run 2026-10-24 over 2,615 rows: 241 would change).

### ✨ Added
- `core/count_tokens.py`: a count of an ingredient before its mention becomes an amount token, `all {{ing_04|four|4}} of the {{ing_04|eggs|none}}`, when the ingredient is counted by the piece and the count is its whole amount or a share of it ("2 of the eggs"); never a range ("one or two") or a rate ("at a time", "each"). A count of what the recipe makes becomes a yield token, `Cut into {{yield:16|16}} squares`, only after a verb that cuts, divides or makes, before a word for the pieces, and only when the number is the recipe's own yield. ASSEMBLE runs it against the yield it just settled; the regeneration worker against the row's own servings, which it now reads with the tins.
- The `yield:` token in the grammar (`is_yield_id`, `yield_token`); `strip_fat_tokens` gives its words back like any other.
- `scripts/backfill_count_tokens.py`: the same pass over stored rows, dry run by default, `--rows-json` for rows exported read-only, `--live --record` and `--restore` as the other backfills.

### ⚠️ Changed
- `check_mentions` demotes `all` or `rest` on words that name no one ingredient ("Measure all the ingredients", "the mixture", "the dough" for the flour) to `none`, unless the ingredient's own name holds the word: the chip inserted an amount the source never wrote.

---

## [9.21.1] — 2026-10-24

The bake type rules no longer give a pie whose filling never bakes a filling's bake type, and a savoury tart set with eggs and cream is `pie-custard` (Cayenne Fix Roadmap F-487: a custard's set cue under a crumb crust, a pot pie's under an open tart). Merging deploys (container restart). Stored bake types change only when the owner runs the backfill below.

### ⚠️ Changed
- `_TINS_BAKE` (REFINE and the pans prompt): a pie or tart is one only when its filling bakes in it; a filling cooked on the hob or set in the fridge, with only the crust (blind or crumb) baked or only a meringue browned, is null (banana cream, chiffon and banoffee pie, a curd in a baked case); "lemon meringue" leaves the `pie-custard` examples. A no-bake cheesecake is null. "Any savoury tart filled with eggs and cream" is `pie-custard`; `pie-savoury` keeps the savoury tarts and galettes that are not. Proved by `scripts/probe_bake_types.py --runs 2` with 15 new cases (71): 68/71 and 67/71; every new case as expected in both runs but Gypsy Tart (`pie-nut` once). The misses are Moussaka (not read), Turkey Enchiladas (`pie-savoury`; already unstable under the old rules, which gave none then `pie-savoury` on a re-probe) and Black Bun (the recorded F-302 miss). Under the old rules Banana Cream Pie, Mango Pie and Leek and Caerphilly Tart missed in both runs.

### ✨ Added
- `scripts/backfill_pans.py --bake-type TYPE` (repeatable): only recipes stored with that bake type. The summary counts each change of bake type. The F-487 dry run, which writes nothing:
  `python scripts/backfill_pans.py --all-users --force --bake-type pie-custard --bake-type pie-savoury --bake-type pie-nut --bake-type pie-fruit --bake-type cheesecake --review bake-types-review.csv`

---

## [9.21.0] — 2026-10-24

A site that refuses automated readers is a typed reason on the job's row, so Cayenne names the site and offers a screenshot or the recipe's text instead of "The import failed" (Cayenne bug report 37a013af, Allrecipes answering HTTP 403; the owner's ruling of 2026-10-24: no evasion of bot protection; Cayenne Fix Roadmap F-480). Merging deploys (container restart). **Deploy Cayenne's migration `20261024130000_ingestion_job_error_reason.sql` first**: until it lands `ingestion_jobs` has no `error_reason`, PostgREST refuses the finalize that names it, and a refused site's job row would hang at running.

### ✨ Added
- `ingestion_jobs.error_reason` on a failed job: `{"code": "site_blocked", "host": "allrecipes.com"}` when the reader raised `SiteRefusedError` (`_job_error_reason`). Every other failure writes none, and `error_message` stays the job's sentence for older clients.
- `SiteRefusedError.host`: the refusing site, lower-cased without www. (the redirect's final host for the direct fetch).

### ⚠️ Changed
- A bot-protection challenge page that Jina renders in place of the article is a `SiteRefusedError` too, with the same "Open it in your browser, copy the recipe and paste its text in place of the link." as the direct fetch's refusal (was a plain `UrlFetchError` with no advice).

---

## [9.20.0] — 2026-10-22

Every recipe an import writes records the job that wrote it, so Cayenne's Recent imports can open exactly what a job made: the one recipe, or the library filtered to that job (the owner's request of 2026-10-22; Cayenne Fix Roadmap F-473). Merging deploys (container restart). **Deploy Cayenne's migration `20261022120000_recipe_ingestion_job.sql` first**: until it lands the `recipes` table has no `ingestion_job_id`, and PostgREST refuses every recipe insert that names it, so every import would fail.

### ✨ Added
- `write_recipe_to_supabase` takes `ingestion_job_id` and writes it to `recipes.ingestion_job_id`; `JobSink.on_result` passes its job's id for every recipe a job writes. A recipe written outside a job (the CLI) stores null. The column is not exported: `_cayenne_meta` and the zip leave it out, so a restored recipe belongs to the job that restored it.

---

## [9.19.0] — 2026-10-21

A share holds up to 2,000 recipes, so a whole library goes in one share (the owner's ruling of 2026-10-21; Cayenne Fix Roadmap F-461), and the `share_accept` copy job is made to last a job of that size. Merging deploys (container restart). No schema change here: **deploy Cayenne's migration `20261021090000_share_limit_2000.sql` first**, since until it lands the database still refuses a share over 200 (a 422 "That share could not be made…").

### ⚠️ Changed
- `POST /shares` refuses more than 2,000 distinct recipes (was 200) with "A share holds at most 2,000 recipes."; `MAX_RECIPES` stays the one constant, and the parse-time bound on `recipe_ids` and `skip_item_ids` (F-175) follows it at twice that, 4,000 ids, about 160 KB of JSON.
- The copy job counts a share's items with exact counts instead of listing them. PostgREST answers at most 1,000 rows, so a share over 1,000 items held only the first 1,000 and its progress reached 99% half way.
- Every item writes `recipe_count` (accepted so far, as `accepted_count` counts) beside `progress_pct`, and that write is the job's heartbeat.

### ✨ Added
- The job honours `POST /jobs/{id}/cancel` between items: the progress write lands only on a `running` row, so a cancelled row stops the job after the item in hand. The copies made stay, every item not yet copied becomes `skipped`, the share ends `accepted` with the count it reached, and the row keeps `cancelled` with stage `DONE` and that count. A job cancelled before any worker held it is wound down the same way rather than leaving its share `accepting` for good; a picture left by a crashed attempt on a stranded item is removed.

### 🔧 Fixed
- `installer.iss` carries the version again: 9.18.0 left it at 9.17.1, which the installer build's version check refuses.

---

## [9.18.0] — 2026-10-19

A real cancel for imports, bounded Gemini retries, and photos sent at a sane size (Cayenne Fix Roadmap F-426, the first beta bug report: "When I press cancel the process does not stop"). On 2026-10-18 a tester's 4.1 MB, 3000x4000 phone photo was rendered at 2x (6000x8000) and sent as a lossless PNG; Gemini answered 504 DEADLINE_EXCEEDED four times, three cancels answered 200 and did nothing, and the API was OOM-killed (1.48 GB RSS) on the fifth attempt. Merging deploys (container restart). No schema change. Pairs with the Cayenne PR that shows "Cancelling…"; deploy this first.

### ✨ Added
- `recipeparser/core/job_signal.py`: one job's cancel flag and activity clock, carried in a ContextVar to the reader, the chunk workers and the Gemini retry ladder. Outside a job every call is a no-op.
- The job stops at a checkpoint between stages, between chunks, before every Gemini attempt and inside every back-off wait; recipes already written stay, and a cancelled job is not reported as skipped chunks. Tagging the recipes already written is shielded from the cancel (design D1).

### ⚠️ Changed
- `POST /jobs/{id}/cancel` writes `status = 'cancelled'` to the row at once for ingest jobs as well as recategorise, then signals the job. It answers 404 for no such job of the caller's and 409 for a finished one, never a 200 that does nothing; a 200 now says `"status": "cancelled"`. A cancel during a photo's OCR (the job's read, before the controller leaves IDLE) now lands.
- A stage write no longer flips a cancelled row back to `running`, and the final write never overwrites a row already ended as an error.
- A photo is sent upright (EXIF orientation applied), as a JPEG at quality 85 with its long edge at most 2000 px. The tester's photo goes from a 6000x8000 PNG to a 1500x2000 JPEG of 549 KB. PDF pages keep the 2x render, capped at the same 2000 px. Each vision call logs the size it sends.
- The vision call has its own 90 s timeout, and a transient server error is retried only within a 180 s budget per call (rate limits keep their full ladder). A photo or scan that keeps timing out ends with "The AI service took too long to read this photo. Try again in a few minutes." (or "…this document…").
- The liveness tick ends a job this process runs but has heard nothing from for 10 minutes with "The import stopped responding…", and cancels it. "The import stopped when the server restarted…" is kept for a row no live process owns. A row cancelled on another instance stops the job here at the next tick.

---

## [9.17.1] — 2026-10-17

Container and volume yields keep their own count and unit (Cayenne spec `docs/superpowers/specs/2026-10-16-scale-sheet-redesign-design.md` in IanDBallard/Cayenne, the owner's ruling D52). The 9.17.0 backfill's dry run over the live library (1,700 rows: 1,364 set, 336 by the model, 142 flagged for review) gave condiments, spice blends and preserves large model estimates: Garam Masala "1 cup" → 40, Tomato Ketchup "2 cups" → 32, marmalade "3–4 jars" → 40. Merging deploys (container restart). No schema change.

### ⚠️ Changed
- A yield whose unit is a container or a volume (jar, bottle, pot, tub, cup, pint, quart, gallon, litre/liter, l, ml, millilitre/milliliter, fl oz, fluid ounce, singular or plural) is `counted` and never sent to the tin table or the model. `base_servings` is the yield's count: a range's low end ("3–4 jars" is 3), the leading count rather than the size inside ("3 × 1½ lb jars" is 3, "2 × 500 ml jars" is 2), "a jar" is 1, and a volume with only a number keeps it ("750 ml" is 750). A fractional ml or litre count rounds half to even, as `parse_servings` and both twins round: "1.5 litres" is 2 and "2.5 litres" is 2. `servings_source` stays `counted`; the noun in `servings_note` tells a container from an item count, and `Classified.noun` carries it.
- A stated serving still wins ("Serves 4 (makes 2 cups)" is stated 4; "1 jar, about 12 servings" is stated 12), and an item count beats a container count ("2 cups (about 24 truffles)" is counted 24, "4 cups, makes 16 muffins" is 16); the container rule applies only when no serving word or item count is present. Words with no container (loaf, batch, cake, tart, pan, tin) keep the tin or estimate path, and a bake noun beside a volume keeps it too ("1 x 2 litre dish").
- Basins, moulds (molds), pudding basins and dishes are bake vessels: "1 x 1.2 litre pudding basin" and "a 2 litre dish" stay on the tin or estimate path. A stored approximate bare number ("1 jar, about 12") is treated as a lost serving number, so it falls to the bake path. Accepted edge: "makes 4 cups soup" steps in cups.
- Cup, cups, quart(s), litre(s), liter(s), jar(s) and pint(s) are no longer bake nouns. The shared fixture `tests/fixtures/servings_source_cases.json` gains the container rows, and "Makes 4 cups", "3 jars" and "4 cups" move from `bake` to `counted`: Cayenne's TypeScript twin must take the same rule and the fixture copy together.

### 🔧 Operational
- Re-run the backfill's dry run before `--live`. 9.17.0's dry run wrote nothing, so every row is still unsourced and is classified afresh by this version (a re-run skips only rows that already have a source); the container rows now classify `counted` without asking the model, so fewer rows reach Gemini and the `check` list changes.

---

## [9.17.0] — 2026-10-16

Servings at import, with their provenance (Cayenne spec `docs/superpowers/specs/2026-10-16-scale-sheet-redesign-design.md` in IanDBallard/Cayenne, D44, D47, D50 and *Estimating servings*). Every recipe now leaves ingest with a `base_servings` and a `servings_source` saying how it was reached: `stated` (the recipe says so), `counted` (it counts items), `tin` (worked out from the tins it names) or `estimated` (the model's guess, the last resort). Merging deploys (container restart). Deploy order: the Cayenne migration, then this version, then the backfill.

### ⚠️ Requires — apply the Cayenne migration **before** deploying this version
- `servings_source` on `recipes` (Cayenne scale-sheet plan, PR A). Every INSERT now writes the column, so against a schema without it PostgREST rejects the row and every ingest fails.

### ✨ Added
- `core/servings.py`: the deterministic yield rule. It classifies the yield text as stated, counted, the bake itself or none, and composes that with the tin table and the model's estimate. It shares `tests/fixtures/servings_source_cases.json` with the Cayenne TypeScript twin.
- `core/tin_servings.py`: the tin table (`HINT_TINS`, equal to `tests/fixtures/hint_tins.json`, which Cayenne's drift test reads) and `estimate_from_tins`.
- `servings_source` on `CayenneRecipe` and in the Supabase row; `ServingsSource` in the models.
- `gemini.estimate_servings`, and `scripts/backfill_servings.py`, which gives every existing recipe its `servings_source` and corrects a `base_servings` that was a guess. The deterministic rule runs first; the model is asked only when the recipe's words and its tins give nothing.

### ⚠️ Changed
- REFINE's `base_servings` is now the model's estimate of the people one batch serves (never the number of cakes, loaves or tins), used only when the yield gives nothing.
- A Cayenne restore keeps an exported `servings_source`; for an archive that predates it, it derives one without the model, so it still makes no AI call.
- Singular item nouns are recognised at a count of one (cookie, brownie, blondie), after the bake nouns, so "1 swiss roll" and "1 bar cake" are the bake.
- The yield rule takes the number next to a serving word ("Makes 1 loaf (serves 10)" is 10) and the number on an item noun anywhere ("2 loaves (24 slices)" is 24; a dozen is 12); a stored "12 one 9-inch pan" stays 12 servings; a method count needs a portion noun ("cut the butter into 8 pieces" is no count).
- Ingest leaves `base_servings` null when nothing places it, rather than falling back to the yield's first number ("1 cake" was 1 serving).
- The tin table skips a tin counted below one or with a non-finite or non-positive size; only round and square tins stack as layers (two 13x9 traybakes are 28).
- The Paprika contract archive fixture carries `servings_source` (regenerated).

### 🔧 Operational
- Run the backfill in this order. Nothing is written until the third step.
  1. Dry run: `python scripts/backfill_servings.py --all-users --review ../backfill-records/servings-review-<date>.csv`
  2. The dry run still calls Gemini for rows the rule cannot place, so it needs `GOOGLE_API_KEY` (with `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`). Rows that are `stale` (`derived_rev < body_rev`) are skipped, not written, and appear in the review CSV with status `stale` and no moved_pct, for the regen worker to re-derive; once it has, re-run the backfill (it skips sourced rows). Read the CSV and review the `check` rows (those that move more than 25%, and those that read as stated but now fall to the tins or the model, even at the same base).
  3. For real: `python scripts/backfill_servings.py --all-users --live --record ../backfill-records/servings-before-<date>.csv`. Rows the rule cannot place are asked of the model again in the live run, so a model value may differ from the one in the dry run's CSV.
- Without `--force`, a re-run skips rows that already have a source; a `stated` row is never touched, `--force` or not. To undo a run: `python scripts/backfill_servings.py --all-users --restore ../backfill-records/servings-before-<date>.csv --live`.

---

## [9.16.0] — 2026-10-16

Lossless Cayenne restore (Cayenne spec `docs/superpowers/specs/2026-10-16-paprika-export-design.md` in IanDBallard/Cayenne, plan B). A `.paprikarecipes` file exported by Cayenne now restores into a fresh account exactly as it was written, with no AI call and no allowance spent. Merging deploys (container restart); deploy before the owner's restore check (export, then restore into a fresh account, with no AI usage recorded). It can merge before or after the Cayenne client PR: older clients never send version 2.

### ✨ Added
- `_cayenne_meta` version 2 restore fields on `CayenneRecipe`: `is_favourite`, `category_paths`, `source_uom_system`, `image_source`, `stale`; `RecipePan.removed`. Version 1 entries still read.
- Category creation: a restore creates the category paths the new account lacks, level by level, reusing a name that exists anywhere (`restore_paths.py`). A category-creation failure logs and continues; the recipes still import, linked by leaf name.
- Picture copy: a bucket picture is downloaded from the old address and stored in the new account (`picture_copy.py`).

### 🐛 Fixed
- The cook's title is kept as written, not title-cased.
- For version 2 entries, the nine time spans and the base servings are restored as exported, not re-derived. A pre-v2 archive still re-derives them from the recipe text.
- The measuring system (`source_uom_system`) and `image_source` are written to their columns.
- Removed tins are no longer revived: `removed` is kept out of both Gemini schemas (`schema_without_client_fields`; see the Cayenne spec above).
- Stale rows restore stale (`body_rev` 1, `derived_rev` 0).

### ⚠️ Changed
- A corrupt `_cayenne_meta` entry is skipped, not re-extracted: it is one skipped line, never sent to the AI pipeline (see the Cayenne spec above). Embeddings are kept only when exactly 1536 finite numbers.
- A failed picture copy (log warning, old address dropped) and a category path too deep (reported as a refused link) are not skipped lines, so the client does not read them as "a section that produced no recipe". A failed copy also clears `image_source`, so a row is never left with no picture but a `generated` source.
- `category_paths` and `stale` read `null` as `[]` and `false`, so a v2 entry carrying null is restored rather than skipped.
- A restore cleans category path names in one shared helper (strip, drop empty) for both the creation and the link lookup, so a padded name still links.
- The bucket-picture source (a Supabase client) is built only for a job that has a Cayenne restore chunk; URL and EPUB jobs never build it.

---

## [9.15.0] — 2026-10-16

Households (Cayenne spec `2026-10-01-household-shopping-design.md`, Part 3; plan `2026-10-14-household-stage-3b-recipeparser.md`). Six endpoints let a household of Cayenne accounts share one shopping list. Each is one JWT-verified call to one Cayenne database function, which is the transaction.

### ⚠️ Requires — apply the Cayenne migration **before** deploying this version
- `20261016090000_household_membership.sql` (Cayenne Stage 3a, [Cayenne#303](https://github.com/IanDBallard/Cayenne/pull/303)): `household_invites`, `household_links` and the membership functions. It is already live in production (2026-10-15). Order: Cayenne 3a live, then this deploy, then Cayenne 3c (the client).

### ✨ Added
- `recipeparser/adapters/household_api.py`, registered from `api.py` with one `include_router`. It shares the share endpoints' recipient-check limiter (20 lookups an hour) and their idempotency cache. The endpoints:
  - `POST /household/invites`
  - `POST /household/invites/{id}/accept`, `/decline` and `/cancel`
  - `POST /household/leave`
  - `POST /household/members/{user_id}/remove`
  - `POST /household/copy`
- Each Postgres refusal maps to its own status and sentence (409 already a member or already invited; 422 household full; 409 leaving a household of one). Any other database error is a 503, never a misleading 404.
- The share worker's sweep also expires and purges household invites, on the share timers (every 15 minutes, and daily).

---

## [9.14.0] — 2026-10-15

AI caps for the beta (Cayenne spec `2026-10-15-ai-caps-and-invite-gate-design.md`, D2–D10). Every Gemini call is recorded in `ai_usage` against its user and action. The kill switch (`ai_settings.paused`) refuses AI work for everyone but exempt accounts. An import stops at the account's `recipe_cap` and finishes `done` with a note (a Cayenne restore never counts against it). Search embeds are limited to 60 a minute per user.

### ⚠️ Requires — apply the Cayenne migration **before** deploying this version
- `*_ai_allowance.sql` (AI caps plan A): `ai_allowance`, `ai_usage`, `ai_settings`, `consume_recipe_allowance`. Without it every AI request is refused as paused, because the allowance row is missing and the gate fails closed.

### ✨ Added
- `recipeparser/usage.py`: per-request attribution; picture generation now records its tokens too.
- `recipeparser/adapters/ai_gate.py`: 503 when paused, 429 at the cap and over the search rate. Never 403.
- `JobSink`: one allowance spent per AI-made recipe. Cayenne restores spend none.
- The regeneration and re-categorise workers are attributed, and wait out a pause for non-exempt owners.
- A recipe refused at the cap is neither written nor tagged, so no AI is spent on it after the cap.
- A `.paprikarecipes` upload is gated after it is read, and only when some recipe in it needs AI, so a Cayenne restore runs even at the cap, and while paused when it carries its stored embeddings (owner ruling; a restore without them calls EMBED, which the pause covers and the cap does not). Every other upload and `POST /jobs` are still refused at the endpoint; a refused Paprika export finishes `error` with the same sentence.
- While paused, a regeneration row whose owner isn't exempt is left to its claim lease rather than released, so exempt owners' rows keep moving.

## [9.13.2] — 2026-10-15

### 🐛 Fixed
- A baking dish now gets a tin family. The tin rules named tins and pans but never dishes, so 13 dimensioned dishes in the live library ("an ovenproof dish, about 18 x 23cm", "9-by-13-inch baking dish") came back with no family and no recipe baked in one could be fitted in Cayenne. A baking, ovenproof, gratin, casserole or pie dish now takes the family of its shape (rectangular traybake, square square, round round-cake, a pie dish tart), a rectangle is traybake and never square (F-298's 9 x 13 wobble), and a choice of sizes ("8x12 or 9x13-inch dish") takes the first. A dish sized only by capacity ("1.2 litre pie dish") still has no family: fitting by volume is a design of its own. Shared by REFINE and the pans backfill. After deploy, rerun the affected recipes with `backfill_pans.py --recipe-id … --force`.

## [9.13.1] — 2026-10-14

Bake types defined by how the item is made (Cayenne docs/superpowers/specs/2026-10-14-pan-families-savoury-pies-design.md, D29). No schema change; no Cayenne change needed.

### 🐛 Fixed
- The bake type rule gives each of the 13 types a definition by method (whisked foam, creamed or melted batter, yeast or chemical leavening, egg-set, crust or lid) instead of a few examples, and the model takes the first that fits, in a fixed order. `pie-savoury` now needs pastry, a suet crust or a mashed-potato lid: casseroles, gratins, lasagne and moussaka get no bake type, and neither does pastry on its own. A creamed cake is `butter-cake` even when it is called a sponge; yeast cakes are `bread-enriched`; fruit crumbles and cobblers are `pie-fruit`; cookies, granola and meringues get none. Shared by REFINE and the pans backfill.

### ✨ Added
- `scripts/probe_bake_types.py` and `tests/goldens/bake_types/cases.csv`: 56 of the owner's recipes at the boundaries, with the expected type. Read-only; reports matches and run-to-run agreement. On the first 50 cases, 9.13.0's rule matched 34 (46 stable over two runs). This rule matches 55 of all 56 in both runs, stable 56/56; the miss is Black Bun (a sweet filling in a hot-water crust, read as savoury). Over the whole library, two dry runs disagreed on 20 of 1,686 recipes.

## [9.13.0] — 2026-10-14

Stovetop vessels and savoury pies (Cayenne docs/superpowers/specs/2026-10-14-pan-families-savoury-pies-design.md, D25–D28). Needs Cayenne migration 20261014150000_pie_savoury: the database refuses `pie-savoury` until it is applied. Order: Cayenne live, then this deploy, then the pans backfill.

### ✨ Added
- Tin family `stovetop`: frying pans, skillets, sauté pans, woks, paella, omelette and pancake pans, griddles, saucepans, pots and lidded casserole pots, wherever the recipe uses them. A baking dish, even one called a casserole dish, is not stovetop. Cayenne recognises these vessels and never fits them.
- Bake type `pie-savoury` (13 values): savoury fillings under pastry or a topping, including shepherd's, cottage and fish pie. A quiche stays `pie-custard`.

## [9.12.1] — 2026-10-14

### 🐛 Fixed
- A tin the cook removed in Cayenne (a tombstone, `removed: true`) stays removed on regen: the cook's list is written back with it, and its `{{pan_NN|...}}` token is unwrapped to plain words. Pairs with Cayenne's F-291 PR.

## [9.12.0] — 2026-10-14

A recipe's tins, bake type and baking step, and the internal temperature it states, for Cayenne's pan-aware scaling (Cayenne docs/superpowers/specs/2026-10-13-pan-aware-scaling-design.md: parser contract, D9, D10, D21, D22, D24). Needs Cayenne migration 20261014090000_pan_aware_scaling (merged with Cayenne #287). Order: Cayenne #287 live, then this deploy, then the backfill.

### ✨ Added
- REFINE writes `pans` (each tin: id pan_NN, raw words, count, shape, family, dims_mm, capacity_ml, catalog_hint), `bake_type` (12 values) and `bake_step` (0-based) on a new ingest and on regen, and wraps the tin's words in the directions in `{{pan_NN|words}}`.
- A `temp:` value may end `,core`: the food's internal temperature, the source's own doneness figure (`{{temp:93C,core|93°C}}`). Kept only on a °C/°F reading between 30 and 110 °C; a `,core` the model puts on an oven, fan or Gas Mark reading is removed and the token kept.
- `recipeparser/core/pans.py`: the checks; a model slip costs the field, never the recipe. An unknown bake type drops its step too.
- `scripts/backfill_pans.py`: gives existing recipes the same fields, pans-only. Run order: dry run with `--review pans-review.csv`, read the CSV (one line per tagged step with its new text, and one line per skipped recipe with its status), then `--live --record pans-before.csv`. `--restore pans-before.csv` puts the four columns back.

### ⚠️ Operational
- Regen reads the row's current `pans` first: when the cook has edited a tin (`edited: true`), their tins are written back unchanged, and a REFINE tin token is kept only if its id and words still name the cook's tin. Not guarded: a tin edit not yet synced when regen reads it can be overwritten.
- Known limitation: removing a tin in Cayenne does not mark the remaining tins edited, so the next regen restores REFINE's tins. Needs a Cayenne-side follow-up.
- The backfill never touches a recipe with a cook-edited tin, even with `--force`; `--force` unwraps the old tin tokens before placing new ones.
- `scripts/backfill_direction_amounts.py` treats a recipe with a `pan_` token as already tagged, like one with a `temp:` token.
- The Cayenne zip writer and the restore path carry `pans`, `bake_type` and `bake_step` (the writer used to fail on a recipe with a tin).
- The backfill gives a recipe where it finds nothing the status `none-found`: not written, no record line. There is no "looked, found nothing" marker, so a rerun asks again; `--limit` is for trial runs.
- `--restore` re-reads each row and skips one with an edited tin (`edited: true`), with a note.
- Run order: `backfill_direction_amounts` before `backfill_pans`, because a legacy recipe whose only tokens are tin tokens counts as already tagged there.

### 🧪 Tests
- Unit tests for the grammar, the checks, REFINE, regen, the Gemini call and the backfill; the REFINE prompt and schema snapshots are updated.

## [9.11.0] — 2026-10-13

Oven temperatures are marked, so Cayenne can show them in the cook's unit (Cayenne oven temperatures design, D1-D15). Needs no migration. Order: the Cayenne client first, then this deploy, then the backfill.

### ✨ Added
- A `temp:` token in `tokenized_directions`: `{{temp:VALUE|words}}`, where VALUE is `[<n>C|<n>F|gas<mark>][,oven][,fan=<n>C|F]` (for example `180C,oven,fan=160C`, `gas4,oven`, `63C`). It has no `use` field and names no ingredient; `words` are the recipe's own words, unchanged.
- REFINE's TEMPERATURES rule: the model wraps a temperature in a `temp:` token (a figure with its unit, a Gas Mark, a described oven such as "moderate oven"). `_check_temperatures` (D15) then unwraps, with a warning, any token whose value does not parse, whose words the directions do not write, or whose figured words carry neither the value's main nor fan number: a model slip costs the conversion, never the recipe.
- `recipeparser/core/temperatures.py`: the deterministic wrap for the clear forms, including a conventional/fan pair in either order ("180°C (fan 160°C)", "160°C fan-forced (180°C conventional)").
- `scripts/backfill_temperatures.py`: wraps the temperatures of existing recipes (rule first, Gemini only for bare figures and described ovens). Run order: dry run with `--review temperatures-review.csv`, read the CSV, then `--live --record temperatures-before.csv`.

### ⚠️ Operational
- `scripts/backfill_direction_amounts.py` now treats any recipe whose directions carry a `temp:` token as already tagged, with or without `--force`; before this release `--force` re-tagged a recipe from its plain text and would have stripped the temperature tokens.

### 🧪 Tests
- `test_temperatures.py`, `test_refine_temperatures.py` and `test_backfill_direction_amounts.py` cover the above.

## [9.10.0] — 2026-10-12

Ingredient section headings ("For the sauce:") are marked, not dropped (Cayenne ingredient headings, D1-D3). Needs no migration.

### ✨ Added
- REFINE gives every ingredient line exactly one entry and marks each with `kind`: `"heading"` for a line that names a part of the recipe and lists nothing to buy, `"ingredient"` otherwise. A heading has its words as `name`, the line as `fallback_string`, and no amount, unit or state.
- The mentions prompt marks heading lines `(heading)` and forbids naming one as a mention.
- A Cayenne-flavoured Paprika archive exported before 9.10.0 has no `kind`; it no longer restores instantly and goes through REFINE instead (new ids).

## [9.9.1] — 2026-10-11

*Apply to existing recipes* tags in the import's batches (Cayenne Fix Roadmap F-256). Needs no migration; the container restart deploys it.

### 🐛 Fixed — a recategorise asked ten recipes a call
- `RecatWorker` batched by 10 where the import's TAG stage asks five, after ten a call let a batch of vegetarian dishes carry two stock-based soups into `Vegetarian` (9.8.0's measurement). Its default is now `TAG_BATCH_SIZE`, and `scripts/retag_axis.py` reads the same constant instead of its own `5`, so one number governs every tagging call. A recategorise makes about twice the calls it did.
- A recategorise job left running across this deploy resumes at five and estimates its failed-batch tally from the new size (the latent case Cayenne F-130 records).

### 🧪 Tests
- `test_recat_worker.py` and `test_retag_axis.py` hold both to `TAG_BATCH_SIZE`.

## [9.9.0] — 2026-10-08

A retried import or share answers the first one (Cayenne Fix Roadmap F-200). Needs no migration; the container restart deploys it. Ship before the Cayenne half: the browser preflights the new header, and only this release allows it.

### 🐛 Fixed — a retry after a timeout made a second job or share
- `POST /jobs`, `POST /jobs/file` and `POST /shares` take an optional `Idempotency-Key` header (8 to 128 letters, digits or hyphens; otherwise 422). The first request with a key runs; a repeat from the same user within 24 hours gets the same answer and makes nothing; a repeat while the first is still running gets 409 "That request is still being handled. Wait a moment and look again." A request that fails frees its key, so a corrected retry runs.
- Keys live in process memory (`adapters/idempotency.py`), like the recipient-check limit: a restart forgets them.
- A replayed file job answers before the upload is copied anywhere, and a replayed share spends none of the sender's 20 recipient checks.
- CORS allows `Idempotency-Key`.

### 🧪 Tests
- `tests/unit/test_idempotency.py`: replay, per-user scope, 409 while pending, release on failure, expiry, the abandoned-claim timeout, the entry cap, malformed keys.
- `tests/unit/test_idempotent_submits.py`: each endpoint replays and makes one; no key behaves as before; a 400, 413 or 404 frees the key; the concurrent 409; no temp file on a replay; one recipient check per share; the preflight.

## [9.8.0] — 2026-10-05

The import tags one axis per call (Cayenne Fix Roadmap F-246, design `docs/superpowers/specs/2026-10-05-per-axis-tagging-at-import-design.md` in Cayenne). Needs no migration; the container restart deploys it. Recipes imported after the 2026-10-03 clean-up carry the old prompt's tags until the owner re-tags them with `scripts/retag_axis.py --since`.

### 🐛 Fixed — the import tags the way the retag does
- REFINE offered every axis in one request, and on the pinned `gemini-3.1-flash-lite` it filled an axis that should stay empty with the nearest ingredient: potato gnocchi and a Victoria sponge came back `Egg` in every run. `scripts/retag_axis.py`, asking one axis per call, scored 105/105 on the same sample. REFINE no longer tags: its prompt loses the categorisation section and its schema the `grid_categories` field, and a reply that carries tags anyway is cleared.
- A new **TAG** stage (`core/stages/tag.py`) tags finished recipes five at a time, one `categorize_batch` call per axis, with the retag's prompt word for word at temperature 0.0, reading the title and the verbatim ingredient lines and steps. Recipes are queued as they are written and tagged every five, with the rest when the run ends, cancelled or not. A batch is tagged in source order, whatever order its chunks finished in, so the same import asks the same prompt. A Cayenne restore is never queued; a recipe whose write failed is not tagged.
- An axis whose call fails twice leaves only that axis empty for that batch; the job counts each recipe it left untagged with its refused links (`JobSink.on_tag_failed`). Tags are written to rows already in the table by the new `write_recipe_categories`, best-effort like the links written with a recipe.
- The desktop CLI's Paprika export carries TAG's tags: the stage writes them onto the recipes before the run returns.
- The regen worker no longer loads the taxonomy to hand REFINE axes whose answer it then discarded.

### 📏 Measured — why five recipes a call, not ten
- `scripts/measure_per_axis_tagging.py` (new) runs a fourteen-recipe sample rebuilt from F-205's record (the 2026-10-03 harness is lost, so this is not comparable with its 105/105). Three runs each: one recipe per call 99/99; ten per call 95/99, French onion soup and a chicken-stock risotto tagged `Vegetarian` in two runs of three when batched beside five vegetarian dishes; five per call 99/99. At five the two soups also had different neighbours, so the neighbours may account for part of the difference. The spec's ten (D1) becomes five, and `scripts/retag_axis.py` batches by five to match. The egg cases passed in every shape and every run.

### ✨ Added
- `scripts/retag_axis.py --since <ISO timestamp>` plans only recipes created after it (design D3). It needs a zone and narrows only a `--plan`.
- `--record-gemini-missing` for the goldens: replay every recorded reply and call the real API only for one that has none, recording it, so adding a call does not re-pay for the rest.

### 🧪 Tests
- `tests/unit/stages/test_tag.py`: one axis per call, the verbatim rows, answers replacing what a recipe carried, a second try rescuing an axis, a twice-failed axis costing only itself.
- `tests/unit/test_pipeline.py`: five at a time with the rest at the end, source order whatever order chunks finish in, `on_result` before tags, no tags for a failed write or a restore, a cancelled run still tagging what it wrote, no calls without axes.
- `tests/unit/test_job_sink.py`, `tests/unit/writers/test_writers.py`, `tests/unit/scripts/test_retag_axis.py`: the tag links and their refusals, `write_recipe_categories`, `--since`.
- The tagging golden set runs through the TAG stage, each recipe alone as a single-recipe import tags it, and its two strict xfails are gone: recorded on 2026-10-05, gnocchi and the Victoria sponge are no longer tagged `Egg`. The e2e goldens carry the TAG stage's recorded replies, and their expected output gains what one-axis tagging adds: `British` on `legacy-photo`'s boiled custard and `Breakfast` on `dual-units`' buttermilk scones; nothing is lost, and `phases-bakers` is unchanged. The five REFINE recordings only the old tagging set replayed are deleted. REFINE's recordings are kept: their key is the raw recipe, which did not change, and any tags in them are cleared.
- Prompt and stage snapshots lose the refine prompt's categorisation section, the schema field and the stage goldens' categories.

## [9.7.3] — 2026-10-04

A refused document says what to do instead (Cayenne Fix Roadmap F-253). Needs no migration; the container restart deploys it.

### 🐛 Fixed — the document refusal is no longer a dead end
- A `.docx` dropped on Add Recipe was refused with "Cayenne can't read .docx files yet." and nothing more. A word-processor or plain-text document (`.docx`, `.doc`, `.odt`, `.rtf`, `.pages`, `.txt`, or one of their content types when the file has no extension) now adds the two ways in that work today: "Save it as a PDF, or copy the recipe's text and paste it here."
- Any other unreadable type keeps the plain sentence ("Cayenne can't read .zip files yet.").

### 🧪 Tests
- `tests/unit/test_select_reader.py`: each document extension, a document known by its content type alone, and a non-document type keeping the plain sentence; the `.docx` assertions here and in `tests/test_api.py` take the new sentence.

## [9.7.2] — 2026-10-04

`title_case` handles the edge cases that a dry run of the title-case backfill found in the live library. Of the 597 titles that backfill plans to change, 17 now come out differently from 9.7.1, all on purpose; the other 580 are unchanged. Needs no migration; the container restart deploys it. Re-run the backfill plan after the deploy.

### 🐛 Fixed — `title_case` edge cases
- Accented letters count as letters: "éclairs" becomes "Éclairs", not "éClairs".
- French and Italian elisions keep their shape: "à l'Alsacienne" stays as it is, and at the start of a title "l'oignon" becomes "L'Oignon".
- The word after a dash starts a clause, glued or spaced: "Tandoori Chicken—My Version", "Blondies - The Best".
- A deliberate inner capital in a camel-case name is kept: "BraveTart". Each part needs at least two lowercase letters, so "cHoCoLaTe ChIp" still normalises.
- Hindi, Urdu and German particles stay lowercase mid-title: "Khare Masale ka Gosht", "Kala Chana aur Aloo", "Käsekuchen ohne Boden", and inside a hyphenated compound: "Gajar-ka-Halva", "Aloo-ki-Tikiya".
- "GF" and "DF" are preserved acronyms.
- In a mixed-case title, a capitalised stop word straight after "(" is kept: "(The World’s Best Cake)".

### 🧪 Tests
- `tests/test_utils.py::TestTitleCaseLiveLibraryEdges`: one test per example above, taken from the live library.

## [9.7.1] — 2026-10-04

Every stored recipe has unique, non-empty ingredient ids, so the kitchen never refuses to open one over a model slip (Cayenne Fix Roadmap F-194). Needs no migration; the container restart deploys it.

### 🐛 Fixed — ingredient ids are unique at REFINE
- Ids were unique only because the refine prompt asks for them, and Cayenne refuses a recipe whose ids repeat or are blank, since the id is the kitchen's loop key. `refine()` now checks them, before the Fat Token check, for ingest and regeneration alike.
- A blank id, or a repeat that no Fat Token names, takes the next free `ing_NN` with a warning; nothing that is already unique is renumbered, because the id is a key, not a position.
- A repeat that a token names is ambiguous, so it raises into the chunk's error boundary instead of storing a recipe the kitchen cannot open.

### 🧪 Tests
- `tests/unit/stages/test_refine_ingredient_ids.py`: unique and non-sequential ids pass untouched; a repeat and a blank are renumbered without colliding; a referenced repeat is refused.

## [9.7.0] — 2026-10-03

Every recipe title is stored in title case, so a source that prints its titles in capitals no longer shouts in the library. Needs no migration; the container restart deploys it. The library's existing titles are brought into line by `scripts/backfill_title_case.py`, run once after the deploy.

### ✨ Changed — titles are stored in house title case
- REFINE passes every title through `title_case`, before EMBED so the stored and embedded titles agree; a Cayenne-native Paprika restore, which skips REFINE, is title-cased in the same place it is rebuilt. A title the owner types in the app is never recased. This is a deliberate exception to verbatim ingestion's "stored exactly as its writer wrote it" (Cayenne, title-case titles ruling, 2026-10-03).
- `title_case` now holds for any title, not only ALL-CAPS ones: it capitalises a word's first letter past leading punctuation ("(VEGAN)" → "(Vegan)"), capitalises the word after a colon, and in a title that has lowercase letters keeps a capitals word of up to three letters standing on its own as an acronym ("BLT", "XO"); one inside a run of capitals is a shouted name ("CHOLAR DAL" → "Cholar Dal"). "McDonald's", "MacArthur" and "eBay" keep their shape. An ALL-CAPS title carries no such evidence, so only the acronym allowlist survives there.
- Foreign particles ("con", "e", "von", "de", "à la", "mit"…) stay lowercase mid-title, unless the writer capitalised one in a mixed-case title ("Ma La Xiang Guo"). "LA" leaves the acronym allowlist: "à la" turned into "à LA".
- An inner stop word of a hyphenated compound stays lowercase: "Sweet-and-Sour", not "Sweet-And-Sour". The `slow-and-low` test moves with it.

### 🔧 Added — `scripts/backfill_title_case.py`
- Plans the change from the live rows and writes one SQL transaction that disables `recipes_own_body_rev` around the UPDATE, so retitling does not send the library to the regeneration worker; each UPDATE matches the title it was planned from. It ends in ROLLBACK unless `--commit`, with a verification SELECT.

### 🧪 Tests
- `tests/test_utils.py`: the new rules, each from a title in the live library's dry-run plan. `tests/unit/stages/test_refine_title.py`: REFINE and the restore shim. `tests/unit/scripts/test_backfill_title_case.py`: the plan and the transaction. The stage goldens for `text-pages.pdf` and `gutenberg-multi.epub` move: their ALL-CAPS titles are now title-cased.

## [9.6.3] — 2026-10-03

The shopping classifier keeps functionally distinct products apart. Needs no migration; the container restart deploys it.
### 🐛 Fixed — a near-twin known food no longer swallows a distinct product
- "Reuse a food from KNOWN FOODS when the ingredient is the same thing" could tempt Flash-Lite to collapse high-similarity distinct items: baking powder into a known "baking soda", evaporated milk into "sweetened condensed milk", flaky finishing salt into "salt". The classify prompt now carries the negative constraint by name — never equate functionally distinct products, even when a known food is close.
### 🧪 Tests
- `tests/goldens/test_classify_golden.py::test_functionally_distinct_products_never_collapse`: the three pairs, each with its near-twin on KNOWN FOODS. The classify golden set is re-recorded with the new prompt; the prompt snapshot moves.
After the live re-tag of the library (2026-10-03: 1,583 recipes written, 0 failed). Cayenne Fix Roadmap F-225 and F-220 (F-225 was filed as F-219 until that ID turned out taken). Needs no migration.
### 🐛 Fixed — an amount written without a space is an amount (F-225)
- `parse_use` required a space between the number and the unit, so the model's `{{id|50ml|50ml}}` was corrected to `none` and the chip fell back to the source's words, unscaled. A unit glued to the number is now read; a fraction ("1/2 cup") still is not, since a use is a decimal. Cayenne's `parseUse` reads the same.
### 🐛 Fixed — the direction-amounts backfill writes and reports as it goes (F-220)
- `scripts/backfill_direction_amounts.py` sent every recipe to Gemini, then wrote the database, the record and the log in one pass at the end: the live run sat silent for most of an hour, and a crash late in it would have thrown away every call. Each recipe is now written, its record line first and flushed, the moment its call returns; a progress line prints every 50 recipes (`--progress N`, 0 for none); stdout is line-buffered, so a redirected log shows it.
### 🧪 Tests
- `test_fat_tokens.py`: `50ml` and `0.5cup` parse. `test_backfill_direction_amounts.py`: with one worker, the first recipe is in the database and the record before the second is sent, and progress prints.


## [9.6.2] — 2026-10-03

The third dry run of the direction-amounts backfill (after 9.6.1). Needs no migration.

### 🐛 Fixed — no whole amount right after a quantity the text writes
- `Peel approximately 3 {{ing_04|bananas|all}}` printed the line's total beside the source's own number: "Peel approximately 3 4 bananas". `check_mentions` now makes an `all` or `rest` token `none` when the text writes a quantity just before it ("3 ", "two ", "one of the ", "2 cups of the "), and counts it as the ingredient's first whole mention so a later `all` does not print the total instead. The match is tighter than the one for amounts on names: a number ending an earlier clause ("Preheat the oven to 350. Add the flour", "Bake for 20 minutes, then add the flour") does not count.

### 🧪 Tests
- `tests/unit/test_fat_tokens.py::TestTheThirdSample`: the bananas, a remainder after "one of the", and three earlier-clause numbers that must not count.

## [9.6.1] — 2026-10-03

The second dry run of the direction-amounts backfill (after 9.5.1). Needs no migration.

### 🐛 Fixed — an amount on a quantity and the name together is no longer an amount
- The model wrapped both in one amount token, `Add {{ing_01|1 cup freshly shelled (or frozen) peas|1 cup}}`, which the Cayenne kitchen prints as "Add 1 cup to it". `check_mentions` now requires an amount token's words to be a quantity and nothing more (`is_quantity`: numbers, units, number words and a few qualifiers such as "heaped" and "about", the same list Cayenne's client holds); a token with more becomes `none`, and the words show as written. The prompt gives the example.
- The prompt names a rate ("1 teaspoon at a time", "2 per ball") as `none`.

### 🧪 Tests
- `tests/unit/test_fat_tokens.py::TestTheSecondSample`: the peas, and what is and is not a quantity. Prompt snapshots move.

## [9.6.0] — 2026-10-02

Cayenne Fix Roadmap F-205. Needs no migration.

### 🐛 Fixed — a recipe is tagged by what it is, not by everything in it
- Both tagging prompts asked only for tags that "describe" (refine) or "apply to" (bulk recategorise) a recipe, so the model answered by what appeared anywhere in it. Potato gnocchi was tagged Egg for the two eggs binding its dough, and "Perfect Minestrone" Chicken for its stock (the owner's library, 2026-10-02). The same reading overtags any axis: a technique for every step, a course for every way a dish could be served.
- `gemini.TAGGING_RULES` is now shared by both prompts. A tag must be true of the dish as a whole. The test is whether a cook browsing that tag would expect to find the recipe there. Usually one tag per axis, none rather than a doubtful one, and the most specific. The rules name no axis, because the axes are the cook's own. The test cuts both ways: chicken stock makes a soup neither a chicken dish nor meat-free.
- The model now sees the tree: a nested tag is listed as `"Thai" (under "Asian")`. `CategorySource.load_parents` supplies the shape that `load_axes` flattens. The file-based sources stay flat.
- CATEGORIZE enforces what a prompt can only ask for (`categorize.axis_tags`). It drops a tag picked beside its own descendant, since the library filter already finds Thai under Asian, and keeps at most two tags an axis. Pruning runs before the cap. The bulk recategorise applies the same rules per axis.
- A bulk recategorise no longer offers an axis that has children as its own tag. A whole-axis request expands to the axis row and its subtree, and a link to the axis row means only "somewhere in this axis". Ingest never offered it.
- The refine prompt's categorisation section is numbered 5. It was a second "3".
- The bulk recategorise prompt no longer tells the model "most recipes will match nothing". That is false for a whole axis, and the new rule ("prefer no tag to a doubtful one") replaces it.

### ✨ Added — `scripts/retag_axis.py`
- Re-tags one axis of a library under the new rules and replaces the axis's links, because a bulk recategorise only ever adds. Two steps. `--plan` asks the model (one call per 10 recipes) and writes every drop and add to a CSV, without writing any data. `--apply` writes exactly that CSV and asks no model. A recipe whose batch fails twice keeps every link. Links on other axes are never touched. Adds run before drops, so a run cut short leaves a recipe over-tagged, never untagged. The plan's drop lines are the undo. `recipe_categories` records no provenance, so a tag the cook chose is replaced too, and the plan names it.

### 🧪 Tests
- `tests/unit/test_tagging_scope.py`: both prompts carry the same rules, the rules name no axis, nested tags are shown under their parents, pruning before the cap, the batch filter per axis, and no axis row offered. `test_taxonomy.py`: `parents_from_rows` and `most_specific`, including a looped chain. `test_pipeline.py`: the tree reaches REFINE and CATEGORIZE, and a failed parents load keeps the tags. `test_recat_worker.py`: a whole-axis job end to end. `tests/unit/scripts/test_retag_axis.py`: the plan, the CSV, the apply order.
- `tests/goldens/test_tagging_golden.py`: a golden set for the model's judgement across six axes. Gnocchi and a sponge are not Egg. Minestrone with chicken stock is neither Chicken nor Vegetarian. A seared braise is Braising, not Sautéing. A Thai green chicken curry is Chicken and Thai, not Asian. A bulk recategorise of Protein follows the same rules. Every case also asserts a tag the dish should get. **Not recorded yet:** it skips until someone with a real key runs `pytest tests/goldens/test_tagging_golden.py --record-gemini -n0` (six paid calls). The golden client learnt the categorize stage (`RECIPES:` is its key).
- The existing refine recordings replay unchanged. They are keyed by the recipe text after `RAW RECIPE:`, which this does not touch. The prompt snapshots carry the new text.

## [9.5.1] — 2026-10-02

What the first live sample of the direction-amounts backfill (20 recipes, dry run) showed. Needs no migration.

### 🐛 Fixed — an amount on an ingredient's name no longer prints as a bare number
- The model sometimes put an amount on the name instead of on a quantity: `Place the {{ing_01|butter|175 g}}`, which the Cayenne kitchen prints as "Place the 175 g". REFINE has the same prompt, so imports and edits since 9.5.0 could carry it. `check_mentions` now requires an amount token's words to be a quantity (a digit, a fraction, a number word). When they are not, it makes the token `none` if the text before already writes a quantity ("Heat 1 tablespoon of the {{canola oil}}"), `all` if the amount is the line's whole amount ("Place the {{butter}}", 175 g of 175 g), and `none` otherwise ("half the {{buttermilk}}", 200 ml of 400).
- The prompt now says it outright: an amount's words are only the quantity, and a mention with no quantity beside it is never an amount.

### 🐛 Fixed — the whole amount shows once
- The model said `all` at every mention of the same food: wash the 1 ½ cups rice, add the 1 ½ cups rice, drain the 1 ½ cups rice. Only the first `all` of an ingredient keeps it now; later ones become `none`. The prompt says so too.

### 🐛 Fixed — the backfill tags the text the kitchen shows, and places mentions in text order
- It placed tokens in the raw `direction_steps`, which carry the source's OCR noise the import cleaned ("1 In a wok … cook. stirring", "30 40 minutes"). Six of twenty recipes would have swapped cleaned text for noisy text. It now tags the current tokens' words, in the recipe's own step numbering, so no word a cook reads changes.
- Mentions were placed in the order the model listed them, so one listed out of order, or twice, lost the rest of its step (seven in one soda bread). Each is now placed on its own, by its context or an unambiguous quote, then taken in text order; a repeat is skipped. Curly quotes and dashes are folded when matching context ("they’ll" against "they'll").

### 🧪 Tests
- `tests/unit/test_fat_tokens.py::TestTheFirstSample`: each case from the sample. The backfill's tests cover the shown-text base and the numbering. Prompt snapshots move.

## [9.5.0] — 2026-10-02

Cayenne's direction amounts design (`docs/superpowers/specs/2026-10-02-direction-amounts-design.md` in the Cayenne repository). Needs no migration. **Deploy the Cayenne client first.** An older client reads `{{id|words|use}}` with the old two-field regex and fills an amount token with the whole amount ("Add about 0.75 cup flour flour"), so this must not write tagged tokens before the client that reads them is live.

### ✨ Changed — each mention in the directions says how much of the ingredient it uses
- A Fat Token is now `{{id|words|use}}`. `use` is `all`, `rest`, `none`, or the amount the step states (`0.5 cup`, `60 g`, `2`), in which case the token wraps only the quantity the source wrote: `Add about {{ing_02|1/2 cup (60 g)|0.5 cup}} flour`. Before, every mention was `{{id|words}}` and the kitchen filled each with the ingredient's whole amount, so a recipe that adds flour in parts told the cook to add all of it three times.
- REFINE's rule 2 says so, with the rules one shared text (`gemini._MENTION_USES`) so the re-tagging pass below cannot drift from it. When unsure the model is told to say `none`: a missing number is safe, a wrong one is not.
- `core/fat_tokens.py` is the one grammar: `TOKEN_RE`, `strip_fat_tokens`, `parse_use`. `core/regen.py`, `io/writers/paprika_zip.py` (and through it `cayenne_zip.py`) and REFINE's id check use it, so a stripped step is the words alone, never `flour|all`.
- REFINE demotes, and logs, the uses the arithmetic cannot support (`check_mentions`): an amount that does not parse, every part of an ingredient whose parts add up to more than its line (5 % slack, same unit only), and `all` beside a part of the same ingredient. The Cayenne client applies the same checks again.

### ✨ Added — `scripts/backfill_direction_amounts.py`
- Re-tags a library imported before 9.5.0. One Gemini call per recipe (`gemini.tag_direction_mentions`) answers with quotes, each with a few words of context; `splice_mentions` places a token only where its quote is found verbatim in the raw step, so no word of a recipe can change, and a mention it cannot place unambiguously loses its chip, nothing else. Only `tokenized_directions` is written: ingredients, ids, conversions, embedding, categories and the cook's edits are untouched, and the write is conditional on `body_rev` and `derived_rev`, so an edit during the run wins. Stale recipes are left to the regeneration worker. Dry run by default; `--live` requires `--record`, and `--restore <record>` writes the old tokens back. `--user-id` or `--all-users` (a shared recipe is a row of its own).

### 🧪 Tests
- `tests/unit/test_fat_tokens.py`: the grammar, the checks, the splice (the gnocchi, a repeated word, context, what is dropped), REFINE's demotion. `tests/unit/scripts/test_backfill_direction_amounts.py`: what the backfill tags, skips without calling the model, and reports; `main()` end to end against a fake database and model — a dry run writes nothing, a live run records then writes conditionally, a row edited mid-run is left alone, `--restore` puts the record back. The refine prompt and schema snapshots move; the re-tagging prompt and schema join them. **The recorded refine goldens are not re-recorded** (no key in the session that built this): they still replay two-field tokens, which the client reads by its legacy rule. Re-record them with a key.

## [9.4.1] — 2026-10-02

Cayenne Fix Roadmap F-203. Needs no migration.

### 🐛 Fixed — a cookbook's ornaments and blank crops are no longer offered as a recipe's photo
- PDF and EPUB readers offered the model every image on a page over `MIN_PHOTO_BYTES` (20 KB) as a candidate photo. Byte size let through blank white page crops, paper textures and a black spiky ornament ("Perfect Minestrone"), and the model named them as the recipe's photo when they were the only image on the page.
- `io/readers/photo_check.py` now looks at the pixels of every image that clears the byte floor. It refuses one under 100 px on an edge, wider than 4:1, nearly uniform (luminance spread under 6), or ink-on-paper line art: at least 90 % in the darkest or lightest quarter, at least 80 % in two colours, and fewer than 12 colours. Bytes Pillow cannot decode are kept, as before, rather than lose a photograph to a missing codec. Transparency is laid on white, as Cayenne shows it.
- The thresholds were calibrated on real photographs (colour, black-and-white, low-contrast, narrow-range textures, a photo small on a white page) and on blanks, paper textures, ornaments, silhouettes and text. Every one is classified as intended. **Known gap:** a coloured ornament (red on white) is not ink-dark and still passes.

### ✨ Added — `scripts/clear_book_non_photos.py`
- Applies the same test to the pictures already stored on a user's book recipes (`source_kind = 'book'`, not AI-generated) and clears the ones it refuses (`image_url` set to null). Dry run by default. `--live` requires `--record`, a CSV of every cleared row's id, title, URL and reason; the stored file is left in the bucket, so a wrong call is undone by writing the URL back.

### 🧪 Tests
- `tests/unit/readers/test_photo_check.py`: photographs kept (colour, black-and-white, low contrast, small on a white page, 4:1); blanks, a paper texture, an ornament (on white and on transparency), a block of text, a tiny image and a strip refused; a real PDF page with a photo and an ornament marks only the photo. The photograph is `tests/fixtures/coffee_cc0.jpg`, scikit-image's CC0 `coffee` sample. `tests/unit/scripts/test_clear_book_non_photos.py`: what the clean-up looks at, clears, keeps, and never fetches.

## [9.4.0] — 2026-10-02

Shopping list Stage 2a (Cayenne's shopping design, Part 3 §2). Needs no migration.

### ✨ Added — POST /shopping/classify
- One synchronous call at Generate: the device sends up to 400 scaled ingredients and up to 2,000 known foods, and gets each ingredient's `food`, `aisle` (one of the twelve, enumerated in the response schema), `pantry`, `count` and `count_unit` back. Every quantity on the list is computed on the device; the endpoint reads and writes no table. A reply that fails a structural check is asked for once more, then answered 502 with the reason. Lives in `adapters/shopping_api.py`; the classify call in `recipeparser/shopping.py`.

### 🧪 Tests
- `tests/unit/test_shopping_classify.py` and `test_shopping_endpoints.py`, the model scripted. The classify prompt and response schema join the snapshots, and a recorded golden set (`tests/goldens/gemini/shopping-classify/`) holds naming consistency with known foods, the design's *Evidence* cases, and count tolerances against the real model. The first recording caught the model echoing a cooking measure as count_unit, so the prompt now says count_unit names what is counted - and the recordings prove it complies.

## [9.3.4] — 2026-10-02

### 🐛 Fixed — a site that refuses automated readers says so, and what to do instead
- When Jina fails and the site refuses the direct fetch too (HTTP 401, 402, 403 or 451, or a bot-protection challenge page), the job now says "… refuses automated readers (HTTP 402). Open it in your browser, copy the recipe and paste its text in place of the link." Before, it said only "could not be fetched (HTTP 451)." That status was Jina's policy, not the site's. seriouseats.com, 2026-10-02: Jina answered 451, and the site answered the server with a 402 (pay-per-crawl) while serving a browser normally.
- The direct fetch raises the new `SiteRefusedError` (a `UrlFetchError`) for these cases. Any other direct failure still reports Jina's error, as in 9.3.3.

### 🧪 Tests
- `test_url_direct_fallback.py`: each refusing status, a challenge page, and a non-refusing direct failure (a 404) that still reports Jina's error. `test_api.py`: the whole sentence a job ends with, URL included.

## [9.3.3] — 2026-10-02

### 🐛 Fixed — a site Jina will not read is fetched directly
- `UrlReader` now falls back to fetching the page itself when Jina fails: an HTTP error, a timeout, a blank page or a bot-protection challenge. Jina answered HTTP 451 for every seriouseats.com URL, so each one failed as "could not be fetched (HTTP 451).", but the site serves the page to an ordinary browser GET.
- The direct fetch sends the browser user-agent the page-meta fetch already used. It reads the page's schema.org Recipe JSON-LD (title, description, yield, times, ingredients, steps) and falls back to the page's article text if there is none. A bot-protection interstitial is refused, not read as a recipe.
- When both fetches fail, the job still reports Jina's failure, exactly as before. The direct failure, and Jina's own explanation of a refusal (the response body, which was discarded before), are now logged.
- The direct fetch refuses private addresses at every hop. That covers the host, every address its name resolves to, and every redirect, which is followed by hand. `is_unsafe_fetch_target` and the browser user-agent moved from `adapters/api.py` to `io/readers/url.py`, so both direct fetches share them. A DNS-rebinding server can still race the check, because requests resolves the name again when it connects.

### 🧪 Tests
- `tests/unit/readers/test_url_direct_fallback.py`: a Serious Eats-shaped JSON-LD page read after a Jina 451, the article-text fallback, `@graph` and string instructions, a redirect followed by hand, both fetches failing, a bug in the fallback, a direct challenge page, and private addresses (literal, by DNS, and through a redirect).

## [9.3.2] — 2026-10-01

### 🐛 Fixed — a recipe that runs onto the next page of a short PDF
- `PdfReader` now sends a PDF whose whole text fits in one chunk (`MAX_CHUNK_CHARS`, 30,000 characters) as a single chunk. Before, every page was its own chunk, so a recipe photographed or scanned across a page break reached the model as two halves, and came out incomplete or not at all. A longer PDF is still read page by page. The hero-photo pass still runs on the pages before they are joined. Short documents were the target, but this covers any PDF that fits: `text-pages.pdf` (four pages) is now one chunk too.
- A short untitled PDF (one that fits in one chunk) no longer becomes "an unknown book". Its chunk carries no citation, so the model's reading of the page names the source, as it does for a photo. Before, `resolve_citation` treated "unknown book" as settled, so a cookbook named on the scanned page was thrown away. A long untitled PDF is still one unknown book, so its recipes keep a single source. A PDF whose metadata has a title is still that book.

### 🧪 Tests
- `tests/unit/readers/test_pdf_short_document.py` covers the join, the page path for a long PDF, and the three citation cases. The reader golden for `text-pages.pdf` is now the joined chunk.
- The Gemini-backed goldens (stages, image recovery) keep `text-pages.pdf` on the page path through `read_pdf_by_page`. Its recorded replies are keyed to page chunks, and the whole-document replies need a run with a real key (`--record-gemini`).

## [9.3.1] — 2026-10-01

### 🔒 Fixed — a share job copies only a share being accepted
- `ShareWorker` now refuses a `share_accept` job whose share is not `accepting`, and ends the job `error` with "The share is not being accepted". Before this, a job row made any way other than `accept_recipe_share` would copy the share's pending items, even if the share was pending, declined, cancelled by its sender, or expired. Production's `ingestion_jobs` carried a hand-made policy that let users insert their own job rows, which made this reachable. Cayenne removes that policy separately; this guard holds even if a write path ever reopens.

## [9.3.0] — 2026-10-01

Recipe sharing: five endpoints, a copy job and a sweep (#75). Needs one Cayenne migration.

### ✨ Added — recipe sharing (#75)
- `POST /shares/recipient` checks whether a Cayenne account uses an address, at most 20 lookups an hour per sender. `POST /shares` creates a share of up to 200 of the caller's recipes; its lookup of the recipient counts toward the same limit, so a sender can send about ten shares an hour. `POST /shares/{id}/accept` (optionally skipping some items), `/decline` and `/cancel` move a share on. A share the caller is not a party to is a 404; one that has already moved on is a 409. All five live in `adapters/shares_api.py`.
- `ShareWorker` copies an accepted share into the recipient's library, one recipe per poll. Each copy gets its own copy of the picture in storage. The copy's id is derived from the item, so a restart mid-share makes no second copy. It also expires pending shares after 14 days and deletes shares 30 days after they end. It starts with the other workers when `REGEN_WORKER_ENABLED` is set.
- Every change is a Cayenne database function called over `rpc`, so each step is one transaction.

### ⚠️ Requires — apply the Cayenne migration **before** deploying this version
- **`20260930220000_recipe_shares.sql`** — the share tables, `recipes.copied_from_recipe_id`, and the eight functions these endpoints and the worker call. Without it every sharing endpoint answers 503 and the sweep logs an error every 15 minutes.

## [9.2.0] — 2026-09-29

AI recipe picture: a generate endpoint and a generated-picture marker (#68). Also a liveness check for ingest jobs (#63), a read-only similarity script (#64), and Fix Roadmap batches 3 and 4 (#65, #66). Needs one Cayenne migration, already live.

### ✨ Added — AI recipe picture feature (#68)
- `POST /recipes/{id}/image/generate` generates a picture of the recipe's dish using Gemini (`gemini-3.1-flash-image`, override with `GEMINI_IMAGE_MODEL`). The cook previews it in the editor as a pending picture; Save stores it through `POST /recipes/{id}/image` with `source=generated`.
- `POST /recipes/{id}/image` gains an optional `source` form field. `source=generated` marks the picture as AI-generated (written to `recipes.image_source`); omitted, the column is written null. Any other value is a 422.

### ✨ Changed — picture writes set image_source (#68)
- Every `POST` and `DELETE /recipes/{id}/image` writes both `image_url` and `image_source` in a single update, so no device ever syncs a picture carrying the other picture's marker.

### ⚠️ Requires — apply the Cayenne migration **before** deploying this version
- **`recipe_image_source.sql`** — `recipes.image_source` column for the picture marker. Applied by Cayenne's CI when Cayenne#147 merged, before this version deployed.

### ✨ Added — ingest job liveness (#63)
- `adapters/ingest_liveness.py` gives each running ingest job a heartbeat. A job whose process died, for example an OOM or a forced deploy, is ended rather than left `running` for ever. Before this, such a job blocked imports on every device, answered Cancel with a 404, and made `deploy.sh` refuse later deploys (Cayenne F-001). The heartbeat runs whenever the service client exists, whatever `REGEN_WORKER_ENABLED` says.

### ✨ Added — `scripts/measure_similarity_tiers.py` (#64)
- A read-only script that re-derives Cayenne's similar-recipe thresholds (`SAME_RECIPE`, `DIFFERENT_TAKE`) from the library's embeddings.

### 🐛 Fixed — intake guards (Fix Roadmap batch 4, #65)
- Detection evidence must appear as whole words and say something beyond a bare measure (F-010).
- A writer's second measure is checked by its unit as well as its number (F-011).
- Also fixed: the rate limiter's slots, a bad image, and a URL being fetched more than once. Details are in #65.

### 🐛 Fixed — writes and workers (Fix Roadmap batch 3, #66)
- A refused category link is retried row by row, so one bad id no longer loses every link (F-004).
- A null body column fails regeneration instead of regenerating to nothing (F-005).
- Also fixed: claims are released, shutdown is bounded, recategorise does one batch per poll, and worker liveness is tracked. Details are in #66.

### 🔧 CI (#67)
- Every GitHub Action moved to its current major, off the retired Node 20 runtime.

### 🧪 Testing
- 1344 passed, 1 skipped at this version (1272 at 9.1.0).

---

## [9.1.0] — 2026-09-26

A Paprika library of any size imports, and every picture the ingestor stores is scaled to Cayenne's size (#61). No migration; one new dependency.

### ✨ Changed — a Paprika library of any size imports (#61)
- `POST /jobs/file` no longer refuses a `.paprikarecipes` export over 50 MB. The ceiling (`config.MAX_UPLOAD_BYTES`) was sized for one item — a photo, a book, a scan — and a whole Paprika library with its photos runs to hundreds of megabytes. PDFs, EPUBs, photos and recipe pictures keep it. Cayenne's intake drops its matching pre-upload refusal for Paprika in the same change.
- The upload is streamed to its temporary file in 1 MB pieces rather than read into memory, so the job no longer holds the whole body for its lifetime.
- `PaprikaReader.read()` walks the archive one entry at a time (`iter_entries`); each entry's JSON and base64 photo are released once its chunk is built. `read_entries()` keeps its list form for the scripts.
- Each entry is bounded instead of the archive: one that decompresses past 50 MB (`_MAX_ENTRY_BYTES`, photo included) is skipped with a warning, and neither its zip nor its gzip layer is ever inflated past that, so a malformed archive cannot expand without bound.

### ✨ Changed — every stored picture at Cayenne's size (#61)
- `SupabaseImageStore.put()` scales a picture before storing it, to Cayenne's own rule (`io/writers/picture_scale.py`): at most 1600 px on its long edge, upright by its EXIF orientation, flattened onto white and re-encoded as a JPEG at quality 85. A picture already under 1 MB and inside the edge, an animated GIF, and anything Pillow cannot decode are stored as they came. It covers every picture the ingestor keeps: a Paprika library's embedded photos, a photo imported as a recipe, a page's hero image, and a cook's own picture (which Cayenne's editor has already scaled, so it passes through unchanged).
- `POST /recipes/{id}/image` keeps the object `put()` actually wrote when it removes the recipe's older pictures, read from the URL: a large PNG is now stored as a .jpg, and keeping the .png the upload named would have deleted it.
- **New dependency:** `Pillow>=11.0`.

### 🧪 Testing
- 1272 passed at this version (1259 at 9.0.0).

---

## [9.0.0] — 2026-09-26

Verbatim ingestion, the Add Recipe intake and its bulk fix, the recategorise endpoint, a cook's own picture, and readers that refuse what they cannot read by name: 45 commits over pull requests #41–#59 since v8.0.0.

**Breaking:** the CLI's `--units` flag, the GUI's Units row, and the unit-preference arguments of `RecipePipeline` and `run_cli_pipeline` are removed (see *Removed*). Two Cayenne migrations are required (see *Requires*).

### ⚠️ Requires — apply the Cayenne migrations **before** deploying this version
- **`20260925180000_verbatim_ingestion.sql`** — `SupabaseWriter` now puts `source_uom_system_detected` and `source_uom_system_evidence` into every recipe INSERT, and the regen worker reads `source_url` from the `claim_stale_recipes` RPC. Against a schema without the migration every ingest fails with `PGRST204`, and with `REGEN_WORKER_ENABLED=1` every regen fails too.
- **`20260913125453_ingestion_jobs_cancelled_status.sql`** — `POST /jobs/{id}/cancel` on a recategorise job writes `status = 'cancelled'`, which the check written in 008 refuses. Without the migration a recategorise job cannot be stopped.

Both are applied to the live project (checked 2026-09-26). The warnings stand for every other environment.

### ✨ Changed — ingestion copies what the writer wrote (verbatim ingestion, #58, #59)
- **EXTRACT copies every ingredient line verbatim** — one rule for every input, no conversion and no reader's preference. A number guard (`core/numbers.py`) checks that every number an ingredient line writes is one the source writes, by value. When a recipe fails it, the chunk is extracted once more and only a clean recipe of a failed one's name is taken from the retry; the first attempt's clean recipes are always kept, a retry that raises recovers nothing rather than losing them, and every failed recipe not recovered is dropped **by name**, never silently.
- The guard reads the source generously: number words count by value ("HALF AN OUNCE" is 0.5, "half a dozen" 6, "twenty-five" 25), a decimal comma is a decimal point, superscript and subscript digits are digits, and an EPUB's typeset fraction (`1<sup>1</sup>&frasl;<sub>2</sub>`, which the reader's text turns into "1 1 / 2") or a PDF's run-together "11⁄2" also reads as 1 1/2 — each as a union with the plain reading, so "Serves 4 / 6" still states 4 and 6.
- **REFINE keeps the writer's two measures.** A line that states a second measure fills it from the line, marked as the writer's; a second measure the line never writes is re-marked as the AI's. An AI conversion is admitted only into grams or millilitres — a cup or spoon the source system would resize is dropped.
- **REFINE detects the source's measuring system** (`US`, `UK`, `EU`, `AU`, `Imperial`, in any case, written canonically) with a quoted piece of evidence it verifies: a quote from the recipe text, or the source host it was given (the host, or a dot-boundary suffix of it such as `com.au`). Unverified, both are written null. The pair is stored on the recipe row.
- **The regen worker passes the host of the recipe's `source_url` to REFINE**, instead of reading the owner's profile preferences.
- **REFINE states whether each ingredient is `liquid` or `solid`** (`StructuredIngredient.state`) before it computes the conversion, because the conversion depends on it; null when the line has no amount or no volume or weight unit (#58). The mapping from the profile's cookbook locale to an extract mode that #58 also added was removed by #59, with the rest of the reader preferences, before this release.

### 🗑️ Removed — reader preferences at ingest (#59)
- The API no longer reads `profiles` for a unit preference. `uom_system` and `measure_preference` in a `/jobs` body are **ignored, not refused**, so an older client keeps working; the file job no longer takes them as query parameters.
- The CLI's `--units` flag and the GUI's Units row are gone; `RecipePipeline` and `run_cli_pipeline` take no unit-preference arguments.

### 🐛 Fixed — a book's photos reach its recipes again (#53)
- EPUB and PDF recipes never got their photo. The readers extracted images to a temporary directory deleted before `read()` returned, and the pipeline never read the `photo_filename` the extract reply names — the legacy monolith did both; `PIPELINE_REFACTOR.md` marked the hero-image logic MOVE and `90a4a54` deleted it instead. Each book `Chunk` now carries the bytes of the photos its text marks (`Chunk.images`), and each recipe takes the one the model named: stored through the `ImageStore` when there is one (the API), kept on the result either way.
- A photo-only page or chapter hands its photo to the recipe after it as `[HERO IMAGE: …]` again (`HERO_INJECT_MAX_STUB_CHARS`, which had outlived its only reader).
- The `.paprikarecipes` export (`PaprikaWriter`, the CLI's and GUI's output) embeds each recipe's photo as `photo` + `photo_data`, for book photos and a Paprika entry's own. The keys are still omitted when there is no photo. The bytes ride `IngestResponse.photo`, a private attribute, so they never reach an API response or a `_cayenne_meta`.
- A photo of a recipe page (`ImageReader`) still does not become the recipe's picture, by decision.
- New `tests/goldens/test_image_recovery_golden.py`: per corpus fixture, which source image each recipe ends up with, through a store and through the Paprika export. The e2e goldens had pinned `image_url: null`, so the loss passed CI. `dual-units.epub`'s two photos now differ byte for byte, and `saved-page.html` carries an `og:image` hero and a decoy logo.

### ✨ Added — a cook can change a recipe's picture (#48, #49)
- `POST /recipes/{recipe_id}/image` (multipart `file`) stores a picture chosen in Cayenne's recipe editor and answers `200 { image_url }`; `DELETE /recipes/{recipe_id}/image` removes it and answers `{ image_url: null }`. Both verify the caller owns the recipe and answer **404, never 403**, when they do not — `_owned_controller`'s rule, so the table cannot be enumerated by id. The service keeps its place as the bucket's only writer: no storage policy is widened for the browser, and the device never writes `image_url` itself — PowerSync delivers the row this endpoint updates.
- Accepts JPEG, PNG, WebP and GIF. Wider than `/jobs/file` on purpose: that list is what PyMuPDF can open for OCR, and nothing OCRs a picture the cook chose — the browser renders it. HEIC is refused with the reader's own sentence, since no browser decodes it either. The ceiling and its 413 sentence are `/jobs/file`'s (`config.MAX_UPLOAD_BYTES`), checked after the type so a small file of the wrong kind is still a 422.
- The stored URL carries a `v=<epoch>` stamp. The object key is the recipe id, so a replacement lands on the address the old picture had, and without the stamp the browser, the service worker and Supabase's CDN would all go on showing the picture that was just replaced. `SupabaseImageStore` gains `remove()`, which drops the recipe's objects under the other extensions — a JPEG replaced by a PNG left the first one in the bucket for ever.
- CORS allows `DELETE` (#49). The middleware's `allow_methods` still read `GET`, `POST`, `OPTIONS`, so the browser's preflight refused the only verb that clears a picture while every server-side test passed. A new `TestCors` asks the app for a preflight on each verb the client uses, and asserts an unlisted verb is still refused.

### ✨ Added — the bulk recategorise can be queued and stopped (Stage 7C, #46)
- `POST /jobs/recategorize` holds the service role and does the two things a device must not be trusted with: it checks the caller owns every category id, and it expands each to its subtree. A 422 names how many ids were unknown, never which.
- `POST /jobs/{id}/cancel` branches on the job's kind: a row update for a recategorise job, the in-memory controller for an ingest job. It answers 409 for a finished job, and 404 rather than 403 for someone else's.

### 🐛 Fixed — the recategorise worker, before its first real run (#46)
- A job a restart left running is reclaimed after a ten-minute lease and resumes from `params.cursor`.
- A batch that fails twice has its recipe ids written to `skipped` with the reason **before** the cursor moves past them. Until now only a counter survived, so the client could show "nothing skipped" while recipes were never examined.
- A cancelled job finishes with stage `DONE` and its counts intact, instead of stopping at `CATEGORIZING` and looking like a worker that died. A job whose categories have all gone finishes `error`, not `done`.
- A tag's axis is found by walking to the root in one place, `core/taxonomy.py`. Ingest and recategorise disagreed on three-level trees (Cuisine > Asian > Thai put Thai under Cuisine for one and under Asian for the other).
- `build_categorize_batch_prompt` reads body columns through `raw_body_column`, so a double-encoded jsonb column raises instead of putting one "ingredient" per character in the prompt. Duplicate category names raise in `load_category_ids` and `resolve_new_axes` instead of the last one winning.

### ✨ Changed — readers refuse unreadable input by name (#50, #52)
- A reader refuses what it cannot turn into text, before any model call, with an `UnreadableInputError` whose message is a sentence about the input: "is DRM-protected: its chapters are encrypted and cannot be read.", "is password-protected.", "contains no readable text.", "is not a Paprika export: not a ZIP archive.", "could not be fetched (HTTP 404).". The API writes the job's `error_message` as "<the user's filename or URL> <sentence>". It never names the server's temp path, and the "could not be opened as a PDF / an EPUB / an image." sentences no longer pass the library's own text through.
- New refusals: an EPUB whose encryption manifest declares more than font obfuscation (DRM); a book whose chapters decode mostly to replacement and control characters (the threshold is 5%) or hold no text; a Paprika archive with no recipe entries; a page that cannot be fetched, times out, or comes back empty. A reader no longer finishes a job with nothing in it.
- `configure_logging()` installs a console handler at `LOG_LEVEL` (default INFO) on the bare root logger uvicorn leaves behind, so the container log shows what every job did, not only its warnings and errors. On 2026-09-18 a DRM-protected EPUB ran to "done" with 17 chunks and 0 recipes, and the log showed nothing after the upload.

### 🐛 Fixed — readers
- An EPUB whose NCX is not XML still yields its chapters; only its table of contents is lost, with a warning (#50). One package-level `read_epub` routes every EPUB through the tolerant reader.
- A bot-protection page ("Just a moment…" plus a Ray ID, served with HTTP 200) is refused as a fetch failure instead of being read as a page with zero recipes: in `UrlReader` (#54) and in the `/jobs` endpoint's own fetch (#55), which shares `looks_like_bot_challenge`.

### ✨ Added — the intake reads photos and scans (Stage D, #41)
Stage D of the Add Recipe workstream (Cayenne `docs/superpowers/plans/2026-09-11-add-recipe-workstream.md`; roadmap Stage 6 row D).
- `POST /jobs/file` accepts `image/jpeg` and `image/png`. A new `ImageReader` opens the photo with PyMuPDF and transcribes it through the vision OCR the command-line PDF path already owned; one chunk, routed like a book chunk, no citation of its own (the transcript's stated source is used).
- `load_pdf` gains the same fallback behind a `client` parameter, so a scanned PDF is transcribed on the job path instead of refused by the pre-flight. Without a client the refusal stands. A scan is transcribed one vision call per page, so `PDF_OCR_MAX_PAGES` (40) caps it; a longer scan is refused before any model call.
- The 422 for a file the API cannot read is a sentence the client shows verbatim: `Cayenne can't read .docx files yet.`; HEIC is refused plainly: `Cayenne can't read HEIC photos yet. Share it as a JPEG instead.`; WebP the same way: `Cayenne can't read WebP photos yet. Share it as a JPEG instead.` — no decoder for either is in the stack.
- A present file extension now decides the reader on its own; the content type is consulted only when there is no extension. A `download.bin` sent as `application/pdf` used to reach the PDF reader and is now refused by name — browsers mislabel content types far more often than users misname files.

### ✨ Added — what a page states is no longer lost
- The URL path fetches the page itself once, with a browser user-agent, and takes `og:image` / `twitter:image` and the meta description from its `<head>` before consulting the scraper's markdown; the markdown fallback refuses badges and logos. On 2026-09-12 an NYT recipe stored the Edamam "Powered by" logo as its hero because the scraper's markdown carried no `og:image` line and that logo was its only image.
- `RecipeExtraction` gains `total_time`, `description` and `nutritional_info` (all `repr=False`, so the refine prompt body and the golden recordings do not move). `assemble()` fills the structured cook span from a stated total when no cook time is known, and keeps the extracted description and nutrition where no source (a Paprika entry, the page's meta) states them — since `607671d` both columns were Paprika-only, so a URL ingest had neither.
- A logo served as `og:image` is not the hero either: the page's own image is badge-checked by the same rule as the markdown fallback, and badge words match whole tokens (`iconic-lasagna.jpg` is a photograph).

### ✨ Added — the job row points at its source
- `ingestion_jobs.source_hint` becomes the recipes' `source_key`: written with `total_chunks` from the chunks' citations (books and sites), and again at finalize from the written rows (pasted text and photos). The Add Recipe screen's Recent-imports rows open the library on it.

### ✨ Added — the bulk fix after Stage E (2026-09-13)
- `POST /jobs/file` refuses a body over 50 MB (`config.MAX_UPLOAD_BYTES`) with a 413 whose `detail` is a sentence the client shows verbatim: "This file is 120.3 MB. Cayenne takes files up to 50 MB." The type check still runs first. Cayenne refuses the same size before the upload with the same sentence.
- `scripts/extract_unmatched_paprika.py`: the Paprika export's entries with no recipe row (Stage C counted 68), written into a small `.paprikarecipes` for one re-import through Add Recipe. The restore script's matching rule; the original member bytes.

### 🐛 Fixed — the bulk fix after Stage E (2026-09-13)
- A malformed page address (`http://[::1`) no longer fails a URL job: the private-host check runs inside `_fetch_page_meta`'s `try`, so it degrades to no meta as the docstring promises.
- The author's notes the extractor reads reach the row: `assemble()` takes `notes` with the rule `description` has — a Paprika entry's own notes win, else the extracted ones, else null. Since 2026-09-07 they were extracted and dropped on every path but Paprika.

### 🚀 Deployment (#43)
- `.github/workflows/deploy.yml`: a merge to `master` builds the ingestion image, pushes it to `ghcr.io/<owner>/ingestion-api` (tagged with the commit and `latest`) and deploys it to the Cayenne VM. A pull request only builds it. Until `CAYENNE_VM_HOST` is set, the image is pushed and the deploy is skipped with a message saying so.

### 🧪 Testing
- 1259 passed at this version (970 at 8.0.0).

### 📝 Documentation
- The philosophy spec's 6.1 and 6.3 describe a recategorise that can work (Stage 7B, the twin of Cayenne's, #45).
- The intake (#42), 7C (#47), book photos (#56) and intake bulk-fix plans carry their `**Merged:**` headers and the rulings made during execution.

## [8.0.0] — 2026-09-12

The recipe edit backend, the recipe source citation, and everything that landed between them: 47 commits over fourteen pull requests (#24–#37) since v7.0.0, plus #38 and #39.

### ⚠️ Requires — apply the Cayenne migrations **before** deploying this version
`SupabaseWriter` puts every new column into **every** recipe INSERT, unconditionally and behind no feature flag. Against a schema missing any of them PostgREST rejects the row with `PGRST204` ("column … does not exist") and `write_recipe_to_supabase` raises `RuntimeError`, so every ingest fails, for every user, on every path — URL, file, and Paprika alike. `REGEN_WORKER_ENABLED` does **not** protect the writer; leaving the flag unset changes nothing here.

- **Cayenne migration 013 (`recipe_edit_columns`)** — `ingredient_lines`, `direction_steps`, `body_rev`, `derived_rev`, `amount_overrides`, and the nine `prep_*` / `cook_*` / `servings_*` duration columns.
- **Cayenne migration `recipe_source_citation` (Cayenne PR #58)** — `source_kind`, `source_key`, `source_title`, `source_author`.
- **Cayenne migration 014 (`regen_rpcs`)** is required in addition before setting `REGEN_WORKER_ENABLED=1`: `claim_stale_recipes` and `regen_failed` do not exist without it and every poll raises. The RPCs' required semantics are in `docs/sql/regen-rpcs.md`; they were implemented, verified against a real Postgres, and applied 2026-09-09 (#27).
- **The live API's environment must carry both `REGEN_WORKER_ENABLED=1` and the service-role key, or the process will not come up** (#34). With the flag set and no service client the server refuses to start with a `RuntimeError` naming `SUPABASE_URL` and the key, instead of answering every request while draining nothing; with the flag unset it warns.

All three migrations are applied to the live project (013 and 014 on 2026-09-09, the citation columns on 2026-09-12). The warnings stand for every other environment.

### ✨ Added — recipe edit backend (#26, #27, #32, #34)
- `StructuredIngredient.line_index`, emitted by REFINE and normalised (in range, unique). The field is optional by design, so an out-of-range or duplicated index degrades that entry to `null` with a warning rather than failing the recipe; the client falls back to `fallback_string` matching (spec 4.3).
- `core/durations.py`: deterministic duration and servings parser; shared fixture `tests/fixtures/duration_cases.json`, byte-identical with the Cayenne client's copy, including the `"2.5 min"` → 2 case that pins round-half-even on both sides.
- Raw `ingredient_lines` / `direction_steps` and structured duration/servings columns carried through ASSEMBLE and written by `SupabaseWriter`.
- `RegenWorker` and `RecatWorker` background workers behind `REGEN_WORKER_ENABLED`, started from the FastAPI lifespan.
- `gemini.categorize_batch()` — categorise-only call for bulk recategorise.
- Ingestion reads `uom_system` / `measure_preference` from `profiles`; request values are the fallback.
- **`/health` publishes `regen_workers`** — `disabled` (the flag is not truthy), `misconfigured` (the flag is on but no service-role client resolves — the silent failure worth naming), or `started`. It initialises to `disabled` at module scope, so a server whose lifespan never ran never claims to have started workers. An empty regen queue looks identical whether the workers are running or were never started, so the state is published rather than inferred, the same argument `auth_mode` already makes (#32).
- `scripts/backfill_durations.py` one-off backfill. Run `--live` 2026-09-10 over 788 rows: `cook_min_minutes` 0 → 199, `prep_min_minutes` 0 → 3, `servings_min` 0 → 69.
- `docs/sql/regen-rpcs.md`: the required semantics and reference SQL for `claim_stale_recipes` / `regen_failed` — the 20-second quiet window, the 5-minute lease, three failures per `body_rev` — restated as what the implementation must keep satisfying now that it exists (#27).

### ✨ Added — recipe source citation (#36)
- Four citation columns — `source_kind`, `source_key`, `source_title`, `source_author` — written on every insert, derived reader-first in `core/citation.py` (`resolve_citation`): a book or an unknown book is settled entirely by the reader (EPUB/PDF metadata); a page keeps its host as the key and takes the site's stated name and byline from the model; with nothing known from the reader, the model's stated source is classified by the same seven rules the backfill uses.
- The EPUB and PDF readers no longer write `"Title — Author"` into `source_url`; the string form stays only as `Citation.display()`, used by the Paprika export.
- `Chunk.citation`, carried alongside `source_url` from every reader through to `assemble()`.
- The extraction model states `stated_source` and `byline` (both `repr=False`, so the refine prompt and the golden corpus are unchanged) and is told never to name itself as the source.
- `scripts/backfill_sources.py` — the seven classification rules applied to existing rows, per-rule counts reported, dry run by default, `--live` writes; `--force` reclassifies rows whose `source_kind` is already set (it overwrites a cook's Set source, so use it knowingly).
- `scripts/restore_source_urls.py` — restores the Paprika archive's per-entry clip URLs that the bulk import dropped, matched by title with `backfill_paprika_metadata`'s rule; ambiguous and unmatched entries are reported, never written. Dry run by default.
- Shared key fixture `tests/fixtures/citation_keys.json`, the contract `normalise_key` and its Cayenne client twin (`cayenne-web/src/lib/domain/citation.ts`) must both satisfy.

### ✨ Added — REFINE emits the other measure for every quantified line (#29)
- One rule in `build_refine_prompt`: always give the equivalent in the other measure, for every quantified volume-or-weight line, **regardless of the cook's Measure Preference**. Previously `converted_*` was filled only when the preference was Weight and the source was Volume, so a line a cook later re-entered in the other measure permanently lost its volume rendering for every reader. No schema change — `converted_amount`, `converted_unit` and `is_ai_converted` already exist — and no backfill: existing rows keep what they have until next regenerated. Only the refine-prompt snapshot moved; the recorded Gemini replies are unchanged.

### ✨ Added — one-off scripts, each already run against the live library
- `scripts/backfill_paprika_metadata.py` (#24) — fills `source`, `notes`, `rating`, `nutritional_info`, `description` and `difficulty` from a Paprika archive onto rows that predate migration 012. Titles are the only key, compared on letters and digits alone; ambiguity is skipped, nulls only, dry run by default, `--archive` and `--user-id` required. Run 2026-09-08: 743 of 788 rows filled, 9 ambiguous, 68 archive entries with no row in the library (reported, never created).
- `scripts/backfill_recipe_images.py` (#28) — uploads the photographs a Paprika archive carries for recipes ingested before the image path existed. Run 2026-09-08: 2 → 417 of 788 recipes with an image; 17 blocked on duplicated titles.
- `scripts/measure_match_band.py` (#31) — **read-only**; measures the cosine band a corpus and embedding model actually produce, so Cayenne's match-strength bar has a floor and ceiling that were measured rather than guessed. Deterministic (`--seed`), twenty fixed queries. Measured 2026-09-10 against `gemini-embedding-001` at 1536 dimensions over 788 recipes: `MATCH_FLOOR = 0.535548`, `MATCH_CEILING = 0.837484`. Committed because the constants expire with the model, the dimensionality, or the embedded text.

### 🐛 Fixed
- **The unparseable-duration fallback tidies its note** (`core/durations.py`, #33) — `parse_duration` and `parse_servings` normalised every successful path but returned the raw input on failure, so a malformed source field reached `prep_note` / `cook_note` / `servings_note` verbatim. Three live rows carried 37,114, 10,242 and 5,562 characters of newline padding in **synced** columns, and the same leak was live on every ingest through `SupabaseWriter`. The fallback now collapses whitespace runs and nothing else — not `_normalise`, which also lowercases and rewrites fraction glyphs, and this note is display text. Worst note after: 60 characters.
- **The refine prompt no longer instructs the model to null a non-nullable boolean** (`gemini.py`, in #29) — `is_ai_converted` is `bool` and the schema handed to Gemini has no null variant, so "leave all three null" asked for exactly what the schema forbids.

### 🧪 Testing
- **The suite runs in parallel by default** (#25): `pytest-xdist` is declared in `pyproject.toml`, the worker count is capped at 6 and scales down on small hosts (xdist's own `auto` counts logical cores and was slower than serial at 16). `--record-gemini`, `--update-goldens` and `--snapshot-update` demote the run to serial, each for a stated reason, and say so.
- **The suite decides its own worker state** (#38): `tests/conftest.py` sets `REGEN_WORKER_ENABLED` empty for the session, so a developer's `.env` carrying `=1` no longer collides with the test-time refusal to build a live service client and fail seven `tests/test_api.py` tests that CI, having no `.env`, never sees.
- 970 passed at this version.

### 📝 Documentation
- The philosophy spec: the five repairs the recipe-edit seams design found and two they imply (#30), and `prep_time` / `cook_time` staying on the server as the duration text as imported, out of sync, never displayed (#35). Both copies — this repository's and Cayenne's — are byte-identical and merged together.
- The extraction goldens, recipe edit backend, and source citation plans carry `**Merged:**` headers recording what execution changed and why (#37, #39) — including the one deliberate override of the recipe edit plan (`line_index` degrades rather than raises) and the migration requirement that three documents had stated backwards until `5d07702`.

---

## [7.0.0] — 2026-09-08

### ⚠️ Model migration — action may be required
- **Generation model moved to `GEMINI_MODEL` and now defaults to
  `gemini-3.1-flash-lite`** (`recipeparser/config.py`) — `gemini-2.5-flash`
  retires **2026-10-16**, and anyone still deployed on v6.0.0 will start
  failing calls after that date. The model name was previously a literal
  repeated at nine call sites (`gemini.py`, `toc.py`, `categories.py`); it
  is now one constant, overridable via the `GEMINI_MODEL` env var without a
  code change. The embedding model gets the same treatment as
  `GEMINI_EMBEDDING_MODEL`, unchanged in value — it is not implicated in the
  retirement. **Upgrading to v7.0.0 is the fix; no other action needed
  unless you were pinning `GEMINI_MODEL` yourself.**

### Added
- Golden test suite (`tests/goldens/`): a seven-file real-input corpus, recorded
  Gemini replies replayed offline, and goldens for readers, prompts, schemas,
  stage parsing, and the full pipeline through both zip writers.

### Fixed
- **`split_large_chunk` falls back to single-newline splitting** (`recipeparser/io/readers/epub.py`) — it previously split only on blank lines, so EPUB chapter text, which carries single newlines, was never split and `MAX_CHUNK_CHARS` had no effect for EPUBs; one real chapter reached 138,167 characters against a 30,000 limit. Behaviour for text that already split on blank lines is unchanged.
- **`HTTP_TIMEOUT_SECS` is applied to Gemini calls** (`recipeparser/gemini.py`) — the constant was defined and documented but referenced nowhere, so `generate_content` had no timeout and a stalled call could hang indefinitely. Now passed as `http_options.timeout` (180 s, expressed as 180000 ms, the SDK's unit).
- **Transient server errors are retried** (`recipeparser/gemini.py`) — only `429`/quota errors went through the exponential back-off ladder; a `500`/`502`/`503`/`504`/`UNAVAILABLE`/`DEADLINE_EXCEEDED`/`INTERNAL` raised on the first attempt instead of retrying. Client errors still raise immediately, and client-side timeouts still raise on the first attempt by design.

### Changed
- `gemini.py` and `toc.py` build their prompts through named functions
  (`build_extract_prompt`, `build_refine_prompt`, `build_table_prompt`,
  `build_plain_text_prompt`, `build_toc_parse_prompt`,
  `build_toc_classify_prompt`). Behaviour is unchanged; the prompts are now
  snapshot-tested.
- **Thinking disabled by default on every Gemini call**
  (`GEMINI_THINKING_BUDGET`, defaults to `0`) — every call in this package is
  a bounded extraction/refinement/classification task with one correct
  answer, not open-ended reasoning, and thinking tokens bill at the output
  rate for no benefit here.
- **Every Gemini reply's `usage_metadata` is now logged**
  (`_log_usage_metadata` in `recipeparser/gemini.py`) — prompt, candidate,
  thinking and total token counts, tagged by call site (extraction,
  refinement, categorisation, TOC parsing, vision OCR, embeddings). Ingestion
  cost was previously only estimable from prompt length; real per-call
  numbers now reach the log.

---

## [6.0.0] — 2026-03-20

### 🐛 Bug Fixes

- **`_select_reader()` unreachable branch** (`recipeparser/adapters/api.py`) — the `elif media_type == "application/epub+zip"` branch was dead code because the preceding `if` block already handled EPUBs and returned early. The branch has been restructured so all media-type routing is reachable and exercised by tests.
- **Deprecated `response_schema` + `response.parsed`** (`recipeparser/gemini.py`) — calls to the Gemini SDK were using the deprecated `response_schema` config key and `response.parsed` accessor, which are removed in `google-genai >= 1.38.0`. Updated to use `config=types.GenerateContentConfig(response_mime_type="application/json", ...)` and `json.loads(response.text)` respectively.

### 🧪 Testing

- **73 tests, 0 failures** — regression tests added for both bug fixes:
  - `tests/unit/test_select_reader.py` — covers all `_select_reader()` branches (EPUB, PDF, text, unknown media type, missing content-type)
  - `tests/test_gemini.py` — covers `generate_content` call signature, JSON parsing path, and schema passthrough

---

## [5.0.0] — 2026-03-17

### 💥 Breaking Changes

- **Layered architecture refactor** — the monolithic `recipeparser/` flat layout has been replaced with a clean three-layer structure. Any code importing directly from old module paths must be updated:
  - `recipeparser.gemini` → `recipeparser.core.engine` (orchestration) / `recipeparser.core.providers` (LLM/embedding ABCs)
  - `recipeparser.pipeline` → `recipeparser.core.fsm` (FSM) + `recipeparser.core.engine` (pure logic)
  - `recipeparser.supabase_writer` → `recipeparser.io.writers.supabase`
  - Category sources: `recipeparser.io.category_sources.{yaml_source,paprika_db,supabase_source}`
- **`POST /ingest` replaced by `POST /jobs`** — the API now uses a fire-and-forget job pattern. The endpoint returns `202 Accepted` with `{ "job_id": "uuid" }` immediately; the completed recipe is written directly to Supabase by the worker. Callers must poll `GET /jobs/{job_id}` for status.
- **`categories` field removed from `CayenneRecipe`** — category assignment is now handled by the multipolar grid system and written to the `recipe_categories` junction table in Supabase. The flat `List[str]` field is no longer returned in the API response.

### ✨ New Features

#### Multipolar Grid Categorization
- Recipes are now categorized against a **user-defined set of axes** (e.g., "Cuisine", "Protein", "Meal Type"), each with its own list of valid tags.
- The LLM receives a **dynamically generated Pydantic schema** (via `create_model()`) that enforces the exact tag vocabulary per axis — hallucinated tags are structurally impossible.
- **Zero-tag mandate**: the LLM returns `[]` for any axis that doesn't apply to the recipe; a post-validation pass strips any tags that slipped through.
- **0–2 tags per axis** — recipes are never over-categorized; the constraint is enforced both in the prompt and in the response schema.
- Categorization is merged into the existing **refinement pass** (Fat Tokens + UOM + Categories in a single Gemini call), eliminating a separate API round-trip.
- Results are written to the `recipe_categories` junction table in Supabase, partitioned by `user_id` for PowerSync compatibility.

#### `CategorySource` ABC (Pluggable Taxonomy)
- New abstract base class `recipeparser.io.category_sources.base.CategorySource` with a single `load() -> MultipolarGrid` method.
- Three built-in implementations:
  - `YamlCategorySource` — loads axes + tags from a local `categories.yaml` file (default for CLI/GUI)
  - `PaprikaDbCategorySource` — reads live taxonomy from Paprika 3's SQLite database
  - `SupabaseCategorySource` — fetches the authenticated user's category tree from Supabase (used by the API adapter)
- The engine accepts any `CategorySource` implementation — new sources can be added without touching core logic.

#### Layered Architecture (`recipeparser/core/` + `recipeparser/io/`)
- **`recipeparser/core/engine.py`** — pure `RecipeEngine` orchestrator with zero I/O; accepts reader, writer, and category source as injected dependencies.
- **`recipeparser/core/fsm.py`** — `ExtractionFSM` state machine (externalized, observable); fires callbacks on every state transition for adapter-level progress reporting.
- **`recipeparser/core/providers/`** — `LLMProvider` and `EmbeddingProvider` ABCs with a `GeminiProvider` implementation; swappable without touching the engine.
- **`recipeparser/io/readers/`** — `EpubReader`, `PdfReader`, `UrlReader`, `PaprikaReader` (source adapters).
- **`recipeparser/io/writers/`** — `SupabaseWriter`, `CayenneZipWriter`, `PaprikaZipWriter` (output adapters).
- **`recipeparser/adapters/`** — thin CLI, GUI, and API wrappers that wire readers/writers/sources to the engine.

#### Fire-and-Forget Job API (`recipeparser/adapters/api.py`)
- `POST /jobs` — accepts `{ url?, text?, uom_system?, measure_preference? }`, enqueues a background worker, returns `202 { "job_id": "uuid" }` immediately.
- `GET /jobs/{job_id}` — returns current job status: `pending | running | done | error`, FSM stage, `progress_pct`, `recipe_count`, and `error_message`.
- Job state is written to the `ingestion_jobs` table in Supabase; PowerSync syncs it to the mobile app in real time — zero polling from the client.
- `.env` is excluded from the Docker image (`.dockerignore` updated); `DISABLE_AUTH=1` environment variable added for CI test jobs.

#### Live End-to-End Test Suites
- Three standalone live E2E scripts (excluded from standard `pytest` run; require a running Docker server):
  - `tests/live_api_test.py` — exercises `POST /jobs` + `GET /jobs/{id}` against a live container
  - `tests/live_cli_test.py` — runs the CLI adapter end-to-end with a real Gemini API call
  - `tests/live_gui_test.py` — drives the GUI adapter headlessly through a full parse run
- `pyproject.toml` updated: `python_files = ["test_*.py"]` ensures `live_*` scripts are never picked up by the standard test runner.

### 🔧 Improvements

- **`toc.py` bare `Link` crash fixed** — `toc.py` now handles EPUB `Link` nodes that have no `title` attribute without raising `AttributeError`.
- **Docker `.env` exclusion** — `.dockerignore` updated to prevent `.env` from being baked into the image; secrets are injected at runtime via environment variables.
- **`DISABLE_AUTH` CI flag** — GitHub Actions CI test job sets `DISABLE_AUTH=1` so the containerised API accepts unauthenticated requests during automated testing without requiring a live Supabase JWT secret.

### 🧪 Testing

- **384 tests, 0 failures** (up from 356 in v3.0.0)
- New test coverage:
  - Multipolar grid schema generation and zero-tag validation
  - `CategorySource` ABC implementations (YAML, Paprika DB, Supabase)
  - Fire-and-forget job API (`POST /jobs`, `GET /jobs/{id}`, background worker lifecycle)
  - `RecipeEngine` with injected mock dependencies (pure unit tests, zero I/O)
  - `ExtractionFSM` state transition invariants
- **10/10 live E2E tests passing** against a running Docker container (API, CLI, GUI adapters)

### 📦 Architecture Summary

```
recipeparser/
├── core/
│   ├── engine.py          ← RecipeEngine orchestrator (pure — no I/O)
│   ├── fsm.py             ← ExtractionFSM state machine
│   └── providers/         ← LLMProvider + EmbeddingProvider ABCs + GeminiProvider
├── io/
│   ├── readers/           ← EpubReader, PdfReader, UrlReader, PaprikaReader
│   ├── writers/           ← SupabaseWriter, CayenneZipWriter, PaprikaZipWriter
│   └── category_sources/  ← CategorySource ABC + YAML / PaprikaDB / Supabase impls
└── adapters/              ← CLI, GUI, API thin wrappers
```

---

## [3.0.0] — 2026-03-12

### ✨ New Features

#### Cayenne Ingestion API (`recipeparser/api.py`)
- New **FastAPI service** exposing two endpoints designed for the Project Cayenne mobile app:
  - `POST /ingest` — full 3-step pipeline: extract recipes from raw text or PDF → refine into structured Cayenne schema → embed with `text-embedding-004`
  - `POST /embed` — standalone query vectorisation for semantic search
- **Supabase JWT authentication** (HS256 via PyJWT) on all endpoints; unauthenticated requests are rejected with `401`
- URL ingestion reserved (`400 Not Yet Implemented`) — groundwork laid for Phase 2

#### Cayenne Refinement Pass (`recipeparser/gemini.py`)
- New `refine_recipe_for_cayenne()` function powered by **Gemini 2.5 Flash** (upgraded from 2.0 Flash for native thinking support)
- Produces fully structured `CayenneRecipe` output:
  - `StructuredIngredient` list with `id`, `amount`, `unit`, `name`, `fallback_string`, `converted_amount`, `converted_unit`, `is_ai_converted`
  - `TokenizedDirection` list using **Fat Token** format (`{{ing_01|fallback text}}`) — ingredient references embedded directly in direction text for deterministic math-scaling
  - AI-powered Volume-to-Weight conversion flagged with `is_ai_converted` for UI transparency
- New `get_embeddings()` using `text-embedding-004` (1536-dimensional vectors, compatible with `pgvector` / `sqlite-vec`)

#### Pipeline Resumability (`recipeparser/pipeline.py`)
- **Checkpoint persistence** — pipeline state (completed segment indices) saved to `<output_dir>/.recipeparser_checkpoints/<book_hash>.json` after each segment; automatically resumed on re-run of the same book
- **Cooperative pause/resume** — `PipelineController.check_pause_point()` called between segments; orchestrator-level pause guard handles the race condition where a worker transitions `PAUSING → PAUSED` before the orchestrator checks
- **FSM correctness fix** — `transition("done")` now called at end of `process_epub` so the controller correctly reaches `IDLE` on successful completion
- **Rate-limit auto-pause** — `PipelineController` tracks RPM consumption and automatically pauses + resumes when the Gemini free-tier window resets

### 🔧 Improvements

- **Gemini 2.5 Flash** used for the refinement pass (was 2.0 Flash); native thinking mode improves structured output accuracy
- **Docker smoke test** (`tests/smoke_test_docker.py`) added to CI; validates the containerised API starts and responds correctly
- **Dockerfile dependencies** updated to match `requirements.txt` (FastAPI, Uvicorn, HTTPx, PyJWT)

### 🧪 Testing

- **356 tests, 0 failures** (up from 350 in v2.2.0)
- New test modules:
  - `tests/test_api.py` — 43 tests covering `/ingest` and `/embed` endpoints, auth, error paths, schema validation, and UOM passthrough
  - `tests/test_gemini_cayenne.py` — 4 tests for `get_embeddings` and `refine_recipe_for_cayenne`
  - `tests/test_gui.py` — 6 tests for `_parse_run_config` logic (free-tier / paid-tier concurrency rules)
  - `tests/test_pipeline_resumability.py` — 3 integration tests: checkpoint save/load, cancel, and pause/resume
- **Headless GUI test support** — `conftest.py` now injects lightweight `tkinter` / `customtkinter` stubs into `sys.modules` when the C extension is unavailable (e.g. PlatformIO's embedded Python), allowing GUI logic tests to run in any environment without a display

### 🔒 Security

- API key (`GOOGLE_API_KEY`) never exposed in responses or logs
- Supabase JWT secret validated server-side; all ingestion requests require a valid bearer token

### 📦 Dependencies Added

| Package | Version | Purpose |
|---|---|---|
| `fastapi` | ≥ 0.115.0 | Cayenne Ingestion API |
| `uvicorn` | ≥ 0.30.0 | ASGI server for FastAPI |
| `httpx` | ≥ 0.27.0 | Async HTTP client (test client) |
| `PyJWT` | ≥ 2.8.0 | Supabase JWT verification |

---

## [2.2.0] — 2026-03-08

### ✨ New Features

- **Folder processing** (`recipeparser folder <dir>`) — batch-process all EPUBs and PDFs in a directory
- **`PipelineController` FSM** — Finite State Machine wrapping the pipeline with states `IDLE → RUNNING → PAUSING → PAUSED → RESUMING → RUNNING → DONE`; GUI Pause/Resume/Cancel buttons wired to FSM transitions
- **Rate-limit auto-pause** — when RPM budget is exhausted, pipeline automatically pauses and resumes after the Gemini rate-limit window resets (no manual intervention required)
- **`recategorize` command** — re-run AI categorisation on an existing `.paprikarecipes` export without re-parsing; produces a new archive with updated categories
- **Export merge** (`recipeparser merge`) — deduplicate and merge multiple `.paprikarecipes` archives into one; accent- and case-insensitive deduplication

### 🔧 Improvements

- `PipelineController` checkpoint subdir renamed to `.recipeparser_checkpoints` (hidden directory)
- GUI concurrency spinner disabled when free-tier checkbox is active
- CLI `--concurrency` clamped to 1–10; `--rpm` passed through to rate limiter

### 🧪 Testing

- 350 tests, 0 failures
- New: `test_pipeline_controller.py` (561 lines), `test_merge_exports.py`, `test_recategorize.py`, `test_cli.py` expansions

---

## [2.1.0] — 2026-02-xx

### ✨ New Features

- **PDF support** — text-based PDFs extracted via PyMuPDF; scanned PDFs fall back to Gemini Vision OCR (page-by-page)
- **TOC extraction** — programmatic EPUB/PDF table of contents used to segment books by recipe title; AI TOC classification fallback when no programmatic TOC is available
- **Recon report** — post-run reconciliation compares TOC entries against extracted recipe names; highlights missed or extra recipes
- **Run summary** — printed at end of each run: total segments, extracted recipes, skipped segments, elapsed time

---

## [2.0.x] — 2026-01-xx

### 2.0.6
- RPM rate limit (`--rpm`) and concurrency cap (`--concurrency`) CLI flags
- Free-tier GUI checkbox (5 req/min, concurrency=1)

### 2.0.5
- First fully-tested 4-job CI pipeline: test → build → smoke-test → release
- GitHub Actions builds Windows installer automatically on `v*` tag push

### 2.0.4
- GitHub Actions automated installer build

### 2.0.3
- Build requires python.org Python (tkinter bundled)

### 2.0.2
- Fix customtkinter packaging for PyInstaller

### 2.0.1
- User data stored in writable paths (`%APPDATA%` / `~/.local/share`)
- Minimal default `categories.yaml` shipped with installer

### 2.0.0
- **Paprika DB category sync** — `recipeparser --sync-categories` reads live taxonomy from Paprika 3's SQLite database
- GUI Categories tab with two-panel editor (parent / subcategory)
- CLI `--sync-categories` flag

---

## [0.2.0] — 2025-12-xx

- CustomTkinter GUI with Parse tab, log panel, progress bar, Pause/Cancel controls
- Windows installer (Inno Setup + PyInstaller)

---

## [0.1.0] — 2025-11-xx

- Initial working implementation: EPUB → Paprika 3 recipe export
- Parallel extraction with `ThreadPoolExecutor`
- Category taxonomy via `categories.yaml`
- Hero image injection into Paprika export
- Calibre folder path support
