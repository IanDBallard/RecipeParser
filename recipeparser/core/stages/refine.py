"""
recipeparser/core/stages/refine.py — REFINE stage.

Wraps gemini.refine_recipe_for_cayenne() to convert a raw RecipeExtraction
into a structured CayenneRefinement (Fat Tokens and the structured
ingredients in one Gemini call).

No imports from recipeparser.io or recipeparser.adapters are permitted here.
"""
import logging
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Set

from recipeparser.core.convention import Convention
from recipeparser.core.count_tokens import measure_value
from recipeparser.core.fat_tokens import (
    TEMP_PREFIX,
    TOKEN_RE,
    check_mentions,
    collapse_repeats,
    is_special_id,
    is_temp_id,
    parse_temp_value,
    strip_fat_tokens,
)
from recipeparser.core.headings import heading_name
from recipeparser.core.lost_words import restore_lost_words
from recipeparser.core.measure_facts import added_amount, settle_measures, work_out
from recipeparser.core.measure_words import _BRACKETED_SIZE_RE, _LEADING_COUNT_RE, _size_value
from recipeparser.core.pans import apply_pan_checks, check_core_flags
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_words import words_of
from recipeparser.core.stated_sizes import states_size_of
from recipeparser.core.temperatures import find_temperatures, repair_tokens, splice
from recipeparser.core.unit_kinds import kind
from recipeparser.core.yields import check_yield
from recipeparser.gemini import refine_recipe_for_cayenne
from recipeparser.models import SOURCE_SYSTEMS, CayenneRefinement, RecipeExtraction, StructuredIngredient
from recipeparser.utils import title_case

log = logging.getLogger(__name__)

_ID_NUMBER = re.compile(r"^ing_(\d+)$")
_CHOICE_RE = re.compile(r"\bor\b", re.IGNORECASE)


def _ensure_unique_ids(refinement: CayenneRefinement) -> None:
    """
    Make every ingredient id unique and non-empty, in place (Cayenne Fix Roadmap F-194).

    Ids are unique only because the prompt asks for them, and Cayenne refuses to open a recipe
    whose ids repeat or are blank: the id is the kitchen's loop key. The id is a key, not a
    position, so nothing is renumbered that need not be. A blank id, or a repeat that no Fat
    Token names, takes the next free ``ing_NN`` with a warning. A repeat that a token names is
    ambiguous (renumbering would guess which ingredient the token meant), so it raises into the
    chunk's error boundary rather than storing a recipe the kitchen cannot open.
    """
    referenced = {
        match.group(1)
        for step in refinement.tokenized_directions
        for match in TOKEN_RE.finditer(step.text)
    }
    ids = [ing.id for ing in refinement.structured_ingredients]
    ambiguous = sorted({i for i in ids if ids.count(i) > 1 and i in referenced})
    if ambiguous:
        raise ValueError(
            f"refine(): '{refinement.title}': ingredient ID(s) {ambiguous} appear more than once "
            "and a Fat Token names them, so which ingredient a token means is unknown."
        )
    taken = set(ids)
    numbers = [int(m.group(1)) for i in taken if (m := _ID_NUMBER.match(i))]
    next_number = max(numbers, default=0) + 1
    seen: Set[str] = set()
    renamed: List[str] = []
    for ing in refinement.structured_ingredients:
        if ing.id.strip() and ing.id not in seen:
            seen.add(ing.id)
            continue
        while f"ing_{next_number:02d}" in taken:
            next_number += 1
        fresh = f"ing_{next_number:02d}"
        renamed.append(f"'{ing.id}' -> '{fresh}'" if ing.id.strip() else f"blank -> '{fresh}'")
        taken.add(fresh)
        seen.add(fresh)
        ing.id = fresh
    if renamed:
        log.warning("refine(): '%s': ingredient IDs made unique: %s", refinement.title, "; ".join(renamed))


