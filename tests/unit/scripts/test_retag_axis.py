"""The F-205 re-tag's decisions, with no model, network or database in sight."""
from __future__ import annotations

from typing import Any, Dict, List

import pytest

from scripts.retag_axis import (
    Change,
    apply_plan,
    axis_offer,
    created_after,
    main,
    parse_since,
    plan_decisions,
    plan_retag,
    read_plan,
    write_plan,
)

ROWS = [
    {"id": "p", "name": "Protein", "parent_id": None},
    {"id": "eg", "name": "Egg", "parent_id": "p"},
    {"id": "ch", "name": "Chicken", "parent_id": "p"},
    {"id": "po", "name": "Poultry", "parent_id": "p"},
    {"id": "du", "name": "Duck", "parent_id": "po"},
    {"id": "c", "name": "Cuisine", "parent_id": None},
    {"id": "it", "name": "Italian", "parent_id": "c"},
]
GNOCCHI = {"id": "g", "title": "Potato Gnocchi", "ingredient_lines": [], "direction_steps": []}
CURRY = {"id": "k", "title": "Chicken Curry", "ingredient_lines": [], "direction_steps": []}


def _links(*pairs):
    return [{"recipe_id": r, "category_id": c} for r, c in pairs]


def _answer(by_recipe: Dict[str, List[str]]):
    def categorize(batch):
        return {r["id"]: by_recipe.get(r["id"], []) for r in batch}

    return categorize


def _changes(plan):
    return sorted((c.action, c.recipe_id, c.tag) for c in plan.changes)


class TestAxisOffer:
    def test_offers_the_axis_tags_but_not_the_axis_row(self):
        offer = axis_offer(ROWS, "Protein")
        assert offer.axes == {"Protein": ["Egg", "Chicken", "Poultry", "Duck"]}
        assert "Protein" not in offer.tag_ids
        assert offer.scope == {"p", "eg", "ch", "po", "du"}  # the axis row is in scope, to be dropped
        assert offer.parents["Duck"] == "Poultry"

    def test_an_unknown_or_ambiguous_axis_is_refused(self):
        with pytest.raises(ValueError, match="found 0"):
            axis_offer(ROWS, "Main Ingredient")
        with pytest.raises(ValueError, match="found 2"):
            axis_offer(ROWS + [{"id": "p2", "name": "Protein", "parent_id": None}], "Protein")

    def test_a_tag_named_like_the_axis_is_not_the_axis(self):
        with pytest.raises(ValueError, match="found 0"):
            axis_offer(ROWS, "Egg")


class TestPlanRetag:
    def test_the_answer_replaces_the_axis_links(self):
        offer = axis_offer(ROWS, "Protein")
        links = _links(("g", "eg"), ("k", "ch"), ("k", "eg"))
        plan = plan_retag([GNOCCHI, CURRY], links, offer, _answer({"k": ["Chicken"]}))
        assert _changes(plan) == [("drop", "g", "Egg"), ("drop", "k", "Egg")]
        assert plan.kept == 1

    def test_a_new_tag_is_added(self):
        offer = axis_offer(ROWS, "Protein")
        plan = plan_retag([CURRY], [], offer, _answer({"k": ["Chicken"]}))
        assert _changes(plan) == [("add", "k", "Chicken")]
        assert plan.changes[0].category_id == "ch"

    def test_links_on_other_axes_are_never_touched(self):
        offer = axis_offer(ROWS, "Protein")
        plan = plan_retag([GNOCCHI], _links(("g", "it")), offer, _answer({}))
        assert plan.changes == [] and plan.kept == 0

    def test_a_link_to_the_axis_row_is_dropped(self):
        offer = axis_offer(ROWS, "Protein")
        plan = plan_retag([CURRY], _links(("k", "p")), offer, _answer({"k": ["Chicken"]}))
        assert _changes(plan) == [("add", "k", "Chicken"), ("drop", "k", "Protein")]

    def test_a_parent_beside_its_child_is_not_added(self):
        offer = axis_offer(ROWS, "Protein")
        plan = plan_retag([CURRY], [], offer, _answer({"k": ["Poultry", "Duck"]}))
        assert _changes(plan) == [("add", "k", "Duck")]

    def test_a_batch_that_fails_twice_keeps_every_link(self):
        offer = axis_offer(ROWS, "Protein")

        def broken(batch):
            raise RuntimeError("model down")

        plan = plan_retag([GNOCCHI], _links(("g", "eg")), offer, broken)
        assert plan.changes == []
        assert plan.failed == [("Potato Gnocchi", "model down")]

    def test_a_batch_that_fails_once_is_retried(self):
        offer = axis_offer(ROWS, "Protein")
        calls: List[int] = []

        def flaky(batch):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("blip")
            return {}

        plan = plan_retag([GNOCCHI], _links(("g", "eg")), offer, flaky)
        assert len(calls) == 2 and plan.failed == []
        assert _changes(plan) == [("drop", "g", "Egg")]

    def test_recipes_go_in_batches(self):
        offer = axis_offer(ROWS, "Protein")
        sizes: List[int] = []

        def count(batch):
            sizes.append(len(batch))
            return {}

        recipes = [{"id": f"r{i}", "title": "", "ingredient_lines": [], "direction_steps": []} for i in range(23)]
        plan_retag(recipes, [], offer, count)
        assert sizes == [5, 5, 5, 5, 3]  # five, as the import tags (F-246)


