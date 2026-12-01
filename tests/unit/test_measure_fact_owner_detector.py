"""config/architecture/detectors/measure_fact_owner.py - the measure.fact-owner rule, and the package held to it."""

from __future__ import annotations

import ast
import importlib.util
import textwrap
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

import pytest
import yaml

from recipeparser.models import MEASURE_FIELDS

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "config" / "architecture" / "detectors" / "measure_fact_owner.py"
_spec = importlib.util.spec_from_file_location("measure_fact_owner_detector", _PATH)
assert _spec is not None and _spec.loader is not None
mfo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mfo)

FIELDS = ["also_amount", "also_unit", "also_each", "g_per_ml", "g_each", "measure_food", "measure_form"]


def found(src: str, added: Optional[FrozenSet[int]] = None) -> List[Tuple[int, str]]:
    return mfo.named_fields(ast.parse(textwrap.dedent(src)), added, FIELDS)


@pytest.mark.parametrize("field", FIELDS)
def test_every_field_is_seen(field: str) -> None:
    assert found(f"x = line.{field}\n") == [(1, field)]


@pytest.mark.parametrize(
    "src",
    [
        "x = line.g_each",
        "line.g_each = 5",
        "del line.g_each",
        "line.g_each += 1",
        "f(g_each=5)",
        "x = line['g_each']",
        "line['g_each'] = 5",
        "x = {'g_each': 5}",
        "x = line.get('g_each')",
        "x = getattr(line, 'g_each')",
        "setattr(line, 'g_each', 5)",
        "NAMES = ('food', 'g_each')",
        "NAMES = ['g_each']",
        "x = 'g_each' in line",
        "x = f'{line}' + 'g_each'",
        "x = line['g_' 'each']",
        "q = sb.select(b'x', 'g_each')",
        "def f(*, g_each): pass",
        "def f(g_each=None, **rest): pass",
        "f = lambda g_each: 0",
        "class A:\n    g_each: float",
        "class A:\n    g_each = None",
        "match line:\n    case {'g_each': x}: pass",
        "match line:\n    case Line(g_each=x): pass",
        "x: 'g_each' = 1",
    ],
)
def test_a_use_is_reported(src: str) -> None:
    assert [field for _, field in found(src + "\n")] == ["g_each"]


@pytest.mark.parametrize(
    "src",
    [
        '"""g_each"""',
        '"""The grams of one, g_each."""',
        'def f():\n    """g_each"""',
        'async def f():\n    "g_each"',
        'class A:\n    """g_each"""',
        "x = 1  # line.g_each",
        "log.info('g_each is dropped')",
        "x = line.g_each_of",
        "x = line.grams_each",
        "x = facts.food",
        "f(form=1)",
        "x = 'G_EACH'",
        "g_each = 5\nprint(g_each)",  # a local name is not the field
        "from a import fill_dict",
    ],
)
def test_what_is_not_a_use_is_not_reported(src: str) -> None:
    assert found(src + "\n") == []


def test_a_bare_string_that_is_no_docstring_is_a_use() -> None:
    assert found("'g_each'\n'g_each'\n") == [(2, "g_each")]
    assert found("x = 1\n'g_each'\n") == [(2, "g_each")]


def test_hits_come_in_line_order_and_once_each() -> None:
    src = """
    x = f(g_per_ml=1)
    y = line["also_unit"] or line["also_unit"]
    z = line.measure_food
    """
    assert found(src) == [(2, "g_per_ml"), (3, "also_unit"), (4, "measure_food")]


def test_only_added_lines_are_reported() -> None:
    src = "x = line.g_each\ny = 1\n"
    assert found(src, frozenset({2})) == []
    assert found(src, frozenset({1})) == [(1, "g_each")]
    assert found(src, frozenset()) == []


def test_a_use_is_at_the_line_that_names_it() -> None:
    src = "x = (line\n     .g_each)\nf(\n    1,\n    g_per_ml=2,\n)\nz = ('also_'\n     'unit')\n"
    assert found(src) == [(2, "g_each"), (5, "g_per_ml"), (7, "also_unit")]
    assert found(src, frozenset({1})) == []
    assert found(src, frozenset({8})) == [(7, "also_unit")]  # either of a split string's lines


# ---------------------------------------------------------------------------
# The row, and where it applies
# ---------------------------------------------------------------------------


def _row() -> Dict[str, Any]:
    rows = yaml.safe_load((_ROOT / "config" / "architecture" / "mandates.yml").read_text(encoding="utf-8"))
    (row,) = [r for r in rows if r["id"] == "measure.fact-owner"]
    return row


def test_the_row_names_the_models_fields_and_blocks_at_both_sites() -> None:
    row = _row()
    assert row["params"]["fields"] == FIELDS == list(MEASURE_FIELDS)
    assert (row["severity"], row["status"], row["call_sites"]) == ("BLOCK", "enforced", ["ci", "precommit"])
    assert row["detector"] == "config/architecture/detectors/measure_fact_owner.py:check"


@pytest.mark.parametrize(
    ("path", "applies"),
    [
        ("recipeparser/adapters/facts_worker.py", True),
        ("recipeparser/core/stored_facts.py", True),
        ("recipeparser/io/models.py", True),  # only the package's own models.py is the owner
        ("recipeparser/models.py", False),
        ("recipeparser/core/measure_facts.py", False),
        ("recipeparser/gemini.py", False),
        ("scripts/measure_benchmark.py", False),
        ("tests/unit/test_measure_facts.py", False),
        ("recipeparser_extra/x.py", False),
    ],
)
def test_where_the_rule_applies(path: str, applies: bool) -> None:
    params = _row()["params"]
    assert mfo.applies(path, params["roots"], params["owners"]) is applies


@pytest.mark.parametrize("bad", [None, [], "g_each", ["g_each", 3]])
def test_a_bad_param_is_refused(bad: object) -> None:
    with pytest.raises(ValueError, match="params.fields"):
        mfo._str_list({"fields": bad}, "fields")


def test_no_module_but_the_owners_names_a_fact() -> None:
    params = _row()["params"]
    hits: Dict[str, List[Tuple[int, str]]] = {}
    owners = {}
    for file in sorted((_ROOT / "recipeparser").rglob("*.py")):
        path = file.relative_to(_ROOT).as_posix()
        uses = mfo.named_fields(ast.parse(file.read_text(encoding="utf-8")), None, params["fields"])
        if mfo.applies(path, params["roots"], params["owners"]):
            hits.update({path: uses} if uses else {})
        else:
            owners[path] = uses
    assert hits == {}
    # Each owner is a file that does name them, so the exception is not wider than it need be.
    assert sorted(owners) == sorted(params["owners"]) and all(owners.values())
