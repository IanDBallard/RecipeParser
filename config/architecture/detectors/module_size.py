"""Host guard for mandate ``module-size.ratchet``.

A module past ``params.limit`` lines has usually taken on more than one duty (roadmap
Phase 3c). The guard holds the line counts where they are, without asking for any split:

* A module recorded in the baseline (``params.baseline``, a JSON object
  ``{"modules": {path: lines}}``) may not grow past its recorded count.
* Any other module may not grow past ``params.limit``.
* A record whose module is gone, or is back at or under the limit, is stale and is
  reported, so the baseline lists only the modules that are over.

A module that shrinks may keep its record; lower the record in the same change to hold the
smaller size. A module is every ``*.py`` file under ``params.roots``, outside
``__pycache__``; its length is its number of lines, as ``wc -l`` counts them for a file
that ends in a newline.

The guard checks the whole tree, not only the changed files, so a run on an empty diff
(a push to master) still holds every module. The rule lives in ``oversized``, which needs
only the standard library, so the project's tests run it without the ``acf`` package;
``check`` is the entry point ACF calls and wraps each result as an
``acf.detectors.host.HostHit``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any


def line_count(data: bytes) -> int:
    """The number of lines in ``data``; a last line without a newline still counts."""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def modules(root: Path, roots: Sequence[str]) -> Iterator[tuple[str, int]]:
    """Each module under ``roots`` as (repository-relative POSIX path, line count), sorted."""
    found: list[tuple[str, int]] = []
    for top in roots:
        base = root / top
        if not base.is_dir():
            raise ValueError(f"params.roots entry {top!r} is not a directory under {root.as_posix()}")
        for path in base.rglob("*.py"):
            if "__pycache__" in path.parts or not path.is_file():
                continue
            found.append((path.relative_to(root).as_posix(), line_count(path.read_bytes())))
    yield from sorted(found)


def oversized(
    counts: Mapping[str, int], recorded: Mapping[str, int], limit: int
) -> list[tuple[str, str]]:
    """Every breach as (path, message): a recorded module grown, an unrecorded one over the limit, a stale record."""
    hits: list[tuple[str, str]] = []
    for path, lines in sorted(counts.items()):
        cap = recorded.get(path)
        if cap is not None and lines > cap:
            hits.append((path, f"{lines} lines, over its recorded {cap}: move a duty out rather than add to it"))
        elif cap is None and lines > limit:
            hits.append((path, f"{lines} lines, over the {limit}-line limit: split it by duty"))
    for path, cap in sorted(recorded.items()):
        if path not in counts:
            hits.append((path, f"recorded at {cap} lines but no longer exists: remove its record"))
        elif counts[path] <= limit:
            hits.append((path, f"{counts[path]} lines, at or under the {limit}-line limit: remove its record"))
    return hits


def load_recorded(root: Path, baseline: str) -> dict[str, int]:
    """The baseline's ``modules`` map; a missing or malformed file raises."""
    data = json.loads((root / baseline).read_text(encoding="utf-8"))
    recorded = data.get("modules") if isinstance(data, dict) else None
    if not isinstance(recorded, dict) or not all(
        isinstance(k, str) and type(v) is int and v > 0 for k, v in recorded.items()
    ):
        raise ValueError(f"{baseline} must be {{\"modules\": {{path: positive int}}}}, got {data!r}")
    return recorded


def check(root: Path, changed_files: Sequence[str], *, params: Mapping[str, Any] | None) -> list[Any]:
    """ACF entry point (``detector: config/architecture/detectors/module_size.py:check``)."""
    from acf.detectors.host import HostHit  # noqa: PLC0415 - only the gate has acf installed

    params = params or {}
    limit, baseline, roots = params.get("limit"), params.get("baseline"), params.get("roots")
    if type(limit) is not int or limit <= 0:
        raise ValueError(f"params.limit must be a positive int, got {limit!r}")
    if not isinstance(baseline, str) or not baseline:
        raise ValueError(f"params.baseline must be a path, got {baseline!r}")
    if not isinstance(roots, list) or not roots or not all(isinstance(r, str) and r for r in roots):
        raise ValueError(f"params.roots must be a non-empty list of directories, got {roots!r}")
    counts = dict(modules(root, roots))
    return [
        HostHit(path=path, line=1, message=message)
        for path, message in oversized(counts, load_recorded(root, baseline), limit)
    ]
