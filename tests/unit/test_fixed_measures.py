"""Old measures of one agreed size are written in grams before a translation (core/fixed_measures.py)."""
import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.fixed_measures import restate_fixed_measures
from recipeparser.core.numbers_check import numbers_refused, read_side

LINES, STEPS = "ingredient_lines", "direction_steps"


def _line(language, text, region=None):
    return restate_fixed_measures({LINES: [text]}, language, region)[LINES][0]


@pytest.mark.parametrize("language, text, grams", [
    ("nl", "1 pond gehakt", "500 g gehakt"), ("nl", "een pond gehakt", "500 g gehakt"),
    ("nl", "Een half pond kaas", "250 g kaas"), ("nl", "half pond kaas", "250 g kaas"), ("nl", "½ pond kaas",
    "250 g kaas"),
    ("nl", "1½ pond uien", "750 g uien"), ("nl", "1 1/2 pond uien", "750 g uien"), ("nl", "1,5 pond uien",
    "750 g uien"),
    ("nl", "anderhalf pond uien", "750 g uien"), ("nl", "twee pond uien", "1000 g uien"),
    ("nl", "2 à 3 pond aardappels", "1000 à 1500 g aardappels"), ("nl", "1-2 pond uien", "500-1000 g uien"),
    ("nl", "3 ons ham", "300 g ham"), ("nl", "2 onsjes rookvlees", "200 g rookvlees"), ("nl", "2,5 ons kaas",
    "250 g kaas"),
    ("nl", "een kwart ons gist", "25 g gist"), ("nl", "een ruim pond spruiten", "ruim 500 g spruiten"),
    ("nl", "2 flinke ons ham", "2 flinke ons ham"), ("nl", "1/3 pond noten", "167 g noten"),
    ("nl", "1 pond en 2 ons meel", "500 g en 200 g meel"),
    ("nl", "1 pond (500 g) gehakt", "500 g gehakt"), ("nl", "500 gram (1 pond) gehakt", "500 gram gehakt"),
    ("de", "1 Pfund Mehl", "500 g Mehl"), ("de", "ein halbes Pfund Butter", "250 g Butter"), ("de", "2 Pfd. Mehl",
    "1000 g Mehl"),
    ("de", "1/2 Pfund Butter", "250 g Butter"), ("de", "anderthalb Pfund Spargel", "750 g Spargel"),
    ("de", "ein gutes Pfund Äpfel", "gut 500 g Äpfel"), ("de", "1 bis 2 Pfund Äpfel", "500 bis 1000 g Äpfel"),
    ("de", "zwei Pfund Kartoffeln", "1000 g Kartoffeln"),
    ("it", "2 etti di prosciutto", "200 g di prosciutto"), ("it", "un etto di burro", "100 g di burro"),
    ("it", "mezzo etto di burro", "50 g di burro"), ("it", "un etto e mezzo di speck", "150 g di speck"),
    ("it", "tre etti di farina", "300 g di farina"),
])
def test_an_amount_is_written_in_grams(language, text, grams):
    assert _line(language, text) == grams


@pytest.mark.parametrize("language, text", [
    ("nl", "een pond of twee aardappels"), ("nl", "het pond gehakt"), ("nl", "Bij ons thuis"), ("nl", "2 van ons"),
    ("nl", "Volg ons recept"), ("nl", "in 2013 ons eerste recept"), ("nl", "5 pond sterling"), ("nl", "1 pondskoek"),
    ("nl", "2 kopjes meel"), ("nl", "500 g meel"), ("nl", "1. Ons lievelingsrecept"),
    ("de", "das Pfund Mehl"), ("de", "1 Pfundstopf"), ("de", "ein Pfund oder zwei"), ("de", "1 Tasse Mehl"),
    ("it", "2 tazze di farina"), ("it", "un getto d'acqua"), ("es", "1 libra de carne"), ("en", "1 pound mince"),
    ("en", "3 ons ham"), ("und", "1 pond gehakt"),
])
def test_what_is_no_such_amount_is_left_alone(language, text):
    assert _line(language, text) == text


