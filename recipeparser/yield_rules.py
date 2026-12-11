"""
recipeparser/yield_rules.py - the yield rules the model reads (Cayenne yield kinds 11.3). REFINE sends them in
its TINS AND BAKING rules and the yields-only prompt sends them alone (gemini.build_yields_prompt). They name
the kind in the model's words: area, which core.yields.check_yield stores as component (Cayenne Used as design
2026-12-10, U4).

Templates: gemini formats them with YIELD_FILL beside the tin rules. Pure: no I/O, no model.
"""

from __future__ import annotations

from typing import Sequence

from recipeparser.core.yields import MODEL_YIELD_KINDS, PASTRY_TYPES, SIDES, THICKNESSES, TOPS


def render_kinds(kinds: Sequence[str]) -> str:
    """The yield kinds as the rules' {kinds} reads them."""
    return ", ".join(kinds)


YIELD_FILL = dict(
    kinds=render_kinds(MODEL_YIELD_KINDS),
    pastry=", ".join(PASTRY_TYPES),
    sides=", ".join(SIDES),
    tops=", ".join(TOPS),
    thicknesses=", ".join(THICKNESSES),
)

YIELD_RULES = """\
   - "yield_spec": how the recipe's yield is measured. First decide the kind, one of {kinds}, by one
     test, in this order:
     1. area: the recipe covers or fills something else and scales by the area it covers (a pie or tart
        crust alone, a pizza dough with no toppings, a crumb base alone). Its yield is an area: the tin it names, or
        the count and diameter it states ("4 × 30 cm", "two 12-inch rounds" -> count 2, diameter_mm 305)
        as "area" when a dough names no tin: "noun" is "round" unless the recipe says otherwise. Never a weight.
        A crust or dough that names neither a tin nor a size is still area, with "area" null.
     2. pieces: an end recipe eaten by the piece (free-form loaves, rolls, baguettes, bagels, naan, pitta,
        tortillas, hand pies, pasties, topped free-form pizzas): "pieces" holds the count and the size the
        recipe states ("divide into two 450 g pieces", "8 balls of 90 g"); a size it does not state is null.
        "noun" is the thing itself in the singular ("loaf", "roll", "bagel", "pasty", "pizza", "galette"),
        never "serving", "piece" or "slice" when the recipe names the thing. "count" is how many of the
        thing the recipe makes: a galette or free-form tart is usually 1, however many it serves; a
        topped pizza's count is the pizzas, its size their diameter ("two 12-inch pizzas" -> count 2,
        diameter_mm 305). "weight_g" only when the recipe states each piece's weight ("divide into 8 ×
        90 g"); "diameter_mm" only when it states a width ("roll into 20 cm rounds"); never derive either
        from the ingredients.
        Galettes, free-form tarts, crostatas, individual pies, hand pies, pasties, turnovers and sausage
        rolls are pieces. A topped pizza baked on a stone, steel, tray or sheet, or free-form, is pieces.
     3. servings: everything else, cakes, tin loaves, filled pies, quiches included. Cookies, biscuits,
        muffins, cupcakes, scones, brownies, bars and traybakes are servings (they are counted, "Makes 24
        cookies"), never pieces. So is a pizza baked in a deep pan or skillet (Detroit, Sicilian, deep-dish).
     "container": present when the recipe makes a pastry or dough container or lid (an area recipe, or a
     filled pie, tart, quiche, pot pie, crumble or cobbler): which of base, sides and top the method
     makes ("line the plate" is a base with sides; "cover with the second round" is top full; "weave a
     lattice" is top lattice; "scatter the crumble over" is top crumble; a pot pie with only a lid is base
     false, sides none, top full; a crust or pastry recipe that makes a double crust, a lid, two rounds or
     "top and bottom crusts" is top full, even when it says so only in its yield words, "Enough for double
     crust for a standard pie plate"; a crust for an open pie or tart shell is top none), the pastry type by its making, one of {pastry} (cold fat rubbed into
     flour: shortcrust; with sugar and egg: sweet-shortcrust; layered or folded with butter: puff; fat
     melted in boiling water: hot-water; suet: suet; a yeast dough stretched flat: pizza-dough; crumbs and
     butter pressed: crumb; filo sheets: filo), "sides" one of {sides}, "top" one of {tops}, "thickness"
     one of {thicknesses}: standard unless the recipe states a thickness, then the nearest of thin,
     standard, thick; "component_lines" the 1-based positions in INGREDIENTS of the
     crust's or dough's lines and "topping_lines" of a crumble, streusel or pizza topping (a
     crumble, streusel or crisp topping's lines are topping_lines, never component_lines);
     a crumble, crisp or streusel scattered over fruit or a filling is a topping, never a crumb crust:
     top crumble, base false unless the method also lines the dish, and pastry crumb only for crumbs and
     butter pressed into the dish as a base; every other line
     is filling and is not listed. A recipe with no container: null.
     Examples: a double-crust apple pie -> servings, container base true, sides full, top full, shortcrust;
     a pâte sucrée tart shell -> area, sides short, top none, sweet-shortcrust; a boule ->
     pieces 1 × 900 g; a pizza dough for four -> area, area 4 × 300 mm, pizza-dough; a pot pie with a
     puff lid -> servings, container base false, sides none, top full, puff;
     an apple crumble -> servings, container base false, sides none, top crumble, its crumble's lines
     topping_lines; a graham cracker crust in a 9-inch pie plate -> area, base true, sides full,
     top none, crumb; a stew -> servings, no container."""  # noqa: E501 -- prompt text: wrapping it changes what the model reads
# REFINE writes its own ingredient list, so it is told which list the positions count in.
YIELD_REFINE_NOTE = """\
   - In "yield_spec", INGREDIENTS is the structured_ingredients list you output: count every entry in it,
     headings included, from 1."""