class TestThePlanFile:
    def test_round_trip(self, tmp_path):
        offer = axis_offer(ROWS, "Protein")
        plan = plan_retag([GNOCCHI, CURRY], _links(("g", "eg")), offer, _answer({"k": ["Chicken"]}))
        path = str(tmp_path / "plan.csv")
        write_plan(path, "u1", plan)
        assert read_plan(path, "u1") == plan.changes

    def test_a_plan_for_another_user_is_refused(self, tmp_path):
        path = str(tmp_path / "plan.csv")
        offer = axis_offer(ROWS, "Protein")
        write_plan(path, "u1", plan_retag([GNOCCHI], _links(("g", "eg")), offer, _answer({})))
        with pytest.raises(ValueError, match="not u2"):
            read_plan(path, "u2")


class _Recorder:
    """Records each write as (op, recipe_id, category_id); fails the ones named."""

    def __init__(self, fail_on=()):
        self.writes: List[tuple] = []
        self.fail_on = set(fail_on)

    def table(self, name):
        assert name == "recipe_categories"
        return _Query(self)


class _Query:
    def __init__(self, owner):
        self.owner, self.op, self.row, self.filters = owner, None, None, {}

    def upsert(self, rows, **kw: Any):
        assert kw == {"on_conflict": "recipe_id,category_id", "ignore_duplicates": True}
        self.op, self.row = "add", rows[0]
        return self

    def delete(self):
        self.op = "drop"
        return self

    def eq(self, col, value):
        self.filters[col] = value
        return self

    def execute(self):
        rid = self.row["recipe_id"] if self.op == "add" else self.filters["recipe_id"]
        cid = self.row["category_id"] if self.op == "add" else self.filters["category_id"]
        if (self.op, rid, cid) in self.owner.fail_on:
            raise RuntimeError("rejected")
        if self.op == "add":
            assert self.row["user_id"] == "u1"
        self.owner.writes.append((self.op, rid, cid))


def test_apply_adds_before_it_drops():
    changes = [Change("drop", "k", "Curry", "Egg", "eg"), Change("add", "k", "Curry", "Chicken", "ch")]
    sb = _Recorder()
    assert apply_plan(sb, "u1", changes) == (1, 1, 0)
    assert sb.writes == [("add", "k", "ch"), ("drop", "k", "eg")]


def test_apply_reports_a_failed_write_and_carries_on():
    changes = [Change("drop", "g", "Gnocchi", "Egg", "eg"), Change("drop", "k", "Curry", "Egg", "eg")]
    sb = _Recorder(fail_on={("drop", "g", "eg")})
    assert apply_plan(sb, "u1", changes) == (0, 1, 1)
    assert sb.writes == [("drop", "k", "eg")]


