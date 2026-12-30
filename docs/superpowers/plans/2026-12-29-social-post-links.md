# Social post links Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status:** Done. Tasks 1 to 9 built 2026-12-29; Task 10 done 2026-12-30.

**Merged:** PR #335 (https://github.com/IanDBallard/RecipeParser/pull/335), merged 2026-12-30T15:32:13Z (`ec7d29c4`), onto `master`, and deployed the same day as 9.83.0. Its Cayenne twin, documents only, is [Cayenne#940](https://github.com/IanDBallard/Cayenne/pull/940), merged 2026-12-30. One rule was added to the design while building: when the link labelled as the recipe cannot be used, no other link is followed (rule 4). Left for later: a label in the app saying that a recipe came from the link in a post (Cayenne F-1161), and recipes that are only in a video (Cayenne F-1091).

**Goal:** When an imported social post has no complete recipe but its author links to one, import that recipe.

**Architecture:** The job's read step reads the post, finds the author's links (pure rules in `core/`), follows them, reads the chosen page and extracts it. The result travels on the chunk, so the pipeline does not ask the AI again. Four pieces of existing code move first so that nothing is copied.

**Tech Stack:** Python 3.14, requests, pydantic v2, google-genai (faked in tests), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-29-social-post-links-design.md` (v4, cleared by the owner). Its three data files share its name: `-posts.md`, `-layouts.md`, `-pairs.md`. "Rule N" below is the spec's.

## Global Constraints

- Work in this worktree, branch `feat/social-post-links`. **Each push, pull request, merge and paid run needs the owner's yes.** Never check out or pull the main checkout.
- `PY` below is `C:/Users/iball/Arduino/Projects/RecipeParser/RecipeParser/.venv/Scripts/python.exe`, run from this worktree's root.
- Before each commit: `$PY -m pytest tests/ -q -n 6` and `ruff check .` pass. At the start: 10,272 passed, 42 skipped (2026-12-29, about four minutes), so run a task's own test files while working and the whole suite once before its commit. No new `mypy` finding in a touched file.
- `core/` imports neither `io/` nor `adapters/`. No module crosses 1,000 lines (`core/pipeline.py` is at 991, `io/readers/url.py` at 910).
- No shims: what moves is imported from its new home, and nothing is re-exported from the old one.
- `JobCancelledError` and `DailyQuotaExhaustedError` always propagate. Only one new broad handler, in `post_follow.py`.
- No test calls the network or the AI. No text, name or address of a real post goes into a test: invent it, as `-layouts.md` does.
- No change to the job API's fields, columns, stages or error codes.
- Commit messages end `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Plan rulings

What the spec leaves to the builder.

| # | Question | Ruling | Why |
|---|---|---|---|
| R1 | Two addresses run together (`https://a.com/soup/https://b.com/x`) | Split at an inner `http://` or `https://`, unless `=` stands before it | An address inside another's query is one address |
| R2 | An address without `http(s)://` (`www.a.com/soup`) | Not a link; the post imports as now | The trial never measured these, and "when unsure, follow nothing" |
| R3 | Words inside a Markdown label | They count as words before the link, unless the label is itself an address | `[Full recipe](https://…)` labels its link |
| R4 | "Recipe" in other languages | `recipe`, `receta`, `rezept`, `recette`, `ricetta`, `receita`, `recept` | The list the trial used |
| R5 | Two links labelled as the recipe | Go on to rule 4's points 2 and 3, over all the links | "The one link labelled" |
| R6 | Section headings (`**Sauce**`) in rule 5 | Neither an ingredient nor a step (`headings.is_bold_heading`) | A heading holds no amount |
| R7 | A linked page with no text left after `html_to_text` | It held no recipe: rule 7's third sentence, and no AI call | `extract` refuses blank text |
| R8 | Skip reasons of the linked page when a recipe is taken | Logged, not carried | Rule 8 |
| R9 | `t.co` | A shortener, not a social site | It leads anywhere |
| R10 | Release number | The next free minor version when the pull request opens | RecipeParser#333 already claims 9.82.0 |

## Review Focus

1. YouTube's shortened counts (`1.2K Likes 3M Views`): the description is still found. Task 7.
2. A malformed address in a caption (`https://[bad/x`): left out, never a crash that fails the import. Task 7.
3. The cook cancels while links are being followed: no linked page is read and the job ends as cancelled. Task 8.
4. The linked site refuses us and the post holds a partial recipe: the partial recipe still imports, and the refusal is recorded. Task 8.
5. The linked page is nothing but pictures: the cook gets a sentence, not a crash. Task 8.

## File Structure

