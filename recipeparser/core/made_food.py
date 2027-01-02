"""
core.made_food: the third answer REFINE may give for what an ingredient line is.

"The preceding risotto" above butter was read as the name of a part of the recipe, and no wording of the two
answers, ingredient or heading, kept such lines out of the headings (Cayenne bug report 126099c1). So the
model is offered "made_food" as well, for a food the cook made beforehand, and it is stored as the ingredient
it is: nothing past this module knows the third word.
"""
from __future__ import annotations

from typing import Any, Dict

MADE_FOOD = "made_food"

_SAYS = (
    ' "made_food" for a food the cook has made beforehand by another recipe, above what is added to it and not '
    'what it is made of ("The preceding risotto"; "Braised leeks" above butter and chives).'
)


def ask_made_food(schema: Dict[str, Any]) -> Dict[str, Any]:
    """*schema*, REFINE's, with "made_food" among the kinds an ingredient line may have. Changed in place."""
    kind = schema["$defs"]["StructuredIngredient"]["properties"]["kind"]
    kind["enum"] = ["ingredient", MADE_FOOD, "heading"]
    kind["description"] = kind["description"].removesuffix(".") + _SAYS
    return schema


def made_food_as_ingredient(reply: Any) -> Any:
    """REFINE's reply as read from its JSON, each "made_food" line an ingredient. Changed in place.

    A reply of another shape comes back as it is: the model it is validated against says what is wrong.
    """
    lines = reply.get("structured_ingredients") if isinstance(reply, dict) else None
    for line in lines if isinstance(lines, list) else []:
        if isinstance(line, dict) and line.get("kind") == MADE_FOOD:
            line["kind"] = "ingredient"
    return reply
