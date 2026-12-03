"""recipeparser/core/measure_words.py — the words reader: a leaf that names no measure field (measure facts step 5)."""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

from recipeparser.core import measure_words

_ROOT = Path(__file__).resolve().parents[2]
_ALLOWED = {
    "recipeparser.config",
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
# _ALSO_BRACKET, rebuilt from _SIZE_BRACKET, matches what it matched when it was written out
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
_LEADING_PATTERN_AT_BASE = measure_words._LEADING.pattern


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
    for name in ("test_measure_lines.py", "test_measure_facts.py", "test_measure_key.py", "test_old_pair.py"):
        tree = ast.parse((_ROOT / "tests" / "unit" / name).read_text("utf-8"))
        lines |= {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    old_pair = json.loads((_ROOT / "tests" / "fixtures" / "old_pair_before.json").read_text("utf-8"))
    lines |= set(_strings(old_pair))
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
    new = measure_words._ALSO_BRACKET_RE
    old_count = re.compile(rf"{_LEADING_PATTERN_AT_BASE}{_OLD_ALSO_BRACKET}", re.IGNORECASE)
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
        a, b = measure_words._COUNT_THEN_BRACKET.match(line), old_count.match(line)
        assert (a and (a.span(), a.groupdict())) == (b and (b.span(), b.groupdict())), line
        assert measure_words._ALSO_BRACKET_RE.sub("()", line) == old.sub("()", line), line


def test_the_size_bracket_is_as_it_was() -> None:
    assert measure_words._SIZE_BRACKET == _OLD_SIZE_BRACKET


def test_the_rebuilt_also_bracket_is_the_written_one_letter_for_letter() -> None:
    assert measure_words._ALSO_BRACKET == _OLD_ALSO_BRACKET


@pytest.mark.parametrize("line", ["1 (14-ounce/400 g) can", "2 (5-pound) chickens", "1 cup (240 ml in all) stock"])
def test_the_rebuilt_also_bracket_reads_its_examples(line: str) -> None:
    assert measure_words._ALSO_BRACKET_RE.search(line) is not None
