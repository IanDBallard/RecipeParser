"""Host detector for mandate ``measure.fact-owner``.

A stored line's measure facts have one home: ``recipeparser/core/measure_facts.py`` holds every
rule and check on a fact, ``recipeparser/models.py`` declares the fields and ``recipeparser/gemini.py``
asks for them. ``recipeparser/core/measure_words.py``, the words reader ``measure_facts`` calls, names
no field. Any other module of the package calls ``measure_facts`` and names no field, so a second
rule about a fact cannot grow beside the first. This detector reports a module that names one.

A use of a field's name is:

* an attribute (``line.<name>``, read, written or deleted);
* a keyword: an argument (``f(<name>=...)``), a parameter, or a class pattern's
  (``case Line(<name>=...)``);
* a field or a method declared in a class body, under an ``if`` or the like too;
* a string constant equal to the name, which covers a key, ``getattr``, ``setattr`` and a list of
  names.

A name in ``params.lists`` stands for all the fields (``MEASURE_FIELDS``, the answer's model). It
is a use in each of those ways, and wherever it is imported, under an alias or not, or named.

A docstring and a comment are not uses, nor is a local variable or a function of a field's name:
reaching a field from one takes one of the uses above. Not seen: a longer string that holds the
name (``select("g_each, also_unit")``), a name put together at run time, and a loop over every
field of the line's model (``StructuredIngredient.model_fields``), which names none of these.

Scope: a use is reported when its line was added (``added_lines``). With ``added_lines`` None the
whole file is checked; an empty set (a change with only deletions) checks nothing. ``params.roots``
limits the check to paths under those directories, and ``params.owners`` are the files that may
name the fields.

The rule lives in ``named_fields``, which needs only the standard library, so the project's tests
run it over the whole package without the ``acf`` package; ``check`` is the entry point ACF calls
and wraps each result as an ``acf.detectors.host.HostHit``.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Any

_WITH_DOCSTRING = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (
    ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
    ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
)


def _str_list(params: Mapping[str, Any], key: str) -> list[str]:
    value = params.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"params.{key} must be a non-empty list of names, got {value!r}")
    return list(value)


def _docstrings(tree: ast.Module) -> set[int]:
    """The ids of the constants that are docstrings."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, _WITH_DOCSTRING) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                found.add(id(first.value))
    return found


def _class_body(nodes: Iterable[ast.AST]) -> Iterator[ast.AST]:
    """The nodes of a class body that run in the class's own scope; a function is given and not entered."""
    for node in nodes:
        yield node
        if not isinstance(node, _SCOPES):
            yield from _class_body(ast.iter_child_nodes(node))


def _uses(node: ast.AST) -> Iterator[tuple[str, int, int]]:
    """(name, first line, last line) of each name the node itself uses."""
    if isinstance(node, ast.Attribute):
        # The name is the node's last token: `(line\n .name)` is on the second line.
        end = node.end_lineno or node.lineno
        yield node.attr, end, end
    elif isinstance(node, (ast.keyword, ast.arg)):
        if node.arg is not None:
            yield node.arg, node.lineno, node.lineno
    elif isinstance(node, ast.MatchClass):
        for name, pattern in zip(node.kwd_attrs, node.kwd_patterns):
            yield name, pattern.lineno, pattern.lineno
    elif isinstance(node, ast.ClassDef):
        for item in _class_body(node.body):
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield item.name, item.lineno, item.lineno
            elif isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store):
                yield item.id, item.lineno, item.lineno
    elif isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value, node.lineno, node.end_lineno or node.lineno


def _mentions(node: ast.AST) -> Iterator[tuple[str, int, int]]:
    """As ``_uses``, for a name that is imported or stands by itself."""
    if isinstance(node, ast.alias):
        yield node.name, node.lineno, node.lineno
    elif isinstance(node, ast.Name):
        yield node.id, node.lineno, node.lineno


def named_fields(
    tree: ast.Module, added_lines: frozenset[int] | None, fields: Sequence[str], lists: Sequence[str]
) -> list[tuple[int, str]]:
    """(line, name) of every reported use of a field or of a list of them, in line order."""
    listed, docstrings = {*fields, *lists}, _docstrings(tree)
    found: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if id(node) in docstrings:
            continue
        mentions = (use for use in _mentions(node) if use[0] in lists)
        for name, first, last in (*_uses(node), *mentions):
            if name in listed and (added_lines is None or not added_lines.isdisjoint(range(first, last + 1))):
                found.add((first, name))
    return sorted(found)


def applies(path: str, roots: Sequence[str], owners: Sequence[str]) -> bool:
    """Whether the rule holds the file at ``path``, a repository-relative POSIX path."""
    return path not in owners and any(path.startswith(r.rstrip("/") + "/") for r in roots)


def check(
    text: str,
    path: str,
    added_lines: frozenset[int] | None,
    *,
    tree: ast.Module | None,
    params: Mapping[str, Any] | None,
) -> list[Any]:
    """ACF entry point (``detector: config/architecture/detectors/measure_fact_owner.py:check``)."""
    from acf.detectors.host import HostHit  # noqa: PLC0415 - only the gate has acf installed

    params = params or {}
    fields, lists, roots, owners = (_str_list(params, key) for key in ("fields", "lists", "roots", "owners"))
    if tree is None or not applies(path, roots, owners):
        return []
    return [
        HostHit(
            path=path,
            line=line,
            message=f"Names {name}, a measure fact or a list of them: call recipeparser/core/measure_facts.py instead",
        )
        for line, name in named_fields(tree, added_lines, fields, lists)
    ]
