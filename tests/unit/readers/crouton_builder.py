"""Builds small Crouton files for tests. Written from the Crouton import spec §4, not from any other importer."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Dict, Union

from tests.unit.readers.mela_builder import TINY_JPEG, TINY_PNG  # noqa: F401  (shared 1x1 pictures)


def crumb(**fields) -> dict:
    """A minimal valid Crouton recipe; keyword arguments override or add fields."""
    base = {
        "name": "Pie",
        "ingredients": [{"order": 0, "ingredient": {"name": "egg"}, "quantity": {"amount": 1, "quantityType": "ITEM"}}],
        "steps": [{"order": 0, "step": "Bake.", "isSection": False}],
    }
    base.update(fields)
    return base


def _bytes(value: Union[bytes, dict]) -> bytes:
    return value if isinstance(value, bytes) else json.dumps(value).encode("utf-8")


def write_zip(path: Path, members: Dict[str, Union[bytes, dict]]) -> str:
    """A zip whose members are the given names, each a dict (JSON-encoded) or raw bytes."""
    with zipfile.ZipFile(path, "w") as zf:
        for member, value in members.items():
            zf.writestr(member, _bytes(value))
    return str(path)


def write_crumb(path: Path, recipe: Union[bytes, dict]) -> str:
    """A single .crumb file."""
    path.write_bytes(_bytes(recipe))
    return str(path)
