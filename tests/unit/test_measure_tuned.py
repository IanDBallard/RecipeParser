"""The tuned categories' accuracy test (scripts/measure_tuned.py), with a fake model. No call is made."""
import json
import sys
import time
import uuid

import pytest

from recipeparser.exceptions import DailyQuotaExhaustedError
from scripts import measure_per_axis_tagging, measure_tuned

SET = measure_tuned.load_set()
CUISINES = [
    "American", "British", "French", "Italian", "Mediterranean", "Mexican", "Middle Eastern", "Indian", "Asian",
    "Spanish", "Greek", "German", "Caribbean", "African", "Vietnamese", "Filipino",
]
NEW_CUISINES = CUISINES[9:]
NESTED = "Diet (Vegan under Vegetarian)"
FLAT = "Diet (Vegan beside Vegetarian)"
# The starter tree's cuisines and the new ones, in the order axes_from_rows offers them.
IMPORT_CUISINES = sorted([*CUISINES, "Chinese", "Japanese", "Thai", "Korean"])
ASIANS = ["Chinese", "Filipino", "Japanese", "Korean", "Thai", "Vietnamese"]


@pytest.fixture(autouse=True)
def _answers_land_in_a_temporary_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _recipe(title, fits=(), either=()):
    return measure_tuned.Recipe(title, ("1 egg",), ("Cook.",), frozenset(fits), frozenset(either), {})


def _group(label, shape="import"):
    return next(g for g in measure_tuned.groups(SET.measured, shape) if g.label == label)


def _fake(answer):
    """A categorize function answering ``answer(title, axis, offered, parents)`` for each row."""
    def categorize(rows, axes, parents):
        (axis, offered), = axes.items()
        return {r["id"]: list(answer(r["title"], axis, offered, parents)) for r in rows}
    return categorize


def _fits_answer(recipes):
    by_title = {r.title: r for r in recipes}
    return lambda title, axis, offered, parents: [t for t in offered if t in by_title[title].fits]


def _scores(recipes, group, answer, runs=1):
    requests = [r for r in measure_tuned.plan(recipes, [group], runs)]
    outcomes = [measure_tuned.send(r, _fake(answer)) for r in requests]
    return measure_tuned.score(outcomes)[(group.shape, group.label)]


# ── the set ─────────────────────────────────────────────────────────────

def test_the_set_is_thirty_recipes_with_distinct_titles():
    assert len(SET.recipes) == 30
    assert len({r.title for r in SET.recipes}) == 30
    assert all(r.ingredient_lines and r.direction_steps for r in SET.recipes)


def test_every_measured_category_has_two_recipes_that_fit_and_a_near_miss():
    for tags in SET.measured.values():
        for tag in tags:
            assert sum(tag in r.fits for r in SET.recipes) >= 2, tag
            assert any(tag in r.near_miss for r in SET.recipes), tag


def test_no_category_is_answered_twice_and_every_name_is_measured():
    known = {t for tags in SET.measured.values() for t in tags}
    for r in SET.recipes:
        near = set(r.near_miss)
        assert not (r.fits & r.either or r.fits & near or r.either & near), r.title
        assert r.fits | r.either | near <= known, r.title


# ── what is asked ───────────────────────────────────────────────────────

def test_the_import_shape_offers_whole_groups():
    offered = {g.label: (g.axis, list(g.tags), g.parents) for g in measure_tuned.groups(SET.measured, "import")}
    diet = ["Pescatarian", "Vegan", "Vegetarian"]
    assert offered == {
        NESTED: ("Diet", diet, {"Vegan": "Vegetarian"}),
        FLAT: ("Diet", diet, {}),
        "Gluten-free": ("Gluten-free", ["Gluten-free"], {}),
        "Dairy-free": ("Dairy-free", ["Dairy-free"], {}),
        "Cuisine": ("Cuisine", IMPORT_CUISINES, {name: "Asian" for name in ASIANS}),
        "Equipment": ("Equipment", sorted(SET.measured["Equipment"]), {}),
        "Occasion": ("Occasion", sorted(SET.measured["Occasion"]), {}),
    }