| File | Responsibility | Change |
|---|---|---|
| `recipeparser/core/markdown_links.py` | Markdown links in one pass | moved from `io/readers/_markdown_links.py` |
| `recipeparser/core/sites.py` | which listed site a host is on | new: `VIDEO_SOCIAL_HOSTS`, `site_of`, moved |
| `recipeparser/shopping_words.py` | words of a food | `_words` → `plain_words`, `_same_word` → `same_word` |
| `recipeparser/core/chunk_recipes.py` | the recipes a chunk's text holds | new, moved out of `_process_chunk` |
| `recipeparser/core/models.py`, `recipeparser/core/pipeline.py` | `Chunk.carried`, and its use | modified |
| `recipeparser/io/readers/guarded_fetch.py` | `final_address` | modified |
| `recipeparser/io/readers/url.py` | two `PageMeta` fields; the login page | modified |
| `recipeparser/adapters/page_fetch.py` | `read_page` | modified |
| `recipeparser/core/post_recipe.py` | rules 5 and 6 | new, pure |
| `recipeparser/core/post_links.py` | rules 1 to 4 | new, pure |
| `recipeparser/adapters/post_follow.py` | every fetch and AI call; rules 7 and 8 | new |
| `recipeparser/exceptions.py` | `PostLinkError` | modified |
| `recipeparser/adapters/ingest_jobs.py` | calls the above; clears refusals | modified |
| `recipeparser/config.py` | the numbers of rules 4 and 5 | modified |

---

### Task 1: Move the shared pieces

**Files:**
- Move: `recipeparser/io/readers/_markdown_links.py` → `recipeparser/core/markdown_links.py`
- Create: `recipeparser/core/sites.py`; Test: `tests/unit/test_sites.py`
- Modify: `recipeparser/adapters/page_fetch.py`, `recipeparser/io/readers/mela.py`, `recipeparser/io/readers/tiktok.py`, `recipeparser/adapters/ai_search/find.py`, `recipeparser/adapters/ai_search/look.py`, `scripts/look_goldens.py`, `recipeparser/shopping_words.py`, `tests/unit/readers/test_hostile_text.py`, `tests/unit/ai_search/test_find.py`

**Interfaces:**
- Produces: `markdown_links.links`, `replace_links`, `Link` (unchanged); `sites.VIDEO_SOCIAL_HOSTS: frozenset[str]`; `sites.site_of(host: str, sites: Iterable[str]) -> str | None`; `shopping_words.plain_words(text: str) -> List[str]`; `shopping_words.same_word(a: str, b: str) -> bool`.

- [ ] **Step 1: Write the failing test** in `tests/unit/test_sites.py`

```python
from recipeparser.core.sites import VIDEO_SOCIAL_HOSTS, site_of


def test_site_of_takes_the_site_and_its_subdomains_only() -> None:
    assert site_of("m.youtube.com", VIDEO_SOCIAL_HOSTS) == "youtube.com"
    assert site_of("tiktok.com", VIDEO_SOCIAL_HOSTS) == "tiktok.com"
    assert site_of("nottiktok.com", VIDEO_SOCIAL_HOSTS) is None
```

- [ ] **Step 2: Run it.** `$PY -m pytest tests/unit/test_sites.py -q`. Expected: FAIL, no module `recipeparser.core.sites`.
- [ ] **Step 3: Move the code.** Use `git mv` for the Markdown module. The two names go to `sites.py` with their bodies unchanged; `is_tiktok` becomes `site_of(host_of(url), ("tiktok.com",)) is not None`. Rename the two functions inside `shopping_words.py`. Point every importer at the new home.
- [ ] **Step 4: Check nothing is left behind.** `git grep -nE "_markdown_links|look import.*site_of|find import.*VIDEO_SOCIAL_HOSTS|\b_same_word\b" -- '*.py'`. Expected: no line. Check the multi-line imports in `find.py`, `look_goldens.py` and `test_find.py` by eye.
- [ ] **Step 5: Run everything** (Global Constraints). Expected: the starting count plus 1.
- [ ] **Step 6: Commit** `refactor: Markdown links, site lists and food words can be used from core`

### Task 2: One way to take recipes from a text

**Files:**
- Create: `recipeparser/core/chunk_recipes.py`; Test: `tests/unit/test_chunk_recipes.py`
- Modify: `recipeparser/core/models.py` (`Chunk`), `recipeparser/core/pipeline.py:654-690`
- Modify tests that patch `recipeparser.core.pipeline.extract`: `tests/unit/readers/test_measure_archives.py:556`, `tests/unit/test_ingest_cancel.py:333,357`, `tests/unit/test_pipeline.py:177`, `tests/unit/test_pipeline_language.py:148` → `recipeparser.core.chunk_recipes.extract`

**Interfaces:**
- Produces:

```python
class ChunkRecipes(NamedTuple):
    recipes: List[RecipeExtraction]  # kept, in the text's order
    skipped: List[str]               # a reason for each one dropped
    found: int                       # how many the text held, dropped ones included

def chunk_recipes(chunk: Chunk, said: ChunkLanguage, base_language: str, *,
                  client: Any, limiter: Optional[GlobalRateLimiter]) -> ChunkRecipes: ...
```

- `Chunk.carried: Optional["ChunkRecipes"] = None`, its type imported under `TYPE_CHECKING`. Its docstring entry: what the read already took from this chunk's text; the pipeline uses it and does not extract again.

- [ ] **Step 1: Write the failing tests.** In `test_chunk_recipes.py`, with `extract` patched at `recipeparser.core.chunk_recipes.extract`:

```python
def test_found_counts_the_dropped_recipes_and_each_has_a_reason():
    # extract → Extraction([soup], ["Rewritten Pie"], ("Tarte",)); soup's lines stand in the chunk's text
    taken = chunk_recipes(chunk, ChunkLanguage("en", None), "en", client=None, limiter=None)
    assert [r.name for r in taken.recipes] == ["Lentil Soup"]
    assert taken.found == 3
    assert taken.skipped == [
        "ingredient lines did not match the source: Rewritten Pie",
        "it was translated instead of copied: Tarte",
    ]


def test_another_apps_entry_keeps_a_recipe_that_is_only_a_title():
    # an InputType.PAPRIKA_LEGACY chunk; extract → one recipe with a name and nothing else
    assert len(taken.recipes) == 1 and taken.skipped == []
```

In `test_pipeline.py`:

```python
def test_a_carried_result_is_used_and_the_text_is_not_extracted_again():
    # chunk.carried = ChunkRecipes([soup], ["Pie: dropped"], 2); extract patched to raise AssertionError
    # → one recipe written, "Pie: dropped" reported as skipped, and EXTRACTING still announced


def test_a_second_pass_over_a_carried_chunk_reports_its_skip_reasons_once():
    # refine raises a retryable error for the whole first pass, then succeeds
    assert chunk.carried.skipped == ["Pie: dropped"]  # the pipeline copied it before adding to it
```

- [ ] **Step 2: Run them.** Expected: FAIL, no module `recipeparser.core.chunk_recipes`.
- [ ] **Step 3: Move the sequence.** The block from `extraction = extract(` to `skipped += missed` moves into `chunk_recipes`, with its comments and its `plain_text` condition. `_process_chunk` keeps computing `said`, announcing `EXTRACTING` and logging "no recipes kept". It takes `chunk.carried` when that is not None, else calls `chunk_recipes`, and starts `skipped` as `list(taken.skipped)`.
- [ ] **Step 4: Run everything.** Expected: pass, with only the patch address changed in existing tests. `wc -l recipeparser/core/pipeline.py` is below 991.
- [ ] **Step 5: Commit** `refactor(pipeline): the recipes of a chunk are taken in one function, and a read may carry them`

### Task 3: The address a link ends at

**Files:**
- Modify: `recipeparser/io/readers/guarded_fetch.py:185-300`; Test: `tests/unit/readers/test_final_address.py`

**Interfaces:**
- Produces: `final_address(url: str, *, base_language: str, timeout: float = 15, total: float = 30) -> str`. The address of the page that answered without redirecting, whatever its status. Raises `UrlFetchError`.

- [ ] **Step 1: Write the failing tests**, with `_Response` and the autouse fixture as in `test_page_get.py`; give the stand-in a `url` attribute.

```python
def test_it_follows_every_redirect_and_reads_no_body():
    # 301 → 302 → 200; raw is a mock whose read1 raises AssertionError
    assert final_address("https://sho.rt/a", base_language="en") == "https://example.com/soup"

@pytest.mark.parametrize("status", [403, 404, 500])
def test_a_page_that_answers_with_an_error_is_still_where_the_link_ends(status): ...

def test_a_redirect_to_a_private_address_is_refused():
    # 302 to http://127.0.0.1/ → UrlFetchError "is not a public web address.", one GET made

def test_it_gives_up_after_too_many_redirects(): ...      # UrlFetchError "redirected too many times."

def test_a_proxy_that_cannot_be_reached_is_skipped(): ... # PAGE_FETCH_PROXY set; ProxyError, then 200

def test_the_response_is_closed(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL, `final_address` cannot be imported.
- [ ] **Step 3: Implement.** `_page_get` gains `read_body: bool`. The session, watchdog and proxy-then-direct block of `page_get` becomes `_guarded_get(url, *, timeout, max_bytes, total, base_language, read_body) -> requests.Response`, and both public functions call it. `final_address` returns `response.url`.
- [ ] **Step 4: Run** `$PY -m pytest tests/unit/readers -q`, then everything. Expected: pass, with `test_page_get.py` unchanged.
- [ ] **Step 5: Commit** `feat(fetch): find the address a link ends at without downloading the page`

### Task 4: One function reads a page into a chunk

**Files:**
- Modify: `recipeparser/adapters/page_fetch.py`, `recipeparser/adapters/ingest_jobs.py:317-418`, `recipeparser/io/readers/url.py` (`PageMeta`, `page_meta_from_html`)
- Test: `tests/unit/test_read_page.py`, `tests/unit/readers/test_page_meta.py`
- Repoint the tests that patch `ingest_jobs.UrlReader` or `ingest_jobs.fetch_page_meta` to `page_fetch`: `git grep -nE "ingest_jobs.{1,4}(UrlReader|fetch_page_meta)" -- tests` lists them (`test_api.py`, `test_api_food_check.py`, `test_ingest_base_language.py`, `test_refusing_hosts.py`)

**Interfaces:**
- Produces, in `page_fetch.py`:

```python
@dataclass(frozen=True)
class ReadPage:
    chunk: Chunk     # ready for the pipeline, but for its picture
    raw: str         # the text as the reader returned it, before html_to_text
    meta: PageMeta

