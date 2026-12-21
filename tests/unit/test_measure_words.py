"""recipeparser/core/measure_words.py — the words reader: a leaf that names no measure field (measure facts step 5)."""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

from recipeparser.core import measure_words
from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

_ROOT = Path(__file__).resolve().parents[2]
_ALLOWED = {
    "recipeparser.config",
    "recipeparser.core.convention",
    "recipeparser.core.count_tokens",
    "recipeparser.core.numbers",
    "recipeparser.core.unit_kinds",
}
_FIELDS = {"also_amount", "also_unit", "also_each", "g_per_ml", "g_each", "measure_food", "measure_form"}
_LISTS = {"MEASURE_FIELDS", "MeasureAnswer"}


def _tree() -> ast.Module:
    return ast.parse(Path(measure_words.__file__).read_text("utf-8"))


def test_it_is_a_leaf() -> None:
    tree = _tree()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative import"
            module = node.module or ""
            if module == "recipeparser":
                modules |= {f"recipeparser.{a.name}" for a in node.names}
            else:
                modules.add(module)
        elif isinstance(node, ast.Import):
            modules |= {a.name for a in node.names}
    stdlib = set(sys.stdlib_module_names) | {"__future__"}
    others = {m for m in modules if m.split(".")[0] not in stdlib}
    assert others <= _ALLOWED, others - _ALLOWED


def test_it_names_no_measure_field() -> None:
    named: list[str] = []
    for node in ast.walk(_tree()):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in _FIELDS | _LISTS:
            named.append(node.value)
        elif isinstance(node, ast.Attribute) and node.attr in _FIELDS | _LISTS:
            named.append(node.attr)
        elif isinstance(node, ast.keyword) and node.arg in _FIELDS:
            named.append(node.arg)
        elif isinstance(node, ast.arg) and node.arg in _FIELDS:
            named.append(node.arg)
        elif isinstance(node, ast.Name) and node.id in _LISTS:
            named.append(node.id)
        elif isinstance(node, ast.alias) and (node.asname or node.name).split(".")[-1] in _LISTS:
            named.append(node.name)
    assert not named


# ---------------------------------------------------------------------------
# The English _ALSO_BRACKET (``_sizes``), rebuilt from _SIZE_BRACKET, matches what it matched when it was written out
# ---------------------------------------------------------------------------

#: _ALSO_BRACKET as it was written out before step 5 (measure_facts.py at 062ca25), _SIZE_NUM in place.
_SIZE_NUM = r"\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?"
_OLD_ALSO_BRACKET = (
    rf"\(\s*(?:about\s+)?(?:(?P<low>{_SIZE_NUM})\s*-?\s*(?:to|-)\s*)?(?P<num>{_SIZE_NUM})\s*-?\s*"
    rf"(?P<unit>[a-z][a-z. ]*?)(?:\s*/\s*(?:{_SIZE_NUM})\s*-?\s*[a-z][a-z. ]*?)?"
    r"(?:\s+(?P<said>each|total|in\s+total|in\s+all|altogether))?\s*\)"
)
_OLD_SIZE_BRACKET = (
    rf"\(\s*(?:about\s+)?(?:(?:{_SIZE_NUM})\s*-?\s*(?:to|-)\s*)?({_SIZE_NUM})\s*-?\s*"
    r"([a-z][a-z. ]*?)(?:\s+each)?\s*\)"
)
_LEADING_PATTERN = measure_words._LEADING.pattern


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def _bracket_lines() -> list[str]:
    """Every string of the shared cases, and every string literal holding a bracket in the measure tests."""
    lines = set(_strings(json.loads((_ROOT / "tests" / "fixtures" / "measure_facts_cases.json").read_text("utf-8"))))
    # old_pair_before.json and test_old_pair.py were read here until they went with the pair (step 5).
    for name in (
        "test_measure_lines.py", "test_measure_facts.py", "test_measure_key.py", "test_measure_words.py",
        "test_count_tokens.py", "test_fat_tokens.py", "stages/test_refine_verbatim.py",
        "stages/test_refine_measures.py", "readers/test_measure_archives.py",
    ):
        tree = ast.parse((_ROOT / "tests" / "unit" / name).read_text("utf-8"))
        lines |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    made_up = [
        "2 (14-ounce/400 g) cans tomatoes",
        "1 (4- to 5-pound) brisket",
        "1 (about 8 lb) roast",
        "2 (400g each) tins",
        "3 (200 g in total) fillets",
        "1 cup (240 ml in all) stock",
        "1 (1-1/2 pound) squash",
        "1 (2 1/2 lb / 1.1 kg altogether) chicken",
        "(14 oz /  400 g each)",
        "( 5 - to 6 - Pound total )",
    ]
    return sorted(lines | set(made_up))