def test_the_job_shape_offers_only_the_new_categories_where_that_differs():
    offered = {g.label: (list(g.tags), g.parents) for g in measure_tuned.groups(SET.measured, "job")}
    assert offered == {
        "Diet": (["Pescatarian"], {}),
        "Cuisine": (NEW_CUISINES, {"Vietnamese": "Asian", "Filipino": "Asian"}),
    }


@pytest.mark.parametrize("shape,count", [("import", 126), ("job", 36), ("both", 162)])
def test_the_request_counts(shape, count):
    requests = measure_tuned.plan(SET.recipes, measure_tuned.groups(SET.measured, shape), 3)
    assert len(requests) == count
    assert {len(r.recipes) for r in requests} == {5}


def test_a_request_offers_one_group_and_the_recipes_as_a_job_reads_them():
    seen = []

    def categorize(rows, axes, parents):
        seen.append((rows, axes, parents))
        return {}

    request = measure_tuned.plan(SET.recipes, [_group(NESTED)], 1)[0]
    measure_tuned.send(request, categorize)
    (rows, axes, parents), = seen
    assert axes == {"Diet": ["Pescatarian", "Vegan", "Vegetarian"]}
    assert parents == {"Vegan": "Vegetarian"}
    assert [r["id"] for r in rows] == [f"recipe-{i}" for i in range(1, 6)]
    assert rows[0]["title"] == SET.recipes[0].title
    assert rows[0]["ingredient_lines"] == list(SET.recipes[0].ingredient_lines)
    assert rows[0]["direction_steps"] == list(SET.recipes[0].direction_steps)


# ── scoring ─────────────────────────────────────────────────────────────

def test_found_missed_wrong_and_either():
    recipes = [
        _recipe("Hit", fits=["Christmas"]),
        _recipe("Miss", fits=["Christmas"]),
        _recipe("Wrong"),
        _recipe("Either", either=["Christmas"]),
        _recipe("Quiet either", either=["Christmas"]),
    ]
    given = {"Hit": ["Christmas"], "Wrong": ["Christmas", "Halloween"], "Either": ["Christmas"]}
    tally = _scores(recipes, _group("Occasion"), lambda t, *_: given.get(t, []), runs=2)["Christmas"]
    assert (tally.chances, tally.found, tally.missed, tally.wrong) == (4, 2, 2, 2)
    assert tally.not_wanted == 2                       # "either" is neither a chance nor a way to be wrong
    assert tally.misses == [("Miss", 1), ("Miss", 2)]
    assert tally.wrongs == [("Wrong", 1), ("Wrong", 2)]


def test_the_non_measured_cuisines_are_offered_but_not_scored():
    tallies = _scores([_recipe("Pizza")], _group("Cuisine"), lambda *_: ["Italian"])
    assert list(tallies) == NEW_CUISINES
    assert all(t.wrong == 0 for t in tallies.values())


def test_an_answer_is_held_to_the_rules_a_job_holds_it_to():
    # A parent beside its child is pruned, as filter_batch_result does for a job.
    recipes = [_recipe("Stew", fits=["Vegan"], either=["Vegetarian"]), _recipe("Cake", fits=["Vegetarian"])]
    both = lambda *_: ["Vegetarian", "Vegan"]  # noqa: E731
    nested = _scores(recipes, _group(NESTED), both)
    flat = _scores(recipes, _group(FLAT), both)
    assert (nested["Vegetarian"].found, nested["Vegetarian"].missed) == (0, 1)
    assert (flat["Vegetarian"].found, flat["Vegetarian"].missed) == (1, 0)
    assert nested["Vegan"].wrong == flat["Vegan"].wrong == 1


def test_a_perfect_model_finds_everything_and_is_never_wrong():
    for group in measure_tuned.groups(SET.measured, "both"):
        for category, tally in _scores(SET.recipes, group, _fits_answer(SET.recipes)).items():
            assert (tally.found, tally.wrong) == (tally.chances, 0), (group.label, category)
            assert tally.chances >= 2


# ── failures ────────────────────────────────────────────────────────────

