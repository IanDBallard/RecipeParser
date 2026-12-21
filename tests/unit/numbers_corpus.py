"""
The numbers check's corpus (D3): recipes as Italian, French, German and Spanish cookbooks and blogs write them, each
beside a faithful English translation, line by line, and the corrupted translations the check must refuse.

Every recipe is written for this corpus. ``Bad`` names one change to the translation: in ``column``, the line that
holds ``old`` has it replaced by ``new``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Tuple

TITLE, LINES, STEPS, NOTES = "title", "ingredient_lines", "direction_steps", "notes"
PREP, COOK = "prep_time", "cook_time"

Pair = Tuple[str, str]  # as written, as translated


@dataclass(frozen=True)
class Bad:
    """One corruption of a translation."""

    what: str
    column: str
    old: str
    new: str


@dataclass(frozen=True)
class CorpusRecipe:
    """A recipe, its translation beside it, and the corruptions to refuse."""

    language: str
    title: Pair
    lines: List[Pair]
    steps: List[Pair]
    notes: Pair
    prep: Pair
    cook: Pair
    bad: List[Bad]

    def side(self, i: int) -> Dict[str, Any]:
        """The recipe's columns as written (0) or as translated (1)."""
        return {
            TITLE: self.title[i], LINES: [p[i] for p in self.lines], STEPS: [p[i] for p in self.steps],
            NOTES: self.notes[i], PREP: self.prep[i], COOK: self.cook[i],
        }

    def corrupted(self, bad: Bad) -> Dict[str, Any]:
        """The translation with ``bad``'s change made; its ``old`` text must stand in the column exactly once."""
        translation = self.side(1)
        value = translation[bad.column]
        texts = value if isinstance(value, list) else [value]
        if sum(text.count(bad.old) for text in texts) != 1:
            raise ValueError(f"{self.title[1]}: {bad.old!r} does not stand once in {bad.column}")
        changed = [text.replace(bad.old, bad.new) for text in texts]
        return {**translation, bad.column: changed if isinstance(value, list) else changed[0]}


