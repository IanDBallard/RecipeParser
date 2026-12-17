import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "backfill_direction_headings", Path(__file__).parents[2] / "scripts" / "backfill_direction_headings.py")
mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = mod  # dataclasses look their module up here
_spec.loader.exec_module(mod)


def _row(directions, **extra):
    return {"id": "r1", "title": "Pie", "tokenized_directions": directions, "body_rev": 4, "derived_rev": 4, **extra}


def _d(step, text, **extra):
    return {"step": step, "text": text, **extra}


class _Response:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, db, payload):
        self.db, self.payload, self.filters = db, payload, []

    def eq(self, column, value):
        self.filters.append((column, value))
        return self

    def execute(self):
        self.db.updates.append((self.payload, list(self.filters)))
        return _Response(self.db.replies.pop(0) if len(self.db.replies) > 1 else self.db.replies[0])


class _Table:
    def __init__(self, db):
        self.db = db

    def update(self, payload):
        return _Query(self.db, payload)


class FakeSb:
    def __init__(self, *replies):
        self.updates, self.replies = [], list(replies)

    def table(self, name):
        assert name == "recipes"
        return _Table(self)


def test_plan_marks_every_entry():
    row = _row([_d(1, "**For the dough**"), _d(2, "Mix the {{ing_01|flour}}."), _d(3, "**Sauce:**"), _d(4, "Simmer.")])
    plan = mod.plan_row(row)
    out = mod.apply_decisions(plan, {})
    assert out == [
        {"step": 1, "text": "For the dough", "kind": "heading"},
        {"step": 2, "text": "Mix the {{ing_01|flour}}.", "kind": "step"},
        {"step": 3, "text": "Sauce", "kind": "heading"},
        {"step": 4, "text": "Simmer.", "kind": "step"},
    ]


def test_plan_lists_plain_colon_lines_for_review():
    row = _row([
        _d(1, "For the sauce:"), _d(2, "Melt the butter."),
        _d(3, "Stir in the cream, then simmer until thick:"), _d(4, "**Bold:**"),
    ])
    plan = mod.plan_row(row)
    assert [p.text for p in plan.proposals] == ["For the sauce:"]  # long line and bold line are not listed
    key = plan.proposals[0].key
    assert mod.apply_decisions(plan, {})[0] == {"step": 1, "text": "For the sauce:", "kind": "step"}
    assert mod.apply_decisions(plan, {key: "For the sauce:"})[0] == {
        "step": 1, "text": "For the sauce", "kind": "heading"
    }
    review = mod.render_review([plan])
    assert "- [ ] `" + key + "`" in review and "Melt the butter." in review and "<!-- id:r1 -->" in review
    assert mod.parse_review(review.replace("- [ ]", "- [x]")) == {"r1": {key: "For the sauce:"}}
    assert mod.parse_review(review) == {}


def test_row_already_marked_is_skipped():
    row = _row([_d(1, "A", kind="heading"), _d(2, "B", kind="step")])
    plan = mod.plan_row(row)
    assert plan.status == "marked"
    assert mod.apply_decisions(plan, {}) == row["tokenized_directions"]


def test_malformed_row_is_not_planned():
    assert mod.plan_row(_row("not a list")).status == "malformed"
    assert mod.plan_row(_row([{"step": 1}])).status == "malformed"


def test_stale_row_is_marked():
    row = _row([_d(1, "**Dough**"), _d(2, "Mix.")], body_rev=5, derived_rev=2, derived_attempts=3)
    plan = mod.plan_row(row)
    assert plan.status == "ok"
    sb = FakeSb([{"id": "r1"}])
    assert mod.write_row(sb, row, mod.apply_decisions(plan, {})) is True
    assert len(sb.updates) == 1


def test_write_is_guarded():
    row = _row([_d(1, "Mix.")])
    sb = FakeSb([{"id": "r1"}])
    assert mod.write_row(sb, row, [{"step": 1, "text": "Mix.", "kind": "step"}]) is True
    _, filters = sb.updates[0]
    assert ("body_rev", 4) in filters and ("derived_rev", 4) in filters and ("id", "r1") in filters
    moved = FakeSb([])
    assert mod.write_row(moved, row, [{"step": 1, "text": "Mix.", "kind": "step"}]) is False


def test_only_tokenized_directions_is_written():
    sb = FakeSb([{"id": "r1"}])
    mod.write_row(sb, _row([_d(1, "Mix.")]), [{"step": 1, "text": "Mix.", "kind": "step"}])
    assert set(sb.updates[0][0].keys()) == {"tokenized_directions"}


