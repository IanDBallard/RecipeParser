"""An archive's second measures and facts (Cayenne's measure facts design, "Old archives").

A restore runs no REFINE, so the reader reads each line's second measure from its words, settles a line that
held one against what it held, ignores the old pair, and drops what no line may store (measure facts step 5
design, goal 6).
"""

from __future__ import annotations

import copy
import gzip
import json
import logging
import time
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from recipeparser import config
from recipeparser.adapters.job_sink import JobSink
from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.fsm import PipelineController
from recipeparser.core.measure_facts import (
    also_measure,
    check_facts,
    drop_bad_facts,
    due,
    dump_lines,
    read_archive_line,
)
from recipeparser.core.models import Chunk
from recipeparser.core.pipeline import RecipePipeline, chunk_calls_ai, chunk_stages
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.models import MEASURE_FIELDS, StructuredIngredient

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

NULLS: Dict[str, Any] = dict.fromkeys(MEASURE_FIELDS)
#: The old pair an archive holds: read past, and no longer written (measure facts step 5).
PAIR = ("converted_amount", "converted_unit", "is_ai_converted")
VECTOR = [0.1] * 1536


def _old(line: str, amount: Any = None, unit: Any = None, pair: Any = (None, None, False), **over: Any) -> Dict:
    """A line as an archive from before the measure facts holds it."""
    return {
        "id": "ing_01", "kind": "ingredient", "amount": amount, "unit": unit, "name": "n", "fallback_string": line,
        "converted_amount": pair[0], "converted_unit": pair[1], "is_ai_converted": pair[2], "state": None,
        "line_index": 0, **over,
    }


def _new(line: str, amount: Any = None, unit: Any = None, pair: Any = (None, None, False), **over: Any) -> Dict:
    """A line as an archive that holds the new keys has it; the pair beside them is the changeover's."""
    return {**_old(line, amount, unit, pair), **NULLS, **over}


def _read(tmp_path: Path, lines: Any, embedding: Optional[List[float]] = VECTOR) -> Chunk:
    meta = {
        "title": "Pie", "base_servings": 4, "categories": [], "grid_categories": {},
        "structured_ingredients": lines, "tokenized_directions": [{"step": 1, "kind": "step", "text": "Mix."}],
    }
    if embedding is not None:
        meta["embedding"] = embedding
    path = tmp_path / "old.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("pie.paprikarecipe", gzip.compress(json.dumps({"name": "Pie", "_cayenne_meta": meta}).encode()))
    (chunk,) = PaprikaReader().read(str(path))
    return chunk


def _restored(tmp_path: Path, lines: Any) -> List[Dict[str, Any]]:
    chunk = _read(tmp_path, lines)
    assert chunk.skip_reason is None
    return dump_lines(chunk.pre_parsed.structured_ingredients)


def _facts(line: Dict[str, Any]) -> Dict[str, Any]:
    return {k: line[k] for k in MEASURE_FIELDS if line[k] is not None}


# ---------------------------------------------------------------------------
# read_archive_line: an archive's lines by their words
# ---------------------------------------------------------------------------


def _also(line: Dict[str, Any]) -> tuple:
    return line["also_amount"], line["also_unit"], line["also_each"]


@pytest.mark.parametrize(
    ("line", "also"),
    [
        # the line's own words, whatever the pair beside them says
        (_old("1 cup (240 g) flour", 1, "cup", (240, "g", False)), (240, "g", None)),
        (_old("2 (5-pound) chickens", 2, None, (5, "pound", False)), (5, "pound", "each")),
        (_old("2 limes (60 ml)", 2, None, (60, "ml", False)), (60, "ml", None)),  # the words do not settle it
        (_old("1 (14-ounce/400 g) can", 1, "can", (400, "g", False)), (14, "ounce", "each")),
        (_old("2 (5-pound) chickens", "2", None, ("5", "pound", False)), (5, "pound", "each")),  # as the model reads
        (_old("2 (5-pound) chickens", 2), (5, "pound", "each")),  # no pair at all
        # a pair the line does not write is nothing, the AI's and the writer's alike
        (_old("1 cup flour", 1, "cup", (120, "g", True)), None),
        (_old("1 cup flour", 1, "cup", (120, "g", False)), None),
        (_old("CAKE (240 g)", 1, "cup", (240, "g", False), kind="heading"), None),
        (_old("Flour (240 g)", None, None, (240, "g", False)), None),
        (_old("2 limes", 2), None),
    ],
)
def test_a_line_with_no_facts_reads_by_its_words(line: Dict[str, Any], also: Optional[tuple]) -> None:
    before = copy.deepcopy(line)
    got, reread = read_archive_line(line)
    amount, unit, each = also or (None, None, None)
    assert got == {**before, **NULLS, "also_amount": amount, "also_unit": unit, "also_each": each}
    assert reread is False  # it held no second measure
    assert line == before
    askable = got["kind"] == "ingredient" and got["amount"] is not None
    assert due([StructuredIngredient.model_validate(got)]) is askable  # no food, so due when it can be asked


