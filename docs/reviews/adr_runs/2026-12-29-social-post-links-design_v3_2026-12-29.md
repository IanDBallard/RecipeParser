# Adversarial design review — full detail

Spec: `docs/superpowers/specs/2026-12-29-social-post-links-design.md` @ `ad18e3b70b725cd391f27e2c5b01a631116b3795`
Kinds: feature
Outcome: **BLOCKED**
BLOCKED on 1 claim verdict; no blocking finding
Claims: 33 · Reviewers: 4 · Converged: 1

## Blocking reasons

- load-bearing claim C7 (premise) is UNPROVEN: The code half is true: fetch_page_meta parses resp.text[:1_000_000] and fetch_page_html keeps response.text[:3_000_000]. The other half, that a pin's title and source address stand past the first million characters, is an external measurement. The saved pages are outside the repository, no fixture or test holds a pin's page, and a search of both repositories found no second record of it. I made no network fetch, since this role is limited to the repository. Nothing I found contradicts the figures. The risk to the design is small: fetch_page_html reads a superset, so the chosen fetch also works if the tags stand earlier. A repeatable measurement of one pin, or a committed count script with its output, would settle it.

## Absorptions

- PARTIAL_OVERLAP: "core/post_links.py: finding links in Jina's text" shares responsibility 'parse Markdown links into label and address' with recipeparser/io/readers/_markdown_links.py:23 — Shared responsibility: Markdown link parsing. Move the pure module _markdown_links.py to core/; page_fetch.py, mela.py and post_links.py consume its links(). post_links.py keeps only the platform layouts, bare addresses, redirect unwrapping and the choice of link.
- PARTIAL_OVERLAP: 'adapters/post_follow.py: reading the linked page' shares responsibility "assemble a page's text, facts, language and citation into a Chunk" with recipeparser/adapters/ingest_jobs.py:341 — Shared responsibility: address to Chunk with its PageMeta. Extract it from _read_url_or_text into one function used for the post and for the linked page; resolve_share_link stays with the submitted address, and the picture loop runs once on the winning page.
- IDENTICAL: 'core/chunk_recipes.py: chunk_recipes' shares responsibility 'take the kept recipes and skip reasons from a text' with recipeparser/core/pipeline.py:667 — As the spec proposes: the sequence moves out of _process_chunk, the plain-text condition on present_recipes included, and the pipeline consumes it.
- SUBSUMED: 'guarded_fetch.final_address' shares responsibility 'follow redirects by hand, checking every hop, with proxy then direct' with recipeparser/io/readers/guarded_fetch.py:244 — Generalize _page_get with a read-the-body switch, and put page_get's session, watchdog and proxy fallback (lines 224-241) in one helper that page_get and final_address both call.
- ADJACENT exclusion of recipeparser/adapters/ai_search/recipe_pages.py:66 for responsibility 'fetch several addresses in parallel under one deadline, with a verdict for each' is unjustified in writing
- IDENTICAL: 'core/sites.py: VIDEO_SOCIAL_HOSTS and site_of' shares responsibility 'decide whether a host is on a listed site' with recipeparser/adapters/ai_search/look.py:202 — Moved, not copied, as the spec proposes; tiktok.is_tiktok collapses into a site_of call.
- SUBSUMED: "core/post_recipe.py: rule 6's word comparison" shares responsibility 'fold a text into words and match a word with its plural' with recipeparser/shopping_words.py:26 — Consume the two functions once public, as the spec proposes. The hashtag test is close to _share_a_compound (shopping_words.py:49) but looks for the joined name inside a longer tag, so it stays in post_recipe.py.
- ADJACENT exclusion of recipeparser/core/recipe_words.py:96 for responsibility 'fold a text into accent-free words' is unjustified in writing

## Converged findings

- [2 reviewers: compliance, sweeper] post_links.py needs the Markdown-link parser, which stands in io/ where core/ may not import it, and the reuse table does not name it
  - evidence: `recipeparser/io/readers/_markdown_links.py:23`
  - evidence: `recipeparser/adapters/page_fetch.py:30`

## refuter

### Claim verdicts

#### C1 — SURVIVED
- evidence: `recipeparser/adapters/page_fetch.py:99; recipeparser/adapters/page_fetch.py:103; recipeparser/adapters/ingest_jobs.py:379`
- reasoning: Read html_to_text. Line 99 replaces every Markdown link by its label alone, so the target is lost, and line 103 deletes every run of one or two underscores anywhere, bare addresses included. ingest_jobs.py:379 runs it on the fetched text to build the chunk's text, so any later step sees only the damaged form. An address that is itself the label survives as text, but on YouTube the labels are cut short, so this does not rescue the general case.

#### C2 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:739; recipeparser/io/readers/url.py:785; recipeparser/io/readers/tiktok.py:43; tests/unit/readers/test_url_tiktok.py:22`
- reasoning: UrlReader.read sends a TikTok address to _read_tiktok, which calls tiktok.post_text on the directly fetched HTML. post_text prefixes 'By <nickname>' and a blank line. The line is present only when the page gives a non-blank nickname, so stripping it must be conditional. The test beside it pins that the caption and the author's name come from UrlReader and that Jina is not asked.

#### C3 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:108; recipeparser/adapters/ingest_jobs.py:641; tests/test_api.py:1707; cy:cayenne-web/src/lib/features/import/jobNotice.ts:143`
- reasoning: job_error_reason returns site_blocked with the host for any SiteRefusedError, and run writes it to the row. Cayenne's jobNotice then shows its own site-blocked message and detail and never error_message, so the sentence would be hidden. A plain UrlFetchError would not do either: job_error_message returns only the listed classes whole and gives an UnreadableInputError the submitted address as a prefix. Both links lead to a separate class added to that list.

#### C4 — SURVIVED
- evidence: `recipeparser/io/readers/image.py:99; recipeparser/adapters/ingest_jobs.py:512; recipeparser/adapters/ingest_jobs.py:514; recipeparser/adapters/ingest_jobs.py:519; recipeparser/gemini.py:367; recipeparser/core/job_signal.py:99`
- reasoning: The image reader calls extract_text_from_images inside its read. run enters usage.attributed and job_signal.active, installs the quota wait, and only then awaits read. Usage and cancel travel in ContextVars, which asyncio.to_thread copies; the quota wait is a process-level policy whose wait_when reads the usage context. gemini._with_backoff checks the cancel before each attempt and uses the installed policy. An extraction in the read is covered provided it runs in the job's context (awaited or through asyncio.to_thread).

