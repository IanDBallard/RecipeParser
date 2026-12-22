"""recipeparser/core/stated_sizes.py — sizes that tell one measuring system from another: "1 cup (240 ml)" is US."""
from __future__ import annotations

import re

_SIZE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(ml|millilit(?:re|er)s?|fl\.?\s*oz|fluid\s+ounces?)(?![^\W\d_])")
# A stated size and the systems it names: the US cup (and half), the metric cup (and half), the
# Australian 20 ml tablespoon, the 568 ml / 20 fl oz Imperial pint (and half).
_ML_SIZES = {
    236: ("US",), 237: ("US",), 240: ("US",), 118: ("US",), 120: ("US",),
    250: ("UK", "EU", "AU"), 125: ("UK", "EU", "AU"), 20: ("AU",), 568: ("Imperial",), 284: ("Imperial",),
}
_FL_OZ_SIZES = {8: ("US",), 20: ("Imperial",), 10: ("Imperial",)}


def states_size_of(system: str, text: str) -> bool:
    """Whether the lower-case ``text`` states a size that names ``system``: "240 ml" the US cup, never "200 ml"."""
    for figure, unit in _SIZE.findall(text):
        sizes = _ML_SIZES if unit.startswith(("ml", "millilit")) else _FL_OZ_SIZES
        if float(figure).is_integer() and system in sizes.get(int(float(figure)), ()):
            return True
    return False
