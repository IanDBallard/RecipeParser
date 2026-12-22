"""The numbers check: a translation writes the values its original writes, and no others (D3)."""
from types import MappingProxyType

import pytest

from recipeparser.core.convention import UNKNOWN, Convention, separators
from recipeparser.core.number_words import NUMBER_WORDS
from recipeparser.core.numbers_check import TRANSLATABLE, numbers_refused, read_side, translatable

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
    assert TRANSLATABLE == ("en", "fr", "de", "it", "es", "nl")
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


@pytest.mark.parametrize("lang", ["fr", "de", "it", "es", "nl"])
def test_new_language_entries(lang):
    words = NUMBER_WORDS[lang]
    assert all(w == w.lower() for w in [*words.cardinals, *words.fractions])
    assert set(range(2, 100)) <= set(words.cardinals.values())
    assert {100, 1000} <= set(words.cardinals.values())
    assert {0.5, 0.25} <= {round(v, 4) for v in words.fractions.values()}
    assert words.plural_fractions <= set(words.fractions)
    assert words.tens <= set(words.cardinals)
    assert set(words.counts.values()) <= set(range(1, 100))


@pytest.mark.parametrize("lang", sorted(NUMBER_WORDS))
def test_every_word_table_is_read_only(lang):
    words = NUMBER_WORDS[lang]
    for table in (words.cardinals, words.fractions, words.counts):
        assert isinstance(table, MappingProxyType)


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


# Fix round 1: one-word hundreds and thousands, and hundreds followed by tens.
_TWO_HUNDREDS = ["200 g flour", "200 ml milk"]


@pytest.mark.parametrize("conv, changed, same", [
    (DE, ["200 g Mehl", "dreihundert ml Milch"], ["200 g Mehl", "zweihundert ml Milch"]),
    (IT, ["200 g farina", "trecento ml latte"], ["200 g farina", "duecento ml latte"]),
    (ES, ["200 g harina", "quinientos ml leche"], ["200 g harina", "doscientos ml leche"]),
    (ES, ["200 g harina", "trescientas ml leche"], ["200 g harina", "doscientas ml leche"]),
])
def test_a_one_word_hundred_is_read(conv, changed, same):
    assert numbers_refused({IL: _TWO_HUNDREDS}, {IL: changed}, EN, conv) == [IL]
    assert numbers_refused({IL: _TWO_HUNDREDS}, {IL: same}, EN, conv) == []


@pytest.mark.parametrize("conv, words, value", [
    (DE, "hundertfünfzig", "150"), (DE, "einhundertfünfzig", "150"), (DE, "zweihundertfünfzig", "250"),
    (DE, "neunhundertneunundneunzig", "999"), (DE, "zweitausend", "2000"), (DE, "dreihunderteins", "301"),
    (IT, "centocinquanta", "150"), (IT, "duecentocinquanta", "250"), (IT, "centottanta", "180"),
    (IT, "duemila", "2000"), (IT, "novemila", "9000"),
    (ES, "doscientos cincuenta", "250"), (ES, "ciento veinte", "120"), (ES, "dos mil", "2000"),
    (ES, "mil quinientos", "1500"), (ES, "setecientos", "700"), (ES, "novecientas", "900"),
    (FR, "trois cent cinquante", "350"), (FR, "deux cents", "200"), (FR, "mille deux cents", "1200"),
    (FR, "cent vingt et un", "121"), (EN, "two hundred fifty", "250"),
])
def test_hundreds_and_thousands_read_whole(conv, words, value):
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{value} g"}, conv, EN) == []
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{int(value) + 1} g"}, conv, EN) == ["notes"]


def test_hundreds_and_tens_are_one_value_not_two():
    refused = numbers_refused({"notes": "trois cent cinquante grammes"}, {"notes": "300 and 50 grams"}, FR, EN)
    assert refused == ["notes"]


def test_mezz_ora_is_half_an_hour():
    assert numbers_refused({"notes": "cuocere mezz'ora"}, {"notes": "cook an hour"}, IT, EN) == ["notes"]
    assert numbers_refused({"notes": "cuocere mezz'ora"}, {"notes": "cook half an hour"}, IT, EN) == []


