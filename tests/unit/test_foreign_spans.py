"""Times and yields written in the translatable languages: their numbers are read, their words are kept."""
import pytest

from recipeparser.core.durations import Span, parse_duration, parse_servings
from recipeparser.core.foreign_spans import english_yield, read_servings, read_time
from recipeparser.core.servings import servings_for_recipe

GUESS = 99  # the model's estimate, which a stated yield must beat


@pytest.mark.parametrize("text, minutes", [
    ("10 minuten", 10), ("20 min.", 20), ("1 uur", 60), ("1,5 uur", 90), ("1½ uur", 90), ("1 u 30 min", 90),
    ("1 uur en 15 minuten", 75), ("2 dagen", 2880), ("anderhalf uur", 90), ("een half uur", 30), ("halfuur", 30),
    ("drie kwartier", 45), ("een kwartier", 15), ("30 Minuten", 30), ("1 Std. 20 Min.", 80), ("2 Stunden", 120),
    ("eine halbe Stunde", 30), ("anderthalb Stunden", 90), ("1 Tag", 1440), ("1 Stunde und 10 Minuten", 70),
    ("1 heure", 60), ("1 h 30", 90), ("2 heures et demie", 150), ("une demi-heure", 30), ("1 jour", 1440),
    ("trois quarts d'heure", 45), ("30 minuti", 30), ("1 ora", 60), ("mezz'ora", 30), ("un'ora e mezza", 90),
    ("2 ore e mezza", 150), ("1 ora e 20 minuti", 80), ("1 giorno", 1440), ("45 minutos", 45), ("1 hora", 60),
    ("2 Std., 30 Min.", 150), ("1 uur, 15 minuten", 75), ("1 h 1/2", 90), ("une demi\u2011heure", 30),
    ("1 hora y media", 90), ("3 kwartier", 45), ("1 uur en 3 kwartier", 105), ("1 uur en een kwartier", 75),
    ("2 en een half uur", 150), ("2 und eine halbe Stunde", 150), ("tweeënhalf uur", 150), ("zweieinhalb Stunden", 150),
    ("1 kwartier", 15), ("1 quart d'heure", 15), ("1 Viertelstunde", 15), ("1 quarto d'ora", 15), ("1 half uur", 30),
    ("1 halbe Stunde", 30), ("1 demi-heure", 30), ("1 media hora", 30), ("2 heures 1/2", 150), ("1 ora e 1/2", 90),
    ("1 hora y 1/2", 90), ("1 hora y 3/4", 105), ("mezz\u2019ora", 30), ("un quart d\u2019heure", 15),
    ("ca. 30 Minuten", 30), ("environ 20 minutes", 20), ("1 heure et quart", 75), ("3 quarts d'heure", 45),
    ("1u30", 90), ("0,5 uur", 30), ("1 hora y 30 minutos", 90), ("hora y media", 90), ("media hora", 30), ("2 días",
    2880),
])
def test_a_time_is_read_in_every_language(text, minutes):
    assert read_time(text) == Span(minutes, minutes, None)


@pytest.mark.parametrize("text, lo, hi", [
    ("15 à 20 minuten", 15, 20), ("15 tot 20 minuten", 15, 20), ("15 bis 20 Minuten", 15, 20), ("15-20 Min.", 15, 20),
    ("20 à 25 minutes", 20, 25), ("1 bis 2 Stunden", 60, 120), ("da 10 minuti", None, None),
    ("een half uur tot 3 kwartier", 30, 45), ("de 20 à 30 minutes", 20, 30), ("da 20 a 30 minuti", 20, 30),
    ("ongeveer 20 tot 25 minuten", 20, 25), ("45 minuten tot 1 uur", 45, 60),
])
def test_a_range(text, lo, hi):
    assert (read_time(text).min, read_time(text).max) == (lo, hi)


@pytest.mark.parametrize("text, minutes, note", [
    ("45 minuten + 2 uur rijzen", 45, "plus 2 uur rijzen"), ("30 Minuten (plus Ruhezeit)", 30, "plus ruhezeit"),
    ("20 minuten, exclusief wachten", 20, "exclusief wachten"),
    ("30 Min. zzgl. Ruhezeit", 30, "plus ruhezeit"), ("1,5 uur + 1 nacht", 90, "plus 1 nacht"),
])
def test_what_stands_beside_a_time_stays_in_its_language(text, minutes, note):
    assert read_time(text) == Span(minutes, minutes, note)


@pytest.mark.parametrize("text", ["tot de kaas is gesmolten", "ongeveer een uur of drie", "über Nacht", "une nuit"])
def test_a_time_with_an_unknown_word_is_not_guessed(text):
    assert read_time(text) == parse_duration(text) == Span(None, None, text)


@pytest.mark.parametrize("text", ["20/25 minuti", "1.30 uur", "1.30 Std.", "1,30 h", "1.440 minuten",
                                  "20 et 30 minutes",
                                  "1 dreiviertel Stunde", "30 tot 20 minuten", "2 kwartier 3 uur", "5 20 minuten"])
