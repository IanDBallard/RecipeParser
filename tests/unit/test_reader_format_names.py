from recipeparser.exceptions import RecipeParserError, UnknownReaderError, UnsupportedUploadError
from recipeparser.io.readers import _html_library, crouton, mela, paprika, recipe_keeper


def test_reader_names_are_public_and_unchanged():
    assert (mela.LABEL, mela.ENTRY_LABEL, mela.ENTRY_SUFFIX) == ("Mela export", "Mela recipe", ".melarecipe")
    assert (crouton.LABEL, crouton.ENTRY_LABEL, crouton.ENTRY_SUFFIX) == ("Crouton export", "Crouton recipe", ".crumb")
    assert paprika.LABEL == "Paprika export"
    assert (recipe_keeper.LABEL, _html_library.HTML_NAME, recipe_keeper.DETAILS_CLASS) == (
        "Recipe Keeper export",
        "recipes.html",
        "recipe-details",
    )


def test_new_errors_are_recipeparser_errors():
    assert issubclass(UnsupportedUploadError, RecipeParserError)
    assert issubclass(UnknownReaderError, RecipeParserError)
