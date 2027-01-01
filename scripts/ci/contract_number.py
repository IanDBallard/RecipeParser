"""Print the contract number recipeparser/adapters/contract.py declares.

The image is built with it (``--build-arg API_CONTRACT``) and labelled ``cayenne.contract``. The
file is parsed, not imported: the runner that builds the image has none of the package's
dependencies.

Usage: python scripts/ci/contract_number.py
Exit status: 0 the number is on stdout, 1 the file declares no one positive integer.
"""
from __future__ import annotations

import ast
from pathlib import Path

_CONTRACT_PY = Path(__file__).resolve().parents[2] / "recipeparser" / "adapters" / "contract.py"


def contract_number(source: Path) -> int:
    """The positive integer ``source`` assigns to API_CONTRACT, in one module-level assignment."""
    values = [
        node.value
        for node in ast.parse(source.read_text("utf-8")).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "API_CONTRACT" for target in node.targets)
    ]
    if len(values) == 1 and isinstance(values[0], ast.Constant):
        number = values[0].value
        if type(number) is int and number > 0:  # True is an int to isinstance
            return number
    raise SystemExit(f"{source} must assign API_CONTRACT one positive integer, once")


if __name__ == "__main__":
    print(contract_number(_CONTRACT_PY))
