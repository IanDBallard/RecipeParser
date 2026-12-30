"""
recipeparser/core/fat_tokens.py — the one Fat Token grammar, and the checks on what REFINE says.

A token is ``{{ingredient_id|words}}`` or ``{{ingredient_id|words|use}}`` (Cayenne's direction
amounts design, docs/superpowers/specs/2026-10-02-direction-amounts-design.md). ``words`` is the
direction's own text, so replacing every token with its words gives the step back as written.
``use`` says how much of the ingredient that mention uses: ``all``, ``rest``, ``none``, or an
amount (``0.5 cup``, ``60 g``, ``2``), in which case the token wraps only the quantity the source
wrote. A token without ``use`` is a legacy token, written before 9.5.0.

A token whose id starts ``temp:`` is a temperature (Cayenne's oven temperatures design,
docs/superpowers/specs/2026-10-12-oven-temperatures-design.md, D2-D3): ``{{temp:180C,oven|180°C}}``.
Its value is what the writer meant, in the writer's unit; it has no ``use`` and names no ingredient.
Cayenne's domain/temperature.ts reads the same grammar; keep them alike.

A token whose id starts ``pan_`` is a tin (Cayenne pan-aware scaling D21): ``{{pan_01|two 20cm sandwich
tins}}``; no ``use``, names no ingredient. A ``temp:`` value may end ``,core``: an internal
temperature, the source's own doneness figure (D24).

A token whose id starts ``yield:`` is a count of what the recipe makes, ``Cut into {{yield:16|16}} squares``
(Cayenne scaling text audit, 2026-10-24): the value is the count, the words are the source's own
("16", "sixteen"); the client scales it with the servings in whole pieces. ``core/count_tokens.py`` writes it.

Pure: no I/O, no imports from recipeparser.io or recipeparser.adapters.
"""
from __future__ import annotations

import logging
import re
from functools import partial
from typing import Dict, List, Literal, NamedTuple, Optional, Sequence, Set, Tuple

from recipeparser.core.recipe_words import INGREDIENTS_WORDS, words_of
from recipeparser.models import DirectionMention, StructuredIngredient, TokenizedDirection

log = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"\{\{([^|}]+)\|([^|}]+)(?:\|([^|}]*))?\}\}")
_PART_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:\s*([^\d\s./].*))?$")  # "50ml" too (F-225); never "1/2 cup"
_KEYWORDS = ("all", "rest", "none")
# Parts may exceed the line by this much before they are called wrong: "about" is everywhere.
_PART_SLACK = 1.05

TEMP_PREFIX = "temp:"
PAN_PREFIX = "pan_"
YIELD_PREFIX = "yield:"
_TEMP_MAIN = re.compile(r"^(-?\d+(?:\.\d+)?)([CF])$", re.ASCII)
_TEMP_GAS = re.compile(r"^gas(0\.25|0\.5|[1-9])$", re.ASCII)
_TEMP_FAN = re.compile(r"^fan=(-?\d+(?:\.\d+)?)([CF])$", re.ASCII)
# A range in one scale, low end first (Cayenne temperature ranges G1); never with a fan figure (G2).
_TEMP_RANGE = re.compile(r"^(-?\d+(?:\.\d+)?)([CF])-(-?\d+(?:\.\d+)?)([CF])$", re.ASCII)
_TEMP_MIN_C, _TEMP_MAX_C = -40.0, 300.0


class TempValue(NamedTuple):
    main: Optional[Tuple[str, float]]  # ("C" | "F" | "gas", number)
    fan: Optional[Tuple[str, float]]   # ("C" | "F", number)
    oven: bool
    core: bool = False                 # an internal (probe) temperature (pan-aware scaling D24)
    high: Optional[Tuple[str, float]] = None  # a range's high end; main is its low end (temperature ranges G4)


def _celsius(scale: str, number: float) -> float:
    return number if scale == "C" else (number - 32) * 5 / 9