def test_moved_row_is_read_again_and_replanned():
    first = _row([_d(1, "Mix.")])
    fresh = _row([_d(1, "Mix."), _d(2, "**Bake**")], body_rev=5, derived_rev=5)
    sb = FakeSb([], [{"id": "r1"}])
    reads = []

    def reread(_sb, row_id):
        reads.append(row_id)
        return fresh

    assert mod.write_planned(sb, first, {}, reread=reread) == "written"
    assert reads == ["r1"]
    assert sb.updates[1][0]["tokenized_directions"][1] == {"step": 2, "text": "Bake", "kind": "heading"}
    assert ("body_rev", 5) in sb.updates[1][1]


def test_verify_lists_unmarked_rows():
    rows = [
        _row([_d(1, "A", kind="step")]),
        {**_row([_d(1, "A", kind="step"), _d(2, "B")]), "id": "r2"},
        {**_row([_d(1, "A", kind="bold")]), "id": "r3"},
        {**_row(None), "id": "r4"},
    ]
    assert mod.verify(rows) == ["r2", "r3", "r4"]


def test_record_never_overwrites(tmp_path):
    path = tmp_path / "before.csv"
    path.write_text("earlier run", encoding="utf-8")
    try:
        mod.open_record(path)
    except SystemExit as exc:
        assert "already exists" in str(exc)
    else:
        raise AssertionError("an existing record was opened")
    assert path.read_text(encoding="utf-8") == "earlier run"


def test_tick_is_honoured_only_for_the_reviewed_text():
    plan = mod.plan_row(_row([_d(1, "Mix."), _d(2, "For the sauce:")]))
    key = plan.proposals[0].key
    assert mod.apply_decisions(plan, {key: "For the sauce:"})[1]["kind"] == "heading"
    moved = mod.plan_row(_row([_d(1, "Mix."), _d(2, "Bake until done:")]))
    assert mod.apply_decisions(moved, {key: "For the sauce:"})[1] == {
        "step": 2, "text": "Bake until done:", "kind": "step"
    }
    [message] = mod.tick_mismatches(moved, {key: "For the sauce:"})
    assert "r1" in message and "entry 1" in message and "For the sauce:" in message and "Bake until done:" in message


def test_write_planned_reports_a_mismatched_tick():
    row = _row([_d(1, "Mix."), _d(2, "Bake until done:")])
    warned = []
    sb = FakeSb([{"id": "r1"}])
    mod.write_planned(sb, row, {"step:1": "For the sauce:"}, warn=warned.append)
    assert len(warned) == 1 and "expected 'For the sauce:'" in warned[0]
    assert sb.updates[0][0]["tokenized_directions"][1]["kind"] == "step"


def test_record_holds_only_written_rows_with_their_revs():
    row = _row([_d(1, "Mix.")])
    recorded = []
    moved = FakeSb([], [])  # never writes: three attempts, all moved
    outcome = mod.write_planned(moved, row, {}, reread=lambda _sb, _id: row, on_written=recorded.append)
    assert outcome == "moved" and recorded == []
    ok = FakeSb([{"id": "r1"}])
    mod.write_planned(ok, row, {}, on_written=recorded.append)
    assert [mod.record_line(r) for r in recorded] == [["r1", "Pie", 4, 4, '[{"step": 1, "text": "Mix."}]']]


def test_restore_is_guarded_and_lists_moved_rows(tmp_path):
    records = [
        {
            "id": "r1", "title": "Pie", "body_rev": 4, "derived_rev": 4,
            "tokenized_directions": [{"step": 1, "text": "Mix."}],
        }
    ]
    sb = FakeSb([{"id": "r1"}])
    assert mod.restore_rows(sb, records, True) == (1, [])
    payload, filters = sb.updates[0]
    assert set(payload) == {"tokenized_directions"} and ("body_rev", 4) in filters and ("derived_rev", 4) in filters
    assert mod.restore_rows(FakeSb([]), records, True) == (0, ["r1"])
    dry = FakeSb([])
    assert mod.restore_rows(dry, records, False) == (1, []) and dry.updates == []


def test_restore_dry_run_parses_every_record(tmp_path):
    path = tmp_path / "r.csv"
    path.write_text(
        "id,title,body_rev,derived_rev,tokenized_directions\nr1,Pie,4,4,[]\nr2,Tart,4,4,{not json\n", encoding="utf-8"
    )
    try:
        mod.read_record(path)
    except SystemExit as exc:
        assert "line 3" in str(exc)
    else:
        raise AssertionError("a corrupt record was accepted")


def test_malformed_row_carries_a_reason():
    assert "not a list" in mod.plan_row(_row("x")).reason
    assert "entry 0" in mod.plan_row(_row([{"step": 1}])).reason
    assert "kind" in mod.plan_row(_row([_d(1, "A", kind="bold")])).reason


