"""Builds the two synthetic Crouton corpus fixtures: crouton.zip and crouton.crumb.

Kept apart from build_golden_corpus.py, which is already past the module-size ratchet; that
script's ``--crouton`` flag and ``--all`` call these. Written from the Crouton import design
(Cayenne docs/superpowers/specs/2026-12-19-crouton-import-design.md section 4): every recipe
text here is made up for this corpus, and no code or fixture comes from Tandoor, Mealie or
RecipeSage (AGPL).
"""
from __future__ import annotations

import base64
import io
import json
import zipfile
from pathlib import Path
from typing import Dict, List, Union

from tools.build_golden_corpus import CORPUS, _make_hero_jpeg

CROUTON_FIXTURE = CORPUS / "crouton.zip"
CROUTON_SINGLE_FIXTURE = CORPUS / "crouton.crumb"

#: Fixed so a rebuild reproduces the same bytes.
CROUTON_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def _make_png() -> bytes:
    """A small deterministic PNG: a 16 x 16 two-colour check."""
    from PIL import Image

    image = Image.new("RGB", (16, 16), (200, 60, 40))
    for x in range(16):
        for y in range(16):
            if (x // 4 + y // 4) % 2:
                image.putpixel((x, y), (250, 210, 90))
    buf = io.BytesIO()
    image.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def _ing(order: float, name: str, amount: float | None, unit: str) -> dict:
    quantity: Dict[str, object] = {"quantityType": unit}
    if amount is not None:
        quantity["amount"] = amount
    return {"order": order, "ingredient": {"name": name}, "quantity": quantity}


def _step(order: float, text: str, section: bool = False) -> dict:
    return {"order": order, "step": text, "isSection": section}


def _full_recipe() -> dict:
    """Every quantityType, both heading kinds, a fraction, a missing amount, long times, a link, a PNG."""
    ingredients: List[dict] = [
        _ing(0, "For the stew", None, "SECTION"),
        _ing(1, "pearl barley", 1.5, "CUP"),
        _ing(2, "carrots", 3, "ITEM"),
        _ing(3, "smoked paprika", 0.5, "TEASPOON"),
        _ing(4, "olive oil", 2, "TABLESPOON"),
        _ing(5, "vegetable stock", 750, "MILLS"),
        _ing(6, "water", 1.2, "LITRES"),
        _ing(7, "cream", 2.5, "DECILITER"),
        _ing(8, "red lentils", 200, "GRAMS"),
        _ing(9, "potatoes", 1.5, "KGS"),
        _ing(10, "cheddar", 4, "OUNCE"),
        _ing(11, "lamb shoulder", 1.333, "POUND"),
        _ing(12, "sea salt", None, "PINCH"),
        _ing(13, "chopped tomatoes", 1, "CAN"),
        _ing(14, "red wine", 0.5, "BOTTLE"),
        _ing(15, "parsley", 1, "BUNCH"),
        _ing(16, "dried mushrooms", 1, "PACKET"),
    ]
    # Two lines swapped in the file: the reader orders by `order`, not by file position.
    ingredients[2], ingredients[3] = ingredients[3], ingredients[2]
    return {
        "name": "Harvest Barley Stew",
        "serves": 6,
        "duration": 75,
        "cookingDuration": 150,
        "webLink": "https://example.com/harvest-barley-stew",
        "notes": "Tastes better the next day. Freezes well for a month.",
        "neutritionalInfo": "Calories: 410\nProtein: 18g\nFibre: 11g",
        "images": [base64.b64encode(_make_png()).decode("ascii")],
        "ingredients": ingredients,
        "steps": [
            _step(0, "Preparing the base", True),
            _step(1, "Soak the barley while you dice the carrots and potatoes."),
            _step(2, "Simmering", True),
            _step(3, "Brown the lamb in the oil, add everything else and simmer until the barley is tender."),
        ],
    }


def _members() -> Dict[str, Union[bytes, dict]]:
    """The zip's members in archive order."""
    return {
        "Harvest Barley Stew.crumb": _full_recipe(),
        "Gran's Shortbread.crumb": {
            "name": "Gran's Shortbread",
            "serves": 12,
            "webLink": "Gran's recipe card, kept in the biscuit tin",
            "ingredients": [
                _ing(0, "butter", 250, "GRAMS"),
                _ing(1, "caster sugar", 100, "GRAMS"),
                _ing(2, "plain flour", 350, "GRAMS"),
            ],
            "steps": [_step(0, "Rub the butter into the flour and sugar, press into a tin and bake slowly.")],
        },
        "Pan Scribble.crumb": {
            "name": "Pan Scribble",
            "notes": "Fry sliced onions until dark, add mustard and a splash of vinegar, pour over sausages.",
        },
        "Nothing Yet.crumb": {"name": "Nothing Yet", "serves": 4, "tags": ["draft"]},
        "Anonymous.crumb": {
            "ingredients": [_ing(0, "rice", 200, "GRAMS"), _ing(1, "water", 400, "MILLS")],
            "steps": [_step(0, "Simmer, covered, for twelve minutes.")],
        },
        "Mains/Lentil Dal.crumb": {
            "name": "Lentil Dal",
            "serves": 4,
            "ingredients": [_ing(0, "red lentils", 1, "CUP"), _ing(1, "turmeric", 0.25, "TEASPOON")],
            "steps": [_step(0, "Simmer the lentils with the turmeric until soft.")],
        },
        "__MACOSX/._x.crumb": b"\x00\x05\x16\x07 not a recipe",
    }


def _bytes(value: Union[bytes, dict]) -> bytes:
    if isinstance(value, bytes):
        return value
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def build_crouton(out: Path = CROUTON_FIXTURE) -> Path:
    """crouton.zip: the recipe shapes a Crouton export can hold, all synthetic."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, value in _members().items():
            zf.writestr(zipfile.ZipInfo(name, CROUTON_ZIP_DATE), _bytes(value), zipfile.ZIP_DEFLATED)
    return out


def build_crouton_single(out: Path = CROUTON_SINGLE_FIXTURE) -> Path:
    """crouton.crumb: one shared recipe carrying a JPEG picture."""
    recipe = {
        "name": "Quick Cucumber Pickle",
        "serves": 4,
        "duration": 10,
        "images": [base64.b64encode(_make_hero_jpeg(20261219)).decode("ascii")],
        "ingredients": [
            _ing(0, "cucumber", 1, "ITEM"),
            _ing(1, "rice vinegar", 3, "TABLESPOON"),
            _ing(2, "sugar", 1, "TEASPOON"),
        ],
        "steps": [_step(0, "Slice the cucumber thinly and toss with the vinegar and sugar. Rest for ten minutes.")],
    }
    out.write_bytes(_bytes(recipe))
    return out
