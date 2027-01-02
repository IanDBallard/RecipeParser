"""
recipeparser/core/stages/extract.py — EXTRACT stage.

Wraps gemini.extract_recipes() / gemini.extract_recipe_from_text() and holds the model to the
verbatim rule (verbatim-ingestion D1, D2): every number an ingredient line writes must be one the
source writes. The first attempt's clean recipes are kept. When some recipe breaks the rule the
chunk is extracted once more, and from that retry only a clean recipe of the same name as a failed
one is taken. A recipe the model translated breaks the rule too (``is_translated``): its retry is the
recipe in the same place, since its name was translated with it. Every failed recipe the retry does
not recover is dropped and named, so no drop is silent (D2). A recipe only the retry found is ignored.

Where the source itself has a symbol in place of a fraction (``unreadable_amounts``), the fraction a line writes there
can be neither confirmed nor refused. It is no rewrite: the recipe is kept, and its notes name the line to check.

No imports from recipeparser.io or recipeparser.adapters are permitted here.
"""
import logging
from collections import Counter
from typing import Any, List, NamedTuple, Optional, Tuple

from recipeparser.core.convention import Convention
from recipeparser.core.language import is_translated
from recipeparser.core.numbers import unmatched_numbers
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.unreadable_amounts import UnreadableAmounts
from recipeparser.exceptions import DailyQuotaExhaustedError, JobCancelledError
from recipeparser.gemini import (
    extract_recipe_from_text,
    extract_recipes,
    needs_table_normalisation,
    normalise_baker_table,
)
from recipeparser.models import RecipeExtraction

log = logging.getLogger(__name__)


class Extraction(NamedTuple):
    """The recipes EXTRACT kept, and the titles of those it dropped as rewritten (D2) or as translated."""

    recipes: List[RecipeExtraction]
    rewritten: List[str]
    translated: Tuple[str, ...] = ()


#: Heads the lines a recipe's notes name, one to a line, where the source's amount could not be read.
_CHECK_AMOUNTS = (
    "Check these amounts against the source. Its text has a symbol where each number belongs, "
    "so the number here may be wrong:"
)


def _rewritten_numbers(
    recipe: RecipeExtraction, source_text: str, unreadable: UnreadableAmounts, conv: Convention
) -> List[str]:
    """The numbers ``recipe``'s lines write that the source never does, but for a fraction it gives as a symbol.

    The whole number beside such a fraction is readable, so it must still be the source's.
    """
    missing = unmatched_numbers(source_text, recipe.ingredients, conv)
    if not missing:
        return []
    excused = Counter(
        figure for line in recipe.ingredients for figure in unreadable.in_line(line)
        if "/" in figure and not unmatched_numbers(source_text, figure.split()[:-1], conv)
    )
    return list((Counter(missing) - excused).elements())


def _with_amounts_to_check(recipe: RecipeExtraction, unreadable: UnreadableAmounts) -> RecipeExtraction:
    """``recipe``, its notes naming each line whose amount the source gives as a symbol."""
    lines = tuple(line for line in recipe.ingredients if unreadable.in_line(line))
    if not lines:
        return recipe
    log.warning("extract(): %r — the source has a symbol for %d amount(s); its notes name them.",
                recipe.name, len(lines))
    check = "\n".join([_CHECK_AMOUNTS, *(f"- {line}" for line in lines)])
    return recipe.with_amounts_to_check(lines, f"{recipe.notes}\n\n{check}" if recipe.notes else check)


def _slot(limiter: Optional[GlobalRateLimiter]) -> None:
    """Take a rate-limiter slot for the Gemini call about to be made (Fix Roadmap F-012)."""
    if limiter is not None:
        limiter.wait_then_record_start()


def _run(
    chunk_text: str, client: Any, plain_text_mode: bool, limiter: Optional[GlobalRateLimiter]
) -> List[RecipeExtraction]:
    _slot(limiter)
    # The limiter goes on down: a retry inside gemini.py takes a slot of its own (F-109).
    result = (extract_recipe_from_text(chunk_text, client, limiter=limiter) if plain_text_mode
              else extract_recipes(chunk_text, client, limiter=limiter))
    return result.recipes if result.recipes else []