def _spans(pattern: "re.Pattern[str]", line: str) -> list[tuple[tuple[int, int], tuple[object, ...]]]:
    return [(m.span(), m.groups()) for m in pattern.finditer(line)]


def test_the_rebuilt_also_bracket_matches_as_the_written_one() -> None:
    old = re.compile(_OLD_ALSO_BRACKET, re.IGNORECASE)
    new = measure_words._sizes(_BASE).also_bracket_re
    old_count = re.compile(rf"{_LEADING_PATTERN}{_OLD_ALSO_BRACKET}", re.IGNORECASE)
    lines = _bracket_lines()
    with_bracket = [line for line in lines if "(" in line]
    assert len(with_bracket) > 300
    assert new.groupindex == old.groupindex and new.groups == old.groups
    for line in lines:
        assert _spans(new, line) == _spans(old, line), line
        assert [m.groupdict() for m in new.finditer(line)] == [m.groupdict() for m in old.finditer(line)], line
        for start in [i for i, c in enumerate(line) if c == "("]:
            a, b = new.match(line, start), old.match(line, start)
            assert (a and (a.span(), a.groups())) == (b and (b.span(), b.groups())), line
        a, b = measure_words._sizes(_BASE).count_then_bracket.match(line), old_count.match(line)
        assert (a and (a.span(), a.groupdict())) == (b and (b.span(), b.groupdict())), line
        assert measure_words._sizes(_BASE).also_bracket_re.sub("()", line) == old.sub("()", line), line


def test_the_size_bracket_is_as_it_was() -> None:
    assert measure_words._SIZE_BRACKET == _OLD_SIZE_BRACKET


def test_the_rebuilt_also_bracket_is_the_written_one_letter_for_letter() -> None:
    assert measure_words._sizes(_BASE).also_bracket == _OLD_ALSO_BRACKET


@pytest.mark.parametrize("line", ["1 (14-ounce/400 g) can", "2 (5-pound) chickens", "1 cup (240 ml in all) stock"])
def test_the_rebuilt_also_bracket_reads_its_examples(line: str) -> None:
    assert measure_words._sizes(_BASE).also_bracket_re.search(line) is not None