#### C5 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:357; recipeparser/adapters/ingest_jobs.py:379; recipeparser/adapters/ingest_jobs.py:396; recipeparser/core/pipeline.py:667`
- reasoning: Inside the read, the page's picture candidates are uploaded (line 357) and the text is put through html_to_text (line 379) before the Chunk is built with image_url already set (line 396). The pipeline runs after the read returns and extract gets chunk.text, the stripped text. The original Markdown is carried on no Chunk field. The picture is stored only when a candidate passes, which does not change the conclusion.

#### C6 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:590; recipeparser/adapters/ingest_jobs.py:592; tests/unit/test_refusing_hosts.py:335`
- reasoning: The short-page error is raised in run after the pipeline, when a URL job has no recipe, no skip, and every chunk's text is short; the test pins it as 'came back almost empty'. It depends only on the chunk's text and the sink's counts, so a post that leaves the read unextracted, as step 1 of the design says, still meets it unchanged. The one designed exception is rule 9's Instagram login page.

#### C7 — UNPROVEN
- evidence: `Verified: recipeparser/adapters/page_fetch.py:332 and recipeparser/io/readers/url.py:905. Not verifiable: the pin positions, recorded only in docs/superpowers/specs/2026-12-29-social-post-links-layouts.md, the claim's own citation.`
- reasoning: The code half is true: fetch_page_meta parses resp.text[:1_000_000] and fetch_page_html keeps response.text[:3_000_000]. The other half, that a pin's title and source address stand past the first million characters, is an external measurement. The saved pages are outside the repository, no fixture or test holds a pin's page, and a search of both repositories found no second record of it. I made no network fetch, since this role is limited to the repository. Nothing I found contradicts the figures. The risk to the design is small: fetch_page_html reads a superset, so the chosen fetch also works if the tags stand earlier. A repeatable measurement of one pin, or a committed count script with its output, would settle it.

#### C8 — SURVIVED
- evidence: `recipeparser/gemini.py:387; recipeparser/gemini.py:452; recipeparser/gemini.py:741; recipeparser/gemini.py:277`
- reasoning: extract_recipes goes through _generate_and_parse, which retries an unparseable reply, over _call_with_retry and _with_backoff, which retry rate limits and transient server errors. One limit: the docstring at line 277 says a transport-level timeout is deliberately not retried, so a local timeout on the linked page's extraction fails at once and gives rule 7's 'just now, try again later' sentence. The linked page also has no equivalent of the pipeline's second pass. Both are consistent with the design's stated behaviour.

#### C9 — UNPROVEN
- evidence: `Searched the layouts, posts and pairs files and recipeparser/shopping_words.py:26. The accepted counts (12 of 12, 18 and 53 of 294) need the post texts and linked pages, which are not in the repository.`
- reasoning: What can be checked is consistent. I implemented rule 6 in memory from the design's text with shopping_words._words and _same_word, and it gave the file's own 'Rule' answer on all 40 invented pairs; the file's columns give 10 of 24 right pairs and 3 of 16 wrong ones accepted, as the layouts file says. The posts file lists exactly 12 right links. The denominator 294 also fits: 26 incomplete posts times 12 pages, less 12 own pairs and 6 among the three pins whose recipes are all named Creamy Chicken Pasta. The numerators 18 and 53 and the 12 of 12 cannot be re-derived without the texts. Not load-bearing.

#### C10 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:637; recipeparser/adapters/ingest_jobs.py:641; recipeparser/adapters/job_sink.py:385; recipeparser/adapters/job_records.py:211; cy:cayenne-web/src/lib/features/import/jobNotice.ts:161`
- reasoning: Rule 7's failure fits the existing error payload (status, stage ERROR, error_message) with error_reason left null, and Cayenne shows error_message as the detail of 'The import failed'. A recipe from another host fits existing columns: the chunk's source_url and citation set the recipe's source, and source_hint is already rewritten from the written recipes' key at finalize. A quota wait during the read uses the existing quota_wait code. Extraction in the read announces no new stage. The spec itself states the change of meaning (done with nothing becomes an error).

### Unanchored findings

- **advisory**: The design says the proxy is given up after ten seconds, leaving time for the direct try, but the hop loop it reuses falls back only on a ProxyError or a connect timeout: a proxy that connects and then stalls hits the read timeout, which raises UrlFetchError with no direct try, so such a link counts as one that never got there.
  - evidence: `recipeparser/io/readers/guarded_fetch.py:292`

### Looked for but did not find

- A test that patches a name in core.pipeline which moves to chunk_recipes other than extract (present_recipes, checking_convention, chunk_language): only assemble, embed, extract and refine are patched there, with extract at 5 sites
- A user of site_of or VIDEO_SOCIAL_HOSTS outside find.py, look.py, scripts/look_goldens.py and tests/unit/ai_search/test_find.py
- A layer problem in reusing clean_source_url from post_links.py: it is in recipeparser/core/citation.py
- A way for the read and the pipeline to hold different rate limiters: GlobalRateLimiter is a process singleton
- A broken path in _meta_for for a carried result: with found above 1, a video is kept when meta.recipe_name equals the taken recipe's name, as the design relies on
- A mismatch between the posts file and the design's counts: 14 complete, 26 not complete, 14 linked, 12 right links, 8 pins all agree
- A pair in the pairs file whose stated rule 6 answer differs from the rule as the design words it: none of 40
- A false premise that a recipe's source cannot be changed after import: the migration raises 'recipes.source_url is set once and never changed' at line 392
- A committed pin page, fixture or second record of the character positions of pinterestapp:source or og:title in either repository
- Disclosure: one repository-wide git grep printed a few matching lines from docs/reviews/; no file there was opened and no verdict rests on those lines

## compliance

### Claim verdicts