def test_words_the_ai_answered_for_are_still_the_writers() -> None:
    """The AI's pair is nothing; the size the line itself writes is the writer's all the same."""
    got, _ = read_archive_line(_old("2 (5-pound) chickens", 2, None, (2268, "g", True)))
    assert _also(got) == (5, "pound", "each")


@pytest.mark.parametrize("by_the_ai", [False, True])
def test_the_ais_pair_and_the_writers_are_both_ignored(by_the_ai: bool) -> None:
    got, _ = read_archive_line(_old("1 cup/200 g flour", 1, "cup", (200, "g", by_the_ai)))
    assert _also(got) == (200, "g", None)  # the words write it
    got, _ = read_archive_line(_old("1 cup/200 g flour", 1, "cup", (999, "kg", by_the_ai)))
    assert _also(got) == (200, "g", None)
    got, _ = read_archive_line(_new("1 cup flour", 1, "cup", (120, "g", by_the_ai), measure_food="flour"))
    assert _also(got) == (None, None, None)


def test_a_line_with_facts_is_settled_against_the_files_values() -> None:
    held = _new("2 onions (300 g)", 2, None, also_amount=300, also_unit="g", also_each="each", measure_food="onions")
    got, reread = read_archive_line(held)
    assert got == held and reread is False
    assert all(got[name] is held[name] for name in ("also_amount", "also_unit", "also_each"))

    moved = {**held, "fallback_string": "2 onions (400 g)"}
    got, reread = read_archive_line(moved)
    assert got == {**moved, "also_amount": 400, "also_unit": "g", "also_each": None} and reread is True

    said = {**held, "fallback_string": "2 onions (300 g in total)"}
    got, reread = read_archive_line(said)
    assert _also(got) == (300, "g", "total") and reread is True


def test_a_line_with_facts_and_no_second_measure_gains_the_words() -> None:
    changeover = _new("2 (5-pound) chickens", 2, None, (9, "pound", False), g_each=2268.0, measure_food="chickens")
    got, reread = read_archive_line(changeover)
    assert got == {**changeover, "also_amount": 5, "also_unit": "pound", "also_each": "each"}
    assert reread is False  # nothing held changed


@pytest.mark.parametrize(
    ("key", "reread"),
    [({"also_amount": 9}, True), ({"also_unit": "lb"}, True), ({"also_each": "unknown"}, True),
     ({"g_per_ml": 0.5}, False), ({"g_each": 2268.0}, False), ({"measure_food": "chickens"}, False),
     ({"measure_form": "large"}, False)],
)
def test_any_new_key_that_is_not_null_is_settled_by_the_words(key: Dict[str, Any], reread: bool) -> None:
    for line in (_new("2 (5-pound) chickens", 2, None, (5, "pound", False), **key),
                 {**_old("2 (5-pound) chickens", 2, None, (5, "pound", False)), **key}):
        got, changed = read_archive_line(line)
        assert got == {**line, "also_amount": 5, "also_unit": "pound", "also_each": "each"}
        assert changed is reread


def test_new_keys_that_are_all_null_are_the_old_shape() -> None:
    """A line written before REFINE was asked has the keys, null, beside its pair."""
    writers = _new("1 cup (240 g) flour", 1, "cup", (240, "g", False))
    assert read_archive_line(writers) == ({**writers, "also_amount": 240, "also_unit": "g"}, False)
    ai = _new("1 cup flour", 1, "cup", (120, "g", True))
    assert read_archive_line(ai) == (ai, False)
    one = {**_old("1 cup (240 g) flour", 1, "cup", (240, "g", False)), "also_amount": None}
    assert read_archive_line(one) == read_archive_line(writers)


