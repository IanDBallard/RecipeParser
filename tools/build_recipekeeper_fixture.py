"""Build tests/fixtures/recipekeeper-export.zip, a hand-written Recipe Keeper export.

Recipe Keeper publishes no spec for its export. The layout here is copied from
a real export, the fixture Mealie tests against
(github.com/mealie-recipes/mealie, tests/data/migrations/recipekeeper.zip):
one recipes.html plus images/<recipeId>_0.jpg. Every markup shape below was
seen in that file; none is guessed. The recipe text is written from scratch,
source links point at example.com, and the photos are generated noise, so
nothing of the real export's content is carried.

Shapes covered, and which recipe carries each:

* a photo, a linked source, every nutrition field, notes, a favourite and a
  rating, numbered directions padded with empty <p></p> (Lemon Drizzle Traybake)
* no photo, PT0S times with empty display spans, an empty yield, an empty
  collection with no <meta>, a second course as "<span>, X</span>" plus a
  <meta>, a plain-text source, no notes, no nutrition, a title with a trailing
  space (Quick Tomato Soup)
* two recipes with the same title, different ids, photos and source links,
  one with partial nutrition (Cheese Scones, twice)

Encoding is the one the real file shows, which is .NET's
WebUtility.HtmlEncode: & < > " are escaped, ' becomes &#39;, characters
U+00A0 to U+00FF become numeric references (&#188; for 1/4, &#176; for the
degree sign), and anything above U+00FF is left as raw UTF-8 (a curly
apostrophe, an em dash). Lines end in CRLF; there is no BOM. Zip entries are
dated 1980-01-01, as in the real export.

Usage:
    python tools/build_recipekeeper_fixture.py
"""
from __future__ import annotations

import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "recipekeeper-export.zip"

