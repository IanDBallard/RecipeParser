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
    out = mod.apply_decisions(plan, set())
    assert out == [
        {"step": 1, "text": "For the dough", "kind": "heading"},
        {"step": 2, "text": "Mix the {{ing_01|flour}}.", "kind": "step"},
        {"step": 3, "text": "Sauce", "kind": "heading"},
        {"step": 4, "text": "Simmer.", "kind": "step"},
    ]


def test_plan_lists_plain_colon_lines_for_review():
    row = _row([_d(1, "For the sauce:"), _d(2, "Melt the butter."), _d(3, "Stir in the cream, then simmer until thick:"),
                _d(4, "**Bold:**")])
    plan = mod.plan_row(row)
    assert [p.text for p in plan.proposals] == ["For the sauce:"]  # long line and bold line are not listed
    key = plan.proposals[0].key
    assert mod.apply_decisions(plan, set())[0] == {"step": 1, "text": "For the sauce:", "kind": "step"}
    assert mod.apply_decisions(plan, {key})[0] == {"step": 1, "text": "For the sauce", "kind": "heading"}
    review = mod.render_review([plan])
    assert "- [ ] `" + key + "`" in review and "Melt the butter." in review and "<!-- id:r1 -->" in review
    assert mod.parse_review(review.replace("- [ ]", "- [x]")) == {"r1": {key}}
    assert mod.parse_review(review) == {}


def test_row_already_marked_is_skipped():
    row = _row([_d(1, "A", kind="heading"), _d(2, "B", kind="step")])
    plan = mod.plan_row(row)
    assert plan.status == "marked"
    assert mod.apply_decisions(plan, set()) == row["tokenized_directions"]


def test_malformed_row_is_not_planned():
    assert mod.plan_row(_row("not a list")).status == "malformed"
    assert mod.plan_row(_row([{"step": 1}])).status == "malformed"


def test_stale_row_is_marked():
    row = _row([_d(1, "**Dough**"), _d(2, "Mix.")], body_rev=5, derived_rev=2, derived_attempts=3)
    plan = mod.plan_row(row)
    assert plan.status == "ok"
    sb = FakeSb([{"id": "r1"}])
    assert mod.write_row(sb, row, mod.apply_decisions(plan, set())) is True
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

    assert mod.write_planned(sb, first, set(), reread=reread) == "written"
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
