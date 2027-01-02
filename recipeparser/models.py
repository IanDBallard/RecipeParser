"""Pydantic models for structured Gemini output."""
import logging
import math
from typing import Any, Dict, List, Literal, NamedTuple, Optional, Tuple, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    field_validator,
    model_validator,
)

SOURCE_SYSTEMS = ("US", "UK", "EU", "AU", "Imperial")  # verbatim-ingestion D4


class RecipeExtraction(BaseModel):
    # The ingredient lines whose amount the source gives only as a symbol (core.unreadable_amounts, #354). Set by
    # extract(), never by the model: private, so it is no part of the schema the model answers.
    _amounts_to_check: Tuple[str, ...] = PrivateAttr(default=())

    @property
    def amounts_to_check(self) -> Tuple[str, ...]:
        """The ingredient lines whose amount the cook must check against the source."""
        return self._amounts_to_check

    def with_amounts_to_check(self, lines: Tuple[str, ...], notes: str) -> "RecipeExtraction":
        """A copy with ``lines`` to check, and the ``notes`` that name them."""
        copy = self.model_copy(update={"notes": notes})
        copy._amounts_to_check = lines
        return copy

    name: str = Field(description="The name or title of the recipe.")
    photo_filename: Optional[str] = Field(
        default=None,
        description=(
            "The filename of the hero/finished-dish photo for this recipe. "
            "If a [HERO IMAGE: filename] marker is present, always use that filename. "
            "Otherwise look for an [IMAGE: filename] marker that appears just before the "
            "recipe title/ingredients, or just after the last ingredient and before the "
            "first method step. "
            "Ignore images embedded within numbered method steps — those are process shots. "
            "If no suitable hero image is present, leave blank."
        ),
    )
    servings: Optional[str] = Field(
        default=None, description="Number of servings (e.g., '4 servings', '2-4')."
    )
    prep_time: Optional[str] = Field(
        default=None, description="Preparation time (e.g., '15 mins')."
    )
    cook_time: Optional[str] = Field(
        default=None, description="Cook time (e.g., '30 mins')."
    )
    ingredients: List[str] = Field(
        description=(
            "List of ingredients, each copied exactly as the source writes it. Convert "
            "unicode fractions to text fractions (e.g. ½ -> 1/2)."
        ),
    )
    directions: List[str] = Field(
        description="List of step-by-step cooking instructions."
    )

    @field_validator("ingredients", "directions", mode="before")
    @classmethod
    def _coerce_str_to_list(cls, v):
        """
        Guard against Gemini returning a plain string instead of a JSON array
        for list fields (observed with very large normalised chunks).  Split on
        newlines so each line becomes one list item; filter blank lines.
        """
        if isinstance(v, str):
            return [line for line in v.splitlines() if line.strip()]
        return v

    notes: Optional[str] = Field(
        default=None,
        description="Any additional notes or headnotes from the author.",
    )

    stated_source: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "The publication, website or book this text names as its own source, exactly as the "
            "text names it: a masthead, a book title, a site name. Never the name of an AI model or "
            "a tool. null when the text does not say."
        ),
    )
    byline: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "The recipe author's name when a byline is printed ('By Melissa Clark' gives 'Melissa Clark'). "
            "null when none is printed."
        ),
    )
    total_time: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "The total or overall time when the text states one ('Total Time 8 to 10 hours, plus "
            "refrigeration'). Never the sum of prep and cook. null when the text states no total."
        ),
    )
    description: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "The headnote or introduction printed with the recipe, in the source's own words, at most "
            "one paragraph. null when there is none."
        ),
    )
    nutritional_info: Optional[str] = Field(
        default=None,
        repr=False,
        description=(
            "The recipe's nutrition statement, verbatim, as one line ('572 calories; 19 grams fat; "
            "35 grams protein'). null when the text carries none."
        ),
    )

    # Populated by the pipeline after extraction — not part of the LLM schema.
    # exclude=True keeps it out of Gemini's response_schema so the model never
    # tries to fill it in.
    categories: List[str] = Field(
        default_factory=lambda: ["EPUB Imports"],
        exclude=True,
        description="Paprika taxonomy categories assigned by the categorisation pass.",
    )


class RecipeList(BaseModel):
    recipes: List[RecipeExtraction] = Field(
        description="A list of all distinct recipes found in the text chunk."
    )


# --- Cayenne Specific Models ---

