"""Build the golden corpus under tests/goldens/corpus/.

The built files are committed; this script exists so a reviewer can see exactly
how each fixture was made and rebuild it if a dependency changes.

Usage:
    python tools/build_golden_corpus.py --all          # needs network once, for Gutenberg
    python -c "import sys; sys.path.insert(0, '.'); from tools.build_golden_corpus import build_imperial_measures; build_imperial_measures()"
                                                       # one fixture, no network (any build_* works this way)
"""  # noqa: E501 - the python -c command above must stay on one line to paste into a shell
from __future__ import annotations

import argparse
import base64
import gzip
import json
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CORPUS = Path(__file__).resolve().parents[1] / "tests" / "goldens" / "corpus"

#: Project Gutenberg ebook id this corpus was built from — Apicius, "Cookery
#: and Dining in Imperial Rome". Pinned so a rebuild reproduces the exact book
#: credited in corpus/README.md instead of whatever a relevance search ranks
#: first on the day it is run. See fetch_and_trim_gutenberg() for how this was
#: originally found and why a search is kept only as a fallback.
GUTENBERG_BOOK_ID = 29728

# ---------------------------------------------------------------------------
# Hand-rebuilt sources.  Layout features only; no author, no book name; two
# recipes each.  See corpus/README.md for the provenance note these back.
# ---------------------------------------------------------------------------

DUAL_UNITS_CHAPTERS = [
    (
        "Buttermilk Scones",
        """<h1>Buttermilk Scones</h1>
<p><img src="images/scones.jpg" alt="scones"/></p>
<h2>Ingredients</h2>
<ul>
<li>2 cups/250g plain flour</li>
<li>1 tablespoon/12g baking powder</li>
<li>1/2 teaspoon/3g fine salt</li>
<li>5 tablespoons/70g cold butter, cubed</li>
<li>3/4 cup/180ml buttermilk</li>
</ul>
<h2>Method</h2>
<ol>
<li>Heat the oven to 425F. Line a tray with parchment.</li>
<li>Rub the butter into the flour, baking powder and salt until it looks like coarse crumbs.</li>
<li>Stir in the buttermilk until a shaggy dough forms. Do not overwork it.</li>
<li>Pat out to 1 inch thick, cut rounds, and bake for 12 to 14 minutes.</li>
</ol>
<p>Serves 8. Prep 15 mins. Cook 14 mins.</p>""",
    ),
    (
        "Brown Butter Shortbread",
        """<h1>Brown Butter Shortbread</h1>
<h2>Ingredients</h2>
<ul>
<li>14 tablespoons/200g butter</li>
<li>1/2 cup/100g caster sugar</li>
<li>2 cups/250g plain flour</li>
<li>1/4 teaspoon/1.5g fine salt</li>
</ul>
<p><img src="images/shortbread.jpg" alt="shortbread"/></p>
<h2>Method</h2>
<ol>
<li>Brown the butter in a pale pan until it smells of hazelnuts, then cool until thick.</li>
<li>Beat in the sugar, then the flour and salt, to a stiff paste.</li>
<li>Press into a tin, dock all over, and bake at 325F for 40 minutes.</li>
<li>Cut while warm and cool in the tin.</li>
</ol>
<p>Serves 12. Prep 20 mins. Cook 40 mins.</p>""",
    ),
]

