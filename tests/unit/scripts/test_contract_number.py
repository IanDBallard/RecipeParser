"""scripts/ci/contract_number.py: the number the image is built and labelled with."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from recipeparser.adapters import contract

_ROOT = Path(__file__).resolve().parents[3]
_SCRIPT = _ROOT / "scripts" / "ci" / "contract_number.py"
_SPEC = importlib.util.spec_from_file_location("contract_number", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
contract_number = _MODULE.contract_number

CONTRACT_PY = _ROOT / "recipeparser" / "adapters" / "contract.py"


def test_it_reads_the_constant():
    assert contract_number(CONTRACT_PY) == contract.API_CONTRACT


@pytest.mark.parametrize(
    "text",
    ["", "API_CONTRACT = 0\n", "API_CONTRACT = '1'\n", "API_CONTRACT = True\n", "API_CONTRACT = 1\nAPI_CONTRACT = 2\n"],
)
def test_anything_else_is_an_error(tmp_path, text):
    (tmp_path / "c.py").write_text(text, "utf-8")
    with pytest.raises(SystemExit):
        contract_number(tmp_path / "c.py")


def test_run_as_a_script_it_prints_the_number_and_nothing_else(tmp_path):
    # -S leaves the installed packages out, as the runner that builds the image has none of them.
    run = subprocess.run(
        [sys.executable, "-S", str(_SCRIPT)], capture_output=True, text=True, check=True, cwd=tmp_path,
    )
    assert run.stdout == f"{contract.API_CONTRACT}\n"
    assert run.stderr == ""
