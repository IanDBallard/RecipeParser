"""config/architecture/detectors/module_size.py - the module-size.ratchet rule, and the package held to it."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[2]
_PATH = _ROOT / "config" / "architecture" / "detectors" / "module_size.py"
_spec = importlib.util.spec_from_file_location("module_size_detector", _PATH)
assert _spec is not None and _spec.loader is not None
ms = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ms)


@pytest.mark.parametrize(
    ("data", "lines"),
    [(b"", 0), (b"a\n", 1), (b"a", 1), (b"a\nb", 2), (b"a\nb\n", 2), (b"\n\n", 2)],
)
def test_line_count(data: bytes, lines: int) -> None:
    assert ms.line_count(data) == lines


def test_within_limits_is_clean() -> None:
    assert ms.oversized({"a.py": 1000, "big.py": 1500}, {"big.py": 1500}, 1000) == []


def test_recorded_module_may_shrink_without_touching_the_record() -> None:
    assert ms.oversized({"big.py": 1200}, {"big.py": 1500}, 1000) == []


def test_recorded_module_may_not_grow() -> None:
    [(path, message)] = ms.oversized({"big.py": 1501}, {"big.py": 1500}, 1000)
    assert path == "big.py" and "1501 lines, over its recorded 1500" in message


def test_unrecorded_module_may_not_cross_the_limit() -> None:
    [(path, message)] = ms.oversized({"a.py": 1001}, {}, 1000)
    assert path == "a.py" and "over the 1000-line limit" in message


@pytest.mark.parametrize("counts", [{}, {"big.py": 1000}, {"big.py": 3}])
def test_stale_record_is_reported(counts: dict) -> None:
    [(path, message)] = ms.oversized(counts, {"big.py": 1500}, 1000)
    assert path == "big.py" and "remove its record" in message


def test_modules_walks_roots_and_skips_pycache(tmp_path: Path) -> None:
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "__pycache__").mkdir()
    (tmp_path / "pkg" / "a.py").write_bytes(b"x\ny\n")
    (tmp_path / "pkg" / "sub" / "b.py").write_bytes(b"x")
    (tmp_path / "pkg" / "__pycache__" / "c.py").write_bytes(b"x\n")
    (tmp_path / "pkg" / "notes.txt").write_bytes(b"x\n")
    assert list(ms.modules(tmp_path, ["pkg"])) == [("pkg/a.py", 2), ("pkg/sub/b.py", 1)]


def test_missing_root_raises(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a directory"):
        list(ms.modules(tmp_path, ["nope"]))


@pytest.mark.parametrize("text", ["[]", '{"modules": []}', '{"modules": {"a.py": 0}}', '{"modules": {"a.py": "9"}}'])
def test_malformed_baseline_raises(tmp_path: Path, text: str) -> None:
    (tmp_path / "b.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="must be"):
        ms.load_recorded(tmp_path, "b.json")


def _row() -> dict:
    rows = yaml.safe_load((_ROOT / "config" / "architecture" / "mandates.yml").read_text(encoding="utf-8"))
    [row] = [r for r in rows if r["id"] == "module-size.ratchet"]
    return row


def test_package_is_held_to_its_baseline() -> None:
    params = _row()["params"]
    counts = dict(ms.modules(_ROOT, params["roots"]))
    recorded = ms.load_recorded(_ROOT, params["baseline"])
    assert ms.oversized(counts, recorded, params["limit"]) == []