def parse_temp_value(raw: str) -> Optional[TempValue]:
    """
    The value after ``temp:``, or None when it is malformed (D3, D13): ``[main][,core]`` or
    ``[main][,oven][,fan=...]``, where main may be a range in one scale, low end first, with no fan.
    """
    parts = [p.strip() for p in raw.split(",")]
    i, main, fan, oven, core, high = 0, None, None, False, False, None
    if (r := _TEMP_RANGE.match(parts[0])):
        if r.group(2) != r.group(4) or float(r.group(1)) >= float(r.group(3)):
            return None
        main, high, i = (r.group(2), float(r.group(1))), (r.group(4), float(r.group(3))), 1
    elif (m := _TEMP_MAIN.match(parts[0])):
        main, i = (m.group(2), float(m.group(1))), 1
    elif (g := _TEMP_GAS.match(parts[0])):
        main, oven, i = ("gas", float(g.group(1))), True, 1
    if main is not None and main[0] != "gas" and i < len(parts) and parts[i] == "core":
        core, i = True, i + 1
    if not core and i < len(parts) and parts[i] == "oven":
        oven, i = True, i + 1
    if not core and high is None and i < len(parts) and (f := _TEMP_FAN.match(parts[i])):
        fan, oven, i = (f.group(2), float(f.group(1))), True, i + 1
    if i != len(parts) or (main is None and fan is None):
        return None
    for reading in (main, fan, high):
        if reading is not None and reading[0] != "gas" and not _TEMP_MIN_C <= _celsius(*reading) <= _TEMP_MAX_C:
            return None
    return TempValue(main, fan, oven, core, high)


def is_temp_id(token_id: str) -> bool:
    """Whether a token's first field names a temperature, not an ingredient."""
    return token_id.startswith(TEMP_PREFIX)


def is_pan_id(token_id: str) -> bool:
    """Whether a token's first field names a tin."""
    return token_id.startswith(PAN_PREFIX)


def is_yield_id(token_id: str) -> bool:
    """Whether a token's first field names a yield count."""
    return token_id.startswith(YIELD_PREFIX)


def is_special_id(token_id: str) -> bool:
    """A temperature, a tin or a yield count: a token that names no ingredient."""
    return is_temp_id(token_id) or is_pan_id(token_id) or is_yield_id(token_id)


def temp_token(value: str, words: str) -> str:
    return "{{" + TEMP_PREFIX + value + "|" + words + "}}"


def pan_token(pan_id: str, words: str) -> str:
    return "{{" + pan_id + "|" + words + "}}"


def yield_token(count: int, words: str) -> str:
    return "{{" + YIELD_PREFIX + str(count) + "|" + words + "}}"


# Each word is in tests/fixtures/unit_kinds.json, with the unit it stands for, under one kind.
_UNIT_ALIASES: Dict[str, str] = {
    "cups": "cup", "c": "cup",
    "tablespoon": "tbsp", "tablespoons": "tbsp", "tbsps": "tbsp", "tbs": "tbsp", "tbl": "tbsp", "tb": "tbsp",
    "teaspoon": "tsp", "teaspoons": "tsp", "tsps": "tsp",
    "gram": "g", "grams": "g", "gr": "g", "gm": "g",
    "kilogram": "kg", "kilograms": "kg", "kgs": "kg",
    "ounce": "oz", "ounces": "oz",
    "pound": "lb", "pounds": "lb", "lbs": "lb",
    "millilitre": "ml", "millilitres": "ml", "milliliter": "ml", "milliliters": "ml",
    "litre": "l", "litres": "l", "liter": "l", "liters": "l",
}


class Use(NamedTuple):
    kind: str  # 'legacy' | 'all' | 'rest' | 'none' | 'part' | 'invalid'
    amount: Optional[float] = None
    unit: Optional[str] = None


def strip_fat_tokens(text: str) -> str:
    """'Mix {{ing_01|flour|all}}' -> 'Mix flour': every token replaced by its words."""
    return TOKEN_RE.sub(r"\2", text)