PHASES_BAKERS_CHAPTERS = [
    (
        "Overnight Country Loaf",
        """<h1>Overnight Country Loaf</h1>
<h2>Ingredients</h2>
<p>PHASE 1 &mdash; Levain</p>
<ul>
<li>28g (1 oz) whole wheat flour</li>
<li>28g (2 tablespoons) water</li>
<li>6g (1 teaspoon) ripe starter</li>
</ul>
<p>PHASE 2 &mdash; Final Dough</p>
<ul>
<li>450g (1 lb) bread flour</li>
<li>50g (1/3 cup) whole wheat flour</li>
<li>360g (1 1/2 cups) water</li>
<li>10g (2 teaspoons) fine salt</li>
</ul>
<h2>Method</h2>
<p>PHASE 1</p>
<ol>
<li>Mix the levain ingredients and leave at room temperature for 10 hours.</li>
</ol>
<p>PHASE 2</p>
<ol>
<li>Mix the flours and water and rest for 40 minutes.</li>
<li>Add the levain and salt, then fold every 30 minutes for 3 hours.</li>
<li>Shape, retard overnight, and bake at 475F in a covered pot for 20 minutes, then 20 uncovered.</li>
</ol>
<p>Serves 10. Prep 14 hours. Cook 40 mins.</p>""",
    ),
    (
        "Baker's Percentage Table Loaf",
        """<h1>Sandwich Loaf</h1>
<h2>Ingredients</h2>
<p>Ingredient</p>
<p>Weight</p>
<p>Volume</p>
<p>Baker's %</p>
<p>Bread flour</p>
<p>500g</p>
<p>4 cups</p>
<p>100%</p>
<p>Water</p>
<p>325g</p>
<p>1 1/3 cups</p>
<p>65%</p>
<p>Salt</p>
<p>10g</p>
<p>1 3/4 tsp</p>
<p>2%</p>
<p>Instant yeast</p>
<p>7g</p>
<p>2 1/4 tsp</p>
<p>1.4%</p>
<p>Butter</p>
<p>30g</p>
<p>2 tbsp</p>
<p>6%</p>
<h2>Method</h2>
<ol>
<li>Mix everything to a smooth dough and knead for 8 minutes.</li>
<li>Prove until doubled, shape into a pan loaf, and prove again.</li>
<li>Bake at 400F for 35 minutes.</li>
</ol>
<p>Serves 12. Prep 3 hours. Cook 35 mins.</p>""",
    ),
]

SAVED_PAGE_HTML = """<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>Weeknight Tomato Soup</title>
<meta property="og:image" content="https://example.invalid/images/tomato-soup-hero.jpg"></head>
<body>
<nav><a href="/">Home</a> <a href="/recipes">Recipes</a></nav>
<article>
<h1>Weeknight Tomato Soup</h1>
<p class="meta">Serves 4 &middot; Prep 10 mins &middot; Cook 25 mins</p>
<h2>Ingredients</h2>
<ul>
<li>2 tablespoons olive oil</li>
<li>1 onion, sliced thin</li>
<li>3 cloves garlic, crushed</li>
<li>1 (28 ounce) can whole peeled tomatoes</li>
<li>2 cups vegetable stock</li>
<li>Salt and black pepper to taste</li>
</ul>
<h2>Directions</h2>
<ol>
<li>Warm the oil and soften the onion for 8 minutes without colouring it.</li>
<li>Add the garlic and cook for 1 minute more.</li>
<li>Tip in the tomatoes and stock, crushing the tomatoes with a spoon.</li>
<li>Simmer for 15 minutes, blend smooth, and season.</li>
</ol>
</article>
<footer><p><img src="https://example.invalid/static/logo.png" alt="Example Kitchen logo">
&copy; 2026 Example Kitchen</p></footer>
</body>
</html>
"""

# A 1x1 red JPEG — small, real, and enough to exercise photo_data end to end.
# Used only by build_legacy_photo(): PaprikaReader never gates photo_data by
# size, so this fixture doesn't need a bigger image to exercise that path.
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEAYABgAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q=="
)