class TestSince:
    """--since (Cayenne Fix Roadmap F-246, design D3): re-tag only what was imported after a cutoff."""

    def test_a_zoned_timestamp_is_read_as_utc(self):
        assert parse_since("2026-10-03T21:00:00Z").isoformat() == "2026-10-03T21:00:00+00:00"
        assert parse_since("2026-10-04T07:00:00+10:00").isoformat() == "2026-10-03T21:00:00+00:00"

    def test_a_naive_or_garbled_timestamp_is_refused(self):
        with pytest.raises(ValueError, match="no time zone"):
            parse_since("2026-10-03T21:00:00")
        with pytest.raises(ValueError, match="not an ISO 8601"):
            parse_since("last Friday")

    def test_only_recipes_created_after_the_cutoff_are_kept(self):
        rows = [
            {"id": "before", "created_at": "2026-10-03T20:59:59+00:00"},
            {"id": "at", "created_at": "2026-10-03T21:00:00+00:00"},
            {"id": "after", "created_at": "2026-10-03T21:00:01.123456+00:00"},
            {"id": "zulu", "created_at": "2026-10-05T08:00:00Z"},
            {"id": "none", "created_at": None},
        ]
        kept = created_after(rows, parse_since("2026-10-03T21:00:00Z"))
        assert [r["id"] for r in kept] == ["after", "zulu"]

    def test_since_only_narrows_a_plan(self):
        with pytest.raises(SystemExit, match="only narrows a --plan"):
            main(["--user-id", "u", "--apply", "x.csv", "--since", "2026-10-03T21:00:00Z"])

    def test_a_bad_since_stops_before_any_connection(self, monkeypatch):
        monkeypatch.setattr(
            "scripts.retag_axis.supabase_client", lambda: pytest.fail("connected before checking --since"))
        with pytest.raises(SystemExit, match="no time zone"):
            main(["--user-id", "u", "--axis", "Protein", "--plan", "p.csv", "--since", "2026-10-03"])


def test_the_retag_batches_as_the_import_tags():
    from recipeparser.core.stages.tag import TAG_BATCH_SIZE
    from scripts import retag_axis

    assert retag_axis.BATCH_SIZE == TAG_BATCH_SIZE


def test_retag_axis_refuses_lists():
    rows = ROWS + [
        {"id": "lr", "name": "Lists", "parent_id": None, "key": "lists"},
        {"id": "lt", "name": "To try", "parent_id": "lr"},
    ]
    with pytest.raises(ValueError):
        axis_offer(rows, "Lists")
    assert "To try" not in axis_offer(rows, "Protein").parents


# --- the Decisions re-tag of empty Meal and Course (planning tree, spec 7) ----------------

KEYED = [
    {"id": "me", "name": "Meals", "parent_id": None, "key": "meal"},  # renamed: found by key
    {"id": "bf", "name": "Brekkie", "parent_id": "me", "key": "meal.breakfast"},
    {"id": "lu", "name": "Lunch", "parent_id": "me", "key": "meal.lunch"},
    {"id": "sn", "name": "Snack", "parent_id": "me", "key": "meal.snack"},
    {"id": "di", "name": "Dinner", "parent_id": "me", "key": "meal.dinner"},
    {"id": "de", "name": "Dessert", "parent_id": "me", "key": "meal.dessert"},
    {"id": "co", "name": "Course", "parent_id": None, "key": "course"},
    {"id": "st", "name": "Starter", "parent_id": "co", "key": "course.starter"},
    {"id": "ma", "name": "Main", "parent_id": "co", "key": "course.main"},
    {"id": "si", "name": "Side", "parent_id": "co", "key": "course.side"},
    {"id": "ro", "name": "Role", "parent_id": None, "key": "role"},
    {"id": "rd", "name": "Dish", "parent_id": "ro", "key": "role.dish"},
    {"id": "rc", "name": "Component", "parent_id": "ro", "key": "role.component"},
]


def _recipe(rid, spec=None):
    return {"id": rid, "title": rid.upper(), "ingredient_lines": [], "direction_steps": [], "yield_spec": spec}


def _fake_model(answers):
    """answers: {(axis, recipe_id): (choice, probability)}; anything unlisted is ("none", 0.99)."""
    asked = []

    def choose(axis, batch):
        asked.extend((axis, r["id"]) for r in batch)
        return [answers.get((axis, r["id"]), ("none", 0.99)) for r in batch]

    choose.asked = asked
    return choose


def _decide(links, recipes, answers, disagreed=frozenset()):
    model = _fake_model(answers)
    plan = plan_decisions(KEYED, recipes, links, set(disagreed), model, user_id="u1")
    return plan, model


DISHES = [_recipe("d1"), _recipe("d2"), _recipe("d3")]
DISH_LINKS = _links(("d1", "rd"), ("d2", "rd"), ("d3", "rd"))