def extract(
    chunk_text: str,
    client: Any,
    *,
    conv: Convention,
    plain_text_mode: bool = False,
    limiter: Optional[GlobalRateLimiter] = None,
) -> Extraction:
    """
    Extract all recipes from a single text chunk, verbatim.

    Args:
        chunk_text:      The raw text to process.  Must be non-empty.
        client:          An initialised ``google.genai.Client`` instance.
        conv:            The chunk's convention (core.language): the source's
                         figures and the model's are read under it for the number check.
        plain_text_mode: When True, uses the simpler ``extract_recipe_from_text``
                         prompt (suited for pasted/Paprika text rather than
                         EPUB/PDF book chunks).
        limiter:         The rate limiter to take a slot from before each Gemini call this
                         makes: the baker's-table call, the extraction and its retry, up to
                         three (Fix Roadmap F-012). The caller takes none on its behalf. The
                         limiter is a sliding window that holds no slot across a wait, so
                         taking one per call cannot deadlock. None takes no slot. It is
                         handed on, so each retry gemini.py makes takes its own (F-109).

    Returns:
        An ``Extraction``.  ``recipes`` is empty when the chunk contains no
        recognisable recipe — NOT an error.  ``rewritten`` names each recipe
        dropped because its ingredient lines write a number the source never does,
        ``translated`` each one dropped because it is not in the source's language.

    Raises:
        ValueError: If ``chunk_text`` is empty or whitespace-only.
        ExtractionParseError: If Gemini's first reply could not be parsed on
            any attempt.  Distinct from an empty chunk: the recipes existed and
            were lost, so the caller must count this rather than ignore it.  A
            failing number-guard retry never raises; it recovers nothing.
    """
    if not chunk_text or not chunk_text.strip():
        raise ValueError("extract(): chunk_text must be non-empty.")

    source_text = chunk_text
    # Baker's-percentage table pre-processing (book chunks only)
    if not plain_text_mode and needs_table_normalisation(chunk_text):
        log.info("extract(): baker's-percentage table detected — normalising.")
        _slot(limiter)
        chunk_text = normalise_baker_table(chunk_text, client, limiter=limiter)
        # The table prompt re-lays a table out and is told to add no value, so a number it wrote
        # counts as the writer's: the source is both texts.
        source_text = f"{source_text}\n{chunk_text}"

    def translated(recipe: RecipeExtraction) -> bool:
        return is_translated(source_text, "\n".join([*recipe.ingredients, *recipe.directions]))

    unreadable = UnreadableAmounts(source_text, conv)

    def rewritten_numbers(recipe: RecipeExtraction) -> List[str]:
        return _rewritten_numbers(recipe, source_text, unreadable, conv)

    def clean(recipe: RecipeExtraction) -> bool:
        return not rewritten_numbers(recipe) and not translated(recipe)

    first = _run(chunk_text, client, plain_text_mode, limiter)
    if all(clean(r) for r in first):
        log.info("extract(): kept %d recipe(s).", len(first))
        return Extraction([_with_amounts_to_check(r, unreadable) for r in first], [])

    log.warning("extract(): a recipe did not match the source — extracting once more.")
    # Only a clean retry recipe of a failed recipe's exact name replaces it; each is used once.
    # A retry that fails outright recovers nothing: the first attempt's clean recipes are kept and
    # its failed ones named, never lost to the retry's error (final review I2).
    try:
        retry = _run(chunk_text, client, plain_text_mode, limiter)
    except (JobCancelledError, DailyQuotaExhaustedError):
        raise  # stops the run (#161), never "recovered nothing"
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: any retry failure degrades to "recovered nothing"
        log.warning("extract(): the retry failed (%s: %s) — keeping the first attempt's clean recipes.",
                    type(exc).__name__, exc)
        retry = []
    recovered = [r for r in retry if clean(r)]

    kept: List[RecipeExtraction] = []
    rewritten: List[str] = []
    in_translation: List[str] = []
    for place, recipe in enumerate(first):
        if clean(recipe):
            kept.append(recipe)
            continue
        replacement = next((r for r in recovered if r.name == recipe.name), None)
        if replacement is None and translated(recipe) and len(retry) == len(first):
            replacement = next((r for r in recovered if r is retry[place]), None)
        if replacement is not None:
            recovered.remove(replacement)
            kept.append(replacement)
            continue
        if translated(recipe):
            log.warning("extract(): dropped %r — it was translated, not copied.", recipe.name)
            in_translation.append(recipe.name)
            continue
        log.warning(
            "extract(): dropped %r — its ingredient lines write %s, which the source never does.",
            recipe.name, ", ".join(rewritten_numbers(recipe)),
        )
        rewritten.append(recipe.name)
    log.info("extract(): kept %d recipe(s), dropped %d as rewritten and %d as translated.",
             len(kept), len(rewritten), len(in_translation))
    return Extraction([_with_amounts_to_check(r, unreadable) for r in kept], rewritten, tuple(in_translation))