# The measure facts on a line (Cayenne's measure facts design, 2026-11-29): the writer's second measure,
# the AI's facts, and the food and form they are of. REFINE is not asked for them: refine_json_schema()
# leaves them out, and the facts ask's refine_measures_schema() adds those the AI answers.
MEASURE_FIELDS = ("also_amount", "also_unit", "also_each", "g_per_ml", "g_each", "measure_food", "measure_form")
EachOrTotal = Literal["each", "total", "unknown"]


def measure_number(raw: object) -> Optional[float]:
    """A finite number as the model wrote it; a boolean, a numeric string or anything else is no number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        return raw if math.isfinite(raw) else None
    except OverflowError:  # an integer too big for a float
        return None


def measure_text(raw: object) -> Optional[str]:
    """A string as the model wrote it; anything else, and one no database can hold, is no text."""
    if not isinstance(raw, str):
        return None
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:  # half of a surrogate pair
        return None
    return None if "\x00" in raw else raw


def measure_each(raw: object) -> Optional[EachOrTotal]:
    """One of the three words; anything else is no answer."""
    return next((word for word in get_args(EachOrTotal) if word == raw), None)


class StructuredIngredient(BaseModel):
    id: str = Field(description="Unique ID for cross-linking, e.g., \"ing_01\"")
    kind: Literal["ingredient", "heading"] = Field(
        description=(
            "\"heading\" for a line that names a part of the recipe and lists nothing to buy "
            "(\"For the sauce:\", \"PUDDING\", \"To serve:\"); \"ingredient\" for every other line, "
            "including a food with no amount (\"Butter for greasing\")."
        ),
    )
    amount: Optional[float] = Field(
        default=None,
        description="Numeric quantity, e.g. 1.5. null when the source states no amount ('salt to taste').",
    )
    unit: Optional[str] = Field(default=None, description="Unit of measure, e.g., \"cups\".")
    name: str = Field(description="Core name, e.g., \"flour\".")
    fallback_string: str = Field(description="Full original string, e.g., \"1 1/2 cups flour\".")
    state: Optional[Literal["liquid", "solid"]] = Field(
        default=None,
        description=(
            "Whether the ingredient is pourable as the recipe uses it (liquid) or not (solid). "
            "null when the line has no amount or no volume/weight unit."
        ),
    )
    line_index: Optional[int] = Field(
        default=None,
        description=(
            "0-based index of the raw ingredient line this entry was parsed from. "
            "Every line, heading or ingredient, yields exactly one entry. "
            "null only when the entry is not tied to a single line."
        ),
    )
    # MEASURE_FIELDS. A malformed one costs itself, never the recipe; every other field stays strict.
    also_amount: Optional[float] = None
    also_unit: Optional[str] = None
    also_each: Optional[EachOrTotal] = None
    g_per_ml: Optional[float] = None
    g_each: Optional[float] = None
    measure_food: Optional[str] = None
    measure_form: Optional[str] = None

    @field_validator("also_amount", "g_per_ml", "g_each", mode="before")
    @classmethod
    def _a_measure_that_is_no_number_is_null(cls, v: Any) -> Any:
        return measure_number(v)

    @field_validator("also_unit", "measure_food", "measure_form", mode="before")
    @classmethod
    def _a_measure_word_that_is_no_text_is_null(cls, v: Any) -> Any:
        return measure_text(v)

    @field_validator("also_each", mode="before")
    @classmethod
    def _any_other_word_for_each_or_total_is_null(cls, v: Any) -> Any:
        return measure_each(v)


class TokenizedDirection(BaseModel):
    step: int = Field(description="1-based step number.")
    text: str = Field(
        description=(
            "Direction text with Fat Tokens {{id|words|use}}: words exactly as written, use one of "
            "all, rest, none, or an amount such as '0.5 cup'; and temperature tokens "
            "{{temp:VALUE|words}}, VALUE such as '180C,oven,fan=160C', '350F', 'gas4' or '155F-160F,core'."
        )
    )
    kind: Literal["step", "heading"] = Field(
        description="step, or heading for a section heading whose text is the heading's words."
    )


class DirectionMention(BaseModel):
    """One ingredient mention in a raw direction step, as the re-tagging pass reports it."""
    step: int = Field(description="1-based number of the step the mention is in.")
    quote: str = Field(description="The words to wrap, copied exactly from that step.")
    context: str = Field(
        default="",
        description=(
            "The quote with about five words around it, copied exactly from the step: it "
            "tells apart two mentions with the same words."
        ),
    )
    ingredient_id: str = Field(description="The id of the ingredient the words refer to.")
    use: str = Field(description="all, rest, none, or the amount as a decimal and a unit, e.g. '0.5 cup'.")


class DirectionMentions(BaseModel):
    """The re-tagging pass's whole answer for one recipe."""
    mentions: List[DirectionMention] = Field(default_factory=list)


