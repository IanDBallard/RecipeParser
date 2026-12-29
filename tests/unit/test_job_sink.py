"""JobSink bookkeeping (spec 4.2, 4.3, 4.4, 5.1). No network, no FastAPI."""
from __future__ import annotations

from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.adapters.job_sink import SKIPPED_LIST_CAP, JobSink
from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_loss import LostPicture
from recipeparser.core.stages.tag import TagFailure
from recipeparser.models import IngestResponse, StructuredIngredient


def _sink(**kwargs: Any) -> JobSink:
    written: List[Any] = []
    # Real arity — write_recipe_to_supabase(recipe, user_id, recipe_id=None,
    # category_ids=None, on_link_refused=None, ingestion_job_id=None, *, ai_processed) — not a
    # three-positional shape. A fake shaped like
    # the real function is what makes the keyword-vs-positional defect (see
    # test_write_receives_category_ids_by_keyword_and_recipe_id_stays_none)
    # visible to the suite instead of silently binding by position.
    sink = JobSink(
        job_id="job-1",
        user_id="user-1",
        category_ids={},
        write=lambda recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed: written.append(recipe),
        now=kwargs.pop("now", lambda: "fixed-ts"),
        **kwargs,
    )
    sink.written = written  # type: ignore[attr-defined]
    return sink


class _Recipe:
    """The IngestResponse fields JobSink reads."""

    def __init__(self, title: str = "R") -> None:
        self.title = title
        self.source_key: Optional[str] = None
        self.roles: Optional[List[str]] = None


def test_each_result_is_written_immediately_and_counted():
    sink = _sink()

    sink.on_result(_Recipe("A"))
    sink.on_result(_Recipe("B"))

    assert [r.title for r in sink.written] == ["A", "B"]
    assert sink.recipe_count == 2
    assert sink.skipped_count == 0


