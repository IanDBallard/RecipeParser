"""A chunk's language and the convention its figures are read under (foreign-language recipes D1, D3)."""
from __future__ import annotations

from typing import Optional

import pytest

from recipeparser.core import language
from recipeparser.core.convention import Convention
from recipeparser.core.language import (
    UNDETERMINED,
    ChunkLanguage,
    chunk_convention,
    chunk_language,
    detect_language,
    parse_language_tag,
    reading_convention,
    region_from_uom,
    source_region,
)
from recipeparser.core.models import Chunk, InputType

ENGLISH_RECIPE = (
    "Preheat the oven to 180 degrees. Whisk the eggs with the sugar until pale and thick, then fold in "
    "the flour and the melted butter. Pour the batter into the lined tin and bake for forty minutes, "
    "until a skewer pushed into the middle comes out clean. Leave the cake to cool before slicing."
)


def chunk(text: str = "", stated_language: Optional[str] = None, stated_region: Optional[str] = None) -> Chunk:
    return Chunk(text=text, input_type=InputType.URL, stated_language=stated_language, stated_region=stated_region)


def test_detects_italian():
    assert detect_language("Portare a ebollizione l'acqua salata e cuocere la pasta") == "it"


def test_detects_a_whole_english_recipe():
    assert detect_language(ENGLISH_RECIPE) == "en"


def test_short_text_is_und():
    assert detect_language("2 eggs") == UNDETERMINED == "und"


def test_text_with_fewer_than_twenty_letters_is_und_whatever_the_detector_says():
    assert detect_language("Pasta al dente 2 x 3") == "und"


def test_region_from_uom():
    assert [region_from_uom(s) for s in ("US", "UK", "AU", "EU", "Imperial", None)] == [
        "US", "GB", "AU", None, None, None,
    ]


def test_a_stated_region_wins_over_the_measuring_system():
    assert source_region("CH", "US") == ("CH", "stated")
    assert source_region(None, "UK") == ("GB", "measures")
    assert source_region(None, "EU") == (None, None)
    assert source_region(None, None) == (None, None)


def test_a_stated_region_equal_to_the_measuring_systems_is_still_stated():
    assert source_region("US", "US") == ("US", "stated")


def test_the_regions_are_the_249_iso_3166_countries():
    assert len(language.ISO_REGIONS) == 249
    assert {"US", "GB", "CH", "AU", "DE", "FR", "BR", "JP"} <= language.ISO_REGIONS
    # CLDR territories that ISO 3166-1 does not assign: Sark, Kosovo, the EU, a pseudo-locale, "unknown".
    assert not language.ISO_REGIONS & {"CQ", "XK", "EU", "UN", "XA", "XB", "ZZ", "QO", "AC", "EZ"}


def test_stated_language_wins():
    assert chunk_convention(chunk(stated_language="de", stated_region="CH", text="pasta al dente"), "en") == (
        Convention("de", "CH")
    )


def test_und_reads_under_base_language():
    assert chunk_convention(chunk(text="2 eggs"), "en") == Convention("en", None)


def test_a_detected_language_reads_with_no_region():
    assert chunk_language(chunk(text=ENGLISH_RECIPE)) == ChunkLanguage("en", None)
    assert chunk_convention(chunk(text=ENGLISH_RECIPE), "de") == Convention("en", None)


def test_a_stated_language_is_not_detected_again():
    assert chunk_language(chunk(text=ENGLISH_RECIPE, stated_language="fr")) == ChunkLanguage("fr", None)


def test_und_has_no_region_even_where_the_base_language_reads():
    assert reading_convention(ChunkLanguage("und", None), "en") == Convention("en", None)


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("de-CH", ("de", "CH")),
        ("de_ch", ("de", "CH")),
        ("EN", ("en", None)),
        (" fr-FR ", ("fr", "FR")),
        ("zh-Hant-TW", ("zh", "TW")),
        ("en-u-ca-gregory", ("en", None)),  # an extension, not a region
        ("de-1996", ("de", None)),
        ("zz", (None, None)),  # two letters CLDR does not know: detection decides
        ("en-UK", ("en", "GB")),  # UK is no ISO 3166-1 code; its country is GB
        ("en_uk", ("en", "GB")),
        ("en-XX", ("en", None)),  # unassigned: states no region, though the language stands
        ("en-ZZ", ("en", None)),
        ("de-EU", ("de", None)),
        ("fr-XK", ("fr", None)),  # Kosovo has no ISO code
        ("en-Latn-XX", ("en", None)),
        ("en-Latn-GB", ("en", "GB")),
        ("ge-DE", (None, None)),
        ("es-419", ("es", None)),
        ("gsw-CH", (None, None)),  # not ISO 639-1: detection decides
        ("x-klingon", (None, None)),
        ("", (None, None)),
        (None, (None, None)),
        (42, (None, None)),
    ],
)
def test_parse_language_tag(tag, expected):
    assert parse_language_tag(tag) == expected


class _Says:
    """A detector that answers ``code`` at ``probability`` whatever the text."""

    def __init__(self, code: str, probability: float) -> None:
        self.answer = (code, probability)

    def classify(self, _text: str):
        return self.answer


@pytest.mark.parametrize("code", ["yue", "zxx", "gom", "tl"])  # not ISO 639-1, or one CLDR lacks
def test_a_detected_language_with_no_convention_is_und(monkeypatch, code):
    monkeypatch.setattr(language, "_detector", lambda: _Says(code, 0.99))
    assert detect_language(ENGLISH_RECIPE) == "und"


def test_a_confident_readable_answer_is_kept(monkeypatch):
    monkeypatch.setattr(language, "_detector", lambda: _Says("de", 0.99))
    assert detect_language(ENGLISH_RECIPE) == "de"


@pytest.mark.parametrize("stated", ["zz", "ge", "gsw"])
def test_a_stated_language_with_no_convention_lets_detection_decide(stated):
    said = chunk_language(chunk(text=ENGLISH_RECIPE, stated_language=stated, stated_region="CH"))
    assert said == ChunkLanguage("en", None)