def _make_hero_jpeg(seed: int = 20260907) -> bytes:
    """A real, deterministically-generated JPEG comfortably over
    MIN_PHOTO_BYTES (config.py, 20_000 bytes).

    EpubReader and PdfReader both skip embedded images smaller than
    MIN_PHOTO_BYTES as decorative separators (see epub.py's
    extract_all_images() and pdf.py's page image extraction) — TINY_JPEG
    above is only 160 bytes, so any fixture relying on it to exercise a real
    "hero image" marker never actually would. Random pixel noise (not a flat
    colour) is used so JPEG compression can't shrink the output back under
    the threshold; the seed is pinned so a rebuild reproduces the same bytes.
    A fixture with more than one photo passes a different seed per photo, so
    a golden can tell which photo landed on which recipe.
    """
    import random

    import fitz

    rng = random.Random(seed)
    size = 120
    samples = bytes(rng.getrandbits(8) for _ in range(size * size * 3))
    pixmap = fitz.Pixmap(fitz.csRGB, size, size, samples, False)
    return pixmap.tobytes("jpeg")


def _write_epub(path: Path, title: str, chapters, images) -> None:
    """Write a minimal but real EPUB with a genuine nav + NCX toc."""
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier(f"golden-{path.stem}")
    book.set_title(title)
    book.set_language("en")

    # Front matter the is_recipe_candidate() filter must reject.
    front = epub.EpubHtml(title="Front Matter", file_name="front.xhtml", lang="en")
    front.content = (
        "<h1>About This Collection</h1><p>These pages were rebuilt by hand to "
        "exercise a parser. They contain no attribution and no book title.</p>"
    )
    book.add_item(front)

    items = [front]
    for index, (chapter_title, html) in enumerate(chapters, start=1):
        item = epub.EpubHtml(title=chapter_title, file_name=f"chap{index}.xhtml", lang="en")
        item.content = html
        book.add_item(item)
        items.append(item)

    for name, data in images.items():
        img = epub.EpubImage()
        img.file_name = f"images/{name}"
        img.media_type = "image/jpeg"
        img.content = data
        book.add_item(img)

    book.toc = tuple(items)
    book.spine = ["nav", *items]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    epub.write_epub(str(path), book)


def build_dual_units() -> None:
    # Two different photos: tests/goldens/test_image_recovery_golden.py checks
    # each recipe gets its own, which identical bytes could never show.
    _write_epub(
        CORPUS / "dual-units.epub",
        "Dual Units",
        DUAL_UNITS_CHAPTERS,
        {"scones.jpg": _make_hero_jpeg(20260907), "shortbread.jpg": _make_hero_jpeg(20260924)},
    )


def build_phases_bakers() -> None:
    _write_epub(
        CORPUS / "phases-bakers.epub",
        "Phases And Percentages",
        PHASES_BAKERS_CHAPTERS,
        {},
    )


def build_saved_page() -> None:
    (CORPUS / "saved-page.html").write_text(SAVED_PAGE_HTML, encoding="utf-8")


def build_legacy_photo(source_text: str) -> None:
    """One legacy Paprika entry (no _cayenne_meta) carrying base64 photo_data."""
    entry = {
        "name": "Boiled Custard",
        "ingredients": source_text.split("@@INGREDIENTS@@")[1].split("@@DIRECTIONS@@")[0].strip(),
        "directions": source_text.split("@@DIRECTIONS@@")[1].strip(),
        "servings": "6",
        "prep_time": "10 mins",
        "cook_time": "20 mins",
        "notes": "",
        "categories": [],
        "source": "",
        "source_url": "",
        "photo": "custard.jpg",
        "photo_data": base64.b64encode(TINY_JPEG).decode("ascii"),
    }
    out = CORPUS / "legacy-photo.paprikarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Boiled Custard.paprikarecipe",
            gzip.compress(json.dumps(entry, ensure_ascii=False).encode("utf-8")),
        )


#: An Australian recipe whose only measurement evidence is its own text: the
#: Australian tablespoon is 20 ml, so "1 tbsp (20 ml)" names the system.
AU_MEASURES_ENTRY = {
    "name": "Lamington Slice",
    "ingredients": "\n".join([
        "2 cups (250 ml) self-raising flour",
        "1 tbsp (20 ml) caster sugar",
        "1/2 cup (125 ml) milk",
        "60 g butter, melted",
    ]),
    "directions": "Mix and bake at 180°C for 25 minutes.",
    "servings": "",
    "prep_time": "",
    "cook_time": "",
    "notes": "",
    "categories": [],
    "source": "",
    "source_url": "",
}


