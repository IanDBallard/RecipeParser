"""write_recipe_to_supabase sends raw body, bookkeeping and duration columns (spec 5.7)."""
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core.measure_facts import dump_lines
from recipeparser.exceptions import MeasureFactsError
from recipeparser.io.writers.supabase import write_recipe_to_supabase
from recipeparser.models import (
    MEASURE_FIELDS,
    IngestResponse,
    RecipePan,
    StructuredIngredient,
    TokenizedDirection,
)


def _recipe() -> IngestResponse:
    return IngestResponse(
        title="Cake",
        base_servings=2,
        structured_ingredients=[StructuredIngredient(id="ing_01", kind="ingredient", name="flour",
                                                     fallback_string="1 cup flour", line_index=0)],
        tokenized_directions=[TokenizedDirection(step=1, kind="step", text="Mix {{ing_01|flour}}.")],
        embedding=[0.0] * 1536,
        ingredient_lines=["1 cup flour"],
        direction_steps=["Mix flour."],
        prep_time="15 mins",
        prep_min_minutes=15, prep_max_minutes=15, prep_note=None,
        servings_min=2, servings_max=4, servings_note=None, servings_source="stated",
        source_kind="book", source_key="cake book", source_title="Cake Book", source_author="A. Baker",
        pans=[RecipePan(id="pan_01", raw="a 20 cm tin", shape="round", family="round-cake", dims_mm={"d": 200})],
        bake_type="sponge",
        bake_step=0,
        yield_spec={"kind": "servings", "container": None, "area": None, "pieces": None, "edited": False},
            language="en", source_region=None, source_region_from=None,
    )


def _recipe_in(language="en", source_region=None, source_region_from=None) -> IngestResponse:
    """``_recipe()`` validated again with these three, so the model's own rules apply to them."""
    return IngestResponse.model_validate({
        **_recipe().model_dump(),
        "language": language, "source_region": source_region, "source_region_from": source_region_from,
    })


@pytest.fixture()
def rpc(monkeypatch):
    """The one POST the writer makes for a recipe: its URL and JSON body."""
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")
    resp = MagicMock(status_code=200, text="")
    resp.json.return_value = "r1"
    with patch("recipeparser.io.writers.supabase.httpx.post", return_value=resp) as post:
        write_recipe_to_supabase(
            _recipe_in("it", "IT", "stated"), user_id="u1", recipe_id="r1", ingestion_job_id="job-7",
            ai_processed=True,
        )
        yield post


@pytest.fixture()
def posted(rpc):
    return rpc.call_args.kwargs["json"]["p_row"]


def test_a_recipe_is_written_by_one_write_recipe_call_and_no_insert(rpc):
    assert rpc.call_count == 1
    assert rpc.call_args.args[0] == "https://x.supabase.co/rest/v1/rpc/write_recipe"
    assert not any("/rest/v1/recipes" in str(c) for c in rpc.call_args_list)


def test_the_call_carries_the_language_the_region_where_it_came_from_and_ai_processed(rpc):
    body = rpc.call_args.kwargs["json"]
    assert {k: v for k, v in body.items() if k != "p_row"} == {
        "p_language": "it", "p_source_region": "IT", "p_source_region_from": "stated", "p_ai_processed": True,
        "p_restore": False,
    }


def test_the_function_refuses_the_three_so_the_row_never_holds_them(posted):
    assert not {"language", "source_region", "source_region_from"} & posted.keys()


def test_a_recipe_with_no_original_sends_no_p_archive_key(rpc):
    # Not null: write_recipe's default, so the original is written from the row's own text.
    assert "p_archive" not in rpc.call_args.kwargs["json"]


@pytest.mark.parametrize("ai_processed", [True, False])
def test_ai_processed_is_the_callers(monkeypatch, ai_processed):
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")
    resp = MagicMock(status_code=200, text="")
    with patch("recipeparser.io.writers.supabase.httpx.post", return_value=resp) as post:
        write_recipe_to_supabase(_recipe_in(), user_id="u1", recipe_id="r1", ai_processed=ai_processed)
    assert post.call_args.kwargs["json"]["p_ai_processed"] is ai_processed
    assert post.call_args.kwargs["json"]["p_source_region_from"] is None