def test_a_failed_write_is_counted_as_a_skip_not_raised():
    def _boom(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        raise RuntimeError("insert rejected")

    sink = JobSink(job_id="j", user_id="u", category_ids={}, write=_boom, now=lambda: "fixed-ts")

    # False, not None: the pipeline then reports none of its lost pictures (Cayenne F-1081, G4).
    assert sink.on_result(_Recipe("A")) is False

    assert sink.recipe_count == 0
    assert sink.skipped_count == 1
    assert "insert rejected" in sink.skipped[0]["reason"]
    assert sink.skipped[0]["index"] == -1


def test_write_receives_category_ids_by_keyword_and_recipe_id_stays_none():
    """The keyword-vs-positional defect: write_recipe_to_supabase's third
    parameter is recipe_id, fourth is category_ids. Three positional args
    would file the category map as the row id. A fake with the real
    function's arity — not a same-named-third-parameter stand-in — is what
    makes that failure visible instead of silently binding by position.
    """
    calls: List[Dict[str, Any]] = []

    def _write(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        calls.append({"recipe_id": recipe_id, "category_ids": category_ids})

    sink = JobSink(
        job_id="job-1",
        user_id="user-1",
        category_ids={"Dessert": "cat-uuid-1"},
        write=_write,
        now=lambda: "fixed-ts",
    )

    sink.on_result(_Recipe("A"))

    assert calls[0]["category_ids"] == {"Dessert": "cat-uuid-1"}
    assert calls[0]["recipe_id"] is None


def test_a_skipped_chunk_is_named_by_its_label():
    sink = _sink()

    sink.on_skip(Chunk(text="t", input_type=InputType.URL, label="Sticky Toffee Pudding"), "MAX_TOKENS", 3)

    assert sink.skipped == [{"label": "Sticky Toffee Pudding", "index": 3, "reason": "MAX_TOKENS"}]
    assert sink.skipped_count == 1


def test_a_chunk_with_no_label_is_reported_by_index():
    sink = _sink()

    sink.on_skip(Chunk(text="t", input_type=InputType.PDF), "boom", 7)

    assert sink.skipped[0]["label"] is None
    assert sink.skipped[0]["index"] == 7


def test_the_list_is_capped_but_the_count_is_not():
    sink = _sink()

    for i in range(SKIPPED_LIST_CAP + 10):
        sink.on_skip(Chunk(text="t", input_type=InputType.URL), "boom", i)

    assert len(sink.skipped) == SKIPPED_LIST_CAP
    assert sink.skipped_count == SKIPPED_LIST_CAP + 10


def test_progress_is_emitted_once_per_whole_percent():
    sink = _sink()

    for completed in range(1, 828):
        sink.on_progress("PROCESSING", completed, 827)

    assert sink.progress_updates == sorted(set(sink.progress_updates))
    assert len(sink.progress_updates) <= 100
    assert sink.progress_updates[-1] == 100


def test_finalize_omits_progress_on_failure():
    """A job that died at 60% must not claim it never started."""
    sink = _sink()

    payload = sink.finalize_payload(success=False, error_message="reader exploded")

    assert "progress_pct" not in payload
    assert payload["status"] == "error"
    assert payload["error_message"] == "reader exploded"
    assert payload["updated_at"] == "fixed-ts"


def test_finalize_reports_a_hundred_and_the_counts_on_success():
    sink = _sink()
    sink.on_result(_Recipe("A"))
    sink.on_skip(Chunk(text="t", input_type=InputType.URL, label="Lost"), "MAX_TOKENS", 0)

    payload = sink.finalize_payload(success=True, error_message=None)

    assert payload["progress_pct"] == 100
    assert payload["recipe_count"] == 1
    assert payload["skipped_count"] == 1
    assert payload["skipped"] == [{"label": "Lost", "index": 0, "reason": "MAX_TOKENS"}]
    assert payload["status"] == "done"
    assert payload["updated_at"] == "fixed-ts"


def test_a_cancelled_run_finalizes_as_cancelled_keeping_what_it_wrote():
    """The recipes a cancelled import already wrote are really there, so the
    count is real; the percentage is whatever the last update wrote, because a
    job stopped at 60% neither reached 100 nor never started."""
    sink = _sink()
    sink.on_result(_Recipe("A"))
    sink.on_result(_Recipe("B"))

    payload = sink.finalize_payload(success=True, cancelled=True)

    assert payload["status"] == "cancelled"
    assert payload["recipe_count"] == 2
    assert "progress_pct" not in payload


def test_a_cancelled_run_keeps_stage_done():
    """stage says how far the pipeline got; status says how it ended. A
    'CANCELLED' stage would break the client's IngestionStage union."""
    sink = _sink()

    payload = sink.finalize_payload(success=True, cancelled=True)

    assert payload["stage"] == "DONE"


def test_a_run_that_raised_is_an_error_even_if_cancel_was_requested():
    """A cancel request racing an exception must not relabel the failure."""
    sink = _sink()

    payload = sink.finalize_payload(success=False, error_message="reader exploded", cancelled=True)

    assert payload["status"] == "error"
    assert payload["stage"] == "ERROR"
    assert payload["error_message"] == "reader exploded"


def test_an_uncancelled_success_is_unchanged():
    sink = _sink()
    sink.on_result(_Recipe("A"))

    payload = sink.finalize_payload(success=True)

    assert payload["status"] == "done"
    assert payload["stage"] == "DONE"
    assert payload["progress_pct"] == 100


def test_a_cancelled_run_reports_only_the_chunks_it_actually_attempted():
    """Spec S4: un-attempted chunks are counted by the denominator, not
    itemised. 'You stopped it' is one fact, not seven hundred rows -- and the
    skipped list is for losses worth recovering."""
    sink = _sink()
    sink.on_result(_Recipe("A"))
    sink.on_skip(Chunk(text="t", input_type=InputType.URL, label="Lost"), "MAX_TOKENS", 1)

    payload = sink.finalize_payload(success=True, cancelled=True)

    assert payload["skipped_count"] == 1
    assert payload["skipped"] == [{"label": "Lost", "index": 1, "reason": "MAX_TOKENS"}]


class _CitedRecipe(_Recipe):
    def __init__(self, title: str = "R", source_key: Optional[str] = None) -> None:
        super().__init__(title)
        self.source_key = source_key


def test_finalize_carries_the_recipes_source_key_as_the_hint():
    sink = _sink()
    for key in ("cooking.nytimes.com", "cooking.nytimes.com", "cooking.nytimes.com"):
        sink.on_result(_CitedRecipe(source_key=key))
    assert sink.finalize_payload(True)["source_hint"] == "cooking.nytimes.com"


def test_finalize_omits_the_hint_for_a_mixed_batch():
    """A Paprika restore's chunks each carry their own recipe's citation; two
    distinct keys means no single source is true of the batch, so the row
    keeps whatever hint the endpoint already set rather than filing an
    800-recipe archive under one of many sites."""
    sink = _sink()
    sink.on_result(_CitedRecipe(source_key="cooking.nytimes.com"))
    sink.on_result(_CitedRecipe(source_key="seriouseats.com"))
    assert "source_hint" not in sink.finalize_payload(True)


def test_finalize_omits_the_hint_when_no_recipe_carried_a_key():
    sink = _sink()
    sink.on_result(_CitedRecipe(source_key=None))
    sink.on_result(_Recipe())          # no source_key attribute at all
    assert "source_hint" not in sink.finalize_payload(True)


def test_a_recipe_whose_write_failed_does_not_vote():
    def _boom(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        raise RuntimeError("no")

    sink = JobSink(job_id="job-1", user_id="user-1", category_ids={}, write=_boom, now=lambda: "t")
    sink.on_result(_CitedRecipe(source_key="the woks of life"))
    assert "source_hint" not in sink.finalize_payload(True)


# ── Fix Roadmap F-115: a refused category link reaches the job ─────────────


def _refusing_write(*refused_ids: str):
    """A write with the real arity that keeps the recipe but refuses some links."""
    def _write(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        for cid in refused_ids:
            on_link_refused({"category_id": cid, "reason": "409: violates foreign key"})
    return _write


def test_a_refused_category_link_is_recorded_against_the_job(caplog):
    # The writer kept the recipe and lost one link (F-004's row-by-row retry). The
    # job used to hear nothing of it; now the sink records which recipe lost which
    # category, and the job's own log says so.
    sink = JobSink(job_id="job-1", user_id="user-1", category_ids={"Thai": "cat-thai"},
                   write=_refusing_write("cat-gone"), now=lambda: "t")
    with caplog.at_level("WARNING", logger="recipeparser.adapters.job_sink"):
        sink.on_result(_Recipe("Pad Thai"))
    assert sink.refused_link_count == 1
    assert sink.refused_links == [
        {"label": "Pad Thai", "category_id": "cat-gone", "reason": "409: violates foreign key"}
    ]
    assert any("job-1" in r.getMessage() and "Pad Thai" in r.getMessage()
               and "cat-gone" in r.getMessage() for r in caplog.records)


def test_a_refused_link_is_not_a_skipped_section():
    # skipped/skipped_count mean "a section that produced no recipe" to the client
    # ("1 section produced no recipe; it is listed below", "1 missed"). The recipe
    # WAS written, so a lost link must not be reported there: that would be false.
    sink = JobSink(job_id="job-1", user_id="user-1", category_ids={"Thai": "cat-thai"},
                   write=_refusing_write("cat-gone", "cat-also-gone"), now=lambda: "t")
    sink.on_result(_Recipe("Pad Thai"))
    payload = sink.finalize_payload(True)
    assert sink.recipe_count == 1
    assert payload["skipped_count"] == 0 and payload["skipped"] == []
    assert sink.refused_link_count == 2


# The TAG stage's links (Cayenne Fix Roadmap F-246): they arrive after the recipe is written.

class _Tagged:
    def __init__(self, title: str, grid: Dict[str, List[str]]) -> None:
        self.title = title
        self.grid_categories = grid
        self.roles: Optional[List[str]] = None
        self.source_key: Optional[str] = None


_ROLE_IDS = {"role.dish": "r-dish", "role.component": "r-comp"}


def _tag_sink(write_links, row_id: Optional[str] = "row-1", **kwargs: Any) -> JobSink:
    def _write(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        if row_id is None:
            raise RuntimeError("insert rejected")
        return row_id

    return JobSink(
        job_id="job-1", user_id="user-1", category_ids={"Italian": "cat-it"},
        write=_write, now=lambda: "fixed-ts", write_links=write_links, **kwargs,
    )


def test_tags_are_written_to_the_row_the_recipe_was_written_as():
    calls: List[tuple] = []
    sink = _tag_sink(lambda rid, uid, grid, ids, on_link_refused=None: calls.append((rid, uid, grid, ids)))
    recipe = _Tagged("Gnocchi", {})
    sink.on_result(recipe)
    recipe.grid_categories = {"Cuisine": ["Italian"]}
    sink.on_tags(recipe)
    assert calls == [("row-1", "user-1", {"Cuisine": ["Italian"]}, {"Italian": "cat-it"})]


def test_on_tags_links_roles_by_key_beside_the_grid():
    linked: List[tuple] = []

    def _write_links(rid, uid, grid, ids, on_link_refused=None):
        linked.extend((rid, ids.get(name)) for names in grid.values() for name in names)

    # A category of the cook's own named "Dish" is not the Role row.
    sink = _tag_sink(_write_links, role_ids=_ROLE_IDS)
    sink._category_ids["Dish"] = "user-dish"
    recipe = _Tagged("Hummus", {"Cuisine": ["Italian"]})
    sink.on_result(recipe)
    recipe.roles = ["dish", "component"]
    sink.on_tags(recipe)
    assert linked == [("row-1", "cat-it"), ("row-1", "r-dish"), ("row-1", "r-comp")]


def test_roles_are_written_for_a_recipe_with_no_grid_tags():
    calls: List[tuple] = []
    sink = _tag_sink(lambda rid, uid, grid, ids, on_link_refused=None: calls.append((grid, ids)), role_ids=_ROLE_IDS)
    recipe = _Tagged("Stock", {})
    sink.on_result(recipe)
    recipe.roles = ["component"]
    sink.on_tags(recipe)
    assert calls == [({"Role": ["role.component"]}, _ROLE_IDS)]


@pytest.mark.parametrize("failing", ["grid", "roles"])
def test_one_refused_link_write_does_not_cost_the_other(failing):
    written: List[str] = []

    def _write_links(rid, uid, grid, ids, on_link_refused=None):
        kind = "roles" if "Role" in grid else "grid"
        if kind == failing:
            raise RuntimeError("network down")
        written.append(kind)

    sink = _tag_sink(_write_links, role_ids=_ROLE_IDS)
    recipe = _Tagged("Hummus", {"Cuisine": ["Italian"]})
    sink.on_result(recipe)
    recipe.roles = ["dish"]
    sink.on_tags(recipe)  # must not raise
    assert written == [{"grid": "roles", "roles": "grid"}[failing]]
    assert sink.refused_link_count == 1
    assert "network down" in sink.refused_links[0]["reason"]


def test_a_recipe_that_was_never_written_gets_no_tags():
    calls: List[tuple] = []
    sink = _tag_sink(lambda *a, **k: calls.append(a), row_id=None)
    recipe = _Tagged("Gnocchi", {"Cuisine": ["Italian"]})
    sink.on_result(recipe)
    sink.on_tags(recipe)
    assert calls == []


def test_a_recipe_tagged_nothing_writes_nothing():
    calls: List[tuple] = []
    sink = _tag_sink(lambda *a, **k: calls.append(a))
    recipe = _Tagged("Toast", {})
    sink.on_result(recipe)
    sink.on_tags(recipe)
    assert calls == []


def test_a_refused_tag_link_is_counted_on_the_job():
    def _write_links(rid, uid, grid, ids, on_link_refused=None):
        on_link_refused({"category_id": "cat-it", "reason": "409 foreign key"})

    sink = _tag_sink(_write_links)
    recipe = _Tagged("Gnocchi", {"Cuisine": ["Italian"]})
    sink.on_result(recipe)
    sink.on_tags(recipe)
    assert sink.refused_link_count == 1
    assert sink.refused_links == [{"label": "Gnocchi", "category_id": "cat-it", "reason": "409 foreign key"}]


def test_a_failed_tag_write_is_counted_on_the_job_not_raised():
    """The recipe stays written; the tags it lost are a refused link, never only a log line."""
    def _boom(*a, **k):
        raise RuntimeError("network down")

    sink = _tag_sink(_boom)
    recipe = _Tagged("Gnocchi", {"Cuisine": ["Italian"]})
    sink.on_result(recipe)
    sink.on_tags(recipe)  # must not raise
    assert sink.recipe_count == 1
    assert sink.skipped_count == 0
    assert sink.refused_link_count == 1
    assert len(sink.refused_links) == 1
    entry = sink.refused_links[0]
    assert entry["label"] == "Gnocchi"
    assert "network down" in entry["reason"]


def test_a_lost_picture_has_its_own_fields_not_the_refused_links_or_a_skip():
    sink = _sink()
    sink.on_picture_lost(LostPicture("Gnocchi", "not_stored", "the picture could not be stored: bucket unreachable"))
    assert sink.skipped_count == 0
    assert sink.refused_link_count == 0
    assert sink.refused_links == []
    assert sink.pictures_lost_count == 1
    assert sink.pictures_lost == [{"label": "Gnocchi", "code": "not_stored"}]


def test_a_lost_picture_is_logged_with_label_code_and_reason(caplog):
    sink = _sink()
    with caplog.at_level("WARNING"):
        sink.on_picture_lost(LostPicture("Soup", "refused", "could not be downloaded: 403"))
    text = caplog.text
    assert "Soup" in text and "refused" in text and "could not be downloaded: 403" in text


def _strings(value: Any) -> List[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return []


def test_a_title_with_a_null_character_still_ends_the_job_with_its_counts():
    """F-1098: Postgres refuses \\u0000 in jsonb and text, so the payload must carry none."""
    sink = _sink()
    sink.on_skip(Chunk(text="", input_type=InputType.EPUB, label="Pie\x00 Crust\x07"), "no recipe here", 0)
    sink.on_picture_lost(LostPicture("Tart\x00\x1b", "not_stored", "why"))
    payload = sink.finalize_payload(False, "Broke on Tart\x00")
    assert not [s for s in _strings(payload) if any(ord(c) < 0x20 and c not in "\t\n\r" for c in s)]
    assert payload["skipped"] == [{"label": "Pie Crust", "index": 0, "reason": "no recipe here"}]
    assert payload["pictures_lost"] == {"count": 1, "items": [{"label": "Tart", "code": "not_stored"}]}
    assert payload["skipped_count"] == 1 and payload["error_message"] == "Broke on Tart"


def test_a_clean_payload_is_unchanged_tabs_and_newlines_included():
    sink = _sink()
    sink.on_skip(Chunk(text="", input_type=InputType.EPUB, label="Two\tlines\nhere"), "why", 0)
    assert sink.finalize_payload(True)["skipped"][0]["label"] == "Two\tlines\nhere"


def test_the_payload_carries_no_pictures_lost_key_without_a_loss():
    assert "pictures_lost" not in _sink().finalize_payload(True)


def test_the_payload_carries_one_loss():
    sink = _sink()
    sink.on_picture_lost(LostPicture("Soup", "refused", "why"))
    assert sink.finalize_payload(True)["pictures_lost"] == {"count": 1, "items": [{"label": "Soup", "code": "refused"}]}


def test_losses_keep_their_order_and_the_list_is_capped_but_the_count_is_not():
    sink = _sink()
    for n in range(SKIPPED_LIST_CAP + 1):
        sink.on_picture_lost(LostPicture(f"R{n}", "other", "x"))
    lost = sink.finalize_payload(True)["pictures_lost"]
    assert lost["count"] == SKIPPED_LIST_CAP + 1
    assert [i["label"] for i in lost["items"]] == [f"R{n}" for n in range(SKIPPED_LIST_CAP)]


def test_an_error_and_a_cancelled_payload_carry_the_losses_too():
    sink = _sink()
    sink.on_picture_lost(LostPicture("Soup", "not_food", "why"))
    expected = {"count": 1, "items": [{"label": "Soup", "code": "not_food"}]}
    assert sink.finalize_payload(False, error_message="boom")["pictures_lost"] == expected
    assert sink.finalize_payload(True, cancelled=True)["pictures_lost"] == expected


def test_an_axis_that_could_not_be_asked_counts_each_recipe_it_left_untagged():
    sink = _tag_sink(lambda *a, **k: None)
    sink.on_tag_failed(TagFailure("Protein", ["Gnocchi", "Sponge"], "503 unavailable"))
    assert sink.refused_link_count == 2
    assert sink.refused_links == [
        {"label": "Gnocchi", "axis": "Protein", "reason": "503 unavailable"},
        {"label": "Sponge", "axis": "Protein", "reason": "503 unavailable"},
    ]


# ── the beta cap during a job (AI caps D3, D7) ────────────────────────────────


def test_ai_recipes_consume_and_restores_do_not():
    spent = []
    sink = _sink(consume=lambda u: spent.append(u) or True)
    sink.on_result(_Recipe("A"), True)
    sink.on_result(_Recipe("B"), False)  # a Cayenne restore (D3)
    assert spent == ["user-1"]
    assert len(sink.written) == 2


def test_a_refused_consume_stops_the_job_and_writes_nothing_more():
    answers = iter([True, False, False])
    stopped = []
    sink = _sink(consume=lambda u: next(answers), on_cap=lambda: stopped.append(1))
    sink.cap = 2
    for title in ("A", "B", "C"):  # three results of one chunk, one allowance left
        sink.on_result(_Recipe(title), True)
    assert [r.title for r in sink.written] == ["A"]
    assert sink.cap_reached is True
    assert stopped == [1]  # asked once, not per refused recipe
    assert sink.skipped_count == 0  # over-cap recipes are not "missed"


def test_cap_finalizes_done_with_the_note():
    sink = _sink(consume=lambda u: False)
    sink.cap = 5
    sink.recipe_count = 5
    sink.on_result(_Recipe("F"), True)
    payload = sink.finalize_payload(True, cancelled=True)  # the cap's own cancel request
    assert payload["status"] == "done"
    assert payload["stage"] == "DONE"
    assert payload["progress_pct"] == 100
    assert payload["error_message"] == "Stopped at your 5-recipe beta limit. 5 recipes were added."


def test_cap_note_without_a_known_limit_still_reads_sensibly():
    sink = _sink(consume=lambda u: False)
    sink.recipe_count = 3
    sink.on_result(_Recipe("F"), True)
    payload = sink.finalize_payload(True, cancelled=True)
    assert payload["status"] == "done"
    assert payload["error_message"] == "Stopped at your recipe beta limit. 3 recipes were added."


def test_a_user_cancel_without_the_cap_stays_cancelled():
    sink = _sink()
    payload = sink.finalize_payload(True, cancelled=True)
    assert payload["status"] == "cancelled"
    assert "error_message" not in payload


def test_a_run_that_raised_after_the_cap_is_still_an_error():
    sink = _sink(consume=lambda u: False)
    sink.on_result(_Recipe("A"), True)
    assert sink.finalize_payload(False, "boom")["status"] == "error"


def test_after_the_cap_no_further_consume_is_attempted():
    calls = []
    sink = _sink(consume=lambda u: calls.append(1) or False)
    sink.cap = 1
    sink.on_result(_Recipe("A"), True)
    sink.on_result(_Recipe("B"), True)
    assert len(calls) == 1


def test_on_result_returns_false_only_for_a_recipe_refused_at_the_cap():
    answers = iter([True, False])
    sink = _sink(consume=lambda u: next(answers))
    assert sink.on_result(_Recipe("A"), True) is None
    assert sink.on_result(_Recipe("B"), True) is False  # the refusing call
    assert sink.on_result(_Recipe("C"), False) is False  # every call after the cap


def test_each_recipe_is_written_with_the_job_id_by_keyword():
    """Cayenne F-473: recipes.ingestion_job_id is how Recent imports opens exactly a job's recipes."""
    seen: List[Optional[str]] = []

    def _write(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        seen.append(ingestion_job_id)
        return "rid-" + recipe.title

    sink = JobSink(job_id="job-42", user_id="user-1", category_ids={}, write=_write, now=lambda: "t")
    sink.on_result(_Recipe("A"))
    sink.on_result(_Recipe("B"))

    assert seen == ["job-42", "job-42"]


def test_the_writer_is_told_whether_the_model_made_the_recipe():
    """write_recipe spends a delivery's free slot on an import the model made (D1); a restore did not."""
    seen: List[Any] = []
    sink = JobSink(job_id="j", user_id="u", category_ids={}, now=lambda: "t",
                   write=lambda recipe, user_id, **kw: seen.append(kw["ai_processed"]))
    sink.on_result(_Recipe("A"))
    sink.on_result(_Recipe("B"), ai_processed=False)
    assert seen == [True, False]


def test_a_recipe_with_a_refused_line_is_skipped_and_listed(monkeypatch):
    """The real writer's refusal (MeasureFactsError): it costs that recipe, says which line, and posts nothing."""
    monkeypatch.setenv("SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "svc")
    monkeypatch.setenv("ALLOW_LIVE_WRITES_IN_TESTS", "1")

    def _recipe(title: str, **facts: Any) -> IngestResponse:
        line = StructuredIngredient(id="ing_01", kind="ingredient", amount=1, unit="cup", name="flour",
                                    fallback_string="1 cup flour", line_index=0, **facts)
        return IngestResponse(title=title, structured_ingredients=[line], tokenized_directions=[], embedding=[0.0],
            language="en", source_region=None, source_region_from=None)

    sink = JobSink(job_id="j", user_id="u", category_ids={}, now=lambda: "fixed-ts")
    with patch("recipeparser.io.writers.supabase.httpx.post", return_value=MagicMock(status_code=201)) as post:
        sink.on_result(_recipe("Bad", g_each=100))
        sink.on_result(_recipe("Good"))

    (row,) = [c.kwargs["json"]["p_row"] for c in post.call_args_list]
    assert row["title"] == "Good" and row["facts_due"] is True  # a new import waits for its facts
    assert (sink.recipe_count, sink.skipped_count) == (1, 1)
    (skip,) = sink.finalize_payload(True)["skipped"]
    assert (skip["label"], skip["index"]) == ("Bad", -1)
    assert "ingredient 'ing_01'" in skip["reason"]


# ── An import's own lists, made and linked at write time (Recipe Keeper import design 5.3) ──


class _ListRecipe(_Recipe):
    def __init__(self, title: str = "R", list_paths=(), grid=None) -> None:
        super().__init__(title)
        self.list_paths = [list(p) for p in list_paths]
        self.grid_categories = dict(grid or {})


def _list_sink(ensure=None, reload=lambda: {"Weekday Bakes": "id-wb"}, links=None, **kwargs: Any) -> JobSink:
    calls: Dict[str, List[Any]] = {"ensure": [], "links": [], "written": []}

    def _ensure(paths):
        calls["ensure"].append(list(paths))
        return ensure(paths) if ensure else {tuple(p): p[-1] for p in paths}

    def _write(
        recipe, user_id, recipe_id=None, category_ids=None, on_link_refused=None, ingestion_job_id=None, *,
        ai_processed,
    ):
        calls["written"].append((recipe.title, dict(recipe.grid_categories)))
        return f"row-{recipe.title}"

    def _links(rid, user_id, grid, category_ids, on_link_refused=None):
        calls["links"].append((rid, grid, dict(category_ids)))
        if links:
            links(rid, grid, on_link_refused)

    sink = JobSink(
        job_id="j", user_id="u", category_ids={}, write=_write, now=lambda: "ts",
        write_links=_links, ensure_lists=_ensure, reload_category_ids=reload, **kwargs,
    )
    sink.calls = calls  # type: ignore[attr-defined]
    return sink


def test_a_list_is_made_once_and_linked_for_each_recipe():
    sink = _list_sink()
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    sink.on_result(_ListRecipe("B", [("Weekday Bakes",)]))
    assert sink.calls["ensure"] == [[("Weekday Bakes",)]]
    assert [(rid, grid) for rid, grid, _ids in sink.calls["links"]] == [
        ("row-A", {"lists": ["Weekday Bakes"]}),
        ("row-B", {"lists": ["Weekday Bakes"]}),
    ]
    assert sink.calls["links"][0][2] == {"Weekday Bakes": "id-wb"}
    assert sink.refused_link_count == 0


def test_no_list_is_made_for_a_recipe_never_written():
    sink = _list_sink(consume=lambda _u: False)
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    assert sink.calls["ensure"] == [] and sink.calls["links"] == []


def test_a_failed_write_makes_no_list():
    sink = _list_sink()
    sink._write = MagicMock(side_effect=RuntimeError("insert rejected"))
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    assert sink.calls["ensure"] == [] and sink.skipped_count == 1


def test_an_existing_category_name_is_reused():  # Review Focus 4
    sink = _list_sink(ensure=lambda paths: {("Dessert",): "Dessert"}, reload=lambda: {"Dessert": "id-d"})
    sink.on_result(_ListRecipe("A", [("Dessert",)]))
    assert sink.calls["links"][0][1] == {"lists": ["Dessert"]}


def test_a_non_ascii_list_name_round_trips():  # Review Focus 4
    sink = _list_sink(reload=lambda: {"Pâtisserie": "id-p"})
    sink.on_result(_ListRecipe("A", [("Pâtisserie",)]))
    assert sink.calls["ensure"] == [[("Pâtisserie",)]]
    assert sink.calls["links"][0][1] == {"lists": ["Pâtisserie"]}


def test_a_list_that_cannot_be_made_is_a_refused_link():
    def _boom(paths):
        raise RuntimeError("categories insert failed")

    sink = _list_sink(ensure=_boom)
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    assert sink.recipe_count == 1
    assert sink.refused_link_count == 1
    assert sink.refused_links[0]["category_id"] == "Weekday Bakes"
    assert sink.refused_links[0]["reason"].startswith("its list could not be made: ")
    assert sink.calls["links"] == []


def test_a_list_that_keeps_failing_is_tried_three_times_then_refused():
    tries = []

    def _boom(paths):
        tries.append(paths)
        raise RuntimeError("down")

    sink = _list_sink(ensure=_boom)
    for title in "ABCDE":
        sink.on_result(_ListRecipe(title, [("Weekday Bakes",)]))
    assert len(tries) == 3
    assert sink.recipe_count == 5 and sink.refused_link_count == 5


def test_a_list_that_fails_once_is_made_for_the_next_recipe():
    tries = []

    def _flaky(paths):
        tries.append(paths)
        if len(tries) == 1:
            raise RuntimeError("blip")
        return {tuple(p): p[-1] for p in paths}

    sink = _list_sink(ensure=_flaky)
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    sink.on_result(_ListRecipe("B", [("Weekday Bakes",)]))
    assert [rid for rid, _g, _i in sink.calls["links"]] == ["row-B"]
    assert sink.refused_link_count == 1


def test_a_list_made_but_not_reloaded_is_linked_on_the_next_recipe():
    reloads = []

    def _reload():
        reloads.append(1)
        if len(reloads) == 1:
            raise RuntimeError("categories GET 503")
        return {"Weekday Bakes": "id-wb"}

    sink = _list_sink(reload=_reload)
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    sink.on_result(_ListRecipe("B", [("Weekday Bakes",)]))
    assert sink.calls["ensure"] == [[("Weekday Bakes",)]]  # made once, never again
    assert len(reloads) == 2
    assert [rid for rid, _g, _i in sink.calls["links"]] == ["row-B"]
    assert sink.refused_link_count == 1
    assert sink.refused_links[0]["reason"].startswith("its list could not be linked: ")


def test_a_link_write_that_raises_is_a_refused_link():
    def _raise(rid, grid, on_link_refused):
        raise RuntimeError("junction insert failed")

    sink = _list_sink(links=_raise)
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]))
    assert sink.recipe_count == 1 and sink.refused_link_count == 1


def test_a_restore_does_not_make_lists_again():
    sink = _list_sink()
    sink.on_result(_ListRecipe("A", [("Weekday Bakes",)]), ai_processed=False)
    assert sink.calls["ensure"] == [] and sink.calls["links"] == []


def test_lists_never_reach_grid_categories():
    sink = _list_sink()
    recipe = _ListRecipe("A", [("Weekday Bakes",)], grid={"Course": ["Dessert"]})
    sink.on_result(recipe)
    assert sink.calls["written"] == [("A", {"Course": ["Dessert"]})]
    assert recipe.grid_categories == {"Course": ["Dessert"]}


def test_a_recipe_without_lists_makes_none():
    sink = _list_sink()
    sink.on_result(_ListRecipe("A"))
    assert sink.calls["ensure"] == [] and sink.calls["links"] == []


def test_half_a_surrogate_pair_in_a_title_still_ends_the_job_with_its_counts():
    """F-1101: it cannot be encoded as UTF-8, so the update could not even be sent."""
    sink = _sink()
    sink.on_skip(Chunk(text="", input_type=InputType.EPUB, label="Pie \ud83d"), "no recipe here", 0)
    payload = sink.finalize_payload(True)
    assert ascii(payload["skipped"][0]["label"]) == "'Pie '"  # escaped, so a failure can print it


# --- a restored recipe's Role links (role tags design section 7) -------------


def _restored_from_archive(tmp_path, roles: Any) -> IngestResponse:
    """The recipe a restore makes of a Cayenne archive stating ``roles``, with a client that may not be called."""
    from tests.unit.writers.test_supabase_row import _restored_recipe

    return _restored_recipe(tmp_path, roles=roles)


def _restoring_sink(role_ids: Dict[str, str], links: List[tuple], **kwargs: Any) -> JobSink:
    def _write_links(rid, uid, grid, ids, on_link_refused=None):
        links.extend((rid, uid, ids[name]) for names in grid.values() for name in names)

    return _tag_sink(kwargs.pop("write_links", _write_links), role_ids=role_ids, **kwargs)


def test_a_restored_recipes_roles_are_linked_by_key_and_cost_no_allowance(tmp_path):
    links: List[tuple] = []
    spent: List[str] = []
    sink = _restoring_sink(_ROLE_IDS, links, consume=lambda u: not spent.append(u))
    sink.on_result(_restored_from_archive(tmp_path, ["dish", "component"]), ai_processed=False)
    assert links == [("row-1", "user-1", "r-dish"), ("row-1", "user-1", "r-comp")]
    assert spent == [] and sink.refused_link_count == 0


@pytest.mark.parametrize("roles", [[], None])
def test_a_restored_recipe_stating_no_role_is_linked_to_none(tmp_path, roles):
    links: List[tuple] = []
    sink = _restoring_sink(_ROLE_IDS, links)
    sink.on_result(_restored_from_archive(tmp_path, roles), ai_processed=False)
    assert links == [] and sink.refused_link_count == 0


def test_a_missing_role_row_is_reported_and_the_other_link_still_made(tmp_path):
    links: List[tuple] = []
    sink = _restoring_sink({"role.dish": "r-dish"}, links)
    assert sink.on_result(_restored_from_archive(tmp_path, ["dish", "component"]), ai_processed=False) is None
    assert links == [("row-1", "user-1", "r-dish")]
    assert sink.recipe_count == 1
    assert sink.refused_link_count == 1
    assert sink.refused_links[0]["category_id"] == "role.component"
    assert "Role" in sink.refused_links[0]["reason"]


def test_a_failed_role_write_never_fails_the_restored_recipe(tmp_path):
    def _boom(*_a, **_k):
        raise RuntimeError("network down")

    sink = _restoring_sink(_ROLE_IDS, [], write_links=_boom)
    assert sink.on_result(_restored_from_archive(tmp_path, ["dish"]), ai_processed=False) is None
    assert (sink.recipe_count, sink.skipped_count, sink.refused_link_count) == (1, 0, 1)
    assert "network down" in sink.refused_links[0]["reason"]


def test_a_refused_role_link_of_a_restored_recipe_is_counted(tmp_path):
    def _refuse(rid, uid, grid, ids, on_link_refused=None):
        on_link_refused({"category_id": "r-dish", "reason": "409 foreign key"})

    sink = _restoring_sink(_ROLE_IDS, [], write_links=_refuse)
    recipe = _restored_from_archive(tmp_path, ["dish"])
    sink.on_result(recipe, ai_processed=False)
    assert sink.refused_links == [{"label": recipe.title, "category_id": "r-dish", "reason": "409 foreign key"}]


# ── the recipes the variation finder is asked about ──────────────────────────


def test_the_imported_ids_leave_out_restores_and_failed_writes():
    def _write(recipe, user_id, *, ai_processed, **_kw):
        if recipe.title == "Refused":
            raise RuntimeError("insert rejected")
        return f"id-{recipe.title}"

    sink = JobSink(job_id="j", user_id="u", category_ids={}, write=_write, now=lambda: "t")
    sink.on_result(_Recipe("A"))
    sink.on_result(_Recipe("Restored"), ai_processed=False)
    sink.on_result(_Recipe("Refused"))
    sink.on_result(_Recipe("B"))
    assert sink.imported_ids == ["id-A", "id-B"]


def test_a_recipe_refused_at_the_cap_is_not_an_imported_id():
    sink = JobSink(
        job_id="j", user_id="u", category_ids={}, write=lambda *_a, **_k: "id", consume=lambda _u: False,
    )
    sink.on_result(_Recipe("A"))
    assert sink.imported_ids == []