def build_au_measures() -> None:
    """One legacy Paprika entry (no _cayenne_meta, no photo): an Australian recipe."""
    out = CORPUS / "au-measures.paprikarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Lamington Slice.paprikarecipe",
            gzip.compress(json.dumps(AU_MEASURES_ENTRY, ensure_ascii=False).encode("utf-8")),
        )

#: A pre-metric British recipe (imperial measures spec, 2026-09-26): the common imperial measures
#: beside the older ones Cayenne reads but never writes, and a note that names the imperial pint.
IMPERIAL_MEASURES_ENTRY = {
    "name": "Imperial Measures",
    "ingredients": "\n".join([
        "1/2 pint milk",
        "1 lb plain flour",
        "2 oz butter",
        "1 fl oz brandy",
        "1 gill cream",
        "1 dessertspoon caster sugar",
        "1 teacup stock",
        "1 breakfast cup breadcrumbs",
        "1 stone potatoes",
        "2 drams saffron",
    ]),
    "directions": "Mix well and bake in a moderate oven for an hour.",
    "servings": "",
    "prep_time": "",
    "cook_time": "",
    "notes": "(1 pint = 20 fl oz)",
    "categories": [],
    "source": "",
    "source_url": "",
}


def build_imperial_measures() -> None:
    """One legacy Paprika entry (no _cayenne_meta, no photo): a pre-metric British recipe."""
    out = CORPUS / "imperial-measures.paprikarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Imperial Measures.paprikarecipe",
            gzip.compress(json.dumps(IMPERIAL_MEASURES_ENTRY, ensure_ascii=False).encode("utf-8")),
        )


#: A British recipe whose directions state temperatures every way the oven temperatures design
#: names (2026-10-12): a triple run with a fan figure and a Gas Mark, a bare oven figure, a
#: described oven, and a core temperature that is not an oven setting.
OVEN_TEMPERATURES_ENTRY = {
    "name": "Roast Pork With Apples",
    "ingredients": "\n".join([
        "1.5 kg pork loin",
        "4 apples",
        "2 tbsp olive oil",
    ]),
    "directions": "\n".join([
        "Preheat the oven to 220°C/200°C fan/gas mark 7.",
        "Roast the pork for 20 minutes, then turn the oven down to 180 and roast for an hour.",
        "Add the apples and bake in a moderate oven until soft.",
        "The pork is done when the centre reads 63°C.",
    ]),
    "servings": "6",
    "prep_time": "",
    "cook_time": "",
    "notes": "",
    "categories": [],
    "source": "",
    "source_url": "",
}


def build_oven_temperatures() -> None:
    """One legacy Paprika entry (no _cayenne_meta, no photo): temperatures in every form."""
    out = CORPUS / "oven-temperatures.paprikarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Roast Pork With Apples.paprikarecipe",
            gzip.compress(json.dumps(OVEN_TEMPERATURES_ENTRY, ensure_ascii=False).encode("utf-8")),
        )


#: Counted lines beside a weighed and a measured one (Cayenne measure facts design, 2026-11-29): a size in
#: brackets straight after the count, one on a count of one, one that says "each", and a count with none.
COUNTED_SIZES_ENTRY = {
    "name": "Counted Sizes",
    "ingredients": "\n".join([
        "2 (400 g) cans tomatoes",
        "1 (5-pound) brisket",
        "3 chicken breasts (150 g each)",
        "4 eggs",
        "1 cup flour",
        "200 g butter",
    ]),
    "directions": "\n".join([
        "Simmer the brisket and the chicken breasts in the tomatoes until tender.",
        "Rub the butter into the flour, bind with the eggs, and poach spoonfuls on top.",
    ]),
    "servings": "",
    "prep_time": "",
    "cook_time": "",
    "notes": "",
    "categories": [],
    "source": "",
    "source_url": "",
}