def _join_split_choices(refinement: CayenneRefinement, raw: RecipeExtraction) -> List[StructuredIngredient]:
    """
    Keep one entry for a line that offers a choice ("3 Tb coffee beans OR, 1 Tb instant coffee"), in
    place: the model may give each food its own, and the cook would see, and buy, both. The first stays, and
    a Fat Token that names another names it. Lines with no "or" are left as the model gave them.

    Returns the entries as REFINE numbered them, for the yield's positions: a dropped one is the one kept.
    """
    kept: Dict[str, StructuredIngredient] = {}
    left = Counter(raw.ingredients)
    instead: Dict[str, str] = {}
    numbered: List[StructuredIngredient] = []
    for ing in refinement.structured_ingredients:
        line = ing.fallback_string
        if line in kept and left[line] < 1 and _CHOICE_RE.search(line):
            instead[ing.id] = kept[line].id
            numbered.append(kept[line])
            continue
        left[line] -= 1
        kept.setdefault(line, ing)
        numbered.append(ing)
    if not instead:
        return numbered
    refinement.structured_ingredients = [i for i in refinement.structured_ingredients if i.id not in instead]
    for step in refinement.tokenized_directions:
        step.text = TOKEN_RE.sub(
            lambda m: "{{" + instead.get(m.group(1), m.group(1)) + m.group(0)[2 + len(m.group(1)):], step.text
        )
    log.warning("refine(): '%s': %d line(s) offering a choice kept to one entry", refinement.title, len(instead))
    return numbered


def _normalise_headings(refinement: CayenneRefinement) -> None:
    """
    Give every heading entry exactly the fields a heading has (ingredient headings D3), in place: no
    quantity of any kind, and a display name cleaned from its source line. A heading that kept an
    amount ("Day 2") would otherwise grow an amount control in the editor and a line on the
    shopping list.
    """
    for ing in refinement.structured_ingredients:
        if ing.kind != "heading":
            continue
        ing.amount = None
        ing.unit = None
        ing.state = None
        settle_measures(ing)
        ing.name = heading_name(ing.fallback_string)


def _unwrap_heading_tokens(refinement: CayenneRefinement) -> None:
    """
    Replace, in place, every Fat Token that names a heading with its words, and log each. A heading
    is not an ingredient a step can use; the slip costs the chip, never the recipe (the same rule
    ``_check_mentions`` follows).
    """
    headings = {ing.id for ing in refinement.structured_ingredients if ing.kind == "heading"}
    if not headings:
        return
    unwrapped: List[str] = []

    def unwrap(match: "re.Match[str]") -> str:
        if match.group(1) not in headings:
            return match.group(0)
        unwrapped.append(match.group(0))
        return match.group(2)

    for step in refinement.tokenized_directions:
        step.text = TOKEN_RE.sub(unwrap, step.text)
    if unwrapped:
        log.warning("refine(): '%s': tokens naming a heading unwrapped: %s", refinement.title, "; ".join(unwrapped))


def _clean_direction_headings(refinement: CayenneRefinement) -> None:
    """
    Give, in place, every direction heading its words alone: no fat token (a heading takes no
    chip), no emphasis markers, no trailing colon. A heading is a label, never a step to scale.
    """
    for step in refinement.tokenized_directions:
        if step.kind == "heading":
            step.text = heading_name(strip_fat_tokens(step.text))


def _words_state_value(value: Any, words: str) -> bool:
    """Words with figures must carry one of the value's (main, fan or Gas Mark); words without any
    (a described oven) are taken as they are."""
    figures = {int(n) for n in re.findall(r"\d+", words, re.ASCII)}
    if not figures:
        return True
    wanted = {k for r in (value.main, value.fan) if r is not None for k in (int(r[1]), int(r[1]) + 1)
              if k == r[1] or r[1] != int(r[1])}
    return bool(figures & wanted)


