"""
The numbers check over its corpus (numbers_corpus.py), and each rule that reads a phrase as something other than its
number word: every rule stands beside a real value, in the same or a neighbouring phrase, that must still be caught.
"""
import re
from typing import Any, Dict, Iterator, List, Tuple

import pytest

from recipeparser.core.convention import Convention
from recipeparser.core.number_words import EXACT_WORDS, NUMBER_WORDS
from recipeparser.core.numbers import unmatched_numbers
from recipeparser.core.numbers_check import _fold, _lexicon, _Line, numbers_refused, read_side
from tests.unit.numbers_corpus import CORPUS, LINES, STEPS, CorpusRecipe

CONV = {lang: Convention(lang, None) for lang in ("en", "fr", "de", "it", "es", "nl")}
_IDS = [recipe.title[1] for recipe in CORPUS]


def _refused(lang: str, original: str, translation: str, column: str = STEPS, to: str = "en") -> bool:
    return numbers_refused({column: [original]}, {column: [translation]}, CONV[lang], CONV[to]) == [column]


# ── the corpus ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_the_corpus_is_the_size_the_design_asks_for():
    for lang in ("it", "fr", "de", "es", "nl"):
        assert sum(recipe.language == lang for recipe in CORPUS) >= 3
    assert all(len(recipe.bad) >= 4 for recipe in CORPUS)


@pytest.mark.parametrize("recipe", CORPUS, ids=_IDS)
def test_a_faithful_translation_passes_either_way(recipe: CorpusRecipe):
    original, translation = recipe.side(0), recipe.side(1)
    assert numbers_refused(original, translation, CONV[recipe.language], CONV["en"]) == []
    assert numbers_refused(translation, original, CONV["en"], CONV[recipe.language]) == []


@pytest.mark.parametrize("recipe, bad", [
    pytest.param(recipe, bad, id=f"{recipe.title[1]}: {bad.what}: {bad.new}") for recipe in CORPUS for bad in recipe.bad
])
def test_a_corrupted_translation_is_refused(recipe: CorpusRecipe, bad):
    refused = numbers_refused(recipe.side(0), recipe.corrupted(bad), CONV[recipe.language], CONV["en"])
    assert refused == [bad.column]


_ENGLISH_NUMBERS = sorted(
    {w for w in NUMBER_WORDS["en"].cardinals} | {"half", "quarter", "quarters", "third", "halve", "halved", "quartered",
                                                 "twice", "both", "halves", "halfway"}, key=len, reverse=True)
_WRITTEN = re.compile(rf"\d+|\b(?:{'|'.join(_ENGLISH_NUMBERS)})\b", re.IGNORECASE)
#: "one" of these says how, not how many: the check reads none, so losing it is no lost amount.
_NO_COUNT = ("one at a time", "one by one", "one side")
#: A lone one dropped that leaves the same amount: an article is not read as one, and "cup and a half" still is 1 1/2.
_SAME_AMOUNT = {" clove of garlic", " egg", " bunch of soup vegetables", " small bunch of celery",
                " cup and a half of sugar"}


def _mutations(text: str) -> Iterator[str]:
    """``text`` with each number it writes changed, and with each dropped."""
    for match in _WRITTEN.finditer(text):
        before, number, after = text[:match.start()], match.group(0), text[match.end():]
        yield before + (str(int(number) + 1) if number.isdigit() else "seventeen") + after
        if not (number + after).startswith(_NO_COUNT) and not before.endswith("one by "):
            yield before + after


def _pairs(recipe: CorpusRecipe) -> Iterator[Tuple[str, Any, Any]]:
    original, translation = recipe.side(0), recipe.side(1)
    for column, value in original.items():
        if isinstance(value, list):
            yield from ((column, [a], [b]) for a, b in zip(value, translation[column]))
        else:
            yield column, value, translation[column]


@pytest.mark.parametrize("recipe", CORPUS, ids=_IDS)
def test_no_number_of_the_corpus_can_change_or_go_unseen(recipe: CorpusRecipe):
    passed: List[Tuple[Any, str]] = []
    for column, original, translation in _pairs(recipe):
        for changed in _mutations(translation[0] if isinstance(translation, list) else translation):
            if changed in _SAME_AMOUNT and original != ["1 œuf"]:
                continue
            ours: Dict[str, Any] = {column: original}
            theirs = {column: [changed] if isinstance(translation, list) else changed}
            if not numbers_refused(ours, theirs, CONV[recipe.language], CONV["en"]):
                passed.append((original, changed))
    assert passed == []