# ---------------------------------------------------------------------------
# The widened reader (step 5, goal 1: "How the words reader reads"). Every line is made up.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "unit", "amount", "want"),
    [
        # A measure, a slash, a second measure of the other kind or system.
        ("1 cup / 240 g butter", "cup", 1, (240, "g", None)),
        ("250g/2 cups flour", "g", 250, (2, "cups", None)),
        # A bracket after the leading measure, later in the line: the other kind or system only.
        ("½ lb mushrooms (about 2 cups)", "lb", 0.5, (2, "cups", None)),
        ("1 cup flour (240 g)", "cup", 1, (240, "g", None)),
        # A count with a measure in brackets after other words. Open: the shared case "4 quince (about 1 kg)" is
        # stored "unknown", which only an answer gives, so the words leave a count above one open.
        ("3 eggs (about 5 ½ oz; 155 g)", None, 3, (5.5, "oz", None)),
        # "about N u" after a comma. A count of one that covers the figure makes it each item's (today's rule).
        ("1 large potato, about 250 g, peeled", None, 1, (250, "g", "each")),
        ("4 salmon steaks, each about ½ pound", None, 4, (0.5, "pound", "each")),
        ("3 beets, about 600 g", None, 3, (600, "g", "total")),
        ("1 lb shrimp, about 2 cups peeled", "lb", 1, None),  # a state the line's own words do not have
        ("8 oz cheddar (about 2 cups grated)", "oz", 8, (2, "cups", None)),  # a cut is no state
        # "or", straight after the line's own measure.
        ("1 lb or about 2 cups chicken livers", "lb", 1, (2, "cups", None)),
        ("60 g or ¼ cup sugar", "g", 60, (0.25, "cup", None)),
        # The first figure of the other kind or system that the line writes.
        ("1 cup (6 oz / 170 g) butter", "cup", 1, (6, "oz", None)),
        ("100 g (3½ oz/⅓ cup) walnuts", "g", 100, (3.5, "oz", None)),
        ("½ pint (1 cup / 240 ml) cream", "pint", 0.5, (240, "ml", None)),
        ("½ cup (1 stick / 113 g) butter", "cup", 0.5, (113, "g", None)),
        # Fullness words are not the unit.
        ("1 ounce (about ⅓ packed cup) pecorino", "ounce", 1, (pytest.approx(1 / 3), "cup", None)),
        # A size straight after the count is each item's.
        ("One 14-ounce can chickpeas", "can", 1, (14, "ounce", "each")),
        ("2 8-oz steaks", None, 2, (8, "oz", "each")),
        # Run on, past the food's words alone, to the end of them.
        ("1 cup tapioca pearls 160 grams", "cup", 1, (160, "grams", None)),
        ("50 g rye flour about 1/3 cup", "g", 50, (pytest.approx(1 / 3), "cup", None)),
        ("2 medium tomatoes 285 grams, chopped", None, 2, (285, "grams", "total")),
        # A sum or a measure in two units is no one figure; the next is read.
        ("¾ cup plus 1 tbsp / 100 g sugar", "cup", 0.75, (100, "g", None)),
        ("4 oz flour (about 1 cup minus 1 tbsp; 110 g)", "oz", 4, (110, "g", None)),
        ("1 fish (about 1 lb 10 oz/750 g)", None, 1, (750, "g", "each")),
        ("3 ripe plums (about 1 and 1/2 cups chopped)", None, 3, (1.5, "cups", None)),
        # A bracket straight after the count is each item's, however it nests.
        ("2 (14-oz [400-g]) cans tomatoes", "cans", 2, (14, "oz", "each")),
        # A fullness word leaves the unit a count, as everywhere else ("packed cup" is no unit_kinds word).
        ("1 packed cup brown sugar (200 g)", "packed cup", 1, (200, "g", "each")),
        ("1/2 packed cup/100 g brown sugar", "packed cup", 0.5, (100, "g", "total")),
        # Another ingredient's figure after the bracket read leaves it read.
        ("2 cans (400 g each), drained, 1 tbsp oil (optional)", "cans", 2, (400, "g", "each")),
        ("1 onion (150 g), diced, 1 tsp salt (see note)", None, 1, (150, "g", "each")),
        ("9 oz / 250 g puff pastry, or ½ recipe", "oz", 9, (250, "g", None)),  # a recipe as the alternative
        ("Grated zest of 1 lime (about 2 teaspoons)", None, 1, (2, "teaspoons", "each")),  # the part is the food
        # A pounds-and-ounces lead is the line's own measure, stored as its first figure or the whole in pounds.
        ("1 lb 3 oz (540 g) beef", "lb", 1.1875, (540, "g", None)),
        ("1 lb 3 oz (540 g) beef", "lb", 1, (540, "g", None)),
        ("1 lb 5 oz / 600 g lamb", "lb", 1.3125, (600, "g", None)),
        # A count of pieces to the weight does not make a bracket unreadable, nor the prawns' preparation beside it.
        ("10 oz prawns (285 g, 21/25 count)", "oz", 10, (285, "g", None)),
        ("12 oz prawns (340 g, 31/40 size, peeled and deveined)", "oz", 12, (340, "g", None)),
        # A count line's total in a bracket; a state that names the figure's own weight is no change.
        ("3 leeks (about 450 g / 1 lb total)", None, 3, (450, "g", "total")),
        ("2 leeks (about 400 g, total trimmed weight)", None, 2, (400, "g", "total")),
        ("1 lb 5 oz (600 g) knuckle or 2 lb (900 g) trotter", "lb", 1.3125, (600, "g", None)),
        ("4 oz feta or queso fresco (about 1 cup)", "oz", 4, (1, "cup", None)),  # the food's names, no substitute
        ("1 cup 2 tbsp milk (270 ml)", "cup", 1, (270, "ml", None)),  # a two-unit spoon and cup lead reads too
        # "total" names another figure in the read one's unit; the same total in another unit settles it.
        ("3 leeks (450 g; 900 g total)", None, 3, (450, "g", None)),
        ("3 leeks (450 g; total 900 g)", None, 3, (450, "g", None)),
        ("2 pork chops (about 1 ¼ pounds; 560 g total)", None, 2, (1.25, "pounds", "total")),
        # Read by today's bracket reader, which leaves it open; "approx." takes the widened reader, which settles it.
        ("3 leeks (about 450 g / 1 lb total trimmed weight)", None, 3, (450, "g", None)),
        ("3 leeks (approx. 450 g / 1 lb total trimmed weight)", None, 3, (450, "g", "total")),
        # The start-of-line fraction names a recipe or a batch only.
        ("½ batter (100 g)", None, 0.5, (100, "g", None)),
        ("1/2 amount sugar (100 g)", None, 0.5, (100, "g", None)),
        # A slash on a count line is a total, unless the count of one covers it.
        ("3 eggs / 150 g", None, 3, (150, "g", "total")),
        ("1 lemon / 50 g", None, 1, (50, "g", "each")),
    ],
)
def test_the_words_give_the_second_measure(line: str, unit: str | None, amount: float, want: object) -> None:
    assert measure_words.read_second_measure(line, unit, amount, _BASE) == want