def _check_temperatures(refinement: CayenneRefinement, raw: RecipeExtraction) -> None:
    """
    Cayenne oven temperatures D15, in place: a temperature token's value must parse (a known unit, in
    range) and its words must be words the recipe's directions write. One that fails is unwrapped to
    its words with a warning: a model slip costs the conversion, never the recipe.
    """
    source = _plain("\n".join(raw.directions))
    unwrapped: List[str] = []

    def check(match: "re.Match[str]") -> str:
        if not is_temp_id(match.group(1)):
            return match.group(0)
        value = parse_temp_value(match.group(1)[len(TEMP_PREFIX):])
        if value is not None and _plain(match.group(2)) in source and _words_state_value(value, match.group(2)):
            return match.group(0)
        unwrapped.append(match.group(0))
        return match.group(2)

    for step in refinement.tokenized_directions:
        if step.kind == "heading":
            continue
        # A bare "350" takes in the "degrees" after it; one end of a range is unwrapped (2026-10-13).
        step.text = TOKEN_RE.sub(check, repair_tokens(step.text)[0])
    if unwrapped:
        log.warning("refine(): '%s': temperature token(s) unwrapped: %s", refinement.title, "; ".join(unwrapped))
    # The finder pass (2026-12-05 live run, where the model left two of six ranges bare): a clear temperature
    # the model did not tag is tagged by code, as the backfill does, when the recipe writes its words (as
    # above). It also re-tags a token unwrapped above with the value its words state. ",core" is the model's.
    added: List[str] = []
    for step in refinement.tokenized_directions:
        if step.kind == "heading":
            continue
        found = [f for f in find_temperatures(step.text) if _plain(f.words) in source]
        if found:
            added.extend(f.words for f in found)
            step.text = splice(step.text, found)
    if added:
        log.info("refine(): '%s': temperature(s) tagged by the finder: %s", refinement.title, "; ".join(added))


_ID_PARTS = re.compile(r"^(.*?)(\d+)$")


def _repair_token_ids(refinement: CayenneRefinement) -> None:
    """Read, in place, a Fat Token id that differs from one ingredient's only by zero-padding as that id.

    The model writes ``ing_1`` for ``ing_01`` now and then; ``_validate_fat_tokens`` then failed the
    recipe, and before #149 the recipe's whole chunk with it. A token whose id matches no ingredient
    even then is left for the validator to refuse.
    """
    def key(token_id: str) -> Optional[tuple]:
        parts = _ID_PARTS.match(token_id)
        return (parts.group(1), int(parts.group(2))) if parts else None

    valid_ids = {ing.id for ing in refinement.structured_ingredients}
    by_key: Dict[tuple, List[str]] = {}
    for ing_id in valid_ids:
        k = key(ing_id)
        if k is not None:
            by_key.setdefault(k, []).append(ing_id)
    repaired: List[str] = []

    def fix(match: "re.Match[str]") -> str:
        token_id = match.group(1)
        if token_id in valid_ids or is_special_id(token_id):
            return match.group(0)
        candidates = by_key.get(key(token_id) or ("", -1), [])
        if len(candidates) != 1:
            return match.group(0)
        repaired.append(f"{token_id}→{candidates[0]}")
        return "{{" + candidates[0] + match.group(0)[2 + len(token_id):]

    for step in refinement.tokenized_directions:
        step.text = TOKEN_RE.sub(fix, step.text)
    if repaired:
        log.warning(
            "refine(): '%s': Fat Token id(s) read as their ingredient: %s", refinement.title, ", ".join(repaired)
        )


def _reread_shifted_tokens(refinement: CayenneRefinement) -> None:
    """Read, in place, a Fat Token whose words are exactly one other ingredient's name, and not part of
    its own ingredient's name, as that other ingredient.

    gemini-3.1-flash-lite sometimes gives an ingredient a second id partway through a step, and every
    token after it is one id late: in "Crane or Duck with Turnips" (gutenberg-multi.epub)
    ``{{ing_12|coriander}}`` pointed at laser root and ``{{ing_15|roux}}`` at no ingredient. The
    words are the source's own, so they say which ingredient was meant. Over every recorded refine
    (6,634 tokens) the rule matches only such late ids. Words that name no ingredient, or two, are
    left alone.
    """
    names: Dict[str, List[str]] = {}
    own: Dict[str, str] = {}
    for ing in refinement.structured_ingredients:
        name = (ing.name or "").strip().lower()
        own[ing.id] = name
        if name:
            names.setdefault(name, []).append(ing.id)
    reread: List[str] = []

    def fix(match: "re.Match[str]") -> str:
        token_id, words = match.group(1), match.group(2).strip().lower()
        if is_special_id(token_id) or words in own.get(token_id, ""):
            return match.group(0)
        others = [i for i in names.get(words, []) if i != token_id]
        if len(others) != 1:
            return match.group(0)
        reread.append(f"{token_id}→{others[0]} ({words})")
        return "{{" + others[0] + match.group(0)[2 + len(token_id):]

    for step in refinement.tokenized_directions:
        step.text = TOKEN_RE.sub(fix, step.text)
    if reread:
        log.warning("refine(): '%s': Fat Token(s) read by their words: %s", refinement.title, ", ".join(reread))


