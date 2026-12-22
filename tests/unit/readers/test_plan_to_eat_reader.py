import csv
from pathlib import Path

import pytest

from recipeparser.core.models import InputType
from recipeparser.exceptions import PlanToEatExtractionError
from recipeparser.io.readers._recipe_text import recipe_text
from recipeparser.io.readers.plan_to_eat import PlanToEatReader

FIXTURE = str(Path(__file__).resolve().parents[2] / "fixtures" / "plan-to-eat-synthetic.csv")


def _write(tmp_path, rows, raw=None):
    path = tmp_path / "book.csv"
    if raw is not None:
        path.write_bytes(raw)
    else:
        with open(path, "w", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerows(rows)
    return str(path)


def _read(source=FIXTURE):
    return PlanToEatReader().read(source)


def test_reads_one_chunk_per_recipe_row():
    chunks = _read()
    assert [c.label for c in chunks] == ["Weeknight Lentil Soup", "Plain Toast", "Ideas for later"]


def test_chunk_text_layout():
    text = _read()[0].text
    assert text == recipe_text(
        "Weeknight Lentil Soup",
        '1 cup red lentils\n2 carrots, diced\n1 "heaped" tsp cumin',
        "Simmer the lentils with the carrots and cumin.\nSeason and serve.",
        facts=(("Servings", "4"), ("Yield", "2 quarts")),
    )
    assert "\r" not in text


def test_times():
    first, second = _read()[0], _read()[1]
    assert first.meta.prep_time == "15 minutes"
    assert first.meta.cook_time == "1 hr 15 min"
    assert first.meta.total_time is None
    assert (second.meta.prep_time, second.meta.cook_time, second.meta.total_time) == (None, None, None)


def test_source_url_photo_rating_nutrition():
    first, second = _read()[0], _read()[1]
    assert first.source_url == "https://example.com/lentil-soup"
    assert first.image_url == "https://example.com/lentil.jpg"
    assert first.citation.title == "Family notebook"
    assert first.meta.rating == 4
    assert first.meta.description == "A pantry soup."
    assert first.meta.nutritional_info == "Calories: 312\nFat: 9 g\nProtein: 18 g"
    assert second.source_url is None
    assert second.image_url is None
    assert second.meta.rating is None


def test_input_type_is_plain_text():
    assert all(c.input_type == InputType.PLAN_TO_EAT for c in _read())
    assert InputType.PLAN_TO_EAT.plain_text


def test_row_without_recipe_text_is_skipped():
    assert _read()[2].skip_reason == "Ideas for later: has no recipe text"


def test_headers_match_ignoring_case_and_spacing(tmp_path):
    path = _write(tmp_path, [["TITLE", "Ingredients ", "Prep  Time"], ["Tea", "water", "5"]])
    (chunk,) = _read(path)
    assert chunk.label == "Tea"
    assert "water" in chunk.text
    assert chunk.meta.prep_time == "5 min"


def test_not_a_plan_to_eat_export(tmp_path):
    with pytest.raises(PlanToEatExtractionError, match=r"^is not a Plan to Eat export\.$"):
        _read(_write(tmp_path, [["Date", "Amount", "Payee"], ["2026-01-01", "3", "Bob"]]))
    with pytest.raises(PlanToEatExtractionError, match=r"^is not a Plan to Eat export\.$"):
        _read(_write(tmp_path, [], raw=b""))


def test_header_only_contains_no_recipes(tmp_path):
    with pytest.raises(PlanToEatExtractionError, match=r"^contains no recipes\.$"):
        _read(_write(tmp_path, [["Title", "Ingredients"]]))
    with pytest.raises(PlanToEatExtractionError, match=r"^contains no recipes\.$"):
        _read(_write(tmp_path, [["Title", "Ingredients"], ["Only a title", ""]]))


def test_long_cell_within_reader_limit(tmp_path):
    long = "x" * 200_000
    (chunk,) = _read(_write(tmp_path, [["Title", "Directions"], ["Big", long]]))
    assert long in chunk.text


def test_csv_error_is_unreadable(tmp_path):
    before = csv.field_size_limit()
    path = _write(tmp_path, [["Title", "Directions"], ["Huge", "x" * 1_000_001]])
    with pytest.raises(PlanToEatExtractionError, match=r"^could not be read as a CSV file\.$"):
        _read(path)
    assert csv.field_size_limit() == before


def test_undecodable_byte_is_replaced(tmp_path):
    raw = b"Title,Ingredients\r\nCaf\x96 au lait,milk\r\n"
    (chunk,) = _read(_write(tmp_path, [], raw=raw))
    assert "�" in chunk.label


def test_crlf_inside_a_quoted_cell_splits_cleanly(tmp_path):
    raw = b'Title,Ingredients,Directions\r\nToast,bread,"Slice.\r\nToast.\r\nButter."\r\n'
    (chunk,) = _read(_write(tmp_path, [], raw=raw))
    assert "Directions:\nSlice.\nToast.\nButter." in chunk.text
    assert "\r" not in chunk.text


def test_an_open_quote_fails_the_read(tmp_path):
    path = _write(tmp_path, None, raw=b'Title,Ingredients,Directions\r\nA,eggs,"Beat.\r\nB,flour,Mix\r\n')
    with pytest.raises(PlanToEatExtractionError, match=r"^could not be read as a CSV file\.$"):
        _read(path)


def test_nutrition_lines_use_fixed_names(tmp_path):
    path = _write(tmp_path, [["title", "ingredients", "SATURATED  FAT", "calories"], ["Tea", "water", "3 g", "5"]])
    (chunk,) = _read(path)
    assert chunk.meta.nutritional_info == "Calories: 5\nSaturated Fat: 3 g"


def test_only_ascii_digits_are_minutes(tmp_path):
    path = _write(tmp_path, [["Title", "Ingredients", "Prep Time"], ["Tea", "water", "\u00b2"]])
    (chunk,) = _read(path)
    assert chunk.meta.prep_time == "\u00b2"


def test_an_http_photo_link_is_dropped(tmp_path):
    path = _write(tmp_path, [["Title", "Ingredients", "Photo Url", "Url"],
                             ["Tea", "water", "http://example.com/tea.jpg", "http://example.com/tea"]])
    (chunk,) = _read(path)
    assert chunk.image_url is None
    assert chunk.source_url == "http://example.com/tea"


HEADINGS_FIXTURE = str(Path(__file__).resolve().parents[2] / "fixtures" / "plan-to-eat-headings-synthetic.csv")


def test_a_comma_line_is_a_section_heading_written_as_its_name_alone():
    # Plan to Eat writes a section heading as a line that starts with a comma. It is written the way the
    # Crouton reader writes a section: its name alone on its own line. Lines before the first heading stay
    # as they are, a heading with nothing under it stays, and a comma inside a line is untouched.
    (chunk,) = _read(HEADINGS_FIXTURE)
    assert chunk.text == recipe_text(
        "Layered Bean Bake",
        "1 tbsp oil\nFor the beans\n2 cups black beans, rinsed\n1 tsp cumin\n"
        "For the topping\n1 cup cheese, grated\nTo serve",
        "Heat the oven.\nAssemble\nLayer the beans and cheese.\nBake 20 minutes.",
        facts=(("Servings", "4"), ("Yield", "")),
    )


@pytest.mark.parametrize("line", [",", " , ", ",\t"])
def test_a_line_that_is_only_a_comma_is_dropped(tmp_path, line):
    path = _write(tmp_path, [["Title", "Ingredients"], ["Toast", f"1 slice bread\n{line}\n1 tsp butter"]])
    (chunk,) = _read(path)
    assert chunk.text == recipe_text(
        "Toast", "1 slice bread\n1 tsp butter", "", facts=(("Servings", ""), ("Yield", ""))
    )


def test_a_cell_of_headings_alone_is_still_a_recipe(tmp_path):
    path = _write(tmp_path, [["Title", "Ingredients"], ["Later", ", Sauce\n,"]])
    (chunk,) = _read(path)
    assert chunk.skip_reason is None
    assert chunk.text == recipe_text("Later", "Sauce", "", facts=(("Servings", ""), ("Yield", "")))
