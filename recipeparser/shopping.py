"""The shopping classify call (Cayenne's shopping list design, Part 3 §2).

One synchronous Gemini call that labels a Generate's ingredients — ``food``,
``aisle``, ``pantry``, ``count``, ``count_unit``, ``grams``, ``made`` — and nothing else.
The device merges, sums and writes; this module reads and writes no table. Quantities on
the list are computed in code (D5), so the model never sums.

The structural checks live here, with one retry: a reply that fails them is
asked for once more, and the second failure raises ``ClassifyCheckError``,
whose message the endpoint answers as a 502's detail. A food that shares no word
with its line is then asked about again, in a call of its own (Cayenne F-911).
"""
from __future__ import annotations

import json
import logging
import math
from typing import Dict, List, Literal, Optional, Sequence, get_args

from pydantic import BaseModel

from recipeparser.config import CLASSIFY_REASK_TIMEOUT_SECS, CLASSIFY_TIMEOUT_SECS, GEMINI_MODEL
from recipeparser.exceptions import ModelCallError
from recipeparser.gemini import _call_with_retry, _schema_for_gemini, call_once
from recipeparser.shopping_words import own_words, same_food, shares_a_word

log = logging.getLogger(__name__)

Aisle = Literal[
    "produce", "meat_fish", "dairy_eggs", "bakery", "dry_goods", "spices",
    "condiments", "tins_jars", "frozen", "drinks", "household", "other",
]

#: The twelve aisle keys, in store order (shopping design, *Aisles*). Cayenne's
#: `domain/aisles.ts` and Postgres's checks carry the same list; the response
#: schema below enumerates it so the model cannot answer outside it. Derived
#: from the Literal so the schema and the prompt cannot desync.
AISLES: tuple[str, ...] = get_args(Aisle)


class ClassifyIngredient(BaseModel):
    """One scaled ingredient as the device sends it: the key names the
    contribution (``<recipe_id>:<ingredient_id>``), the rest is evidence."""

    key: str
    text: str
    name: str
    amount: Optional[float] = None
    unit: Optional[str] = None


class ClassifiedItem(BaseModel):
    key: str
    food: str
    aisle: Aisle
    pantry: bool
    count: Optional[float] = None
    count_unit: Optional[str] = None
    made: bool
    # At the recipe's base servings, the weight a shopper buys for the ingredient.
    grams: Optional[float] = None


class ClassifyReply(BaseModel):
    items: List[ClassifiedItem]


class ClassifyCheckError(RuntimeError):
    """The model's reply failed a structural check twice; the message is the
    reason the endpoint's 502 carries."""


