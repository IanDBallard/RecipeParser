"""One Python version: .python-version names it, and everything that picks a Python agrees.

Every setup-python step reads the file, except the unit-test matrix, whose first entry is the
file's version and whose others are newer. The Docker image, pyproject's floor, ruff's and mypy's
targets and the requirements lock's floor all name the same minor version.

CI pins the rest too: every job names its runner image rather than a -latest label, and the
compliance action is taken at a release tag.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PINNED = (ROOT / ".python-version").read_text(encoding="utf-8").strip()


def _minor(version: str) -> tuple[int, int]:
    major, minor = version.split(".")[:2]
    return int(major), int(minor)


def _setup_python_steps() -> list[tuple[str, str, dict]]:
    found = []
    for path in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_id, job in doc.get("jobs", {}).items():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("actions/setup-python@"):
                    found.append((path.name, job_id, step.get("with", {})))
    return found


def test_the_pinned_version_is_a_minor_version() -> None:
    assert re.fullmatch(r"3\.\d+", PINNED), PINNED


def test_every_setup_python_step_reads_the_file_or_the_matrix() -> None:
    steps = _setup_python_steps()
    assert steps
    for workflow, job_id, with_ in steps:
        where = f"{workflow}:{job_id}"
        if with_.get("python-version") == "${{ matrix.python-version }}":
            continue
        assert with_.get("python-version-file") == ".python-version", where
        assert "python-version" not in with_, where


def test_the_test_matrix_starts_at_the_pinned_version_and_only_adds_newer() -> None:
    doc = yaml.safe_load((ROOT / ".github" / "workflows" / "build-installer.yml").read_text(encoding="utf-8"))
    matrix = [str(v) for v in doc["jobs"]["test"]["strategy"]["matrix"]["python-version"]]
    assert matrix[0] == PINNED
    assert all(_minor(v) > _minor(PINNED) for v in matrix[1:]), matrix


def test_the_docker_image_runs_the_pinned_version() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    images = re.findall(r"^FROM\s+python:(\d+\.\d+)[-\s]", dockerfile, flags=re.MULTILINE)
    assert images == [PINNED]


def test_pyproject_ruff_and_mypy_target_the_pinned_version() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["project"]["requires-python"] == f">={PINNED}"
    assert config["tool"]["ruff"]["target-version"] == "py" + PINNED.replace(".", "")
    assert config["tool"]["mypy"]["python_version"] == PINNED


def _workflow_docs() -> list[tuple[str, dict]]:
    return [
        (path.name, yaml.safe_load(path.read_text(encoding="utf-8")))
        for path in sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    ]


def test_every_job_runs_on_a_named_runner_image() -> None:
    # A -latest label moves to a new image without a commit, so a red run could follow from
    # nothing in the diff. Moving a runner is a pull request.
    jobs = [
        (f"{name}:{job_id}", job.get("runs-on"))
        for name, doc in _workflow_docs()
        for job_id, job in doc["jobs"].items()
    ]
    assert jobs
    for where, runs_on in jobs:
        assert isinstance(runs_on, str) and re.fullmatch(r"[a-z]+-[\d.]+(-[a-z0-9]+)?", runs_on), (where, runs_on)
        assert not runs_on.endswith("-latest"), (where, runs_on)


def test_the_compliance_action_is_taken_at_a_release_tag() -> None:
    uses = [
        str(step.get("uses"))
        for _, doc in _workflow_docs()
        for job in doc["jobs"].values()
        for step in job.get("steps", [])
        if "/arch-compliance-for-superpowers/" in str(step.get("uses", ""))
    ]
    assert uses
    for ref in uses:
        assert re.search(r"@v\d+\.\d+\.\d+$", ref), ref


def test_the_requirements_lock_is_compiled_for_the_pinned_version() -> None:
    script = (ROOT / "scripts" / "ci" / "lock_requirements.py").read_text(encoding="utf-8")
    floor = re.search(r'^PYTHON_FLOOR = "([\d.]+)"', script, flags=re.MULTILINE)
    assert floor is not None
    assert _minor(floor.group(1)) == _minor(PINNED)