def _validate_fat_tokens(refinement: CayenneRefinement) -> None:
    """
    Verify that every Fat Token in tokenized_directions references a valid
    ingredient ID.  Raises ValueError on the first violation found.
    """
    valid_ids = {ing.id for ing in refinement.structured_ingredients}
    for step in refinement.tokenized_directions:
        for match in TOKEN_RE.finditer(step.text):
            if is_special_id(match.group(1)):
                continue  # a temperature is checked by _check_temperatures; a tin names no ingredient
            token_id = match.group(1)
            if token_id not in valid_ids:
                raise ValueError(
                    "refine(): Fat Token '{{" + token_id + "|...}}' in step "
                    + str(step.step)
                    + f" references unknown ingredient ID '{token_id}'. "
                    + f"Valid IDs: {sorted(valid_ids)}"
                )


def _sum_extra_amounts(refinement: CayenneRefinement, conv: Convention) -> List[StructuredIngredient]:
    """
    F-685, in place. A line that adds a second amount to its first, "60g coconut cream, plus 100g
    extra for the coriander cream", buys both: the amount is their sum, so the list reads 160 g and
    the method's two parts (60 g and 100 g) add up rather than being taken back as too many. Only a
    second figure in the line's own unit (a bare number for a count, "2 lemons, plus 1 to serve"),
    and only when the line's first figure is the amount; "1 cup sugar plus 2 tablespoons" is left
    as it is. Its second measure is settled again from its words (settle_measures), so one that is
    not each item's does not match the total. Returns the lines whose amount changed. Both figures are read
    under ``conv``.
    """
    changed: List[StructuredIngredient] = []
    for ing in refinement.structured_ingredients:
        if ing.kind == "heading" or ing.amount is None or ing.amount <= 0:
            continue
        added = added_amount(ing.fallback_string or "", ing.unit, conv)
        if added is None:
            continue
        lead, more = measure_value(added[0], conv), measure_value(added[1].group("num"), conv)
        if lead is None or more is None or abs(lead - ing.amount) > 1e-6:
            continue
        extra = added[1]
        before = ing.amount
        ing.amount = round(before + more, 6)
        settle_measures(ing)
        changed.append(ing)
        log.info("refine(): %s's amount %s -> %s: the line adds %r", ing.id, before, ing.amount, extra.group(0))
    return changed


def _work_out_measures(refinement: CayenneRefinement, summed: List[StructuredIngredient], conv: Convention) -> None:
    """
    Every line's second measure, in place, from its own words; a fact the reply carries is
    dropped (the facts worker asks for them). ``summed`` are the lines _sum_extra_amounts changed: the words
    are read again here, so their second measure is settled again, and one that is not each item's does not
    match the total. The words are read under ``conv``.
    """
    for ing in refinement.structured_ingredients:
        work_out(ing, conv)
    for ing in summed:
        settle_measures(ing)


def _check_mentions(refinement: CayenneRefinement) -> None:
    """
    Demote, in place, every direction mention whose use the arithmetic cannot support to ``none``
    (``core.fat_tokens.check_mentions``), and log each. A wrong use is a model slip in one chip,
    so it costs the chip its number, never the recipe.
    """
    checked, demotions = check_mentions(refinement.structured_ingredients, refinement.tokenized_directions)
    for line in demotions:
        log.warning("refine(): '%s': mention demoted to none: %s", refinement.title, line)
    refinement.tokenized_directions = checked