# ── each rule, beside the value it must not hide ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang, phrase, translation, value, dropped", [
    # Heat, size and place: "medio" the adjective, and "medio" the half of what follows.
    ("es", "Dora a fuego medio.", "Brown over medium heat.",
     "Pon al fuego medio litro de agua.", "Put water on the heat."),
    ("es", "Dora a fuego medio 10 minutos.", "Brown over medium heat for 10 minutes.",
     "Dora a fuego medio 10 minutos.", "Brown over medium heat."),
    ("es", "Baja el fuego a medio y tapa.", "Lower the heat to medium and cover.",
     "Lleva al fuego a medio kilo de setas.", "Put mushrooms on the heat."),
    ("es", "Horno a temperatura media.", "Oven at a medium temperature.",
     "Hornea a temperatura media media hora.", "Bake at a medium temperature."),
    ("es", "Con el horno medio.", "With a medium oven.", "Asa en el horno media hora.", "Roast in the oven."),
    ("es", "Patatas de tamaño medio peladas.", "Medium potatoes, peeled.",
     "Patatas de tamaño medio, medio kilo.", "Medium potatoes."),
    ("es", "Llama medio-alta.", "Medium-high flame.", "Medio alioli.", "Aioli."),
    ("es", "Cuece a medio fuego.", "Cook over medium heat.", "Cuece medio pollo.", "Cook the chicken."),
    ("es", "Pon la olla en medio de la mesa.", "Put the pot in the middle of the table.",
     "Disuelve en medio vaso de agua.", "Dissolve in a glass of water."),
    ("es", "En la bandeja del medio.", "On the middle shelf.", "El zumo del medio limón.", "The juice of the lemon."),
    ("it", "Un uovo in mezzo alla farina.", "An egg in the middle of the flour.",
     "Sciogliere in mezzo litro d'acqua.", "Dissolve in a litre of water."),
    ("it", "Fate un buco nel mezzo.", "Make a hole in the middle.",
     "Versate nel mezzo litro d'acqua.", "Pour into the water."),
    ("it", "Sul ripiano di mezzo.", "On the middle shelf.", "Il succo di mezzo limone.", "The juice of a lemon."),
    ("it", "Caciotta di mezza stagionatura.", "Semi-mature caciotta.", "Mezza caciotta.", "Caciotta."),
    # Names and products.
    ("fr", "Beurre demi-sel.", "Salted butter.", "Une demi-tasse de sel.", "A cup of salt."),
    ("fr", "Lait demi-écrémé.", "Semi-skimmed milk.", "Un demi-litre de lait.", "A litre of milk."),
    ("fr", "Quatre-quarts.", "Pound cake.", "Coupez en quatre quarts.", "Cut the cake."),
    ("fr", "Quatre quarts moelleux.", "Moist pound cake.", "Quatre œufs moelleux.", "Soft eggs."),
    ("fr", "Du quatre-épices.", "Some four-spice.", "Mélangez les quatre épices.", "Mix the spices."),
    ("fr", "Mille-feuille.", "Millefeuille.", "Mille grammes de pâte.", "Pastry."),
    ("fr", "Mille-feuille.", "Millefeuille.", "Mille feuilles de brick.", "Brick pastry sheets."),
    ("fr", "Le goûter, un quatre-heures.", "A teatime snack.", "Cuire quatre heures.", "Cook for hours."),
    ("fr", "Prenez un livre.", "Take a book.", "Prenez une livre de beurre.", "Take butter."),
    ("fr", "Avec un couteau neuf.", "With a new knife.", "Au four neuf minutes.", "In the oven for minutes."),
    ("fr", "Avec un couteau neuf.", "With a new knife.", "Avec neuf couteaux.", "With knives."),
    ("de", "Dreikönigskuchen.", "Three Kings' Cake.", "Drei Kuchen.", "Cakes."),
    ("es", "Dos medias lunas.", "Two half-moons.", "Media lata.", "A tin."),
    ("es", "Tomar a media tarde.", "Eat in the afternoon.", "Tomar media tarta.", "Eat the tart."),
    ("es", "A temperatura de cuarto.", "At room temperature.", "Un cuarto de tarta.", "A tart."),
    ("es", "Mil hojas.", "Cream pastry.", "Mil hojas de papel.", "Sheets of paper."),
    # Verbs spelled as a number.
    ("it", "Se sei di fretta, compralo.", "If you are in a hurry, buy it.",
     "Se sei persone, dividi.", "If people, divide."),
    ("de", "Geben Sie acht, dass es nicht kocht.", "Take care that it does not boil.",
     "Geben Sie acht Eier dazu.", "Add eggs."),
    ("de", "Das muss man in acht nehmen.", "Take care with it.", "In acht Stücke schneiden.", "Cut into pieces."),
    # A manner, not a count.
    ("es", "Añade los huevos de uno en uno.", "Add the eggs one at a time.",
     "Añade los huevos de dos en dos.", "Add the eggs one at a time."),
    ("it", "Uno alla volta.", "One at a time.", "Due alla volta.", "One at a time."),
    ("fr", "D'un côté.", "On one side.", "De trois côtés.", "On one side."),
    ("de", "Eins nach dem anderen.", "One after the other.", "Zwei nach dem anderen.", "One after the other."),
    ("es", "Unos 120 g cada uno.", "About 120 g each.", "Diez de cada uno.", "Some of each."),
    ("fr", "Du chocolat à 70 pour cent.", "70% chocolate.", "Comptez 2 kg pour cent personnes.", "Allow 2 kg."),
    ("fr", "Du chocolat à 70 pour cent.", "70% chocolate.", "Comptez 2 pour cent invités.", "Allow 2 per guest."),
    ("it", "Fino al doppio del volume.", "Until doubled in volume.", "Il doppio di farina.", "The flour."),
])
def test_a_phrase_that_writes_no_number_hides_none(lang, phrase, translation, value, dropped):
    assert not _refused(lang, phrase, translation)
    assert _refused(lang, value, dropped)