@pytest.mark.parametrize("words, value", [("zweieinhalb", "2.5"), ("dreieinhalb", "3.5"), ("neuneinhalb", "9.5")])
def test_german_and_a_half(words, value):
    assert numbers_refused({"notes": f"{words} Tassen"}, {"notes": f"{value} cups"}, DE, EN) == []
    assert numbers_refused({"notes": f"{words} Tassen"}, {"notes": f"{value[0]} cups"}, DE, EN) == ["notes"]


def test_values_are_counted_not_only_present():
    original = {IL: ["2 uova", "3 tuorli", "3 tazze"]}
    assert numbers_refused(original, {IL: ["2 eggs", "2 yolks", "3 cups"]}, IT, EN) == [IL]
    assert numbers_refused(original, {IL: ["2 eggs", "3 yolks", "3 cups"]}, IT, EN) == []
    assert numbers_refused({"notes": "2"}, {"notes": "2 2"}, IT, EN) == ["notes"]


@pytest.mark.parametrize("conv, folded, value", [
    (ES, "veintidos", "22"), (ES, "dieciseis", "16"), (FR, "zero", "0"), (DE, "funfundzwanzig", "25"),
    (DE, "zwolf", "12"), (IT, "ventitre", "23"),
])
def test_accent_folded_words_are_read(conv, folded, value):
    assert numbers_refused({"notes": f"{folded} minutes"}, {"notes": f"{value} minutes"}, conv, EN) == []


@pytest.mark.parametrize("conv, folded", [(FR, "moitie"), (DE, "halfte"), (IT, "meta")])
def test_accent_folded_fractions_are_read(conv, folded):
    assert numbers_refused({"notes": folded}, {"notes": "half"}, conv, EN) == []


@pytest.mark.parametrize("conv, words, value", [
    (FR, "soixante-dix-sept", "77"), (FR, "quatre-vingt-dix-sept", "97"), (FR, "soixante et onze", "71"),
    (FR, "quatre-vingts", "80"), (FR, "quatre-vingt-un", "81"), (FR, "nonante-neuf", "99"),
    (IT, "ventuno", "21"), (IT, "trentotto", "38"), (ES, "veintiuno", "21"), (ES, "veintiún", "21"),
])
def test_more_compounds(conv, words, value):
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{value} g"}, conv, EN) == []


# Fix round 2: punctuation ends a number; one-word thousands; the guard for a glued number the table misses.
@pytest.mark.parametrize("original, conv, translation, tconv", [
    ("pour cent, deux heures", FR, "for 102 hours", EN),
    ("four à deux cents. Vingt minutes", FR, "oven 220 minutes", EN),
    ("horno a doscientos. Veinte minutos", ES, "oven 220 minutes", EN),
    ("pour quatre, cent grammes", FR, "for 400 grams", EN),
    ("mille, deux", FR, "1002", EN),
    ("oven two hundred, twenty minutes", EN, "forno duecentoventi minuti", IT),
])
def test_punctuation_ends_a_number(original, conv, translation, tconv):
    assert numbers_refused({"notes": original}, {"notes": translation}, conv, tconv) == ["notes"]


def test_numbers_parted_by_punctuation_read_apart():
    original = {"notes": "four à deux cents. Vingt minutes"}
    assert numbers_refused(original, {"notes": "oven 200. 20 minutes"}, FR, EN) == []
    assert numbers_refused({"notes": "quatre-vingt-dix"}, {"notes": "90"}, FR, EN) == []


@pytest.mark.parametrize("conv, words, value", [
    (DE, "zweitausendfünfhundert", "2500"), (DE, "tausenddreihundert", "1300"), (DE, "eintausendeins", "1001"),
    (DE, "neuntausendneunhundertneunundneunzig", "9999"),
    (IT, "milleduecento", "1200"), (IT, "tremilacinquecento", "3500"), (IT, "duemilacentottanta", "2180"),
    (ES, "dos mil quinientos", "2500"), (ES, "mil doscientos cincuenta", "1250"),
])
def test_one_word_thousands_with_a_remainder(conv, words, value):
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{value} g"}, conv, EN) == []
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{int(value) + 1000} g"}, conv, EN) == ["notes"]