ITALIAN = [
    CorpusRecipe(
        "it", ("Gnocchi di patate ai quattro formaggi", "Potato Gnocchi with Four Cheeses"),
        lines=[
            ("1 kg di patate a pasta gialla", "1 kg yellow-fleshed potatoes"),
            ("300 g di farina tipo 00", "300 g type 00 flour"),
            ("un uovo", "an egg"),
            ("un pizzico di noce moscata", "a pinch of nutmeg"),
            ("80 g di gorgonzola, 80 g di fontina", "80 g gorgonzola, 80 g fontina"),
            ("mezzo bicchiere di latte", "half a glass of milk"),
            ("2 cucchiai e mezzo di parmigiano", "2 1/2 tablespoons parmesan"),
            ("sale q.b.", "salt to taste"),
        ],
        steps=[
            ("Lessate le patate con la buccia per 40 minuti, a fuoco medio.",
             "Boil the potatoes in their skins for 40 minutes, over medium heat."),
            ("Schiacciatele ancora calde e unite la farina, l'uovo e mezzo cucchiaino di sale.",
             "Mash them while still hot and add the flour, the egg and half a teaspoon of salt."),
            ("Dividete l'impasto in quattro parti e formate dei filoncini di 2 cm.",
             "Divide the dough into four parts and shape into ropes 2 cm thick."),
            ("Se sei di fretta, tagliali a tocchetti senza rigarli.",
             "If you are in a hurry, cut them into chunks without ridging them."),
            ("Fate fondere i formaggi nel latte, mescolando, per una decina di minuti.",
             "Melt the cheeses in the milk, stirring, for about ten minutes."),
            ("Cuocete gli gnocchi, pochi alla volta, finché vengono a galla.",
             "Cook the gnocchi, a few at a time, until they float."),
        ],
        notes=("Si conservano un'ora e mezza in frigorifero, su un vassoio infarinato.",
               "They keep for an hour and a half in the fridge, on a floured tray."),
        prep=("1 ora e 15 minuti", "1 hour and 15 minutes"), cook=("50 minuti", "50 minutes"),
        bad=[
            Bad("a changed figure", LINES, "300 g", "350 g"),
            Bad("a dropped amount", LINES, "80 g gorgonzola, 80 g fontina", "80 g gorgonzola, fontina"),
            Bad("an added amount", LINES, "salt to taste", "1 teaspoon salt"),
            Bad("a changed article", LINES, "an egg", "2 eggs"),
            Bad("a lost half", LINES, "2 1/2 tablespoons", "2 tablespoons"),
            Bad("a changed number word", STEPS, "four parts", "three parts"),
            Bad("a changed round number", STEPS, "about ten minutes", "about twenty minutes"),
            Bad("the hour lost from an hour and a half", NOTES, "an hour and a half", "half an hour"),
            Bad("the half lost from an hour and a half", NOTES, "an hour and a half", "an hour"),
        ]),
    CorpusRecipe(
        "it", ("Focaccia genovese della nonna", "Grandma's Genoese Focaccia"),
        lines=[
            ("500 g di farina 0", "500 g type 0 flour"),
            ("3,5 dl di acqua tiepida", "3.5 dl lukewarm water"),
            ("mezzo cubetto di lievito di birra", "half a cube of fresh yeast"),
            ("un cucchiaino di miele", "a teaspoon of honey"),
            ("sei cucchiai di olio extravergine d'oliva", "six tablespoons of extra virgin olive oil"),
            ("uno spicchio d'aglio", "1 clove of garlic"),
            ("un paio di rametti di rosmarino", "a couple of sprigs of rosemary"),
        ],
        steps=[
            ("Sciogliete il lievito in mezzo bicchiere d'acqua; versatelo in mezzo alla farina.",
             "Dissolve the yeast in half a glass of water; pour it into the middle of the flour."),
            ("Impastate per un quarto d'ora, poi lasciate lievitare 2 ore e mezza, fino al raddoppio.",
             "Knead for a quarter of an hour, then leave to rise for 2 1/2 hours, until doubled."),
            ("Tagliate l'impasto a metà e stendete le due metà in teglie da 20 x 30 cm.",
             "Cut the dough in half and roll out the two halves in 20 x 30 cm tins."),
            ("Fate una seconda lievitazione di tre quarti d'ora.",
             "Let it rise a second time, for three quarters of an hour."),
            ("Infornate a 220 °C per 18-20 minuti, a mezza altezza.",
             "Bake at 220 °C for 18-20 minutes, halfway up the oven."),
        ],
        notes=("A metà cottura girate la teglia. Se avanza, tagliatela in due e congelatela.",
               "Halfway through baking, turn the tin. If there is any left, cut it in half and freeze it."),
        prep=("20 min + 3 ore e un quarto di riposo", "20 min + 3 1/4 hours resting"), cook=("20 min", "20 min"),
        bad=[
            Bad("a swapped decimal mark", LINES, "3.5 dl", "35 dl"),
            Bad("a changed number word", LINES, "six tablespoons", "seven tablespoons"),
            Bad("half lost", LINES, "half a cube", "a cube"),
            Bad("a quarter made a half", STEPS, "a quarter of an hour, then", "half an hour, then"),
            Bad("a half added to the middle", STEPS, "the middle of the flour", "half of the flour"),
            Bad("a range merged", STEPS, "18-20 minutes", "20 minutes"),
            Bad("a dimension changed", STEPS, "20 x 30 cm", "20 x 20 cm"),
            Bad("a changed cut", NOTES, "cut it in half", "cut it in quarters"),
            Bad("a quarter lost", PREP, "3 1/4 hours", "3 hours"),
        ]),
    CorpusRecipe(
        "it", ("Risotto alla zucca per due", "Pumpkin Risotto for Two"),
        lines=[
            ("160 g di riso Carnaroli", "160 g Carnaroli rice"),
            ("400 g di zucca", "400 g pumpkin"),
            ("mezza cipolla", "half an onion"),
            ("1 litro e mezzo di brodo vegetale", "1.5 litres vegetable stock"),
            ("una noce di burro", "a knob of butter"),
            ("1/2 bicchiere di vino bianco", "½ glass of white wine"),
            ("mezza dozzina di foglie di salvia", "half a dozen sage leaves"),
        ],
        steps=[
            ("Tritate la mezza cipolla e fatela appassire a fuoco medio-basso.",
             "Chop the half onion and soften it over medium-low heat."),
            ("Unite la zucca a dadini di 1 cm e cuocete per cinque minuti.",
             "Add the pumpkin in 1 cm dice and cook for five minutes."),
            ("Tostate il riso un minuto o due, poi sfumate con il vino.",
             "Toast the rice for a minute or two, then add the wine."),
            ("Aggiungete il brodo un mestolo alla volta, mescolando, per 16-18 minuti.",
             "Add the stock a ladle at a time, stirring, for 16-18 minutes."),
            ("Mantecate con il burro e tre cucchiai colmi di parmigiano.",
             "Stir in the butter and three heaped tablespoons of parmesan."),
            ("Friggete le foglie di salvia una alla volta, da un lato e dall'altro.",
             "Fry the sage leaves one at a time, on one side and then the other."),
        ],
        notes=("Il giorno dopo, con l'altra metà, fate le crocchette: ne vengono otto.",
               "The next day, make croquettes with the other half: it makes eight."),
        prep=("mezz'ora", "half an hour"), cook=("25 minuti", "25 minutes"),
        bad=[
            Bad("half lost", LINES, "half an onion", "an onion"),
            Bad("a swapped decimal mark", LINES, "1.5 litres", "15 litres"),
            Bad("a merged half dozen", LINES, "half a dozen", "a dozen"),
            Bad("a changed number word", STEPS, "five minutes", "fifteen minutes"),
            Bad("the two lost", STEPS, "for a minute or two", "for a minute"),
            Bad("one at a time made two", STEPS, "one at a time", "two at a time"),
            Bad("a dropped number word", STEPS, "three heaped tablespoons", "heaped tablespoons"),
            Bad("a changed number word", NOTES, "eight", "six"),
        ]),
]

