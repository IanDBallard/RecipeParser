"""
recipeparser/core/recipe_words.py — the words that mark a recipe in each translatable language.

Two readers share them: the EPUB reader's test of whether a chapter holds a recipe, and the language of a recipe too
short for the detector (core.language). Both only count words, so a list holds common words and leaves out one that
another language also writes ("four" is a French oven and an English number, "die" a German article). Every word is
spelled folded: lower case, no accents, "ß" as "ss". Pure: no I/O.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, FrozenSet, List, Optional

_WORD = re.compile(r"[^\W\d_]+")


def _set(words: str) -> FrozenSet[str]:
    return frozenset(words.split())


#: A recipe's headings and the verbs of its method.
_STRUCTURE: Dict[str, FrozenSet[str]] = {
    "fr": _set("ingredients preparation recette cuisson melanger melangez ajouter ajoutez cuire prechauffer "
               "prechauffez verser versez battre battez mijoter emincer hacher petrir enfourner enfournez faites"),
    "de": _set("zutaten zubereitung rezept backen kochen braten verruhren ruhren mischen vermengen vorheizen "
               "schneiden schalen kneten zugeben hinzufugen kocheln dunsten schmoren garen verquirlen unterheben"),
    "it": _set("ingredienti preparazione ricetta procedimento cuocere cuocete mescolare mescolate aggiungere "
               "aggiungete tagliare tagliate unire unite versare versate sbattere soffriggere impastare infornare "
               "infornate mettete scaldate"),
    "es": _set("ingredientes preparacion elaboracion receta mezclar mezcla mezclamos anadir anade anadimos cocer "
               "hornear hornea precalentar precalienta freir batir bate cortar corta cocinar cocina verter picar "
               "remover sofreir"),
    "nl": _set("ingredienten bereiding bereidingswijze recept meng mengen bak bakken kook koken snijd snijden "
               "verwarm voorverwarmen roer roeren voeg toevoegen klop kloppen kneed kneden bereiden"),
}
#: "Ingredients", as a step says it of all of them; also in languages that the lists here do not know.
INGREDIENTS_WORDS: FrozenSet[str] = _set(
    "ingredients zutaten ingredienti ingredientes ingredienten ingrediens ingredienser ingredienserna ingredienserne "
    "ingrediensene składniki składnikow ингредиенты ингредиентов 材料"
)
#: Units a cook writes out or abbreviates in the language; the metric signs below are everyone's.
_UNITS: Dict[str, FrozenSet[str]] = {
    "fr": _set("gramme grammes litre litres cuillere cuilleres cuilleree cuillerees verre verres pincee tasse tasses"),
    "de": _set("gramm pfund essloffel teeloffel el tl tasse tassen prise bund becher zehe zehen"),
    "it": _set("grammo grammi litro litri etto etti cucchiaio cucchiai cucchiaino cucchiaini bicchiere bicchieri "
               "pizzico spicchio spicchi"),
    "es": _set("gramo gramos litro litros cucharada cucharadas cucharadita cucharaditas taza tazas vaso vasos "
               "pizca diente dientes lonchas"),
    "nl": _set("gram eetlepel eetlepels theelepel theelepels kopje kopjes pond ons snufje teentje teentjes plakjes"),
}
#: Foods and small words, for telling a short recipe's language. English is here to win its own recipes.
_COMMON: Dict[str, FrozenSet[str]] = {
    "en": _set("the and with of for until then add mix stir bake cook combine chopped sliced diced grated fresh large "
               "small cup cups tbsp tsp tablespoon tablespoons teaspoon teaspoons ounces pound pounds lb lbs oz salt "
               "pepper sugar flour butter oil olive egg eggs milk cheese cream water garlic onion onions chicken beef "
               "pork ham bread sauce vinegar honey ground powder all each heat minutes"),
    "fr": _set("et du des les dans avec pour une sel poivre sucre farine beurre huile oeuf oeufs lait fromage creme "
               "eau ail oignon oignons poulet boeuf porc jambon pain vinaigre miel levure pommes tomates"),
    "de": _set("und mit der das ein eine im fur salz pfeffer zucker mehl butter ol ei eier milch kase sahne wasser "
               "knoblauch zwiebel zwiebeln hahnchen rindfleisch schweinefleisch schinken brot essig honig hefe apfel "
               "kartoffeln tomaten"),
    "it": _set("di il della del con sale pepe zucchero farina burro olio uovo uova latte formaggio parmigiano panna "
               "acqua aglio cipolla pollo manzo maiale prosciutto pane aceto miele lievito pomodoro pomodori basilico "
               "tutto"),
    "es": _set("y el los las con para sal pimienta azucar harina mantequilla aceite huevo huevos leche queso quesos "
               "nata agua ajo cebolla pollo ternera cerdo jamon pan vinagre miel levadura tomate tomates patatas "
               "trigo frito"),
    "nl": _set("het een van met voor zout peper suiker bloem boter olie ei eieren melk kaas room water knoflook ui "
               "uien kip rundvlees varkensvlees ham brood azijn honing gist aardappelen tomaten"),
}
_LANGUAGE_WORDS: Dict[str, FrozenSet[str]] = {
    language: words | _STRUCTURE.get(language, frozenset()) | _UNITS.get(language, frozenset())
    for language, words in _COMMON.items()
}

#: The languages whose recipes these words know.
KNOWN_LANGUAGES: FrozenSet[str] = frozenset(_COMMON)

_METRIC = "g gr kg mg ml cl dl l"
# An amount with its unit, either way round: "250 g", "2 cucchiai", and an old book's "farina, grammi 200".
_AMOUNTS = {
    language: re.compile(
        rf"\d\s*(?:{units})\b|(?<![^\W\d_])(?:{units})\s+\d"
    )
    for language, units in (
        (language, "|".join(sorted([*words, *_METRIC.split()], key=len, reverse=True)))
        for language, words in _UNITS.items()
    )
}
_MIN_AMOUNTS = 2
_MIN_WORDS = 3


def fold(text: str) -> str:
    """``text`` in lower case, without accents, "ß" as "ss" and "œ" as "oe"."""
    bare = "".join(c for c in unicodedata.normalize("NFD", text.lower()) if not unicodedata.combining(c))
    return bare.replace("ß", "ss").replace("œ", "oe")


def words_in(text: str) -> List[str]:
    """The words of ``text`` in order, folded."""
    return _WORD.findall(fold(text))


def words_of(text: str) -> FrozenSet[str]:
    """The distinct words of ``text``, folded."""
    return frozenset(_WORD.findall(fold(text)))


def word_runs(text: str, length: int) -> FrozenSet[str]:
    """Every run of ``length`` words in ``text``, folded; all of its words as one run where it has fewer."""
    words = _WORD.findall(fold(text))
    if not words:
        return frozenset()
    return frozenset(" ".join(words[i:i + length]) for i in range(max(1, len(words) - length + 1)))


def reads_as_foreign_recipe(text: str) -> bool:
    """Whether ``text`` writes, in one of the languages but English, a recipe's heading or verb and two amounts."""
    folded = fold(text)
    words = frozenset(_WORD.findall(folded))
    return any(
        words & structure and sum(1 for _ in _AMOUNTS[language].finditer(folded)) >= _MIN_AMOUNTS
        for language, structure in _STRUCTURE.items()
    )


def language_by_words(text: str) -> Optional[str]:
    """
    The language most of ``text``'s recipe words are of, or None where they do not settle it: fewer than three
    different words, or another language with more than half as many.
    """
    words = words_of(text)
    scores = sorted(((len(words & known), language) for language, known in _LANGUAGE_WORDS.items()), reverse=True)
    (best, language), (second, _) = scores[0], scores[1]
    return language if best >= _MIN_WORDS and second * 2 <= best else None