@pytest.mark.parametrize("lang, original, faithful, changed", [
    # A whole and its part.
    ("it", "Due ore e mezza.", ["2 1/2 hours", "2½ hours", "two and a half hours", "two hours and a half"],
     ["2 hours", "half an hour", "2 hours, then half an hour"]),
    ("it", "Un'ora e mezza.", ["An hour and a half", "1.5 hours", "one and a half hours"],
     ["Half an hour", "An hour", "2 1/2 hours"]),
    ("it", "Un'ora e un quarto.", ["An hour and a quarter", "1 1/4 hours"], ["A quarter of an hour", "An hour"]),
    ("it", "Una cipolla e mezza.", ["An onion and a half", "1 1/2 onions"], ["Half an onion", "An onion"]),
    ("it", "Una cipolla e mezza tritata.", ["1 1/2 onions, chopped"], ["Half an onion, chopped"]),
    ("fr", "Deux heures et demie.", ["2 1/2 hours", "two and a half hours"], ["2 hours", "3 hours"]),
    ("fr", "Une heure et quart.", ["1 1/4 hours"], ["A quarter of an hour"]),
    ("fr", "2 cuillères à café et demie.", ["2 1/2 teaspoons"], ["2 teaspoons", "2 teaspoons and 1/2"]),
    ("de", "Zwei einhalb Tassen.", ["2 1/2 cups"], ["2 cups"]),
    ("de", "Zwei und eine halbe Tasse.", ["2 1/2 cups"], ["2 cups", "half a cup"]),
    ("es", "Taza y media.", ["1 1/2 cups", "A cup and a half"], ["Half a cup", "A cup"]),
    ("es", "1 y 1/2 tazas.", ["1 1/2 cups"], ["1 cup", "1/2 cup"]),
    ("es", "1 taza y 1/2 de leche.", ["1 1/2 cups milk"], ["1 cup milk"]),
    ("es", "Hora y cuarto.", ["1 1/4 hours"], ["A quarter of an hour"]),
    # ... and a half that opens the next food.
    ("it", "Due uova e mezza cipolla.", ["Two eggs and half an onion"], ["2 1/2 eggs and an onion", "Two eggs, onion"]),
    ("it", "Un uovo e mezzo limone.", ["An egg and half a lemon"], ["1 1/2 eggs and a lemon", "An egg and a lemon"]),
    ("it", "200 g e mezza cipolla.", ["200 g and half an onion"], ["200.5 g onion"]),
    ("fr", "2 œufs et demi-citron.", ["2 eggs and half a lemon"], ["2 1/2 eggs, lemon"]),
    ("de", "Zwei Eier und eine halbe Zwiebel.", ["Two eggs and half an onion"], ["2 1/2 eggs, onion"]),
    ("es", "Un huevo y media taza de leche.", ["An egg and half a cup of milk"], ["1 1/2 cups of milk, an egg"]),
    ("es", "2 huevos y media docena de fresas.", ["2 eggs and half a dozen strawberries"], ["2 1/2 dozen, eggs"]),
    # Groups.
    ("it", "Una dozzina di uova.", ["A dozen eggs", "12 eggs"], ["Some eggs", "Ten eggs", "Half a dozen eggs"]),
    ("it", "Due dozzine di vongole.", ["Two dozen clams", "2 dozen clams"], ["A dozen clams", "Two clams"]),
    ("fr", "Une demi-douzaine.", ["Half a dozen"], ["A dozen", "Half"]),
    ("fr", "Une dizaine de minutes.", ["About ten minutes"], ["A few minutes", "About twelve minutes"]),
    ("de", "Ein halbes Dutzend Eier.", ["Half a dozen eggs", "6 eggs"], ["A dozen eggs", "Half an egg"]),
    ("es", "Media docena.", ["Half a dozen"], ["A dozen", "Half"]),
    ("es", "Docena y media de huevos.", ["A dozen and a half eggs", "18 eggs"],
     ["A dozen and half an egg", "Half a dozen eggs", "A dozen eggs"]),
    ("it", "Due dozzine e mezza.", ["Two and a half dozen", "Two dozen and a half"], ["Two dozen", "24 and 1/2"]),
    ("it", "Una dozzina e mezzo limone.", ["A dozen and half a lemon"], ["A dozen and a half lemons", "A dozen"]),
    # Cuts.
    ("fr", "Coupez-les en deux.", ["Cut them in half", "Halve them", "Cut them in two"],
     ["Cut them", "Quarter them", "Cut them into thirds"]),
    ("fr", "Coupez 2 citrons en 2.", ["Halve 2 lemons", "Cut 2 lemons in half"],
     ["Cut 1/2 lemon in two", "Cut 2 lemons"]),
    ("it", "Dividete in quattro parti uguali.", ["Divide into four equal parts", "Divide into quarters"],
     ["Divide into three equal parts", "Divide in half", "Divide up"]),
    ("de", "In vier Teile schneiden.", ["Cut into quarters", "Cut into 4 pieces"], ["Halve", "Cut into pieces"]),
    ("de", "Die Zwiebeln halbieren.", ["Halve the onions", "Cut the onions in half"], ["Quarter the onions", "Cut up"]),
    ("es", "Córtalos por la mitad.", ["Cut them in half", "Halve them"], ["Cut them", "Quarter them"]),
    ("it", "In 4 ciotole.", ["Into 4 bowls"], ["Into bowls", "Into 1/4 bowls"]),
    ("it", "In due ore.", ["In two hours"], ["In half an hour", "In 1/2 hours"]),
    ("it", "In tre quarti d'ora.", ["In three quarters of an hour"], ["In a third of an hour", "In an hour"]),
    ("de", "In 2-3 Teile schneiden.", ["Cut into 2-3 pieces"], ["Cut into 2 pieces", "Halve"]),
    ("de", "In drei Portionen unterrühren.", ["Stir in in three batches"], ["Stir in in two batches"]),
    ("it", "Mezza cipolla.", ["Half an onion", "1 half onion"], ["1 halved onion", "1 onion", "1 quartered onion"]),
    # An article that counts a unit, or opens a range, is one.
    ("it", "Cuocere un'ora.", ["Cook for an hour", "Cook for 1 hour", "Cook for one hour"],
     ["Cook", "Cook for 2 hours"]),
    ("de", "Eine gute Stunde.", ["A good hour"], ["Two hours", "A while"]),
    ("fr", "Encore une heure.", ["Another hour"], ["Another 2 hours", "A bit more"]),
    ("it", "Una o due cipolle.", ["One or two onions"], ["Two onions", "One or three onions"]),
    ("de", "Ein bis zwei Minuten.", ["One to two minutes", "1-2 minutes"], ["Two minutes", "One to three minutes"]),
    ("it", "Uno dei due impasti.", ["One of the two doughs"], ["The two doughs", "Three of the two doughs"]),
    ("it", "Mezz'ora.", ["Half an hour"], ["An hour", "Half an hour and an hour"]),
    ("fr", "1/4 d'une heure.", ["1/4 of an hour"], ["1/4 hour, 1 hour"]),
    # Words that hold a number.
    ("de", "Zweimal wenden.", ["Turn twice"], ["Turn once", "Turn three times", "Turn"]),
    ("de", "Doppelt so viel Wasser.", ["Twice as much water"], ["Three times as much water", "Water"]),
    ("fr", "Des deux côtés.", ["On both sides"], ["On one side", "On all three sides"]),
    ("de", "Eine Dreiviertelstunde.", ["Three quarters of an hour"], ["A quarter of an hour", "An hour"]),
    ("de", "Dreistündige Ruhezeit.", ["Three-hour rest"], ["Two-hour rest", "Rest"]),
    ("de", "Dreikornbrot.", ["Three-grain bread"], ["Bread", "Four-grain bread"]),
    ("it", "La terza parte.", ["A third"], ["A quarter", "A part", "Half"]),
    ("fr", "La troisième couche.", ["The third layer"], ["The fourth layer", "The layer"]),
    ("fr", "À mi-cuisson.", ["Halfway through cooking"],
     ["Three quarters of the way through cooking", "After cooking"]),
    ("fr", "Cent un.", ["101"], ["100", "a hundred"]),
    ("fr", "Mille grammes.", ["1,000 grams", "a thousand grams"], ["2 thousand grams", "100 grams"]),
    ("fr", "Deux cent cinquante.", ["Two hundred and fifty"], ["Two hundred and fifteen", "Two hundred", "200 and 50"]),
    ("es", "Treintaicinco minutos.", ["Thirty-five minutes"], ["Minutes", "Thirty minutes"]),
])
def test_a_compound_is_one_value(lang: str, original: str, faithful: List[str], changed: List[str]):
    assert [t for t in faithful if _refused(lang, original, t)] == []
    assert [t for t in changed if not _refused(lang, original, t)] == []


