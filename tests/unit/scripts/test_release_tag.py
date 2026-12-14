"""scripts/ci/release_tag.py: which merges to master get a release tag."""
import importlib.util
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location("release_tag", _ROOT / "scripts" / "ci" / "release_tag.py")
assert _SPEC is not None and _SPEC.loader is not None
release_tag = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_tag)


@pytest.mark.parametrize(
    ("version", "tags", "expected"),
    [
        ("9.65.0", ["v9.40.0", "v9.64.0"], "v9.65.0"),
        ("10.0.0", ["v9.64.0"], "v10.0.0"),
        ("9.100.0", ["v9.64.0"], "v9.100.0"),  # compared as numbers, not text
        ("9.65.1", ["v9.64.0"], "v9.65.1"),  # 9.65.0 was never tagged
        ("9.64.1", ["v9.64.0"], None),
        ("9.64.0", ["v9.64.0"], None),
        ("9.63.5", ["v9.64.0"], None),  # older than the newest release
        ("1.0.0", [], "v1.0.0"),
        ("9.65.0", ["v9.64.0", "nightly", "v10-beta"], "v9.65.0"),  # not release tags
    ],
)
def test_only_a_new_minor_series_is_tagged(version, tags, expected):
    assert release_tag.tag_for(version, tags) == expected


def _write(root, pyproject, installer):
    (root / "pyproject.toml").write_text(f'[project]\nversion = "{pyproject}"\n', encoding="utf-8")
    (root / "installer.iss").write_text(f'#define AppVersion   "{installer}"\n', encoding="utf-8")


def test_the_version_is_the_one_both_files_state(tmp_path):
    _write(tmp_path, "9.65.0", "9.65.0")
    assert release_tag.read_version(tmp_path) == "9.65.0"


def test_files_that_differ_are_refused(tmp_path):
    _write(tmp_path, "9.65.0", "9.64.0")
    with pytest.raises(ValueError, match="installer.iss=9.64.0"):
        release_tag.read_version(tmp_path)


def test_this_repository_states_one_version():
    release_tag.read_version(_ROOT)
