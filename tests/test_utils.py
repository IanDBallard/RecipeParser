"""Unit tests for recipeparser.utils — title_case() function."""

from recipeparser.utils import title_case


class TestTitleCase:
    """Tests for the title_case() utility function."""

    # ------------------------------------------------------------------
    # Basic capitalisation
    # ------------------------------------------------------------------

    def test_simple_title_case(self):
        assert title_case("chocolate chip cookies") == "Chocolate Chip Cookies"

    def test_all_caps_input(self):
        assert title_case("CHOCOLATE CHIP COOKIES") == "Chocolate Chip Cookies"

    def test_already_correct(self):
        assert title_case("Chocolate Chip Cookies") == "Chocolate Chip Cookies"

    def test_mixed_case_input(self):
        assert title_case("cHoCoLaTe ChIp CoOkIeS") == "Chocolate Chip Cookies"

    # ------------------------------------------------------------------
    # Stop words
    # ------------------------------------------------------------------

    def test_stop_word_in_middle(self):
        assert title_case("macaroni and cheese") == "Macaroni and Cheese"

    def test_multiple_stop_words(self):
        assert title_case("bread and butter with jam") == "Bread and Butter with Jam"

    def test_stop_word_at_start_is_capitalised(self):
        assert title_case("a tale of two cities") == "A Tale of Two Cities"

    def test_stop_word_at_end_is_capitalised(self):
        # "of" is a stop word but must be capitalised when it is the last word
        assert title_case("what dreams are made of") == "What Dreams Are Made Of"

    def test_preposition_in_middle(self):
        assert title_case("chicken in a pot") == "Chicken in a Pot"

    def test_conjunction_in_middle(self):
        assert title_case("fish or chips") == "Fish or Chips"

    # ------------------------------------------------------------------
    # Acronym / abbreviation preservation
    # ------------------------------------------------------------------

    def test_all_caps_abbreviation_preserved(self):
        assert title_case("BBQ chicken wings") == "BBQ Chicken Wings"

    def test_city_abbreviation_preserved(self):
        assert title_case("NYC style pizza") == "NYC Style Pizza"

    def test_abbreviation_in_all_caps_source(self):
        # Source is all-caps but BBQ should stay as-is
        assert title_case("BBQ CHICKEN WINGS") == "BBQ Chicken Wings"

    # ------------------------------------------------------------------
    # Hyphenated compounds
    # ------------------------------------------------------------------

    def test_hyphenated_compound(self):
        assert title_case("pan-fried chicken") == "Pan-Fried Chicken"

    def test_hyphenated_all_caps(self):
        assert title_case("PAN-FRIED CHICKEN") == "Pan-Fried Chicken"

    def test_hyphenated_stop_word_in_compound(self):
        # "in" is a stop word but inside a hyphenated compound it should be capitalised
        # (it's not the first word of the compound, but it's a meaningful part)
        result = title_case("stir-in sauce")
        # "stir-in" — "in" is a stop word but it's part of a compound; first part capitalised
        assert result == "Stir-In Sauce"

    def test_multiple_hyphens(self):
        # Inner stop words stay lowercase; the first and last parts are capitalised.
        assert title_case("slow-and-low BBQ ribs") == "Slow-and-Low BBQ Ribs"

    # ------------------------------------------------------------------
    # Whitespace handling
    # ------------------------------------------------------------------

    def test_leading_trailing_whitespace(self):
        assert title_case("  chocolate chip cookies  ") == "Chocolate Chip Cookies"

    def test_multiple_internal_spaces(self):
        assert title_case("chocolate  chip   cookies") == "Chocolate Chip Cookies"

    def test_single_word(self):
        assert title_case("cookies") == "Cookies"

    def test_single_word_all_caps(self):
        assert title_case("COOKIES") == "Cookies"

    # ------------------------------------------------------------------
    # Edge cases
    # ------------------------------------------------------------------

    def test_empty_string(self):
        assert title_case("") == ""

    def test_whitespace_only(self):
        assert title_case("   ") == "   "

    def test_single_character(self):
        assert title_case("a") == "A"

    def test_numbers_in_title(self):
        assert title_case("30-minute chicken soup") == "30-Minute Chicken Soup"

    def test_apostrophe_in_word(self):
        # Apostrophes inside words should not break capitalisation
        result = title_case("grandma's apple pie")
        assert result == "Grandma's Apple Pie"

    def test_book_source_string(self):
        """Simulates the book_source 'Title — Author' pattern used in export.py."""
        assert title_case("THE JOY OF COOKING — IRMA S. ROMBAUER") == "The Joy of Cooking — Irma S. Rombauer"

    def test_real_world_all_caps_recipe(self):
        assert title_case("CLASSIC BEEF STEW WITH VEGETABLES") == "Classic Beef Stew with Vegetables"

    def test_real_world_lowercase_url_recipe(self):
        assert title_case("easy one-pot pasta with garlic and olive oil") == (
            "Easy One-Pot Pasta with Garlic and Olive Oil"
        )

    def test_two_word_title(self):
        assert title_case("beef stew") == "Beef Stew"

    def test_stop_word_only_title(self):
        # A title that is just a stop word — must still be capitalised (first == last)
        assert title_case("a") == "A"

    # ------------------------------------------------------------------
    # Every stored title passes through title_case (title-case titles ruling)
    # ------------------------------------------------------------------

    def test_word_led_by_punctuation_capitalises_its_first_letter(self):
        assert title_case("CHICKEN CURRY (VEGAN)") == "Chicken Curry (Vegan)"
        assert title_case('"BEST EVER" BROWNIES') == '"Best Ever" Brownies'

    def test_word_after_a_colon_is_capitalised(self):
        assert title_case("TACOS: THE BEST") == "Tacos: The Best"
        assert title_case("tacos: a love story") == "Tacos: A Love Story"

    def test_short_caps_word_in_a_mixed_case_title_is_an_acronym(self):
        assert title_case("BLT sandwich") == "BLT Sandwich"
        assert title_case("Pork with XO sauce") == "Pork with XO Sauce"

    def test_long_caps_word_in_a_mixed_case_title_is_recased(self):
        assert title_case("BEST EVER chocolate cake") == "Best Ever Chocolate Cake"

    def test_caps_stop_word_in_a_mixed_case_title_is_not_an_acronym(self):
        assert title_case("Chicken IN a Pot") == "Chicken in a Pot"

    def test_short_caps_word_in_an_all_caps_title_is_recased(self):
        assert title_case("HOT POT") == "Hot Pot"

    def test_mc_and_mac_names_keep_their_inner_capital(self):
        assert title_case("McDonald's-style fries") == "McDonald's-Style Fries"
        assert title_case("Chicken MacArthur") == "Chicken MacArthur"

    def test_lowercase_led_brand_keeps_its_shape(self):
        assert title_case("eBay find: lemon bars") == "eBay Find: Lemon Bars"

    def test_hyphenated_parts_follow_the_mixed_case_rules(self):
        assert title_case("BBQ-glazed ribs") == "BBQ-Glazed Ribs"

    def test_inner_stop_words_of_a_hyphenated_compound_stay_lowercase(self):
        assert title_case("Sweet-and-sour Pork") == "Sweet-and-Sour Pork"
        assert title_case("crossing-the-river choy sum") == "Crossing-the-River Choy Sum"

    def test_la_is_a_word_not_los_angeles(self):
        assert title_case("Scallops a la Plancha") == "Scallops a la Plancha"
        assert title_case("PORK CHOPS A LA JAFFREY") == "Pork Chops a la Jaffrey"

    def test_foreign_particles_stay_lowercase_mid_title(self):
        assert title_case("Perfect Chilli con Carne") == "Perfect Chilli con Carne"
        assert title_case("Spaghetti Aglio e Olio") == "Spaghetti Aglio e Olio"
        assert title_case("NUSSTORTE VON HAMMERSTEIN") == "Nusstorte von Hammerstein"
        assert title_case("EMPANADILLAS DE SARDINILLAS") == "Empanadillas de Sardinillas"

    def test_a_particle_the_writer_capitalised_in_a_mixed_case_title_is_kept(self):
        assert title_case("Ma La Xiang Guo") == "Ma La Xiang Guo"
        assert title_case("Salad De Aguacate Y Tomate") == "Salad De Aguacate Y Tomate"

    def test_a_short_caps_word_inside_a_caps_run_is_not_an_acronym(self):
        assert title_case("QUARKKUCHEN MIT MANDARINEN Mandarin Orange Cheesecake") == (
            "Quarkkuchen mit Mandarinen Mandarin Orange Cheesecake")
        assert title_case("BENGALI CHOLAR DAL Creamy Dal") == "Bengali Cholar Dal Creamy Dal"
        assert title_case("Noodle Soup (GAENG JUED WOON SEN)") == "Noodle Soup (Gaeng Jued Woon Sen)"