def _normalise_line_index(refinement: CayenneRefinement, raw: RecipeExtraction) -> None:
    """
    Clear any ``line_index`` that does not point at a distinct line of
    ``raw.ingredients``, in place.  Valid indices are left untouched.

    ``line_index`` is optional by design: the model is ``Optional[int]`` and
    spec 4.3 defines the client-side fallback for a missing or wrong index (the
    client compares ``fallback_string`` against the line and bumps ``body_rev``
    instead of writing an override).  An out-of-range or duplicated index is a
    plausible model slip on a long sectioned ingredient list, and raising here
    propagates to the per-chunk error boundary and drops the whole recipe at
    ingest — destroying a recipe over a cosmetic error in a field whose absence
    the design already tolerates.  Degrade the offending entries to ``None`` and
    log which ones, so the fallback path handles them.
    """
    n_lines = len(raw.ingredients)
    seen: Dict[int, str] = {}
    dropped: List[str] = []
    for ing in refinement.structured_ingredients:
        idx = ing.line_index
        if idx is None:
            continue
        if idx < 0 or idx >= n_lines:
            dropped.append(f"'{ing.id}' (line_index {idx}, {n_lines} raw line(s))")
            ing.line_index = None
        elif idx in seen:
            dropped.append(f"'{ing.id}' (line_index {idx} already claimed by '{seen[idx]}')")
            ing.line_index = None
        else:
            seen[idx] = ing.id
    if dropped:
        log.warning(
            "refine(): '%s' — dropped %d unusable line_index value(s); the client falls "
            "back to fallback_string matching for these (spec 4.3): %s",
            getattr(raw, "name", "?"), len(dropped), ", ".join(dropped),
        )


_QUOTES = "\"'“”‘’"


def _restore_dropped_counts(refinement: CayenneRefinement) -> None:
    """
    Cayenne F-910, in place. "1 (6- to 8-pound) boneless … city ham" came back from the model with no
    amount and no unit, so the line had no count and no weight and Shopping read "Ham · as needed".
    The count the line itself writes before a size in brackets is put back; the words reader then
    reads the size as the line's second measure (core.measure_words).
    """
    for ing in refinement.structured_ingredients:
        if ing.kind == "heading" or ing.amount is not None or ing.unit is not None:
            continue
        line = ing.fallback_string or ""
        m = _BRACKETED_SIZE_RE.match(line)
        if not m or kind(m.group(2)) is None:
            continue
        ing.amount = _size_value(_LEADING_COUNT_RE.match(line).group(1))
        log.warning("refine(): %s's amount was missing; %s restored from its line.", ing.id, ing.amount)


def _source_title(title: str, raw: RecipeExtraction) -> str:
    """REFINE's ``title``, or the recipe's own name where under half of the title's words are the name's: the title
    is stored in the original too, so one the model translated or made up must not stand for the source's."""
    words = words_of(title)
    return title if not raw.name.strip() or 2 * len(words & words_of(raw.name)) >= len(words) else raw.name


def _plain(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().strip(_QUOTES)).lower()


def _recipe_text(raw: RecipeExtraction) -> str:
    """The recipe text the prompt showed the model (the RecipeExtraction's repr fields)."""
    parts = [raw.name, raw.servings or "", raw.prep_time or "", raw.cook_time or "", raw.notes or ""]
    return "\n".join([*parts, *raw.ingredients, *raw.directions])


_CANONICAL_SYSTEMS = {s.lower(): s for s in SOURCE_SYSTEMS}


def _bare_host(host: str) -> str:
    """``host`` in plain form without a port or a trailing dot, both of which ``host_of`` keeps."""
    return _plain(host).split(":", 1)[0].rstrip(".")


def _host_names(quote: str, source_host: str) -> bool:
    """
    True when ``quote`` names the given host: the host itself, or a non-empty suffix of it that starts
    at a dot boundary (".com.au", "com.au"). A leading "www." is ignored on both. Never an arbitrary
    substring: "aste.com" does not name "taste.com.au".
    """
    quote = quote.removeprefix("www.")
    bare = quote.lstrip(".")
    if not bare:
        return False
    # The host as given, and without its port or trailing dot: the quote may be of either.
    hosts = {h.removeprefix("www.") for h in (_plain(source_host), _bare_host(source_host))}
    return any(host == bare or host.endswith("." + bare) for host in hosts)


# The prompt's own map (gemini.build_refine_prompt, SOURCE SYSTEM): ".co.uk is UK, .com.au is AU,
# .co.nz is UK". A host is evidence of that one system and of no other (Fix Roadmap F-131); a host
# the prompt does not map (.com, .org, …) is read everywhere and is evidence of nothing.
_HOST_SYSTEMS = ((".co.uk", "UK"), (".com.au", "AU"), (".co.nz", "UK"))


