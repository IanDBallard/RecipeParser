from recipeparser.core.models import InputType


def test_plain_text_types_are_todays():
    assert {t for t in InputType if t.plain_text} == {
        InputType.PAPRIKA_LEGACY, InputType.MELA, InputType.RECIPE_KEEPER,
        InputType.PLAN_TO_EAT, InputType.JSON_LD,
        InputType.COPY_ME_THAT, InputType.CROUTON}
