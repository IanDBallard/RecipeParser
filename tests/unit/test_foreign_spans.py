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
    ("1 hora y 30 minutos", 90), ("hora y media", 90), ("media hora", 30), ("2 días", 2880),
])
def test_a_time_is_read_in_every_language(text, minutes):
    assert read_time(text) == Span(minutes, minutes, None)


@pytest.mark.parametrize("text, lo, hi", [
    ("15 à 20 minuten", 15, 20), ("15 tot 20 minuten", 15, 20), ("15 bis 20 Minuten", 15, 20), ("15-20 Min.", 15, 20),
    ("20 à 25 minutes", 20, 25), ("1 bis 2 Stunden", 60, 120), ("da 10 minuti", None, None),
])
def test_a_range(text, lo, hi):
    assert (read_time(text).min, read_time(text).max) == (lo, hi)


@pytest.mark.parametrize("text, minutes, note", [
    ("45 minuten + 2 uur rijzen", 45, "plus 2 uur rijzen"), ("30 Minuten (plus Ruhezeit)", 30, "plus ruhezeit"),
    ("20 minuten, exclusief wachten", 20, "exclusief wachten"),
])
def test_what_stands_beside_a_time_stays_in_its_language(text, minutes, note):
    assert read_time(text) == Span(minutes, minutes, note)


@pytest.mark.parametrize("text", ["tot de kaas is gesmolten", "ongeveer een uur of drie", "über Nacht", "une nuit"])
def test_a_time_with_an_unknown_word_is_not_guessed(text):
    assert read_time(text) == parse_duration(text) == Span(None, None, text)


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
    assert read_servings(text).min == base and read_servings(text).note in (None, "about")


@pytest.mark.parametrize("text, base", [
    ("12 plakken", 12), ("24 koekjes", 24), ("ca. 12 stuks", 12), ("12 Stück", 12), ("20 Plätzchen", 20),
    ("8 tranches", 8), ("24 galletas", 24), ("3 potten", 3), ("2 Gläser", 2), ("ergibt 12 Stück", 12), ("8 parts", 8),
])
def test_a_counted_yield(text, base):
    assert servings_for_recipe(english_yield(text), [], [], None, GUESS).base == base



@pytest.mark.parametrize("text", [
    "1 taart", "2 broden", "1 Kuchen", "1 Brot", "1 gâteau", "1 tarte", "1 torta", "1 tarta", "1 pane",
])
def test_one_cake_is_not_one_serving(text):
    assert servings_for_recipe(english_yield(text), [], [], None, GUESS).source == "estimated"


def test_what_a_yield_counts_stays_in_its_language():
    assert read_servings("12 plakken") == Span(12, 12, "plakken")
    assert read_servings("1 taart") == Span(1, 1, "taart")
    assert read_servings("4 personen") == Span(4, 4, None)


@pytest.mark.parametrize("text", [None, "", "4", "serves 4", "4 people", "1 cake", "12 cookies", "1 pot",
                                  "about 12 servings", "6 parts", "1 9-inch pan", "4-6 persons", "1 loaf"])
def test_an_english_yield_reads_as_before(text):
    assert english_yield(text) is text
    assert read_servings(text) == parse_servings(text)
