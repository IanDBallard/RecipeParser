"""Builds tests/goldens/corpus/copy-me-that.zip, the synthetic Copy Me That export.

Written from the Copy Me That import design (Cayenne docs/superpowers/specs/2026-12-19-copy-me-that-import-design.md
§4) alone. Every recipe is invented here and every link goes to example.com. The zip is
deterministic on one platform: a fixed member order and a fixed timestamp, so a rebuild there gives
the same bytes. Across platforms `create_system`, zlib and Pillow versions can change the bytes.

    python tools/build_copy_me_that_fixture.py
"""
from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.build_golden_corpus import CORPUS, _make_hero_jpeg  # noqa: E402

FIXTURE = CORPUS / "copy-me-that.zip"
ZIP_DATE = (2026, 12, 19, 0, 0, 0)

#: The two photos the corpus carries, by member name; each is a different seed.
PHOTOS = {"images/soup.jpg": 101, "images/pie.jpg": 202}


@dataclass
class Recipe:
    name: str = ""
    link: str = ""
    photo: str = ""
    description: str = ""
    servings: str = ""
    prep: str = ""
    cook: str = ""
    ingredients: Sequence[str] = ()  # an item is "text", "#heading" or "" (a spacer)
    steps: Sequence[str] = ()  # an item is "text" or "#heading"
    notes: Sequence[str] = ()
    categories: Sequence[str] = ()
    starred: bool = False
    rating: str = ""
    raw: dict = field(default_factory=dict)


def _ingredient(item: str) -> str:
    if item == "":
        return '<li class="recipeIngredient_spacer">&nbsp;</li>'
    if item.startswith("#"):
        return f'<li class="recipeIngredient_subheader">{item[1:]}</li>'
    return f"<li>{item}</li>"


def _step(item: str) -> str:
    if item.startswith("#"):
        return f'<li class="instruction_subheader">{item[1:]}</li>'
    return f"<li>{item}</li>"


def block(r: Recipe) -> List[str]:
    """One recipe's markup. Field text is written as HTML, so entities stay as typed."""
    lines = ['<div class="recipe">']
    if r.photo:
        lines.append(f'  <img class="recipeImage" src="{r.photo}">')
    lines.append(f'  <h2 id="name">{r.name}</h2>')
    if r.link:
        lines.append(f'  <a id="original_link" href="{r.link}">{r.link}</a>')
    lines.append(f'  <div id="description">{r.description}</div>')
    lines.append(f'  <div>Serves <span id="recipeYield">{r.servings}</span></div>')
    if r.prep:
        lines.append(f'  <span meta="prepTime">{r.prep}</span>')
    if r.cook:
        lines.append(f'  <span meta="cookTime">{r.cook}</span>')
    lines.append(f'  <ul id="recipeIngredients">{"".join(_ingredient(i) for i in r.ingredients)}</ul>')
    lines.append(f'  <ol id="recipeInstructions">{"".join(_step(s) for s in r.steps)}</ol>')
    lines.append("  <ul>" + "".join(f'<li class="recipeNote">{n}</li>' for n in r.notes) + "</ul>")
    for c in r.categories:
        lines.append(f'  <span class="recipeCategory">{c}</span>')
    lines.append(f'  <div id="starred">{"&#9733;" if r.starred else ""}</div>')
    lines.append(f'  <div id="ratingValue">{r.rating}</div>')
    lines.append('  <div id="made_this"></div>')
    lines.append("</div>")
    return lines


RECIPES: List[Recipe] = [
    Recipe(  # 1: every field
        name="Roasted Tomato Soup",
        link="https://example.com/soup",
        photo="images/soup.jpg",
        description="A thick red soup for a cold night.",
        servings="6 servings",
        prep="PT15M",
        cook="about an hour",
        ingredients=["#For the soup", "1 kg ripe tomatoes", "1 onion, chopped", "", "#To finish", "2 tbsp cream"],
        steps=["#Roast", "Roast the tomatoes at 200C until soft.", "#Blend", "Blend with the onion and stock."],
        notes=["Freezes well."],
        categories=["Dinner", "Soup", "Tags:", "Dinner"],
        starred=True,
        rating="4",
    ),
    Recipe(  # 2: no photo
        name="Plain Rice", servings="4", ingredients=["1 cup rice", "2 cups water"],
        steps=["Boil the water.", "Add the rice and simmer."],
    ),
    Recipe(  # 3: the photo src names a missing member
        name="Ghost Photo Toast", photo="images/missing.jpg", ingredients=["2 slices bread"], steps=["Toast it."],
    ),
    Recipe(name="Cook's Scribble", notes=["Mix flour and water, then rest it overnight."]),  # 4: notes only
    Recipe(name="Nothing Here"),  # 5: empty, skipped
    Recipe(  # 6: no title
        photo="images/pie.jpg", ingredients=["3 apples"], steps=["Bake the apples."], rating="9",
    ),
    Recipe(  # 7: entities
        name="Cr&egrave;me Br&ucirc;l&eacute;e &amp; Friends",
        description="Grandma&#8217;s favourite &amp; ours.",
        servings="2 &amp; a half",
        ingredients=["1 cup cr&egrave;me fra&icirc;che", "3 egg yolks"],
        steps=["Whisk &amp; bake."],
        notes=["Don&#8217;t overbake."],
    ),
    Recipe(  # 8: the link Task 5's marker test relies on
        name="Linked Pancakes", link="https://example.com/recipe-details/123",
        ingredients=["1 cup flour", "1 egg"], steps=["Mix and fry."],
    ),
]


def recipes_html(recipes: Optional[Sequence[Recipe]] = None) -> bytes:
    lines = [
        "<!DOCTYPE html>", "<html>", "<head>", '<meta charset="utf-8">', "<title>Recipes</title>", "</head>", "<body>",
    ]
    for r in RECIPES if recipes is None else recipes:
        lines += block(r)
    lines += ["</body>", "</html>", ""]
    return "\n".join(lines).encode("utf-8")


def build(out: Path = FIXTURE) -> Path:
    """Write the zip: ``recipes.html`` first, then each photo, in a fixed order."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("recipes.html", ZIP_DATE), recipes_html(), zipfile.ZIP_DEFLATED)
        for name, seed in PHOTOS.items():
            zf.writestr(zipfile.ZipInfo(name, ZIP_DATE), _make_hero_jpeg(seed), zipfile.ZIP_DEFLATED)
    return out


if __name__ == "__main__":
    print(build())