def build_counted_sizes() -> None:
    """One legacy Paprika entry (no _cayenne_meta, no photo): counted lines with their sizes in brackets."""
    out = CORPUS / "counted-sizes.paprikarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "Counted Sizes.paprikarecipe",
            gzip.compress(json.dumps(COUNTED_SIZES_ENTRY, ensure_ascii=False).encode("utf-8")),
        )


MELA_SAMPLE_URL = (
    "https://raw.githubusercontent.com/markmals/mela-decoder-js/"
    "edc6c5623d3a6bdd3158e7d9bb3a16ebab63c3cf/test/files/Banana%20Bread.melarecipe"
)

# Written for this corpus so that none of the clipped recipe's own prose is carried.
MELA_BANANA_BREAD_INSTRUCTIONS = (
    "Heat the oven and grease a loaf tin.\n"
    "Mash the bananas well, then stir in the melted butter, sugar and eggs.\n"
    "Fold in the dry ingredients until just combined.\n"
    "Pour the batter into the tin and bake until a skewer comes out clean. Cool before slicing."
)
MELA_BANANA_BREAD_DESCRIPTION = "A moist, simple loaf made with very ripe bananas."


def build_mela_banana_bread() -> None:
    """banana-bread.melarecipes: mela-decoder-js's MIT sample (pinned commit), zipped as a library of one.

    The recipe JSON is Mela's own, as exported, except: ``images`` is replaced (the
    original is a 1.4 MB photo) and ``instructions`` and ``text`` are rewritten by
    hand, so no clipped prose is carried.
    """
    import urllib.request

    with urllib.request.urlopen(MELA_SAMPLE_URL, timeout=30) as resp:  # noqa: S310 - fixed https URL
        recipe = json.loads(resp.read().decode("utf-8"))
    recipe["instructions"] = MELA_BANANA_BREAD_INSTRUCTIONS
    recipe["text"] = MELA_BANANA_BREAD_DESCRIPTION
    recipe["images"] = [base64.b64encode(_make_hero_jpeg(20261113)).decode("ascii")]
    out = CORPUS / "banana-bread.melarecipes"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Banana Bread.melarecipe", json.dumps(recipe, ensure_ascii=False, indent=2))


def build_text_pages(pages: list[str]) -> None:
    """A four-page PDF with a real text layer and one embedded image."""
    import re

    import fitz

    doc = fitz.open()
    for index, body in enumerate(pages[:4]):
        page = doc.new_page(width=612, height=792)
        # NOTE: each entry in `pages` is a whole trimmed Gutenberg chapter
        # (tens of thousands of characters) — far more than a single Letter
        # page can hold at fontsize 10. Two problems compound:
        #  1. PyMuPDF's insert_textbox() does not paginate: once the text
        #     overflows the box by more than a small margin it inserts
        #     *nothing at all* rather than as much as fits.
        #  2. `html_to_text()` joins text with "\n" per tag boundary, so the
        #     source is far denser in newlines than natural prose — each
        #     newline forces a fresh line in the box regardless of how much
        #     of the line's width was used, burning through the box's
        #     vertical space long before a character-count truncation alone
        #     would suggest.
        # Collapse whitespace to single spaces (turning it back into flowing
        # prose) before truncating, so a healthy amount of real text
        # reliably fits and the page keeps a genuine text layer.
        flat = re.sub(r"\s+", " ", body).strip()
        page.insert_textbox(fitz.Rect(54, 54, 558, 738), flat[:2500], fontsize=10, fontname="helv")
        if index == 1:
            page.insert_image(fitz.Rect(400, 600, 500, 700), stream=_make_hero_jpeg())
    doc.set_metadata({"title": "Text Pages", "author": "Golden Corpus"})
    doc.save(str(CORPUS / "text-pages.pdf"), garbage=4, deflate=True)
    doc.close()


