"""scripts/help_answers_weekly.ps1: its exit code never reads a failure as a pass (Cayenne spec
docs/superpowers/specs/2026-12-19-help-drift-cheap-steps-design.md, Change 2)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "help_answers_weekly.ps1"
_SHELL = shutil.which("pwsh") or shutil.which("powershell")

pytestmark = pytest.mark.skipif(_SHELL is None, reason="PowerShell is not installed")


def _run(*args: str, env: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    assert _SHELL is not None
    return subprocess.run(
        [_SHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(_SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        cwd=cwd,
    )


def _report(tmp_path: Path, verdict: str | None) -> Path:
    lines = ["# Help answer test", ""]
    if verdict is not None:
        lines.append(f"## Summary at effort medium: {verdict}")
    path = tmp_path / "report.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_passes_exits_0(tmp_path: Path) -> None:
    result = _run("-ReportOnly", str(_report(tmp_path, "PASSES")))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verdict: PASSES" in result.stdout


def test_does_not_pass_exits_1(tmp_path: Path) -> None:
    assert _run("-ReportOnly", str(_report(tmp_path, "DOES NOT PASS"))).returncode == 1


def test_incomplete_run_exits_1(tmp_path: Path) -> None:
    result = _run("-ReportOnly", str(_report(tmp_path, "INCOMPLETE RUN (fewer results than planned)")))
    assert result.returncode == 1


def test_unknown_verdict_exits_1(tmp_path: Path) -> None:
    assert _run("-ReportOnly", str(_report(tmp_path, "PARTIAL (filtered run)"))).returncode == 1


def test_a_verdict_that_only_starts_with_passes_exits_1(tmp_path: Path) -> None:
    assert _run("-ReportOnly", str(_report(tmp_path, "PASSES (but)"))).returncode == 1


def test_missing_summary_line_exits_2(tmp_path: Path) -> None:
    assert _run("-ReportOnly", str(_report(tmp_path, None))).returncode == 2


def test_missing_report_exits_2(tmp_path: Path) -> None:
    assert _run("-ReportOnly", str(tmp_path / "absent.md")).returncode == 2


def test_package_outside_the_worktree_exits_2_before_any_call(tmp_path: Path) -> None:
    # The worktree has no recipeparser, so Python finds the one outside it, as it would find the
    # main checkout's editable install.
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    outside = tmp_path / "outside" / "recipeparser"
    outside.mkdir(parents=True)
    (outside / "__init__.py").write_text("", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(outside.parent)}
    # Started from a folder holding a real recipeparser (this repository), to show the script
    # reads the worktree's folder and not the one it was started from.
    repo = Path(__file__).resolve().parents[3]
    result = _run("-SkipFetch", "-Worktree", str(worktree), "-Python", sys.executable, env=env, cwd=repo)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "recipeparser:" in result.stdout
    assert "not inside the worktree" in result.stderr
    assert str(outside / "__init__.py").casefold() in result.stdout.casefold()


def test_package_inside_the_worktree_passes_the_import_check(tmp_path: Path) -> None:
    # Started from this repository, whose own recipeparser must not win over the worktree's.
    worktree = tmp_path / "worktree"
    (worktree / "recipeparser").mkdir(parents=True)
    (worktree / "recipeparser" / "__init__.py").write_text("", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    repo = Path(__file__).resolve().parents[3]
    result = _run("-SkipFetch", "-Worktree", str(worktree), "-Python", sys.executable, env=env, cwd=repo)
    assert "not inside the worktree" not in result.stderr, result.stdout + result.stderr
    assert str(worktree / "recipeparser" / "__init__.py").casefold() in result.stdout.casefold()