class TemperatureMention(BaseModel):
    """One temperature in a direction step, as the temperature backfill reports it (Cayenne oven temperatures)."""
    step: int = Field(description="1-based number of the step the temperature is in.")
    quote: str = Field(description="The words to wrap, copied exactly from that step.")
    context: str = Field(
        default="",
        description=(
            "The quote with about five words around it, copied exactly from the "
            "step."
        ),
    )
    value: str = Field(
        description="What the writer meant: '180C,oven', '350F', 'gas4', '180C,oven,fan=160C', '350F-375F'."
    )


# Yield kinds (Cayenne yield kinds 11.3). Words are plain strings, not Literals: a word outside the
# list must not fail validation and cost the recipe. core/yields.py enforces the vocabularies.
class _Lenient(BaseModel):
    """A field of the wrong shape (a number for a word, a string for an object) takes its default instead of
    failing the model: a model slip costs the field, never the recipe."""

    @field_validator("*", mode="wrap")
    @classmethod
    def _slip_costs_the_field(cls, value: Any, handler: ValidatorFunctionWrapHandler, info: ValidationInfo) -> Any:
        try:
            return handler(value)
        except ValidationError:
            return cls.model_fields[info.field_name].get_default(call_default_factory=True)


class YieldContainer(_Lenient):
    """The pastry or dough container (or lid) a recipe makes."""
    pastry: Optional[str] = Field(
        default=None,
        description="The pastry type by how it is made: shortcrust, sweet-shortcrust, puff, hot-water, suet, "
                    "pizza-dough, crumb or filo.",
    )
    base: Optional[bool] = Field(default=None, description="true when the method lines the bottom of the dish.")
    sides: Optional[str] = Field(
        default=None, description="How far the pastry goes up the sides: full, short or none."
    )
    top: Optional[str] = Field(
        default=None, description="What covers the filling: none, full (a lid), lattice or crumble."
    )
    thickness: Optional[str] = Field(
        default=None,
        description="standard unless the recipe states a thickness, then the nearest of thin, standard or thick.",
    )
    # Positions are checked in core/yields.py; a bad entry must not fail validation.
    component_lines: List[Any] = Field(
        default_factory=list,
        description="1-based positions in the INGREDIENTS list of the lines that make the crust or dough.",
        json_schema_extra={"items": {"type": "integer"}},
    )
    topping_lines: List[Any] = Field(
        default_factory=list,
        description="1-based positions in the INGREDIENTS list of the lines that make a crumble, streusel or "
                    "pizza topping.",
        json_schema_extra={"items": {"type": "integer"}},
    )


class YieldArea(_Lenient):
    """An area recipe's yield (the recipe covers or fills something else and scales by the area it covers): how
    many rounds of what size."""
    count: Optional[float] = Field(default=None, description="How many tins or rounds the recipe makes.")
    noun: Optional[str] = Field(default=None, description="What they are, as the recipe says: tin, round, base.")
    diameter_mm: Optional[float] = Field(default=None, description="Each one's diameter in millimetres.")


class YieldPieces(_Lenient):
    """A pieces recipe's yield: how many, and how big as the recipe states."""
    count: Optional[float] = Field(default=None, description="How many pieces the recipe makes.")
    noun: Optional[str] = Field(default=None, description="What they are: loaf, roll, bagel, pasty.")
    weight_g: Optional[float] = Field(default=None, description="Each piece's weight in grams; null when not stated.")
    diameter_mm: Optional[float] = Field(
        default=None, description="Each piece's diameter in millimetres; null when not stated."
    )


class YieldAnswer(_Lenient):
    """How a recipe's yield is measured."""
    kind: Optional[str] = Field(default=None, description="servings, pieces or area.")
    container: Optional[YieldContainer] = Field(
        default=None, description="The pastry or dough container the recipe makes; null when it makes none."
    )
    area: Optional[YieldArea] = Field(default=None, description="Only on an area recipe; otherwise null.")
    pieces: Optional[YieldPieces] = Field(default=None, description="Only on a pieces recipe; otherwise null.")


