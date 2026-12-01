# Rule: measure-unit-sizes (RecipeParser host prompt)

**Principle.** RecipeParser holds no unit's size for converting an amount. Cayenne's
`cy:cayenne-web/src/lib/domain/units.ts` is the one table of unit sizes. The rule text is
`config/architecture/ARCHITECTURE.md`, *Measure facts*; this prompt only says how to
audit against it.

## Scope and documents

This is a host prompt, so the controller passes no settings: the surface you receive is
the repository's whole review tree. **Only Python files under `recipeparser/` and
`scripts/` are in scope.** Count every other surface file as examined, with no finding
and no `errors` entry, without opening it.

Read *Measure facts* in `config/architecture/ARCHITECTURE.md` and
`recipeparser/core/unit_kinds.py` (the words of each kind, with no sizes) before auditing.

## Flag

- A table or constant that gives a weight or volume unit's size in another unit: grams in
  an ounce, millilitres in a cup, cups in a pint.
- Code that turns an amount from one such unit into another by a figure, or from weight to
  volume by a food's density.
- A package that does either, imported for it.

## Do not flag

The named exceptions, where they are:

- the sizes the prompts state (`recipeparser/gemini.py`);
- `_ML_SIZES` and `_FL_OZ_SIZES` in `recipeparser/core/stages/refine.py`, which are
  evidence of a recipe's measuring system and convert nothing.

Nor what is not a unit's size: a tin's dimensions or capacity
(`recipeparser/core/tin_servings.py`, with `_RING_ML`, the millilitres of a ring tin to a serving), a range a figure must lie in (`recipeparser/config.py`),
an oven temperature, a time, an image's pixels, or a docstring or comment.

## Output

Follow the finding contract. Cite the exact line. A conversion an amount goes through is
`blocking`; a size nothing converts with yet is `important`; a new use of an exception, for
anything but what it is listed for, is `important`. Each `suggested_fix` says which module of
Cayenne does that conversion, or that the figure should be dropped.