@pytest.mark.parametrize(
    ("line", "unit", "amount"),
    [
        ("12 cm (5 in) cinnamon stick", "cm", 12),  # a length
        ("½ cup (1 stick) butter", "cup", 0.5),  # a piece
        ("2 pints / 1 quart stock", "pints", 2),  # the same kind and system
        ("½ pint (1 cup) cream", "pint", 0.5),
        ("20 g fresh yeast, or 1 tsp instant yeast", "g", 20),  # a substitute
        ("2 cups milk or 1 cup cream", "cups", 2),
        # Refusals: a figure after a comma that starts another ingredient.
        ("1 egg, ⅛ tsp salt", None, 1),
        ("1 egg, ⅛ tsp salt, and ½ tsp olive oil (3 ml)", None, 1),
        # A bracket that names a sub-recipe, a page or another food.
        ("1 cup pastry cream (½ the recipe on page 12)", "cup", 1),
        ("1 cup filling (see crust, 250 g)", "cup", 1),
        ("275 g self-raising flour (1 cup flour, 1 tsp baking powder)", "g", 275),
        # A fraction of a recipe.
        ("½ the recipe sweet pastry (½ lb flour)", None, 0.5),
        ("a third of the batter (about 2 cups)", None, 1),
        # A bracket figure with a state word that differs from the line's.
        ("2 cups cooked spinach (2 lbs fresh)", "cups", 2),
        ("1 cup rice (200 g uncooked)", "cup", 1),
        # A range is not a figure; nor a sum, a compound, an extra, or each item's on a weight line.
        ("2 or 3 cups milk", "cups", 2),
        ("1 lb (450-500 g) beef", "lb", 1),
        ("200 g / ¾ cup plus 2 tbsp sugar", "g", 200),
        ("2 lb chicken breasts (6 oz each)", "lb", 2),
        # A container's size on a weight or volume line, and two sizes on a count line.
        ("2 cups (one 15-ounce can) beans", "cups", 2),
        ("1 ham (about 7 lb) or 2 small (3 lb) hams", None, 1),
        ("1 (14-ounce) jar and 1 (8-ounce) jar olives", "jar", 2),
        # A part of the food on a count line.
        ("2 lemons (juice of, about 6 tbsp)", None, 2),
        # A dash is not read, nor a run on past more than the food's words.
        ("1 can - 400 g tomatoes", "can", 1),
        ("1 cup oats or rice 160 grams", "cup", 1),
        ("1 cup oats, rinsed 160 grams", "cup", 1),
        # A bracket of another food, of a substitute, or listing two foods; a figure after a stray full stop.
        ("500 g stewed beef, plus some (generous 1/2 cup) of its stock", "g", 500),
        ("2 cups gravy or from 2 (10-ounce) jars", "cups", 2),
        ("3 tomatoes, chopped or 1 (14-ounce can) tomatoes", None, 3),
        ("1 can peaches (1 cup fruit and about ½ cup syrup)", "can", 1),
        ("¼ tsp ground mace (. 5 g)", "tsp", 0.25),
        # On a count line, "or" has no measure of the line's own to stand beside.
        ("A 3-inch piece or ½ tsp ground ginger", "inch piece", 3),
        ("plain flour 3 heaped tbsp", "heaped tbsp", 3),  # the line's own figure, written after its food
        # The owner's refusals (2026-12-03): a change of state, an explanation, a fraction of a recipe, a substitute,
        # a spoon's size, a packet, a part of the food, and a bracket in the lead.
        ("2 lb peas (3 cups, shelled)", "lb", 2),
        ("0.5 oz dried mushrooms (½ cup after soaking)", "oz", 0.5),
        ("4 bananas, about 400 g once peeled", None, 4),
        ("1 cup leeks (sliced; 1 cup = about 1 leek/90 g)", "cup", 1),
        ("¼ recipe pesto (¼ cup; 60 ml)", "recipe", 0.25),
        ("60 ml oil/4 tbsp butter", "ml", 60),
        ("1 x 15 ml tablespoon olive oil", "tablespoon", 1),
        ("2 ¼ tsp yeast (one 7-gram packet)", "tsp", 2.25),
        ("1 lemon, ½ juiced (about 30 ml)", None, 1),
        ("4 (packed) cups/3 oz arugula", "cups", 4),
        ("1 lb 3 oz (540 g) beef", "lb", 2),  # an amount that is neither its first figure nor between it and the next
        # The census rulings' loosenings stay narrow (review of 75d943f): beside a count of pieces only "peeled" is let
        # off; "after", "once" and a state the line contradicts still refuse.
        ("1 lb shrimp (16/20 count, 300 g after peeling)", "lb", 1),
        ("1 lb shrimp (16/20 count; 2 cups once cooked)", "lb", 1),
        ("10 oz raw prawns (285 g, 21/25 count, cooked)", "oz", 10),
        ("2 lb peas (3 cups, shelled, 21-25 size)", "lb", 2),
        # Only "trimmed weight" names the figure's own weight.
        ("1 lb raw chicken (450 g cooked weight)", "lb", 1),
        ("2 cups cooked rice (400 g dry weight)", "cups", 2),
        # A bracket after "or" and another food is the substitute's.
        ("1 lb 5 oz knuckle or 2 trotters (900 g)", "lb", 1.3125),
        ("1 lb 5 oz pork or 1 lb 2 oz (500 g) tofu", "lb", 1.3125),
        ("1 lb knuckle or 2 trotters (900 g)", "lb", 1),
        # A temperature is not a volume.
        ("2 cups water (at 180 C)", "cups", 2),
    ],
)
def test_the_words_give_none(line: str, unit: str | None, amount: float) -> None:
    assert measure_words.read_second_measure(line, unit, amount, _BASE) is None