def parse_use(raw: Optional[str]) -> Use:
    """A token's third field, read the way the Cayenne client reads it (``directionMentions.ts``)."""
    if raw is None:
        return Use("legacy")
    use = raw.strip().lower()
    if use in _KEYWORDS:
        return Use(use)
    match = _PART_RE.match(raw.strip())
    if not match:
        return Use("invalid")
    amount = float(match.group(1))
    if amount <= 0:
        return Use("invalid")
    return Use("part", amount, match.group(2))


def _unit_key(unit: Optional[str]) -> Optional[str]:
    if unit is None:
        return None
    key = unit.strip().lower().rstrip(".")
    return _UNIT_ALIASES.get(key, key)


#: The unit key and the slack the parts check uses, for core/count_tokens.py's measured parts.
unit_key = _unit_key
PART_SLACK = _PART_SLACK


def _token(ingredient_id: str, words: str, use: str) -> str:
    return "{{" + ingredient_id + "|" + words + "|" + use + "}}"


# A token for an amount must wrap a quantity: a digit, a fraction, or a number word. The model has
# been seen putting the amount on the ingredient's name instead ("Place the {{ing_01|butter|175 g}}"),
# which a quantity-only chip would print as "Place the 175 g".
QUANTITY_WORDS = re.compile(
    r"\d|[¼½¾⅐-⅞]|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|"
    r"half|quarter|third|thirds|dozen|couple)\b",
    re.IGNORECASE,
)
# The words an amount token may hold besides numbers: units, number words and the few words that
# qualify a measure. Anything else — "1 cup freshly shelled (or frozen) peas" — means the model
# wrapped the ingredient's name with its quantity, and a quantity-only chip would drop the name.
# Cayenne's domain/directionMentions.ts holds the same list (QUANTITY_VOCABULARY); keep them alike.
QUANTITY_VOCABULARY = frozenset("""
    a an and or to of plus x about approximately approx around roughly scant generous heaped heaping
    level rounded good large small medium extra
    one two three four five six seven eight nine ten eleven twelve half halves quarter quarters third
    thirds dozen couple
    cup cups c tablespoon tablespoons tbsp tbsps tbs tbl tb teaspoon teaspoons tsp tsps t
    tablespoonful tablespoonfuls teaspoonful teaspoonfuls spoon spoons spoonful spoonfuls
    dessertspoon dessertspoons dsp cupful cupfuls teacup teacups gill gills
    gram grams g gr gm kilogram kilograms kg kgs milligram milligrams mg
    millilitre millilitres milliliter milliliters ml cl dl litre litres liter liters l
    ounce ounces oz fl fluid pound pounds lb lbs pint pints pt quart quarts qt gallon gallons
    pinch pinches dash dashes drop drops splash splashes knob knobs handful handfuls
    packet packets package packages pkg envelope envelopes sachet sachets can cans tin tins jar jars
    stick sticks clove cloves sprig sprigs slice slices piece pieces bunch bunches head heads
    inch inches cm mm glass glasses bottle bottles bag bags box boxes
""".split())
_NUMBER_RE = re.compile(r"\d+(?:[.,/]\d+)?|[¼½¾⅐-⅞]")

# Words that name no one ingredient (Cayenne F-495): "Measure all the ingredients" is not the
# butter. A whole amount there is one the source never wrote, so the use is demoted to none --
# unless the ingredient's own name holds the word ("dough" for "raw pizza dough"). Cayenne's
# domain/directionMentions.ts holds the same list (GENERIC_WORDS); keep them alike.
GENERIC_WORDS = frozenset((
    "ingredients", "dry ingredients", "wet ingredients", "remaining ingredients", "other ingredients",
    "filling ingredients", "mixture", "mix", "batter", "dough", "filling", "sauce", "glaze", "topping",
    "marinade", "base", "everything", "all", "them", "it", "lot", "rest",
))
_GENERIC_HEAD = re.compile(r"^(?:(?:all|both)\s+)?(?:(?:of\s+)?(?:the|your)\s+)?(.+)$", re.IGNORECASE)