def test_a_request_is_retried_once():
    calls = []

    def categorize(rows, axes, parents):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("503")
        return {"recipe-1": ["Christmas"]}

    request = measure_tuned.plan([_recipe("A", fits=["Christmas"])], [_group("Occasion")], 1)[0]
    outcome = measure_tuned.send(request, categorize)
    assert len(calls) == 2 and outcome.answers == [["Christmas"]]


def test_a_request_that_fails_twice_is_left_out_of_the_chances():
    recipes = [_recipe(f"R{i}", fits=["Christmas"]) for i in range(10)]
    calls = []

    def categorize(rows, axes, parents):
        calls.append(rows[0]["title"])
        if rows[0]["title"] == "R5":
            raise ValueError("empty response")
        return {r["id"]: ["Christmas"] for r in rows}

    outcomes = [measure_tuned.send(r, categorize) for r in measure_tuned.plan(recipes, [_group("Occasion")], 1)]
    assert calls == ["R0", "R5", "R5"]
    assert outcomes[1].answers is None and "empty response" in outcomes[1].reason
    tally = measure_tuned.score(outcomes)[("import", "Occasion")]["Christmas"]
    assert (tally.chances, tally.found, tally.missed) == (5, 5, 0)


def test_a_used_up_quota_stops_the_run_at_once():
    calls = []

    def categorize(rows, axes, parents):
        calls.append(1)
        raise DailyQuotaExhaustedError(3600)

    request = measure_tuned.plan(SET.recipes, [_group("Occasion")], 1)[0]
    with pytest.raises(DailyQuotaExhaustedError):
        measure_tuned.send(request, categorize)
    assert len(calls) == 1


# ── the command ─────────────────────────────────────────────────────────

def test_the_count_is_printed_before_the_first_request(capsys):
    before, sent = [], []

    def categorize(rows, axes, parents):
        if not sent:
            before.append(capsys.readouterr().out)
        sent.append(1)
        return {}

    assert measure_tuned.main(["--set", "tuned", "--runs", "3"], lambda: categorize) == 0
    assert "126 requests" in "".join(before)
    assert len(sent) == 126


def test_the_report_names_each_miss_wrong_answer_layout_and_rule(capsys):
    fits = _fits_answer(SET.recipes)

    def answer(title, axis, offered, parents):
        if title == "Paella de Marisco" and axis == "Gluten-free":
            return []
        if title == "Pumpkin Soup" and axis == "Diet" and parents:
            return ["Vegan"]
        return fits(title, axis, offered, parents)

    assert measure_tuned.main(["--set", "tuned", "--runs", "1", "--shape", "both"], lambda: _fake(answer)) == 0
    out = capsys.readouterr().out
    assert "54 requests" in out
    for heading in (f"import: {NESTED}", f"import: {FLAT}", "import: Gluten-free", "job: Diet", "job: Cuisine"):
        assert f"== {heading}" in out
    assert "missed: Paella de Marisco (run 1)" in out
    assert "wrong: Pumpkin Soup (run 1)" in out
    rules = out[out.index("== Rules"):]
    assert [n for n in ("1.", "2.", "3.", "4.") if f"\n{n} " in rules] == ["1.", "2.", "3.", "4."]
    assert "under Vegetarian wrongly given 1 of " in rules and "beside it wrongly given 0 of " in rules
    assert "job: Vegan is not offered" in rules
    four = rules[rules.index("\n4. "):]
    assert "Slow Cooker" in four and "Spanish" in four
    for not_a_suggestion in ("Vegetarian", "Vegan", "Pescatarian", "Gluten-free", "Dairy-free"):
        assert f" {not_a_suggestion}: found" not in four


def test_a_quota_used_up_partway_still_reports_what_was_answered(capsys):
    sent = []

    def categorize(rows, axes, parents):
        sent.append(axes)
        if "Gluten-free" in axes:
            raise DailyQuotaExhaustedError()
        return {}

    with pytest.raises(DailyQuotaExhaustedError):
        measure_tuned.main(["--set", "tuned", "--runs", "1"], lambda: categorize)
    out = capsys.readouterr().out
    # Two Diet layouts of six batches answer, then the first few of Gluten-free stop the run.
    assert "STOPPED after 12 of 42 requests" in out and "partial" in out
    assert f"== import: {NESTED}" in out and len(sent) == 16