def test_or_with_fewer_of_the_foods_words_is_a_substitute() -> None:
    """
    "20 g fresh yeast, or 1 tsp yeast" gives nothing. After "or" the words must name the food as the line did before
    it, or nothing: "yeast" drops "fresh", and a teaspoon of yeast beside 20 g of fresh yeast is the dried kind, a
    substitute (the owner's "tighten"). The same food named again, or no food, is the line's second measure.
    """
    assert measure_words.read_second_measure("20 g fresh yeast, or 1 tsp yeast", "g", 20, _BASE) is None
    fresh = "20 g fresh yeast, or 1 tsp fresh yeast"
    assert measure_words.read_second_measure(fresh, "g", 20, _BASE) == (1, "tsp", None)
    assert measure_words.read_second_measure("20 g fresh yeast, or 1 tsp", "g", 20, _BASE) == (1, "tsp", None)


def test_a_range_of_measures_keeps_todays_reading() -> None:
    assert measure_words.read_second_measure("2 to 3 lb (900 g to 1.4 kg) beef", "lb", 2, _BASE) is None
    assert measure_words.read_second_measure("2 to 3 lb (900 g to 1.4 kg) beef", "lb", 3, _BASE) is None


def test_a_name_after_or_reads_as_the_same_food_a_known_limit() -> None:
    """
    A known limit, kept by the owner's ruling until REFINE can mark an alternative ingredient. A bracket after "or" and
    a figure is the substitute's and is refused, but "or" and a food's name with no figure reads as another name for
    the same food: "1 lb knuckle or trotters (900 g)" gives 900 g, though the 900 g may be the trotters' alone.
    """
    assert measure_words.read_second_measure("1 lb knuckle or trotters (900 g)", "lb", 1, _BASE) == (900, "g", None)