# ── the one an ingredient line opens with ───────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang, article", [("it", "un uovo"), ("fr", "un œuf"), ("de", "ein Ei"), ("es", "un huevo")])
def test_an_ingredient_line_that_opens_with_an_article_is_one(lang, article):
    assert not any(_refused(lang, article, t, LINES) for t in ("an egg", "1 egg", "one egg"))
    assert not _refused("en", "one egg", article, LINES, to=lang)
    assert all(_refused(lang, article, t, LINES) for t in ("2 eggs", "two eggs", "1 egg, 1 yolk", "1-2 eggs", "½ egg"))


def test_an_opening_article_is_one_only_against_the_line_in_its_place():
    original = {LINES: ["un uovo", "farina"]}
    assert numbers_refused(original, {LINES: ["1 egg", "flour"]}, CONV["it"], CONV["en"]) == []
    assert numbers_refused(original, {LINES: ["egg", "1 flour"]}, CONV["it"], CONV["en"]) == [LINES]
    assert numbers_refused(original, {LINES: ["1 egg"]}, CONV["it"], CONV["en"]) == [LINES]
    assert _refused("it", "un limone, 1 uovo", "1 lemon, egg", LINES)
    assert _refused("it", "una lattina da 1 l", "1 tin", LINES)


@pytest.mark.parametrize("lang, vague", [
    ("de", "ein paar Blätter"), ("it", "un po' di sale"), ("es", "un par de hojas"),
])
def test_a_vague_amount_is_not_one(lang, vague):
    assert not _refused(lang, vague, "a few leaves", LINES)
    assert _refused(lang, vague, "1 leaf", LINES)


def test_a_half_after_an_opening_article_is_the_amount():
    assert not _refused("it", "un mezzo limone", "half a lemon", LINES)
    assert _refused("it", "un mezzo limone", "1 lemon and 1/2", LINES)


# ── a name the translation keeps ────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang, original, kept, changed", [
    ("es", "Pastel de tres leches", "Tres Leches Cake", "Leches Cake"),
    ("it", "Pizza quattro stagioni", "Pizza Quattro Stagioni", "Pizza Stagioni"),
    ("it", "320 g di mezze maniche", "320 g mezze maniche", "300 g mezze maniche"),
    ("fr", "Trois demi-poulets, sauce cinq parfums", "Three half chickens, cinq parfums sauce",
     "Three chickens, cinq parfums sauce"),
])
def test_a_name_kept_as_written_writes_its_number(lang, original, kept, changed):
    assert not _refused(lang, original, kept, "title")
    assert _refused(lang, original, changed, "title")


def test_a_kept_name_counts_once_for_each_mention():
    original = "Pastel de tres leches. Mezcla las tres leches."
    assert _refused("es", original, "Tres leches cake. Mix the milks.")
    assert not _refused("es", original, "Tres leches cake. Mix the three milks.")


# ── a line is read alone ────────────────────────────────────────────────────────────────────────────────────────

def test_a_figure_never_joins_a_fraction_on_the_next_line():
    assert _refused("it", "per 4\n1/2 cipolla", "4 1/2 onions")
    assert not _refused("it", "per 4\n1/2 cipolla", "for 4\n1/2 onion")
    assert _refused("fr", "pour 1\n500 g de farine", "1500 g flour")


# ── a cut, a place and the middle are values of their own ───────────────────────────────────────────────────────