def test_outcomes_keep_the_order_of_the_requests():
    place = {r.title: i for i, r in enumerate(SET.recipes)}

    def answer(title, axis, offered, parents):
        return [offered[place[title] % len(offered)]]

    def categorize(rows, axes, parents):
        time.sleep(0.004 * (3 - place[rows[0]["title"]] // 5 % 4))     # later batches answer first
        return _fake(answer)(rows, axes, parents)

    requests = measure_tuned.plan(SET.recipes, measure_tuned.groups(SET.measured, "both"), 1)
    outcomes, stopped = measure_tuned.send_all(requests, categorize)
    assert stopped is None and [o.request for o in outcomes] == requests
    for o in outcomes:
        tags = o.request.group.tags
        assert o.answers == [answer(r.title, None, tags, None) for r in o.request.recipes]


def test_a_failed_request_is_reported_by_name_and_the_exit_is_not_zero(capsys):
    def categorize(rows, axes, parents):
        if "Occasion" in axes and rows[0]["title"] == SET.recipes[0].title:
            raise RuntimeError("gemini down")
        return {}

    assert measure_tuned.main(["--set", "tuned", "--runs", "1"], lambda: categorize) == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and "import: Occasion, run 1, batch 1" in out
    assert "gemini down" in out and SET.recipes[0].title in out


@pytest.mark.parametrize("argv", [
    ["--set", "tuned"], ["--set", "tuned", "--runs", "0"], ["--runs", "1"],
    ["--rescore", "x.jsonl", "--runs", "1"], ["--rescore", "x.jsonl", "--out", "y.jsonl"],
])
def test_bad_arguments_send_nothing(argv):
    with pytest.raises(SystemExit):
        measure_tuned.main(argv, lambda: pytest.fail("a client was built"))


def test_the_script_hands_the_tuned_set_to_the_real_call(monkeypatch):
    calls = []
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-key")
    monkeypatch.setattr(measure_per_axis_tagging.genai, "Client", lambda api_key: "client")
    monkeypatch.setattr(
        measure_per_axis_tagging, "categorize_batch",
        lambda rows, axes, client, parents=None: calls.append((client, parents)) or {},
    )
    monkeypatch.setattr(sys, "argv", ["measure", "--set", "tuned", "--runs", "1", "--shape", "job"])
    with pytest.raises(SystemExit) as stop:
        measure_per_axis_tagging.main()
    assert stop.value.code == 0
    assert len(calls) == 12
    assert calls[0] == ("client", {})


def test_the_old_positional_arguments_still_run_the_old_sample(monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_API_KEY", "not-a-key")
    monkeypatch.setattr(measure_per_axis_tagging.genai, "Client", lambda api_key: "client")
    monkeypatch.setattr(measure_per_axis_tagging, "categorize_batch", lambda *a, **k: {})
    monkeypatch.setattr(sys, "argv", ["measure", "1", "5"])
    measure_per_axis_tagging.main()
    out = capsys.readouterr().out
    assert "[batched run 1]" in out and "alone" not in out


# ── the saved answers ───────────────────────────────────────────────────

def _run(categorize, *extra, runs="1"):
    return measure_tuned.main(["--set", "tuned", "--runs", runs, *extra], lambda: categorize)


def _lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _report_of(out):
    return out[out.index("\n== "):]


def _noisy(rows, axes, parents):
    """The fits, plus on Diet a tag not offered, a parent beside its child, and an id never sent."""
    reply = _fake(_fits_answer(SET.recipes))(rows, axes, parents)
    if "Diet" in axes and parents:
        reply[rows[0]["id"]] = ["Vegetarian", "Vegan", "Keto"]
        reply["recipe-99"] = ["Vegan"]
        del reply[rows[1]["id"]]
    return reply


def test_every_answer_is_saved_with_the_raw_and_the_kept_tags(tmp_path, capsys):
    assert _run(_noisy, "--out", "saved.jsonl") == 0
    header, *lines = _lines(tmp_path / "saved.jsonl")
    assert header["type"] == "header" and (header["runs"], header["shape"]) == (1, "import")
    assert header["model"] == measure_tuned.gemini.GEMINI_MODEL
    assert header["thinking_level"] == measure_tuned.gemini.THINKING_LEVEL
    assert header["date"].endswith("+00:00")
    assert len(lines) == 42
    line = next(x for x in lines if x["label"] == NESTED and x["batch"] == 1)
    assert (line["shape"], line["axis"], line["run"]) == ("import", "Diet", 1)
    assert line["offered"] == ["Pescatarian", "Vegan", "Vegetarian"] and line["parents"] == {"Vegan": "Vegetarian"}
    assert line["recipes"][0] == {
        "title": SET.recipes[0].title, "raw": ["Vegetarian", "Vegan", "Keto"], "kept": ["Vegan"],
    }
    assert line["recipes"][1]["raw"] is None and line["recipes"][1]["kept"] == []
    assert line["unmatched"] == {"recipe-99": ["Vegan"]}
    assert "saved.jsonl" in capsys.readouterr().out


def test_a_line_is_on_disk_as_soon_as_its_request_is_answered(tmp_path):
    seen = []

    def categorize(rows, axes, parents):
        seen.append(len(_lines(tmp_path / "saved.jsonl")))
        time.sleep(0.002)
        return {}

    _run(categorize, "--out", "saved.jsonl")
    assert min(seen) == 1                               # the header is there before the first request
    assert max(seen) > 30                               # and lines follow as they land, not at the end
    assert len(_lines(tmp_path / "saved.jsonl")) == 43


def test_the_default_file_is_new_each_time(tmp_path):
    _run(lambda *a: {}, runs="1")
    _run(lambda *a: {}, runs="1")
    assert len(list(tmp_path.glob("tuned-import-*.jsonl"))) == 2


@pytest.mark.parametrize("out", ["taken.jsonl", "no/such/folder.jsonl"])
def test_a_bad_path_costs_nothing(tmp_path, out):
    (tmp_path / "taken.jsonl").write_text("earlier", encoding="utf-8")
    with pytest.raises((SystemExit, FileNotFoundError)):
        _run(lambda *a: pytest.fail("a request was sent"), "--out", out)
    assert (tmp_path / "taken.jsonl").read_text(encoding="utf-8") == "earlier"


@pytest.mark.parametrize("stop", [KeyboardInterrupt, DailyQuotaExhaustedError])
def test_a_stopped_run_leaves_a_file_that_rescores_as_partial(capsys, stop):
    def categorize(rows, axes, parents):
        if "Gluten-free" in axes:
            raise stop()
        return {}

    with pytest.raises(stop):
        _run(categorize, "--out", "saved.jsonl")
    capsys.readouterr()
    assert measure_tuned.main(["--rescore", "saved.jsonl"], lambda: pytest.fail("a client was built")) == 1
    out = capsys.readouterr().out
    assert "PARTIAL: " in out and " of 42 requests answered" in out
    assert "Gluten-free: not measured" in out


def test_an_error_in_the_report_leaves_the_file_whole(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("report")

    monkeypatch.setattr(measure_tuned, "report", broken)
    with pytest.raises(RuntimeError):
        _run(lambda *a: {}, "--out", "saved.jsonl")
    assert len(_lines(tmp_path / "saved.jsonl")) == 43


def test_rescore_prints_the_same_report_with_no_key_and_no_client(capsys, monkeypatch):
    def categorize(rows, axes, parents):
        if "Occasion" in axes and rows[0]["title"] == SET.recipes[0].title:
            raise RuntimeError("gemini down")
        return _noisy(rows, axes, parents)

    assert _run(categorize, "--out", "saved.jsonl", "--shape", "both", runs="2") == 1
    live = capsys.readouterr().out
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert measure_tuned.main(["--set", "tuned", "--rescore", "saved.jsonl"], lambda: pytest.fail("client")) == 1
    again = capsys.readouterr().out
    assert "Nothing was sent" in again
    assert _report_of(again) == _report_of(live)


def test_rescore_reads_the_golden_set_and_the_filter_as_they_are_now(tmp_path, capsys):
    _run(lambda *a: {}, "--out", "saved.jsonl")
    lines = _lines(tmp_path / "saved.jsonl")
    for line in lines[1:]:
        if line["label"] == "Equipment":
            for recipe in line["recipes"]:
                recipe["raw"], recipe["kept"] = ["Barbecue", "Nonsense"], []      # kept is not trusted
    (tmp_path / "saved.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    capsys.readouterr()
    assert measure_tuned.main(["--rescore", "saved.jsonl"], lambda: None) == 0
    assert "Barbecue: chances 2, found 2, missed 0, wrongly given 28 of 28" in capsys.readouterr().out


def test_a_line_cut_off_mid_write_is_left_out(tmp_path, capsys):
    _run(lambda *a: {}, "--out", "saved.jsonl")
    text = (tmp_path / "saved.jsonl").read_text(encoding="utf-8")
    (tmp_path / "saved.jsonl").write_text(text[:-40], encoding="utf-8")
    capsys.readouterr()
    assert measure_tuned.main(["--rescore", "saved.jsonl"], lambda: None) == 1
    assert "PARTIAL: 41 of 42 requests answered (0 failed, 1 with no answer at all)" in capsys.readouterr().out


# ── optional answers, row ids, partial figures ──────────────────────────

def test_an_optional_answer_is_counted_and_named(capsys):
    recipes = [_recipe("Yes", either=["Christmas"]), _recipe("No", either=["Christmas"]), _recipe("Other")]
    tally = _scores(recipes, _group("Occasion"), lambda t, *_: ["Christmas"] if t == "Yes" else [])["Christmas"]
    assert (tally.optional, tally.optionals) == (2, [("Yes", 1)])
    _run(_fake(lambda t, axis, offered, parents: list(offered)[:2]))
    out = capsys.readouterr().out
    assert "also given to " in out and " optional\n" in out and "optional, given: " in out


def test_a_job_sends_uuid_row_ids_and_an_import_numbers_them():
    seen = {}

    def categorize(rows, axes, parents):
        seen.setdefault(shape, []).append([r["id"] for r in rows])
        return {}

    for shape, label in (("import", "Cuisine"), ("job", "Cuisine")):
        for request in measure_tuned.plan(SET.recipes, [_group(label, shape)], 2):
            measure_tuned.send(request, categorize)
    assert seen["import"][0] == [f"recipe-{i}" for i in range(1, 6)]
    ids = [i for batch in seen["job"] for i in batch]
    assert ids[:30] == ids[30:] and len(set(ids)) == 30
    assert all(str(uuid.UUID(i)) == i for i in ids)


def test_a_group_with_no_answer_is_not_measured_and_a_short_one_is_partial(capsys):
    def categorize(rows, axes, parents):
        if "Gluten-free" in axes or ("Occasion" in axes and rows[0]["title"] == SET.recipes[0].title):
            raise RuntimeError("down")
        return {}

    _run(categorize)
    out = capsys.readouterr().out
    table, rules = out.split("== Rules")
    assert "  Gluten-free: not measured" in table
    assert "import: Gluten-free, Gluten-free: not measured" in rules
    assert "0 of 0" not in out
    christmas = [x for x in out.splitlines() if "Christmas: " in x and "found" in x]
    assert len(christmas) == 2 and all("partial: 5 of 6 requests answered" in x for x in christmas)
    assert "partial" not in next(x for x in out.splitlines() if "Barbecue: " in x)


def test_rule_three_compares_only_the_answers_both_layouts_gave(capsys):
    def categorize(rows, axes, parents):
        if "Diet" in axes and not parents and rows[0]["title"] == SET.recipes[0].title:
            raise RuntimeError("down")                     # the flat layout loses its first batch
        return {r["id"]: ["Vegan"] for r in rows} if "Diet" in axes else {}

    _run(categorize)
    line = next(x for x in capsys.readouterr().out.splitlines() if "under Vegetarian wrongly" in x)
    compared = SET.recipes[5:]
    others = sum("Vegan" not in r.fits | r.either for r in compared)
    fitting = sum("Vegan" in r.fits for r in compared)
    figures = f"wrongly given {others} of {others}, found {fitting}/{fitting}"
    assert f"under Vegetarian {figures}; beside it {figures}" in line
    assert "partial: 25 of 30 recipe answers compared" in line