def build_scanned() -> None:
    """Two rendered page images with no text layer at all."""
    import fitz

    src = fitz.open(str(CORPUS / "text-pages.pdf"))
    out = fitz.open()
    for index in range(min(2, src.page_count)):
        pixmap = src[index].get_pixmap(matrix=fitz.Matrix(1.5, 1.5))
        page = out.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(fitz.Rect(0, 0, pixmap.width, pixmap.height), stream=pixmap.tobytes("png"))
    src.close()
    out.set_metadata({"title": "Scanned", "author": "Golden Corpus"})
    out.save(str(CORPUS / "scanned.pdf"), garbage=4, deflate=True)
    out.close()


def fetch_and_trim_gutenberg() -> dict:
    """Download a public-domain Gutenberg cookbook and trim it to six chapters.

    Returns the provenance dict the README entry is written from.  The trimmed
    book's nav and NCX are regenerated by ebooklib, so the fixture still carries
    a real two-file TOC rather than a hand-written stub.
    """
    import requests
    from ebooklib import ITEM_DOCUMENT, epub

    # Pin the exact book this corpus was built from (Apicius, "Cookery and
    # Dining in Imperial Rome") so a rebuild reproduces the book credited in
    # corpus/README.md rather than whatever a relevance search ranks first
    # today. `params={"ids": ...}` is a stable, unambiguous lookup.
    #
    # NOTE on how this id was found (the one deliberate deviation from the
    # brief's verbatim script): gutendex's "topic" query param matches
    # subjects/bookshelves exactly/by substring; "topic": "cookery" returns 0
    # results against the live API (verified 2026-09-07), so the brief's
    # script would fail before ever reaching a candidate. "search" (full-text
    # relevance search) with the same literal string "cookery" returns 68
    # results led by real cookbooks, of which #29728 was picked and is now
    # pinned above. Relevance search is kept below only as a fallback for the
    # rare case the pinned id stops resolving (e.g. the book is ever pulled
    # from Project Gutenberg) — a fallback run prints a warning, because
    # taking that path means corpus/README.md's provenance row must be
    # updated to match whatever book comes back.
    index = requests.get(
        "https://gutendex.com/books",
        params={"ids": str(GUTENBERG_BOOK_ID)},
        timeout=60,
    )
    index.raise_for_status()
    results = index.json()["results"]
    if not results:
        print(
            f"WARNING: pinned Gutenberg id {GUTENBERG_BOOK_ID} no longer resolves; "
            "falling back to a relevance search. If this path is taken, "
            "corpus/README.md's gutenberg-multi.epub row MUST be updated to match "
            "the provenance printed below."
        )
        index = requests.get(
            "https://gutendex.com/books",
            params={"search": "cookery", "languages": "en"},
            timeout=60,
        )
        index.raise_for_status()
        results = index.json()["results"]

    for book_meta in results:
        url = next(
            (u for mime, u in book_meta["formats"].items()
             if mime.startswith("application/epub+zip")),
            None,
        )
        if not url:
            continue
        payload = requests.get(url, timeout=120)
        payload.raise_for_status()
        scratch = CORPUS / "_gutenberg_raw.epub"
        scratch.write_bytes(payload.content)
        source = epub.read_epub(str(scratch))
        docs = [
            i for i in source.get_items_of_type(ITEM_DOCUMENT)
            if i.get_name().endswith((".xhtml", ".html", ".htm"))
        ]
        if len(docs) < 7:
            scratch.unlink()
            continue

        trimmed = epub.EpubBook()
        trimmed.set_identifier("golden-gutenberg-multi")
        trimmed.set_title("Gutenberg Multi (trimmed)")
        trimmed.set_language("en")
        kept = []
        for order, item in enumerate(docs[:7]):
            new = epub.EpubHtml(
                title=item.get_name(),
                file_name=f"part{order}.xhtml",
                lang="en",
            )
            # NOTE: keep bytes, do not decode to str. The source Gutenberg
            # documents carry a leading `<?xml ... encoding="utf-8"?>`
            # declaration; lxml's parse_html_string refuses a Python str
            # with an encoding declaration ("Unicode strings with encoding
            # declaration are not supported"), which ebooklib's own
            # get_body_content() swallows into an empty string, later
            # surfacing as `lxml.etree.ParserError: Document is empty`
            # from write_epub()'s nav generation. Bytes parse fine.
            new.content = item.get_content()
            trimmed.add_item(new)
            kept.append(new)
        trimmed.toc = tuple(kept)
        trimmed.spine = ["nav", *kept]
        trimmed.add_item(epub.EpubNcx())
        trimmed.add_item(epub.EpubNav())
        epub.write_epub(str(CORPUS / "gutenberg-multi.epub"), trimmed)

        plain = []
        for item in kept:
            from recipeparser.utils import html_to_text

            plain.append(html_to_text(item.content))
        (CORPUS / "_gutenberg_text.txt").write_text("\n\n@@PAGE@@\n\n".join(plain), encoding="utf-8")
        scratch.unlink()
        return {
            "id": book_meta["id"],
            "title": book_meta["title"],
            "authors": ", ".join(a["name"] for a in book_meta["authors"]),
            "url": url,
        }
    raise SystemExit("No suitable Gutenberg cookbook found — widen the search and retry.")