async def read_page(url: str, *, base_language: str) -> ReadPage: ...  # raises UrlFetchError, SiteRefusedError
```

- `PageMeta.og_title: Optional[str] = None` (`og:title`) and `PageMeta.pin_source: Optional[str] = None` (`pinterestapp:source`, else `og:see_also`; None unless `is_absolute_http`).
- In `IngestJobs`: `async def _store_page_picture(self, page: ReadPage, url: str, client: Any, base_language: str, pictures_lost: List[LostPicture]) -> Optional[str]`, the present picture loop moved unchanged.

- [ ] **Step 1: Write the failing tests**

```python
def test_read_page_keeps_the_text_as_read_beside_the_chunks():
    # UrlReader.read → "Soup [recipe](https://example.com/a_b)"; fetch_page_meta → a description and language "de"
    page = asyncio.run(read_page("https://example.com/x", base_language="en"))
    assert page.raw == "Soup [recipe](https://example.com/a_b)"
    assert page.chunk.text == "Soup recipe"
    assert (page.chunk.source_url, page.chunk.citation.title) == ("https://example.com/x", "example.com")
    assert page.chunk.stated_language == "de" and page.chunk.image_url is None


def test_a_pins_title_and_source_are_found_past_the_first_million_characters():
    html = "<html><body>" + "x" * 1_200_000 + (
        '<meta property="og:title" content="Lemon &amp; Lentil Soup">'
        '<meta name="pinterestapp:source" content="https://example.com/lemon-lentil-soup">')
    meta = page_meta_from_html(html)
    assert (meta.og_title, meta.pin_source) == ("Lemon & Lentil Soup", "https://example.com/lemon-lentil-soup")


