# Adversarial design review — full detail

Spec: `docs/superpowers/specs/2026-12-29-social-post-links-design.md` @ `3b857edfdca2279e8de1a6a4a71dddf8ea7797d8`
Kinds: feature
Outcome: **BLOCKED**
BLOCKED on 5 claim verdicts; no blocking finding
Claims: 32 · Reviewers: 4 · Converged: 4

## Blocking reasons

- load-bearing claim C12 (mandate) is UNPROVEN: The Quota and cancel half holds. The doctrine requires every handler that would catch JobCancelledError or DailyQuotaExhaustedError to 'let it through: re-raise', and the spec's handler does so, in the pattern pipeline.py:761 already uses. The Fail loud half is not established by that mechanism. That section says 'Failures must not disappear' and bans an 'except Exception:' that swallows the error 'unless it is exempted with a reason'. Re-raising two exception types does not address the errors the handler keeps. For the linked page the spec says only 'it is tried once more, then rule 7 applies'. Rule 7 has two outcomes, page could not be read, or read but held no recipe or another dish, and neither describes an AI extraction that failed. If the post is partial, it is imported with no mention of the failure. The spec states no log line, no exemption reason and no choice of sentence, so it does not say enough to show Fail loud is met.
- load-bearing claim C19 (shape_fit) is UNPROVEN: Searched for callers of extract(), chunk_language, checking_convention and present_recipes under core and io: one caller of extract() exists, _process_chunk. The two functions would be reused, but the extraction path is their composition at pipeline.py:661-685: settle the chunk's language, pick the checking convention, pass plain_text_mode and the limiter, collect the rewritten and translated skip reasons, then present_recipes. The spec has the read do the same from 'the same text and language the pipeline would use' and names no shared helper, so 'no second extraction path' is not established.
- load-bearing claim C20 (shape_fit) is REFUTED: Searched by behaviour (unicodedata.normalize, combining, casefold, singular, common-word sets, name and title comparison). Existing shapes do compare recipe names or titles. variations._words folds with NFKD, drops accents and removes a common-word set, and candidates() scores titles by the words they share with a text, which is close to rule 4.3 and to rule 6's filler. pipeline._meta_for compares a page's recipe name with an extracted title through normalised_text. paprika_zip._normalise_recipe_name compares names for de-duplication. Plural folding exists as unit_kinds.singular and measure_facts.key_singular. NFKD and NFKC already fold compatibility characters such as styled letters, which recipe_words.fold (NFD, recipe_words.py:92) does not.
- load-bearing claim C21 (shape_fit) is UNPROVEN: Searched for redirect, location, allow_redirects and urljoin. Two hand-written guarded hop loops already exist: resolve_share_link (share.google only, stops at the first non-Google host, no page proxy and no watchdog) and _page_get (any host, but it reads the body). Neither follows an arbitrary link and answers only its final address. The spec names neither and does not say which is extended, so a third loop is not ruled out. page_get's response.url already carries the final address (used at url.py:891), so an extension without a fork is possible.
- load-bearing claim C28 (implementability) is UNPROVEN: TikTok: shown, the caption is read from the page's JSON. Pinterest: the read step fetches the pin's HTML, but fetch_page_meta discards it and returns a PageMeta, which has no field for pinterestapp:source or og:see_also. The generic _HeadReader does collect every meta tag, so the hook is one new PageMeta field away, but it is not there. Instagram, Facebook and YouTube: UrlReader returns Jina's raw text, so a Title: line reaches the read, but nothing in the repository (code, test or fixture) shows that this line holds the whole caption with its addresses and no comments, or shows YouTube's likes/views/date block, '...more' or repeated title. The spec says the saved texts are kept out of the repository, so I could not corroborate the layouts. When Jina fails, _read_directly returns text with no Title: line at all, which the spec's 'no link' rule covers.

## Absorptions