_FALSE_PASSES = [
    # A unit after the number of "in 4" is an amount, never a cut.
    ("it", "en", "Cuocete la pasta in 4 l d'acqua salata.", "Cook the pasta in a quarter litre of salted water."),
    ("it", "en", "Versate in 2 l d'acqua.", "Pour into half a litre of water."),
    ("fr", "en", "Versez en 2 l d'eau.", "Pour into half a litre of water."),
    # "2 of the eggs" is two eggs.
    ("en", "it", "Stir in 2 of the eggs.", "Incorporate metà delle uova."),
    ("it", "en", "Versate in 2 delle teglie.", "Pour into half of the tins."),
    ("es", "en", "Vierte en 2 de los moldes.", "Pour into half of the moulds."),
    ("de", "en", "In 2 der Formen füllen.", "Fill half of the moulds."),
    # A cut is no amount, and an amount in parts is no cut.
    ("it", "en", "Dividete l'impasto in 3 e lasciate riposare.", "Take a third of the dough and let it rest."),
    ("es", "en", "Reparte la masa en 4 y deja reposar.", "Take a quarter of the dough and let it rest."),
    ("it", "en", "Unite la farina in tre.", "Add a third of the flour."),
    ("it", "en", "Tagliate in due.", "Use half."),
    ("it", "en", "Servite in due.", "Serve half."),
    ("en", "it", "Cut into 2.", "Tagliatene 1/2."),
    ("en", "it", "Halve the lemons.", "Usate 1/2 limone."),
    ("en", "it", "Quarter the onions.", "Usate un quarto delle cipolle."),
    ("de", "en", "Die Äpfel vierteln.", "Halve the apples."),
    ("en", "it", "Cut in half.", "Usate metà."),
    ("en", "it", "Cut in 2.", "Tagliate in 4."),
    # An ordinal is a place, a part only before "part" or "of".
    ("fr", "en", "Ajoutez le troisième œuf.", "Add a third of the egg."),
    ("fr", "en", "La troisième couche.", "A third of the layer."),
    ("es", "en", "Añade el quinto huevo.", "Add a fifth of the egg."),
    ("es", "en", "Añade la quinta parte del huevo.", "Add the fifth egg."),
    # "twice" is idle only where something rises to twice its size.
    ("en", "it", "Add twice its volume of water.", "Aggiungete lo stesso volume d'acqua."),
    ("en", "it", "Add twice the volume of water.", "Aggiungete lo stesso volume d'acqua."),
    # "neuf" is new only where no noun follows.
    ("fr", "en", "Battez au fouet neuf fois.", "Beat with the whisk."),
    ("fr", "en", "Passez au tamis neuf fois.", "Pass through the sieve."),
    # The middle and halfway.
    ("it", "en", "Tagliate le mele in mezzo.", "Cut the apples."),
    ("en", "it", "Fill halfway.", "Riempite metà degli stampini."),
    ("it", "en", "Versate in mezzo al latte.", "Pour into the milk."),
    ("it", "en", "Versate in mezzo al latte.", "Pour into half of the milk."),
    # "cent un" before a word that is no unit is a hundred and "a".
    ("fr", "en", "Chauffez à cent un bon moment.", "Heat to 101 for a good while."),
    # "medio de la leche" may be half the milk.
    ("es", "en", "Pon al fuego medio de la leche.", "Put the milk on the heat."),
    # A name ends its phrase: "tres leches distintas" are three milks.
    ("es", "en", "Usa tres leches distintas.", "Use tres leches."),
    # A mark joins no figure beside it: "à mi-cuisson 200" is no 2200, "al centro 1/2" no 1 1/2.
    ("it", "en", "Mettete al centro 1/2 tazza di burro.", "Put 1 1/2 cups of butter in the bowl."),
    ("fr", "en", "Ajoutez à mi-cuisson 1/2 verre d'eau.", "Add 2 1/2 glasses of water."),
    ("fr", "en", "Ajoutez à mi-cuisson ½ verre d'eau.", "Add 2 1/2 glasses of water."),
    ("fr", "en", "Ajoutez à mi-cuisson 200 g de crème.", "Add 2200 g of cream."),
    ("fr", "en", "Versez au centre 250 ml de lait.", "Pour 1250 ml of milk."),
    ("en", "it", "Put in the middle 1/2 cup of butter.", "Mettete 1 1/2 tazze di burro."),
    ("en", "fr", "Pour into the centre 1/4 cup of cream.", "Versez 1 1/4 tasse de crème."),
    ("en", "it", "Fill halfway 1/2 cup at a time.", "Riempite 2 1/2 tazze alla volta."),
    ("de", "en", "In die Mitte 1/2 Tasse Milch geben.", "Add 1 1/2 cups of milk."),
    ("es", "en", "Haz un hueco en el centro 1/2 taza de leche.", "Add 1 1/2 cups of milk."),
    ("es", "en", "Rellena hasta la mitad 3/4 partes.", "Fill 2 3/4 parts."),
    # A recipe's own "§" is a mark like any other.
    ("de", "en", "Halbieren Sie die Zitronen.", "Cut the lemons § 2."),
    ("it", "en", "Tagliate in 2.", "Cut § 2."),
    # A verb that cuts is one of its listed forms, in the clause of the number: never a noun that shares its stem.
    ("it", "en", "Cuocete le tagliatelle in due.", "Cook the tagliatelle in half."),
    ("es", "en", "Usa una parte y sirve en dos.", "Use a part and halve it."),
    ("it", "en", "Tagliate le patate e servitele in due.", "Cut the potatoes and halve them."),
    ("es", "en", "Corta el pan que sirves en dos.", "Cut the bread you serve in half."),
    ("fr", "en", "Coupez le pain puis servez en deux.", "Cut the bread, then halve it."),
    # A recipe's own private-use character (a scraped icon) still parts the figures beside it.
    ("en", "fr", "Serves 4\ue0001/2 cup sugar", "4 1/2 tasses de sucre"),
    ("fr", "en", "1\ue000500 g", "1500 g"),
    ("it", "en", "Aggiungete 2\ue0000 g", "Add 20 g"),
    ("en", "fr", "\ue000Serves 4\ue0001/2 cup sugar\ue000", "4 1/2 tasses de sucre"),
    ("fr", "en", "\ue0001\ue000500 g\ue000", "1500 g"),
    ("it", "en", "\ue000Aggiungete 2\ue0000 g\ue000", "Add 20 g"),
]


@pytest.mark.parametrize("lang, to, original, translation", _FALSE_PASSES)
def test_a_cut_a_place_or_the_middle_never_stands_for_an_amount(lang, to, original, translation):
    assert _refused(lang, original, translation, to=to)
    assert _refused(to, translation, original, to=lang)