@pytest.mark.parametrize(
    "line",
    [
        {},
        {k: v for k, v in _old("2 (5-pound) chickens", 2).items() if k != "kind"},
        _old("2 (5-pound) chickens", "two"),
        _old("2 (5-pound) chickens", 2, 7, (5, "pound", False)),
        _new("2 (5-pound) chickens", 2, 7, also_amount=5, also_unit="pound"),
    ],
)
def test_a_line_the_model_refuses_is_left_as_it_is(line: Dict[str, Any]) -> None:
    assert read_archive_line(line) == (line, False)


@pytest.mark.parametrize(
    "edited",
    [
        {"also_amount": "300", "also_unit": "g", "also_each": "each"},
        {"also_amount": 300, "also_unit": 5, "also_each": "each"},
        {"also_amount": Decimal("NaN"), "also_unit": "g", "also_each": "each"},
        {"also_amount": [300], "also_unit": {"g": 1}, "also_each": ["each"]},
        {"also_amount": 1e400, "also_unit": "\x00", "also_each": "both", "g_each": "x", "measure_form": 7},
    ],
)
def test_a_hand_edited_line_restores_without_raising(tmp_path: Path, edited: Dict[str, Any]) -> None:
    """Review Focus 3: a held value it cannot read is nothing held, and the words give the second measure."""
    line = _new("2 onions (300 g)", 2, None, measure_food="onions", **edited)
    got, reread = read_archive_line(line)
    assert _also(got) == (300, "g", None) and reread is True
    model = StructuredIngredient.model_validate(got)
    drop_bad_facts(model, got)
    dump_lines([model])
    if not isinstance(edited["also_amount"], Decimal):  # JSON holds no Decimal
        (restored,) = _restored(tmp_path, [line])
        assert _also(restored) == (300, "g", None)


@pytest.mark.parametrize(
    "text", ["", "1/0 cup (1/0 g)", "2 (1/0 oz) cans", "9" * 400 + " (5 g) x", "— (5 g)", "2 x 1/0 g"]
)
@pytest.mark.parametrize("amount", [1, 0, -1, float("nan"), float("inf"), 1e-9])
@pytest.mark.parametrize(
    "pair", [(5, "g", False), (float("nan"), "g", False), (float("inf"), "", False), (1e-9, "g", False)]
)
def test_no_odd_figure_raises(text: str, amount: float, pair: tuple) -> None:
    read_archive_line(_old(text, amount, "cup", pair))
    read_archive_line(_new(text, amount, "cup", pair, also_amount=pair[0], also_unit=pair[1], also_each="each"))
    read, _ = read_archive_line(_old(text, amount, None, pair))
    line = StructuredIngredient.model_validate(read)
    drop_bad_facts(line, read)
    dump_lines([line])


# ---------------------------------------------------------------------------
# drop_bad_facts
# ---------------------------------------------------------------------------


def _checked(line: Dict[str, Any]) -> Dict[str, Any]:
    model = StructuredIngredient.model_validate(line)
    drop_bad_facts(model, line)
    return _facts(dump_lines([model])[0])


@pytest.mark.parametrize(
    "facts",
    [
        {"g_per_ml": 99}, {"g_per_ml": -1}, {"g_per_ml": 0}, {"g_each": 50}, {"also_amount": 60},
        {"also_amount": 60, "also_unit": " "}, {"also_amount": -1, "also_unit": "g"}, {"also_unit": "g"},
        {"also_each": "each"}, {"measure_food": 3}, {"measure_food": " "}, {"measure_food": "butter"},
        {"measure_form": "melted"},
    ],
)
def test_what_a_cup_line_may_not_hold_is_null(facts: Dict[str, Any]) -> None:
    assert _checked(_new("1 cup flour", 1, "cup", **facts)) == {}


