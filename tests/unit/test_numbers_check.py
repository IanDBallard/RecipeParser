"""The numbers check: a translation writes the values its original writes, and no others (D3)."""
import pytest

from recipeparser.core.convention import UNKNOWN, Convention
from recipeparser.core.number_words import NUMBER_WORDS
from recipeparser.core.numbers_check import TRANSLATABLE, numbers_refused, translatable

IT, EN = Convention("it", None), Convention("en", None)
FR, DE, ES = Convention("fr", None), Convention("de", None), Convention("es", None)
IL, DS = "ingredient_lines", "direction_steps"


def test_same_values_pass():
    assert numbers_refused({IL: ["1,5 kg di farina"]}, {IL: ["1.5 kg flour"]}, IT, EN) == []


def test_changed_value_refused():
    assert numbers_refused({IL: ["2 uova"]}, {IL: ["3 eggs"]}, IT, EN) == [IL]


def test_dropped_value_refused():
    assert numbers_refused({DS: ["cuocere 10 minuti"]}, {DS: ["cook"]}, IT, EN) == [DS]


def test_number_words_count():
    assert numbers_refused({"title": ["Due uova"]}, {"title": ["Two eggs"]}, IT, EN) == []


def test_untranslatable():
    assert not translatable("ja") and translatable("it")


def test_translatable_languages():
    assert TRANSLATABLE == ("en", "fr", "de", "it", "es")
    assert all(translatable(lang) for lang in TRANSLATABLE)
    assert not translatable("pt") and not translatable("und")


def test_added_value_refused():
    assert numbers_refused({IL: ["2 uova"]}, {IL: ["2 eggs", "3 yolks"]}, IT, EN) == [IL]


@pytest.mark.parametrize("conv, words", [
    (IT, "venticinque minuti"), (FR, "vingt-cinq minutes"), (DE, "fünfundzwanzig Minuten"), (ES, "veinticinco minutos"),
])
def test_compound_number_word(conv, words):
    assert numbers_refused({DS: [words]}, {DS: ["25 minutes"]}, conv, EN) == []
    assert numbers_refused({DS: [words]}, {DS: ["20 or 5 minutes"]}, conv, EN) == [DS]


def test_spaced_compounds():
    assert numbers_refused({"notes": "quatre-vingt-dix secondes"}, {"notes": "90 seconds"}, FR, EN) == []
    assert numbers_refused({"notes": "vingt et un jours"}, {"notes": "21 days"}, FR, EN) == []
    assert numbers_refused({"notes": "treinta y cinco minutos"}, {"notes": "35 minutes"}, ES, EN) == []
    assert numbers_refused({"notes": "twenty-five minutes"}, {"notes": "25 Minuten"}, EN, DE) == []


@pytest.mark.parametrize("english", ["½ litre", "1/2 litre", "half a litre", "0.5 litre"])
def test_fraction_word(english):
    assert numbers_refused({IL: ["mezzo litro di latte"]}, {IL: [english]}, IT, EN) == []


def test_cardinal_before_a_plural_fraction():
    assert numbers_refused({"notes": "tre quarti"}, {"notes": "3/4"}, IT, EN) == []
    assert numbers_refused({"notes": "drei Viertel"}, {"notes": "three quarters"}, DE, EN) == []


def test_an_article_is_not_one():
    assert numbers_refused({IL: ["un pizzico di sale"]}, {IL: ["a pinch of salt"]}, IT, EN) == []
    assert numbers_refused({IL: ["une pincée de sel"]}, {IL: ["a pinch of salt"]}, FR, EN) == []
    assert numbers_refused({IL: ["eine Prise Salz"]}, {IL: ["a pinch of salt"]}, DE, EN) == []


def test_exact_reader_does_not_over_count():
    # unmatched_numbers' reader gives a mixed number's whole and its parts; the check reads the whole alone.
    assert numbers_refused({"notes": "1 1/2 Tassen"}, {"notes": "1 cup and 1/2"}, DE, EN) == ["notes"]
    assert numbers_refused({"notes": "1 ½ Tassen"}, {"notes": "1.5 cups"}, DE, EN) == []


def test_list_and_string_columns_compared_each_by_its_own_values():
    original = {"title": "Torta", IL: ["200 g di zucchero", "3 uova"], DS: ["cuocere 40 minuti"]}
    translation = {"title": "Cake", IL: ["200 g sugar", "3 eggs"], DS: ["bake 45 minutes"]}
    assert numbers_refused(original, translation, IT, EN) == [DS]


def test_a_value_moved_to_another_column_is_refused_in_both():
    original = {IL: ["2 uova"], DS: ["cuocere"]}
    translation = {IL: ["eggs"], DS: ["cook 2"]}
    assert numbers_refused(original, translation, IT, EN) == [IL, DS]


def test_german_thousands_point_matches_english_thousands_comma():
    assert numbers_refused({IL: ["1.500 g Mehl"]}, {IL: ["1,500 g flour"]}, DE, EN) == []
    assert numbers_refused({IL: ["1.500 g Mehl"]}, {IL: ["1.5 g flour"]}, DE, EN) == [IL]


def test_mismatched_keys_raise():
    with pytest.raises(ValueError):
        numbers_refused({"title": "x", "notes": "y"}, {"title": "x"}, IT, EN)
    with pytest.raises(ValueError):
        numbers_refused({"title": "x"}, {"name": "x"}, IT, EN)


def test_unknown_language_raises():
    with pytest.raises(ValueError):
        numbers_refused({"title": "1,500"}, {"title": "1,500"}, UNKNOWN, EN)
    with pytest.raises(ValueError):
        numbers_refused({"title": "2"}, {"title": "2"}, IT, Convention("ja", None))


def test_a_value_of_another_type_raises():
    with pytest.raises(TypeError):
        numbers_refused({"title": 2}, {"title": "2"}, IT, EN)
    with pytest.raises(TypeError):
        numbers_refused({IL: ["2", 3]}, {IL: ["2", "3"]}, IT, EN)


@pytest.mark.parametrize("lang", ["fr", "de", "it", "es"])
def test_new_language_entries(lang):
    words = NUMBER_WORDS[lang]
    assert all(w == w.lower() for w in [*words.cardinals, *words.fractions])
    assert set(range(2, 100)) <= set(words.cardinals.values())
    assert {100, 1000} <= set(words.cardinals.values())
    assert {0.5, 0.25} <= {round(v, 4) for v in words.fractions.values()}
    assert words.plural_fractions <= set(words.fractions)
    assert words.tens <= set(words.cardinals)
    assert set(words.counts.values()) <= set(range(1, 100))


@pytest.mark.parametrize("empty", [None, "", []])
@pytest.mark.parametrize("other", [None, "", []])
def test_null_empty_string_and_empty_list_write_no_values_alike(empty, other):
    assert numbers_refused({"notes": empty, "title": "2 uova"}, {"notes": other, "title": "2 eggs"}, IT, EN) == []


@pytest.mark.parametrize("empty", [None, "", []])
def test_an_empty_column_against_figures_is_refused_either_way(empty):
    assert numbers_refused({"notes": empty}, {"notes": "bake 20 minutes"}, IT, EN) == ["notes"]
    assert numbers_refused({"notes": "cuocere 20 minuti"}, {"notes": empty}, IT, EN) == ["notes"]


def test_a_missing_key_still_raises_beside_a_null_column():
    with pytest.raises(ValueError):
        numbers_refused({"notes": None, "title": "x"}, {"title": "x"}, IT, EN)