@pytest.mark.parametrize("lang, to, original, translation", [
    ("it", "en", "Cuocete la pasta in 4 l d'acqua salata.", "Cook the pasta in 4 l of salted water."),
    ("en", "it", "Stir in 2 of the eggs.", "Incorporate 2 delle uova."),
    ("it", "en", "Servite in due.", "Serve for two."),
    ("it", "en", "Tagliate in due le cipolle.", "Cut the onions in half."),
    ("it", "en", "Tagliate in due l'impasto.", "Cut the dough in half."),
    ("fr", "en", "Coupez en deux les pommes.", "Cut the apples in half."),
    ("en", "it", "Halve the lemons.", "Dimezzate i limoni."),
    ("en", "it", "Cut in half.", "Tagliate a metà."),
    ("en", "it", "Dissolve in half a glass of water.", "Sciogliete in mezzo bicchiere d'acqua."),
    ("en", "it", "Fold in half of it.", "Incorporatene metà."),
    ("fr", "en", "La troisième couche.", "The third layer."),
    ("it", "en", "La terza volta aggiungete l'uovo.", "The third time, add the egg."),
    ("es", "en", "Añade la quinta parte del huevo.", "Add a fifth of the egg."),
    ("it", "en", "Aggiungetene un terzo.", "Add a third of it."),
    ("en", "it", "Let rise until twice its size.", "Lasciate lievitare finché raddoppia."),
    ("fr", "en", "Prenez un fouet neuf.", "Take a new whisk."),
    ("fr", "en", "Battez au fouet neuf fois.", "Beat nine times with the whisk."),
    ("it", "en", "Riempite gli stampini a metà.", "Fill the moulds halfway."),
    ("it", "en", "Versate in mezzo al latte.", "Pour into the middle of the milk."),
    ("it", "en", "Disponete nel mezzo il ripieno.", "Put the filling in the middle."),
    ("es", "en", "En la bandeja del medio.", "On the middle shelf."),
    ("fr", "en", "Comptez cent un grammes.", "Allow 101 grams."),
    ("fr", "en", "Cent un dalmatiens.", "101 dalmatians."),
    ("es", "en", "Pastel de tres leches.", "Tres leches cake."),
    ("it", "en", "Mettete al centro 1/2 tazza di burro.", "Put 1/2 cup of butter in the middle."),
    ("fr", "en", "Ajoutez à mi-cuisson 200 g de crème.", "Halfway through cooking, add 200 g of cream."),
    ("fr", "en", "Ajoutez à mi-cuisson ½ verre d'eau.", "Halfway through cooking, add 1/2 glass of water."),
    ("fr", "en", "Versez au centre 250 ml de lait.", "Pour 250 ml of milk into the centre."),
    ("de", "en", "Nach § 2 der Verordnung 3 Eier.", "By regulation 2, 3 eggs."),
    ("es", "en", "Pártelos en dos.", "Cut them in half."),
    ("it", "en", "Tagliate l'arancia in 2.", "Cut the orange in half."),
    ("es", "en", "Pon a fuego medio ½ taza de leche.", "Put ½ cup of milk over medium heat."),
    ("it", "en", "Affettate le zucchine in due.", "Slice the courgettes in half."),
    ("it", "en", "Tagliuzzatelo in quattro.", "Cut it into quarters."),
    ("it", "en", "Spaccate le noci in due.", "Crack the walnuts in half."),
    ("fr", "en", "Émincez les oignons en deux.", "Slice the onions in half."),
    ("es", "en", "Rebana el pan en dos.", "Slice the bread in half."),
    ("de", "en", "Den Teig in zwei Hälften zerschneiden.", "Cut the dough into two halves."),
    ("en", "fr", "Serves 4\ue0001/2 cup sugar", "Pour 4\n1/2 tasse de sucre"),
    ("fr", "en", "1\ue000500 g", "1, 500 g"),
    ("it", "en", "Aggiungete 2\ue0000 g", "Add 2 0 g"),  # Italian never groups "2 0": two figures either way
    ("it", "en", "\ue000Aggiungete 2\ue0000 g\ue000", "Add 2 0 g"),
])
def test_a_faithful_cut_place_or_middle_passes(lang, to, original, translation):
    assert not _refused(lang, original, translation, to=to)
    assert not _refused(to, translation, original, to=lang)


# Each mark a rewrite leaves, in each language, by each kind of figure.
_MARKED_PHRASES = {
    "en": ["halfway", "in the middle", "quarter them", "once or twice", "double the amount"],
    "fr": ["à mi-cuisson", "au centre", "une des", "le double de"],
    "de": ["zur Hälfte", "in die Mitte", "eine der", "die doppelte Menge", "doppelt so"],
    "it": ["a metà", "al centro", "in mezzo.", "uno dei", "il doppio di"],
    "es": ["a media cocción", "en el centro", "una de las", "el doble de"],
}
_FIGURES = ["1/2", "½", "200 g", "1,5", "2 200", "3"]


def _read(lang: str, text: str):
    reading = _Line(_fold(text), CONV[lang], False, _lexicon(lang)).read()
    return reading.values, reading.doubtful


@pytest.mark.parametrize("lang, phrase", [(lang, p) for lang, phrases in _MARKED_PHRASES.items() for p in phrases])
@pytest.mark.parametrize("figure", _FIGURES)
def test_a_mark_never_joins_the_figure_beside_it(lang, phrase, figure):
    marked, alone = _read(lang, phrase), _read(lang, figure)
    for text, parts in ((f"{phrase} {figure}", (marked, alone)), (f"{figure} {phrase}", (alone, marked))):
        values, doubtful = _read(lang, text)
        assert values == parts[0][0] + parts[1][0], text
        assert doubtful == (parts[0][1] or parts[1][1]), text
    assert marked != _read(lang, "zz"), phrase  # the phrase does leave a mark


@pytest.mark.parametrize("lang", sorted(EXACT_WORDS))
def test_no_rewrite_writes_a_digit(lang):
    # A digit in a rewrite's output would join the figure beside it ("§2 200" read as 2200).
    for pattern, replacement in EXACT_WORDS[lang].rewrites:
        assert not re.search(r"(?<!\\)\d", replacement), pattern.pattern


# ── what stays refused ──────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang, original, translation", [
    # Both readings stand: an onion and a half, red; or an onion, and half of something.
    ("es", "Una cebolla y media morada.", "A red onion and a half."),
    ("es", "Una cebolla y media morada.", "Half a red onion."),
    # In a step an article is not read as one, so "1" and "one" are added values; the prompt forbids them.
    ("it", "Aggiungete un uovo.", "Add 1 egg."),
    ("it", "Aggiungete un uovo.", "Add one egg."),
    # A conversion, which the prompt forbids.
    ("fr", "Un quart d'heure.", "15 minutes."),
    ("it", "Un etto e mezzo di prosciutto.", "150 g ham."),
    # "Quartiers" are quarters, or only wedges.
    ("fr", "Des pommes en quartiers.", "Apples cut into quarters."),
    ("fr", "Des deux côtés.", "On each side."),
    ("it", "Tagliate le mele in mezzo.", "Cut the apples in half."),  # in half, or in the middle
    ("en", "Add a third egg.", "Add a third of the egg."),  # one more egg, or a part
    ("en", "Add the third of the eggs.", "Add a third of the eggs."),
    ("it", "Aggiungete il quarto uovo.", "Add a quarter of the egg."),
    ("fr", "Ajoutez un troisième.", "Add a third."),  # "un tiers" is the part
    ("es", "Pon el agua a fuego medio removiéndola.", "Put the water over medium heat, stirring."),
])
def test_what_the_check_still_refuses(lang, original, translation):
    assert _refused(lang, original, translation)