- PARTIAL_OVERLAP: 'Read-time extraction in recipeparser/adapters/post_follow.py' shares responsibility 'Turn one text into the recipes it really holds, with skip reasons' with recipeparser/core/pipeline.py:661 — Extract one core function that takes a chunk, client, base language and limiter and returns the kept recipes, the skip reasons and the count found. chunk_language, checking_convention, extract and present_recipes collapse into it; _process_chunk and post_follow both call it, and its result is what the new Chunk field carries. Retry policy, link choice and stage reporting stay with the callers.
- PARTIAL_OVERLAP: 'Rule 6 and rule 4.3 word comparison in recipeparser/core/post_recipe.py' shares responsibility 'Fold a recipe name to its telling words and compare it with a text' with recipeparser/core/variations.py:105 — Name one 'telling words of a title' function in recipe_words.py: compatibility fold, accents dropped, filler set passed in, optional singular from unit_kinds. post_recipe consumes it. variations._words can become a second consumer only with its four-letter minimum and word set as parameters, because its docstring says any change to its scoring needs a new trial; otherwise record in the spec why it stays separate.
- SUBSUMED: 'Plural folding in recipeparser/core/post_recipe.py' shares responsibility 'Reduce a word to its singular' with recipeparser/core/unit_kinds.py:54 — Use unit_kinds.singular, or measure_facts.key_singular where '-ches' and '-ss' words matter, instead of writing another plural rule. If other languages' plurals need more, extend one of these.
- PARTIAL_OVERLAP: 'Redirect following before the read (rule 4)' shares responsibility "Follow a link's redirects by hand, checking every hop, and answer the page's own address" with recipeparser/io/readers/guarded_fetch.py:160 — One 'final address' function in guarded_fetch.py built on the hop loop at guarded_fetch.py:262, so it has the proxy, the watchdog and the peer check. resolve_share_link becomes that function with a stop condition (the first host that is not Google's), and post_follow calls it with none.
- PARTIAL_OVERLAP: 'Rule 1 and rule 3 host lists in recipeparser/core/post_links.py' shares responsibility 'Decide whether an address is on a social or video site' with recipeparser/adapters/ai_search/find.py:31 — Move the social and video host set and the host-or-subdomain test (site_of) into core, using citation.host_of; find.py, tiktok.is_tiktok and post_links consume it. Link-in-bio and shop hosts, short addresses and each platform's text layout stay in post_links.
- PARTIAL_OVERLAP: "'The same address twice counts once' in recipeparser/core/post_links.py" shares responsibility 'Decide whether two addresses are one page' with recipeparser/adapters/ai_search/look.py:153 — Compare by one existing rule: citation.clean_source_url in core already drops fragments and tracking parameters, and look.fetch_key keeps the query. State which is used, and move the key to core if clean_source_url is not enough.
- BOUNDARY_CUT: "Rule 8's choice of video, settled in the read" shares responsibility "Decide which recipe a page's one video belongs to" with recipeparser/core/pipeline.py:796 — Keep one owner: let the carried extraction state how many recipes the page held, so _meta_for still decides with the true count, or have the read call the same function. Only 'keep the YouTube post's own video when the page names none' is new.
- PARTIAL_OVERLAP: "Rule 9's Instagram login page check" shares responsibility 'Recognise a page that is a wall and not the content, and read it again' with recipeparser/io/readers/url.py:146 — Put the detector beside looks_like_bot_challenge and let UrlReader's existing 'read again, past Jina's stored copy' step (_read_short_page_again) take 'short or a login page' as its condition. The paste-the-caption error follows _read_tiktok's, which is a UrlFetchError and records no refusal.
- PARTIAL_OVERLAP: "Recording a linked site's refusal" shares responsibility 'Write or clear a host in the shared refusal record' with recipeparser/adapters/ingest_jobs.py:451 — Keep note_refusal the only writer and have the read report the hosts it met (refused, and read successfully) to run, as pictures_lost already does for lost pictures.

## Converged findings

- [3 reviewers: refuter, sweeper, hardening] The TikTok text starts with 'By <author>', so the post's title and the author's words would be the author's name
  - evidence: `recipeparser/io/readers/tiktok.py:43`
- [2 reviewers: sweeper, hardening] The Instagram login page's second read may return Jina's stored copy, and how the page is recognised is unstated
  - evidence: `recipeparser/io/readers/url.py:72`
- [2 reviewers: sweeper, hardening] The pin's source address is not kept by PageMeta, so the read cannot see it
  - evidence: `recipeparser/io/readers/url.py:110`
- [2 reviewers: compliance, hardening] A linked page whose extraction fails is hidden: neither sentence of rule 7 is true of it, and a partial post says nothing
  - evidence: `recipeparser/adapters/ingest_jobs.py:600`

## refuter

### Claim verdicts

#### C1 — SURVIVED
- evidence: `recipeparser/adapters/page_fetch.py:99, recipeparser/adapters/page_fetch.py:103, recipeparser/io/readers/_markdown_links.py:44, recipeparser/adapters/ingest_jobs.py:379`
- reasoning: html_to_text replaces every Markdown inline link with its label alone (page_fetch.py:99 through replace_links), so the target is lost, and ingest_jobs.py:379 passes only that result on as the chunk text. Qualification: a bare address in the text is not dropped, but line 103 strips every underscore and asterisk, so it can come out corrupted. The conclusion, take links before this runs, therefore holds for both forms.

#### C2 — SURVIVED
- evidence: `cy:supabase/migrations/20261223120000_recipe_source_integrity.sql:391, supabase/ci-assertions.sql:828, supabase/README.md:688`
- reasoning: recipes_guard_language raises 'recipes.source_url is set once and never changed' whenever a non-null source_url would change, including to null. A search of the Cayenne supabase folder found no later migration redefining the function. ci-assertions.sql:816-829 pins the refusal for both authenticated and service_role. Only an owner disabling the trigger gets round it (README.md:707), so a cook's remedy for a wrong source is deletion.

#### C3 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:739, recipeparser/io/readers/tiktok.py:28, tests/unit/readers/test_url_tiktok.py:46`
- reasoning: UrlReader.read sends every tiktok.com host, vm.tiktok.com included, to _read_tiktok, which returns post_text of the page's own JSON. Jina is never asked. The read step receives that text as fetched.text. The text is not the caption alone: tiktok.py:43 puts 'By <nickname>' and a blank line before it (see unanchored finding).

#### C4 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:108, recipeparser/adapters/ingest_jobs.py:644, tests/test_api.py:1707, tests/unit/test_refusing_hosts.py:275`
- reasoning: job_error_reason returns site_blocked with the host only for SiteRefusedError, and run's error path records exc.host as refusing for the same type. The cited job_error_message is what decides the wording: a plain UrlFetchError would be prefixed with the submitted address (lines 95-97), and only the listed classes are shown whole. In Cayenne, jobNotice.ts replaces the sentence with the blocked-site notice when the code is site_blocked. So a sentence shown whole with no reason does need another listed class.

#### C5 — SURVIVED
- evidence: `recipeparser/io/readers/image.py:99, recipeparser/adapters/ingest_jobs.py:425, recipeparser/adapters/ingest_jobs.py:512`
- reasoning: ImageReader.read calls extract_text_from_images, a Gemini call, and _read_file runs that reader inside the job's read. run wraps the read in usage attribution, the job signal and the quota wait, so an AI call there is already accounted for. The URL read also makes model calls already, through the food check at ingest_jobs.py:351-359.

#### C6 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:357, recipeparser/adapters/ingest_jobs.py:379, recipeparser/adapters/ingest_jobs.py:519, recipeparser/core/pipeline.py:667`
- reasoning: The read uploads the page picture (line 357), then reduces the Markdown to text (line 379) and builds the chunk. run awaits the read at line 519 before it constructs the pipeline at line 562, and EXTRACT sees only chunk.text. The stored picture and lost Markdown link targets are confirmed. 'Gone' is too strong for bare addresses, which survive with underscores stripped, but YouTube link targets and the pin's meta tag are not available to the pipeline, and the picture point stands alone.

#### C7 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:588, recipeparser/core/pipeline.py:680, tests/unit/test_refusing_hosts.py:325`
- reasoning: The short-page ending is decided from url_host, the sink's recipe and skip counts and chunk.text only. None of these depends on whether the extraction was made in the read or in the pipeline, so a chunk that keeps its text and also carries a ready extraction ends the same way. present_recipes and the skip reasons also run after extraction, on the same text. The spec says a post without a link is not extracted in the read, so its chunk is unchanged. The condition is that _process_chunk substitutes the whole Extraction, including rewritten and translated, because those feed skipped_count.

#### C8 — UNPROVEN
- evidence: `Read recipeparser/io/readers/url.py:142, recipeparser/io/readers/url.py:166, recipeparser/io/readers/url.py:91 and docs/superpowers/specs/2026-12-29-social-post-links-posts.md:7; searched the repository for 'instagram' and 'login page'`
- reasoning: From the code, a page titled as an Instagram login matches none of the challenge or wall titles. But whether it escapes the refusal-status and short-page checks depends on the saved page's Warning header and on its length against 600 characters, and that page is not in the repository. Post 0's note confirms only that the login page was shown.

#### C9 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:910, recipeparser/core/pipeline.py:991, config/architecture/ARCHITECTURE.md:63`
- reasoning: wc -l gave 910 and 991, and reading both files to the end agrees. ARCHITECTURE.md says no unrecorded module may cross 1,000 lines.

#### C10 — UNPROVEN
- evidence: `Counted docs/superpowers/specs/2026-12-29-social-post-links-posts.md:7 to docs/superpowers/specs/2026-12-29-social-post-links-posts.md:46`
- reasoning: The posts file supports 12 posts with an expected linked recipe. It holds no post titles, author text or extracted dish names, so neither the 12 of 12, the 0 of 212 nor the 27 for half the words can be recomputed. The file does not say how the 212 pairings were formed.

#### C11 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:636, recipeparser/adapters/ingest_jobs.py:110, recipeparser/adapters/ingest_api.py:47, supabase/migrations/008_profiles_and_constraints.sql:97, cayenne-web/src/lib/features/import/jobNotice.ts:162`
- reasoning: A failure raised in the read already writes status error, stage ERROR and error_message, with error_reason left null for any type but SiteRefusedError. error_message is an unconstrained text column, and the app shows it as the notice's detail when there is no reason. The request needs no new field, since the job is still submitted by url. The read reports no stage of its own today, so the added work needs none.

### Unanchored findings

- **important**: For TikTok the read step's text starts with 'By <nickname>' and a blank line, so rule 4's title ('a caption's first line') would be the byline if taken from that text, and the nickname would count as author text that can vouch for a dish name in rule 6; the spec does not say the byline must be removed.
  - evidence: `recipeparser/io/readers/tiktok.py:43`
- **advisory**: The Why section says 23 of the 40 posts held no complete recipe, but the posts file lists 14 marked 'own recipe' and 26 that are not (12 linked, 12 none, 2 partial), so the headline count and the population behind the 212 pairings do not match the committed evidence.
  - evidence: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:7`
- **advisory**: The statement that html_to_text drops addresses is true only of Markdown link targets; a bare address stays in the text with its underscores and asterisks removed, so any code that reads addresses from the cleaned text would get a plausible but broken address rather than none.
  - evidence: `recipeparser/adapters/page_fetch.py:103`
- **advisory**: Rule 7 fails the job when the post 'gives nothing', but a post whose recipe EXTRACT dropped as rewritten or translated ends today as done with a named skip; the spec does not say whether that skip reason is kept or replaced by the new sentence, and an error raised in the read happens before the sink exists, so it would be lost.
  - evidence: `recipeparser/adapters/ingest_jobs.py:636`

### Looked for but did not find

- A Cayenne migration after 20261223120000 that redefines or drops recipes_guard_language
- Any Instagram login-page check in recipeparser/, or a saved login page in the repository
- Any branch in the job's ending that depends on where the extraction was made
- A length or format constraint on ingestion_jobs.error_message in Cayenne's migrations
- An error_reason code other than site_blocked in ingest_jobs.py or in the Cayenne client's parseErrorReason
- Post titles, extracted dish names or pairing data for the 212-pair trial in the posts file
- A path by which UrlReader sends a TikTok address to Jina

## compliance

### Claim verdicts

#### C12 — UNPROVEN
- evidence: `config/architecture/ARCHITECTURE.md:35, config/architecture/ARCHITECTURE.md:78, docs/superpowers/specs/2026-12-29-social-post-links-design.md:124, docs/superpowers/specs/2026-12-29-social-post-links-design.md:90, recipeparser/core/pipeline.py:761`
- reasoning: The Quota and cancel half holds. The doctrine requires every handler that would catch JobCancelledError or DailyQuotaExhaustedError to 'let it through: re-raise', and the spec's handler does so, in the pattern pipeline.py:761 already uses. The Fail loud half is not established by that mechanism. That section says 'Failures must not disappear' and bans an 'except Exception:' that swallows the error 'unless it is exempted with a reason'. Re-raising two exception types does not address the errors the handler keeps. For the linked page the spec says only 'it is tried once more, then rule 7 applies'. Rule 7 has two outcomes, page could not be read, or read but held no recipe or another dish, and neither describes an AI extraction that failed. If the post is partial, it is imported with no mention of the failure. The spec states no log line, no exemption reason and no choice of sentence, so it does not say enough to show Fail loud is met.

#### C13 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:54, config/architecture/mandates.yml:96, config/architecture/fail_loud_ratchet.json:23, docs/superpowers/specs/2026-12-29-social-post-links-design.md:126`
- reasoning: The doctrine says: 'A change that adds a broad handler on purpose raises that file's count in the baseline itself, so the rise is visible in review.' The spec enters its one handler in the baseline. The baseline is a per-file map with no entry for the new module, so adding one is the sanctioned route. The per-line exemption marker is a separate rule, reported below.

#### C14 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:173, recipeparser/core/ruff.toml:11, recipeparser/core/citation.py:90, recipeparser/core/recipe_words.py:90, docs/superpowers/specs/2026-12-29-social-post-links-design.md:112`
- reasoning: The doctrine says core/ 'must never import from recipeparser/io/ or recipeparser/adapters/' and that adapters may import from both. The spec puts the two pure modules in core/ and the step runner in adapters/. The helpers it names for reuse in them (citation.host_of, recipe_words.fold, words_in) are already in core/, and ruff's TID251 ban covers the new files. The placement holds only if the inputs that live in io/ are handed in as values; see the advisory finding on rules 2 and 4.

#### C15 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:193, recipeparser/core/stages/extract.py:57, recipeparser/adapters/ingest_jobs.py:322, docs/superpowers/specs/2026-12-29-social-post-links-design.md:141`
- reasoning: The doctrine says: 'Every other module takes the client it is given and never imports the SDK.' The read step already holds a client (ingest_jobs.py:322), and extract() takes that client as an argument, so post_follow.py can run both extractions without importing google.genai. The two core modules are pure and call no model.

#### C16 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:63, config/architecture/detectors/module_size.py:62, recipeparser/core/pipeline.py:991, recipeparser/core/pipeline.py:667, recipeparser/io/readers/url.py:910`
- reasoning: The doctrine says 'no other module may cross 1,000', and the guard reports only lines > limit. I confirmed the counts: pipeline.py ends at line 991 and url.py at 910. The pipeline change is one conditional around the single extract() call at pipeline.py:667, which fits in the 9 lines left. url.py has 90 lines left, and the new logic goes to new modules.

#### C17 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:214, recipeparser/adapters/ingest_jobs.py:506, recipeparser/adapters/ingest_jobs.py:519, recipeparser/core/pipeline.py:319, recipeparser/adapters/ingest_jobs.py:632`
- reasoning: The doctrine says a run's status changes only through PipelineController.transition(). The read is awaited at ingest_jobs.py:519, before RecipePipeline.run() fires transition('start') at pipeline.py:319. An exception raised in the read reaches the existing handler, which calls transition('error') and writes the row's error through finalize. The new jobs that end as errors therefore use the existing writer, and the design adds no status write.

### Unanchored findings

- **important**: When the AI extraction of the linked page fails twice, the spec sends it to rule 7, whose two sentences say either that the page could not be read or that no recipe for this dish was found there; both are untrue of an AI failure, and a partial post is imported with no sign of it, so the failure disappears against Fail loud.
  - evidence: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:125`
- **advisory**: The spec names the ratchet entry for its broad handler but not the '# fail-loud.bare-except-ok: <reason>' marker, which fail-loud.bare-except (BLOCK) requires on the except line; the doctrine says marker and baseline each satisfy a different rule.
  - evidence: `config/architecture/ARCHITECTURE.md:53`
- **advisory**: post_links.py is described as pure and covering rules 1 to 4, but rule 4 follows redirects through the guarded fetch, and the TikTok caption reader and page meta-tag parser that rule 2 relies on live in io/readers, which core/ may not import; the spec should say post_follow.py does these and passes in values.
  - evidence: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:112`
- **advisory**: The new Chunk field would carry an extraction, but core/models.py states it imports only from stdlib, recipeparser.models and core.citation, and importing Extraction from core/stages/extract.py at runtime would be circular because extract.py imports core/language.py, which imports core/models.py; the spec does not say what type the field has.
  - evidence: `recipeparser/core/models.py:7`
- **advisory**: The spec names Cross-repository rules as governing but does not follow them: it cites Cayenne's AGENTS.md, INGESTION_API.md and UI standard without the cy: prefix and quotes none of the rules it relies on.
  - evidence: `config/architecture/ARCHITECTURE.md:226`
- **advisory**: The spec defers the label for the automatic choice as not needed for release, while Cayenne's S15 says the thing 'carries a short provenance label saying why' and that the rule 'binds every later automatic decision too'; the deferral needs an explicit owner decision or a filed item.
  - evidence: `cy:SpecificationDocumentation/UI_UX_INTERACTION_STANDARD.md:646`

### Looked for but did not find

- GEMINI.md Development Conventions, configuration: the spec puts the numbers of rules 5 and 6 in recipeparser/config.py, as required
- GEMINI.md Development Conventions, rate limits: the read's calls take slots from GlobalRateLimiter, and extract() accepts the limiter
- GEMINI.md Development Conventions, error handling: the new failure has its own class in recipeparser/exceptions.py
- No shims: the optional Chunk field is a typed optional with a live producer and consumer, not a bridge for an old shape
- Measure facts: no measure field is named, no unit size is held, and no new question about a food's weight is asked
- POSIX paths and Build artifacts: the design persists no path and commits no generated tree
- One clock: the design creates no datetime
- Class cohesion: the link rules, recipe rules and step runner are separate modules, and no class gains a second duty
- Root ARCHITECTURE.md section 12, Ingestion Job Status: columns and stages are unchanged, and errors go through the existing finalize

### Unstated mandates

- ARCHITECTURE.md section 2, Module Map: it says 'A pull request that adds, moves or deletes a module changes this map'. The design adds post_links.py, post_recipe.py and post_follow.py, and the spec does not mention the map
- ARCHITECTURE.md section 10, Adapter Contracts (named as a high-frequency miss), with section 7, Input Readers: these describe the read as turning a source into chunks and a URL as one page. The design makes the read run up to two AI extractions and fetch a second page, and the spec does not name either section or plan to update them

## sweeper

### Claim verdicts

#### C18 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:341, recipeparser/adapters/page_fetch.py:300, recipeparser/io/readers/url.py:690`
- reasoning: Searched for every page GET (requests.get, page_get, httpx, r.jina.ai, UrlReader, fetch_page_html, fetch_page_meta). The import reads a page at one place, UrlReader.read followed by fetch_page_meta, and both take any address, so the linked page can go through them unchanged. The claim holds for the linked page only. The pin's source address and the fresh re-read of an Instagram login page need things these two do not offer today; both are filed as findings.

#### C19 — UNPROVEN
- evidence: `recipeparser/core/pipeline.py:661, recipeparser/core/stages/extract.py:57, recipeparser/core/present_recipes.py:33`
- reasoning: Searched for callers of extract(), chunk_language, checking_convention and present_recipes under core and io: one caller of extract() exists, _process_chunk. The two functions would be reused, but the extraction path is their composition at pipeline.py:661-685: settle the chunk's language, pick the checking convention, pass plain_text_mode and the limiter, collect the rewritten and translated skip reasons, then present_recipes. The spec has the read do the same from 'the same text and language the pipeline would use' and names no shared helper, so 'no second extraction path' is not established.

#### C20 — REFUTED
- evidence: `recipeparser/core/variations.py:105, recipeparser/core/variations.py:131, recipeparser/core/pipeline.py:800, recipeparser/io/writers/paprika_zip.py:157, recipeparser/core/unit_kinds.py:54`
- reasoning: Searched by behaviour (unicodedata.normalize, combining, casefold, singular, common-word sets, name and title comparison). Existing shapes do compare recipe names or titles. variations._words folds with NFKD, drops accents and removes a common-word set, and candidates() scores titles by the words they share with a text, which is close to rule 4.3 and to rule 6's filler. pipeline._meta_for compares a page's recipe name with an extracted title through normalised_text. paprika_zip._normalise_recipe_name compares names for de-duplication. Plural folding exists as unit_kinds.singular and measure_facts.key_singular. NFKD and NFKC already fold compatibility characters such as styled letters, which recipe_words.fold (NFD, recipe_words.py:92) does not.

#### C21 — UNPROVEN
- evidence: `recipeparser/io/readers/guarded_fetch.py:160, recipeparser/io/readers/guarded_fetch.py:262`
- reasoning: Searched for redirect, location, allow_redirects and urljoin. Two hand-written guarded hop loops already exist: resolve_share_link (share.google only, stops at the first non-Google host, no page proxy and no watchdog) and _page_get (any host, but it reads the body). Neither follows an arbitrary link and answers only its final address. The spec names neither and does not say which is extended, so a third loop is not ruled out. page_get's response.url already carries the final address (used at url.py:891), so an extension without a fork is possible.

#### C22 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:331, recipeparser/core/present_recipes.py:53, recipeparser/core/variations.py:60`
- reasoning: Searched for ingredient and step counts, has_ingredients, whole, complete, incomplete and MIN_ thresholds. is_whole_recipe and declares_whole_recipe do judge JSON-LD nodes. The claim's list omits present_recipes._has_content, which does judge an extraction, and variations.has_ingredients, which judges a stored row; both ask only whether any line exists. No existing test counts ingredients, amounts and method length, so the responsibility is new.

### Unanchored findings

- **important**: Rule 9's second read may return the same login page: Jina answers a recent address from its stored copy, and the only fresh read is UrlReader's private _read_via_jina(fresh=True), used only for short pages. Rule 9 is also assigned to none of the three new modules, so where the login page is recognised is unstated.
  - evidence: `recipeparser/io/readers/url.py:72, recipeparser/io/readers/url.py:793, recipeparser/io/readers/url.py:837`
- **important**: Rule 3's social and video hosts already exist as VIDEO_SOCIAL_HOSTS with site_of in the AI search adapter, and TikTok's host in is_tiktok. The pure core/post_links.py may import neither adapters/ nor io/, so as written it must fork the list; the spec does not mention the existing one or propose moving it to core.
  - evidence: `recipeparser/adapters/ai_search/find.py:31, recipeparser/adapters/ai_search/look.py:202, recipeparser/io/readers/tiktok.py:22`
- **important**: The pin's source address (pinterestapp:source, og:see_also) cannot be reached through the calls the spec reuses: page_meta_from_html parses every meta tag but PageMeta keeps only picture, description, times, language, video and name. PageMeta needs a new field or the pin a second fetch and parser, and the spec states neither.
  - evidence: `recipeparser/io/readers/url.py:110, recipeparser/io/readers/url.py:470`
- **important**: Which video belongs to which recipe gets a second owner. _meta_for decides it from the number of recipes extracted, but an extraction already cut to the one best match reaches it with found == 1, and it then attaches the page's video without comparing names. The read must therefore settle it first, leaving the pipeline's rule hollow for these jobs.
  - evidence: `recipeparser/core/pipeline.py:677, recipeparser/core/pipeline.py:796`
- **important**: The read would repeat the pipeline's extraction composition (language, convention, limiter, skip reasons, present_recipes) and add its own 'tried once more' rule beside the pipeline's second pass; no shared function is named, so the two can drift and judge one text differently.
  - evidence: `recipeparser/core/pipeline.py:661, recipeparser/core/pipeline.py:810`
- **advisory**: For TikTok, 'the caption, as #332 reads it' starts with a 'By <author>' line, so rule 4's title ('a caption's first line') would be the author's name, and rule 6 would count that name among the author's words.
  - evidence: `recipeparser/io/readers/tiktok.py:43`
- **advisory**: Refusal records are written only by IngestJobs.run, from the one submitted host and from a SiteRefusedError that ends the job. A linked site's refusal that rule 7 absorbs, and the clearing of the linked host, have no channel out of the read, which returns only the client and the chunks.
  - evidence: `recipeparser/adapters/ingest_jobs.py:608, recipeparser/adapters/ingest_jobs.py:644, recipeparser/adapters/ingest_jobs.py:779`
- **advisory**: This repository's own documents say EXTRACT runs inside RecipePipeline; the design moves it into the read for some jobs but plans a documentation change only in Cayenne's INGESTION_API.md.
  - evidence: `GEMINI.md:47, ARCHITECTURE.md:219`

### Looked for but did not find

- Reading an author's own links out of a social post: instagram, facebook, pinterest, pin.it, fb.watch, youtu.be, linktr, 'link in bio' in recipeparser, scripts, docs and config
- A link-in-bio, shop or storefront host list: linktr, social, host frozensets in recipeparser
- A login-page detector for a social site: login, wall, challenge in recipeparser
- A test counting ingredients, amounts and steps of an extraction: len(ingredients), len(directions), at least three, not enough, incomplete, MIN_
- A recorded rejection of following a post's link: F-1091, 'link in post/caption/bio', second hop, social post, in this repository's markdown and in Cayenne's specs and SpecificationDocumentation

### Relationships

- PARTIAL_OVERLAP: `Read-time extraction in recipeparser/adapters/post_follow.py` — responsibility `Turn one text into the recipes it really holds, with skip reasons` — existing `recipeparser/core/pipeline.py:661`
  - resolution: Extract one core function that takes a chunk, client, base language and limiter and returns the kept recipes, the skip reasons and the count found. chunk_language, checking_convention, extract and present_recipes collapse into it; _process_chunk and post_follow both call it, and its result is what the new Chunk field carries. Retry policy, link choice and stage reporting stay with the callers.
- PARTIAL_OVERLAP: `Rule 6 and rule 4.3 word comparison in recipeparser/core/post_recipe.py` — responsibility `Fold a recipe name to its telling words and compare it with a text` — existing `recipeparser/core/variations.py:105`
  - resolution: Name one 'telling words of a title' function in recipe_words.py: compatibility fold, accents dropped, filler set passed in, optional singular from unit_kinds. post_recipe consumes it. variations._words can become a second consumer only with its four-letter minimum and word set as parameters, because its docstring says any change to its scoring needs a new trial; otherwise record in the spec why it stays separate.
- SUBSUMED: `Plural folding in recipeparser/core/post_recipe.py` — responsibility `Reduce a word to its singular` — existing `recipeparser/core/unit_kinds.py:54`
  - resolution: Use unit_kinds.singular, or measure_facts.key_singular where '-ches' and '-ss' words matter, instead of writing another plural rule. If other languages' plurals need more, extend one of these.
- PARTIAL_OVERLAP: `Redirect following before the read (rule 4)` — responsibility `Follow a link's redirects by hand, checking every hop, and answer the page's own address` — existing `recipeparser/io/readers/guarded_fetch.py:160`
  - resolution: One 'final address' function in guarded_fetch.py built on the hop loop at guarded_fetch.py:262, so it has the proxy, the watchdog and the peer check. resolve_share_link becomes that function with a stop condition (the first host that is not Google's), and post_follow calls it with none.
- PARTIAL_OVERLAP: `Rule 1 and rule 3 host lists in recipeparser/core/post_links.py` — responsibility `Decide whether an address is on a social or video site` — existing `recipeparser/adapters/ai_search/find.py:31`
  - resolution: Move the social and video host set and the host-or-subdomain test (site_of) into core, using citation.host_of; find.py, tiktok.is_tiktok and post_links consume it. Link-in-bio and shop hosts, short addresses and each platform's text layout stay in post_links.
- PARTIAL_OVERLAP: `'The same address twice counts once' in recipeparser/core/post_links.py` — responsibility `Decide whether two addresses are one page` — existing `recipeparser/adapters/ai_search/look.py:153`
  - resolution: Compare by one existing rule: citation.clean_source_url in core already drops fragments and tracking parameters, and look.fetch_key keeps the query. State which is used, and move the key to core if clean_source_url is not enough.
- BOUNDARY_CUT: `Rule 8's choice of video, settled in the read` — responsibility `Decide which recipe a page's one video belongs to` — existing `recipeparser/core/pipeline.py:796`
  - resolution: Keep one owner: let the carried extraction state how many recipes the page held, so _meta_for still decides with the true count, or have the read call the same function. Only 'keep the YouTube post's own video when the page names none' is new.
- PARTIAL_OVERLAP: `Rule 9's Instagram login page check` — responsibility `Recognise a page that is a wall and not the content, and read it again` — existing `recipeparser/io/readers/url.py:146`
  - resolution: Put the detector beside looks_like_bot_challenge and let UrlReader's existing 'read again, past Jina's stored copy' step (_read_short_page_again) take 'short or a login page' as its condition. The paste-the-caption error follows _read_tiktok's, which is a UrlFetchError and records no refusal.
- ADJACENT: `Rule 5's completeness test in recipeparser/core/post_recipe.py` — responsibility `Judge how much of a recipe is present` — existing `recipeparser/core/present_recipes.py:53`
  - resolution: None beyond naming _has_content in the spec beside the JSON-LD tests.
  - non-merge: _has_content decides whether an extracted recipe is kept at all, and one line is enough; rule 5 decides whether a kept recipe is good enough not to follow a link. Raising the first to the second would drop partial recipes that rule 7 imports as today.
- ADJACENT: `Exception class for rule 7's sentences` — responsibility `Word a failure as a whole sentence on the job row` — existing `recipeparser/adapters/ingest_jobs.py:87`
  - resolution: Add the class to the existing tuple, as the spec says.
  - non-merge: Each class in the tuple is a different cause raised by a different owner. SiteRefusedError would set error_reason and hide the sentence, and UrlFetchError is worded as a predicate after the submitted address, so neither fits.
- PARTIAL_OVERLAP: `Recording a linked site's refusal` — responsibility `Write or clear a host in the shared refusal record` — existing `recipeparser/adapters/ingest_jobs.py:451`
  - resolution: Keep note_refusal the only writer and have the read report the hosts it met (refused, and read successfully) to run, as pictures_lost already does for lost pictures.

### Two-owner counts

- Composing language, convention, extract and present_recipes for one text: 2
- Following redirects by hand with a check at each hop: 3
- Folding and comparing recipe names or titles: 4
- Reducing a word to its singular: 5
- Listing social or video site hosts: 4
- Deciding which recipe a page's video belongs to: 2
- Retrying a failed extraction because the AI was busy: 2

### Document conflicts

- `GEMINI.md:47` (contradicts): `RecipePipeline` runs each chunk through EXTRACT, REFINE, EMBED and ASSEMBLE, in parallel and under one rate limiter
- `cy:docs/superpowers/specs/2026-11-17-brave-search-turn-design.md:94` (restates): its host is a video or social site (youtube.com, tiktok.com, instagram.com, pinterest.com, facebook.com, x.com, reddit.com, and their subdomains), in a constant list in `find.py`

## hardening

### Claim verdicts

#### C23 — SURVIVED
- evidence: `recipeparser/core/models.py:235, recipeparser/core/pipeline.py:667, recipeparser/core/pipeline.py:674, recipeparser/core/models.py:21`
- reasoning: Chunk is a plain dataclass whose every field after text and input_type is optional with a default, so one more optional field changes no construction site. _process_chunk has exactly one extract() call (pipeline.py:667), and its result is a local that the later lines read as .recipes, .rewritten and .translated. A carried value can therefore replace it, but it must be the whole Extraction, not a list of recipes. The type lives in core/stages/extract.py, which imports core.language, which imports core.models, so models.py must import it under TYPE_CHECKING, as it already does for CayenneRecipe. The pipeline's second pass reuses the same chunk object, so the carried extraction survives it.

#### C24 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:379, recipeparser/adapters/ingest_jobs.py:400, recipeparser/core/pipeline.py:661, recipeparser/core/language.py:129, recipeparser/core/language.py:183, recipeparser/core/rate_limiter.py:55, recipeparser/adapters/ingest_jobs.py:512`
- reasoning: The pipeline's inputs to extract() are chunk.text, checking_convention(chunk_language(chunk), base_language), plain_text (False for InputType.URL) and GlobalRateLimiter(). In _read, html_to_text(markdown_text) is the same text, the stated language comes from the fetched chunk or page_meta (both known after fetch_page_meta), base_language is the closure's argument, and the client is made on the read's first line. GlobalRateLimiter() returns the one process instance. The read runs inside usage.attributed and job_signal.active with the quota wait installed, so attribution and cancel behave as in the pipeline.

#### C25 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:119, recipeparser/adapters/ingest_jobs.py:513, recipeparser/adapters/ingest_jobs.py:519, recipeparser/adapters/ingest_jobs.py:610`
- reasoning: run() enters job_signal.active(signal) before awaiting read(), so job_signal.checkpoint() works inside the read, and asyncio.to_thread carries the context to its threads. It raises JobCancelledError, which run() catches at line 610 with sink still None and handles as a cancel. checkpoint() also touches the activity clock the liveness loop reads.

#### C26 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:87, recipeparser/adapters/ingest_jobs.py:108, recipeparser/adapters/ingest_jobs.py:633, recipeparser/exceptions.py:131`
- reasoning: job_error_message returns str(exc) with no name prefix for the classes in its isinstance tuple, so joining that tuple is enough. job_error_reason answers only for SiteRefusedError, so any class that does not derive from it leaves error_reason None, and ended() clears the column. An exception raised in the read reaches this handler with sink None, and the row is finalized with the sentence.

#### C27 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:451, recipeparser/adapters/ingest_jobs.py:321, recipeparser/adapters/ingest_jobs.py:608, recipeparser/adapters/ingest_jobs.py:397, recipeparser/io/readers/url.py:826`
- reasoning: note_refusal(host, refused) takes any host and is a method of the object whose closure _read is, so the read can record a linked SiteRefusedError.host itself. It has to, because run() records only an exception that escapes the read (line 644) and the design swallows this one. On success run() clears only url_host, which is fixed from params['url'] before the read (line 779). The chunks are still in scope there and carry the final source_url, so the linked host can be cleared by a second call. Neither hook is wired today, but both are reachable without a signature change.

#### C28 — UNPROVEN
- evidence: `recipeparser/adapters/page_fetch.py:332, recipeparser/io/readers/url.py:109, recipeparser/io/readers/url.py:411, recipeparser/io/readers/url.py:819, recipeparser/io/readers/tiktok.py:39`
- reasoning: TikTok: shown, the caption is read from the page's JSON. Pinterest: the read step fetches the pin's HTML, but fetch_page_meta discards it and returns a PageMeta, which has no field for pinterestapp:source or og:see_also. The generic _HeadReader does collect every meta tag, so the hook is one new PageMeta field away, but it is not there. Instagram, Facebook and YouTube: UrlReader returns Jina's raw text, so a Title: line reaches the read, but nothing in the repository (code, test or fixture) shows that this line holds the whole caption with its addresses and no comments, or shows YouTube's likes/views/date block, '...more' or repeated title. The spec says the saved texts are kept out of the repository, so I could not corroborate the layouts. When Jina fails, _read_directly returns text with no Title: line at all, which the spec's 'no link' rule covers.

#### C29 — SURVIVED
- evidence: `recipeparser/core/video.py:60, recipeparser/adapters/ingest_jobs.py:398, recipeparser/adapters/page_fetch.py:219, recipeparser/core/pipeline.py:677, recipeparser/core/pipeline.py:796`
- reasoning: The read builds chunk.meta, so it can replace meta.video before the pipeline runs. canonical_video turns a watch, shorts, live or youtu.be address into a StatedVideo address, so the post's video can be put there. The linked page's video can be set to None using the page's own recipe count and PageMeta.recipe_name. The pipeline keeps meta.video when found == 1, and found also counts extraction.rewritten and extraction.translated, so the carried Extraction must hold the one chosen recipe with both of those empty. Otherwise _meta_for drops the YouTube video.

#### C30 — SURVIVED
- evidence: `recipeparser/gemini.py:386, recipeparser/gemini.py:395, recipeparser/core/pipeline.py:810`
- reasoning: The producer is real and external: a 429 or 5xx that outlasts the back-off ladder is raised at gemini.py:395 or 411. The pipeline already gives a chunk lost that way one more pass, so a second try in the read matches existing practice. The justification covers only a busy service, though, and the design's wording retries any failure (see the unanchored finding).

#### C31 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:46, docs/superpowers/specs/2026-12-29-social-post-links-posts.md:41, recipeparser/io/readers/url.py:339`
- reasoning: The test set records a pin linking to an expired site and one linking to a paid download, both outside this system. The reader's own comment records a real site declaring a Recipe for a collection page. No producer in this repository could be hardened to stop such pages, and the test refuses rather than repairs.

#### C32 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:7, recipeparser/io/readers/url.py:819, recipeparser/io/readers/url.py:166`
- reasoning: Post 0 is recorded as read only on some tries because Instagram showed its login page. _read_via_jina recognises Cloudflare, PerimeterX and refusal-status walls and nothing about a login page, so such a page returns as ordinary text. The producer is external and the reason for a second read holds. Whether the second read can get a different answer is a separate problem (see the unanchored finding).

### Unanchored findings

- **important**: Rule 9's second read can return the same login page: Jina answers a recently read address from its stored copy, UrlReader.read has no way to ask for a fresh one (only the private short-page path passes fresh=True), and the design neither says the re-read must be fresh nor states how a login page is recognised.
  - evidence: `recipeparser/io/readers/url.py:72`
- **important**: Rule 4 says an address whose redirects cannot be followed gives nothing, but page_get, the only general redirect follower, also fetches the final page and raises the same UrlFetchError when that page is slow, too large or unreachable. A right link that Jina could read is then dropped as if it were no link, and rule 7's 'could not be read' sentence is lost.
  - evidence: `recipeparser/io/readers/guarded_fetch.py:292`
- **important**: Rule 4 takes a caption's first line as the post's title, but the TikTok text '#332 reads' starts with 'By <author name>', so the title used to choose between several links would be the author's name, and those words would also count as the author's text in rule 6.
  - evidence: `recipeparser/io/readers/tiktok.py:43`
- **advisory**: The linked page's second extraction is not limited to a busy service: each extraction already climbs a retry ladder of up to 180 s for transient errors and makes three parse attempts, and the pipeline's own second pass is deliberately limited to transient failures so that it does not double the time a run takes to fail.
  - evidence: `recipeparser/core/pipeline.py:813`
- **advisory**: If the post's own extraction fails in the read, the post goes to the pipeline without its link being followed. If the pipeline then finds no recipe, the job ends as done with nothing and the cook never sees rule 7's sentence, against the goal that a cook who gets no recipe is told where it is.
  - evidence: `recipeparser/core/pipeline.py:683`
- **advisory**: When the link fails and the post held a partial recipe, the partial recipe is imported with nothing telling the cook that the full one was linked and not read; the design does not say that this is logged or shown.
  - evidence: `recipeparser/adapters/ingest_jobs.py:600`

### Looked for but did not find

- A second extract() call in _process_chunk that a carried extraction would miss: there is only the one at recipeparser/core/pipeline.py:667
- An existing general redirect resolver: resolve_share_link returns every host but share.google unchanged (recipeparser/io/readers/guarded_fetch.py:167)
- Any fixture, test or code showing Jina's layout for an Instagram, Facebook or YouTube post, or any read of pinterestapp:source or og:see_also
- Any code that recognises an Instagram login page
- An import cycle that would stop the new Chunk field: avoidable with the TYPE_CHECKING import models.py already uses
- A bypass of the private-address checks for a linked address: page_get checks every hop, so resolving through it before Jina covers the first and final address
- Rule 5 (completeness) and rule 3 (links left out) were considered and not traced: they are decision rules over outside content, not recovery from a state this system produces
- The carried extraction field was considered and not traced: it avoids paying twice and handles no invalid state
- No guard was run: the design defers no correctness premise to a guard, only its baseline entry and the module-size limit

### Mechanism traces

- **Second try of the linked page's extraction, then rule 7**
  - invalid state: extract() on the linked page's text raised an exception that is neither JobCancelledError nor DailyQuotaExhaustedError
  - producer: `recipeparser/gemini.py:395`
  - rung 5 (highest applicable 5); repairs=True
  - spec citation: `None`
- **Same-dish test (rule 6)**
  - invalid state: a recipe extracted from the linked page is incomplete by rule 5, or some non-filler word of its name is absent from the post's title and author's text
  - producer: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:46`
  - rung 3 (highest applicable 3); repairs=False
  - hardening rejected because: An expired site, which answers with a page of adverts, fails this.
  - spec citation: `None`
- **Reading an Instagram login page once more (rule 9)**
  - invalid state: the submitted address is on instagram.com and the text returned is Instagram's login page rather than the post; the spec gives no test for this
  - producer: `recipeparser/io/readers/url.py:819`
  - rung 5 (highest applicable 5); repairs=True
  - hardening rejected because: Instagram sometimes answers with its login page, which today passes as a post with no recipe.
  - spec citation: `None`
- **Fallback to the post's own result when the link gives nothing (rule 7)**
  - invalid state: a link was chosen, and its page could not be read, could not be extracted, or held no recipe that passes rule 6
  - producer: `recipeparser/io/readers/url.py:754`
  - rung 5 (highest applicable 5); repairs=True
  - spec citation: `None`
- **Handing the post to the pipeline when its extraction fails in the read**
  - invalid state: extract() on the post's text raised an exception that is neither JobCancelledError nor DailyQuotaExhaustedError
  - producer: `recipeparser/gemini.py:395`
  - rung 5 (highest applicable 5); repairs=True
  - hardening rejected because: the post goes to the pipeline as today, which has its own second try
  - spec citation: `None`

## Claims

- **C1** [premise] [load-bearing]: html_to_text drops link addresses, so links must be taken from the fetched text before it runs.
  - spec citation: `None`
- **C2** [premise] [load-bearing]: A recipe's source_url cannot be changed after import (a trigger in Cayenne's database, cy:), so a wrong follow can only be deleted. The spec offers no citation.
  - spec citation: `None`
- **C3** [premise] [load-bearing]: A TikTok caption is read by TikTok's own reader inside UrlReader, so the caption is what the read step already holds for a TikTok post.
  - spec citation: `None`
- **C4** [premise] [load-bearing]: A SiteRefusedError sets error_reason site_blocked and its host is recorded in the refusal record; hence rule 7 needs an exception of its own that is neither.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:80`
- **C5** [premise] [load-bearing]: The photo reader already calls the AI inside a job's read step, so an AI extraction in the read is not a new kind of work there.
  - spec citation: `None`
- **C6** [premise] [load-bearing]: By the time the pipeline runs, the page's picture is already stored and the link addresses are gone, so a hook inside the pipeline cannot do this.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C7** [premise] [load-bearing]: Deferral: a post without a complete recipe and without a followable link keeps today's behaviour, short-page error included; verify the job run's ending handles a chunk that arrives with a ready extraction the same way.
  - spec citation: `None`
- **C8** [premise]: An Instagram login page passes today as a post with no recipe: neither the bot-challenge, the refusal-status nor the short-page checks catch it. The saved page is outside the repository.
  - spec citation: `None`
- **C9** [premise]: url.py has 910 lines and pipeline.py 991, against a 1,000-line limit.
  - spec citation: `recipeparser/io/readers/url.py`
- **C10** [premise]: In the trial the all-words rule kept 12 of 12 right links and accepted 0 of 212 wrong pages, against 27 for half the words. The trial data is outside the repository; judge it from the rule and the posts file only.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md`
- **C11** [premise] [load-bearing]: Deferral: no change is needed to the job API's fields, columns, stages or error codes.
  - spec citation: `None`
- **C12** [mandate] [load-bearing]: Fail loud and Quota and cancel propagate are met: the one broad handler added re-raises a cancel and a spent quota.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C13** [mandate] [load-bearing]: Fail-loud ratchet is met by raising the baseline for the new file in the same change, visible in review.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C14** [mandate] [load-bearing]: Layer imports is met: post_links.py and post_recipe.py live in core/ and import neither io/ nor adapters/; post_follow.py, in adapters/, may import both.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C15** [mandate] [load-bearing]: Model SDK owners is met: the new modules take the client they are given and import no SDK.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C16** [mandate] [load-bearing]: Module size is met: url.py and pipeline.py gain only calls and stay under 1,000 lines.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C17** [mandate] [load-bearing]: State machines: no job status is written by this design; the pipeline's state machine starts after the read, as now.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C18** [shape_fit] [load-bearing]: Reading the linked page reuses UrlReader and fetch_page_meta, creating no second way to read a web page.
  - spec citation: `None`
- **C19** [shape_fit] [load-bearing]: Judging both texts reuses the existing extract and present_recipes, creating no second extraction path.
  - spec citation: `None`
- **C20** [shape_fit] [load-bearing]: Rule 6's word comparison extends recipe_words.fold and words_in; no nearer existing shape compares recipe names or titles.
  - spec citation: `None`
- **C21** [shape_fit] [load-bearing]: Rule 4 follows redirects before reading, with the guarded fetch's checks at every hop; this extends the existing guarded redirect following and is not a second one.
  - spec citation: `None`
- **C22** [shape_fit]: Rule 5's test of a complete recipe is a new responsibility: existing completeness tests (is_whole_recipe, declares_whole_recipe) judge a page's JSON-LD, not an extraction.
  - spec citation: `None`
- **C23** [implementability] [load-bearing]: A new optional field on Chunk can carry a ready extraction, and _process_chunk can use it in place of its own extract call without changing any other input type.
  - spec citation: `recipeparser/core/pipeline.py:603`
- **C24** [implementability] [load-bearing]: The read step can make the same extraction the pipeline would: same text, language, convention and rate limiter are available there.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C25** [implementability] [load-bearing]: A cancel can be checked between the two pages from inside the read step.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C26** [implementability] [load-bearing]: A new exception class can have its sentence shown whole in error_message with no error_reason, by joining the classes job_error_message lists.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:80`
- **C27** [implementability] [load-bearing]: The refusal record can be written for the linked host, and the post's and linked hosts cleared separately on success, from where the design puts them.
  - spec citation: `None`
- **C28** [implementability] [load-bearing]: Each platform's author text can be found where rule 2 says, from what the read step fetches: Jina's text (Instagram, Facebook, YouTube), the pin's own page HTML (Pinterest), the caption (TikTok).
  - spec citation: `None`
- **C29** [implementability] [load-bearing]: A YouTube post's video can be kept, and a linked page's video of another dish left off, in the read, although the pipeline sees only one carried recipe.
  - spec citation: `None`
- **C30** [mechanism_justification] [load-bearing]: Second try of the linked page's extraction, then rule 7: justified because the AI is an external service that is sometimes busy.
  - spec citation: `None`
- **C31** [mechanism_justification] [load-bearing]: The same-dish test (rule 6) exists because links lead to expired sites and pages of other dishes, which are produced outside this system.
  - spec citation: `None`
- **C32** [mechanism_justification] [load-bearing]: Reading an Instagram login page once more (rule 9) exists because Instagram sometimes answers with it.
  - spec citation: `None`