def test_a_word_to_word_thousand_change_is_refused():
    refused = numbers_refused({"notes": "zweitausendfünfhundert g"}, {"notes": "tremilacinquecento g"}, DE, IT)
    assert refused == ["notes"]
    assert numbers_refused({"notes": "milleduecento g"}, {"notes": "tausenddreihundert g"}, IT, DE) == ["notes"]
    assert numbers_refused({"notes": "milleduecento g"}, {"notes": "tausendzweihundert g"}, IT, DE) == []


@pytest.mark.parametrize("conv, original, changed", [
    (DE, "hundertundfünfzig", "hundertundsechzig"), (DE, "zehntausendzwei", "zehntausenddrei"),
    (IT, "diecimiladue", "diecimilatre"), (FR, "deuxcent", "troiscent"),
])
def test_a_glued_number_the_table_misses_refuses_its_column(conv, original, changed):
    # Read on neither side, a changed value would pass: the unread glued number refuses its column, on either side.
    ours, theirs = {"notes": f"{original} g", "title": "x"}, {"notes": f"{changed} g", "title": "x"}
    refused = numbers_refused(ours, theirs, conv, conv)
    assert refused == ["notes"]
    assert numbers_refused({"notes": f"{original} g"}, {"notes": f"{original} g"}, conv, conv) == ["notes"]
    assert numbers_refused({"notes": "g"}, {"notes": f"{original} g"}, EN, conv) == ["notes"]


@pytest.mark.parametrize("conv, text", [
    (FR, "10 centimètres, un accent"), (IT, "cotoletta alla milanese"), (ES, "suficiente agua y semillas"),
    (ES, "una familia"), (DE, "das Jahrhundert"), (IT, "millefoglie"), (ES, "milhojas"),
])
def test_a_word_holding_a_stem_but_no_number_is_not_refused(conv, text):
    assert numbers_refused({"notes": text}, {"notes": text}, conv, conv) == []


# Fix round 3: only a horizontal space joins; a hyphen joins only between two letters; "e" glues and "ue" folds.
@pytest.mark.parametrize("original, conv, translation, tconv", [
    ("Four à deux cents\nVingt minutes", FR, "Oven 220 minutes", EN),
    ("Pour cent\n\nDeux heures", FR, "For 102 hours", EN),
    ("Horno a doscientos\nVeinte minutos", ES, "Oven 220 minutes", EN),
    ("Oven two hundred\ntwenty minutes", EN, "forno duecentoventi minuti", IT),
    ("zweihundert\nzwanzig Minuten", DE, "duecentoventi minuti", IT),
    ("mille\tdeux", FR, "1002", EN),
    ("Pour cent\u2028deux heures", FR, "For 102 hours", EN),
    ("Pour cent\u2029deux heures", FR, "For 102 hours", EN),
    ("Pour cent\r\ndeux heures", FR, "For 102 hours", EN),
    ("four à deux cents - vingt minutes", FR, "oven 220 minutes", EN),
    ("four à deux cents -vingt minutes", FR, "oven 220 minutes", EN),
    ("four à deux cents- vingt minutes", FR, "oven 220 minutes", EN),
    ("Pour quatre\n- cent grammes", FR, "For 400 grams", EN),
])
def test_only_a_horizontal_space_or_a_hyphen_between_letters_joins(original, conv, translation, tconv):
    assert numbers_refused({"notes": original}, {"notes": translation}, conv, tconv) == ["notes"]
    assert numbers_refused({DS: [original]}, {DS: [translation]}, conv, tconv) == [DS]


@pytest.mark.parametrize("original, translation", [
    ("Four à deux cents\nVingt minutes", "Oven 200\n20 minutes"),
    ("deux\u00a0cent\u202fcinquante", "250"),
    ("quatre-vingt-dix", "90"),
    ("quatre\u2010vingt\u2011dix", "90"),
])
def test_a_line_break_parts_and_a_horizontal_space_joins(original, translation):
    assert numbers_refused({"notes": original}, {"notes": translation}, FR, EN) == []
    assert numbers_refused({DS: ["x", original]}, {DS: ["x", translation]}, FR, EN) == []