def _host_system(source_host: str) -> Optional[str]:
    """The one system the prompt lets this host stand for, or None."""
    host = _bare_host(source_host)
    return next((system for suffix, system in _HOST_SYSTEMS if host.endswith(suffix)), None)


# Fix Roadmap F-010: words that say nothing about the system on their own. Every system writes a cup,
# a spoon, an ounce, a pint and a gram, so "cup" or "1 ounce" is not evidence; neither are grams beside
# cups (the prompt's own rule). "stone", "gill", "teacup" and "breakfast" are absent: they are the
# pre-metric British measures the prompt names as evidence. "dessertspoon" is present: the prompt says
# it alone is not evidence.
_BARE_WORDS = {
    "t", "tsp", "teaspoon", "teaspoons", "tbsp", "tbs", "tbl", "tablespoon", "tablespoons",
    "c", "cup", "cups", "dessertspoon", "dessertspoons", "dsp", "fl", "fluid", "oz", "ounce", "ounces",
    "pint", "pints", "pt", "quart", "quarts", "qt", "gallon", "gallons", "gal",
    "ml", "millilitre", "millilitres", "milliliter", "milliliters", "cl", "dl", "l", "litre", "litres",
    "liter", "liters", "g", "gram", "grams", "kg", "kilogram", "kilograms", "lb", "lbs", "pound", "pounds",
    "a", "an", "of", "the", "and", "or", "about", "x",
}
# A measure-only quote is evidence when it states a size in millilitres or fluid ounces: "1 cup (250 ml)",
# "(237 ml)", "1 tbsp (20 ml)", "a 20 fl oz pint" (the prompt's first kind of evidence).
_STATED_SIZE = re.compile(r"\d\s*(?:ml|millilit(?:re|er)s?|fl\.?\s*oz|fluid\s+ounces?)(?![^\W\d_])")


def _quoted_from(quote: str, text: str) -> bool:
    """
    True when ``quote`` (already plain) is evidence the plain ``text`` writes: whole words of it, not a
    piece of one ("ted pecorino" is not in "grated pecorino"), and with some substance: a word beyond
    the measures every system writes, or a stated millilitre or fluid-ounce size.
    """
    words = re.findall(r"[^\W\d_]+", quote)
    if not any(w not in _BARE_WORDS for w in words) and not _STATED_SIZE.search(quote):
        return False
    # A word boundary only where the quote's own edge is a word character: "(237ml)" still counts in
    # "1 cup(237ml) cream".
    head = r"(?<!\w)" if re.match(r"\w", quote) else ""
    tail = r"(?!\w)" if re.search(r"\w$", quote) else ""
    return re.search(head + re.escape(quote) + tail, text) is not None