class TemperatureMentions(BaseModel):
    """The temperature backfill's whole answer for one recipe."""
    mentions: List[TemperatureMention] = Field(default_factory=list)


class PanDims(BaseModel):
    """A tin's inside size in millimetres."""
    d: Optional[float] = Field(default=None, description="Diameter, for a round tin.")
    w: Optional[float] = Field(default=None, description="Width, for a rectangle or loaf.")
    l: Optional[float] = Field(default=None, description="Length, for a rectangle or loaf.")  # noqa: E741
    depth: Optional[float] = Field(default=None, description="Depth, only if the recipe states it.")


# Shapes, families and bake types are plain strings, not Literals: a word outside the list must
# not fail validation and cost the recipe (the source_uom_system_detected precedent). core/pans.py
# enforces the vocabulary.
class RecipePan(BaseModel):
    """One kind of tin a recipe bakes in."""
    id: str = Field(description="pan_01, pan_02, \u2026 in order of first mention.")
    raw: str = Field(description="The recipe's words naming the tin(s), copied exactly.")
    # No lower bound: validation must never fail on a count.
    count: int = Field(
        default=1,
        description="How many of this tin the recipe uses (two 20 cm tins \u2192 2).",
    )
    shape: Optional[str] = Field(
        default=None, description="round, square, rect, loaf, ring, flat-round, sheet; null if unknown."
    )
    family: Optional[str] = Field(
        default=None,
        description=(
            "round-cake, square, traybake, sheet, loaf, ring, tart, pie, pizza, stovetop; "
            "null if unknown."
        ),
    )
    dims_mm: PanDims = Field(
        default_factory=PanDims,
        description=(
            "Inside size in millimetres (inches \u00d7 25.4): d for a round, l and w for a rectangle "
            "or loaf, depth only if the recipe states it."
        ),
    )
    capacity_ml: Optional[float] = Field(
        default=None,
        description="Only when the recipe names the tin by volume ('a 1.5 litre tin', 'a 10-cup Bundt').",
    )
    catalog_hint: Optional[str] = Field(
        default=None, description="Only for the named tins listed in the prompt; otherwise null."
    )
    # Set by a person editing the tin; the model is never asked for it (stripped from its schema).
    edited: bool = False
    # Set by a person removing the tin, kept so a restore round-trips it; stripped from the model's schema too.
    removed: bool = False


_BAKE_TYPE_DESC = (
    "What the recipe bakes, one word from the prompt's list of 15 bake types; null when nothing bakes."
)
# Cayenne pie tins (owner, 2026-11-01): asked before bake_type, so a recipe that fills its own crust
# can never be pie-shell; core.pans.check_bake drops a pie-shell answer when a quote is given. A yes/no
# field followed the model's own bake type; a quote has to be found in the steps.
_FILLING_QUOTE_DESC = (
    "The words of the step that puts a filling or topping into or onto a pastry or crumb crust (pours,"
    " spreads, spoons, divides or arranges it), copied exactly from that step; null when no step does or"
    " there is no crust."
)
_BAKE_STEP_DESC = (
    "0-based index into tokenized_directions of the step that bakes; null when nothing bakes."
)


class PanMention(BaseModel):
    """A tin named in a direction step."""
    step: int = Field(description="1-based number of the step the tin is named in.")
    quote: str = Field(description="The words naming the tin, copied exactly from that step.")
    context: str = Field(
        default="", description="The quote with about five words around it, copied exactly from the step."
    )
    pan_id: str = Field(description="The id of the pan in pans this refers to.")


class CoreMention(BaseModel):
    """An internal temperature named in a direction step."""
    step: int = Field(description="1-based number of the step the temperature is in.")
    quote: str = Field(description="The words of the internal temperature, copied exactly.")


class PanAnswer(BaseModel):
    """The pan pass's whole answer for one recipe."""
    pans: List[RecipePan] = Field(default_factory=list)
    filling_quote: Optional[str] = Field(default=None, description=_FILLING_QUOTE_DESC)
    bake_type: Optional[str] = Field(default=None, description=_BAKE_TYPE_DESC)
    bake_step: Optional[int] = Field(default=None, description=_BAKE_STEP_DESC)
    mentions: List[PanMention] = Field(default_factory=list)
    core: List[CoreMention] = Field(default_factory=list)