FRENCH = [
    CorpusRecipe(
        "fr", ("Quatre-quarts breton aux pommes", "Breton Pound Cake with Apples"),
        lines=[
            ("4 œufs", "4 eggs"),
            ("250 g de farine T55", "250 g T55 flour"),
            ("250 g de beurre demi-sel", "250 g salted butter"),
            ("deux pommes, coupées en quatre", "two apples, quartered"),
            ("une demi-gousse de vanille", "half a vanilla pod"),
            ("2 cuillères à soupe et demie de rhum", "2 1/2 tablespoons rum"),
            ("1/2 sachet de levure chimique", "1/2 sachet of baking powder"),
            ("une pincée de sel", "a pinch of salt"),
        ],
        steps=[
            ("Préchauffez le four à 180 °C (thermostat 6).", "Preheat the oven to 180 °C (gas mark 6)."),
            ("Battez les œufs un par un avec le sucre, pendant deux à trois minutes.",
             "Beat the eggs one by one with the sugar, for two to three minutes."),
            ("Faites fondre le beurre à feu moyen, puis incorporez-en la moitié.",
             "Melt the butter over medium heat, then fold in half of it."),
            ("Versez dans un moule de 24 cm, rempli aux trois quarts.",
             "Pour into a 24 cm tin, filled three quarters full."),
            ("Enfournez pour trois quarts d'heure ; couvrez à mi-cuisson.",
             "Bake for three quarters of an hour; cover halfway through baking."),
        ],
        notes=("Il se garde quatre ou cinq jours. L'une de mes tantes y met du calvados.",
               "It keeps for four or five days. One of my aunts puts calvados in it."),
        prep=("un quart d'heure", "a quarter of an hour"), cook=("45 min", "45 min"),
        bad=[
            Bad("a changed figure", LINES, "4 eggs", "5 eggs"),
            Bad("a changed cut", LINES, "quartered", "halved"),
            Bad("the half lost", LINES, "2 1/2 tablespoons", "2 tablespoons"),
            Bad("half lost", LINES, "half a vanilla pod", "a vanilla pod"),
            Bad("a changed number word", STEPS, "two to three", "two to four"),
            Bad("three quarters changed", STEPS, "three quarters of an hour", "a quarter of an hour"),
            Bad("a dropped half", STEPS, "fold in half of it", "fold it in"),
            Bad("two values merged", NOTES, "four or five days", "forty-five days"),
        ]),
    CorpusRecipe(
        "fr", ("Blanquette de veau à l'ancienne", "Old-Fashioned Veal Blanquette"),
        lines=[
            ("1,2 kg d'épaule de veau", "1.2 kg veal shoulder"),
            ("1 500 ml d'eau", "1,500 ml water"),
            ("trois carottes", "three carrots"),
            ("un oignon piqué de deux clous de girofle", "an onion studded with two cloves"),
            ("une douzaine de petits oignons", "a dozen small onions"),
            ("20 cl de crème entière", "20 cl full-fat cream"),
            ("un demi-citron", "half a lemon"),
            ("deux jaunes d'œufs", "two egg yolks"),
        ],
        steps=[
            ("Mettez la viande dans l'eau froide, portez à ébullition et écumez deux fois.",
             "Put the meat in the cold water, bring to the boil and skim twice."),
            ("Ajoutez les carottes coupées en deux et l'oignon ; laissez mijoter une heure et demie.",
             "Add the carrots, halved, and the onion; simmer for an hour and a half."),
            ("Faites revenir les petits oignons une dizaine de minutes, à couvert.",
             "Cook the small onions for about ten minutes, covered."),
            ("Filtrez et faites réduire le bouillon de moitié.", "Strain the stock and reduce it by half."),
            ("Délayez les jaunes avec la crème et le jus du demi-citron ; ne laissez plus bouillir.",
             "Mix the yolks with the cream and the juice of the half lemon; do not let it boil again."),
        ],
        notes=("Pour six à huit personnes. Le lendemain, elle est deux fois meilleure.",
               "Serves six to eight. The next day it is twice as good."),
        prep=("25 min", "25 min"), cook=("1h45", "1h45"),
        bad=[
            Bad("a swapped decimal mark", LINES, "1.2 kg", "12 kg"),
            Bad("a thousands mark read as a decimal", LINES, "1,500 ml", "1.500 ml"),
            Bad("a changed number word", LINES, "two cloves", "three cloves"),
            Bad("a dozen changed", LINES, "a dozen small", "ten small"),
            Bad("the hour lost", STEPS, "an hour and a half", "half an hour"),
            Bad("twice made thrice", STEPS, "skim twice", "skim three times"),
            Bad("halved made quartered", STEPS, "halved", "quartered"),
            Bad("a dropped number", NOTES, "six to eight", "eight"),
        ]),
    CorpusRecipe(
        "fr", ("Tarte au citron meringuée", "Lemon Meringue Tart"),
        lines=[
            ("Pour la pâte : 200 g de farine, 100 g de beurre", "For the pastry: 200 g flour, 100 g butter"),
            ("1 œuf", "1 egg"),
            ("4 citrons non traités (n° 5)", "4 unwaxed lemons (no. 5)"),
            ("150 g de sucre + 2 c. à s.", "150 g sugar + 2 tbsp"),
            ("une tasse et demie de lait demi-écrémé", "a cup and a half of semi-skimmed milk"),
            ("3 blancs d'œufs", "3 egg whites"),
            ("un tiers de tasse de sucre glace", "a third of a cup of icing sugar"),
        ],
        steps=[
            ("Laissez reposer la pâte 1 h 30 au frais.", "Leave the pastry to rest for 1 h 30 in the fridge."),
            ("Étalez-la sur 3 mm d'épaisseur et foncez un moule de 26 cm.",
             "Roll it out 3 mm thick and line a 26 cm tin."),
            ("Zestez deux citrons, coupez-les en deux et pressez les quatre.",
             "Zest two lemons, cut them in half and squeeze all four."),
            ("Versez la crème dans le fond de tarte, à mi-hauteur, et enfournez 25 minutes à 160 °C.",
             "Pour the filling into the case, halfway up, and bake for 25 minutes at 160 °C."),
            ("Montez les blancs en neige ferme, ajoutez le sucre en trois fois.",
             "Whisk the whites to stiff peaks, adding the sugar in three goes."),
            ("Passez sous le gril une à deux minutes, en surveillant des deux côtés.",
             "Put under the grill for one to two minutes, watching both sides."),
        ],
        notes=("Le chocolat à 70 pour cent la remplace bien.", "70 percent chocolate is a good substitute."),
        prep=("trois quarts d'heure", "three quarters of an hour"), cook=("35 mn", "35 min"),
        bad=[
            Bad("an added amount", LINES, "1 egg", "1 egg, 1 yolk"),
            Bad("the cup lost", LINES, "a cup and a half of", "half a cup of"),
            Bad("a third made a quarter", LINES, "a third of a cup", "a quarter of a cup"),
            Bad("a changed time", STEPS, "1 h 30", "1 h 20"),
            Bad("the range lost", STEPS, "one to two minutes", "two minutes"),
            Bad("a number word changed", STEPS, "in three goes", "in two goes"),
            Bad("half lost", STEPS, "cut them in half and", "cut them and"),
            Bad("a changed percentage", NOTES, "70 percent", "17 percent"),
        ]),
]