_PROMPT_HEAD = """You are a grocery shopping classifier. For each ingredient below, say what a \
shopper buys for it.

Rules:
- "food" names what a shopper buys, singular and lower case ("egg", not "Eggs").
- Reuse a food from KNOWN FOODS only when the ingredient is exactly that \
product, spelled exactly as the known food is; never answer a generic known \
food ("cheese", "flour", "chicken") for a specific ingredient ("cheddar", \
"bread flour", "turkey").
- Keep a variety only when it changes what is bought: "red onion" stays \
"red onion"; "diced onion" is "onion"; "free-range eggs" is "egg".
- Leave out every word that only names a grade, grain, origin or brand of \
one food, where a shopper could buy any of them for the recipe: "kosher \
salt", "Maldon salt" and "flaky sea salt" are "salt"; "granulated sugar" is \
"sugar"; "freshly ground black pepper" is "black pepper"; "Diamond Crystal \
kosher salt" is "salt". This holds for foods not named here too.
- Keep a word that makes it another purchase, even when it looks like a \
grade or origin: celery salt, smoked paprika, caster sugar, brown sugar and \
white pepper are each their own food; so are sea bass, flaky pastry, \
granulated garlic and fine green beans, where the word names another food; \
and so are Dijon mustard, Greek yogurt and Thai basil, where the origin names \
a style sold apart.
- Never equate functionally distinct products, even when a KNOWN FOOD is \
close: baking soda is not baking powder, sweetened condensed milk is not \
evaporated milk, celery salt is not salt.
- "aisle" is the store aisle the food is found in, one of: {aisles}.
- "pantry" is true for what a typical home kitchen keeps in stock (salt, oil, \
flour, dried spices).
- "made" is true for an ingredient the cook makes rather than buys: a \
leftover from another dish, or a component prepared in the recipe itself \
("leftover roast turkey", "chocolate ganache", "homemade pastry"). A made \
ingredient still gets a "food" and an "aisle". An ingredient that is bought \
and then cooked or prepared ("cooked rice", "melted butter", "toasted \
almonds") is not made, and neither is one that may be shop-bought. An \
ingredient whose line sends the cook to another recipe for it ("ragù \
bolognese (choose either this version)", "1 recipe pie dough, see page 12") \
is not made: this recipe does not prepare it. When unsure, "made" is false.
- "count" is how many whole units a shopper buys for this ingredient (2.2 \
onion, 0.3 head garlic, 1 tin). When "count" is set, "count_unit" names \
what is counted: the food itself, singular ("onion", "egg"), or how it is \
bought ("tin", "head", "bunch", "stick") - never a cooking measure ("cup", \
"tbsp"). Use null for both "count" and "count_unit" when the food is \
bought by weight or volume (flour, milk, mince, cheese); never invent a \
pack ("block", "bag", "packet", "wedge") the recipe does not name.
- Fresh herbs are counted in "bunch", "count" being the fraction of a \
supermarket bunch the amount needs (2 tbsp chopped parsley is 0.25 bunch); \
never "sprig" or "leaf". Dried or ground herbs are not bunches: no count.
- Whole produce sold as separate items (onion, shallot, carrot, lemon) is \
counted whatever measure the recipe uses, and "count" stays the number of \
items the amount needs, a fraction when it is less than one (4 garlic \
cloves is 0.4 head). Estimate it from the volume or weight, not by echoing \
the amount: "1/2 cup diced shallot" is "shallot", a count of about 2. \
Produce the recipe gives by weight, or sold loose in bags (spinach, \
berries, frozen peas), is not counted; potatoes given as a number are.
- "grams" is the weight a shopper buys for this ingredient at the amount \
given, in grams, of the food as bought (raw or dry, not cooked: "2 cups \
cooked rice" is the dry rice), whatever "count" is (counted produce or \
meat still gets grams). Never 0: use null when there is nothing to buy. \
Always null, even when a count is set, for: eggs ("3 large eggs" gives \
null); a line with no amount ("parsley, to garnish" gives null, as does \
"salt to taste"); a liquid or a food bought by volume (milk, stock, oil); \
and a container counted whole (a tin). Otherwise set it for a food bought \
by weight: a solid (spoonfuls included), a herb measure, or counted \
produce or meat.
- Answer every ingredient by its "key", each exactly once.

KNOWN FOODS:
{known_foods}

INGREDIENTS:
{ingredients}
"""


def _is_aisle_key(food: str) -> bool:
    return food.strip().lower() in AISLES


def _is_doubtful(food: str, ingredient: ClassifyIngredient) -> bool:
    """True when *food* shares no word with its line, or is an aisle key the ingredient is not called (F-911)."""
    if _is_aisle_key(food):
        return ingredient.name.strip().lower() != food.strip().lower()
    return not shares_a_word(food, ingredient.text, ingredient.name)


def build_classify_prompt(
    ingredients: Sequence[ClassifyIngredient], known_foods: Sequence[str]
) -> str:
    """The classify prompt. Everything from ``KNOWN FOODS:`` on is the work
    unit — the golden client keys recordings on it (its ``_BODY_MARKERS``)."""
    seen: dict[str, None] = {}
    for food in known_foods:
        cleaned = food.strip()
        # A household that was answered "other" before F-911 remembers it as a food.
        if cleaned and not _is_aisle_key(cleaned):
            seen.setdefault(cleaned, None)
    return _PROMPT_HEAD.format(
        aisles=", ".join(AISLES),
        known_foods=json.dumps(list(seen), ensure_ascii=False),
        ingredients="\n".join(
            json.dumps(i.model_dump(), ensure_ascii=False) for i in ingredients
        ),
    )


def _check(items: List[ClassifiedItem], ingredients: Sequence[ClassifyIngredient]) -> None:
    """Raise ValueError naming the first failed structural check (Part 3 §2)."""
    wanted = [i.key for i in ingredients]
    got = [i.key for i in items]
    if sorted(got) != sorted(wanted):
        raise ValueError(
            f"the reply's keys do not match the request: {len(got)} items for "
            f"{len(wanted)} ingredients, each key required exactly once"
        )
    for item in items:
        if not item.food.strip():
            raise ValueError(f"empty food for key {item.key}")
        if item.aisle not in AISLES:
            raise ValueError(f"unknown aisle {item.aisle!r} for key {item.key}")
        if item.count is not None and (not math.isfinite(item.count) or item.count < 0):
            raise ValueError(f"count must be a finite number >= 0 for key {item.key}")
        if item.grams is not None and (not math.isfinite(item.grams) or item.grams <= 0):
            raise ValueError(f"grams must be null or a finite number > 0 for key {item.key}")
        has_unit = bool(item.count_unit and item.count_unit.strip())
        if (item.count is None) != (not has_unit):
            raise ValueError(
                f"count_unit must be set exactly when count is, for key {item.key}"
            )