class _ReadSb:
    def __init__(self, rows):
        self.rows, self.served = rows, False

    def table(self, name):
        return self

    def select(self, *_):
        return self

    def order(self, *_):
        return self

    def range(self, *_):
        return self

    def execute(self):
        data = [] if self.served else self.rows
        self.served = True
        return _Response(data)


def _run_main(monkeypatch, argv, rows):
    import types
    monkeypatch.setitem(sys.modules, "supabase", types.SimpleNamespace(create_client=lambda *_: _ReadSb(rows)))
    monkeypatch.setenv("SUPABASE_URL", "http://x")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "k")
    monkeypatch.setattr(sys, "argv", ["backfill_direction_headings.py", *argv])
    return mod.main()


def test_verify_prints_every_id(monkeypatch, capsys):
    rows = [{**_row([_d(1, "A")]), "id": f"row{i:02d}"} for i in range(30)]
    assert _run_main(monkeypatch, ["--verify"], rows) == 1
    out = capsys.readouterr().out
    assert "row00" in out and "row29" in out


def test_malformed_rows_are_printed_and_fail_the_run(monkeypatch, capsys, tmp_path):
    rows = [_row("junk")]
    assert _run_main(monkeypatch, ["--review", str(tmp_path / "r.md")], rows) == 1
    assert "MALFORMED r1" in capsys.readouterr().out
    assert _run_main(monkeypatch, ["--apply", str(tmp_path / "r.md")], rows) == 1
    assert "MALFORMED r1" in capsys.readouterr().out


def test_record_without_live_is_an_error(monkeypatch, tmp_path):
    (tmp_path / "r.md").write_text("", encoding="utf-8")
    try:
        _run_main(monkeypatch, ["--apply", str(tmp_path / "r.md"), "--record", str(tmp_path / "b.csv")], [])
    except SystemExit as exc:
        assert "--record" in str(exc)
    else:
        raise AssertionError("--record without --live was accepted")


def test_plan_counts_bold_headings_and_lists_those_that_lose_tokens():
    row = _row([_d(1, "**For the dough**"), _d(2, "**{{ing_01|Flour}} Day 1:**"), _d(3, "Mix."), _d(4, "**Sauce**")])
    plan = mod.plan_row(row)
    assert plan.bold_headings == 3
    assert plan.lost_tokens == [("**{{ing_01|Flour}} Day 1:**", "Flour Day 1")]
    assert mod.plan_row(_row([_d(1, "Mix.")])).bold_headings == 0
    assert mod.plan_row(_row([_d(1, "**A**", kind="heading")])).bold_headings == 0  # already marked


def test_review_states_the_bold_count_and_lists_lost_tokens():
    plan = mod.plan_row(_row([_d(1, "**{{ing_01|Flour}} Day 1**"), _d(2, "**Sauce**"), _d(3, "Mix.")]))
    review = mod.render_review([plan])
    assert "Bold lines that become headings: 2" in review
    assert "## Bold headings that lose tokens" in review
    assert "r1 Pie: **{{ing_01|Flour}} Day 1** → Flour Day 1" in review
    assert mod.parse_review(review.replace("- [ ]", "- [x]")) == {}  # information only, nothing to tick
    clean = mod.render_review([mod.plan_row(_row([_d(1, "**Sauce**")]))])
    assert "Bold lines that become headings: 1" in clean and "lose tokens" not in clean


def test_bold_count_is_printed_by_review_and_apply(monkeypatch, capsys, tmp_path):
    rows = [_row([_d(1, "**{{ing_01|Flour}} Day 1**"), _d(2, "**Sauce**"), _d(3, "Mix.")])]
    review = tmp_path / "r.md"
    assert _run_main(monkeypatch, ["--review", str(review)], rows) == 0
    assert "2 bold line(s) become headings" in capsys.readouterr().out
    assert _run_main(monkeypatch, ["--apply", str(review)], rows) == 0
    assert "2 bold line(s) become headings" in capsys.readouterr().out


def test_a_bad_tick_key_fails_before_anything_is_written(monkeypatch, tmp_path):
    plan = mod.plan_row(_row([_d(1, "For the sauce:")]))
    review = mod.render_review([plan]).replace("`step:0`", "`step:one`").replace("- [ ]", "- [x]")
    path = tmp_path / "r.md"
    path.write_text(review, encoding="utf-8")
    try:
        mod.parse_review(review)
    except SystemExit as exc:
        assert "step:one" in str(exc) and "line" in str(exc)
    else:
        raise AssertionError("a bad tick key was accepted")
    try:
        _run_main(monkeypatch, ["--apply", str(path), "--live", "--record", str(tmp_path / "b.csv")],
                  [_row([_d(1, "For the sauce:")])])
    except SystemExit as exc:
        assert "step:one" in str(exc)
    else:
        raise AssertionError("a bad tick key was accepted")
    assert not (tmp_path / "b.csv").exists()