def names_no_ingredient(words: str, ingredient_name: str) -> bool:
    """Whether a mention's words name no one ingredient, judged against that ingredient's own name."""
    m = _GENERIC_HEAD.match(words.strip())
    head = (m.group(1) if m else "").lower()
    if head not in GENERIC_WORDS:
        return False
    return re.search(r"(?:^|[^a-z])" + re.escape(head) + r"(?:[^a-z]|$)", ingredient_name, re.IGNORECASE) is None


def is_quantity(words: str) -> bool:
    """Whether ``words`` are a quantity and nothing more: "1/2 cup (60 g)", "two tablespoons", "120ml"."""
    if not QUANTITY_WORDS.search(words):
        return False
    rest = _NUMBER_RE.sub(" ", re.sub(r"\([^)]*\)", " ", words)).lower()
    return all(token in QUANTITY_VOCABULARY for token in re.findall(r"[a-z]+", rest))


# A quantity already in the text just before a token: "1 tablespoon of the ", "½ cup (60 g) ".
QUANTITY_BEFORE = re.compile(
    r"(?:\d|[¼½¾⅐-⅞]|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|half)\b)"
    r"\s*(?:[a-zA-Z.]+\s*){0,2}(?:\([^)]*\)\s*)?(?:of\s+)?(?:the\s+)?$",
    re.IGNORECASE,
)


# A quantity the text writes right before a whole-amount or remainder token: "Peel approximately 3
# {{bananas}}", "add one of the {{whites}}", "2 cups of the {{flour}}". Tighter than QUANTITY_BEFORE:
# the number must be followed only by up to two words, a parenthesis and "of the", so a number
# ending an earlier sentence ("Preheat to 350. Add the flour") does not count.
QUANTITY_JUST_BEFORE = re.compile(
    r"(?:\d|[¼½¾⅐-⅞]|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\b)"
    r"(?:\s*[a-zA-Z]+\.?){0,2}\s*(?:\([^)]*\)\s*)?(?:of\s+)?(?:the\s+)?$",
    re.IGNORECASE,
)


# A token, then the same words again as another token, any number of times: "{{ing_01|ingredients|all}},
# {{ing_02|ingredients|all}} and {{ing_03|ingredients|all}}". Between them stand marks, and "and" or "or" in one
# of the languages recipes come in.
_INGREDIENT_TOKEN = r"\{\{(?:(?!temp:|pan_|yield:)[^|{}]+)\|"
_AND_OR = "and|or|et|ou|und|oder|y|e|ed|o|od|u|en|of|och|og|eller|i|lub|albo|и|или|と|や|和|或"
_REPEATED_RE = re.compile(
    _INGREDIENT_TOKEN + r"([^|{}]+)(?:\|[^|{}]*)?\}\}"
    r"(?:[\s,;/&、，・]*(?:\b(?:" + _AND_OR + r")\b[\s,]*)?" + _INGREDIENT_TOKEN + r"\1(?:\|[^|{}]*)?\}\})+",
    re.IGNORECASE,
)


def _word_run(text: str) -> str:
    """The words of ``text`` in lower case, a space on each side of each, so that a run of them is a substring."""
    return " " + " ".join(re.findall(r"\w+", text.lower())) + " "


def _may_show_an_amount(words: str, raw_use: Optional[str], ing: Optional[StructuredIngredient]) -> bool:
    """Whether the app may show ``ing``'s amount at a token. "Ingredients", in any language, is never one food."""
    if ing is None or ing.amount is None or parse_use(raw_use).kind in ("none", "invalid"):
        return False
    return INGREDIENTS_WORDS.isdisjoint(words_of(words)) and not names_no_ingredient(words, ing.name)