@pytest.mark.parametrize("conv, words, value", [
    (IT, "duemilaeuno", "2001"), (IT, "centoeuno", "101"), (IT, "milleeuno", "1001"),
    (DE, "fuenf", "5"), (DE, "zwoelf", "12"), (DE, "fuenfzig", "50"), (DE, "fuenfhundert", "500"),
    (DE, "zwoelfhundert", "1200"), (DE, "dreissig", "30"), (DE, "haelfte", "0.5"),
])
def test_italian_e_glue_and_german_transliteration(conv, words, value):
    assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{value} g"}, conv, EN) == []


def test_a_transliterated_hundred_against_an_e_glued_thousand_is_refused():
    assert numbers_refused({"notes": "fuenfhundert g"}, {"notes": "duemilaeuno g"}, DE, IT) == ["notes"]


def test_a_german_glued_one_reads_as_ein_or_eins():
    assert numbers_refused({"notes": "hundertein g"}, {"notes": "tausendein g"}, DE, DE) == ["notes"]
    for words, value in (("hundertein", "101"), ("tausendein", "1001"), ("zweitausendein", "2001")):
        assert numbers_refused({"notes": f"{words} g"}, {"notes": f"{value} g"}, DE, EN) == []


# The whole-branch review: a decimal comma under a decimal point, list items, a fraction over nought, a message.
_POINT_TARGETS = [lang for lang in TRANSLATABLE if separators(Convention(lang, None))[0] == "."]


def test_english_is_a_target_that_writes_a_decimal_point():
    assert "en" in _POINT_TARGETS


@pytest.mark.parametrize("target", _POINT_TARGETS)
@pytest.mark.parametrize("column, original, translation", [
    (IL, ["1,5 kg di farina"], ["1,5 kg flour"]),
    (DS, ["Cuocere per 1,5 ore."], ["Cook for 1,5 hours."]),
    ("notes", "Ne servono 2,25 litri.", "You need 2,25 litres."),
    ("notes", "Ne servono 1,5000 kg.", "You need 1,5000 kg."),
])
def test_a_decimal_comma_where_the_target_writes_a_point_is_refused(target, column, original, translation):
    assert numbers_refused({column: original}, {column: translation}, IT, Convention(target, None)) == [column]


@pytest.mark.parametrize("target", _POINT_TARGETS)
@pytest.mark.parametrize("original, translation", [
    ("1.500 g di farina", "1,500 g flour"), ("12.000,5 g", "12,000.5 g"), ("1.500.000 g", "1,500,000 g"),
])
def test_a_thousands_group_where_the_target_writes_a_point_is_never_refused(target, original, translation):
    assert numbers_refused({IL: [original]}, {IL: [translation]}, IT, Convention(target, None)) == []


def test_a_refused_decimal_comma_decides_no_group_elsewhere():
    """Under a decimal comma seen, "1,500" would read 1.5: it is read as the group a point-writer means."""
    original = {IL: ["1,5 g di sale"], DS: ["Cuocere per 1,5 ore."]}
    assert numbers_refused(original, {IL: ["1,500 g salt"], DS: ["Cook for 1,5 hours."]}, IT, EN) == [IL, DS]
    original = {IL: ["1.500 g di farina"], DS: ["Cuocere per 1,5 ore."]}
    assert numbers_refused(original, {IL: ["1,500 g flour"], DS: ["Cook for 1,5 hours."]}, IT, EN) == [DS]


@pytest.mark.parametrize("target", [lang for lang in TRANSLATABLE if lang not in _POINT_TARGETS])
def test_a_decimal_comma_where_the_target_writes_one_passes(target):
    assert numbers_refused({IL: ["1.5 kg flour"]}, {IL: ["1,5 kg"]}, EN, Convention(target, None)) == []


@pytest.mark.parametrize("column", [IL, DS])
@pytest.mark.parametrize("original, translation", [
    (["1 Ei", "2 Eier"], ["2 eggs", "1 egg"]),
    (["200 g Mehl", "100 g Zucker"], ["100 g flour", "200 g sugar"]),
    (["200 g Mehl", "100 g Zucker"], ["100 g sugar", "200 g flour"]),
    (["200 g Mehl", "100 g Zucker"], ["200 g flour, 100 g sugar", ""]),
])
def test_a_list_column_is_compared_item_by_item(column, original, translation):
    assert numbers_refused({column: original}, {column: translation}, DE, EN) == [column]


