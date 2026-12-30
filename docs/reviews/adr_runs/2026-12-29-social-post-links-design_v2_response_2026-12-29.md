# ADR response: social post links spec v2

- Spec: `docs/superpowers/specs/2026-12-29-social-post-links-design.md`
- Reviewed commit: `3b857edfdca2279e8de1a6a4a71dddf8ea7797d8`
- Run record: `docs/reviews/adr_runs/2026-12-29-social-post-links-design_v2_2026-12-29.md`
- Declared revision class: **mechanism** (a new shared function, a new failure sentence, rule 9's fresh read)

## Blocking reasons

### C12: Fail loud and the linked page's AI failure

**Resolution:** revised. The handler logs the error with the address and carries its exemption reason. Rule 7 has a
sentence of its own for a page that was read but not extracted. The extra try is gone, since `gemini.py` retries
already. A partial recipe whose link failed is logged, and the spec says the app has no words for it yet.

Command that would falsify: the spec has no sentence, log line or exemption reason for that failure.

```
grep -nE "AI failed on it|the error with the address|bare-except-ok|adds no retry" docs/superpowers/specs/2026-12-29-social-post-links-design.md
```

```
94:- The page was read, but the AI failed on it: "This post links to its recipe at https://…, but the recipe could not be
149:**When the AI fails.** Each extraction already retries inside `recipeparser/gemini.py`, so the read adds no retry of its own.
151:the error with the address, and carries the reason on its line. If the post's own extraction fails, its link is not
175:  `# fail-loud.bare-except-ok: <reason>` and follows a clause that re-raises both errors.
```

### C19: no second extraction path

**Resolution:** revised. The whole composition moves into `chunk_recipes`, which the pipeline and the read both call, and
its whole result travels on the chunk.

Command that would falsify: a second place in the package composes `extract` with `present_recipes` today.

```
git grep -nE "(= |: )(extract|present_recipes)[(]" -- recipeparser
```

```
recipeparser/core/pipeline.py:667:        extraction = extract(
recipeparser/core/pipeline.py:681:            recipes, missed = present_recipes(recipes, chunk.text)
```

### C20: a comparison of names exists already

**Resolution:** revised. Rule 6 uses the words and the plural match of `recipeparser/shopping_words.py`, which meet
"cookies" with "cookie", where `unit_kinds.singular` does not. The spec says why `variations._words` stays apart.
`_meta_for` is reused as it is. Two others do another job: `_normalise_recipe_name` makes a whole-name key for
duplicates, and `normalised_text` compares whole texts. The rule was tried again as it would ship, over the 40 posts and
the invented pairs; the layouts file holds the results.

Command that would falsify: one of the named functions does not exist, or the quoted note is not there.

```
git grep -nE "def (_words|_same_word|_forms|_meta_for)[(]|Changing any of them" -- recipeparser
```

```
recipeparser/core/measure_facts.py:96:def _words(text: str) -> list[str]:
recipeparser/core/pipeline.py:796:def _meta_for(meta: Optional[SourceMeta], title: str, found: int) -> Optional[SourceMeta]:
recipeparser/core/variations.py:10:all 11 known variations with the right original. Changing any of them needs a new trial.
recipeparser/core/variations.py:105:def _words(text: str) -> Set[str]:
recipeparser/io/readers/running_heads.py:139:def _words(text: str, page_number: Optional[int]) -> Optional[str]:
recipeparser/shopping_words.py:26:def _words(text: str) -> List[str]:
recipeparser/shopping_words.py:31:def _forms(word: str) -> set[str]:
recipeparser/shopping_words.py:45:def _same_word(a: str, b: str) -> bool:
```

### C21: which redirect loop is extended

**Resolution:** revised. `final_address` stands beside `page_get` and runs `_page_get`'s loop with its proxy, deadline and
check of every hop, told not to read the body. It returns an address that answered, or raises. `resolve_share_link`
stays, and the spec says how its stop differs.

Command that would falsify: there are other hop loops than the two the spec names.

```
git grep -nE "allow_redirects=" -- recipeparser
```

```
recipeparser/io/readers/guarded_fetch.py:179:                target, headers=page_headers(base_language), timeout=timeout, allow_redirects=False
recipeparser/io/readers/guarded_fetch.py:274:                url, headers=headers, timeout=timeout, allow_redirects=False, proxies=proxies, stream=True
```

### C28: where each platform's author text is

**Resolution:** revised. The layouts file records the measured place in each saved page, with an invented example of each.
A pin's address stands past the first million characters, so it is read through `fetch_page_html` and a new `PageMeta`
field. A page Jina could not read gives no link.

Command that would falsify: `fetch_page_meta` parses a whole pin, or `fetch_page_html` cuts a pin before character 1,362,050.

```
git grep -nE "resp.text\[:1_000_000\]|^_MAX_HTML_CHARS" -- recipeparser
```

```
recipeparser/adapters/page_fetch.py:332:    return page_meta_from_html(resp.text[:1_000_000])
recipeparser/io/readers/url.py:80:_MAX_HTML_CHARS = 3_000_000
```

## Other findings folded in

TikTok's `By <author>` line is left out. The login page is known by its title and read past Jina's copy. A page's body is not read to
learn its address, so a slow page still has one. The social hosts and their test move to `core/`
unchanged. `clean_source_url` decides when two links are one. `note_refusal`
stays the only writer. The dropped recipes' reasons go to the log when the new sentence replaces them. The counts in
"Why" now agree with the posts file. The provenance label (S15) is filed in Cayenne when this lands.

## Sentence-type sweep

| Type | Result |
|---|---|
| T1 population claims | The users of `site_of` and `VIDEO_SOCIAL_HOSTS` come from `git grep -nE "site_of\|VIDEO_SOCIAL_HOSTS" -- recipeparser scripts tests`. |
| T1, continued | "One new broad handler" and "the only writer" stand; each is about this design or shown by `git grep -n "def note_refusal"`. |
| T2 counts | The post counts have a per-post table in the posts file; the layout counts have one in the layouts file. |
| T3 universals | "Every fetch and AI call" in `post_follow.py` is a requirement on the build. "None of these layouts" for a direct fetch follows from what the layouts are: Jina's own lines. |
| T4 tool behaviour | Layouts are recorded per page; the invented examples become test fixtures. |
| T5 named functions | Each named existing function was found with `git grep -n "def <name>"`. |
| T6 doctrine | Fail loud, the ratchet and S15 are quoted beside the inference. |
| T7 completeness | The pipeline tests that replace `extract` are given as a command, not a list. |