def collapse_repeats(
    directions: Sequence[TokenizedDirection], source: str, ingredients: Sequence[StructuredIngredient]
) -> Tuple[List[TokenizedDirection], List[str]]:
    """
    One phrase wrapped once for each ingredient it stands for, written once again (#336): the model turned
    "Combine all ingredients in a blender" into "Combine all ingredients, ingredients, and ingredients in a
    blender", a token for each line. The words then name no one ingredient, so they carry no token. These stay:

    - a repeat that ``source``, the recipe's own directions, writes;
    - in a step, one that shows an amount, which tells two foods apart ("chocolate and chocolate", 100 g and 50 g);
    - equal amounts side by side, which are one for each ingredient;
    - a bare "all", "rest" or "none": a use where the words belong. The step has lost them, and must show it.

    Returns the directions and what was collapsed.
    """
    written = _word_run(source)
    by_id = {ing.id: ing for ing in ingredients}
    collapsed: List[str] = []

    def once(heading: bool, match: "re.Match[str]") -> str:
        said = strip_fat_tokens(match.group(0))
        words = match.group(1)
        if _word_run(said) in written or is_quantity(words) or words.strip().lower() in _KEYWORDS:
            return match.group(0)
        tokens = TOKEN_RE.finditer(match.group(0))
        if not heading and any(_may_show_an_amount(t[2], t[3], by_id.get(t[1])) for t in tokens):
            return match.group(0)
        collapsed.append(said)
        return words

    out = [
        TokenizedDirection(
            step=d.step, kind=d.kind, text=_REPEATED_RE.sub(partial(once, d.kind == "heading"), d.text)
        )
        for d in directions
    ]
    return out, collapsed


class _Mention(NamedTuple):
    step: int
    start: int
    end: int
    ingredient_id: str
    words: str
    raw: Optional[str]
    before: str


def _mentions(directions: Sequence[TokenizedDirection]) -> List[_Mention]:
    found: List[_Mention] = []
    for index, step in enumerate(directions):
        for match in TOKEN_RE.finditer(step.text):
            if is_special_id(match.group(1)):
                continue  # a temperature or a tin names no ingredient and carries no use
            before = strip_fat_tokens(step.text[: match.start()])
            found.append(_Mention(index, match.start(), match.end(), match.group(1), match.group(2),
                                  match.group(3), before))
    return found


