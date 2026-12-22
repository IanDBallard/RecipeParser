"""The numbers a text writes, by value (verbatim-ingestion design D2, D3)."""
import pytest

from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, UNKNOWN, Convention
from recipeparser.core.numbers import present_values, unmatched_numbers, written_measures, written_values

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

# The NYT Cooking page as r.jina.ai rendered it on 2026-09-25 (spec, Why).
NYT_PAGE = (
    "Spaghetti Carbonara\n"
    "Salt\n"
    "2 large eggs and 2 large yolks, room temperature\n"
    "1 ounce (about ⅓ packed cup) grated pecorino Romano, plus additional for serving\n"
    "1 ounce (about ⅓ packed cup) grated Parmesan\n"
    "Coarsely ground black pepper\n"
    "1 tablespoon olive oil\n"
    "3 ½ ounces of slab guanciale (see recipe), pancetta or bacon, "
    "sliced into pieces about ¼ inch thick by 1⅓ inch square\n"
    "12 ounces spaghetti (about ¾ box)\n"
)
VERBATIM = [
    "Salt",
    "2 large eggs and 2 large yolks, room temperature",
    "1 ounce (about 1/3 packed cup) grated pecorino Romano, plus additional for serving",
    "1 ounce (about 1/3 packed cup) grated Parmesan",
    "Coarsely ground black pepper",
    "1 tablespoon olive oil",
    (
        "3 1/2 ounces of slab guanciale (see recipe), pancetta or bacon, "
        "sliced into pieces about 1/4 inch thick by 1 1/3 inch square"
    ),
    "12 ounces spaghetti (about 3/4 box)",
]
# What the library stored (spec, Why).
REWRITTEN = [
    "Salt",
    "2 large eggs and 2 large yolks, room temperature",
    "28g grated pecorino Romano, plus additional for serving",
    "28g grated Parmesan",
    "Coarsely ground black pepper",
    "1 tablespoon olive oil",
    "99g of slab guanciale (see recipe), pancetta or bacon, sliced into pieces about 0.6cm thick by 3.4cm square",
    "340g spaghetti (about 3/4 box)",
]


def test_the_verbatim_carbonara_writes_nothing_the_page_does_not():
    assert unmatched_numbers(NYT_PAGE, VERBATIM, UNKNOWN) == []


def test_the_stored_carbonara_is_caught_by_every_converted_number():
    assert unmatched_numbers(NYT_PAGE, REWRITTEN, UNKNOWN) == ["28", "28", "99", "0.6", "3.4", "340"]


@pytest.mark.parametrize(
    "source, line",
    [
        ("1½ cups flour", "1 1/2 cups flour"),
        ("1 ½ cups flour", "1 1/2 cups flour"),
        ("3⁄4 cup milk", "3/4 cup milk"),        # U+2044 fraction slash
        ("1,5 dl grädde", "1.5 dl grädde"),       # a decimal comma
        ("2 cups flour, sifted\nwith 1 tsp salt", "2 cups flour, sifted with 1 tsp salt"),  # a PDF line wrap
        ("⅛ tsp cayenne", "1/8 tsp cayenne"),
    ],
)
def test_the_one_permitted_rewrite_and_layout_changes_pass(source, line):
    assert unmatched_numbers(source, [line], UNKNOWN) == []


def test_a_line_break_that_joins_a_number_to_a_fraction_is_not_a_rewrite():
    # Review Focus 1: whitespace collapses "Serves 4" and "½ cup" into the mixed number "4 1/2".
    assert unmatched_numbers("Serves 4\n½ cup sugar", ["1/2 cup sugar"], UNKNOWN) == []


def test_a_rounded_number_is_a_rewrite():
    assert unmatched_numbers("1 1/2 cups flour", ["1.5 cups flour"], UNKNOWN) == []  # the same value
    assert unmatched_numbers("1 1/3 cups flour", ["1.3 cups flour"], UNKNOWN) == ["1.3"]


def test_written_values_reads_fractions_and_mixed_numbers_by_value():
    assert written_values("1 ounce (about 1/3 packed cup)", _BASE) == pytest.approx([1.0, 1 / 3])
    assert written_values("3 1/2 ounces", _BASE) == pytest.approx([3.5, 3.0, 0.5])