# ── recipe-keeper.zip ────────────────────────────────────────────────────────
# A hand-written Recipe Keeper export. Recipe Keeper publishes no spec; the layout is
# copied from a real export read only to learn the format (Cayenne's Recipe Keeper import
# design, sections 3 and 4): one recipes.html plus images/<recipeId>_0.jpg. Every markup
# shape below was seen in that file; none is guessed. The recipe text is written here,
# source links point at example.com, and the photos are generated noise.
#
# Encoding is .NET's WebUtility.HtmlEncode, as the real file shows: & < > " escaped,
# ' as &#39;, U+00A0..U+00FF as numeric references, anything above U+00FF raw UTF-8.
# Lines end in CRLF here, as in the first export seen; a later real export is LF, and both read.
# No BOM; zip entries dated 1980-01-01.

RK_FIXTURE = CORPUS / "recipe-keeper.zip"

RK_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


def rk_encode(text: str) -> str:
    """HTML-encode text the way RkRecipe Keeper's export does (WebUtility.HtmlEncode)."""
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
class RkRecipe:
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
    # For the unit-test builder only: a photo src other than the export's own naming, and
    # further collections (a real export shows them in one span, "A, B", one meta each).
    photo_src: str | None = None
    more_collections: list[str] = field(default_factory=list)

    @property
    def photo(self) -> str | None:
        if self.photo_src is not None:
            return self.photo_src
        return None if self.photo_seed is None else f"images/{self.recipe_id}_0.jpg"