sys.path.insert(0, str(ROOT))
from tools.build_golden_corpus import _make_hero_jpeg  # noqa: E402

ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def rk_encode(text: str) -> str:
    """HTML-encode text the way Recipe Keeper's export does (WebUtility.HtmlEncode)."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ch == '"':
            out.append("&quot;")
        elif ch == "'":
            out.append("&#39;")
        elif 0xA0 <= code <= 0xFF:
            out.append(f"&#{code};")
        else:
            out.append(ch)
    return "".join(out)


@dataclass
class Recipe:
    recipe_id: str
    name: str
    courses: list[str]
    category: str
    collection: str
    source_text: str
    source_url: str
    yield_text: str
    prep: tuple[str, str]  # (display text, ISO 8601 duration)
    cook: tuple[str, str]
    ingredients: list[str]
    directions: list[str]  # an empty string is an empty <p></p>
    notes: list[str] = field(default_factory=list)
    # (label, display text, itemprop suffix, content)
    nutrition: list[tuple[str, str, str, str]] = field(default_factory=list)
    share_id: str = ""
    favourite: bool = False
    rating: int = 0
    photo_seed: int | None = None

    @property
    def photo(self) -> str | None:
        return None if self.photo_seed is None else f"images/{self.recipe_id}_0.jpg"


RECIPES = [
    Recipe(
        recipe_id="0b1e5c2a-7f4d-4c1e-9a3b-1d2e3f405061",
        name="Lemon Drizzle Traybake",
        courses=["Dessert"],
        category="Cake",
        collection="Weekday Bakes",
        source_text="https://example.com/lemon-drizzle-traybake/",
        source_url="https://example.com/lemon-drizzle-traybake/",
        yield_text="12 squares",
        prep=("15 mins", "PT15M"),
        cook=("35 mins", "PT35M"),
        ingredients=[
            "225 g butter, softened",
            "225 g caster sugar",
            "275 g self-raising flour",
            "4 eggs",
            "½ tsp baking powder",
            "¼ cup milk",
            "2 lemons, zested and juiced",
            "175 g granulated sugar",
        ],
        directions=[
            "1. Heat the oven to 180°C and line a 30 x 23 cm tin.",
            "",
            "",
            "2. Beat the butter, caster sugar, flour, eggs, baking powder, milk and lemon zest until smooth.",
            "",
            "",
            "3. Spread in the tin and bake for 35 minutes, until golden and springy.",
            "",
            "",
            "4. Mix the lemon juice with the granulated sugar and spoon over the cake while it’s still warm.",
        ],
        notes=["Keeps for three days in a tin."],
        nutrition=[
            ("Serving size", "1 square", "ServingSize", "1 square"),
            ("Calories", "312", "Calories", "312"),
            ("Total Fat", "16.2g", "TotalFat", "16.2"),
            ("Saturated Fat", "9.8g", "SaturatedFat", "9.8"),
            ("Cholesterol", "88mg", "Cholesterol", "88"),
            ("Sodium", "210.5mg", "Sodium", "210.5"),
            ("Total Carbohydrate", "40.1g", "TotalCarbohydrate", "40.1"),
            ("Dietary Fiber", "0.6g", "DietaryFiber", "0.6"),
            ("Sugars", "27g", "Sugars", "27"),
            ("Protein", "3.9g", "Protein", "3.9"),
        ],
        share_id="Xk3pQ9rT2vLmN8bY1cZ0aw",
        favourite=True,
        rating=4,
        photo_seed=20261211,
    ),
    Recipe(
        recipe_id="6c2d8e1f-3a4b-4d5e-8f60-718293a4b5c6",
        name="Quick Tomato Soup ",
        courses=["Lunch", "Starter"],
        category="Soup",
        collection="",
        source_text="Family notebook",
        source_url="",
        yield_text="",
        prep=("", "PT0S"),
        cook=("", "PT0S"),
        ingredients=[
            "1 tbsp olive oil",
            "1 onion, chopped",
            "2 x 400 g tins chopped tomatoes",
            "500 ml vegetable stock",
            "salt and pepper to taste",
        ],
        directions=[
            "1. Soften the onion in the oil — about 5 minutes.",
            "2. Add the tomatoes and stock, simmer for 15 minutes, then blend.",
            "3. Season and serve.",
            "",
        ],
    ),
    Recipe(
        recipe_id="9d4e7f20-1b2c-4a3d-9e5f-60718293a4b5",
        name="Cheese Scones",
        courses=["Snack"],
        category="Bread",
        collection="Weekday Bakes",
        source_text="https://example.com/cheese-scones/",
        source_url="https://example.com/cheese-scones/",
        yield_text="8",
        prep=("10 mins", "PT10M"),
        cook=("12 mins", "PT12M"),
        ingredients=[
            "225 g self-raising flour",
            "55 g butter, cubed",
            "100 g mature cheddar, grated",
            "150 ml milk",
        ],
        directions=[
            "1. Heat the oven to 220°C.",
            "2. Rub the butter into the flour, stir in most of the cheese, then the milk. Don't overwork the dough.",
            "3. Cut 8 rounds, top with the rest of the cheese and bake for 12 minutes.",
        ],
        notes=["Best eaten warm."],
        nutrition=[
            ("Calories", "205", "Calories", "205"),
            ("Total Fat", "9.5g", "TotalFat", "9.5"),
            ("Protein", "7g", "Protein", "7"),
        ],
        rating=5,
        photo_seed=20261212,
    ),
    Recipe(
        recipe_id="e1f20314-2536-4748-89ab-cdef01234567",
        name="Cheese Scones",
        courses=["Snack"],
        category="Bread",
        collection="",
        source_text="https://example.com/cheese-scones/?ref=share&utm_source=app",
        source_url="https://example.com/cheese-scones/?ref=share&utm_source=app",
        yield_text="10",
        prep=("10 mins", "PT10M"),
        cook=("15 mins", "PT15M"),
        ingredients=[
            "250 g self-raising flour",
            "60 g butter, cubed",
            "120 g red Leicester, grated",
            "½ tsp mustard powder",
            "160 ml milk",
        ],
        directions=[
            "1. Heat the oven to 200°C.",
            "2. Make the dough as usual, adding the mustard powder with the flour.",
            "3. Cut 10 rounds and bake for 15 minutes.",
        ],
        photo_seed=20261213,
    ),
]


def _recipe_html(r: Recipe) -> list[str]:
    e = rk_encode
    lines = [
        '    <div class="recipe-details">',
        f'        <meta content="{e(r.recipe_id)}" itemprop="recipeId">',
        f'        <meta content="{e(r.share_id)}" itemprop="recipeShareId">',
        f'        <meta content="{r.favourite}" itemprop="recipeIsFavourite">',
        f'        <meta content="{r.rating}" itemprop="recipeRating">',
        "        <table>",
        "            <tr>",
    ]
    if r.photo:
        lines += [
            "                <td>",
            f'                    <img src="{r.photo}" class="recipe-photo"/>',
            "                </td>",
        ]
    first, *rest = r.courses
    courses = f'<span itemprop="recipeCourse">{e(first)}</span>' + "".join(f"<span>, {e(c)}</span>" for c in rest)
    lines += [
        '                <td style="vertical-align:top">',
        f'                    <h2 itemprop="name">{e(r.name)}</h2>',
        "                    <div>",
        f"                        Courses: {courses}",
        *[f'                        <meta content="{e(c)}" itemprop="recipeCourse">' for c in rest],
        "                    </div>",
        "                    <div>",
        f"                        Categories: <span>{e(r.category)}</span>",
        f'                        <meta content="{e(r.category)}" itemprop="recipeCategory">',
        "                    </div>",
        "                    <div>",
        f"                        Collections: <span>{e(r.collection)}</span>",
    ]
    if r.collection:
        lines.append(f'                        <meta content="{e(r.collection)}" itemprop="recipeCollection">')
    source = f'<a href="{e(r.source_url)}">{e(r.source_text)}</a>' if r.source_url else e(r.source_text)
    lines += [
        "                    </div>",
        "                    <div>",
        f'                        Source: <span itemprop="recipeSource">{source}</span>',
        "                    </div>",
        "                    <div>",
        f'                        Serving size: <span itemprop="recipeYield">{e(r.yield_text)}</span>',
        "                    </div>",
        "                    <div>",
        f"                        Preparation time: <span>{e(r.prep[0])}</span>",
        f'                        <meta content="{r.prep[1]}" itemprop="prepTime">',
        "                    </div>",
        "                    <div>",
        f"                        Cooking time: <span>{e(r.cook[0])}</span>",
        f'                        <meta content="{r.cook[1]}" itemprop="cookTime">',
        "                    </div>",
        "                </td>",
        "            </tr>",
        "            <tr>",
        '                <td style="vertical-align:top;width:250px">',
        "                    <h3>Ingredients</h3>",
        '                    <div class="recipe-ingredients" itemprop="recipeIngredients">',
        *[f"                        <p>{e(i)}</p>" for i in r.ingredients],
        "</div>",
        "                </td>",
        '                <td style="vertical-align:top">',
        "                    <h3>Directions</h3>",
        '                    <div itemprop="recipeDirections">',
        *[f"                        <p>{e(d)}</p>" for d in r.directions],
        "</div>",
        "                </td>",
        "            </tr>",
        "        </table>",
    ]
    if r.notes:
        lines.append("        <h3>Notes</h3>")
    lines += [
        '        <div class="recipe-notes" itemprop="recipeNotes">',
        *[f"                        <p>{e(n)}</p>" for n in r.notes],
        "</div>",
    ]
    if r.nutrition:
        lines += ["        <h3>Nutrition</h3>", "        <div>", "            Amount per serving", "        </div>"]
        for label, display, prop, content in r.nutrition:
            lines += [
                "        <div>",
                f"            {e(label)}: {e(display)}",
                f'            <meta content="{e(content)}" itemprop="recipeNut{prop}">',
                "        </div>",
            ]
    lines.append("        <h3>Photos</h3>")
    if r.photo:
        lines.append(
            '        <div class="recipe-photos-div">'
            f'<img src="{r.photo}" class="recipe-photos" itemprop=photo0 /></div>'
        )
    lines += ["        <hr />", "    </div>", ""]
    return lines


STYLE = [
    '<style type="text/css">',
    "        html {}",
    "        body {font-family: sans-serif; font-size: 14px; line-height:1.4; color: #333; background-color: #fff}",
    "        h2, h3 {font-weight: 500; line-height: 1.1; margin-top: 20px; margin-bottom: 10px}",
    "        h2 {font-size: 24px}",
    "        h3 {font-size: 14px}",
    "        .recipe-details h2 {color: #d24400}",
    "        .recipe-details h3 {color: #d24400}",
    "        .recipe-ingredients p {margin: 0}",
    "        .recipe-notes p {margin: 0}",
    "        .recipe-photo {width: 250px; height: 250px; margin-top: 20px; object-fit: cover}",
    "        .recipe-photos-div {width: 125px; height: 125px; margin-right: 5px; margin-bottom: 5px;"
    " display: inline-block}",
    "        .recipe-photos {width: 100%; height: 100%; object-fit: contain}",
    "    </style>",
]


def recipes_html() -> bytes:
    lines = ["<!DOCTYPE html>", "<html>", "<head>", *STYLE, "</head>", "<body>", ""]
    for r in RECIPES:
        lines += _recipe_html(r)
    lines += ["</body>", "</html>", ""]
    return "\r\n".join(lines).encode("utf-8")


def build(out: Path = OUT) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("recipes.html", ZIP_DATE), recipes_html(), zipfile.ZIP_DEFLATED)
        for r in RECIPES:
            if r.photo:
                zf.writestr(zipfile.ZipInfo(r.photo, ZIP_DATE), _make_hero_jpeg(r.photo_seed), zipfile.ZIP_DEFLATED)
    return out


if __name__ == "__main__":
    print(build())