#### C11 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:35, config/architecture/ARCHITECTURE.md:53, recipeparser/adapters/ingest_jobs.py:623, recipeparser/adapters/ingest_jobs.py:87`
- reasoning: The mandate reads "Failures must not disappear. Errors raise a class from the RecipeParserError hierarchy" and allows a broad handler only "exempted with a reason". The design raises an error class kept in exceptions.py when the post gives nothing. An exception raised in the read reaches run()'s handler (ingest_jobs.py:623), which logs it and writes the job row, and job_error_message (line 87) is where the new class is added so its sentence shows whole. The one broad handler logs the error with the address and carries the token on its line. When a partial recipe is imported, the failed link is only in the log. The spec says so openly and defers the wording for the cook, so the failure is recorded, not swallowed.

#### C12 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:77, config/architecture/detectors/quota_cancel.py:104, recipeparser/core/stages/extract.py:126`
- reasoning: The mandate accepts a handler that follows "a clause of the same `try` that re-raises" both errors, and the detector counts such a clause as cover (quota_cancel.py:104-107). The design states exactly that shape for the only new broad handler. The call it wraps, extract(), already lets both errors through (extract.py:126-127). A narrow UrlFetchError clause is outside the rule, because only Exception, BaseException and RecipeParserError count as catching them.

#### C13 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:55, config/architecture/fail_loud_ratchet.json:2, config/architecture/mandates.yml:96`
- reasoning: The mandate says "A change that adds a broad handler on purpose raises that file's count in the baseline itself, so the rise is visible in review." The spec quotes this correctly. The baseline has no entry for recipeparser/adapters/post_follow.py today, so one new entry is the prescribed action. The spec also carries the per-line marker, which the doctrine says does not satisfy the ratchet by itself.

#### C14 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:173, recipeparser/core/pipeline.py:45, recipeparser/shopping_words.py:7, recipeparser/adapters/ai_search/look.py:202, config/architecture/auditors/layer-imports.md:39`
- reasoning: The mandate forbids core/ from importing io/ or adapters/. chunk_recipes.py needs extract, checking_convention and present_recipes, all already in core/. post_recipe.py uses shopping_words, a package-root module that imports only the standard library, which the auditor allows. site_of is a pure function and VIDEO_SOCIAL_HOSTS is data, and both move down into core/sites.py, so no upward import is needed. The TYPE_CHECKING import on Chunk is core to core. All fetching stays in adapters/post_follow.py. One trap that the spec does not name is filed as an unanchored finding: the existing Markdown-link parser is in io/.

#### C15 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:193, recipeparser/adapters/ingest_jobs.py:322, recipeparser/core/stages/extract.py:57`
- reasoning: The mandate says "Every other module takes the client it is given and never imports the SDK." The read already obtains its client from the injected factory (ingest_jobs.py:322) and extract() takes the client as a parameter. No new module is on the owner list and none needs to be: the only handler around the model call is broad, so it needs no SDK exception type.

#### C16 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:60, recipeparser/core/pipeline.py:991, recipeparser/io/readers/url.py:910, recipeparser/core/pipeline.py:667, config/architecture/module_size_ratchet.json:3`
- reasoning: The mandate says no unrecorded module may cross 1,000 lines. I read both files to their ends: pipeline.py has 991 lines and url.py has 910, as stated, and only gemini.py is recorded. The sequence that moves out is pipeline.py:667-682 plus its imports, so a net loss is plausible, and url.py has 90 lines of room. ingest_jobs.py, which also gains, is at 788. The net loss itself can only be confirmed once built, and the guard then checks every module.

#### C17 — SURVIVED
- evidence: `config/architecture/ARCHITECTURE.md:214, recipeparser/adapters/ingest_jobs.py:506, recipeparser/adapters/ingest_jobs.py:519, recipeparser/core/pipeline.py:319`
- reasoning: The mandate says a run's status changes only through transition(). The read is awaited at ingest_jobs.py:519, before the pipeline is built, and the "start" transition is inside RecipePipeline.run() (pipeline.py:319). A failure in the read takes the existing error path. The design adds no status assignment and no FSM event.

### Unanchored findings

- **advisory**: When the place holding the author's text is not found, or the pin's own page cannot be fetched, the design says there is no link and the post imports as now, and it does not say this is logged; a change in Jina's, YouTube's or Pinterest's layout would then switch the feature off for a platform with no trace, which sits badly with "Failures must not disappear".
  - evidence: `config/architecture/ARCHITECTURE.md:35`
- **advisory**: post_links.py, in core/, must read addresses out of Jina's Markdown links (YouTube descriptions use them), but the repository's Markdown-link parser is recipeparser/io/readers/_markdown_links.py, which core/ may not import; the reuse table does not mention it, so the implementer is left to choose between a layer crossing and a second parser.
  - evidence: `recipeparser/adapters/page_fetch.py:30`