GERMAN = [
    CorpusRecipe(
        "de", ("Omas Apfelkuchen vom Blech", "Grandma's Apple Traybake"),
        lines=[
            ("500 g Mehl (Type 405)", "500 g flour (Type 405)"),
            ("1.500 g Äpfel", "1,500 g apples"),
            ("0,25 l lauwarme Milch", "0.25 l lukewarm milk"),
            ("ein halber Würfel Hefe", "half a cube of yeast"),
            ("ein Ei", "1 egg"),
            ("eine Prise Salz", "a pinch of salt"),
            ("2 ½ EL Zimtzucker", "2 ½ tbsp cinnamon sugar"),
            ("ein paar Mandelblättchen", "a few flaked almonds"),
        ],
        steps=[
            ("Hefe in der Milch auflösen und eine Viertelstunde gehen lassen.",
             "Dissolve the yeast in the milk and leave to rise for a quarter of an hour."),
            ("Den Teig kneten und anderthalb Stunden ruhen lassen, bis er sich verdoppelt hat.",
             "Knead the dough and leave to rest for one and a half hours, until it has doubled."),
            ("Die Äpfel schälen, vierteln und in Spalten schneiden.",
             "Peel the apples, quarter them and cut into slices."),
            ("Bei mittlerer Hitze (180 °C) etwa fünfunddreißig Minuten backen.",
             "Bake at a medium heat (180 °C) for about thirty-five minutes."),
            ("Achten Sie darauf, dass der Boden nicht zu dunkel wird.",
             "Take care that the base does not get too dark."),
        ],
        notes=("Ergibt etwa zwanzig Stücke. Dazu passt halbfest geschlagene Sahne.",
               "Makes about twenty pieces. Softly whipped cream goes well with it."),
        prep=("eine Dreiviertelstunde", "three quarters of an hour"), cook=("35 Min.", "35 min."),
        bad=[
            Bad("a thousands mark read as a decimal", LINES, "1,500 g", "1.5 g"),
            Bad("a changed article", LINES, "1 egg", "2 eggs"),
            Bad("an added amount", LINES, "a few flaked", "2 tbsp flaked"),
            Bad("half lost", LINES, "2 ½ tbsp", "2 tbsp"),
            Bad("a quarter of an hour made a half", STEPS, "a quarter of an hour", "half an hour"),
            Bad("the half lost", STEPS, "one and a half hours", "one hour"),
            Bad("a changed cut", STEPS, "quarter them", "halve them"),
            Bad("a compound changed", STEPS, "thirty-five", "twenty-five"),
            Bad("three quarters lost", PREP, "three quarters of an hour", "an hour"),
        ]),
    CorpusRecipe(
        "de", ("Kartoffelsuppe mit Würstchen", "Potato Soup with Sausages"),
        lines=[
            ("1 kg mehligkochende Kartoffeln", "1 kg floury potatoes"),
            ("eine halbe Zwiebel", "half an onion"),
            ("zwei Zehen Knoblauch", "two cloves of garlic"),
            ("1 1/2 Liter Gemüsebrühe", "1 1/2 litres vegetable stock"),
            ("ein halbes Dutzend Wiener Würstchen", "half a dozen frankfurters"),
            ("ein Bund Suppengrün", "1 bunch of soup vegetables"),
            ("drei Viertel Becher Sahne", "three quarters of a tub of cream"),
        ],
        steps=[
            ("Die Kartoffeln schälen und in vier Teile schneiden.", "Peel the potatoes and cut into quarters."),
            ("Die Zwiebel ein bis zwei Minuten glasig dünsten.", "Soften the onion for one to two minutes."),
            ("Mit der Brühe ablöschen und eine halbe Stunde köcheln lassen.",
             "Add the stock and simmer for half an hour."),
            ("Die Hälfte der Suppe pürieren, die andere Hälfte stückig lassen.",
             "Purée half of the soup, leave the other half chunky."),
            ("Die Würstchen halbieren und auf beiden Seiten anbraten.",
             "Halve the sausages and brown them on both sides."),
        ],
        notes=("Reicht für vier hungrige Esser; am zweiten Tag schmeckt sie noch besser.",
               "Enough for four hungry eaters; on the second day it tastes even better."),
        prep=("20 Minuten", "20 minutes"), cook=("eine Stunde", "1 hour"),
        bad=[
            Bad("half lost", LINES, "half an onion", "an onion"),
            Bad("a changed number word", LINES, "two cloves", "ten cloves"),
            Bad("the whole lost", LINES, "1 1/2 litres", "1/2 litre"),
            Bad("half a dozen changed", LINES, "half a dozen", "a dozen"),
            Bad("the cut lost", STEPS, "cut into quarters", "cut up"),
            Bad("the range changed", STEPS, "one to two", "two to three"),
            Bad("a half made a quarter", STEPS, "the other half", "the other quarter"),
            Bad("both made one", STEPS, "on both sides", "on one side"),
            Bad("a changed hour", COOK, "1 hour", "2 hours"),
        ]),
    CorpusRecipe(
        "de", ("Vanillekipferl", "Vanilla Crescents"),
        lines=[
            ("zweihundertfünfzig Gramm Mehl", "two hundred and fifty grams of flour"),
            ("210 g kalte Butter", "210 g cold butter"),
            ("100 g gemahlene Mandeln", "100 g ground almonds"),
            ("2 Eigelb (Größe M)", "2 egg yolks (size M)"),
            ("das Mark einer halben Vanilleschote", "the seeds of half a vanilla pod"),
            ("1 Päckchen Vanillezucker (8 g)", "1 sachet vanilla sugar (8 g)"),
        ],
        steps=[
            ("Aus allen Zutaten einen Teig kneten und zwei Stunden kalt stellen.",
             "Knead all the ingredients into a dough and chill for two hours."),
            ("Den Teig halbieren und zu zwei Rollen von 3 cm Durchmesser formen.",
             "Halve the dough and shape into two rolls 3 cm in diameter."),
            ("In 1 cm dicke Scheiben schneiden und Kipferl formen.",
             "Cut into slices 1 cm thick and shape into crescents."),
            ("Bei 175 °C Ober-/Unterhitze 12 bis 15 Minuten backen.",
             "Bake at 175 °C, top and bottom heat, for 12 to 15 minutes."),
            ("Noch heiß in Puderzucker wälzen, am besten zweimal.",
             "Roll in icing sugar while still hot, ideally twice."),
        ],
        notes=("Halten sich in einer Dose bis zu drei Wochen. Die dritte Lage gut abdecken.",
               "They keep for up to three weeks in a tin. Cover the third layer well."),
        prep=("40 Min. + 2 Std. Kühlzeit", "40 min + 2 hours chilling"), cook=("15 Min.", "15 min"),
        bad=[
            Bad("a changed compound", LINES, "two hundred and fifty", "two hundred and fifteen"),
            Bad("half lost", LINES, "half a vanilla pod", "a vanilla pod"),
            Bad("a dropped amount", LINES, "vanilla sugar (8 g)", "vanilla sugar"),
            Bad("a changed number word", STEPS, "two hours", "three hours"),
            Bad("halve lost", STEPS, "Halve the dough and shape", "Shape"),
            Bad("twice made once", STEPS, "ideally twice", "ideally once"),
            Bad("two values merged", STEPS, "12 to 15 minutes", "1215 minutes"),
            Bad("an ordinal changed", NOTES, "third layer", "fourth layer"),
        ]),
]