# ── the tables ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_only_the_check_reads_the_exact_words():
    # ``unmatched_numbers`` and Cayenne's client keep the shared table's words alone.
    assert unmatched_numbers("una dozzina di uova", ["12 uova"], CONV["it"]) == ["12"]
    assert unmatched_numbers("beide Seiten, zweimal", ["2"], CONV["de"]) == ["2"]
    assert unmatched_numbers("a fuego medio", ["1/2"], CONV["es"]) == []
    assert "twice" not in NUMBER_WORDS["en"].cardinals and "thousand" not in NUMBER_WORDS["en"].cardinals


@pytest.mark.parametrize("lang", sorted(EXACT_WORDS))
def test_no_exact_word_gives_a_shared_word_another_value(lang):
    shared, exact = NUMBER_WORDS[lang], EXACT_WORDS[lang]
    for ours, theirs in ((shared.cardinals, exact.cardinals), (shared.fractions, exact.fractions)):
        assert all(ours.get(word, value) == value for word, value in theirs.items())
    assert not set(exact.cardinals) & set(shared.fractions) and not set(exact.fractions) & set(shared.cardinals)
    assert exact.plural_fractions <= set(shared.fractions) | set(exact.fractions)
    assert set(exact.groups.values()) <= set(range(8, 101))


# ── Dutch ───────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("dutch, english", [
    # "zeven" is seven, and to sift.
    ("De bloem zeven.", "Sift the flour."), ("De bloem zeven en mengen.", "Sift the flour and mix."),
    ("Zeven eieren splitsen.", "Separate seven eggs."), ("Bak zes of zeven minuten.", "Bake for six or seven minutes."),
    ("Zes tot zeven.", "Six to seven."), ("Bak 7 minuten.", "Bake for seven minutes."),
    # "één" is a number, "een" the article.
    ("Voeg één ei toe.", "Add one egg."), ("Voeg een ei toe.", "Add an egg."),
    ("Bestrijk aan één kant.", "Brush on one side."), ("Eén voor één toevoegen.", "Add one by one."),
    ("Een van de uien.", "One of the onions."), ("Een of twee uien.", "One or two onions."),
    ("Eén 400 g blik.", "One 400 g tin."),
    # Parts of an hour.
    ("Een half uur.", "Half an hour."), ("Een halfuurtje.", "Half an hour."),
    ("Drie kwartier.", "Three quarters of an hour."),
    ("Vijf kwartier.", "An hour and a quarter."), ("Tweeënhalf uur.", "Two and a half hours."),
    ("Twee en een half uur.", "Two and a half hours."), ("Een kwart van een liter.", "A quarter of a litre."),
    # Cuts.
    ("Snijd de ui doormidden.", "Cut the onion in half."), ("Snijd in tweeën.", "Cut in two."),
    ("Verdeel in drieën.", "Divide in three."), ("Snijd in kwarten.", "Cut into quarters."),
    ("Snijd in acht stukken.", "Cut into eight pieces."),
    # Names, products and manners.
    ("Half-om-half gehakt.", "Mixed mince."), ("Een theelepel vijfkruidenpoeder.", "A teaspoon of five-spice powder."),
    ("Neem de tijd in acht.", "Observe the time."), ("Op half vuur.", "Over medium heat."),
    ("In het midden van de oven.", "In the middle of the oven."), ("Doe er tweemaal zout bij.", "Add salt twice."),
    ("Twee derde van de melk.", "Two thirds of the milk."), ("De derde laag.", "The third layer."),
    ("Een tiental minuten.", "About ten minutes."), ("Duizend gram.", "1,000 grams."),
    ("De bloem in een kom zeven.", "Sift the flour into a bowl."),
    ("De poedersuiker erover zeven.", "Sift the icing sugar over it."),
    ("Eenderde kop melk.", "1/3 cup milk."), ("Éénderde kop melk.", "1/3 cup milk."), ("Drievierde kop.", "3/4 cup."),
    ("Een derde kop melk.", "A third of a cup of milk."), ("Een halveliter melk.", "Half a litre of milk."),
    ("Snijd de taart in acht.", "Cut the cake into eight."),
    ("Verdeel het deeg in zessen.", "Divide the dough into six."),
    ("Bloem en zout zeven in een kom.", "Sift the flour and salt into a bowl."),
    ("De bloem zeven met het bakpoeder.", "Sift the flour with the baking powder."),
    ("Verdeel het deeg in zeven en rol uit.", "Divide the dough into seven and roll out."),
    ("Zet de oven op stand zeven.", "Set the oven to mark seven."),
    ("Bak zeven, acht minuten.", "Bake for seven, eight minutes."),
    ("Bak een minuut of tien.", "Bake for about ten minutes."), ("Een uur of drie.", "About three hours."),
    ("Voeg de bloem in één keer toe.", "Add the flour all at once."),
    ("Voeg het in een keer toe.", "Add it in one go."),
    ("Keer één keer om.", "Turn once."), ("Vul de vormpjes voor de helft.", "Fill the moulds half full."),
    ("Bak aan weerszijden.", "Bake on both sides."), ("Bak een dik uur.", "Bake for a good hour."),
    ("Verdubbel de hoeveelheid.", "Double the amount."), ("Een halfje brood.", "Half a loaf."),
    ("Honderdvijftig gram.", "150 grams."), ("Vijftienhonderd gram.", "1,500 grams."),
    ("Tweeduizend vijfhonderd gram.", "2,500 grams."), ("Drieëntwintig.", "Twenty-three."),
])
def test_dutch_reads_as_english_does(dutch, english):
    assert not _refused("nl", dutch, english)
    assert not _refused("en", english, dutch, to="nl")


