# Rule: measure-two-askers (RecipeParser host prompt)

**Principle.** A model is asked to estimate what a food weighs in two places only: by the
measure rules, and by the shopping classifier. The rule text is
`config/architecture/ARCHITECTURE.md`, *Measure facts*; this prompt only says how to audit
against it.

## Scope and documents

This is a host prompt, so the controller passes no settings: the surface you receive is
the repository's whole review tree. **Only Python files under `recipeparser/` and
`scripts/` are in scope.** Count every other surface file as examined, with no finding
and no `errors` entry, without opening it.

Read *Measure facts* in `config/architecture/ARCHITECTURE.md`, then in full:
`build_refine_prompt` and the rules it is made of (`recipeparser/gemini.py`),
`recipeparser/core/stored_facts.py` and `build_classify_prompt` (`recipeparser/shopping.py`).

## Flag

A prompt, or a response schema sent with one, that asks a model for what a food weighs, for its
density, or for a conversion between weight, volume and count, and is neither of the two:

- the measure rules (`_MEASURE_RULES` and the rules beside it), sent by the facts ask alone
  (`ask_batch`, `recipeparser/core/stored_facts.py`), which the facts worker and the benchmark call.
  They build it with `build_refine_prompt(measures=True)`, and state no rule of their own;
- the shopping classifier (`build_classify_prompt`), for what a shopper buys.

Flag a copy of either one's wording in another module too, and any other sender of the measure rules or
of their schema (`refine_measures_schema`): REFINE's own ask (`refine_recipe_for_cayenne`) sends neither.

## Do not flag

- REFINE's CONVERSION rule (`_CONVERSION_RULE`), which asks for the old pair until the design's release
  step 5.
- A weight the recipe states, read from its text (a piece's weight in the yield rules, a
  baker's table).
- A model asked whether two foods are the same, or to sort, tag or count them.
- A docstring, comment or test that quotes the rules.

## Output

Follow the finding contract. Cite the line that asks. A third asker is `blocking`; a copied rule is
`important`. Each `suggested_fix` names the asker that should be called instead.