SPANISH = [
    CorpusRecipe(
        "es", ("Tortilla de patatas de mi abuela", "My Grandmother's Spanish Omelette"),
        lines=[
            ("1 kg de patatas de tamaño medio", "1 kg medium-sized potatoes"),
            ("seis huevos", "six eggs"),
            ("media cebolla", "half an onion"),
            ("taza y media de aceite de oliva", "1 1/2 cups olive oil"),
            ("una cucharadita y media de sal", "a teaspoon and a half of salt"),
            ("un diente de ajo", "a clove of garlic"),
        ],
        steps=[
            ("Corta las patatas por la mitad y luego en láminas de 3 mm.",
             "Cut the potatoes in half and then into 3 mm slices."),
            ("Fríelas a fuego medio durante veinticinco minutos.",
             "Fry them over medium heat for twenty-five minutes."),
            ("Bate los huevos y añade las patatas y media taza del aceite.",
             "Beat the eggs and add the potatoes and half a cup of the oil."),
            ("Cuaja la tortilla a fuego medio-alto, dos o tres minutos por cada lado.",
             "Set the omelette over medium-high heat, two or three minutes on each side."),
            ("Dale la vuelta una vez, con un plato, y termina a fuego bajo.",
             "Turn it over once, with a plate, and finish over low heat."),
        ],
        notes=("Se puede hacer con hora y media de antelación. Para cuatro personas.",
               "It can be made an hour and a half ahead. Serves four."),
        prep=("15 min", "15 min"), cook=("40 min", "40 min"),
        bad=[
            Bad("a changed number word", LINES, "six eggs", "seven eggs"),
            Bad("half lost", LINES, "half an onion", "an onion"),
            Bad("the cup lost", LINES, "1 1/2 cups", "1/2 cup"),
            Bad("the half lost", LINES, "a teaspoon and a half of", "a teaspoon of"),
            Bad("a compound changed", STEPS, "twenty-five", "thirty-five"),
            Bad("the heat read as a half", STEPS, "over medium heat for", "over half heat for"),
            Bad("once made twice", STEPS, "over once", "over twice"),
            Bad("the hour lost", NOTES, "an hour and a half", "half an hour"),
        ]),
    CorpusRecipe(
        "es", ("Pastel de tres leches", "Tres Leches Cake"),
        lines=[
            ("5 huevos", "5 eggs"),
            ("1 y 1/2 tazas de harina", "1 1/2 cups flour"),
            ("1 taza y media de azúcar", "1 cup and a half of sugar"),
            ("1 lata (397 g) de leche condensada", "1 tin (397 g) condensed milk"),
            ("una lata de leche evaporada", "a tin of evaporated milk"),
            ("tres cuartos de taza de nata", "three quarters of a cup of cream"),
            ("media docena de fresas", "half a dozen strawberries"),
        ],
        steps=[
            ("Precalienta el horno a 180 °C, a temperatura media, con la rejilla en medio del horno.",
             "Preheat the oven to 180 °C, a medium temperature, with the rack in the middle of the oven."),
            ("Bate las claras a punto de nieve y añade las yemas una a una.",
             "Whisk the whites to stiff peaks and add the yolks one by one."),
            ("Hornea durante media hora; deja enfriar otra media hora.",
             "Bake for half an hour; leave to cool for another half an hour."),
            ("Mezcla las tres leches y vierte la mitad sobre el bizcocho.",
             "Mix the three milks and pour half over the sponge."),
            ("Espera once minutos y añade el resto en dos veces.",
             "Wait eleven minutes and add the rest in two goes."),
        ],
        notes=("Mejor de un día para otro. El setenta por ciento del secreto es la paciencia.",
               "Better the next day. Seventy percent of the secret is patience."),
        prep=("30 minutos", "30 minutes"), cook=("1 hora y 10 minutos", "1 hour and 10 minutes"),
        bad=[
            Bad("half lost", LINES, "1 1/2 cups flour", "1 cup flour"),
            Bad("the whole lost", LINES, "1 cup and a half of sugar", "half a cup of sugar"),
            Bad("three quarters changed", LINES, "three quarters of a cup", "a quarter of a cup"),
            Bad("half a dozen changed", LINES, "half a dozen strawberries", "half a strawberry"),
            Bad("a dropped number word", STEPS, "the three milks", "the milks"),
            Bad("a changed number word", STEPS, "eleven minutes", "twelve minutes"),
            Bad("the half dropped", STEPS, "pour half over", "pour over"),
            Bad("a changed percentage", NOTES, "Seventy", "Sixty"),
        ]),
    CorpusRecipe(
        "es", ("Lentejas con chorizo", "Lentils with Chorizo"),
        lines=[
            ("400 g de lentejas pardinas", "400 g brown lentils"),
            ("2 chorizos de unos 120 g cada uno", "2 chorizos of about 120 g each"),
            ("1/2 pimiento rojo", "1/2 red pepper"),
            ("un cuarto de kilo de tocino", "a quarter of a kilo of bacon"),
            ("1,75 l de agua", "1.75 l water"),
            ("dos cucharadas y media de pimentón", "two and a half tablespoons of paprika"),
            ("un par de hojas de laurel", "a couple of bay leaves"),
        ],
        steps=[
            ("Pica una cebolla y medio pimiento y sofríelos a fuego medio unos diez minutos.",
             "Chop an onion and half a pepper and fry them over medium heat for about ten minutes."),
            ("Añade las lentejas, el chorizo cortado en dos y el agua fría.",
             "Add the lentils, the chorizo cut in half and the cold water."),
            ("Cuece una hora a fuego lento, o tres cuartos de hora si son pequeñas.",
             "Simmer for one hour, or three quarters of an hour if they are small."),
            ("A media cocción, retira la tercera parte del caldo.",
             "Halfway through cooking, take out a third of the broth."),
            ("Pasa por la batidora una taza de lentejas y devuélvela a la olla.",
             "Blend a cup of the lentils and return it to the pot."),
        ],
        notes=("Con el doble de agua queda más caldosa. Aguanta de tres a cuatro días.",
               "With twice the water it is more soupy. It keeps for three to four days."),
        prep=("20 minutos", "20 minutes"), cook=("1 h 15 min", "1 h 15 min"),
        bad=[
            Bad("a swapped decimal mark", LINES, "1.75 l", "175 l"),
            Bad("a quarter made a half", LINES, "a quarter of a kilo", "half a kilo"),
            Bad("the half lost", LINES, "two and a half tablespoons", "two tablespoons"),
            Bad("half a pepper made whole", STEPS, "half a pepper", "a pepper"),
            Bad("an onion merged with the half", STEPS, "an onion and half a pepper", "1 1/2 onions and a pepper"),
            Bad("a changed cut", STEPS, "cut in half", "cut in quarters"),
            Bad("a changed hour", STEPS, "for one hour", "for three hours"),
            Bad("an ordinal part changed", STEPS, "a third of the broth", "a quarter of the broth"),
            Bad("twice made three times", NOTES, "twice the water", "three times the water"),
            Bad("a dropped number word", NOTES, "three to four days", "three days"),
        ]),
]

CORPUS = [*ITALIAN, *FRENCH, *GERMAN, *SPANISH]