def test_ai_processed_has_no_default():
    import inspect

    parameter = inspect.signature(write_recipe_to_supabase).parameters["ai_processed"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is inspect.Parameter.empty


def test_a_refused_call_raises_with_the_status_and_the_message(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")
    resp = MagicMock(status_code=400, text='{"message":"write_recipe: the row names what is not a column: x"}')
    with patch("recipeparser.io.writers.supabase.httpx.post", return_value=resp):
        with pytest.raises(RuntimeError, match=r"write_recipe failed \[400\].*not a column"):
            write_recipe_to_supabase(_recipe_in(), user_id="u1", recipe_id="r1", ai_processed=True)


def test_row_carries_the_job_that_wrote_it(posted):
    # Cayenne F-473: Recent imports opens exactly the recipes a job wrote by this column.
    assert posted["ingestion_job_id"] == "job-7"


def test_row_has_raw_body_and_bookkeeping(posted):
    assert posted["ingredient_lines"] == ["1 cup flour"]
    assert posted["direction_steps"] == ["Mix flour."]
    assert posted["body_rev"] == 0
    assert posted["derived_rev"] == 0
    assert posted["amount_overrides"] == {}


def test_row_has_structured_durations(posted):
    assert posted["prep_time"] == "15 mins"
    assert (posted["prep_min_minutes"], posted["prep_max_minutes"], posted["prep_note"]) == (15, 15, None)
    assert (posted["servings_min"], posted["servings_max"]) == (2, 4)
    assert posted["cook_min_minutes"] is None


def test_row_has_servings_source(posted):
    assert (posted["base_servings"], posted["servings_source"]) == (2, "stated")


def test_line_index_serialised(posted):
    assert posted["structured_ingredients"][0]["line_index"] == 0


def test_the_rows_lines_are_the_serialisers(posted):
    assert posted["structured_ingredients"] == dump_lines(_recipe().structured_ingredients)
    line = posted["structured_ingredients"][0]
    assert {f: line[f] for f in MEASURE_FIELDS} == dict.fromkeys(MEASURE_FIELDS)
    assert posted["facts_due"] is False  # its one line has no amount
    assert "facts_claimed_at" not in posted


def _line(text="1 cup flour", amount=1, unit="cup", **over):
    fields = {"id": "ing_01", "kind": "ingredient", "name": "n", "fallback_string": text, "amount": amount,
              "unit": unit, "line_index": 0}
    return StructuredIngredient(**{**fields, **over})


HEADING = _line("Day 2", 2, None, kind="heading")
NO_AMOUNT = _line("Salt, to taste", None, None)
ASKED = _line(measure_food="flour")


@pytest.mark.parametrize(
    ("lines", "queued"),
    [
        ([_line()], True),
        ([HEADING, NO_AMOUNT, ASKED, _line("2 eggs", 2, None)], True),
        ([HEADING, _line("For the cake", None, None, kind="heading")], False),
        ([NO_AMOUNT], False),
        ([HEADING, NO_AMOUNT, ASKED], False),
        ([_line(measure_food="")], False),  # asked, and no answer named a food
        ([], False),
    ],
    ids=["a line", "one of several", "headings", "no amount", "nothing due", "given up", "no lines"],
)
def test_a_recipe_with_a_line_still_due_is_queued_for_facts(lines, queued):
    """An import's lines and a restore's alike: the writer is not told which a recipe is."""
    from recipeparser.io.writers.supabase import _recipe_row

    recipe = _recipe()
    recipe.structured_ingredients = list(lines)
    row = _recipe_row(recipe, "u1", "r1")
    assert row["facts_due"] is queued
    assert "facts_claimed_at" not in row


def test_the_row_takes_no_word_of_how_a_recipe_was_made():
    import inspect

    from recipeparser.io.writers.supabase import _recipe_row

    assert "ai_processed" not in inspect.signature(_recipe_row).parameters


def test_a_refused_line_is_not_written(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")
    bad = _recipe()
    bad.structured_ingredients[0].g_per_ml = 0.5  # a density on a line with no unit
    with patch("recipeparser.io.writers.supabase.httpx.post") as post:
        with pytest.raises(MeasureFactsError, match="ing_01"):
            write_recipe_to_supabase(bad, user_id="u1", recipe_id="r1", ai_processed=True)
    post.assert_not_called()


def test_row_has_the_citation_columns(posted):
    assert (posted["source_kind"], posted["source_key"], posted["source_title"], posted["source_author"]) == (
        "book", "cake book", "Cake Book", "A. Baker")


def test_row_has_the_tins_bake_type_and_bake_step(posted):
    assert isinstance(posted["pans"], list)  # a real list for jsonb, never a JSON string
    assert posted["pans"][0]["id"] == "pan_01"
    assert posted["pans"][0]["dims_mm"]["d"] == 200
    assert posted["pans"][0]["edited"] is False
    assert (posted["bake_type"], posted["bake_step"]) == ("sponge", 0)


def test_row_has_the_yield_spec_as_a_real_object(posted):
    assert posted["yield_spec"] == {"kind": "servings", "container": None, "area": None, "pieces": None,
                                    "edited": False}


def test_row_yield_spec_is_none_when_unclassified():
    assert _row(yield_spec=None)["yield_spec"] is None


# --- Cayenne restore (plan B task 3) -----------------------------------------


def _row(**over):
    from recipeparser.io.writers.supabase import _recipe_row

    rec = _recipe()
    for k, v in over.items():
        setattr(rec, k, v)
    return _recipe_row(rec, "u1", "r1")


def test_row_writes_favourite_uom_image_source():
    row = _row(is_favourite=True, source_uom_system="UK", image_source="generated")
    assert (row["is_favourite"], row["source_uom_system"], row["image_source"]) == (True, "UK", "generated")


def test_row_defaults_and_invalid_values_are_safe():
    row = _row(is_favourite=None, source_uom_system="metric", image_source="uploaded")
    assert row["is_favourite"] is False
    assert row["source_uom_system"] is None
    assert row["image_source"] is None


def test_the_row_has_neither_used_as_column():
    assert not {"used_as", "used_as_detected", "roles"} & set(_row(roles=["dish"]))


def test_row_stale_restore_bumps_body_rev():
    stale = _row(stale=True)
    assert (stale["body_rev"], stale["derived_rev"]) == (1, 0)
    fresh = _row(stale=False)
    assert (fresh["body_rev"], fresh["derived_rev"]) == (0, 0)


def test_row_keeps_removed_tin():
    pans = [RecipePan(id="pan_02", raw="a 23 cm tin", shape="round", family="round-cake",
                      dims_mm={"d": 230}, removed=True)]
    assert _row(pans=pans)["pans"][0]["removed"] is True


class _NoAiClient:
    def __getattr__(self, name):
        raise AssertionError(f"a restore must not call the AI client ({name})")


def test_contract_round_trip_rows():
    from pathlib import Path

    from recipeparser.core.fsm import PipelineController
    from recipeparser.core.pipeline import RecipePipeline, chunk_stages
    from recipeparser.core.rate_limiter import GlobalRateLimiter
    from recipeparser.io.readers.paprika import PaprikaReader
    from recipeparser.io.writers.supabase import _recipe_row
    from tests.fixtures.cayenne_contract_rows import CONTRACT_ROWS

    path = Path(__file__).resolve().parents[2] / "fixtures" / "cayenne-export-contract.paprikarecipes"
    chunks = PaprikaReader().read(str(path))
    assert len(chunks) == len(CONTRACT_ROWS)

    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(
        client=_NoAiClient(), controller=PipelineController(), category_source=MagicMock(), rpm=9999,
    )
    seen = set()
    for chunk in chunks:
        result = pipeline._process_chunk(chunk, chunk_stages(chunk), "en").results[0]
        row = _recipe_row(result, "u1", "r1")
        want = CONTRACT_ROWS[row["title"]]
        seen.add(row["title"])

        for key in (
            "title", "base_servings", "servings_source", "prep_min_minutes", "prep_max_minutes", "prep_note",
            "cook_min_minutes", "cook_max_minutes", "cook_note", "servings_min", "servings_max",
            "servings_note", "rating", "is_favourite", "source_uom_system", "source_uom_system_detected",
            "image_source", "ingredient_lines", "direction_steps", "body_rev",
            "derived_rev", "yield_spec", "source_kind", "source_key", "source_title", "source_author",
            "video_url", "video_title",
        ):
            assert row[key] == want[key], (row["title"], key)
        assert "source" not in row
        assert not {"used_as", "used_as_detected"} & set(row), row["title"]
        assert result.roles == want["roles"], row["title"]
        assert len(row["embedding"]) == want["embedding_length"]
        assert row["tokenized_directions"] == want["tokenized_directions"]
        assert row["structured_ingredients"] == want["structured_ingredients"]
        assert len(row["pans"]) == len(want["pans"])
        for got, exp in zip(row["pans"], want["pans"]):
            assert {k: got[k] for k in exp if k != "dims_mm"} == {k: v for k, v in exp.items() if k != "dims_mm"}
            assert {k: v for k, v in got["dims_mm"].items() if v is not None} == exp["dims_mm"]
            assert got.get("removed", False) == exp.get("removed", False)
    assert seen == set(CONTRACT_ROWS)


def _restore_row(tmp_path, spec):
    return _restored(tmp_path, yield_spec=spec)["yield_spec"]


def _restored(tmp_path, **meta_over):
    from recipeparser.io.writers.supabase import _recipe_row

    return _recipe_row(_restored_recipe(tmp_path, **meta_over), "u1", "r1")


def _restored_recipe(tmp_path, **meta_over):
    """What a restore makes of an archive whose ``_cayenne_meta`` has ``meta_over``."""
    import gzip
    import json
    import zipfile

    from recipeparser.core.fsm import PipelineController
    from recipeparser.core.pipeline import RecipePipeline, chunk_stages
    from recipeparser.core.rate_limiter import GlobalRateLimiter
    from recipeparser.io.readers.paprika import PaprikaReader

    # An archive from before the video keys has neither, so a test states them or goes without.
    meta = {**_recipe().model_dump(exclude={"video_url", "video_title"}), **meta_over}
    entry = {"name": "Pie", "ingredients": "1 cup flour", "directions": "Mix flour.", "_cayenne_meta": meta}
    path = tmp_path / "restore.paprikarecipes"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("pie.paprikarecipe", gzip.compress(json.dumps(entry).encode("utf-8")))
    chunks = PaprikaReader().read(str(path))
    GlobalRateLimiter().reset()
    pipeline = RecipePipeline(
        client=_NoAiClient(), controller=PipelineController(), category_source=MagicMock(), rpm=9999,
    )
    return pipeline._process_chunk(chunks[0], chunk_stages(chunks[0]), "en").results[0]


def test_a_restore_carries_the_archives_yield_spec_to_the_row(tmp_path):
    spec = {"kind": "pieces", "container": None, "area": None,
            "pieces": {"count": 8, "noun": "roll", "weight_g": 90, "diameter_mm": None}, "edited": True}
    assert _restore_row(tmp_path, spec) == spec


def test_a_restore_drops_a_yield_spec_with_an_unknown_kind(tmp_path):
    assert _restore_row(tmp_path, {"kind": "bushels", "edited": False}) is None


# A page of its own, so that a video wrongly read as "the recipe's page" would show.
_PAGE = "https://example.com/pie"


def _restored_video(tmp_path, **meta_over):
    row = _restored(tmp_path, source_url=_PAGE, **meta_over)
    assert row["title"] == "Cake"
    return row["video_url"], row["video_title"]


def test_a_restore_brings_back_a_video_at_any_site_as_it_was(tmp_path):
    stated = ("https://videos.example.org/stew.mp4?part=2", "Stew")
    assert _restored_video(tmp_path, video_url=stated[0], video_title=stated[1]) == stated


@pytest.mark.parametrize(
    ("url", "title", "kept"),
    [
        (7, "Stew", (None, None)),
        ("ftp://example.com/stew.mp4", "Stew", (None, None)),
        ("https://vimeo.com/76979871", 7, ("https://vimeo.com/76979871", None)),
    ],
    ids=["address not words", "address not http", "title not words"],
)
def test_a_bad_video_costs_the_video_not_the_recipe(tmp_path, url, title, kept):
    assert _restored_video(tmp_path, video_url=url, video_title=title) == kept


@pytest.mark.parametrize(
    "meta_over",
    [{}, {"video_url": None, "video_title": "Stew"}, {"video_url": "", "video_title": "Stew"},
     {"video_url": "  ", "video_title": "Stew"}],
    ids=["no keys", "null", "empty", "blank"],
)
def test_an_archive_with_no_video_address_states_no_video(tmp_path, meta_over):
    from recipeparser.core.pipeline import _source_meta_from
    from recipeparser.models import CayenneRecipe

    assert _restored_video(tmp_path, **meta_over) == (None, None)
    # Not a video with no address: that one means the recipe's own page plays it.
    archived = {**_recipe().model_dump(exclude={"video_url", "video_title", "embedding"}), **meta_over}
    assert _source_meta_from(CayenneRecipe.model_validate(archived)).video is None


def test_an_archive_with_the_old_used_as_keys_restores_untagged(tmp_path):
    result = _restored_recipe(tmp_path, used_as="component", used_as_detected="component")
    assert result.roles is None


@pytest.mark.parametrize(
    "stated,kept", [(["sauce", "dish"], ["dish"]), ("dish", None), ([1, 2], [])],
    ids=["unknown word", "not a list", "not words"],
)
def test_a_bad_roles_costs_no_recipe(tmp_path, stated, kept):
    assert _restored_recipe(tmp_path, roles=stated).roles == kept


@pytest.mark.parametrize(
    ("region", "origin"),
    [(None, "stated"), ("CH", "guessed"), (None, "measures")],
    ids=["origin without region", "unknown origin", "measures without region"],
)
def test_an_origin_needs_a_region(region, origin):
    # The database's recipes_source_region_from_has_region; an origin that is neither word is refused too.
    with pytest.raises(ValueError, match="source_region_from"):
        _recipe_in("de", region, origin)


def test_a_region_with_its_origin_or_with_none_is_accepted():
    # A region with no origin is one the cook set: a restore brings it back so.
    for region, origin in (("CH", "stated"), ("GB", "measures"), ("CH", None), (None, None)):
        assert _recipe_in("de", region, origin).source_region_from == origin


def _unstorable(value) -> list:
    """The strings in ``value`` the database cannot hold, escaped so a failure can print them."""
    if isinstance(value, str):
        return [ascii(value)] if any(c == "\x00" or "\ud800" <= c <= "\udfff" for c in value) else []
    if isinstance(value, dict):
        return [s for v in value.values() for s in _unstorable(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _unstorable(v)]
    return []


def _posted_row(monkeypatch, recipe: IngestResponse) -> dict:
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")
    with patch(
        "recipeparser.io.writers.supabase.httpx.post", return_value=MagicMock(status_code=201, text="")
    ) as post:
        write_recipe_to_supabase(recipe, user_id="u1", recipe_id="r1", ai_processed=True)
    return post.call_args.kwargs["json"]["p_row"]


def test_text_the_database_cannot_hold_does_not_cost_the_cook_the_recipe(monkeypatch):
    """F-1101: Postgres refuses U+0000, and half a surrogate pair cannot be sent at all."""
    recipe = _recipe()
    recipe.title = "Ca\x00ke \ud83d"
    recipe.notes = "Gran\x00's"
    recipe.ingredient_lines = ["1 cup\x00 flour"]
    recipe.direction_steps = ["Mix\x00 flour.\udc4d"]
    recipe.structured_ingredients[0].name = "flour\x00"
    recipe.tokenized_directions[0].text = "Mix\x00 {{ing_01|flour}}."
    recipe.pans[0].raw = "a 20 cm\x00 tin"
    row = _posted_row(monkeypatch, recipe)
    assert _unstorable(row) == []
    assert ascii(row["title"]) == "'Cake '" and row["notes"] == "Gran's"
    assert row["ingredient_lines"] == ["1 cup flour"]
    assert row["direction_steps"] == ["Mix flour."]
    assert row["structured_ingredients"][0]["name"] == "flour"
    assert row["tokenized_directions"][0]["text"] == "Mix {{ing_01|flour}}."
    assert row["pans"][0]["raw"] == "a 20 cm tin"


def test_text_the_database_can_hold_is_written_as_it_was(monkeypatch):
    """A recipe is verbatim: only what cannot be stored is taken out, a form feed or an emoji is not."""
    recipe = _recipe()
    recipe.title = "Cr\u00e8me \U0001f44d"
    recipe.notes = "One\tTwo\r\nThree\x0cFour\x0bFive"
    row = _posted_row(monkeypatch, recipe)
    assert row["title"] == "Cr\u00e8me \U0001f44d"
    assert row["notes"] == "One\tTwo\r\nThree\x0cFour\x0bFive"


def test_row_has_both_video_columns_null_or_not():
    row = _row()
    assert (row["video_url"], row["video_title"]) == (None, None)
    row = _row(video_url="https://vimeo.com/76979871", video_title="Stew")
    assert (row["video_url"], row["video_title"]) == ("https://vimeo.com/76979871", "Stew")
