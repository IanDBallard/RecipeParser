"""POST /recipes/{id}/full-recipe (recipe variations design, section 8): the refusals in their order, the
stream, and when a beta recipe is spent. Every collaborator is a fake: no network, database or model call."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any

import anthropic
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from recipeparser import config
from recipeparser.adapters import api, full_recipe_api
from recipeparser.adapters.ai_gate import PAUSED_DETAIL, AiGate
from recipeparser.core.convention import Convention
from recipeparser.core.full_recipe import RawDraft, SourceRecipe
from tests.unit.ai_search.test_full_recipe import ANSWER
from tests.unit.share_fakes import FakeSupabase, Query, Result
from tests.unit.test_search_endpoint import AUTH, FakeAnthropic, _final, _lines, _verify
from tests.unit.test_search_endpoint import SUB as COOK

OTHER = "22222222-2222-4222-8222-222222222222"
VARIATION = "55555555-5555-4555-8555-555555555551"
ORIGINAL = "55555555-5555-4555-8555-555555555552"
MODEL = "the-model"
TIMEOUT = 77
BODY = {
    "original_id": ORIGINAL,
    "ingredients": ["1 teaspoon cumin"],
    "directions": ["Make Plain lentil bake.", "Stir in the cumin."],
}
DRAFT = {
    "ingredients": [
        {"text": "For the bake", "mark": "same", "was": ""},
        {"text": "2 cups lentils", "mark": "same", "was": ""},
        {"text": "1 teaspoon cumin", "mark": "added", "was": ""},
    ],
    "steps": [
        {"text": "Stir in the cumin.", "mark": "added", "was": ""},
        {"text": "Bake for 30 minutes.", "mark": "same", "was": ""},
    ],
    "left_out": [],
    "gaps": ["Neither recipe gives the oven temperature."],
    "checks": [],
    "servings": "4",
    "prep_time": "10 minutes",
    "cook_time": "30 minutes",
}
CHANGED = "This recipe changed on another device. Try again when this page shows the change."
LINKED = (
    "Plain lentil bake is itself a variation. Write its full recipe first, or change this link in the editor."
)
SUGGESTED = "Plain lentil bake may be a variation too. Answer that on its page first."
FAILED = "The full recipe could not be written. Try again."
NO_ALLOWANCE = "Cayenne could not use one of your beta recipes. You may have none left."
UNUSABLE = {**ANSWER, "steps": [{**ANSWER["steps"][0], "from": ["VS9"]}]}


# -- fakes ----------------------------------------------------------------------------------------


class _ColumnsQuery(Query):
    """A read answers the columns it asked for and no others, as PostgREST does; a column it lacks is a KeyError."""

    columns: list[str]

    def select(self, columns: str = "*", count: str | None = None) -> Query:
        self.columns = [name.split("!")[0].split("(")[0].strip() for name in columns.split(",")]
        return super().select(columns, count)

    def insert(self, rows: list[dict[str, Any]]) -> Query:
        self.op, self.payload = "insert", rows
        return self

    def execute(self) -> Result:
        if self.op == "insert":
            self.fake.tables.setdefault(self.table, []).extend(self.payload)
            return Result(self.payload)
        result = super().execute()
        result.data = [{name: row[name] for name in self.columns} for row in result.data]
        return result


class Db(FakeSupabase):
    def table(self, name: str) -> Query:
        return _ColumnsQuery(self, name)


def _recipe(recipe_id: str, **columns: Any) -> dict[str, Any]:
    """A stored recipe. ``prep_time``, ``cook_time`` and ``base_servings`` disagree with the span columns."""
    row: dict[str, Any] = {
        "id": recipe_id,
        "user_id": COOK,
        "title": "Plain lentil bake",
        "ingredient_lines": ["For the bake", "", "2 cups lentils"],
        "direction_steps": ["Bake for 30 minutes."],
        "notes": "Keeps for a day.",
        "base_servings": 99,
        "prep_time": "99 minutes",
        "cook_time": "99 minutes",
        "language": "en",
        "source_region": "US",
        "recipe_originals": {"language": "en"},
        "short_version": None,
    }
    for name in ("servings", "prep", "cook"):
        suffix = "" if name == "servings" else "_minutes"
        row |= {f"{name}_min{suffix}": None, f"{name}_max{suffix}": None, f"{name}_note": None}
    return row | columns


def _db() -> Db:
    db = Db()
    db.tables["recipes"] = [
        _recipe(
            VARIATION,
            title="Lentil bake with cumin",
            ingredient_lines=BODY["ingredients"],
            direction_steps=BODY["directions"],
            notes=None,
        ),
        _recipe(
            ORIGINAL,
            servings_min=4,
            servings_max=4,
            prep_min_minutes=10,
            prep_max_minutes=10,
            cook_min_minutes=30,
            cook_max_minutes=30,
        ),
    ]
    db.tables["recipe_variations"] = [_answer(VARIATION, ORIGINAL, "linked")]
    db.tables["profiles"] = [{"id": COOK, "base_language": "fr"}]
    return db


def _answer(recipe_id: str, original_id: str, state: str) -> dict[str, Any]:
    return {"user_id": COOK, "recipe_id": recipe_id, "original_id": original_id, "state": state}


def _row(db: Db, recipe_id: str) -> dict[str, Any]:
    return next(r for r in db.tables["recipes"] if r["id"] == recipe_id)


class Setup:
    """The endpoint over its fakes, and what a press cost."""

    def __init__(self, *script: Any, on_call: Any = None, left: int = 5, paused: bool = False) -> None:
        self.db: Db | None = _db()
        self.client: Any = FakeAnthropic(list(script) or [_final(ANSWER)], on_call)
        self.allowance = FakeSupabase()
        self.allowance.tables["ai_allowance"] = [
            {"user_id": COOK, "recipe_cap": 50, "exempt": False, "allowance_left": left}
        ]
        self.allowance.tables["ai_settings"] = [{"id": True, "paused": paused}]
        self.allowance.rpcs["consume_recipe_allowance"] = lambda _p: True
        self.gate = AiGate(lambda: self.allowance, clock=lambda: 1000.0)
        app = FastAPI()
        app.include_router(
            full_recipe_api.build_router(
                _verify, self.gate, lambda: self.client, lambda: self.db, model=MODEL, timeout=TIMEOUT
            )
        )
        self.http = TestClient(app, raise_server_exceptions=False)

    def press(self, body: Any = None, recipe_id: str = VARIATION, headers: Any = None) -> httpx.Response:
        return self.http.post(
            f"/recipes/{recipe_id}/full-recipe",
            json=BODY if body is None else body,
            headers=AUTH if headers is None else headers,
        )

    @property
    def slots(self) -> int:
        return len(self.gate.limits._hour["full_recipe"][COOK])

    @property
    def spent(self) -> list[dict[str, Any]]:
        return self.allowance.calls("consume_recipe_allowance")

    def refused(self, response: httpx.Response, code: int, detail: str) -> None:
        """An ordinary JSON refusal that asked nothing, took no slot and spent nothing."""
        assert (response.status_code, response.json()["detail"]) == (code, detail)
        self.cost_nothing()

    def cost_nothing(self) -> None:
        assert (self.slots, self.spent) == (0, [])
        if self.client is not None:
            assert self.client.calls == 0


def _timeout() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=httpx.Request("POST", "https://x.invalid"))


# -- refusals before the stream, each with the later ones also true ---------------------------------


def test_no_session_is_401_whatever_the_body_says() -> None:
    s = Setup()
    s.client = None
    assert s.press({"original_id": "nonsense"}, headers={}).status_code == 401


@pytest.mark.parametrize(
    "body",
    [
        {**BODY, "original_id": "nonsense"},
        {k: v for k, v in BODY.items() if k != "original_id"},
        {k: v for k, v in BODY.items() if k != "ingredients"},
        {k: v for k, v in BODY.items() if k != "directions"},
        {**BODY, "ingredients": None},
        {**BODY, "directions": [1]},
        {**BODY, "title": "x"},
        {**BODY, "original_id": VARIATION},
        {**BODY, "original_id": VARIATION.upper()},
    ],
    ids=["id", "no id", "no ingredients", "no directions", "null", "number", "extra", "itself", "itself in capitals"],
)
def test_a_malformed_body_or_the_recipe_itself_is_422_before_anything_is_configured(body: Any) -> None:
    s = Setup()
    s.client = s.db = None
    assert s.press(body).status_code == 422
    s.cost_nothing()


def test_a_recipe_id_that_is_not_a_uuid_is_422() -> None:
    assert Setup().press(recipe_id="r1").status_code == 422


def test_no_key_is_503_before_the_recipes_are_looked_for() -> None:
    s = Setup()
    s.client = None
    s.db.tables["recipes"] = []
    s.refused(s.press(), 503, "Writing a full recipe isn't available right now.")
    assert s.db.log == []


def test_no_service_client_is_503() -> None:
    s = Setup()
    s.db = None
    s.refused(s.press(), 503, "Writing a full recipe isn't available right now.")


@pytest.mark.parametrize("theirs", [VARIATION, ORIGINAL])
@pytest.mark.parametrize("gone", [True, False], ids=["gone", "another cook's"])
def test_a_recipe_that_is_not_the_callers_is_404(theirs: str, gone: bool) -> None:
    s = Setup(paused=True)
    s.db.tables["recipe_variations"].append(_answer(ORIGINAL, VARIATION, "linked"))
    if gone:
        s.db.tables["recipes"].remove(_row(s.db, theirs))
    else:
        _row(s.db, theirs)["user_id"] = OTHER
    s.refused(s.press({**BODY, "ingredients": []}), 404, "Recipe not found.")


@pytest.mark.parametrize(("state", "sentence"), [("linked", LINKED), ("suggested", SUGGESTED)])
@pytest.mark.parametrize("points_at", [VARIATION, "55555555-5555-4555-8555-555555555553"], ids=["this", "a third"])
def test_an_original_that_is_itself_a_variation_is_refused(state: str, sentence: str, points_at: str) -> None:
    s = Setup(paused=True)
    s.db.tables["recipe_variations"].append(_answer(ORIGINAL, points_at, state))
    s.refused(s.press({**BODY, "ingredients": []}), 409, sentence)


def test_two_recipes_suggested_as_variations_of_each_other_are_refused_both_ways() -> None:
    s = Setup()
    s.db.tables["recipe_variations"] = [
        _answer(VARIATION, ORIGINAL, "suggested"),
        _answer(ORIGINAL, VARIATION, "suggested"),
    ]
    s.refused(s.press(), 409, SUGGESTED)
    other_way = {"original_id": VARIATION, "ingredients": [], "directions": []}
    s.refused(
        s.press(other_way, recipe_id=ORIGINAL),
        409,
        "Lentil bake with cumin may be a variation too. Answer that on its page first.",
    )


@pytest.mark.parametrize("why", ["has a short version", "answered No", "another cook's answer"])
def test_an_original_known_to_be_complete_passes(why: str) -> None:
    s = Setup()
    answer = _answer(ORIGINAL, VARIATION, "none" if why == "answered No" else "linked")
    if why == "has a short version":
        _row(s.db, ORIGINAL)["short_version"] = "{}"
    if why == "another cook's answer":
        answer["user_id"] = OTHER
    s.db.tables["recipe_variations"].append(answer)
    assert _lines(s.press())[-1] == {"type": "draft", "draft": DRAFT}


def test_a_short_version_of_the_variation_itself_does_not_excuse_the_original() -> None:
    s = Setup()
    _row(s.db, VARIATION)["short_version"] = "{}"
    s.db.tables["recipe_variations"].append(_answer(ORIGINAL, VARIATION, "linked"))
    s.refused(s.press(), 409, LINKED)


@pytest.mark.parametrize(
    "change",
    [
        {"ingredients": []},
        {"ingredients": ["1 teaspoon  cumin"]},
        {"directions": ["Make Plain lentil bake."]},
        {"directions": list(reversed(BODY["directions"]))},
    ],
    ids=["missing", "a space", "a step short", "another order"],
)
def test_text_that_differs_from_the_stored_one_is_409(change: dict[str, Any]) -> None:
    s = Setup(paused=True)
    _row(s.db, VARIATION)["language"] = "und"
    s.db.tables["profiles"] = []  # a language that cannot be found is looked for only once the texts agree
    s.refused(s.press({**BODY, **change}), 409, CHANGED)


def test_a_stored_null_counts_as_an_empty_list() -> None:
    s = Setup()
    _row(s.db, VARIATION)["ingredient_lines"] = None
    s.refused(s.press(), 409, CHANGED)
    assert s.press({**BODY, "ingredients": []}).status_code == 200


def test_paused_is_503_and_no_recipes_left_is_429() -> None:
    paused = Setup(paused=True, left=0)
    paused.refused(paused.press(), 503, PAUSED_DETAIL)
    capped = Setup(left=0)
    capped.refused(capped.press(), 429, "You have no beta recipes left.")


def test_the_eleventh_attempt_in_an_hour_is_429_and_failed_ones_count() -> None:
    s = Setup(*[_timeout()] * 10)
    for n in range(1, 11):
        assert _lines(s.press())[-1]["type"] == "error"
        assert s.slots == n
    response = s.press()
    assert response.status_code == 429
    assert response.json()["detail"].startswith("You can write a full recipe again in ")
    assert int(response.headers["Retry-After"]) > 0
    assert (s.client.calls, s.spent) == (10, [])


@pytest.mark.parametrize("table", ["recipes", "recipe_variations", "profiles"])
def test_a_read_that_fails_is_503_and_logs_no_text(table: str, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    s = Setup()
    _row(s.db, ORIGINAL)["language"] = "und"
    s.db.raises[(table, "select")] = httpx.ReadError("2 cups lentils")
    s.refused(s.press(), 503, FAILED)
    assert "ReadError" in caplog.text
    assert "lentil" not in caplog.text.lower()


@pytest.mark.parametrize("recipe_id", [VARIATION, ORIGINAL])
def test_a_stored_text_that_is_no_list_is_503_and_logs_no_text(
    recipe_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    s = Setup()
    _row(s.db, recipe_id)["ingredient_lines"] = '["2 cups lentils"]'
    s.refused(s.press(), 503, FAILED)
    assert recipe_id in caplog.text
    assert "lentil" not in caplog.text.lower()


# -- what the model is given ------------------------------------------------------------------------


def test_the_call_has_the_settings_and_the_two_recipes_the_right_way_round() -> None:
    s = Setup()
    s.press()
    (request,) = s.client.requests
    assert (request["model"], request["timeout"]) == (MODEL, TIMEOUT)
    original, variation = request["messages"][0]["content"].split("\n\nVARIATION\n")
    assert original == (
        "ORIGINAL\nTitle: Plain lentil bake\nServings: 4  Prep: 10 minutes  Cook: 30 minutes\n"
        "OI1: For the bake\nOI3: 2 cups lentils\nOS1: Bake for 30 minutes.\nNotes: Keeps for a day."
    )
    assert variation == (
        "Title: Lentil bake with cumin\nServings:   Prep:   Cook: \n"
        "VI1: 1 teaspoon cumin\nVS1: Make Plain lentil bake.\nVS2: Stir in the cumin.\nNotes: "
    )


def _sources(s: Setup, monkeypatch: pytest.MonkeyPatch) -> tuple[SourceRecipe, SourceRecipe]:
    """The two recipes as the call is handed them, original first."""
    seen: list[tuple[SourceRecipe, SourceRecipe]] = []

    def write(_client: Any, original: SourceRecipe, variation: SourceRecipe, **_: Any) -> RawDraft:
        seen.append((original, variation))
        return RawDraft.model_validate(ANSWER)

    monkeypatch.setattr(full_recipe_api, "write_full_recipe", write)
    assert _lines(s.press())[-1]["type"] == "draft"
    return seen[0]


def test_servings_and_times_keep_their_ranges_and_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Setup()
    _row(s.db, VARIATION).update(
        servings_min=6, servings_max=8, servings_note="generous",
        prep_min_minutes=30, prep_max_minutes=60, cook_min_minutes=120, cook_max_minutes=120, cook_note="plus chilling",
    )  # fmt: skip
    _, variation = _sources(s, monkeypatch)
    assert (variation.servings, variation.prep_time, variation.cook_time) == (
        "6-8 generous",
        "30 minutes to 1 hour",
        "2 hours (plus chilling)",
    )


@pytest.mark.parametrize(
    ("language", "originals_language", "expected"),
    [
        ("de", "de", Convention("de", "CH")),
        ("en", "de", Convention("en", None)),
        ("und", "und", Convention("fr", "CH")),
        ("und", "de", Convention("fr", None)),
        (None, None, Convention("fr", None)),
        ("zz", "zz", Convention("fr", "CH")),
    ],
    ids=["as found", "translated", "undetermined", "undetermined now", "null", "not a language"],
)
def test_each_recipe_is_read_under_its_own_convention(
    language: str | None, originals_language: str | None, expected: Convention, monkeypatch: pytest.MonkeyPatch
) -> None:
    for own, other in ((ORIGINAL, 0), (VARIATION, 1)):
        s = Setup()
        _row(s.db, own).update(
            language=language, source_region="CH", recipe_originals={"language": originals_language}
        )
        both = _sources(s, monkeypatch)
        assert both[other].conv == expected
        assert both[1 - other].conv == Convention("en", "US")


def test_a_recipe_with_no_original_row_has_no_region(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Setup()
    _row(s.db, ORIGINAL)["recipe_originals"] = None
    assert _sources(s, monkeypatch)[0].conv == Convention("en", None)


@pytest.mark.parametrize("profiles", [[], [{"id": COOK, "base_language": "zz"}]], ids=["no profile", "not a language"])
def test_a_recipe_no_language_can_be_found_for_is_refused_before_it_costs_anything(profiles: Any) -> None:
    s = Setup()
    _row(s.db, VARIATION)["language"] = "und"
    s.db.tables["profiles"] = profiles
    s.refused(s.press(), 503, FAILED)


def test_the_base_language_is_read_only_when_a_recipe_needs_it() -> None:
    s = Setup()
    s.db.tables["profiles"] = []
    assert _lines(s.press())[-1]["type"] == "draft"


# -- the stream, and what is spent --------------------------------------------------------------------


def test_a_draft_is_sent_after_progress_and_spends_one_recipe() -> None:
    s = Setup()
    response = s.press()
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert _lines(response) == [
        {"type": "progress", "text": "Writing the full recipe. This usually takes about half a minute."},
        {"type": "draft", "draft": DRAFT},
    ]
    assert (s.slots, s.spent) == (1, [{"p_user": COOK}])


def test_the_recipe_is_spent_after_the_call_and_nothing_is_stored() -> None:
    s = Setup(on_call=lambda _n: spent_at_call.append(len(s.spent)))
    spent_at_call: list[int] = []
    s.press()
    assert spent_at_call == [0]
    assert {(table, op) for table, op, _ in s.db.log} == {("recipes", "select"), ("recipe_variations", "select")}


@pytest.mark.parametrize(
    ("item", "code", "detail"),
    [
        (_timeout(), "timeout", "That took too long. Try again."),
        (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.invalid")), "failed", FAILED),
        (_final(UNUSABLE), "failed", FAILED),
        (_final({"not": "a draft"}), "failed", FAILED),
        (RuntimeError("2 cups lentils"), "failed", FAILED),
    ],
    ids=["timeout", "api error", "names no line", "not the schema", "anything else"],
)
def test_a_failure_is_one_error_line_and_spends_nothing(
    item: Any, code: str, detail: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    s = Setup(item)
    lines = _lines(s.press())
    assert [line["type"] for line in lines] == ["progress", "error"]
    assert lines[-1] == {"type": "error", "code": code, "detail": detail}
    assert (s.slots, s.spent) == (1, [])
    assert VARIATION in caplog.text
    assert "lentil" not in caplog.text.lower()


def test_a_refused_spend_sends_no_draft() -> None:
    s = Setup()
    s.allowance.rpcs["consume_recipe_allowance"] = lambda _p: False
    lines = _lines(s.press())
    assert [line["type"] for line in lines] == ["progress", "error"]
    assert lines[-1] == {"type": "error", "code": "no_allowance", "detail": NO_ALLOWANCE}
    assert len(s.spent) == 1


def test_a_waiting_line_is_sent_while_the_call_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    assert full_recipe_api.IDLE == (2.0, {"type": "waiting"})
    monkeypatch.setattr(full_recipe_api, "IDLE", (0.02, {"type": "waiting"}))
    s = Setup(on_call=lambda _n: time.sleep(0.3))
    kinds = [line["type"] for line in _lines(s.press())]
    assert kinds[0] == "progress" and kinds[-1] == "draft"
    assert set(kinds[1:-1]) == {"waiting"}


def test_leaving_during_the_call_spends_nothing_and_sends_no_draft() -> None:
    started, release = threading.Event(), threading.Event()

    def block(_n: int) -> None:
        started.set()
        assert release.wait(5)

    s = Setup(on_call=block)
    conv = Convention("en", "US")
    original = SourceRecipe(
        "Plain lentil bake", ["For the bake", "", "2 cups lentils"], ["Bake for 30 minutes."],
        "", "4", "10 minutes", "30 minutes", conv,
    )  # fmt: skip
    variation = SourceRecipe("Lentil bake with cumin", BODY["ingredients"], BODY["directions"], "", "", "", "", conv)
    cancel = threading.Event()
    stream = full_recipe_api.full_recipe_stream(
        recipe_id=VARIATION,
        user_id=COOK,
        original=original,
        variation=variation,
        client=s.client,
        gate=s.gate,
        get_service_client=lambda: None,
        model=MODEL,
        timeout=TIMEOUT,
        cancel=cancel,
    )

    async def leave() -> None:
        assert json.loads(await anext(stream))["type"] == "progress"
        assert await asyncio.to_thread(started.wait, 5)
        await stream.aclose()

    asyncio.run(leave())
    assert cancel.is_set()
    worker = next(t for t in threading.enumerate() if t.name == full_recipe_api.WORKER_NAME)
    release.set()
    worker.join(5)
    assert not worker.is_alive()
    assert (s.client.calls, s.spent) == (1, [])


def test_a_cancel_seen_after_the_call_is_not_an_error() -> None:
    """The one look between the checked draft and the spend, with the worker run on this thread."""
    cancel, lines = threading.Event(), []
    s = Setup(on_call=lambda _n: cancel.set())
    conv = Convention("en", "US")
    full_recipe_api._work(
        recipe_id=VARIATION,
        user_id=COOK,
        original=SourceRecipe(
            "A", ["For the bake", "", "2 cups lentils"], ["Bake for 30 minutes."], "", "4", "", "", conv
        ),
        variation=SourceRecipe("B", BODY["ingredients"], BODY["directions"], "", "", "", "", conv),
        client=s.client,
        gate=s.gate,
        get_service_client=lambda: None,
        model=MODEL,
        timeout=TIMEOUT,
        cancel=cancel,
        emit=lines.append,
    )
    assert s.client.calls == 1
    assert [line and line["type"] for line in lines] == ["progress", None]
    assert s.spent == []


@pytest.mark.parametrize("payload", [ANSWER, UNUSABLE], ids=["a draft", "unusable"])
def test_usage_is_recorded_under_full_recipe(payload: Any) -> None:
    s = Setup(_final(payload))
    s.press()
    assert [(r["user_id"], r["action"], r["step"]) for r in s.db.tables["ai_usage"]] == [
        (COOK, "full_recipe", "write")
    ]


def test_a_draft_logs_ids_and_no_recipe_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    Setup().press()
    assert f"recipe={VARIATION}" in caplog.text and "kind=draft" in caplog.text
    assert "lentil" not in caplog.text.lower() and "cumin" not in caplog.text.lower()


# -- the app --------------------------------------------------------------------------------------------


def test_the_app_serves_the_endpoint_with_its_own_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    s = Setup()
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(api, "_get_supabase_service_client", lambda: s.db)
    monkeypatch.setattr(api, "_help_anthropic", lambda: s.client)
    monkeypatch.setattr(api._ai_gate, "check", lambda user_id, **kw: seen.append((user_id, kw)))
    monkeypatch.setattr(api._ai_gate, "consume_recipe", lambda _user_id: True)
    monkeypatch.setitem(api.app.dependency_overrides, api.verify_supabase_jwt, lambda: {"sub": COOK})
    response = TestClient(api.app).post(f"/recipes/{VARIATION}/full-recipe", json=BODY)
    assert _lines(response)[-1] == {"type": "draft", "draft": DRAFT}
    assert seen == [
        (COOK, {"imports": True, "limit": "full_recipe", "cap_detail": "You have no beta recipes left."})
    ]
    (request,) = s.client.requests
    assert request["model"] == config.FULL_RECIPE_MODEL
    assert request["timeout"] == config.FULL_RECIPE_TIMEOUT_SECS == 120