def test_a_time_that_may_be_misread_is_left_unread(text):
    assert (read_time(text).min, read_time(text).max) == (None, None)


@pytest.mark.parametrize("text", [None, "", "10 minutes", "1 hr 30 min", "25 to 30 minutes", "45 min plus chilling",
                                  "overnight", "10 mins, plus making the sauce", "2 hours or 30 minutes", "1 day"])
def test_an_english_time_reads_as_before(text):
    assert read_time(text) == parse_duration(text)


@pytest.mark.parametrize("text, base", [
    ("4 personen", 4), ("voor 4 personen", 4), ("Voor 4 à 6 personen", 4), ("ca. 6 porties", 6), ("für 4 Personen", 4),
    ("4 Portionen", 4), ("pour 6 personnes", 6), ("per 4 persone", 4), ("dosi per 4 persone", 4), ("4 porzioni", 4),
    ("para 4 personas", 4), ("4 raciones", 4),
])
def test_a_stated_yield_beats_the_estimate(text, base):
    found = servings_for_recipe(english_yield(text), [], [], None, GUESS)
    assert (found.base, found.source) == (base, "stated")
    assert read_servings(text).min == base and read_servings(text).note in (None, "ca.")


@pytest.mark.parametrize("text, base", [
    ("12 plakken", 12), ("24 koekjes", 24), ("ca. 12 stuks", 12), ("12 Stück", 12), ("20 Plätzchen", 20),
    ("8 tranches", 8), ("24 galletas", 24), ("3 potten", 3), ("2 Gläser", 2), ("ergibt 12 Stück", 12), ("8 parts", 8),
])
def test_a_counted_yield(text, base):
    assert servings_for_recipe(english_yield(text), [], [], None, GUESS).base == base



@pytest.mark.parametrize("text", [
    "1 taart", "2 broden", "1 Kuchen", "1 Brot", "1 gâteau", "1 tarte", "1 torta", "1 tarta", "1 pane",
    "1 torta di mele", "1 tarta de queso", "1 torta da 24 cm", "1 gâteau (8 parts)", "1 tarte tatin", "für 1 Kuchen",
    "ergibt 500 g", "levert 600 gram", "rinde 750 g", "pour 75 cl", "voor 30 minuten", "pour 1 baguette",
    "für 1 Quiche", "Für 1 Auflaufform", "voor 1 bakplaat",
])
def test_one_cake_is_not_one_serving(text):
    assert servings_for_recipe(english_yield(text), [], [], None, GUESS).source == "estimated"


@pytest.mark.parametrize("text, span", [
    ("4 Portionen à 250 g", Span(4, 4, "à 250 g")), ("4 à 500 ml potten", Span(4, 4, "à 500 ml potten")),
    ("20 à 25 koekjes", Span(20, 25, "koekjes")), ("12 bis 15 Stück", Span(12, 15, "stück")),
    ("4 tot 6 grote porties", Span(4, 6, "grote")), ("voor 12 koekjes", Span(12, 12, "koekjes")),
    ("Ergibt 12 Stück", Span(12, 12, "stück")), ("ca. 24 koekjes", Span(24, 24, "ca. koekjes")),
    ("per 4/6 persone", Span(4, 6, None)), ("Personen: 4", Span(4, 4, None)),
])
def test_a_foreign_yields_span(text, span):
    assert read_servings(text) == span


@pytest.mark.parametrize("text", ["3/4 litro", "1/2 litro", "1/2 Blech", "1/2 taart", "1 1/2 Blech", "2/3 litri"])
def test_a_fraction_is_no_range(text):
    assert english_yield(text) is text and read_servings(text) == parse_servings(text)


@pytest.mark.parametrize("text, base", [
    ("1 dozijn koekjes", 12), ("2 Dutzend Plätzchen", 24), ("Aantal personen: 4", 4),
])
def test_a_dozen_and_a_label(text, base):
    assert servings_for_recipe(english_yield(text), [], [], None, GUESS).base == base


def test_a_decimal_comma_in_a_note_leaves_the_time_alone():
    assert read_time("30 (1,5 cups)").min == 30


def test_what_a_yield_counts_stays_in_its_language():
    assert read_servings("12 plakken") == Span(12, 12, "plakken")
    assert read_servings("1 taart") == Span(1, 1, "taart")
    assert read_servings("4 personen") == Span(4, 4, None)


@pytest.mark.parametrize("text", [None, "", "4", "serves 4", "4 people", "1 cake", "12 cookies", "1 pot",
                                  "about 12 servings", "6 parts", "1 9-inch pan", "6 pain au chocolat",
                                  "4 pain perdu", "12 tartes",
                                  "6 pastel de nata", "4 crostata slices", "6 panini", "24 biscotti",
                                  "ca. 24 cookies",
                                  "4-6 persons", "1 loaf"])
def test_an_english_yield_reads_as_before(text):
    assert english_yield(text) is text
    assert read_servings(text) == parse_servings(text)