def test_a_figure_that_is_not_finite_is_null_and_so_is_a_fact_on_a_line_with_no_amount() -> None:
    line = StructuredIngredient.model_validate(_new("1 cup flour", 1, "cup"))
    line.g_per_ml, line.also_amount, line.also_unit = float("nan"), float("inf"), "g"  # the model reads one as null
    drop_bad_facts(line, {})
    assert (line.g_per_ml, line.also_amount, line.also_unit) == (None, None, None)
    assert _checked(_new("Cup of flour", None, "cup", g_per_ml=0.5)) == {}


def test_a_line_settled_with_no_food_stays_settled(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="recipeparser.core.measure_facts")
    line = _new("1 cup flour", 1, "cup", measure_food="")
    assert _checked(line) == {"measure_food": ""}
    assert not due([StructuredIngredient.model_validate(line)]) and not caplog.records
    assert _checked({**line, "kind": "heading"}) == {}


def test_a_heading_holds_nothing() -> None:
    every = {"also_amount": 5, "also_unit": "g", "also_each": "each", "g_per_ml": 0.5, "g_each": 5,
             "measure_food": "cake", "measure_form": "cake"}
    assert _checked(_new("CAKE", None, None, kind="heading", **every)) == {}


def test_also_each_is_a_count_lines_and_stands_beside_a_measure() -> None:
    measure = {"also_amount": 60, "also_unit": "ml"}
    assert _checked(_new("1 cup (60 ml) flour", 1, "cup", **measure, also_each="each")) == measure
    assert _checked(_new("2 limes (60 ml)", 2, None, **measure, also_each="unknown")) == {
        **measure, "also_each": "unknown"}


@pytest.mark.parametrize(
    "line",
    [
        _new("2 cups sifted flour", 2, "cups", g_per_ml=0.4861, measure_food="flour", measure_form="sifted"),
        _new("2 (5-pound) chickens", 2, None, also_amount=5, also_unit="pound", also_each="each", g_each=2268.0,
             measure_food="chickens"),
        _new("250gflour", 250, "g", measure_food="gflour"),  # the fallback's own words, not whole words of the line
    ],
)
def test_good_facts_are_kept_and_nothing_is_logged(line: Dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="recipeparser.core.measure_facts"):
        assert _checked(line) == _facts(line)
    assert not caplog.records


def test_a_null_food_stays_null_so_the_line_stays_due() -> None:
    line = StructuredIngredient.model_validate(_new("1 cup flour", 1, "cup", g_per_ml=0.5))
    drop_bad_facts(line, {})
    assert line.measure_food is None and line.g_per_ml == 0.5 and due([line])


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


def test_an_old_archive_is_read_by_its_words(tmp_path: Path) -> None:
    lines = [
        _old("CHICKENS", kind="heading"),
        _old("2 (5-pound) chickens", 2, None, (5, "pound", False)),
        _old("1 cup flour", 1, "cup", (120, "g", True)),
    ]
    got = _restored(tmp_path, lines)
    assert [_facts(x) for x in got] == [{}, {"also_amount": 5, "also_unit": "pound", "also_each": "each"}, {}]
    # the other keys as read; the pair is not written back
    assert [{k: x[k] for k in lines[0] if k not in PAIR} for x in got] == [
        {k: v for k, v in x.items() if k not in PAIR} for x in lines
    ]
    assert not any(set(PAIR) & set(x) for x in got)


def test_an_archive_from_before_the_questions_is_read_by_its_words(tmp_path: Path) -> None:
    got = _restored(tmp_path, [
        _new("1 cup (240 g) flour", 1, "cup", (240, "g", False)), _new("1 cup flour", 1, "cup", (120, "g", True)),
        _new("1 cup flour", 1, "cup", (120, "g", False)),  # a writer's pair the line does not write
    ])
    assert [_facts(x) for x in got] == [{"also_amount": 240, "also_unit": "g"}, {}, {}]


def test_a_changeover_archive_is_settled_against_what_it_held(tmp_path: Path) -> None:
    (got,) = _restored(tmp_path, [_new("2 (5-pound) chickens", 2, None, (9, "pound", False),
                                       also_amount=5, also_unit="pound", also_each="unknown")])
    assert _facts(got) == {"also_amount": 5, "also_unit": "pound", "also_each": "each"}  # the words settle it
    assert not set(PAIR) & set(got)  # the file's pair is ignored, and not written back


