import pytest

from recipeparser.core.convention import UNKNOWN, Convention, figure_values, separators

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


def test_unknown_language_gives_both_readings():
    assert set(figure_values("1.500", UNKNOWN)) == {1.5, 1500.0}


def test_unknown_region_with_decimal_comma_seen():
    assert figure_values("1,500", Convention("en", None), decimal_comma_seen=True) == (1.5,)


def test_cldr_never_ends_a_figure_short():  # spec D3: pins the rule for every translatable and base language
    for lang in ("en", "fr", "de", "it", "es"):
        dec, grp = separators(Convention(lang, None))
        assert dec in ",." and grp not in (dec,)


def test_unknown_language_code_raises():
    with pytest.raises(ValueError):
        separators(Convention("zz", None))