def check_mentions(
    ingredients: Sequence[StructuredIngredient],
    directions: Sequence[TokenizedDirection],
) -> Tuple[List[TokenizedDirection], List[str]]:
    """
    Correct the uses the text and the arithmetic cannot support, so no mention claims a number it
    cannot have. Returns the directions, rewritten where needed, and one line per change. In order:

    - an amount that does not parse becomes ``none``;
    - ``all`` or ``rest`` on words that name no one ingredient ("all the ingredients", "the mixture")
      becomes ``none``: the chip would insert an amount the source never wrote (Cayenne F-495);
    - an amount on words that hold a quantity and the name together ("1 cup freshly shelled peas")
      becomes ``none``: the chip would print the quantity alone and lose the name;
    - an amount on words that are not a quantity — the model put it on the ingredient's name —
      becomes ``none`` when the text before already states a quantity ("1 tablespoon of the
      {{oil}}"), ``all`` when it is the line's whole amount ("Place the {{butter}}", 175 g of 175 g),
      and ``none`` otherwise;
    - every part (and remainder) of an ingredient whose parts, in its own unit, add up to more
      than the line gives becomes ``none`` — one of them is wrong, and nothing says which;
    - ``all`` beside a part or a remainder of the same ingredient becomes ``none``;
    - only the first ``all`` of an ingredient keeps it: "wash the rice … drain the rice" is one
      cup of rice, and printing it at every mention is noise;
    - ``all`` or ``rest`` right after a quantity the text writes ("Peel approximately 3 {{bananas}}")
      becomes ``none``: the chip would print a second number beside the first.

    A legacy token is left alone: the client has its own rule for those. The client applies these
    same checks again (direction amounts design, D10); this is the import's half, and it logs.
    """
    by_id = {ing.id: ing for ing in ingredients}
    mentions = _mentions(directions)
    changes: List[str] = []
    effective: List[Tuple[Use, Optional[str]]] = []  # the use, and the reason it changed

    for m in mentions:
        use = parse_use(m.raw)
        ing = by_id.get(m.ingredient_id)
        if use.kind == "invalid":
            effective.append((Use("none"), f"amount {m.raw!r} does not parse"))
        elif use.kind in ("all", "rest") and ing is not None and names_no_ingredient(m.words, ing.name):
            effective.append((Use("none"), "words that name no one ingredient"))
        elif use.kind == "part" and QUANTITY_WORDS.search(m.words) and not is_quantity(m.words):
            effective.append((Use("none"), "an amount on a quantity and the name together"))
        elif use.kind == "part" and not QUANTITY_WORDS.search(m.words):
            whole = (
                ing is not None and ing.amount is not None and _unit_key(use.unit) == _unit_key(ing.unit)
                and abs((use.amount or 0) - ing.amount) <= ing.amount * (_PART_SLACK - 1)
            )
            if QUANTITY_BEFORE.search(m.before):
                effective.append((Use("none"), "an amount on the name, and the text already states one"))
            elif whole:
                effective.append((Use("all"), "an amount on the name that is the line's whole amount"))
            else:
                effective.append((Use("none"), "an amount on the name, not on a quantity"))
        else:
            effective.append((use, None))

    over: Set[str] = set()
    for ing_id, ing in by_id.items():
        parts = [u for (u, _), m in zip(effective, mentions) if m.ingredient_id == ing_id and u.kind == "part"]
        if ing.amount is None or not parts:
            continue
        if all(_unit_key(p.unit) == _unit_key(ing.unit) for p in parts):
            if sum(p.amount or 0 for p in parts) > ing.amount * _PART_SLACK:
                over.add(ing_id)
    shared = {
        m.ingredient_id for (u, _), m in zip(effective, mentions) if u.kind in ("part", "rest")
    }

    seen_all: Set[str] = set()
    final: List[Optional[str]] = []
    for (use, reason), m in zip(effective, mentions):
        kind = use.kind
        if kind in ("part", "rest") and m.ingredient_id in over:
            kind, reason = "none", "its parts add up to more than the ingredient line"
        elif kind == "all" and m.ingredient_id in shared:
            kind, reason = "none", "'all' beside a part of the same ingredient"
        elif kind == "all" and m.ingredient_id in seen_all:
            kind, reason = "none", "the whole amount was already shown at an earlier mention"
        elif kind in ("all", "rest") and QUANTITY_JUST_BEFORE.search(m.before):
            # The text already writes how much; the chip would print a second number beside it.
            seen_all.add(m.ingredient_id)
            kind, reason = "none", "the text already writes a quantity just before it"
        if kind == "all":
            seen_all.add(m.ingredient_id)
        if reason is not None:
            changes.append(f"{m.ingredient_id} {m.words!r}: {reason}")
        final.append(m.raw if reason is None else kind)

    out: List[TokenizedDirection] = []
    cursor = 0
    for index, d in enumerate(directions):
        pieces: List[str] = []
        last = 0
        for m in mentions[cursor:]:
            if m.step != index:
                break
            pieces.append(d.text[last:m.start])
            chosen = final[cursor]
            keep = chosen == m.raw
            pieces.append(d.text[m.start:m.end] if keep else _token(m.ingredient_id, m.words, chosen or "none"))
            last = m.end
            cursor += 1
        pieces.append(d.text[last:])
        out.append(TokenizedDirection(step=d.step, kind=d.kind, text="".join(pieces)))
    return out, changes


_FOLD = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "\u00a0": " "})


def _fold(text: str) -> str:
    """One-for-one character folding, so positions in the folded text are positions in the text."""
    return text.translate(_FOLD)


def _locate(text: str, quote: str, context: str) -> List[int]:
    """
    Where ``quote`` may start in ``text``: the context's occurrences first, each giving the quote's
    place inside it; failing that, the quote's own occurrences. Curly quotes and dashes are folded
    on both sides, so "they’ll" in the step matches "they'll" in the model's context.
    """
    folded, q, c = _fold(text), _fold(quote), _fold(context)
    if c and q in c:
        offset = c.index(q)
        starts = [i + offset for i in _all(folded, c)]
        if starts:
            return starts
    return _all(folded, q)