def test_a_pins_source_falls_back_to_see_also_and_refuses_what_is_no_web_address(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL, `read_page` cannot be imported.
- [ ] **Step 3: Implement.** Move the code. `_read` becomes: resolve the share link, `read_page`, `_store_page_picture`, and the chunk with its `image_url` (`dataclasses.replace`). A pasted text builds its own chunk as now.
- [ ] **Step 4: Run everything.** Expected: pass, with only the patch addresses changed in existing tests.
- [ ] **Step 5: Commit** `refactor(import): one function reads a page into a chunk`

### Task 5: An Instagram login page is not a post (rule 9)

**Files:**
- Modify: `recipeparser/io/readers/url.py` (`UrlReader.read`); Test: `tests/unit/readers/test_url_instagram_login.py`

**Interfaces:**
- Consumes: `sites.site_of` (Task 1). Produces: nothing new; `UrlReader.read` raises `UrlFetchError` for a login page.

- [ ] **Step 1: Write the failing tests**, with `page_gets`. `LOGIN = "Title: Login • Instagram\n\nURL Source: https://www.instagram.com/p/x/\n\n" + "Log in. " * 200`.

```python
def test_a_login_page_is_read_once_more_past_the_stored_copy():
    # answers: LOGIN, then a post → the post's text; the second GET has headers {"x-no-cache": "true"}

@pytest.mark.parametrize("second", ["the login page again", "HTTP 500", "HTTP 451", "a bot challenge"])
def test_a_second_login_page_or_a_failed_read_asks_for_the_caption(second):
    with pytest.raises(UrlFetchError, match="copy the caption and paste it") as failed: ...
    assert not isinstance(failed.value, SiteRefusedError)  # it would record all of Instagram as refusing

def test_the_same_title_on_another_site_is_left_alone(): ...  # one GET, the text returned
```

- [ ] **Step 2: Run them.** Expected: FAIL, the login text is returned.
- [ ] **Step 3: Implement** after the `try`/`except` that falls back to the direct fetch, so that the error reaches the job. The login page is an `instagram.com` address whose first line is exactly `Title: Login • Instagram`. The message: `answered with its login page. Open the post in Instagram, copy the caption and paste it in place of the link.`
- [ ] **Step 4: Run everything.** Expected: pass; `url.py` stays under 1,000 lines.
- [ ] **Step 5: Commit** `fix(import): Instagram's login page is not read as a post`

### Task 6: Complete, and the same dish (rules 5 and 6)

**Files:**
- Create: `recipeparser/core/post_recipe.py`; Test: `tests/unit/test_post_recipe.py`; Modify: `recipeparser/config.py`

**Interfaces:**
- Consumes: `shopping_words.plain_words`, `same_word` (Task 1).
- Produces:

```python
ADDRESS: Pattern[str]                                # an http(s) address, up to a space, quote or bracket
def without_addresses(text: str) -> str: ...
def words_in_post(text: str) -> List[str]: ...       # NFKC, then plain_words
def telling_words(text: str) -> List[str]: ...       # words_in_post without filler, each once, in order
def is_complete(recipe: RecipeExtraction) -> bool: ...
def is_same_dish(name: str, post_text: str) -> bool: ...
def best_match(recipes: Sequence[RecipeExtraction], post_text: str) -> Optional[RecipeExtraction]: ...
```

- `config.py`: `POST_MIN_INGREDIENTS = 3`, `POST_MIN_MEASURED_SHARE = 1 / 3`, `POST_MIN_STEPS = 2`, `POST_MIN_STEP_WORDS = 20`.

- [ ] **Step 1: Write the failing tests.** Copy all 40 rule 6 rows of `-pairs.md` into a parametrized test whose expected value is the **Rule** column, not "Same dish". Then:

```python
@pytest.mark.parametrize("ingredients,steps,complete", [
    (["200 g lentils", "salt", "lemon"], ["Boil.", "Serve."], True),       # a third hold a figure
    (["½ onion", "salt", "lemon"], ["Boil.", "Serve."], True),             # a fraction sign counts
    (["200 g lentils", "salt"], ["Boil.", "Serve."], False),
    (["lentils", "salt", "lemon"], ["Boil.", "Serve."], False),
    (["1 onion", "salt", "lemon", "oil"], ["Boil.", "Serve."], False),     # a quarter
    (["1 onion", "salt", "lemon"], ["Bake at 180C"], False),
    (["1 onion", "salt", "lemon"], [" ".join(["stir"] * 20)], True),
    (["**Soup**", "1 onion", "salt"], ["Boil.", "Serve."], False),         # a heading is no ingredient
    (["1 onion", "salt", "lemon"], ["**Soup**", "Boil."], False),          # nor a step
])
def test_is_complete(ingredients, steps, complete): ...


@pytest.mark.parametrize("name,post,same", [
    ("Easy Recipe", "easy recipe for soup", False),                        # nothing but filler
    ("Lemon Lentil Soup", "https://a.com/lemon-lentil-soup", False),       # a link cannot vouch for itself
    ("Chocolate Chip Cookies", "a chocolate chip cookie", True),
    ("Crème Brûlée", "creme brulee tonight", True),
    ("Pecan Pie Cobbler", "\U0001d5e3\U0001d5f2\U0001d5f0\U0001d5ee\U0001d5fb pie cobbler", True),  # styled letters
    ("Pecan Pie Cobbler", "sorted! #bestpecanpiecobbler", True),
    ("Brownies", "#browniesandmore", False),                               # one word needs the word itself
])
def test_is_same_dish(name, post, same): ...


def test_the_match_with_the_most_telling_words_wins_and_an_incomplete_one_never_does():
    # post "creamy chicken and bacon pasta"; page: "Chicken Pasta", "Creamy Chicken Bacon Pasta",
    # and "Creamy Chicken and Bacon Pasta" with no steps → "Creamy Chicken Bacon Pasta"

def test_of_equals_the_first_on_the_page_is_taken(): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL, no module `recipeparser.core.post_recipe`.
- [ ] **Step 3: Implement.** The filler is rule 6's whole list, as a frozenset. A digit or fraction sign is `str.isnumeric()`. Blank lines never count. A hashtag is `#(\w+)` in the NFKC text; it matches when it contains the joined telling words, or the joined words of the whole name.
- [ ] **Step 4: Run everything.** Expected: pass, with the 40 pairs equal to their Rule column.
- [ ] **Step 5: Commit** `feat(import): tell a complete recipe, and whether a page's recipe is the post's dish`

### Task 7: The author's links, and which one (rules 1 to 4)

**Files:**
- Create: `recipeparser/core/post_links.py`; Test: `tests/unit/test_post_links.py`; Modify: `recipeparser/config.py`

**Interfaces:**
- Consumes: Task 1's `links`, `site_of`, `VIDEO_SOCIAL_HOSTS`, `same_word`; Task 6's `ADDRESS`, `without_addresses`, `telling_words`, `words_in_post`; `citation.host_of`, `clean_source_url`.
- Produces:

```python
Platform = Literal["instagram", "facebook", "youtube", "pinterest", "tiktok"]

class AuthorText(NamedTuple):
    title: str
    text: str

class PostLink(NamedTuple):
    address: str
    before: str            # at most eight words, never past the link before it
    reached: bool = True   # False: it never got there, and must not be read

def platform_of(url: str) -> Optional[Platform]: ...
def author_text(platform: Platform, raw: str) -> Optional[AuthorText]: ...  # None: its place was not found
def pin_text(og_title: Optional[str], pin_source: Optional[str]) -> Optional[AuthorText]: ...  # None when both are
def post_links(text: str) -> List[PostLink]: ...    # rule 3 applied, each address once, the first ten
def settled(links: Sequence[PostLink], ends: Sequence[Optional[str]]) -> List[PostLink]: ...
def choose(links: Sequence[PostLink], title: str) -> Optional[PostLink]: ...
```

- `settled` takes where each link ended (None: it never got there). It marks a None, or an address on a known shortener, as not reached under the address the author wrote. It applies rule 3 and the count-once rule again.
- `config.py`: `POST_LINKS_MAX = 10`, `POST_LINK_TIMEOUT_S = 15`, `POST_LINKS_TOTAL_S = 30`, `POST_WORDS_BEFORE_LINK = 8`.

- [ ] **Step 1: Write the failing tests.** Use the invented layouts of `-layouts.md` as fixtures, and its rule 4 table from `-pairs.md` as a parametrized test (each text through `post_links`, then `choose`). The "Right link" column is the expected value except for the three cases the file names: "Lentil Soup in Bread Bowls" and "Chicken Tacos" give None, and "Shrimp Curry" gives the knife link. Then:

```python
@pytest.mark.parametrize("url,platform", [
    ("https://youtu.be/abc", "youtube"), ("https://pin.it/abc", "pinterest"),
    ("https://www.pinterest.co.uk/pin/1/", "pinterest"), ("https://de.pinterest.com/pin/1/", "pinterest"),
    ("https://fb.watch/x/", "facebook"), ("https://vm.tiktok.com/x/", "tiktok"),
    ("https://example.com/instagram.com", None), ("https://notpinterest.com/pin/1", None),
])
def test_platform_of(url, platform): ...


def test_a_strangers_link_in_a_comment_is_not_the_authors():
    author = author_text("instagram", INSTAGRAM)
    assert author.title == "Lemon lentil soup 🍋"
    assert [l.address for l in post_links(author.text)] == ["https://example.com/lemon-lentil-soup"]


def test_youtubes_redirect_is_unwrapped_and_its_cut_label_is_no_link(): ...
    # title "Lemon Lentil Soup"; one link, https://example.com/lemon-lentil-soup, before ending "Recipe:"

@pytest.mark.parametrize("counts", ["120 Likes 4,500 Views Dec 1 2026", "1.2K Likes 3M Views Dec 1 2026"])
def test_the_description_is_found_under_either_kind_of_count(counts): ...

def test_a_description_without_more_ends_at_the_repeated_title(): ...
def test_tiktoks_by_line_is_not_the_title(): ...            # and a caption without one keeps its first line
@pytest.mark.parametrize("platform", ["instagram", "facebook", "youtube"])
def test_a_page_without_its_layout_has_no_author_text(platform): ...  # None

@pytest.mark.parametrize("text,addresses", [
    ("https://a.com/soup/https://b.com/x", ["https://a.com/soup/", "https://b.com/x"]),
    ("https://a.com/go?u=https://b.com/x", ["https://a.com/go?u=https://b.com/x"]),
    ("https://a.com/lemon-len...", []), ("https://[bad/x and https://a.com/soup.", ["https://a.com/soup"]),
    ("www.a.com/soup", []), ("https://a.com/x_y_z", ["https://a.com/x_y_z"]),
    ("https://a.com/soup?utm_source=ig https://a.com/soup", ["https://a.com/soup?utm_source=ig"]),
    ("https://a.com/", []), ("https://a.com/shop/pan", []), ("https://linktr.ee/x", []),
    ("https://www.amazon.co.uk/dp/1", []), ("https://amzn.to/x", []), ("https://vimeo.com/1", []),
    ("https://pin.it/x", []), ("https://threads.net/@x", []), ("https://bit.ly/x", ["https://bit.ly/x"]),
])
def test_post_links(text, addresses): ...

def test_no_more_than_ten_links_and_eight_words_before_each(): ...

def test_a_link_that_ends_on_a_social_site_is_dropped_and_two_ends_alike_count_once(): ...
def test_a_shorteners_own_page_was_never_reached():
    assert settled([PostLink("https://bit.ly/x", "Recipe:")], ["https://bit.ly/warning"]) == [
        PostLink("https://bit.ly/x", "Recipe:", reached=False)]

@pytest.mark.parametrize("before", ["Full recipe", "RECIPE 👇", "Receta:", "Loaf recipe ->"])
def test_the_one_labelled_link_wins(before): ...            # over a link that shares more words with the title
@pytest.mark.parametrize("before", ["More easy recipe", "another recipes", "Recipe book here"])
def test_what_is_no_label(before): ...
```

- [ ] **Step 2: Run them.** Expected: FAIL, no module `recipeparser.core.post_links`.
- [ ] **Step 3: Implement.** Instagram and Facebook: from `Title: ` at the very start to the line `URL Source:`; Instagram's `<account> on Instagram: "…"` is unwrapped; the title is the first line, `without_addresses`. YouTube: the last `<n> Likes <n> Views <date>` line, the last `##` heading before it, to the nearer of `...more` and the repeated title. An address loses trailing `.,;:!?'"*`. Score for rule 4's point 3: how many `telling_words(title)` meet, by `same_word`, a word of the address's host, its path (percent-decoded) or `before`. Rule 3's own lists, beside `VIDEO_SOCIAL_HOSTS`:

| List | Hosts |
|---|---|
| Social | `youtu.be`, `pin.it`, `fb.watch`, `fb.com`, `fb.me`, `threads.net`, `threads.com`, `twitter.com`, `snapchat.com`, `whatsapp.com`, `wa.me`, `t.me`, `discord.gg`, `discord.com`, `linkedin.com`, and Pinterest's country addresses |
| Video | `vimeo.com`, `dailymotion.com`, `twitch.tv` |
| Link in bio | `linktr.ee`, `beacons.ai`, `bio.link`, `lnk.bio`, `linkin.bio`, `stan.store`, `campsite.bio`, `taplink.cc`, `msha.ke`, `hoo.be`, `solo.to`, `allmylinks.com`, `linkpop.com`, `snipfeed.co` |
| Shops | `amazon.*`, `ebay.*`, `amzn.to`, `a.co`, `etsy.com`, `payhip.com`, `gumroad.com`, `ko-fi.com`, `patreon.com`, `walmart.com`, `target.com`, `shopify.com`, `myshopify.com`, `liketk.it`, `shopltk.com`, `ltk.app`, and any path under `/shop/` or `/store/` |
| Known shorteners (followed) | `bit.ly`, `tinyurl.com`, `t.co`, `ow.ly`, `buff.ly`, `is.gd`, `rb.gy`, `cutt.ly`, `shorturl.at`, `goo.gl`, `rebrand.ly`, `tiny.cc`, `s.id`, `bl.ink` |

- [ ] **Step 4: Run everything.** Expected: pass.
- [ ] **Step 5: Commit** `feat(import): find the links in a post's own text and choose the recipe's`

### Task 8: Follow the link (rules 7 and 8, and the order in the read)

**Files:**
- Create: `recipeparser/adapters/post_follow.py`; Test: `tests/unit/test_post_follow.py`
- Modify: `recipeparser/exceptions.py`, `config/architecture/fail_loud_ratchet.json` (`"recipeparser/adapters/post_follow.py": 1`)

**Interfaces:**
- Consumes: `read_page`, `ReadPage` (Task 4), `chunk_recipes` (Task 2), `final_address` (Task 3), Tasks 6 and 7, `fetch_page_html`, `page_meta_from_html`, `canonical_video`, `video_title`, `url_source_meta`, `chunk_language`.
- Produces:

```python
async def follow_post(post: ReadPage, *, client: Any, base_language: str,
                      note_refusal: Callable[[str, bool], None]) -> ReadPage:
    """The page whose recipe goes on: the linked one with its result carried, else the post."""

class PostLinkError(RecipeParserError):  # exceptions.py
    def __init__(self, address: str, cause: Literal["unread", "ai_failed", "no_recipe"]) -> None: ...
```

- [ ] **Step 1: Write the failing tests.** Patch `read_page`, `final_address`, `chunk_recipes` and `fetch_page_html` in `recipeparser.adapters.post_follow`. One test for each row; "same post" means the returned page is the post, and `carried` is its chunk's.

| Test | Given | Then |
|---|---|---|
| `not_a_social_post` | `https://example.com/x` | same post; nothing fetched or extracted |
| `no_links` | a caption without one | same post, `carried` None, nothing extracted |
| `layout_not_found` | Instagram text without `Title:` | the same, and the log names `instagram` |
| `complete_post` | complete recipe, one link | same post, its result carried; no link followed |
| `linked_recipe` | no recipe; page has the dish | linked page; `carried.recipes` is that recipe, `skipped == []`, `found` the page's true count |
| `source_is_where_the_link_ended` | `bit.ly` link | `read_page` is called with the final address |
| `several_on_the_page` | three, one the dish | that one carried, `found == 3`, the other names logged |
| `none_chosen` | a tie | same post, its result carried |
| `pin_first` | a pin with a source | the linked page is extracted first; the pin's text never is |
| `pin_not_fetched` | `fetch_page_html` raises `UrlFetchError` | same post, `carried` None, logged |
| `pin_link_failed` | linked page unreadable, pin has a recipe | same post, the pin's result carried |
| `pin_extraction_failed_too` | the pin's extraction raises as well | `PostLinkError`, `unread` |
| `post_extraction_failed` | raises `RuntimeError` | same post, `carried` None, no link followed |
| `partial_post_dead_link` | partial recipe; `read_page` raises | same post, partial result carried, address and reason logged |
| `partial_post_refusing_site` | the same, `SiteRefusedError(host="example.com")` | as above, and `note_refusal("example.com", True)` |
| `nothing_and_unread` | no recipe; `read_page` raises | `PostLinkError`, `unread` |
| `never_got_there` | `final_address` raises | `PostLinkError`, `unread`, with the author's address; `read_page` not called for it |
| `ai_failed_on_the_page` | linked extraction raises | `PostLinkError`, `ai_failed` |
| `wrong_dish`, `expired_site` | another name; a page of adverts | `PostLinkError`, `no_recipe` |
| `page_of_pictures` | linked chunk text is `""` | `PostLinkError`, `no_recipe`; no extraction (R7) |
| `youtube_video_kept` | YouTube post; page states no video | `chunk.meta.video.address` is the post's `canonical_video`; `meta.recipe_name` is the taken name |
| `page_video_wins` | the page states one | it is unchanged |
| `cancel_while_following` | the signal is cancelled inside `final_address` | `JobCancelledError`; `read_page` not called |
| `cancel_before_extraction` | cancelled inside `read_page` | `JobCancelledError`; the page is not extracted |
| `quota_spent` | either extraction raises `DailyQuotaExhaustedError` | it propagates |
| `slow_link` | one `final_address` never answers, `POST_LINKS_TOTAL_S` patched to 0.2 | returns in time; that link is not reached |

And the three sentences, whole:

```python
def test_the_sentences():
    a = "https://example.com/soup"
    assert str(PostLinkError(a, "unread")) == (
        "This post links to its recipe at https://example.com/soup, but that page could not be read. "
        "Open it and paste the recipe's text.")
    assert str(PostLinkError(a, "ai_failed")) == (
        "This post links to its recipe at https://example.com/soup, but the recipe could not be taken from "
        "that page just now. Try again later, or open it and paste the recipe's text.")
    assert str(PostLinkError(a, "no_recipe")) == (
        "This post links to https://example.com/soup, but no recipe for this dish was found there. "
        "If you can see one, open it and paste the recipe's text.")
```

- [ ] **Step 2: Run them.** Expected: FAIL, no module `recipeparser.adapters.post_follow`.
- [ ] **Step 3: Implement the spec's "Order in the read", steps 1 to 5.**
  - Following uses the pattern of `check_pages` (`adapters/ai_search/recipe_pages.py:66`): a pool, one deadline of `POST_LINKS_TOTAL_S`, `shutdown(wait=False, cancel_futures=True)`, an answer for each future. A `UrlFetchError` is logged; any other error is logged with its traceback; both are "never got there". The wait runs in `asyncio.to_thread`.
  - Extraction runs `chunk_recipes` in `asyncio.to_thread` with `GlobalRateLimiter()`, after a `job_signal.checkpoint()`. Another checkpoint stands before the linked `read_page`.
  - One helper, `_extract(page) -> Optional[ChunkRecipes]`, holds the only broad handler. It follows `except (JobCancelledError, DailyQuotaExhaustedError): raise`, logs the error with the address, and carries `# noqa: BLE001  # fail-loud.bare-except-ok: the post or its link's sentence stands, logged`.
  - `note_refusal` runs in `asyncio.to_thread`. The text rule 6 compares with is the author's title and text together.
- [ ] **Step 4: Run everything.** Expected: pass.
- [ ] **Step 5: Commit** `feat(import): follow a post's link and take the recipe of its dish`

### Task 9: Put it in the import, with its documents

**Files:**
- Modify: `recipeparser/adapters/ingest_jobs.py` (`_read`, `job_error_message`, `run`'s last `note_refusal`)
- Test: `tests/unit/test_ingest_post_links.py`, `tests/unit/test_refusing_hosts.py`
- Modify: `ARCHITECTURE.md` (§2 module map, §3 Stages, §7 `url.py` row, §10 "how an import runs", §12), `GEMINI.md` (the import paragraph), `CHANGELOG.md`, `pyproject.toml`, `installer.iss`

**Interfaces:**
- Consumes: `follow_post`, `PostLinkError` (Task 8), `_store_page_picture` (Task 4).

- [ ] **Step 1: Write the failing tests**, through `IngestJobs` with `_jobs`, `_Rows` and `pipeline` as `test_ingest_base_language.py` builds them.

```python
def test_the_pipeline_gets_the_linked_page_with_its_own_picture_and_the_carried_recipe():
    # pipeline.run's chunk: source_url, citation and image_url are the linked page's; carried is not None
    # upload was never called with a picture of the post

def test_a_post_whose_link_gives_nothing_ends_with_the_sentence_alone():
    # payload: status "error", error_message == the "unread" sentence with no address before it,
    # error_reason None

def test_an_ordinary_page_is_neither_followed_nor_extracted_in_the_read(): ...

# test_refusing_hosts.py
def test_a_recipe_clears_the_address_given_and_its_own_source():
    # url_host "instagram.com", the chunk's source_url on food52.com, one recipe written
    assert calls == [("instagram.com", False), ("food52.com", False)]
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** `_read` calls `follow_post` between `read_page` and `_store_page_picture`. `PostLinkError` joins the classes `job_error_message` returns whole. The clear runs over `url_host` and each chunk's `host_of(source_url)`, each host once, under the present condition, so pasted text still clears none.
- [ ] **Step 4: Write the documents**, saying what the code now does. Take the release number by R10 from `git show origin/master:pyproject.toml` and the open pull requests' titles. The changelog entry opens: "A post that links to its recipe gives that recipe."
- [ ] **Step 5: Run everything**, then `PYTHONUTF8=1 acf-check-diff --base origin/master --repo . --call-site precommit`. Expected: pass, with the one ratchet line of Task 8 and nothing else.
- [ ] **Step 6: Commit** `feat(import): a post that links to its recipe gives that recipe`

### Task 10: The 40 posts, then release

Each step marked **owner** waits for a yes.

- [ ] **Step 1 (owner: paid AI, about 80 page reads and up to 80 extractions): run the 40 posts of `-posts.md`** through `read_page`, `follow_post` and, where nothing is carried, `chunk_recipes`. A throwaway script outside the repository does it: no job, database or picture store, and `note_refusal` does nothing. Take only `GOOGLE_API_KEY` from RecipeParser's `.env`, and never print it.
- [ ] **Step 2: Judge it against the Expected column.** Pass: at least 11 of the 12 right links give the right recipe, no wrong dish at all, and every post that was complete is unchanged. A post that changed or vanished is named, not counted. On a miss, stop and report; do not loosen a rule to pass.
- [ ] **Step 3: Write the counts**, no caption text, under a "Release run" heading in `-posts.md`, and commit.
- [ ] **Step 4 (owner): push and open the pull request.** Before it, merge `origin/master` and check the release number again (R10).
- [ ] **Step 5 (owner): merge**, once every check is green. Then the post-merge checks of `config/architecture/ARCHITECTURE.md`, and add `**Merged:**` to this plan's header.
- [ ] **Step 6 (owner): the Cayenne pull request**, documents only: `INGESTION_API.md` (a recipe's source can differ from the submitted address; `PostLinkError`'s sentences; which done jobs became errors); `FIX_ROADMAP.md`: F-1091's row says what is built and what is left (video itself), and a new item for the provenance label ("From the link in your Instagram post", and a partial recipe whose link failed), with the next free `F-###`.