def test_a_new_archive_is_read_as_it_is(tmp_path: Path) -> None:
    line = _new("2 cups flour", 2, "cups", g_per_ml=0.5, measure_food="flour")
    for name in ("converted_amount", "converted_unit", "is_ai_converted"):
        del line[name]
    (got,) = _restored(tmp_path, [line])
    assert _facts(got) == {"g_per_ml": 0.5, "measure_food": "flour"}


@pytest.mark.parametrize(
    "lines",
    [
        "1 cup flour", {"a": 1}, 5, None, [5], ["1 cup flour"], [None], [[]], [{}],
        [{k: v for k, v in _old("2 (5-pound) chickens", 2).items() if k != "kind"}],
        [_old("1 cup flour", 1, "cup"), _old("1 cup flour", "one")],
    ],
)
def test_lines_that_fail_today_fail_the_same(tmp_path: Path, lines: Any, caplog: pytest.LogCaptureFixture) -> None:
    from pydantic import ValidationError

    from recipeparser.models import CayenneRecipe

    with pytest.raises(ValidationError) as today:
        CayenneRecipe(title="Pie", base_servings=4, structured_ingredients=lines,
                      tokenized_directions=[{"step": 1, "kind": "step", "text": "Mix."}])
    chunk = _read(tmp_path, lines)
    assert chunk.pre_parsed is None
    assert chunk.skip_reason == "Pie: the Cayenne data in this entry could not be read"
    (record,) = [r for r in caplog.records if r.name == "recipeparser.io.readers.paprika" and r.levelname == "WARNING"]
    assert str(today.value) in record.getMessage()


# ---------------------------------------------------------------------------
# A hand-edited archive's size and its words in the log
# ---------------------------------------------------------------------------

LONG = ("1 g each " * 12_000)[:100_000]
MARKS = "a" + "\u0301\u0323" * 50_000


# Short ids: pytest puts an id in an environment variable, and Windows holds 32,767 characters of one.
@pytest.mark.parametrize(
    "text", [LONG, "1 " * 50_000, "(1 g " * 20_000, "flour " * 17_000, MARKS],
    ids=["each", "ones", "brackets", "words", "marks"],
)
def test_a_very_long_line_restores_at_once(tmp_path: Path, text: str) -> None:
    lines = [
        _old(text, 2, None, (1, "g", False)),
        _new(text, 2, "cups", g_per_ml=0.5, measure_food="flour", measure_form="each"),
        _old(text, None, None),
    ]
    start = time.perf_counter()
    chunk = _read(tmp_path, lines)
    got = dump_lines(chunk.pre_parsed.structured_ingredients)
    assert time.perf_counter() - start < 2
    assert [_facts(x) for x in got] == [{}, {"g_per_ml": 0.5}, {}]
    assert [{k: x[k] for k in lines[0] if k not in PAIR} for x in got] == [
        {k: x[k] for k in lines[0] if k not in PAIR} for x in lines
    ]
    read = chunk.pre_parsed.structured_ingredients
    assert not due(read)  # never asked, so nothing waits for an answer


@pytest.mark.parametrize("huge", ["cup " * 250_000, MARKS], ids=["cups", "marks"])
@pytest.mark.parametrize("name", ["unit", "converted_unit", "also_unit", "measure_food", "measure_form"])
def test_a_very_long_word_on_a_short_line_restores_at_once(tmp_path: Path, name: str, huge: str) -> None:
    for line in (_old("1 (5 g) flour", 1, None, (5, "g", False)), _new("1 flour", 1, None, also_amount=5)):
        start = time.perf_counter()
        _restored(tmp_path, [{**line, name: huge}])
        assert time.perf_counter() - start < 2


def test_a_line_at_the_limit_is_read_and_one_over_it_is_not() -> None:
    line = "2 (5-pound) chickens ".ljust(config.MEASURE_LINE_CHARS, "x")
    assert also_measure(line, None, 2, _BASE) == (5, "pound", "each")
    assert also_measure(line + "x", None, 2, _BASE) is None
    answer = {"food": "chickens", "form": "pound", "g_each": 2268}
    at, over = check_facts(line, None, 2, answer, _BASE), check_facts(line + "x", None, 2, answer, _BASE)
    assert (at.food, at.form, at.g_each) == ("chickens", "pound", 2268)
    assert (over.food, over.form, over.g_each) == (None, None, 2268)
    gap = line.replace(" ", " " * 5000)  # a run of spaces is one
    assert also_measure(gap, None, 2, _BASE) == (5, "pound", "each")