def _all(text: str, needle: str) -> List[int]:
    found, at = [], text.find(needle)
    while needle and at >= 0:
        found.append(at)
        at = text.find(needle, at + 1)
    return found


def splice_mentions(
    steps: Sequence[str],
    mentions: Sequence[DirectionMention],
    valid_ids: Sequence[str],
    kinds: Sequence[Literal["step", "heading"]],
    step_numbers: Optional[Sequence[int]] = None,
) -> Tuple[List[TokenizedDirection], List[str]]:
    """
    Tokenized directions built from step texts and the mentions a model found in them. The text is
    the steps', always: a token is placed only where its quote is found verbatim, so a model that
    misquotes loses that chip, never a word of the recipe. Each mention is placed on its own — by
    its context, else by an unambiguous quote — and the placements are then taken in text order,
    so a model that lists mentions out of order or twice loses nothing; a repeat of a placement
    already taken, or one that would overlap it, is dropped. Returns the directions and one line
    per mention that could not be placed. ``kinds`` gives each step's kind, one per step;
    ``step_numbers`` keeps a recipe's own numbering.
    """
    if len(kinds) != len(steps):
        raise ValueError(f"splice_mentions: {len(kinds)} kinds for {len(steps)} steps; give one kind per step")
    valid = set(valid_ids)
    by_step: Dict[int, List[DirectionMention]] = {}
    dropped: List[str] = []
    for m in mentions:
        if m.ingredient_id not in valid:
            dropped.append(f"step {m.step}: unknown ingredient {m.ingredient_id!r}")
        elif not m.quote or any(c in m.quote for c in "{}|"):
            dropped.append(f"step {m.step}: unusable quote {m.quote!r}")
        elif not 1 <= m.step <= len(steps):
            dropped.append(f"step {m.step}: no such step")
        else:
            by_step.setdefault(m.step, []).append(m)

    out: List[TokenizedDirection] = []
    for index, text in enumerate(steps):
        placed: List[Tuple[int, int, DirectionMention]] = []
        taken: Set[int] = set()
        for m in by_step.get(index + 1, []):
            if kinds[index] == "heading":
                dropped.append(f"step {index + 1}: mention in a heading")
                continue
            candidates = _locate(text, m.quote, m.context)
            starts = [s for s in candidates if s not in taken]
            if candidates and not starts:
                continue  # the model listed a mention it had already listed
            # One candidate is a placement; several are a guess, unless the context named them.
            if len(starts) != 1 and not (starts and m.context and _fold(m.quote) in _fold(m.context)
                                         and _fold(m.context) in _fold(text)):
                dropped.append(f"step {m.step}: {m.quote!r} ({m.context!r}) not placed")
                continue
            start = starts[0]
            end = start + len(m.quote)
            if any(start < e and s < end for s, e, _ in placed):
                dropped.append(f"step {m.step}: {m.quote!r} overlaps another mention")
                continue
            taken.add(start)
            placed.append((start, end, m))
        placed.sort(key=lambda p: p[0])
        pieces: List[str] = []
        cursor = 0
        for start, end, m in placed:
            use = m.use.strip()
            pieces.append(text[cursor:start])
            pieces.append(_token(m.ingredient_id, text[start:end], use.lower() if use.lower() in _KEYWORDS else use))
            cursor = end
        pieces.append(text[cursor:])
        number = step_numbers[index] if step_numbers is not None else index + 1
        out.append(TokenizedDirection(step=number, kind=kinds[index], text="".join(pieces)))
    return out, dropped


#: For core/lost_words.py.
ingredient_token = _token
#: The placement rule splice_mentions uses, for the temperature and pan backfills.
locate = _locate
fold = _fold
celsius = _celsius


def is_tagged(directions: Sequence[TokenizedDirection]) -> bool:
    """Whether the directions carry ingredient tokens and every one says its use: written by 9.5.0 or
    later. Temperature and tin tokens say nothing either way and are not counted."""
    found = [match.group(3) for d in directions for match in TOKEN_RE.finditer(d.text)
             if not is_special_id(match.group(1))]
    return bool(found) and all(use is not None for use in found)