class CayenneRefinement(BaseModel):
    """Internal refinement pass output."""
    title: str
    base_servings: Optional[int] = Field(
        description=(
            "How many people one batch of this recipe serves. When the recipe states servings, that "
            "number; otherwise your best estimate for a home cook from the whole recipe. Never the "
            "number of cakes, loaves, tins, pans or jars it makes."
        ),
    )
    structured_ingredients: List[StructuredIngredient]
    tokenized_directions: List[TokenizedDirection]
    grid_categories: Dict[str, List[str]] = Field(
        default_factory=dict,
        description=(
            "Multipolar categorization result. Keys are axis names (e.g. 'Cuisine'), "
            "values are lists of 0-2 matching tags from that axis. "
            "Return [] for any axis that does not apply — never hallucinate tags."
        ),
    )
    # A plain string, not a Literal: a word outside the five must not fail validation and cost the
    # recipe. refine() keeps only the five (verbatim-ingestion D5).
    source_uom_system_detected: Optional[str] = Field(
        default=None,
        description=(
            'The measuring system the writer used: one of "US", "UK", "EU", "AU", "Imperial", judged '
            "only from evidence in the recipe or its source host. null when there is no evidence."
        ),
    )
    source_uom_system_evidence: Optional[str] = Field(
        default=None,
        description=(
            "The words that judgement rests on, quoted exactly from the recipe, or the "
            "source host exactly as given."
        ),
    )
    pans: List[RecipePan] = Field(
        default_factory=list, description="The tins the recipe bakes in; [] when none."
    )
    filling_quote: Optional[str] = Field(default=None, description=_FILLING_QUOTE_DESC)
    bake_type: Optional[str] = Field(default=None, description=_BAKE_TYPE_DESC)
    bake_step: Optional[int] = Field(default=None, description=_BAKE_STEP_DESC)
    yield_spec: Optional[YieldAnswer] = Field(
        default=None, description="How the recipe's yield is measured; null when it cannot be told."
    )
    # What check_yield made of yield_spec: the dict that is stored. Set by refine(), never by the model,
    # so refine_json_schema() leaves it out.
    yield_checked: Optional[dict] = None

    @field_validator("yield_spec", mode="wrap")
    @classmethod
    def _a_malformed_yield_costs_the_yield(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        try:
            return handler(value)
        except ValidationError as exc:
            logging.getLogger(__name__).warning("yield_spec of the wrong shape dropped: %s", exc)
            return None


# What a recipe can be (core.roles judges it); the words an export's `roles` states.
Role = Literal["dish", "component"]
ROLES: Tuple[Role, ...] = get_args(Role)

# Where a recipe's base_servings came from (scale-sheet redesign D44).
ServingsSource = Literal["stated", "counted", "tin", "estimated"]
_SERVINGS_SOURCES = frozenset(get_args(ServingsSource))

# What may stand beside each delivery state in recipe_originals (Cayenne's recipe_originals_delivery_error_check):
# why it was not translated, why it waits, why it stopped. A stopped delivery always says why.
_DELIVERY_ERRORS: Dict[str, tuple] = {
    "done": (None, "master_changed"),
    "pending": (None, "ai_unavailable"),
    "stopped": ("no_allowance", "numbers_changed", "not_translatable", "failed"),
}


#: The source-text columns (D2), in the order of Cayenne's recipe_text_columns(): the text a delivery translates and
#: the database hashes. test_text_dispositions.py holds them, and RecipeOriginal's text fields, to the table.
SOURCE_TEXT_COLUMNS = (
    "title", "ingredient_lines", "direction_steps", "notes", "description", "prep_note", "cook_note",
    "servings_note", "nutritional_info", "difficulty",
)
#: The arrival-text columns (D2): kept in the original, never translated.
ARRIVAL_TEXT_COLUMNS = ("prep_time", "cook_time")


class RegionAdjustmentRecord(BaseModel):
    """What the region step wrote into a recipe (slice 3b), as its original keeps it: the two countries, the food
    table's version and one entry a line, in line order. Cayenne's ``write_recipe`` stores it as it comes, so this
    model is the guard against a malformed record. The entries are ``core.region.convert.Adjustment`` dumped:
    dicts here, because that module imports this one."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country: str = Field(pattern=r"^[A-Z]{2}$")
    source_country: str = Field(pattern=r"^[A-Z]{2}$")
    table_version: str
    lines: List[Dict[str, Any]]


class RecipeOriginal(BaseModel):
    """A recipe's ``recipe_originals`` row as an export carries it (foreign-language recipes D12), held to the
    table's own checks. Restored through ``write_recipe``'s ``p_archive``.

    Only these fields are kept, so only these are sent: the database takes the id and the owner from the new
    recipe, and never trusts an archive's ``delivery_free`` (a restored translation is never free). The text is
    the cook's original exactly as it was: never stripped or normalised.
    """

    language: str
    kind: Literal["found", "received", "as_of_migration"]
    # Source text (D2), in the order of Cayenne's recipe_text_columns().
    title: str
    ingredient_lines: List[str] = Field(default_factory=list)
    direction_steps: List[str] = Field(default_factory=list)
    notes: Optional[str] = None
    description: Optional[str] = None
    prep_note: Optional[str] = None
    cook_note: Optional[str] = None
    servings_note: Optional[str] = None
    nutritional_info: Optional[str] = None
    difficulty: Optional[str] = None
    # Arrival text (D2): kept, never translated.
    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    delivered_hash: str
    delivery: Literal["pending", "done", "stopped"]
    delivery_error: Optional[str] = Field(default=None, validate_default=True)  # checked even when absent
    # The region step's record (slice 3b): None when the step wrote nothing, or the archive predates it.
    region_adjustment: Optional[RegionAdjustmentRecord] = None

    @field_validator("region_adjustment", mode="wrap")
    @classmethod
    def _a_record_that_does_not_fit_is_dropped(cls, value: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        # The record only, and the rest of the original is kept. The field and the kind of each fault, never a value
        # or a key of the archive's: an unknown key is any text, newlines included, and could forge a log line.
        try:
            return handler(value)
        except ValidationError as exc:
            ours = RegionAdjustmentRecord.model_fields
            faults = "; ".join(
                ".".join(
                    ["region_adjustment"]
                    + [str(part) if isinstance(part, int) or part in ours else "<extra>" for part in e["loc"]]
                )
                + f": {e['type']}"
                for e in exc.errors()
            )
            logging.getLogger(__name__).warning("original's region_adjustment dropped, it does not fit (%s)", faults)
            return None

    @field_validator("delivery_error")
    @classmethod
    def _the_error_goes_with_the_state(cls, v: Optional[str], info: ValidationInfo) -> Optional[str]:
        # delivery is declared first, so it is here unless it failed on its own.
        delivery = info.data.get("delivery")
        if delivery is not None and v not in _DELIVERY_ERRORS[delivery]:
            raise ValueError("delivery_error does not go with delivery")
        return v


class CayenneRecipe(BaseModel):
    """Canonical recipe shape for Project Cayenne."""
    title: str
    # The master's language and region as an export carries them (foreign-language recipes D1, D12), and the
    # recipe's original. A restore reads them (core.pipeline); each is None in an archive that predates them, and
    # one of the wrong type is dropped rather than costing the recipe.
    language: Optional[str] = None
    source_region: Optional[str] = None
    source_region_from: Optional[str] = None
    original: Optional[RecipeOriginal] = None
    prep_time: Optional[str] = None
    cook_time: Optional[str] = None
    base_servings: Optional[int] = None
    # Where base_servings came from (scale-sheet redesign D44): the recipe stated it, counted
    # its items, the tin table, or the model's estimate; None when unknown. Written at insert,
    # never by the regen worker.
    servings_source: Optional[str] = None
    source_url: Optional[str] = None
    image_url: Optional[str] = None  # Supabase Storage public URL; None when no photo available
    # The recipe's one video, a link only, and its title (video links design). assemble() writes them
    # through core.video.settled_video, which holds them to the database's checks, a restore's too.
    video_url: Optional[str] = None
    video_title: Optional[str] = None
    # Read-only, for old archives (Cayenne F-1109): an archive made before the four citation columns carries
    # only this string in `_cayenne_meta`, and a restore reads it into the four facts (core.pipeline
    # `_citation_from`). Nothing writes it: assemble() leaves it None, and no writer sends it.
    source: Optional[str] = Field(
        default=None,
        description="An old archive's free-text source, read into the citation on restore. Never written.",
    )
    notes: Optional[str] = Field(default=None, description="The cook's own notes on the recipe.")
    rating: Optional[int] = Field(
        default=None,
        ge=1,
        le=5,
        description="1-5 stars. None means unrated - Paprika's 0 is mapped to None at the reader.",
    )
    nutritional_info: Optional[str] = Field(
        default=None, description="Free-text nutrition, as the source states it."
    )
    description: Optional[str] = Field(
        default=None, description="A short blurb, shown above the directions."
    )
    difficulty: Optional[str] = Field(default=None, description="Free text, e.g. 'Easy', 'Moderate'.")
    # Citation (design 2026-09-11): written at insert by assemble(), never by the regen worker.
    source_kind: Optional[str] = Field(default=None, description="book, web, periodical, person, unknown.")
    source_key: Optional[str] = Field(
        default=None, description="The identity the library filters and sorts on. Never shown."
    )
    source_title: Optional[str] = Field(default=None, description="What the Source pill and the kitchen line show.")
    source_author: Optional[str] = Field(default=None, description="The book's author or a byline.")
    # What REFINE detected (verbatim-ingestion D5), written at insert and by the regen worker.
    source_uom_system_detected: Optional[str] = None
    source_uom_system_evidence: Optional[str] = None
    pans: List[RecipePan] = Field(default_factory=list)
    bake_type: Optional[str] = None
    bake_step: Optional[int] = None
    # The checked yield (Cayenne yield kinds): kind, container, area, pieces, edited. Never the model's raw answer.
    yield_spec: Optional[dict] = None
    # _cayenne_meta version 2 (Paprika export): read back by a restore, never asked of the model.
    is_favourite: Optional[bool] = None
    category_paths: List[List[str]] = Field(default_factory=list)
    # Each path starts BELOW the account's Lists root (Cayenne Lists); restored under that root.
    list_paths: List[List[str]] = Field(default_factory=list)
    source_uom_system: Optional[str] = None
    # Which of dish and component the recipe is. None: not stated (unjudged); a list: exactly these.
    roles: Optional[List[str]] = None
    image_source: Optional[str] = None
    stale: bool = False

    @field_validator("servings_source", mode="before")
    @classmethod
    def _unknown_servings_source_is_none(cls, v):
        return v if isinstance(v, str) and v in _SERVINGS_SOURCES else None

    @field_validator("yield_spec", mode="before")
    @classmethod
    def _a_yield_spec_not_an_object_costs_the_field(cls, v: Any) -> Any:
        # An archive's yield_spec that is not an object loses the field, never the whole recipe on restore.
        if v is not None and not isinstance(v, dict):
            logging.getLogger(__name__).warning("yield_spec %r is not an object; dropped", v)
            return None
        return v

    @field_validator("roles", mode="before")
    @classmethod
    def _roles_are_known_words_once(cls, v: Any) -> Optional[List[str]]:
        # An archive's roles never cost the recipe: not a list is not stated, and a word not known is left out.
        if v is None:
            return None
        log = logging.getLogger(__name__)
        if not isinstance(v, list):
            log.warning("roles is a %s, not a list; dropped", type(v).__name__)
            return None
        unknown = sum(word not in ROLES for word in v)
        if unknown:
            log.warning("roles: %d unknown words dropped", unknown)
        return list(dict.fromkeys(word for word in v if word in ROLES))

    @field_validator("language", "source_region", "source_region_from", "video_url", "video_title", mode="before")
    @classmethod
    def _a_word_not_a_string_is_none(cls, v: Any, info: ValidationInfo) -> Any:
        if v is not None and not isinstance(v, str):
            logging.getLogger(__name__).warning("%s is a %s, not a string; dropped", info.field_name, type(v).__name__)
            return None
        return v

    @field_validator("original", mode="wrap")
    @classmethod
    def _an_original_that_does_not_fit_costs_the_original(
        cls, value: Any, handler: ValidatorFunctionWrapHandler
    ) -> Any:
        # The field and the kind of each fault, never a value: the original is the cook's recipe text.
        try:
            return handler(value)
        except ValidationError as exc:
            faults = "; ".join(
                f"{'.'.join(str(part) for part in ('original', *e['loc']))}: {e['type']}" for e in exc.errors()
            )
            logging.getLogger(__name__).warning("original dropped, it does not fit the table (%s)", faults)
            return None

    @field_validator("category_paths", "list_paths", mode="before")
    @classmethod
    def _null_paths_are_empty(cls, v):
        return [] if v is None else v

    @field_validator("stale", mode="before")
    @classmethod
    def _null_stale_is_false(cls, v):
        return False if v is None else v

    # Raw, user-owned body (spec 3.2). Empty lists on legacy objects; the writer
    # and regen worker derive them from the structured data when empty.
    ingredient_lines: List[str] = Field(default_factory=list)
    direction_steps: List[str] = Field(default_factory=list)
    # Structured durations and servings (spec 3.6). prep_time/cook_time text stay
    # for Paprika export and until the client reads these.
    prep_min_minutes: Optional[int] = None
    prep_max_minutes: Optional[int] = None
    prep_note: Optional[str] = None
    cook_min_minutes: Optional[int] = None
    cook_max_minutes: Optional[int] = None
    cook_note: Optional[str] = None
    servings_min: Optional[int] = None
    servings_max: Optional[int] = None
    servings_note: Optional[str] = None
    categories: List[str] = Field(
        default_factory=list,
        description=(
            "Flat list of category names for Paprika compatibility. "
            "Derived by flattening grid_categories values. Empty when no axes defined."
        ),
    )
    grid_categories: Dict[str, List[str]] = Field(
        default_factory=dict,
        description=(
            "Multipolar categorization result. Keys are axis names, "
            "values are lists of matching tags. Empty dict when no axes defined."
        ),
    )
    structured_ingredients: List[StructuredIngredient]
    tokenized_directions: List[TokenizedDirection]


class Photo(NamedTuple):
    """A recipe's hero photograph, as bytes, with the name its source gave it."""
    data: bytes
    content_type: str = "image/jpeg"
    #: The source's own filename ("scones.jpg"), or None when it gave none.
    filename: Optional[str] = None


class IngestResponse(CayenneRecipe):
    """Final envelope for the /ingest endpoint."""
    embedding: List[float]
    # The recipe's language as stated or detected (ISO 639-1), "und" when undetermined, the region of
    # its original text, and where that region came from (foreign-language recipes D1, core.language):
    # "stated" when the source stated it, "measures" when its measuring system implied it, None when the
    # cook set the region (a restore brings that back as it was) or when there is no region. The writer
    # passes the three to write_recipe as arguments; none is a key of the recipes row. ``original``, the
    # inherited field, is a restore's archived original, sent as write_recipe's p_archive.
    language: str
    source_region: Optional[str]
    source_region_from: Optional[Literal["stated", "measures"]]
    # True only for a Cayenne restore (slice 3b): the writer passes it as write_recipe's p_restore, so the database
    # records the recipe as restored and the region step leaves it as filed. Never part of an API response.
    is_restore: bool = Field(default=False, exclude=True)
    # The photo's bytes, for a writer that embeds them (a Paprika archive).
    # Private so they never reach an API response, a model_dump or a
    # _cayenne_meta: the durable reference is image_url.
    _photo: Optional[Photo] = PrivateAttr(default=None)

    @property
    def photo(self) -> Optional[Photo]:
        """The hero photo the pipeline recovered from the source, or None."""
        return self._photo

    def attach_photo(self, photo: Optional[Photo]) -> None:
        self._photo = photo

    # The ingredient lines whose amount the source gives only as a symbol (#354), for a run's summary. Private as
    # the photo is: what the cook keeps is the recipe's notes, which name the same lines.
    _amounts_to_check: Tuple[str, ...] = PrivateAttr(default=())

    @property
    def amounts_to_check(self) -> Tuple[str, ...]:
        """The ingredient lines whose amount the cook must check against the source."""
        return self._amounts_to_check

    def attach_amounts_to_check(self, lines: Tuple[str, ...]) -> None:
        self._amounts_to_check = lines

    @model_validator(mode="after")
    def _no_origin_without_a_region(self) -> "IngestResponse":
        # The database's recipes_source_region_from_has_region. A region with no origin is one the cook set.
        if self.source_region_from is not None and self.source_region is None:
            raise ValueError(f"source_region_from {self.source_region_from!r} needs a source_region")
        return self


class JobResponse(BaseModel):
    """
    Response returned by all /ingest* endpoints.

    ARCHITECTURAL INVARIANT:
      The API writes the recipe directly to Supabase and returns only this
      lightweight acknowledgment. The client app NEVER receives recipe JSON
      in an HTTP response. Recipes reach the client via PowerSync sync.

    recipe_id is present only for single-recipe endpoints (/ingest, /ingest/url).
    Multi-recipe endpoints (/ingest/pdf, /jobs/file) omit it because N recipes
    are written asynchronously — each gets its own UUID internally.
    """
    job_id: str                  # UUID — correlates with the ingestion_jobs row
    recipe_id: Optional[str] = None  # UUID — only set for single-recipe endpoints
