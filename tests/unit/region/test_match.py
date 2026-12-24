from pathlib import Path

import pytest

from recipeparser.core.region.match import Candidate, candidates, fold
from recipeparser.core.region.table import FoodTable, load_table
from recipeparser.models import StructuredIngredient

FIXTURE = Path(__file__).parents[2] / "fixtures" / "region" / "foods_fixture.yaml"


@pytest.fixture(scope="module")
def table() -> FoodTable:
    return load_table(FIXTURE)


def _line(name: str, text: str | None = None, index: int | None = 0, kind: str = "ingredient") -> StructuredIngredient:
    return StructuredIngredient(
        id=f"ing_{index}", kind=kind, name=name, fallback_string=text or name, line_index=index
    )


def _ids(found: list[Candidate]) -> list[tuple[int, tuple[str, ...]]]:
    return [(candidate.line_index, candidate.concept_ids) for candidate in found]


def test_matches_name_and_fallback(table: FoodTable) -> None:
    lines = [_line("cilantro", "a handful of leaves", 0), _line("herbs", "a bunch of cilantro", 1)]
    assert _ids(candidates(lines, "en", table)) == [(0, ("cay:cilantro",)), (1, ("cay:cilantro",))]


def test_heading_skipped(table: FoodTable) -> None:
    lines = [_line("For the double cream:", index=0, kind="heading"), _line("double cream", index=1)]
    assert _ids(candidates(lines, "en", table)) == [(1, ("cay:double-cream",))]


def test_longest_match_wins(table: FoodTable) -> None:
    found = candidates([_line("cream cheese", "200 g cream cheese")], "en", table)
    assert found == [Candidate(0, ("cay:cream-cheese",), "cream cheese", "200 g cream cheese")]


def _with_cream(table: FoodTable) -> FoodTable:
    """``table`` where "cream", which starts "cream cheese", is a name of its own."""
    data = table.model_dump()
    data["concepts"]["cay:double-cream"]["names"]["en"] += ({"text": "cream"},)
    return FoodTable.model_validate(data)


def test_longest_name_wins_at_the_same_start(table: FoodTable) -> None:
    found = candidates([_line("cream cheese", "200 g cream cheese")], "en", _with_cream(table))
    assert _ids(found) == [(0, ("cay:cream-cheese",))]


def test_longest_match_is_judged_across_name_and_fallback(table: FoodTable) -> None:
    found = candidates([_line("cream", "200 g cream cheese")], "en", _with_cream(table))
    assert found == [Candidate(0, ("cay:cream-cheese",), "cream cheese", "200 g cream cheese")]


def test_a_short_name_standing_alone_in_the_other_text_stays(table: FoodTable) -> None:
    found = candidates([_line("cream", "cream cheese, and cream to serve")], "en", _with_cream(table))
    assert _ids(found) == [(0, ("cay:double-cream", "cay:cream-cheese"))]


@pytest.mark.parametrize("text", ["cream cheese, plus cream to serve", "200 g cream cheese or cream"])
def test_a_short_name_standing_alone_in_the_fallback_stays(table: FoodTable, text: str) -> None:
    found = candidates([_line("cream cheese", text)], "en", _with_cream(table))
    assert _ids(found) == [(0, ("cay:double-cream", "cay:cream-cheese"))]


def test_shorter_name_inside_a_longer_one_is_dropped(table: FoodTable) -> None:
    found = candidates([_line("heavy whipping cream")], "en", table)
    assert _ids(found) == [(0, ("cay:heavy-cream",))]


def test_two_foods_in_one_line_are_both_choices(table: FoodTable) -> None:
    found = candidates([_line("cilantro or scallions")], "en", table)
    assert found == [Candidate(0, ("cay:cilantro", "cay:scallion"), "cilantro, scallions", "cilantro or scallions")]


def test_one_name_of_two_concepts_gives_both(table: FoodTable) -> None:
    data = table.model_dump()
    for concept_id, region in (("cay:cilantro", "US"), ("cay:scallion", "GB")):
        data["concepts"][concept_id]["names"]["en"] = [{"text": "greens", "regions": [region]}]
    shared = FoodTable.model_validate(data)
    found = candidates([_line("greens")], "en", shared)
    assert _ids(found) == [(0, ("cay:cilantro", "cay:scallion"))]
    # Same version string, other names: the first table's compiled pattern must not be reused.
    assert candidates([_line("greens")], "en", table) == []


def test_recognise_only_name_is_matched(table: FoodTable) -> None:
    assert _ids(candidates([_line("pink salt")], "en", table)) == [(0, ("cay:cure-1",))]


def test_name_ending_in_a_symbol(table: FoodTable) -> None:
    assert _ids(candidates([_line("Prague Powder #1")], "en", table)) == [(0, ("cay:cure-1",))]
    assert candidates([_line("Prague Powder #12")], "en", table) == []


def test_line_text_is_the_name_where_the_fallback_is_empty(table: FoodTable) -> None:
    line = StructuredIngredient(id="ing_0", kind="ingredient", name="cilantro", fallback_string="", line_index=0)
    assert [found.line_text for found in candidates([line], "en", table)] == ["cilantro"]


def test_word_boundary(table: FoodTable) -> None:
    assert candidates([_line("cilantros-free scallionette")], "en", table) == [
        Candidate(0, ("cay:cilantro",), "cilantros", "cilantros-free scallionette")
    ]


def test_accent_and_case_fold(table: FoodTable) -> None:
    assert fold("  CRÈME \u2018fraîche\u2019\u00a0 D\u2019Isigny ", "fr") == "creme 'fraiche' d'isigny"
    found = candidates([_line("NITRITPOKELSALZ")], "de", table)
    assert _ids(found) == [(0, ("cay:nitrite-curing-salt",))]


def test_plural(table: FoodTable) -> None:
    assert _ids(candidates([_line("scallions", "3 scallions")], "en", table)) == [(0, ("cay:scallion",))]


def test_plural_is_english_only(table: FoodTable) -> None:
    assert candidates([_line("Korianders")], "de", table) == []


def test_original_language_line(table: FoodTable) -> None:
    lines = [_line("coriander leaves", index=0)]
    found = candidates(lines, "en", table, original_lines=["Koriander"], original_language="de")
    assert _ids(found) == [(0, ("cay:cilantro",))]


def test_original_match_is_unioned_by_line_index(table: FoodTable) -> None:
    lines = [_line("scallions", index=1), _line("herb", index=0)]
    found = candidates(lines, "en", table, original_lines=["Koriander", "Backpulver"], original_language="de")
    assert _ids(found) == [(0, ("cay:baking-powder", "cay:scallion")), (1, ("cay:cilantro",))]


def test_candidate_index_is_the_position_and_an_unindexed_line_has_no_original(table: FoodTable) -> None:
    lines = [_line("scallions", index=1), _line("cilantro", index=None)]
    found = candidates(lines, "en", table, original_lines=["Koriander", "Backpulver"], original_language="de")
    assert _ids(found) == [(0, ("cay:baking-powder", "cay:scallion")), (1, ("cay:cilantro",))]


def test_original_lines_need_their_language(table: FoodTable) -> None:
    with pytest.raises(ValueError, match="original_language"):
        candidates([_line("herb")], "en", table, original_lines=["Koriander"])


def test_no_match_no_candidate(table: FoodTable) -> None:
    assert candidates([_line("plain water", "1 cup water")], "en", table) == []