def test_every_metric_unit_word_is_read_as_metric() -> None:
    """A new metric word in unit_kinds must reach the metric reader, so the two cannot drift."""
    from recipeparser.core import unit_kinds

    metric = {
        "g", "gm", "gms", "gram", "grams", "kg", "kgs", "kilo", "kilos", "kilogram", "kilograms",
        "ml", "mls", "millilitre", "millilitres", "milliliter", "milliliters", "l", "litre", "litres",
        "liter", "liters", "cl", "dl", "centiliter", "centiliters", "centilitre", "centilitres",
        "deciliter", "deciliters", "decilitre", "decilitres",
    }
    assert metric <= unit_kinds.VOLUME_WORDS | unit_kinds.WEIGHT_WORDS
    for word in sorted(metric):
        assert measure_words._METRIC.fullmatch(word), word


# ---------------------------------------------------------------------------
# The lead and the extra amount read under a convention (foreign-language recipes D3). Through
# read_second_measure: the lead is private (``_leading_figure``), and the rule that keeps a second
# measure only beside the line's own amount is what shows it.
# ---------------------------------------------------------------------------




def test_a_second_measure_needs_a_known_language() -> None:
    with pytest.raises(ValueError):
        measure_words.read_second_measure("1 cup (240 g) flour", "cup", 1, Convention(None, None))


def test_a_german_bracket_size_is_read_under_german() -> None:
    de = Convention("de", None)
    assert measure_words.read_second_measure("2 cups (1.500 g) flour", "cups", 2, de) == (1500, "g", None)
    assert measure_words.read_second_measure("2 Hähnchen (1,5 kg)", None, 2, de) == (1.5, "kg", None)


def test_a_german_times_and_each_size_are_read_under_german() -> None:
    de = Convention("de", None)
    assert measure_words.read_second_measure("2 x 1,5 kg Dosen", None, 2, de) == (1.5, "kg", "each")
    assert measure_words.read_second_measure("3 Hähnchenbrüste, 1.500 g each", None, 3, de) == (1500, "g", "each")


def test_english_sizes_read_as_before() -> None:
    # English keeps today's point-only size figure: a comma group there is read past the bracket, as before.
    assert measure_words.read_second_measure("2 cups (1,500 g) flour", "cups", 2, _BASE) == (1500, "g", None)
    assert measure_words.read_second_measure("2 x 400 g tins", "tins", 2, _BASE) == (400, "g", "each")
    assert measure_words.read_second_measure("2 x 1,400 g tins", "tins", 2, _BASE) is None
    assert measure_words.read_second_measure("3 breasts, 1,500 g each", None, 3, _BASE) is None
    assert measure_words.read_second_measure("2 cups (1.5 kg) flour", "cups", 2, _BASE) == (1.5, "kg", None)
    assert measure_words._sizes(_BASE).times.pattern == measure_words._sizes(Convention("en", "GB")).times.pattern