def test_a_zero_denominator_never_matches():
    assert unmatched_numbers("1/0 cup", ["1/0 cup"], UNKNOWN) == ["1/0"]


# Old books spell their numbers; D2 checks presence by value, so a number word in the source
# states its value (Task 8 ruling). The four gutenberg-multi.epub (Apicius) recipes it came from.
@pytest.mark.parametrize(
    "source, line",
    [
        ("TAKE TWO COOKED BRAINS AND HALF A POUND\nOF MEAT", "1/2 pound of meat (ground as for forcemeat)"),
        ("A PINT OF\nWATER, THAT IS, A THIRD PART", "WATER (A pint, or 1/3 part)"),
        ("ADDING] [1] HALF AN\nOUNCE OF PEPPER", "1/2 ounce of pepper"),
        ("SPRINKLE\nHALF AN OUNCE OF PEPPER", "1/2 ounce of pepper"),
        ("A THIRD PART of the paste", "1/3 of the paste"),
        ("two thirds cup sugar", "2/3 cup sugar"),
        ("three-quarters cup milk", "3/4 cup milk"),
        ("a dozen eggs", "12 eggs"),
        ("Twenty almonds", "20 almonds"),
    ],
)
def test_a_number_the_source_spells_as_a_word_counts_by_value(source, line):
    assert unmatched_numbers(source, [line], UNKNOWN) == []


def test_a_spelled_number_still_catches_a_different_value():
    assert unmatched_numbers("half a cup", ["1/3 cup"], UNKNOWN) == ["1/3"]


@pytest.mark.parametrize("source, line", [("often", "10 often"), ("tone", "1 tone"), ("none", "1 none")])
def test_a_number_word_inside_another_word_does_not_count(source, line):
    assert unmatched_numbers(source, [line], UNKNOWN) == [line.split()[0]]


def test_written_values_reads_numerals_only():
    assert written_values("half a cup and 2 eggs", _BASE) == [2.0]


@pytest.mark.parametrize(
    "source, line",
    [
        ("half a dozen eggs", "6 eggs"),
        ("a half dozen eggs", "6 eggs"),
        ("twenty-five almonds", "25 almonds"),
        ("twenty five almonds", "25 almonds"),
        ("two hundred grams", "200g"),
    ],
)
def test_compound_number_words_count_by_value(source, line):
    assert unmatched_numbers(source, [line], UNKNOWN) == []


def test_a_or_an_alone_is_not_one():
    assert unmatched_numbers("a pinch of salt", ["1 pinch of salt"], UNKNOWN) == ["1"]


def test_an_accented_word_stays_whole():
    # "tenía" split at the "í" would yield "ten"; "crème fraîche" writes no number.
    assert unmatched_numbers("la receta tenía", ["10 x"], UNKNOWN) == ["10"]
    assert unmatched_numbers("crème fraîche", ["1 tub crème fraîche"], UNKNOWN) == ["1"]


# EPUB typesetting (final review I1): the reader's get_text(separator="\n") splits a typeset
# fraction across lines, and a faithful line must still pass.
def _epub_text(html: str) -> str:
    from bs4 import BeautifulSoup

    return BeautifulSoup(html, "html.parser").get_text(separator="\n")


def test_a_sup_sub_typeset_mixed_fraction_in_an_epub_is_the_writers():
    source = _epub_text("<p>1<sup>1</sup>&frasl;<sub>2</sub> cups flour</p>")
    assert unmatched_numbers(source, ["1 1/2 cups flour"], UNKNOWN) == []


def test_a_span_typeset_fraction_in_an_epub_is_the_writers():
    source = _epub_text("<p><span>1</span>/<span>2</span> cup milk</p>")
    assert unmatched_numbers(source, ["1/2 cup milk"], UNKNOWN) == []


def test_superscript_and_subscript_digits_read_as_digits():
    assert unmatched_numbers("¹⁄₂ cup", ["1/2 cup"], UNKNOWN) == []


def test_a_pdf_run_together_mixed_fraction_is_the_writers():
    # PDF text loses the superscript: "1¹⁄₂" arrives as "11⁄2".
    assert unmatched_numbers("11⁄2 cups", ["1 1/2 cups"], UNKNOWN) == []


