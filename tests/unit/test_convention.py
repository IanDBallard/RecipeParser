import pytest

from recipeparser.core.convention import (
    DEFAULT_BASE_LANGUAGE,
    UNKNOWN,
    Convention,
    close_amount,
    figure_values,
    figures,
    separators,
)
from recipeparser.core.numbers_check import TRANSLATABLE

EN, DE, CH, FR = Convention("en", None), Convention("de", None), Convention("de", "CH"), Convention("fr", None)


def test_short_group_is_decimal_everywhere():
    for c in (EN, DE, CH, FR):
        assert figure_values("1,5", c) == (1.5,)
        assert figure_values("2.25", c) == (2.25,)


def test_three_digit_group_follows_convention():
    assert figure_values("1,500", EN) == (1500.0,)
    assert figure_values("1.500", DE) == (1500.0,)
    assert figure_values("1'000.50", CH) == (1000.5,)
    assert figure_values("1 500", FR) == (1500.0,)


def test_english_space_is_not_a_group():
    assert figure_values("1 500", EN) == (1.0, 500.0)  # two figures, as NUMBER reads today


def test_space_and_apostrophe_never_decimal():
    assert figure_values("4 12", FR) == (4.0, 12.0)


@pytest.mark.parametrize(
    ("text", "amount", "conv", "expected"),
    [
        ("1 500 g farine", 1500, FR, "1500 g farine"),
        ("1\u202f500,5 g farine", 1500.5, FR, "1500,5 g farine"),
        ("1'500 g Mehl", 1500, CH, "1500 g Mehl"),
        ("1 400 g burk", 1, FR, "1 400 g burk"),  # a count and a size
        ("1 500 g farine", None, FR, "1 500 g farine"),
        ("2 boîtes de 1 500 g", 1500, FR, "2 boîtes de 1 500 g"),  # not the figure that opens the line
        ("1 500 g flour", 1500, EN, "1 500 g flour"),
        ("1.500 g Mehl", 1500, DE, "1.500 g Mehl"),
        ("farine", 1500, FR, "farine"),
    ],
)
def test_only_the_amount_that_opens_a_line_is_closed_up(text, amount, conv, expected):
    assert close_amount(text, amount, conv) == expected


def test_unknown_language_gives_both_readings():
    assert set(figure_values("1.500", UNKNOWN)) == {1.5, 1500.0}


def test_unknown_region_with_decimal_comma_seen():
    assert figure_values("1,500", Convention("en", None), decimal_comma_seen=True) == (1.5,)


_READ_GROUPS = ",." + "'\u2019" + " \u00a0\u202f"  # the comma, the point, both apostrophes, the three spaces
_REGIONAL = (Convention("de", "CH"), Convention("fr", "CA"), Convention("es", "MX"))


def test_cldr_never_ends_a_figure_short():  # spec D3: pins the rule for every translatable and base language
    languages = dict.fromkeys([*TRANSLATABLE, DEFAULT_BASE_LANGUAGE])
    for conv in [*(Convention(lang, None) for lang in languages), *_REGIONAL]:
        dec, grp = separators(conv)
        assert dec in ",." and grp != dec, conv
        assert len(grp) == 1 and grp in _READ_GROUPS, (conv, grp)


def test_unknown_language_code_raises():
    with pytest.raises(ValueError):
        separators(Convention("zz", None))


def test_later_decimal_settles_unknown_figure():
    assert figure_values("1,500.5", UNKNOWN) == (1500.5,)
    assert figure_values("1.500,5", UNKNOWN) == (1500.5,)


def test_a_three_digit_run_after_a_different_mark_is_a_decimal_fraction():
    """Under UNKNOWN, a run after a second, different mark follows a group: the second mark is the decimal."""
    assert figures("1,500.500", UNKNOWN) == ((1500.5,),)
    assert figures("1.500,500", UNKNOWN) == ((1500.5,),)
    assert figures("1.500.500", UNKNOWN) == ((1500500.0,),)


def test_figures_one_entry_per_figure():
    assert figures("1.500 2.250", UNKNOWN) == ((1500.0, 1.5), (2250.0, 2.25))
    assert figures("1 500", Convention("en", None)) == ((1.0,), (500.0,))


def test_decimal_comma_seen_does_not_override_a_comma_convention():
    assert figure_values("1.500", DE, decimal_comma_seen=True) == (1500.0,)


def test_fr_groups_with_nbsp_and_narrow_nbsp():
    assert figure_values("1\u00a0500", FR) == (1500.0,)
    assert figure_values("1\u202f500", FR) == (1500.0,)


def test_curly_apostrophe_groups_under_de_ch():
    assert figure_values("1\u2019000.50", CH) == (1000.5,)


def test_unknown_multiple_groups_read_as_groups_only():
    assert figure_values("1,500,000", UNKNOWN) == (1500000.0,)


def test_non_figure_token_raises():
    for bad in ("", "abc", "1,", ",5", "1 a"):
        with pytest.raises(ValueError):
            figure_values(bad, EN)


def test_point_or_comma_not_in_convention_reads_decimal():
    assert figure_values("1.500", FR) == (1.5,)
    assert figure_values("1,500", Convention("es", None)) == (1.5,)
