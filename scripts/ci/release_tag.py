"""Print the release tag this checkout should get, or nothing when it needs none.

CI runs this after each merge to master. The first version of a new minor series (9.65.0, or
9.65.1 if 9.65.0 was never tagged) gets a tag; a later patch does not, and is tagged by hand when
it matters. pyproject.toml and installer.iss must agree on the version, as the build needs.

Usage: python scripts/ci/release_tag.py
Exit status: 0 decided (the tag, if any, is on stdout), 1 the version files are wrong, 2 git failed.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def read_version(root: Path) -> str:
    """The version both files state; ValueError when one states none, or they differ."""
    found = {}
    for name, pattern in (
        ("pyproject.toml", r'^version\s*=\s*"(.+)"'),
        ("installer.iss", r'^#define AppVersion\s+"(.+)"'),
    ):
        match = re.search(pattern, (root / name).read_text(encoding="utf-8"), re.MULTILINE)
        if match is None or not _VERSION.fullmatch(match.group(1)):
            raise ValueError(f"{name} states no X.Y.Z version")
        found[name] = match.group(1)
    if len(set(found.values())) != 1:
        raise ValueError("versions differ: " + ", ".join(f"{k}={v}" for k, v in found.items()))
    return found["pyproject.toml"]


def _series(version: str) -> tuple[int, int] | None:
    match = _VERSION.fullmatch(version)
    return (int(match.group(1)), int(match.group(2))) if match else None


def tag_for(version: str, tags: list[str]) -> str | None:
    """``v<version>`` when its major.minor is newer than that of every release tag, else None."""
    series = _series(version)
    if series is None:
        raise ValueError(f"not an X.Y.Z version: {version}")
    tagged = [s for s in (_series(tag[1:]) for tag in tags if tag.startswith("v")) if s]
    return f"v{version}" if all(series > s for s in tagged) else None


def remote_tags() -> list[str]:
    """Every tag on origin, which a shallow CI checkout does not hold."""
    output = subprocess.run(
        ["git", "ls-remote", "--tags", "--refs", "origin"],
        cwd=ROOT, check=True, capture_output=True, text=True,
    ).stdout
    return [line.split("refs/tags/", 1)[1] for line in output.splitlines() if "refs/tags/" in line]


def main() -> int:
    try:
        version = read_version(ROOT)
        tag = tag_for(version, remote_tags())
    except ValueError as error:
        print(f"release tag: {error}", file=sys.stderr)
        return 1
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"release tag: {error}", file=sys.stderr)
        return 2
    if tag is None:
        print(f"{version}: its minor series is already released; no tag.", file=sys.stderr)
    else:
        print(tag)
    return 0


if __name__ == "__main__":
    sys.exit(main())