def test_a_spaced_slash_still_keeps_both_numbers():
    assert unmatched_numbers("Serves 4 / 6", ["4 people", "6 people"], UNKNOWN) == []


def test_a_conversion_is_still_caught_beside_a_fraction():
    assert unmatched_numbers("1 1/2 cups flour", ["180g flour"], UNKNOWN) == ["180"]


def test_written_measures_gives_each_number_the_text_up_to_the_next():
    # Fix Roadmap F-011: REFINE reads the unit a number was written in from the text that follows it.
    assert written_measures("250g/2 cups flour", _BASE) == [(250.0, "g/"), (2.0, " cups flour")]
    assert written_measures("1½ cups (355 ml) milk", _BASE) == [
        (1.5, " cups ("), (1.0, " cups ("), (0.5, " cups ("), (355.0, " ml) milk"),
    ]


# ---------------------------------------------------------------------------
# Read under a convention (foreign-language recipes D3)
# ---------------------------------------------------------------------------




def test_english_thousand_is_a_thousand():
    assert 1000.0 in written_values("1,000 g flour", Convention("en", None))


def test_unmatched_numbers_reads_english_thousands():
    assert unmatched_numbers("Use 1000 g", ["1,000 g flour"], Convention("en", None)) == []


def test_a_verbatim_line_reads_as_its_source_when_the_source_writes_a_decimal_comma():
    source = "Ingredients: 1,250 kg Mehl. Method: add 2,5 dl Milch"
    assert unmatched_numbers(source, ["1,250 kg Mehl"], Convention("en", None)) == []


def test_without_a_region_a_decimal_comma_elsewhere_makes_three_digits_decimals():
    assert written_values("1,250 kg flour and 2,5 dl milk", Convention("en", None)) == [1.25, 2.5]
    assert written_values("1,250 kg flour", Convention("en", None)) == [1250.0]


def test_the_words_read_are_the_languages_own_or_every_languages_when_unknown(monkeypatch):
    from recipeparser.core import numbers
    from recipeparser.core.number_words import NUMBER_WORDS, LanguageWords

    stub = LanguageWords(cardinals={"eins": 1}, fractions={}, tens=frozenset(), plural_fractions=frozenset(), counts={})
    monkeypatch.setattr(numbers, "NUMBER_WORDS", {**NUMBER_WORDS, "de": stub})
    assert numbers._word_tables(_BASE) == (NUMBER_WORDS["en"],)
    assert numbers._word_tables(Convention("de", None)) == (stub,)
    assert numbers._word_tables(UNKNOWN) == tuple({**NUMBER_WORDS, "de": stub}.values())
    assert numbers._word_tables(Convention("sv", None)) == ()
    assert unmatched_numbers("eins Tasse", ["1 cup"], Convention("de", None)) == []
    assert unmatched_numbers("eins Tasse", ["1 cup"], _BASE) == ["1"]
    assert unmatched_numbers("eins Tasse", ["1 cup"], UNKNOWN) == []


def test_a_decimal_comma_reads_alike_everywhere():
    assert written_values("1,5 dl milk", _BASE) == [1.5]
    assert written_values("1,5 dl Milch", Convention("de", None)) == [1.5]


def test_a_german_group_point_is_a_thousand():
    assert written_values("1.500 g Mehl", Convention("de", None)) == [1500.0]
    assert written_measures("1.500 g Mehl", Convention("de", None)) == [(1500.0, " g Mehl")]


def test_under_english_a_space_still_parts_two_figures():
    assert written_values("Serves 4\n1 ½ cups", _BASE) == pytest.approx([4.0, 1.5, 1.0, 0.5])


def test_an_unknown_language_takes_both_readings_of_a_three_digit_group():
    assert set(written_values("1.500 g", UNKNOWN)) == {1.5, 1500.0}
    assert unmatched_numbers("1.500 g", ["1.5 g"], UNKNOWN) == []  # an unknown language reads both ways
    assert unmatched_numbers("1.500 g", ["1500 g"], UNKNOWN) == []


def test_present_values_takes_its_reader():
    assert present_values("1,000 g", _BASE, written_values) == {1000.0}
    assert present_values("1,000 g", _BASE, lambda text, conv: [2.0]) == {2.0}