def test_english_lead_1500() -> None:
    assert measure_words.read_second_measure("1,500 g flour (3 l)", "g", 1500, Convention("en", None)) == (
        3, "l", None,
    )


def test_german_lead_1500() -> None:
    assert measure_words.read_second_measure("1.500 g Mehl (3 l)", "g", 1500, Convention("de", None)) == (
        3, "l", None,
    )


def test_a_lead_that_is_not_the_amount_keeps_nothing() -> None:
    assert measure_words.read_second_measure("1,500 g flour (3 l)", "g", 1.5, _BASE) is None


def test_a_later_english_thousand_is_still_a_thousand() -> None:
    assert measure_words.read_second_measure("3 cups / 1,500 g flour", "cup", 3, _BASE) == (1500, "g", None)


def test_the_extra_reads_under_the_convention() -> None:
    # "1 can, plus 1,5" of 2.5: the leading 1 covers what stands before the extra.
    assert measure_words._one_covers("1 can (400 g), plus 1,5", 1, 2.5, Convention("de", None)) > 0


@pytest.mark.parametrize("space", [" ", "\u00a0", "\u202f"])
def test_a_french_space_group_is_one_figure(space: str) -> None:
    fr = Convention("fr", None)
    figure = f"1{space}500"
    assert measure_words.read_second_measure(f"2 cups ({figure} g) farine", "cups", 2, fr) == (1500, "g", None)
    assert measure_words.read_second_measure(f"2 x {figure} g boîtes", None, 2, fr) == (1500, "g", "each")


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_a_swiss_apostrophe_group_is_one_figure(apostrophe: str) -> None:
    ch = Convention("de", "CH")
    figure = f"1{apostrophe}500"
    assert measure_words.read_second_measure(f"2 cups ({figure} g) flour", "cups", 2, ch) == (1500, "g", None)
    assert measure_words.read_second_measure(f"3 Hühner, {figure} g each", None, 3, ch) == (1500, "g", "each")


@pytest.mark.parametrize("conv", [Convention("en", None), Convention("fr", None)])
def test_a_mixed_number_still_reads(conv: Convention) -> None:
    assert measure_words.read_second_measure("1 1/2 cups (350 g) flour", "cups", 1.5, conv) == (350, "g", None)


@pytest.mark.parametrize("space", [" ", "\u00a0", "\u202f"])
def test_a_later_french_space_group_is_one_figure(space: str) -> None:
    fr = Convention("fr", None)
    line = f"2 cups flour (1{space}500 g)"
    assert measure_words.read_second_measure(line, "cups", 2, fr) == (1500, "g", None)


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_a_later_swiss_apostrophe_group_is_one_figure(apostrophe: str) -> None:
    ch = Convention("de", "CH")
    line = f"2 cups flour (1{apostrophe}500 g)"
    assert measure_words.read_second_measure(line, "cups", 2, ch) == (1500, "g", None)


def test_a_later_german_point_group_stays_one_figure() -> None:
    de = Convention("de", None)
    assert measure_words.read_second_measure("2 cups flour (1.500 g)", "cups", 2, de) == (1500, "g", None)


def test_the_later_figure_patterns_are_unchanged_in_english() -> None:
    """English reads later figures with today's patterns, character for character."""
    glyph = "¼-¾⅐-⅞"
    pointed = r"\d+(?:[.,]\d+)*"
    figure_num = rf"\d+\s+(?:and|&)\s+\d+/\d+|\d+\s*[{glyph}]|\d+\s+\d+/\d+|\d+/\d+|{pointed}|[{glyph}]"
    starts = r"(?<![\d.,⁄])(?<!\d/)(?<![\s(\[]\.\s)"
    for conv in (_BASE, Convention("en", "GB"), Convention("en", "US")):
        later = measure_words._later(conv)
        assert later.any_figure.pattern == rf"{starts}(?:{figure_num})"
        assert later.written.pattern.startswith(rf"{starts}(?P<num>{figure_num})\s*(?P<joined>-)?")
        assert later.another_ingredient.pattern == rf",\s*(?:and\s+)?{later.written.pattern}(?![^,;]*\beach\b)"