class TestPlanDecisions:
    def test_only_dinner_is_added_lunch_and_a_low_dessert_are_not(self):
        recipes = DISHES + [_recipe("cmp", {"kind": "component"}), _recipe("dis")]
        links = DISH_LINKS + _links(("cmp", "rc"), ("dis", "rd"))
        plan, model = _decide(
            links, recipes,
            {("meal", "d1"): ("Dinner", 0.9), ("meal", "d2"): ("Lunch", 0.95), ("meal", "d3"): ("Dessert", 0.7)},
            disagreed={"dis"},
        )
        adds = [(c.recipe_id, c.tag, c.category_id) for c in plan.changes if c.action == "add"]
        assert adds == [("d1", "Dinner", "di")]
        asked_ids = {rid for _, rid in model.asked}
        assert asked_ids == {"d1", "d2", "d3"}  # the component and the disagreement are never put to the model

    def test_a_servings_recipe_used_as_a_component_is_never_put_to_the_model(self):
        used = dict(_recipe("usd", {"kind": "servings"}), used_as="component", used_as_detected=None)
        _, model = _decide(DISH_LINKS + _links(("usd", "rd")), DISHES + [used], {})
        assert {rid for _, rid in model.asked} == {"d1", "d2", "d3"}

    def test_every_other_answer_is_recorded_with_its_probability(self):
        plan, _ = _decide(
            DISH_LINKS, DISHES,
            {("meal", "d1"): ("Dinner", 0.9), ("meal", "d2"): ("Lunch", 0.95), ("meal", "d3"): ("Dessert", 0.7)},
        )
        recorded = {(c.recipe_id, c.tag, c.probability) for c in plan.changes if c.action == "skip"}
        assert ("d2", "Lunch", "0.95") in recorded
        assert ("d3", "Dessert", "0.7") in recorded
        assert all(c.category_id == "" for c in plan.changes if c.action == "skip")

    def test_course_adds_side_but_not_main(self):
        plan, _ = _decide(
            DISH_LINKS, DISHES,
            {("course", "d1"): ("Side", 0.85), ("course", "d2"): ("Main", 0.99), ("course", "d3"): ("Starter", 0.99)},
        )
        adds = [(c.recipe_id, c.tag, c.category_id) for c in plan.changes if c.action == "add"]
        assert adds == [("d1", "Side", "si")]

    def test_an_axis_that_already_has_a_link_is_not_asked(self):
        links = DISH_LINKS + _links(("d1", "lu"), ("d2", "st"))
        plan, model = _decide(links, DISHES, {("meal", "d1"): ("Dinner", 0.99), ("course", "d2"): ("Side", 0.99)})
        assert ("meal", "d1") not in model.asked and ("course", "d2") not in model.asked
        assert ("meal", "d2") in model.asked and ("course", "d1") in model.asked
        assert plan.changes == [c for c in plan.changes if c.action == "skip"] or all(
            c.recipe_id != "d1" or c.tag != "Dinner" for c in plan.changes)

    def test_a_recipe_without_the_dish_link_is_not_asked(self):
        _, model = _decide(_links(("d1", "rd")), DISHES, {})
        assert {rid for _, rid in model.asked} == {"d1"}

    def test_a_batch_that_fails_twice_is_reported_and_writes_nothing(self):
        def broken(axis, batch):
            raise RuntimeError("model down")

        plan = plan_decisions(KEYED, DISHES, DISH_LINKS, set(), broken, user_id="u1")
        assert plan.changes == [] and len(plan.failed) >= 3


def test_an_answer_that_was_not_offered_is_tried_once_more_then_failed():
    from scripts import retag_axis

    class Unoffered:
        calls = 0

        def create(self, **kwargs):
            self.calls += 1
            return {"answers": {k: {"choice": "Brunch", "confidence": 0.99} for k in kwargs["questions"]}}

    client = Unoffered()
    plan = plan_decisions(KEYED, DISHES, DISH_LINKS, set(), retag_axis._decisions_model(client), user_id="u1")
    assert plan.changes == []
    assert client.calls == 4  # one batch per axis, each asked twice
    assert len(plan.failed) == 6 and "not offered" in plan.failed[0][1]