@pytest.mark.parametrize("language, text, grams", [
    ("fr", "1 demi-livre de beurre", "250 g de beurre"), ("de", "1 halbes Pfund Butter", "250 g Butter"),
    ("nl", "1 half pond kaas", "250 g kaas"), ("nl", "1 kwart pond kaas", "125 g kaas"),
    ("nl", "2 en een half pond uien", "1250 g uien"), ("nl", "drie en een half pond uien", "1750 g uien"),
    ("nl", "1 en 1/2 pond uien", "750 g uien"), ("de", "2 und ein halbes Pfund Mehl", "1250 g Mehl"),
    ("de", "zwei und ein halbes Pfund Mehl", "1250 g Mehl"), ("it", "1 e mezzo etto di burro", "150 g di burro"),
    ("de", "1\u20442 Pfund Mehl", "250 g Mehl"), ("nl", "2 ons en een half ei", "200 g en een half ei"),
    ("nl", "1 pond à 1,5 pond uien", "500 g à 750 g uien"), ("nl", "4 x 1,5 ons vis", "4 x 150 g vis"),
    ("nl", "2 pond (1 kg) uien", "1000 g (1 kg) uien"), ("nl", "4 uien en 1 pond gehakt", "4 uien en 500 g gehakt"),
    ("it", "2 etti e mezzo di speck", "250 g di speck"),
    ("fr", "prune et une demi-livre de beurre", "prune et 250 g de beurre"),
    ("de", "Zwiebeln fein und ein halbes Pfund Mehl", "Zwiebeln fein und 250 g Mehl"),
    ("nl", "meteen en een half pond boter", "meteen en 250 g boter"), ("it", "uno o due etti", "100 o 200 g"),
    ("it", "da uno a due etti", "da 100 a 200 g"), ("nl", "één half pond kaas", "250 g kaas"),
    ("it", "un mezzo etto di burro", "50 g di burro"), ("nl", "1 pond gehakt (500 g)", "500 g gehakt (500 g)"),
    ("nl", "1-2 pond (500-1000 g) uien", "500-1000 g (500-1000 g) uien"),
    ("nl", "1 pond half-om-half gehakt", "500 g half-om-half gehakt"),
    ("nl", "3 ons half-om-half", "300 g half-om-half"),
    ("nl", "1 pond prei (250 g schoongemaakt)", "500 g prei (250 g schoongemaakt)"),
    ("nl", "1 pond gehakt (200 g rund, 300 g varkens)", "500 g gehakt (200 g rund, 300 g varkens)"),
    ("fr", "2 livres et une demi-livre", "1000 g et 250 g"),
    ("nl", "5 uien, 1 pond gehakt", "5 uien, 500 g gehakt"), ("nl", "1 pond uien (4 stuks)", "500 g uien (4 stuks)"),
])
def test_an_amount_is_read_whole(language, text, grams):
    assert _line(language, text, "FR") == grams


@pytest.mark.parametrize("language, text", [
    ("fr", "2 demi-livres de beurre"), ("fr", "1 livre 1/2 de veau"), ("fr", "une livre et quart de veau"),
    ("it", "2 etti e 1/2 di burro"), ("it", "2 etti e mezzo limone"), ("nl", "1 pond (450 g) gehakt"),
    ("nl", "2 pond (900 gram) uien"), ("de", "1 Pfund (450 g) Mehl"), ("fr", "1 livre (454 g) de beurre"),
    ("nl", "450 g (1 pond) gehakt"), ("nl", "2 1 pond zakken"), ("fr", "mes 2 livres de cuisine"),
    ("nl", "1 pond en een half"), ("de", "1 Pfund und ein halbes"), ("de", "1 Pfund und ein Viertel"),
    ("fr", "2 livres et demi"), ("fr", "une livre et trois quarts"), ("it", "1 etto e mezza"),
    ("nl", "1 pond gehakt (450 g)"), ("nl", "1 pond (= 450 g)"), ("nl", "1 pond (± 450 g)"),
    ("nl", "1 pond (ong. 450 g)"),
    ("de", "1 Pfund TK-Erbsen (450 g)"), ("de", "1 Pfund (rund 450 g)"), ("nl", "450 g (= 1 pond)"),
    ("nl", "1-2 pond (450-900 g)"),
])
def test_an_amount_not_understood_whole_is_left_alone(language, text):
    assert _line(language, text, "FR") == text


def test_a_livre_is_half_a_kilo_only_where_the_country_says_so():
    assert _line("fr", "1 livre de beurre", "FR") == "500 g de beurre"
    assert _line("fr", "une demi-livre de beurre", "BE") == "250 g de beurre"
    assert _line("fr", "une livre et demie de veau", "FR") == "750 g de veau"
    for region in (None, "CA"):
        assert _line("fr", "1 livre de beurre", region) == "1 livre de beurre"


def test_a_livre_in_a_headnote_may_be_a_book():
    original = {LINES: ["2 livres de veau"], "description": "Tiré des deux livres de ma tante."}
    assert restate_fixed_measures(original, "fr", "FR") == {**original, LINES: ["1000 g de veau"]}


def test_a_title_is_a_name_and_other_columns_keep_their_shape():
    original = {"title": "Een pond liefde", LINES: ["1 pond ui"], STEPS: ["Bak een half pond ui."], "notes": None,
                "description": "Voor 3 ons ham."}
    assert restate_fixed_measures(original, "nl", None) == {
        "title": "Een pond liefde", LINES: ["500 g ui"], STEPS: ["Bak 250 g ui."], "notes": None,
        "description": "Voor 300 g ham."}
    assert original[LINES] == ["1 pond ui"]  # the caller's text is untouched


@pytest.mark.parametrize("language, text, right, wrong", [
    ("nl", "1 pond gehakt", "500 g mince", "1 pound mince"), ("nl", "3 ons ham", "300 g ham", "3 ounces ham"),
    ("nl", "2 à 3 pond uien", "1,000 to 1,500 g onions", "2 to 3 pounds onions"),
    ("de", "1½ Pfund Mehl", "750 g flour", "1 1/2 pounds flour"), ("it", "2 etti di burro", "200 g butter",
    "2 ounces butter"),
])
def test_the_check_then_takes_grams_and_refuses_the_english_unit(language, text, right, wrong):
    original = restate_fixed_measures({LINES: [text]}, language, None)
    src, dst = Convention(language, None), Convention("en", None)
    assert read_side(original, src) == []
    assert numbers_refused(original, {LINES: [right]}, src, dst) == []
    assert numbers_refused(original, {LINES: [wrong]}, src, dst) == [LINES]
