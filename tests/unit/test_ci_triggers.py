"""A push is tested once: by its pull request, on master, or on a release tag.

Until 2026-12-21 a push to a branch with an open pull request ran the unit tests twice, once for
the push and once for the pull request (Cayenne's plan 2026-12-21-ci-test-once.md, Task 6).
"""
from __future__ import annotations

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "build-installer.yml"
DOC = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
# YAML 1.1 reads the bare key `on` as true.
TRIGGERS = DOC[True]


def test_a_branch_is_tested_by_its_pull_request_alone() -> None:
    assert TRIGGERS["push"] == {"branches": ["master"], "tags": ["v*"]}
    assert "pull_request" in TRIGGERS
    assert "tag" in TRIGGERS["workflow_dispatch"]["inputs"]


def test_the_required_checks_still_run_on_a_pull_request() -> None:
    """master's ruleset waits for these names, so a renamed or conditional job would block every merge."""
    job = DOC["jobs"]["test"]
    assert job["name"] == "Unit tests (Python ${{ matrix.python-version }})"
    assert job["strategy"]["matrix"]["python-version"] == ["3.11", "3.12"]
    assert "if" not in job