def test_the_plan_file_records_probability_and_apply_enforces_the_floor(tmp_path):
    from scripts.retag_axis import writable

    plan, _ = _decide(
        DISH_LINKS, DISHES,
        {("meal", "d1"): ("Dinner", 0.9), ("meal", "d2"): ("Lunch", 0.95), ("meal", "d3"): ("Dessert", 0.7)},
    )
    path = str(tmp_path / "plan.csv")
    write_plan(path, "u1", plan)
    with open(path, encoding="utf-8") as plan_file:
        assert "probability" in plan_file.readline()
    back = read_plan(path, "u1")
    assert back == plan.changes
    assert [(c.recipe_id, c.tag) for c in back if writable(c)] == [("d1", "Dinner")]
    # a hand-edited line cannot get a Lunch or a 0.7 Dessert written
    assert not writable(Change("add", "d2", "D2", "Lunch", "lu", "0.95"))
    assert not writable(Change("add", "d3", "D3", "Dessert", "de", "0.79"))
    assert writable(Change("add", "d3", "D3", "Dessert", "de", "0.8"))
    # in decisions mode a blank probability or a drop is never writable; an old gemini line outside it is
    assert not writable(Change("add", "d2", "D2", "Lunch", "lu"), decisions=True)
    assert not writable(Change("drop", "d2", "D2", "Dinner", "di", ""), decisions=True)
    assert not writable(Change("drop", "d2", "D2", "Dinner", "di", "0.99"), decisions=True)
    assert writable(Change("add", "k", "Curry", "Chicken", "ch"))


class TestApplyDecisionsPlan:
    def test_apply_writes_only_the_floor_lines_per_user(self, tmp_path, monkeypatch):
        from scripts import retag_axis

        path = str(tmp_path / "plan.csv")
        plan = retag_axis.Plan(changes=[
            Change("add", "d1", "D1", "Dinner", "di", "0.9", "u1"),
            Change("skip", "d2", "D2", "Lunch", "", "0.95", "u1"),
            Change("add", "d3", "D3", "Dessert", "de", "0.5", "u2"),  # a hand-edited low line
            Change("add", "d4", "D4", "Side", "si", "0.8", "u2"),
        ])
        write_plan(path, "", plan)
        calls = []
        monkeypatch.setattr(retag_axis, "apply_plan",
                            lambda sb, uid, cs: calls.append(
                                (uid, [(c.recipe_id, c.tag) for c in cs])) or (len(cs), 0, 0))
        assert retag_axis._apply(object(), None, path) == 0
        assert calls == [("u1", [("d1", "Dinner")]), ("u2", [("d4", "Side")])]

    def test_all_users_needs_the_decisions_model(self):
        with pytest.raises(SystemExit, match="needs --model decisions"):
            main(["--all-users", "--plan", "p.csv", "--axis", "Protein"])


# The real columns of each table the script reads; PostgREST answers 42703 for any other.
_COLUMNS = {
    "categories": {"id", "user_id", "name", "parent_id", "key"},
    "recipes": {
        "id", "user_id", "title", "ingredient_lines", "direction_steps", "created_at", "yield_spec",
        "used_as", "used_as_detected",
    },
    "recipe_categories": {"id", "recipe_id", "category_id"},
    "role_disagreements": {"recipe_id", "user_id", "old_role_key", "yield_role_key", "recorded_at"},
}


class _FakeSb:
    """A read-only fake of the Supabase client: table(name).select().eq()/in_().order().range().execute().

    It rejects a column the real table lacks, in select, eq, in_ and order."""

    def __init__(self, tables):
        self.tables, self.name, self.filters = tables, None, []

    def table(self, name):
        q = _FakeSb(self.tables)
        q.name = name
        return q

    def _known(self, *cols):
        for c in cols:
            if c not in _COLUMNS[self.name]:
                raise AssertionError(f"42703: column {self.name}.{c} does not exist")

    def select(self, cols):
        self._known(*cols.split(","))
        return self

    def eq(self, col, value):
        self._known(col)
        self.filters.append(lambda r: r.get(col) == value)
        return self

    def in_(self, col, values):
        self._known(col)
        self.filters.append(lambda r: r.get(col) in values)
        return self

    def order(self, col):
        self._known(col)
        return self

    def range(self, a, b):
        self._a, self._b = a, b
        return self

    def execute(self):
        rows = [r for r in self.tables[self.name] if all(f(r) for f in self.filters)]
        return type("R", (), {"data": rows[self._a:self._b + 1]})()


def test_the_run_reads_the_disagreement_list_with_the_service_client():
    from scripts import retag_axis

    tables = {
        "categories": [dict(r, user_id="u1") for r in KEYED],
        "recipes": [dict(_recipe(r), user_id="u1") for r in ("d1", "dis")],
        "recipe_categories": [{"recipe_id": r, "category_id": "rd"} for r in ("d1", "dis")],
        "role_disagreements": [{"user_id": "u1", "recipe_id": "dis"}, {"user_id": "u2", "recipe_id": "d1"}],
    }
    model = _fake_model({("meal", "d1"): ("Dinner", 0.9)})
    plan = retag_axis._plan_decisions_for(_FakeSb(tables), "u1", model)
    assert [(c.recipe_id, c.tag) for c in plan.changes if c.action == "add"] == [("d1", "Dinner")]
    assert {rid for _, rid in model.asked} == {"d1"}
    assert retag_axis._users_with_meal(_FakeSb(tables)) == ["u1"]