# Fix Roadmap F-108: a quote of substance still verified any of the five systems, "2 cups flour" as UK
# or Imperial alike. The quote must now carry, for the system it is offered for, one of the refine
# prompt's kinds of evidence (gemini.py, SOURCE SYSTEM): a unit size the prompt names, a statement
# naming the measures, a pre-metric British measure, or a regional ingredient name. "US" and "EU"
# count only in capitals ("let us bake"); "AU" not at all ("au gratin").
_FRACTION = "¼-¾⅐-⅞"
# The regional ingredient names (the prompt's "ingredient names only one country uses") are deliberately
# a closed list: the common, unambiguous British/American pairs, each tied to the one system the prompt
# gives it. UK: caster sugar, plain and self-raising flour, double and single cream, courgette,
# aubergine, icing sugar, bicarbonate of soda, cornflour, spring onion, demerara sugar, golden syrup.
# US: all-purpose flour, heavy (whipping) cream, half-and-half, confectioners' and powdered sugar,
# stick of butter, zucchini, eggplant, cilantro, baking soda, cornstarch, scallion. Names both countries
# use (coriander, mince) and spellings (colour, flavour) are left out. A genuine name outside the list
# costs the detection, never gives a wrong one.
_UK_NAMES = (
    r"cast[eo]r sugar|plain flour|self[- ]raising flour|double cream|single cream|courgettes?|aubergines?"
    r"|icing sugar|bicarbonate of soda|cornflour|spring onions?|demerara sugar|golden syrup"
)
_US_NAMES = (
    r"all[- ]purpose flour|heavy (?:whipping )?cream|half[- ]and[- ]half|confectioners'? sugar"
    r"|sticks? of butter|zucchinis?|eggplants?|cilantro|powdered sugar|baking soda|cornstarch|scallions?"
)
_SYSTEM_WORDS = {
    "US": r"\bamerican?\b|\b(?:" + _US_NAMES + r")(?![^\W\d_])",
    "UK": r"\bbritish\b|\bbritain\b|\buk\b|\bnew zealand\b|\bnz\b|\bmetric\b|\b(?:" + _UK_NAMES + r")\b",
    "EU": r"\beurope(?:an)?\b|\bmetric\b",
    "AU": r"\baustralian?\b|\bmetric\b",
    "Imperial": r"\bimperial\b|\bbritish\b|\bpre-metric\b|\bgills?\b|\bteacups?(?:fuls?)?\b|\bbreakfast ?cups?\b"
                r"|(?:\d|[" + _FRACTION + r"]|\bone|\bhalf a)\s*stones?\b",
}
_SYSTEM_CAPITALS = {"US": r"(?<![A-Za-z])U\.?S\.?(?:A\.?)?(?![A-Za-z])", "EU": r"(?<![A-Za-z])EU(?![A-Za-z])"}


def _indicates(system: str, quote: str, written: str) -> bool:
    """True when the plain ``quote`` (``written``: as the model gave it) is evidence of ``system``."""
    if states_size_of(system, quote):
        return True
    if re.search(_SYSTEM_WORDS[system], quote):
        return True
    capitals = _SYSTEM_CAPITALS.get(system)
    return capitals is not None and re.search(capitals, written) is not None


def _check_detection(refinement: CayenneRefinement, raw: RecipeExtraction, source_host: Optional[str]) -> None:
    """
    D5, in place. The detected system must be one of the five (in any case; written canonically)
    and its evidence must be a quote from the recipe text (whole words, with some substance:
    ``_quoted_from``) that is evidence of that system (``_indicates``), or name the source host as
    given (the host or a dot-boundary suffix of it) where that host stands for that system
    (``_host_system``, F-131); otherwise both are written null.
    """
    detected = refinement.source_uom_system_detected
    system = _CANONICAL_SYSTEMS.get((detected or "").strip().lower())
    quote = _plain(refinement.source_uom_system_evidence or "")
    named_host = (
        source_host is not None
        and system is not None
        and _host_names(quote, source_host)
        and _host_system(source_host) == system
    )
    supported = system is not None and quote != "" and (
        named_host
        or (_quoted_from(quote, _plain(_recipe_text(raw)))
            and _indicates(system, quote, refinement.source_uom_system_evidence or ""))
    )
    if supported:
        refinement.source_uom_system_detected = system
    else:
        if detected is not None:
            log.warning("refine(): dropped detected system %r — its evidence %r is not"
                        " a quote from the recipe that names that system, nor a host that stands for it.",
                        detected, refinement.source_uom_system_evidence)
        refinement.source_uom_system_detected = None
        refinement.source_uom_system_evidence = None