- **advisory**: The list of documents that change omits the release entry: GEMINI.md requires a CHANGELOG.md entry and matching versions in pyproject.toml and installer.iss, and this design changes what the job API means (some done jobs become errors, and a recipe's source can differ from the submitted address).
  - evidence: `GEMINI.md:64`

### Looked for but did not find

- GEMINI.md Configuration: checked for unplaced constants; the spec puts the numbers of rules 4, 5 and 6 in recipeparser/config.py.
- GEMINI.md Rate limits: checked that the read's extractions take limiter slots; the spec says both callers use the process's one GlobalRateLimiter, and extract() takes its own slot per call.
- GEMINI.md Data validation: extraction keeps the existing Pydantic models; no new recipe shape.
- GEMINI.md Error handling: the spec adds no retry of its own over gemini.py's back-off, and the new error is a class in exceptions.py.
- ARCHITECTURE.md section 4 (Externalized FSM): no new status or event; the read runs while the controller is IDLE, as the photo reader's OCR does today.
- ARCHITECTURE.md section 10 (Adapter Contracts): the work stays in the API adapter's read step, before the pipeline run.
- ARCHITECTURE.md section 12 (Ingestion Job Status): no new columns, stages or reason codes; the spec names the section for update.
- One clock: no timestamp is added.
- POSIX paths: no filesystem path is persisted.
- Measure facts: no fact field is named, no prompt or schema changes, and no new question about a food's weight is asked.
- Build artifacts: not touched by this design.
- Class cohesion: following is kept out of IngestJobs and the rules are split into pure modules, apart from the fetching and AI calls.
- Cross-repository rules: cy: paths are used and the S15 rule is quoted; the source-link rule is paraphrased, but the paraphrase matches the trigger in cy:supabase/migrations/20261223120000_recipe_source_integrity.sql:391.

### Unstated mandates

- No shims (config/architecture/ARCHITECTURE.md, ## No shims) — it governs moving VIDEO_SOCIAL_HOSTS and site_of to core/sites.py, extract out of pipeline.py, and the two shopping_words helpers becoming public: no re-export may stay at the old address. The design complies, since users import from the new module, but the doctrine section of the spec does not name the rule.
- Versioning (GEMINI.md, Development Conventions, and config/architecture/ARCHITECTURE.md, ## Post-merge) — the change ships as a release and needs a CHANGELOG.md entry with matching versions in pyproject.toml and installer.iss; the spec's list of documents that change is silent on it.

## sweeper

### Claim verdicts

#### C18 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:341, recipeparser/adapters/page_fetch.py:300, recipeparser/io/readers/url.py:690, recipeparser/adapters/ai_search/recipe_pages.py:70`
- reasoning: Searched for every page read (UrlReader(, fetch_page_html, page_meta_from_html, page_get(). The only import-side page read is UrlReader(...).read followed by fetch_page_meta at ingest_jobs.py:341-347, and both take a plain address, so a linked page can go through them unchanged. The other page reader, ai_search/recipe_pages.py, already consumes fetch_page_html and does not make text for an import. The fetch primitives are not forked. The composition around them (read, facts, text, Chunk) is a separate matter, filed as an unanchored finding.

#### C19 — SURVIVED
- evidence: `recipeparser/core/pipeline.py:667, recipeparser/core/pipeline.py:681, recipeparser/core/stages/extract.py:57, recipeparser/core/present_recipes.py:33`
- reasoning: Searched for extract(, extract_recipes, extract_recipe_from_text, present_recipes and checking_convention in recipeparser/ and scripts/. The stage's extract() and present_recipes() each have exactly one caller, _process_chunk, and the two gemini extraction functions are called only inside stages/extract.py:52-53. Moving lines 667-682 into one function that both callers use therefore leaves one path. The present_recipes call is conditional on 'not plain_text' (pipeline.py:680), and that condition has to move with it.

#### C20 — SURVIVED
- evidence: `recipeparser/shopping_words.py:26, recipeparser/shopping_words.py:45, recipeparser/core/variations.py:9, recipeparser/core/recipe_words.py:96, recipeparser/core/unit_kinds.py:54`
- reasoning: Searched by behaviour (unicodedata.normalize, combining, singular/plural, word findall). shopping_words is the only module with both accent folding into words and a both-ways plural match, so it is the nearest shape for rule 6, and making the two functions public forks nothing. variations.py:9-10 does carry the 'needs a new trial' note. The spec's list of what stays apart is incomplete: core/recipe_words.words_in is a second folding-into-words function already in core and already used by present_recipes, and core/unit_kinds.singular is a second plural rule. Both exist today, so the claim that the design adds none holds; filed as an advisory.

#### C21 — SURVIVED
- evidence: `recipeparser/io/readers/guarded_fetch.py:262, recipeparser/io/readers/guarded_fetch.py:171, recipeparser/io/readers/guarded_fetch.py:174, recipeparser/io/readers/guarded_fetch.py:234`
- reasoning: Searched for allow_redirects, follow_redirects, location and urljoin. recipeparser/ has exactly two hand-written hop loops: _page_get (line 262) and resolve_share_link (line 171), which returns at the first non-Google address (lines 174-175) as claimed. Running _page_get with the body read switched off adds no third loop. The session, watchdog and proxy-then-direct block at lines 224-241 is in page_get, not in the loop, so final_address must share that block too or it becomes a second copy; filed as an advisory.

#### C22 — SURVIVED
- evidence: `recipeparser/adapters/ai_search/find.py:108, recipeparser/adapters/ai_search/look.py:317, recipeparser/adapters/ai_search/look.py:333, scripts/look_goldens.py:118, recipeparser/io/readers/tiktok.py:25, recipeparser/core/video.py:26`
- reasoning: Searched for the hosts themselves (youtu, vimeo, instagram, tiktok, pin.it, fb.watch) as well as the two names. The host lists are find.py:31, tiktok.py:17 and core/video.py:26, and no other. site_of's users are find.py, look.py (twice) and scripts/look_goldens.py, all covered by the spec. tiktok.py:25 repeats site_of's test exactly, so consuming it is right. video.py's list feeds canonical_video's address parser, a different job. site_of takes a host, not an address, and its present partner url_host stays in adapters; core callers have core/citation.host_of for that.

#### C23 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:331, recipeparser/adapters/ai_search/recipe_pages.py:51, recipeparser/core/present_recipes.py:53`
- reasoning: Searched for completeness tests (is_whole_recipe, declares_whole_recipe, _has_content, has_ingredients, isnumeric). is_whole_recipe takes a schema.org node and asks for one ingredient and one step; its only use is through declares_whole_recipe in the AI search page check. present_recipes._has_content judges an extraction, but only that it is not blank. Neither applies rule 5's thresholds to an extraction.

### Unanchored findings

- **important**: post_links.py must find the addresses and labels of Jina's Markdown links, and the repository's one Markdown-link parser is recipeparser/io/readers/_markdown_links.py, which core/ may not import; the spec's 'used or moved, not copied' table does not mention it, so as written the design leads to a second Markdown-link parser in core or a breach of the layer rule it cites. Resolution: move _markdown_links.py (pure, no I/O) to core/ and have page_fetch.py, mela.py and post_links.py all import it there.
  - evidence: `recipeparser/io/readers/_markdown_links.py:23, recipeparser/adapters/page_fetch.py:30, config/architecture/ARCHITECTURE.md:173`
- **important**: Turning an address into a Chunk (UrlReader, fetch_page_meta, html_to_text, url_source_meta, web_citation, and stated language with its fallback) is written inline in _read_url_or_text, and the design needs it for both the post and the linked page without naming one shared function; the reuse table covers only the two fetches. Resolution: name one 'read this page into a chunk plus its page facts' function that both reads call, with the picture loop applied afterwards to the page that wins.
  - evidence: `recipeparser/adapters/ingest_jobs.py:341, recipeparser/adapters/ingest_jobs.py:391`
- **advisory**: The spec says _page_get's hop loop supplies the proxy and direct retry, but the retry, the session with cookies refused, the watched adapter and the watchdog are set up in page_get, outside the loop; final_address should share that block with page_get through one helper rather than repeat it.
  - evidence: `recipeparser/io/readers/guarded_fetch.py:224, recipeparser/io/readers/guarded_fetch.py:234`
- **advisory**: The spec's list of look-alikes that stay apart omits two: core/recipe_words.words_in (accent-folded words, already used by present_recipes, whose output rules 5 to 7 judge) and core/unit_kinds.singular (the plural rule the trial's half-the-words row used); the spec should say why shopping_words was chosen over them.
  - evidence: `recipeparser/core/recipe_words.py:96, recipeparser/core/unit_kinds.py:54`
- **advisory**: Cayenne's Brave search design places the video and social host list 'in a constant list in find.py'; moving it to core/sites.py makes that sentence stale, and the spec's list of documents that change does not include it.
  - evidence: `cy:docs/superpowers/specs/2026-11-17-brave-search-turn-design.md:94`

### Looked for but did not find

- a second caller of the EXTRACT stage: extract(, extract_recipes, extract_recipe_from_text, checking_convention, present_recipes in recipeparser/ and scripts/
- a third redirect loop in recipeparser/: allow_redirects, follow_redirects, location, urljoin (only httpx follow_redirects=True in three scripts)
- an existing list of link shorteners, link-in-bio pages or shops: bit.ly, linktr, pin.it, fb.watch
- an existing home-page test: home page, homepage
- an existing unwrapper of YouTube's redirect address: redirect?, /redirect, parse_qs (only the Next.js image wrapper in looks_like_badge)
- a second writer of the refusal record: note_refusal, record_refusal, clear_refusal (only ingest_jobs.py calls them)
- a recorded rejection of following a post's link: F-1091, instagram, tiktok, pinterest, social in RecipeParser docs and in Cayenne's SpecificationDocumentation and specs; the long F-1091 row in cy:SpecificationDocumentation/FIX_ROADMAP.md:610 was read only in part

### Relationships

- PARTIAL_OVERLAP: `core/post_links.py: finding links in Jina's text` — responsibility `parse Markdown links into label and address` — existing `recipeparser/io/readers/_markdown_links.py:23`
  - resolution: Shared responsibility: Markdown link parsing. Move the pure module _markdown_links.py to core/; page_fetch.py, mela.py and post_links.py consume its links(). post_links.py keeps only the platform layouts, bare addresses, redirect unwrapping and the choice of link.
- PARTIAL_OVERLAP: `adapters/post_follow.py: reading the linked page` — responsibility `assemble a page's text, facts, language and citation into a Chunk` — existing `recipeparser/adapters/ingest_jobs.py:341`
  - resolution: Shared responsibility: address to Chunk with its PageMeta. Extract it from _read_url_or_text into one function used for the post and for the linked page; resolve_share_link stays with the submitted address, and the picture loop runs once on the winning page.
- IDENTICAL: `core/chunk_recipes.py: chunk_recipes` — responsibility `take the kept recipes and skip reasons from a text` — existing `recipeparser/core/pipeline.py:667`
  - resolution: As the spec proposes: the sequence moves out of _process_chunk, the plain-text condition on present_recipes included, and the pipeline consumes it.
- SUBSUMED: `guarded_fetch.final_address` — responsibility `follow redirects by hand, checking every hop, with proxy then direct` — existing `recipeparser/io/readers/guarded_fetch.py:244`
  - resolution: Generalize _page_get with a read-the-body switch, and put page_get's session, watchdog and proxy fallback (lines 224-241) in one helper that page_get and final_address both call.
- ADJACENT: `guarded_fetch.final_address` — responsibility `resolve a short address to the page behind it` — existing `recipeparser/io/readers/guarded_fetch.py:160`
  - resolution: Keep apart as the spec states.
  - non-merge: resolve_share_link stops at the first address that is not Google's, without fetching that page, and returns the given link on failure; final_address must reach the last address and raise when it cannot.
- ADJACENT: `core/post_links.py: following up to ten links at once within 30 seconds` — responsibility `fetch several addresses in parallel under one deadline, with a verdict for each` — existing `recipeparser/adapters/ai_search/recipe_pages.py:66`
  - resolution: No merge needed, though the spec could name check_pages as the pattern to follow. The fetching itself belongs to post_follow.py.
- IDENTICAL: `core/sites.py: VIDEO_SOCIAL_HOSTS and site_of` — responsibility `decide whether a host is on a listed site` — existing `recipeparser/adapters/ai_search/look.py:202`
  - resolution: Moved, not copied, as the spec proposes; tiktok.is_tiktok collapses into a site_of call.
- ADJACENT: `core/post_links.py: the added host list` — responsibility `name the hosts of video sites` — existing `recipeparser/core/video.py:26`
  - resolution: Keep apart as the spec states.
  - non-merge: video.py's hosts are those whose addresses canonical_video can parse into one video; rule 3's list is of hosts never followed. A host can belong to one and not the other.
- SUBSUMED: `core/post_recipe.py: rule 6's word comparison` — responsibility `fold a text into words and match a word with its plural` — existing `recipeparser/shopping_words.py:26`
  - resolution: Consume the two functions once public, as the spec proposes. The hashtag test is close to _share_a_compound (shopping_words.py:49) but looks for the joined name inside a longer tag, so it stays in post_recipe.py.
- ADJACENT: `core/post_recipe.py: rule 6's word comparison` — responsibility `fold a text into accent-free words` — existing `recipeparser/core/recipe_words.py:96`
  - resolution: State in the spec why recipe_words.words_in is not the shape used: it has no plural match.
- ADJACENT: `core/post_recipe.py: rule 5's completeness test` — responsibility `decide whether a recipe has both ingredients and a method` — existing `recipeparser/io/readers/url.py:331`
  - resolution: Keep apart.
  - non-merge: is_whole_recipe judges a page's JSON-LD node with a threshold of one line each; rule 5 judges the model's extraction with amounts and step length.

### Two-owner counts

- parse Markdown links (if post_links.py does not consume _markdown_links): 2
- assemble an address into a Chunk (if no shared function is named): 2
- follow redirects by hand (_page_get, resolve_share_link): 2
- fold text into accent-free words (shopping_words, recipe_words, variations): 3
- match a word with its plural (shopping_words, unit_kinds): 2
- list video or social hosts (sites.py, post_links.py additions, video.py): 3
- take the host from an address (citation.host_of, look.url_host): 2
- judge a recipe complete (is_whole_recipe, rule 5): 2

### Document conflicts

- `cy:docs/superpowers/specs/2026-11-17-brave-search-turn-design.md:94` (contradicts): in a constant list in `find.py`

## hardening

### Claim verdicts

#### C24 — SURVIVED
- evidence: `recipeparser/core/models.py:241, recipeparser/core/pipeline.py:667, recipeparser/core/pipeline.py:677, recipeparser/core/pipeline.py:780, recipeparser/core/pipeline.py:513`
- reasoning: Chunk is a plain dataclass whose fields after input_type all have defaults, and it already carries pre_parsed, a type imported only under TYPE_CHECKING, so one more optional field fits. In _process_chunk the convention, extract, the skip wording, `found` and present_recipes form one contiguous block (661-685). Everything after it reads only said, recipes, skipped and found, so a carried result can replace the block. `said` is still computed from the chunk, as the spec says. The second pass resubmits the same Chunk object (pending.append((chunk, index))), so the carried field survives. The one mutation of the skip list is skipped.append at line 780, which the spec's copy covers.

#### C25 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:321, recipeparser/adapters/ingest_jobs.py:400, recipeparser/core/language.py:129, recipeparser/core/rate_limiter.py:55, recipeparser/adapters/ingest_jobs.py:562`
- reasoning: _read receives base_language, builds the client at line 322, holds the text (379) and the stated language and region (343, 400). chunk_language and checking_convention need only a Chunk and base_language. GlobalRateLimiter() returns the process singleton. The API builds RecipePipeline without an rpm, so a first instantiation inside the read changes no cap. quota wait, usage attribution and the job signal are installed at ingest_jobs.py:512-514, before read is awaited at 519.

#### C26 — SURVIVED
- evidence: `recipeparser/core/job_signal.py:119, recipeparser/adapters/ingest_jobs.py:513, recipeparser/adapters/ingest_jobs.py:610`
- reasoning: run makes the job's signal active in a ContextVar around `await read(...)`, so job_signal.checkpoint() works in the read coroutine and in asyncio.to_thread workers. It raises JobCancelledError, which run catches at 610, and handles the case where sink is still None. The checkpoint also touches the activity clock. The added waits between checkpoints stay well under STALL_MINUTES (10).

#### C27 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:87, recipeparser/adapters/ingest_jobs.py:108, recipeparser/adapters/ingest_jobs.py:633, recipeparser/adapters/ingest_jobs.py:641`
- reasoning: job_error_message returns str(exc) alone for the classes in its isinstance tuple, before the name prefix is added. job_error_reason returns a value only for SiteRefusedError. run's general handler uses both, and ended() sets error_reason to None. A RecipeParserError subclass that is not a UrlFetchError, added to the tuple, therefore gives its sentence and no reason.

#### C28 — SURVIVED
- evidence: `recipeparser/adapters/ingest_jobs.py:451, recipeparser/adapters/ingest_jobs.py:608, recipeparser/adapters/ingest_jobs.py:645, recipeparser/exceptions.py:126, recipeparser/adapters/ingest_jobs.py:395`
- reasoning: _read is a closure in an IngestJobs method, so self.note_refusal is reachable, and SiteRefusedError carries host. A grep finds note_refusal as the only caller of record_refusal and clear_refusal. At the clear on line 608 run still holds `chunks`, whose single URL chunk carries source_url, so the recipe's own host is available there. url_host is None for pasted text, which keeps that case out.

#### C29 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-29-social-post-links-layouts.md:8, recipeparser/adapters/ingest_jobs.py:342, recipeparser/io/readers/url.py:819, recipeparser/io/readers/url.py:418, recipeparser/io/readers/url.py:905, recipeparser/io/readers/tiktok.py:43, tests/unit/readers/test_url_direct_fallback.py:367`
- reasoning: The read holds Jina's raw text (markdown_text) before html_to_text runs at line 379, so the Title, URL Source and description layouts and the Markdown addresses are intact. Existing fixtures show the same `Title: ... URL Source:` header. For a pin, fetch_page_html keeps 3,000,000 characters and _HeadReader collects every meta tag in what it is fed, not only the head, so tags near 1.36 million are reachable. tiktok.post_text puts `By <author>` and a blank line above the caption. The layouts file records the measured places per post and an example. I did not re-fetch live pages; the platform measurements are the file's own.

#### C30 — SURVIVED
- evidence: `recipeparser/core/pipeline.py:798, recipeparser/core/pipeline.py:730, recipeparser/adapters/page_fetch.py:227, recipeparser/core/models.py:113, recipeparser/core/video.py:60`
- reasoning: _meta_for reads only meta.video, meta.recipe_name, the raw name and `found`. The call passes `found` separately from the kept list, so a carried page count works while only one recipe is kept. url_source_meta copies video and recipe_name from PageMeta, so the read can set the YouTube video and the taken recipe's name when page_meta.video is None, and the normalised names then match. canonical_video turns the post's address into the stored form.

#### C31 — SURVIVED
- evidence: `recipeparser/io/readers/guarded_fetch.py:283, recipeparser/io/readers/guarded_fetch.py:235, recipeparser/io/readers/guarded_fetch.py:261, recipeparser/io/readers/guarded_fetch.py:224, recipeparser/io/readers/url.py:891`
- reasoning: The GET is streamed and _read_body is one separate call after the redirect test, so a flag can skip it, and the finally block closes the response. The session, watchdog and proxy-then-direct block are in page_get (224-241) and can be shared. The proxy connect timeout is min(10, timeout), so with 15 s a wait and 30 s in all the direct try has time left. fetch_page_html already relies on response.url being the address that answered. Timeouts, non-public hops, network failures and too many redirects all raise UrlFetchError. A name lookup or connect in progress can overrun the deadline, as page_get already documents.

#### C32 — SURVIVED
- evidence: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:45, docs/superpowers/specs/2026-12-29-social-post-links-posts.md:40, recipeparser/adapters/ingest_jobs.py:341`
- reasoning: The bad state (a linked page whose recipe is not the post's dish) comes from pages and links written by other people. Post 38 links to an expired site and post 33 to a paid download. Nothing in this repository writes those links, and the reader only fetches what the address serves. The test refuses instead of repairing, at a real external boundary, and the spec states its limits.

#### C33 — SURVIVED
- evidence: `recipeparser/io/readers/url.py:804, recipeparser/io/readers/url.py:73, recipeparser/io/readers/url.py:745, recipeparser/io/readers/url.py:763, docs/superpowers/specs/2026-12-29-social-post-links-layouts.md:29`
- reasoning: The normal read may be answered from Jina's stored copy, and _JINA_FRESH_HEADERS exists to skip it. The login page was 619 and 2,097 characters in the layouts file, so the 600-character short-page reread does not reliably catch it. Between the end of the try/except (761) and the return (763) there is a place outside the direct-fetch fallback, so an error raised there leaves read() and reaches the job. _read_via_jina can raise SiteRefusedError, and the spec says that is turned into a plain UrlFetchError.

### Unanchored findings

- **advisory**: Rule 9 recognises the login page only by Jina's title line, but UrlReader.read can also return Instagram's page through the direct fetch, whose text is taken from the body without the title, so a login page read that way still passes as a post with no recipe; the spec should say whether that path is accepted.
  - evidence: `recipeparser/io/readers/url.py:394`
- **advisory**: When a chosen link fails and the post has a partial recipe, the import ends as done and only the log says the full recipe was missed; the spec admits this and defers the wording to Cayenne, so until that lands the degradation is silent to the cook.
  - evidence: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:201`
- **advisory**: A linked page whose facts could not be fetched returns the same empty PageMeta as a page that states no video, so the YouTube post's video is also added when the page's own video is merely unknown.
  - evidence: `recipeparser/adapters/page_fetch.py:322`

### Looked for but did not find

- A second consumer of extract() in production code that chunk_recipes would miss: only core/pipeline.py imports it, apart from the re-export in core/stages/__init__.py
- A second UrlReader caller that the login-page check would affect: only ingest_jobs.py:341 constructs one
- A writer of refusing_hosts other than IngestJobs.note_refusal: none found
- A stall-check hit from the longer read: the checkpoints before each extraction and before the linked read touch the job signal, and the added fetch budgets stay under STALL_MINUTES
- A first GlobalRateLimiter() call in the read overriding a configured rpm: the API passes none
- A path where the carried skip list is mutated between passes, beyond the skipped.append the spec's copy already covers
- A producer inside this repository for expired or wrong-dish links: none, they are external

### Mechanism traces

- **Same-dish test (rule 6)**
  - invalid state: A recipe extracted from the linked page where some telling word of its name is absent from the post's title and author's text
  - producer: `docs/superpowers/specs/2026-12-29-social-post-links-posts.md:45`
  - rung 3 (highest applicable 3); repairs=False
  - hardening rejected because: An expired site, which answers with a page of adverts, fails this. (The links and pages are written by other people; a recipe's source cannot be changed after import, so a wrong page can only be deleted.)
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:83`
- **Completeness test (rule 5)**
  - invalid state: An extraction whose recipe has fewer than three ingredients, or under a third of them with a figure, or a method of one step under 20 words
  - producer: `recipeparser/core/stages/extract.py:115`
  - rung 3 (highest applicable 3); repairs=False
  - hardening rejected because: One saved post's only step was an oven temperature. The post itself is incomplete, so there is no producer here to harden.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:78`
- **One fresh second read of an Instagram login page (rule 9)**
  - invalid state: Text returned for an Instagram address whose Title line is exactly `Login • Instagram`
  - producer: `recipeparser/io/readers/url.py:804`
  - rung 5 (highest applicable 5); repairs=False
  - hardening rejected because: Instagram sometimes answers with its login page, which today passes as a post with no recipe. It is read once more, past Jina's stored copy; if it comes back again, or that read fails, the job says so.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:123`
- **Post's own result stands when the link gives nothing (rule 7)**
  - invalid state: A chosen link whose page could not be read, could not be extracted, or held no passing recipe, while the post kept a partial recipe
  - producer: `recipeparser/io/readers/url.py:757`
  - rung 5 (highest applicable 5); repairs=True
  - hardening rejected because: A partial recipe is imported as today, with the log alone: the app has no words for it yet.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:104`
- **Broad handler around the extraction in post_follow.py**
  - invalid state: An extraction in the read that raised anything other than a cancel or a spent quota
  - producer: `recipeparser/core/stages/extract.py:115`
  - rung 5 (highest applicable 5); repairs=False
  - hardening rejected because: Each extraction already retries inside gemini.py, so the read adds no retry of its own. The handler re-raises a cancel and a spent quota, logs the error with the address, and carries the reason on its line.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:176`
- **A link that never got there stays listed and is not read if chosen (rule 4)**
  - invalid state: A link in the author's text for which final_address raised UrlFetchError, or which ended on a known shortener's own page
  - producer: `recipeparser/io/readers/guarded_fetch.py:300`
  - rung 3 (highest applicable 3); repairs=False
  - hardening rejected because: If the chosen link never got there, it is not read, and rule 7 treats it as a page that could not be read. So a recipe's source is always an address that answered.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:60`
- **Clearing the recipe's own source host from the refusal record**
  - invalid state: A refusing_hosts row for a host whose page has just given an imported recipe
  - producer: `recipeparser/adapters/ingest_jobs.py:645`
  - rung 2 (highest applicable 2); repairs=False
  - hardening rejected because: note_refusal stays the only writer.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-design.md:187`

## Claims

- **C1** [premise] [load-bearing]: html_to_text drops a Markdown link's address and strips underscores from a bare one, so addresses must be taken from the fetched text before it runs.
  - spec citation: `None`
- **C2** [premise] [load-bearing]: A TikTok caption comes from the TikTok reader inside UrlReader, which puts its own "By <author>" line above it.
  - spec citation: `None`
- **C3** [premise] [load-bearing]: A SiteRefusedError sets error_reason site_blocked, so the rule 7 sentence needs a class of its own.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:80`
- **C4** [premise] [load-bearing]: The photo reader already calls the AI in a read, and run sets up the usage log, the quota wait and the cancel signal before the read starts, so an extraction in the read is covered by all three.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C5** [premise] [load-bearing]: By the time the pipeline runs, the post's picture is stored and its Markdown links are gone, so a hook inside the pipeline cannot do this.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C6** [premise] [load-bearing]: A post without a followable link is not extracted in the read and goes to the pipeline as today, short-page error included.
  - spec citation: `None`
- **C7** [premise] [load-bearing]: fetch_page_meta parses only the first million characters of a page while fetch_page_html keeps three million, so a pin's title and source address, which stand past the first million, need the second.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-layouts.md`
- **C8** [premise] [load-bearing]: Each extraction already retries inside gemini.py, so the read needs no retry of its own.
  - spec citation: `None`
- **C9** [premise]: The rule 6 trial kept 12 of 12 right links and accepted 18 of 294 wrong pairings, half the words 53. The trial data is outside the repository; judge it from the rule and the layouts and pairs files.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-layouts.md`
- **C10** [premise] [load-bearing]: No change is needed to the job API's fields, columns, stages or error codes.
  - spec citation: `None`
- **C11** [mandate] [load-bearing]: Fail loud is met: a failed link is logged; it is the job's error when the post gives nothing; the one broad handler logs the error with the address and carries its exemption reason.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C12** [mandate] [load-bearing]: Quota and cancel propagate is met: the one new broad handler follows a clause that re-raises both.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C13** [mandate] [load-bearing]: Fail-loud ratchet is met by raising the baseline for post_follow.py in the same change.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C14** [mandate] [load-bearing]: Layer imports is met: everything new in core/ imports neither io/ nor adapters/.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C15** [mandate] [load-bearing]: Model SDK owners is met: the new modules take the client they are given.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C16** [mandate] [load-bearing]: Module size is met: pipeline.py loses more lines than it gains, url.py gains a few and stays under 1,000.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C17** [mandate] [load-bearing]: State machines: no status is written by this design; the pipeline's machine starts after the read.
  - spec citation: `config/architecture/ARCHITECTURE.md`
- **C18** [shape_fit] [load-bearing]: Reading the linked page reuses UrlReader and fetch_page_meta and adds no second way to read a web page.
  - spec citation: `None`
- **C19** [shape_fit] [load-bearing]: Moving _process_chunk's sequence (convention, extract, reasons for dropped recipes, present_recipes) into chunk_recipes, called by the pipeline and the read, leaves one extraction path.
  - spec citation: `recipeparser/core/pipeline.py:603`
- **C20** [shape_fit] [load-bearing]: Rule 6 uses the words and the plural match of recipeparser/shopping_words.py, made public there, and adds no second folding or plural rule; variations._words stays apart because its own note asks for a new trial on any change.
  - spec citation: `None`
- **C21** [shape_fit] [load-bearing]: final_address uses _page_get's hop loop and adds no third loop; resolve_share_link stays apart because it stops at the first address that is not Google's.
  - spec citation: `recipeparser/io/readers/guarded_fetch.py:244`
- **C22** [shape_fit] [load-bearing]: VIDEO_SOCIAL_HOSTS and site_of move unchanged to core/sites.py and are imported by their present users; is_tiktok calls site_of; post_links.py extends the list for rule 3; core/video.py keeps its own hosts because they say what it can parse.
  - spec citation: `recipeparser/adapters/ai_search/find.py:31`
- **C23** [shape_fit]: Rule 5's completeness test judges an extraction, where the existing is_whole_recipe judges a page's JSON-LD.
  - spec citation: `None`
- **C24** [implementability] [load-bearing]: A new optional field on Chunk can carry the whole result of chunk_recipes, and _process_chunk can use it in place of its own extraction, on a second pass too.
  - spec citation: `recipeparser/core/pipeline.py:603`
- **C25** [implementability] [load-bearing]: The read step has what chunk_recipes needs: text, language facts, base language, client and rate limiter.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C26** [implementability] [load-bearing]: A cancel can be checked between the two pages from inside the read step.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:317`
- **C27** [implementability] [load-bearing]: A new exception class joined to the ones job_error_message shows whole gives its sentence with no error_reason.
  - spec citation: `recipeparser/adapters/ingest_jobs.py:80`
- **C28** [implementability] [load-bearing]: The read can record a linked site's refusal through note_refusal, and run can clear the given host and the host of the recipe's own source when the job ends with a recipe.
  - spec citation: `None`
- **C29** [implementability] [load-bearing]: Each platform's author text can be found where rule 2 says, from what the read can fetch; the layouts file holds the measured places and an invented example of each.
  - spec citation: `docs/superpowers/specs/2026-12-29-social-post-links-layouts.md`
- **C30** [implementability] [load-bearing]: _meta_for decides about the video unchanged, given the page's true count of recipes; the read adds a YouTube post's video, under the taken recipe's name, only where our reader reports no video for the linked page.
  - spec citation: `recipeparser/core/pipeline.py:796`
- **C31** [implementability] [load-bearing]: final_address can be built beside page_get on the same loop, with its proxy fallback and deadline, without reading the body, returning the address that answered or raising UrlFetchError.
  - spec citation: `recipeparser/io/readers/guarded_fetch.py:244`
- **C32** [mechanism_justification] [load-bearing]: The same-dish test (rule 6) exists because links lead to expired sites and pages of other dishes, produced outside this system.
  - spec citation: `None`
- **C33** [mechanism_justification] [load-bearing]: The one fresh second read (rule 9) exists because Instagram sometimes answers with its login page, which Jina may then hold as its copy; standing after the direct-fetch fallback in UrlReader.read, its error reaches the cook.
  - spec citation: `recipeparser/io/readers/url.py:793`