class TestApplyRechecksTheLiveData:
    def _tables(self, **extra):
        t = {
            "categories": [dict(r, user_id="u1") for r in KEYED] + [
                {"id": "x-di", "name": "Dinner", "parent_id": None, "key": "meal.dinner", "user_id": "u2"}],
            "recipes": [dict(_recipe(r), user_id="u1") for r in ("d1", "dis", "late", "has")]
            + [dict(_recipe("cmp", {"kind": "component"}), user_id="u1"), dict(_recipe("o1"), user_id="u2")],
            "recipe_categories": [{"recipe_id": r, "category_id": "rd"} for r in ("d1", "dis", "late", "has")]
            + [{"recipe_id": "cmp", "category_id": "rd"}, {"recipe_id": "has", "category_id": "lu"}],
            "role_disagreements": [{"user_id": "u1", "recipe_id": "dis"}],
        }
        t.update(extra)
        return t

    def _run(self, tmp_path, lines, monkeypatch, tables=None):
        from scripts import retag_axis

        path = str(tmp_path / "plan.csv")
        write_plan(path, "", retag_axis.Plan(changes=lines))
        calls = []
        monkeypatch.setattr(retag_axis, "apply_plan",
                            lambda sb, uid, cs: calls.append(
                                (uid, [(c.recipe_id, c.category_id) for c in cs])) or (len(cs), 0, 0))
        assert retag_axis._apply(_FakeSb(tables or self._tables()), None, path, decisions=True) == 0
        return calls

    def test_only_a_line_that_still_qualifies_is_written(self, tmp_path, monkeypatch, caplog):
        lines = [
            Change("add", "d1", "D1", "Dinner", "di", "0.9", "u1"),       # good
            Change("add", "late", "L", "Dinner", "rc", "0.9", "u1"),       # role.component's id
            Change("add", "late", "L", "Dinner", "x-di", "0.9", "u1"),     # another account's row
            Change("add", "o1", "O", "Dinner", "di", "0.9", "u1"),         # another user's recipe
            Change("add", "dis", "X", "Dinner", "di", "0.9", "u1"),        # on the disagreement list
            Change("add", "cmp", "C", "Dinner", "di", "0.9", "u1"),        # a component
            Change("add", "has", "H", "Dinner", "di", "0.9", "u1"),        # Meal no longer empty
            Change("add", "late", "L", "Lunch", "lu", "0.99", "u1"),       # not writable
            Change("add", "late", "L", "Dinner", "di", "", "u1"),          # blank probability
            Change("drop", "d1", "D1", "Dinner", "di", "0.9", "u1"),       # a drop
            Change("add", "late", "L", "Dinner", "di", "0.9", "u1"),
            Change("add", "late", "L", "Dessert", "de", "0.9", "u1"),      # second Meal link, same run
        ]
        import logging
        with caplog.at_level(logging.WARNING):
            calls = self._run(tmp_path, lines, monkeypatch)
        assert calls == [("u1", [("d1", "di"), ("late", "di")])]
        assert caplog.text.count("refused") == 10
        assert "disagreement" in caplog.text and "no longer a Dish" in caplog.text
        assert "already has a link" in caplog.text

    def test_a_line_without_a_user_is_refused_under_all_users(self, tmp_path):
        from scripts import retag_axis

        path = str(tmp_path / "plan.csv")
        write_plan(path, "", retag_axis.Plan(changes=[Change("add", "d1", "D1", "Dinner", "di", "0.9", "")]))
        with pytest.raises(SystemExit, match="no user_id"):
            retag_axis._apply(object(), None, path, decisions=True)

    def test_a_drop_is_scoped_by_user(self):
        seen = []

        class Q(_Query):
            def eq(self, col, value):
                seen.append(col)
                return super().eq(col, value)

        class Sb(_Recorder):
            def table(self, name):
                return Q(self)

        apply_plan(Sb(), "u1", [Change("drop", "k", "Curry", "Egg", "eg")])
        assert "user_id" in seen