def refine(
    raw: RecipeExtraction,
    client: Any,
    *,
    conv: Convention,
    source_host: Optional[str] = None,
    limiter: Optional[GlobalRateLimiter] = None,
) -> CayenneRefinement:
    """
    Refine a raw RecipeExtraction into a structured CayenneRefinement.

    This is Pass 2 of the pipeline.  A single Gemini call handles:
      - Structured ingredient parsing (id, amount, unit, name, fallback_string)
      - Fat Token injection into direction text
      - The writer's first measure as amount and unit, and the detected source system
        with its evidence (D3, D5)

    Code then works out each line's second measure (core.measure_facts). The AI's measure facts are not
    asked here: adapters.facts_worker asks them once the recipe is stored.

    It does not categorise: the pipeline's TAG stage tags one axis per call
    (Cayenne Fix Roadmap F-246).

    Args:
        raw:               The RecipeExtraction from the EXTRACT stage.
        client:            An initialised ``google.genai.Client`` instance.
        conv:              The recipe's chunk's convention (core.language): its
                           lines' words are read under it to work out the measures.
        source_host:       The recipe's source host (core.citation.host_of), or None
                           for pasted text and books. Shown to the model and accepted
                           as detection evidence only when given.
        limiter:           Handed to the Gemini call, whose retries each take a slot
                           (Fix Roadmap F-109). The caller takes the first request's.
                           None takes no slot.

    Returns:
        A validated ``CayenneRefinement`` object.

    Raises:
        ValueError: If Gemini returns None, or if Fat Token validation fails.

    Note:
        An unusable ``line_index`` (out of range, or claimed twice) is *not* an
        error: the offending entries are set to ``None`` with a warning and the
        recipe is kept.  The field is optional and spec 4.3 defines the
        client-side fallback for it.
    """
    result = refine_recipe_for_cayenne(
        raw_recipe=raw,
        client=client,
        source_host=source_host,
        limiter=limiter,
    )

    if result is None:
        raise ValueError(
            f"refine(): Gemini returned None for recipe '{getattr(raw, 'name', '?')}'. "
            "The refinement call failed — check logs for details."
        )

    # A recipe whose source gives no steps gets none from the model: assemble() reads these for the raw ones.
    if result.tokenized_directions and not any(step.strip() for step in raw.directions):
        log.warning("refine(): '%s': the source has no steps; dropped %d.", raw.name, len(result.tokenized_directions))
        result.tokenized_directions = []

    # Every title is stored in house title case (the title-case titles ruling, 2026-10-03): a
    # source that prints its titles in capitals must not shout in the library. Before EMBED, so
    # the stored title and the embedded one agree.
    result.title = title_case(_source_title(result.title, raw))
    _ensure_unique_ids(result)
    numbered = _join_split_choices(result, raw)
    _normalise_headings(result)
    # Which repeats show an amount is known once each token has its ingredient and each line its amount.
    _repair_token_ids(result)
    _reread_shifted_tokens(result)
    _restore_dropped_counts(result)
    lost = restore_lost_words(result.tokenized_directions, raw.directions, result.structured_ingredients)
    result.tokenized_directions = lost.directions
    for said, there in lost.restored:
        log.warning("refine(): '%s': %r had lost its words; the source has %r", result.title, said, there)
    if lost.left:
        log.warning("refine(): '%s': %d step(s) have lost words that the source does not give", result.title, lost.left)
    result.tokenized_directions, repeats = collapse_repeats(
        result.tokenized_directions, "\n".join(raw.directions), result.structured_ingredients
    )
    for line in repeats:
        log.warning("refine(): '%s': words repeated for each ingredient written once: %r", result.title, line)
    _unwrap_heading_tokens(result)
    _clean_direction_headings(result)
    # R-B: strip a misplaced ",core" first, or _check_temperatures unwraps the whole token.
    result.tokenized_directions, core_warnings = check_core_flags(result.tokenized_directions)
    for line in core_warnings:
        log.warning("refine(): '%s': %s", result.title, line)
    _check_temperatures(result, raw)
    for line in apply_pan_checks(result, raw.directions):
        log.warning("refine(): '%s': %s", result.title, line)
    # The yield's positions count in the ingredient list REFINE wrote, so it is checked against that list.
    # check_yield is not meant to raise; if it does, the slip costs the yield, never the recipe.
    try:
        result.yield_checked, yield_warnings = check_yield(result.yield_spec, numbered)
    except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: any failure here is the field's, not the recipe's
        log.warning("refine(): '%s': yield check failed (%r); no yield_spec", result.title, exc)
        result.yield_checked, yield_warnings = None, []
    for line in yield_warnings:
        log.warning("refine(): '%s': %s", result.title, line)
    summed = _sum_extra_amounts(result, conv)
    _validate_fat_tokens(result)
    _check_mentions(result)
    _normalise_line_index(result, raw)
    _work_out_measures(result, summed, conv)
    _check_detection(result, raw, source_host)
    log.info(
        "refine(): '%s' → %d ingredients, %d steps.",
        result.title,
        len(result.structured_ingredients),
        len(result.tokenized_directions),
    )
    return result