def _once(client, prompt: str, *, reask: bool = False) -> List[ClassifiedItem]:
    """One call, read into items. ``reask`` is the short one about doubtful lines: its own timeout, no retry."""
    timeout_secs = CLASSIFY_REASK_TIMEOUT_SECS if reask else CLASSIFY_TIMEOUT_SECS
    config = {
        "response_mime_type": "application/json",
        "response_json_schema": _schema_for_gemini(ClassifyReply),
        "http_options": {"timeout": timeout_secs * 1000},
    }
    if reask:
        response = call_once(client, GEMINI_MODEL, prompt, config, what="Shopping classify")
    else:
        response = _call_with_retry(
            client,
            model=GEMINI_MODEL,
            contents=prompt,
            config=config,
            what="Shopping classify",
            # One retry, not the whole ladder: a person is waiting on Generate
            # (/embed's precedent).
            max_retries=1,
        )
    text = (getattr(response, "text", "") or "").strip()
    if not text:
        raise ValueError("the model returned an empty reply that cannot be read")
    try:
        reply = ClassifyReply.model_validate(json.loads(text))
    except Exception as exc:  # fail-loud.bare-except-ok: re-raised as the stable ValueError the check-retry reads
        # The Pydantic/JSON detail is for the log, not the cook: the 502 this
        # feeds (classify_ingredients -> ClassifyCheckError -> the endpoint)
        # must stay a stable sentence, never a raw exception dump.
        log.warning("Classify reply could not be read: %s", exc)
        raise ValueError("the model's reply could not be read as the classify schema") from exc
    return reply.items


def _ask_again(
    client, ingredients: Sequence[ClassifyIngredient], known_foods: Sequence[str]
) -> Dict[str, ClassifiedItem]:
    """The doubtful lines' second answers by key; empty when the call fails, which never fails the add.

    A cancel or a spent daily quota is neither a doubtful food nor this call's to judge: both pass through.
    """
    try:
        items = _once(client, build_classify_prompt(ingredients, known_foods), reask=True)
        _check(items, ingredients)
    except (ValueError, ModelCallError) as exc:
        log.warning("Classify re-ask of %d line(s) failed: %s", len(ingredients), type(exc).__name__)
        return {}
    return {i.key: i for i in items}


def _settle(
    client,
    items: List[ClassifiedItem],
    ingredients: Sequence[ClassifyIngredient],
    known_foods: Sequence[str],
) -> List[ClassifiedItem]:
    """Ask again about the foods that share no word with their lines, and keep what stands (F-911).

    The second answer, when it shares a word with the line or the two calls agree; else the line's own
    words, with no count or weight, which were worked out for another food. A long call with many known
    foods grabs a nearby one; a short call about the same lines did not (Cayenne, 2026-11-29).
    """
    by_key = {i.key: i for i in ingredients}
    doubtful = {i.key for i in items if _is_doubtful(i.food, by_key[i.key])}
    if not doubtful:
        return items
    # Offered the same wrong neighbour twice, both calls can answer it, and agreeing then says nothing.
    doubted = [i.food for i in items if i.key in doubtful]
    offered = [k for k in known_foods if not any(same_food(k, d) for d in doubted)]
    again = _ask_again(client, [i for i in ingredients if i.key in doubtful], offered)
    own = 0
    settled: List[ClassifiedItem] = []
    for first in items:
        ingredient = by_key[first.key]
        second = again.get(first.key)
        if first.key not in doubtful:
            settled.append(first)
        elif second is not None and (
            not _is_doubtful(second.food, ingredient)
            or (same_food(first.food, second.food) and not _is_aisle_key(second.food))
        ):
            settled.append(second)
        else:
            own += 1
            settled.append((second or first).model_copy(update={
                "food": own_words(ingredient.name) or first.food,
                "count": None, "count_unit": None, "grams": None,
            }))
    log.warning("Classify asked again about %d of %d line(s); %d took their own words.", len(doubtful), len(items), own)
    return settled


def classify_ingredients(
    client,
    ingredients: Sequence[ClassifyIngredient],
    known_foods: Sequence[str],
) -> List[ClassifiedItem]:
    """Label every ingredient, retrying one failed check (Part 3 §2).

    ``_call_with_retry`` covers transport and quota; this loop covers a reply
    that parses but fails a structural check, as REFINE's parse loop does.
    """
    prompt = build_classify_prompt(ingredients, known_foods)
    last = ""
    for attempt in (1, 2):
        try:
            items = _once(client, prompt)
            _check(items, ingredients)
            break
        except ValueError as exc:
            last = str(exc)
            log.warning("Classify check failed (attempt %d/2): %s", attempt, last)
    else:
        raise ClassifyCheckError(last)
    return _settle(client, items, ingredients, known_foods)
