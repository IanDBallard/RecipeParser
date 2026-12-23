"""An upgrade clears the old bundle before the new one is copied.

PyInstaller puts everything but the exe in ``_internal``. A file only an older version shipped is
not overwritten by the new one, and an old ``recipeparser-*.dist-info`` left there makes the title
bar name the old version. The user's settings are in ``%APPDATA%\\RecipeParser``, and v2.0.0 could
write recipes to ``{app}\\output``, so the clean-up names ``_internal`` and nothing wider.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.smoke_test_exe import uncleared_entries

ROOT = Path(__file__).resolve().parents[2]


def _entries(section: str) -> list[dict[str, str]]:
    """The entries of one installer.iss section, comments left out."""
    entries, current = [], ""
    for raw in (ROOT / "installer.iss").read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if header := re.fullmatch(r"\[(\w+)\]", line):
            current = header.group(1)
        elif current == section and line and not line.startswith(";"):
            entries.append({key: value.strip('"') for key, value in re.findall(r'(\w+):\s*("[^"]*"|[^;]+)', line)})
    return entries


def test_an_upgrade_clears_the_old_bundle_and_nothing_else() -> None:
    assert _entries("InstallDelete") == [{"Type": "filesandordirs", "Name": r"{app}\_internal"}]


def test_the_bundle_is_copied_to_the_folder_that_is_cleared() -> None:
    assert [(e["Source"], e["DestDir"]) for e in _entries("Files")] == [(r"dist\RecipeParser\*", "{app}")]


def test_a_bundle_of_the_exe_and_internal_is_cleared_whole(tmp_path: Path) -> None:
    exe = tmp_path / "RecipeParser.exe"
    exe.touch()
    (tmp_path / "_internal").mkdir()
    assert uncleared_entries(exe) == []


def test_a_bundle_file_beside_internal_is_named(tmp_path: Path) -> None:
    exe = tmp_path / "RecipeParser.exe"
    exe.touch()
    (tmp_path / "_internal").mkdir()
    (tmp_path / "python314.dll").touch()
    assert uncleared_entries(exe) == ["python314.dll"]