def test_an_old_archives_pair_its_line_does_not_write_is_ignored_and_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    (got,) = _restored(tmp_path, [_old("2 limes", 2, None, (60, "secret jar", False))])
    assert _facts(got) == {}
    assert not [r for r in caplog.records if "measure_facts" in r.getMessage()]


def test_a_restore_counts_the_second_measures_it_re_read_without_their_words(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    held = {"also_amount": 300, "also_unit": "g", "also_each": "each", "measure_food": "onions"}
    _restored(tmp_path, [
        _new("2 secret onions (400 g)", 2, None, **held),  # its figure changed
        _new("2 secret onions (300 g)", 2, None, **held),  # unchanged
        _new("2 secret onions (300 g)", 2, None, **{**held, "also_unit": 5}),  # nothing readable held
        _old("2 secret (5-pound) chickens", 2, None, (2268, "g", True)),  # held no second measure
    ])
    logged = [r for r in caplog.records if "re-read" in r.getMessage()]
    assert [(r.name, r.getMessage()) for r in logged] == [
        ("recipeparser.io.readers.paprika", "measure_facts: a restore re-read 2 second measures from their words.")]
    assert not [r for r in caplog.records if "secret" in r.getMessage()]


def test_a_restore_that_re_read_nothing_logs_no_count(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    _restored(tmp_path, [_old("2 (5-pound) chickens", 2, None, (5, "pound", False))])
    assert not [r for r in caplog.records if "re-read" in r.getMessage()]


@pytest.mark.parametrize("key", ["id", "measure_food"])
def test_an_archives_words_are_never_logged(
    tmp_path: Path, key: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="recipeparser.core.measure_facts")
    words = "x\nINFO forged secret"
    new = _new("2 limes", 2, None, **{"measure_food": words, "g_each": -1, **({"id": words} if key == "id" else {})})
    _restored(tmp_path, [new])
    logged = [r.getMessage() for r in caplog.records if r.name == "recipeparser.core.measure_facts"]
    assert logged == [f"measure_facts: dropped an archive's {name}." for name in ("g_each", "measure_food")]


# ---------------------------------------------------------------------------
# The whole restore
# ---------------------------------------------------------------------------


class _NoAiClient:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"a restore must not call the AI client ({name})")


@pytest.fixture()
def live(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")


def _import(chunk: Chunk) -> tuple:
    """The chunk through the pipeline and the real writer: the sink, and the rows posted."""
    sink = JobSink(job_id="j", user_id="u", category_ids={}, now=lambda: "t",
                   consume=lambda _u: pytest.fail("a restore spends no allowance"))
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(
        client=_NoAiClient(), controller=PipelineController(), category_source=MagicMock(), rpm=9999,
    )
    with patch("recipeparser.io.writers.supabase.httpx.post", return_value=MagicMock(status_code=201)) as post:
        pipeline.run([chunk], on_result=sink.on_result, on_skip=sink.on_skip, base_language="en")
    return sink, [c.kwargs["json"]["p_row"] for c in post.call_args_list]


def test_a_damaged_archives_facts_are_dropped_and_the_recipe_is_inserted(
    live: None, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    chunk = _read(tmp_path, [
        _new("1 cup flour", 1, "cup", g_per_ml=99, g_each=50, also_amount=240, measure_food=3, id="ing_09"),
        _new("2 cups sugar", 2, "cups", g_per_ml=0.85, measure_food="sugar"),
    ])
    sink, (row,) = _import(chunk)
    assert [_facts(x) for x in row["structured_ingredients"]] == [{}, {"g_per_ml": 0.85, "measure_food": "sugar"}]
    assert row["facts_due"] is True
    assert (sink.recipe_count, sink.skipped_count) == (1, 0)
    logged = [r.getMessage() for r in caplog.records if r.name == "recipeparser.core.measure_facts"]
    for name in ("g_per_ml", "g_each", "measure_food"):
        assert f"measure_facts: dropped an archive's {name}." in logged
    # The second measure its words do not write is re-read, and counted.
    restore = [r.getMessage() for r in caplog.records if r.name == "recipeparser.io.readers.paprika"]
    assert "measure_facts: a restore re-read 1 second measures from their words." in restore


def test_a_restore_with_an_answer_for_every_line_is_not_queued(live: None, tmp_path: Path) -> None:
    _, (row,) = _import(_read(tmp_path, [_new("1 cup flour", 1, "cup", measure_food="flour"), _new("Salt")]))
    assert row["facts_due"] is False
    assert "facts_claimed_at" not in row


def test_a_restore_is_not_queued_for_a_line_nobody_will_ask_about(live: None, tmp_path: Path) -> None:
    lines = [_old(LONG, 1, "cup"), _old("flour" + " " * 10_000, 1, "cup"), _old(" ", 1, "cup")]
    _, (row,) = _import(_read(tmp_path, lines))
    assert row["facts_due"] is False
    assert [_facts(x) for x in row["structured_ingredients"]] == [{}, {}, {}]


def test_an_old_archive_with_an_embedding_makes_no_ai_call(live: None, tmp_path: Path) -> None:
    chunk = _read(tmp_path, [_old("2 (5-pound) chickens", 2, None, (5, "pound", False))])
    assert chunk_stages(chunk) == ["ASSEMBLE"] and not chunk_calls_ai(chunk)
    with patch("recipeparser.core.pipeline.embed") as embed, patch("recipeparser.core.pipeline.refine") as refine:
        sink, (row,) = _import(chunk)
    embed.assert_not_called()
    refine.assert_not_called()
    assert row["facts_due"] is True
    payload = sink.finalize_payload(True)
    assert payload == {"status": "done", "stage": "DONE", "recipe_count": 1, "skipped_count": 0, "skipped": [],
                       "updated_at": "t", "progress_pct": 100}


def test_an_old_archive_without_an_embedding_makes_that_call_alone(live: None, tmp_path: Path) -> None:
    chunk = _read(tmp_path, [_old("2 (5-pound) chickens", 2, None, (5, "pound", False))], embedding=None)
    assert chunk_stages(chunk) == ["EMBED", "ASSEMBLE"]
    with patch("recipeparser.core.pipeline.embed", return_value=VECTOR) as embed, \
         patch("recipeparser.core.pipeline.refine") as refine, \
         patch("recipeparser.core.chunk_recipes.extract") as extract:
        _, (row,) = _import(chunk)
    embed.assert_called_once()
    refine.assert_not_called()
    extract.assert_not_called()
    assert row["embedding"] == VECTOR and row["facts_due"] is True


def test_restore_reads_an_archive_without_kind(tmp_path: Path) -> None:
    """An archive written before direction ``kind`` restores, its bold heading marked (direction headings D12)."""
    meta = {
        "title": "Pie", "base_servings": 4, "categories": [], "grid_categories": {},
        "structured_ingredients": [],
        "tokenized_directions": [{"step": 1, "text": "**Day 1**"}, {"step": 2, "text": "Mix."}],
    }
    path = tmp_path / "nokind.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("pie.paprikarecipe", gzip.compress(json.dumps({"name": "Pie", "_cayenne_meta": meta}).encode()))
    (chunk,) = PaprikaReader().read(str(path))
    assert chunk.skip_reason is None
    got = [(d.kind, d.text) for d in chunk.pre_parsed.tokenized_directions]
    assert got == [("heading", "Day 1"), ("step", "Mix.")]


def test_restore_strips_a_fat_token_from_a_bold_heading(tmp_path: Path) -> None:
    """A bold heading that holds a token restores as its clean words (direction headings D12)."""
    meta = {
        "title": "Pie", "base_servings": 4, "categories": [], "grid_categories": {},
        "structured_ingredients": [],
        "tokenized_directions": [{"step": 1, "text": "**{{ing_01|Flour}} Day 1**"}, {"step": 2, "text": "Mix."}],
    }
    path = tmp_path / "tokenhead.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("pie.paprikarecipe", gzip.compress(json.dumps({"name": "Pie", "_cayenne_meta": meta}).encode()))
    (chunk,) = PaprikaReader().read(str(path))
    got = [(d.kind, d.text) for d in chunk.pre_parsed.tokenized_directions]
    assert got == [("heading", "Flour Day 1"), ("step", "Mix.")]