class TestTitleCaseLiveLibraryEdges:
    """Six faults the owner's backfill plan of 2026-10-04 showed, each from a live title."""

    def test_an_accented_first_letter_is_capitalised(self):
        assert title_case("Salted caramel & coffee éclairs") == "Salted Caramel & Coffee Éclairs"

    def test_a_french_elision_keeps_its_article_lowercase(self):
        assert title_case("Choucroute Garnie à l'Alsacienne (Alsatian Braised Sauerkraut)") == (
            "Choucroute Garnie à l'Alsacienne (Alsatian Braised Sauerkraut)"
        )

    def test_an_elision_that_opens_the_title_is_capitalised(self):
        assert title_case("l'oignon soup") == "L'Oignon Soup"

    def test_the_word_after_an_em_dash_starts_a_phrase(self):
        assert title_case("Tandoori chicken—my version") == "Tandoori Chicken—My Version"
        assert title_case("Duck—stuffed and roasted") == "Duck—Stuffed and Roasted"

    def test_a_brands_inner_capital_is_kept(self):
        assert title_case("Epic New York Cheesecake From BraveTart") == "Epic New York Cheesecake from BraveTart"

    def test_the_word_after_a_spaced_dash_starts_a_phrase(self):
        assert title_case("Butterscotch Blondies - the best") == "Butterscotch Blondies - The Best"

    def test_hindi_and_german_particles_stay_lowercase(self):
        assert title_case("Khare masale ka gosht (meat with whole spices)") == (
            "Khare Masale ka Gosht (Meat with Whole Spices)"
        )
        assert title_case("Kala chana aur aloo (black chickpeas with potatoes)") == (
            "Kala Chana aur Aloo (Black Chickpeas with Potatoes)"
        )
        assert title_case("KÄSEKUCHEN OHNE BODEN Crustless Quark Cheesecake") == (
            "Käsekuchen ohne Boden Crustless Quark Cheesecake"
        )

    def test_a_particle_inside_a_hyphenated_name_stays_lowercase(self):
        assert title_case("Gajar-ka-halva") == "Gajar-ka-Halva"
        assert title_case("Potato patties (aloo-ki-tikiya)") == "Potato Patties (Aloo-ki-Tikiya)"

    def test_gf_and_df_are_acronyms(self):
        assert title_case("Fudgy Gluten Free Brownies - gf and df") == "Fudgy Gluten Free Brownies - GF and DF"

    def test_a_capitalised_word_opening_brackets_stays_capitalised(self):
        assert title_case("Verdens Beste Kake (The World’s Best Cake)") == "Verdens Beste Kake (The World’s Best Cake)"

    def test_a_lowercase_word_opening_brackets_stays_lowercase(self):
        assert title_case("Baris (or vadees) with eggplant") == "Baris (or Vadees) with Eggplant"