@pytest.mark.parametrize("column", [IL, DS])
def test_list_items_that_keep_their_values_pass(column):
    original, translation = ["1 Ei", "2 Eier", "200 g Mehl"], ["1 egg", "2 eggs", "200 g flour"]
    assert numbers_refused({column: original}, {column: translation}, DE, EN) == []


@pytest.mark.parametrize("translation", [["200 g flour"], ["200 g flour", "100 g sugar", "fine"]])
def test_a_list_of_another_length_is_refused(translation):
    assert numbers_refused({IL: ["200 g Mehl", "100 g Zucker"]}, {IL: translation}, DE, EN) == [IL]


@pytest.mark.parametrize("translation", ["200 g flour\n100 g sugar", "100 g sugar, 200 g flour"])
def test_a_list_against_a_text_is_refused(translation):
    assert numbers_refused({IL: ["200 g Mehl", "100 g Zucker"]}, {IL: translation}, DE, EN) == [IL]
    assert numbers_refused({IL: translation}, {IL: ["200 g Mehl", "100 g Zucker"]}, EN, DE) == [IL]


def test_a_text_column_is_compared_as_a_whole():
    original = "Ruhen lassen: 10 Minuten.\nBacken: 20 Minuten."
    assert numbers_refused({"notes": original}, {"notes": "Let it rest: 10 minutes.\nBake: 20 minutes."}, DE, EN) == []
    assert numbers_refused({"notes": original}, {"notes": "Let it rest: 10 minutes.\nBake: 25 minutes."}, DE, EN) \
        == ["notes"]


@pytest.mark.parametrize("figure", ["3/0", "0/0", "2 3/0"])
def test_a_fraction_over_nought_is_a_doubt_not_an_error(figure):
    assert numbers_refused({DS: [f"{figure} Tassen"]}, {DS: [f"{figure} cups"]}, DE, EN) == [DS]
    assert numbers_refused({"notes": f"{figure} Tassen"}, {"notes": "3 cups"}, DE, EN) == ["notes"]


def test_a_figure_too_long_for_a_float_is_a_doubt_not_an_error():
    huge, other = "9" * 400, "8" * 400
    assert numbers_refused({"notes": f"{huge} g"}, {"notes": f"{other} g"}, DE, EN) == ["notes"]
    assert numbers_refused({"notes": huge}, {"notes": huge}, DE, EN) == ["notes"]


def test_a_column_of_another_shape_names_its_type_and_not_its_value():
    with pytest.raises(TypeError) as raised:
        numbers_refused({"title": {"it": "zafferanone"}}, {"title": "x"}, IT, EN)
    assert "dict" in str(raised.value) and "zafferanone" not in str(raised.value)


def test_one_side_is_read_alone():
    assert read_side({IL: ["3/0 Tassen", "1 Ei"], "title": "Kuchen", "notes": None}, DE) == [IL]
    assert read_side({IL: ["200 g Mehl"], DS: ["20 Minuten backen."], "title": "Kuchen", "notes": None}, DE) == []
    with pytest.raises(TypeError):
        read_side({"title": 7}, DE)
    with pytest.raises(ValueError):
        read_side({"title": "Bolo"}, Convention("pt", None))


@pytest.mark.parametrize("conv, text", [
    (IT, "Tagliate le uova sode in mezzo."), (IT, "Aggiungete un terzo bicchiere di vino."),
    (FR, "Ajoutez un troisième œuf."), (EN, "Add the third of the eggs."), (DE, "3/0 Tassen"),
])
def test_an_original_the_check_doubts_names_its_columns_and_no_text(conv, text):
    assert read_side({"title": "Torta", DS: ["Servire.", text], "notes": text}, conv) == [DS, "notes"]
    assert numbers_refused({DS: [text]}, {DS: [text]}, conv, conv) == [DS]  # refused whatever comes back