RK_RECIPES = [
    RkRecipe(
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
    RkRecipe(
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
    RkRecipe(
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
    RkRecipe(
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


def _rk_recipe_html(r: RkRecipe) -> list[str]:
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
        *[f'                        <meta content="{e(c)}" itemprop="recipeCategory">' for c in [r.category] if c],
        "                    </div>",
        "                    <div>",
        "                        Collections: <span>"
        + ", ".join(e(c) for c in [r.collection, *r.more_collections] if c)
        + "</span>",
    ]
    for c in [r.collection, *r.more_collections] if r.collection else r.more_collections:
        lines.append(f'                        <meta content="{e(c)}" itemprop="recipeCollection">')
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


RK_STYLE = [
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


def rk_block(r: RkRecipe) -> str:
    """One recipe's ``recipe-details`` block, CRLF-joined, as the export writes it."""
    return "\r\n".join(_rk_recipe_html(r))


def recipes_html(recipes: list[RkRecipe] | None = None) -> bytes:
    """The whole ``recipes.html`` for ``recipes`` (the corpus fixture's when None)."""
    lines = ["<!DOCTYPE html>", "<html>", "<head>", *RK_STYLE, "</head>", "<body>", ""]
    for r in RK_RECIPES if recipes is None else recipes:
        lines += _rk_recipe_html(r)
    lines += ["</body>", "</html>", ""]
    return "\r\n".join(lines).encode("utf-8")

def build_recipe_keeper(out: Path = RK_FIXTURE) -> Path:
    """recipe-keeper.zip: four recipes covering every markup shape a real export shows."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(zipfile.ZipInfo("recipes.html", RK_ZIP_DATE), recipes_html(), zipfile.ZIP_DEFLATED)
        for r in RK_RECIPES:
            if r.photo:
                info = zipfile.ZipInfo(r.photo, RK_ZIP_DATE)
                zf.writestr(info, _make_hero_jpeg(r.photo_seed), zipfile.ZIP_DEFLATED)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", help="Fetch Gutenberg, then build everything.")
    parser.add_argument("--mela", action="store_true", help="Build only banana-bread.melarecipes (needs network).")
    parser.add_argument("--recipe-keeper", action="store_true", help="Build only recipe-keeper.zip (no network).")
    parser.add_argument("--copy-me-that", action="store_true", help="Build only copy-me-that.zip (no network).")
    parser.add_argument("--crouton", action="store_true", help="Build only crouton.zip and crouton.crumb (no network).")
    args = parser.parse_args()

    CORPUS.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

    # A sibling module: this file is past the size ceiling, so the Crouton builders live apart.
    from tools.crouton_corpus import build_crouton, build_crouton_single

    if args.mela:
        build_mela_banana_bread()
        return 0
    if args.recipe_keeper:
        build_recipe_keeper()
        return 0
    if args.copy_me_that:
        from tools.build_copy_me_that_fixture import build as build_copy_me_that
        build_copy_me_that()
        return 0
    if args.crouton:
        build_crouton()
        build_crouton_single()
        return 0

    if args.all:
        provenance = fetch_and_trim_gutenberg()
        print("Gutenberg provenance for corpus/README.md:", json.dumps(provenance, indent=2))

    pages_file = CORPUS / "_gutenberg_text.txt"
    if not pages_file.exists():
        raise SystemExit("Run with --all first: text-pages.pdf is built from the Gutenberg text.")
    pages = pages_file.read_text(encoding="utf-8").split("\n\n@@PAGE@@\n\n")

    build_dual_units()
    build_phases_bakers()
    build_saved_page()
    build_text_pages(pages)
    build_scanned()
    build_legacy_photo(
        "@@INGREDIENTS@@\n1 quart milk\n4 eggs\n1/2 cup sugar\n1 teaspoon vanilla\n"
        "@@DIRECTIONS@@\nScald the milk.\nBeat the eggs and sugar together.\n"
        "Pour the hot milk over the eggs, stirring.\nCook over water until it coats a spoon.\n"
        "Cool, then stir in the vanilla."
    )
    build_au_measures()
    build_imperial_measures()
    build_oven_temperatures()
    build_counted_sizes()
    build_mela_banana_bread()
    build_recipe_keeper()
    from tools.build_copy_me_that_fixture import build as build_copy_me_that
    build_copy_me_that()
    build_crouton()
    build_crouton_single()
    pages_file.unlink()

    total = sum(p.stat().st_size for p in CORPUS.iterdir())
    print(f"corpus total: {total} bytes")
    if total >= 2 * 1024 * 1024:
        raise SystemExit(f"corpus is {total} bytes — over the 2 MB budget; trim further")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
