"""The title rule: a numbered round-up is told from its title alone, with no fetch (pure).

Some round-ups declare themselves a schema.org Recipe ("The Best 30 Leftover Rice Recipes", its
thirty dishes listed as ingredients), so neither the page check nor Brave's recipe marker refuses them.
"""

from __future__ import annotations

import re

#: "Hummus 3 Ways" and "Roast Chicken, 2 Ways" are recipes; a list of five or more is not.
MIN_ITEMS = 5

_NOUNS = "recipes|ways|ideas|dishes|sides|things|meals|dinners|desserts"
# A number, up to seven words, then what is being listed. Each word between must start with a letter,
# which stops a match at " - ", " – " or " | ": "20 Minute Garlic Shrimp - Easy Weeknight Recipes" is a
# recipe on a site named for recipes.
_NUMBERED = re.compile(
    rf"(?<![\w./-])(\d{{1,3}})\+?\s+(?:[A-Za-z&][^\s|:]*\s+){{0,7}}?(?:{_NOUNS})\b", re.IGNORECASE
)


def is_roundup_title(title: str) -> bool:
    """Whether ``title`` (plain text) announces a list of ``MIN_ITEMS`` or more recipes."""
    return any(int(match.group(1)) >= MIN_ITEMS for match in _NUMBERED.finditer(title))