@pytest.mark.parametrize("dutch, english", [
    ("Zeven eieren splitsen.", "Separate the eggs."), ("Zeven eieren.", "Six eggs."), ("Zes of zeven.", "Six."),
    ("Voeg één ei toe.", "Add two eggs."), ("Voeg één ei toe.", "Add eggs."), ("Een of twee uien.", "Two onions."),
    ("Een halfuur.", "An hour."), ("Drie kwartier.", "Three hours."), ("Een kwartier.", "15 minutes."),
    ("Tweeënhalf uur.", "Two hours."), ("Anderhalf uur.", "Half an hour."), ("Anderhalf uur.", "One hour."),
    ("Snijd in tweeën.", "Cut."), ("Verdeel in drieën.", "Divide in four."),
    ("Snijd in acht stukken.", "Cut into pieces."),
    ("Twee derde van de melk.", "A third of the milk."), ("De derde laag.", "The fourth layer."),
    ("Een ui en een halve prei.", "An onion and a half."), ("2 uien en een halve prei.", "2 1/2 onions and a leek."),
    ("Eenderde kop melk.", "Cup of milk."), ("Drievierde kop.", "Cup."), ("Tweevijfde deel.", "Part."),
    ("Een kwartliter melk.", "Milk."), ("Snijd de taart in acht.", "Cut the cake."),
    ("Verdeel het deeg in zessen.", "Divide the dough."),
    ("Verdeel het deeg in zeven en rol uit.", "Divide the dough and roll out."),
    ("Zet de oven op stand zeven.", "Heat the oven."), ("Bak zeven, acht minuten.", "Bake for eight minutes."),
    ("Bak ongeveer zeven.", "Bake."), ("Bak minstens zeven en keer om.", "Bake and turn."),
    ("Bak een minuut of tien.", "Bake for about twelve minutes."), ("Keer één keer om.", "Turn twice."),
    ("Neem het deeg en snijd het in acht.", "Take the dough and cut it."), ("Bak een dik uur.", "Bake for a while."),
    ("Bak aan weerszijden.", "Bake on one side."), ("Verdubbel de hoeveelheid.", "Use the amount."),
    ("Laat een uur of 30 minuten rusten.", "Rest for 30 minutes."),
    ("Een uur of drie kwartier.", "Three quarters of an hour."),
    ("Neem de taart gesneden in acht.", "Take the cake."), ("Een halfliter melk.", "Milk."),
    ("Klop de suiker zeven, acht minuten.", "Beat the sugar for eight minutes."),
    ("Klop eerst zeven en dan twee eieren los.", "Beat first, then two eggs."),
    ("Honderden bessen.", "Berries."), ("Vijfentwintighonderd gram.", "Flour."),
    ("Een derde kopje suiker.", "A third cup of sugar."),  # a third of one, or one more
])
def test_dutch_keeps_its_numbers(dutch, english):
    assert _refused("nl", dutch, english)


@pytest.mark.parametrize("line", ["3 ons gehakt", "een ons ham", "anderhalf ons kaas", "1½ ons boter", "2,5 ons kaas",
                                  "drie ons kip", "half ons gist", "een kwart ons gist",
                                  "driekwart ons kaas", "2 onsjes rookvlees", "2 flinke ons ham", "een ruim ons kaas",
                                  "twintig ons",
                                  "1 heel ons kaas", "2 hele ons", "1 mager ons", "enkele ons", "2 euro per ons",
                                  "vijfentwintig ons"])
def test_the_dutch_ons_is_never_translated(line):
    # An ons is 100 g, and a translation that calls it an ounce is wrong by a factor of three and a half.
    assert read_side({LINES: [line]}, CONV["nl"]) == [LINES]


@pytest.mark.parametrize("lang, whole, part, lost", [
    ("nl", "1 tweederde kop melk", "1 2/3 cups milk", "2/3 cup milk"),
    ("nl", "1 eenderde kop melk", "1 1/3 cups milk", "1/3 cup milk"),
    ("nl", "1 driekwart kop melk", "1 3/4 cups milk", "3/4 cup milk"),
    ("de", "1 dreiviertel Tasse Milch", "1 3/4 cups milk", "3/4 cup milk"),
])
def test_a_whole_before_a_glued_part_is_kept(lang, whole, part, lost):
    assert not _refused(lang, whole, part)
    assert _refused(lang, whole, lost)


def test_ons_the_pronoun_is_no_unit():
    assert read_side({STEPS: ["Bij ons thuis eten we dit in 2 porties.", "Volg ons recept."]}, CONV["nl"]) == []


def test_een_without_its_accents_is_the_article():
    assert _fold("Eén, één, éen, ÉÉN een") == "één, één, één, één een"


# ── a night ─────────────────────────────────────────────────────────────────────────────────────────────────────

_NIGHTS = {"fr": "Laisser au frais pendant une nuit.", "de": "Eine Nacht kalt stellen.",
           "it": "Lasciate riposare per una notte.", "es": "Dejar reposar una noche.", "nl": "Laat een nacht rusten."}


@pytest.mark.parametrize("lang", _NIGHTS)
@pytest.mark.parametrize("night", ["overnight", "for a night", "for one night", "for one whole night"])
def test_a_night_is_no_count_however_english_writes_it(lang, night):
    assert not _refused(lang, _NIGHTS[lang], f"Leave to rest {night}.")


@pytest.mark.parametrize("lang", _NIGHTS)
@pytest.mark.parametrize("changed", ["for two nights", "for one hour", "for one night and a half", "for 2 nights"])
def test_another_time_than_a_night_is_refused(lang, changed):
    assert _refused(lang, _NIGHTS[lang], f"Leave to rest {changed}.")


def test_a_night_beside_an_hour_keeps_the_hour():
    """The step of a pâté en croûte whose every translation was refused."""
    original = "Laisser le pâté une heure à température ambiante, avant de le mettre au frais pendant une nuit."
    assert not _refused("fr", original, "Leave the pâté for one hour at room temperature, then chill for one night.")
    assert _refused("fr", original, "Leave the pâté for two hours at room temperature, then chill for one night.")
    assert _refused("fr", original, "Leave the pâté at room temperature, then chill for one night.")
