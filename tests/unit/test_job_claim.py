from recipeparser.adapters.job_claim import claim_pending


class _Chain:
    def __init__(self, data):
        self.data = data
        self.ops = []

    def select(self, *_a, **_k):
        return self

    def update(self, payload):
        self.ops.append(("update", payload))
        return self

    def eq(self, key, value):
        self.ops.append(("eq", key, value))
        return self

    def order(self, key):
        self.ops.append(("order", key))
        return self

    def limit(self, n):
        self.ops.append(("limit", n))
        return self

    def execute(self):
        return self


class _Sb:
    def __init__(self, select_data, update_data):
        self.issued = [
            _Chain(select_data),
            _Chain(update_data),
        ]
        self._calls = list(self.issued)

    def table(self, _name):
        return self._calls.pop(0)


def test_claim_pending_sets_running_and_the_extra_columns():
    row = {"id": "j1", "status": "pending", "kind": "recategorize"}
    sb = _Sb([row], [row])
    claimed = claim_pending(sb, "recategorize", {"stage": "CATEGORIZING"})
    assert claimed == row
    select, update = sb.issued
    assert ("eq", "kind", "recategorize") in select.ops
    assert ("eq", "status", "pending") in select.ops
    assert ("order", "created_at") in select.ops
    assert ("limit", 1) in select.ops
    assert ("eq", "status", "running") not in select.ops
    payload = update.ops[0][1]
    assert payload["status"] == "running"
    assert payload["stage"] == "CATEGORIZING"
    assert payload["updated_at"]
    assert ("eq", "id", "j1") in update.ops
    assert ("eq", "status", "pending") in update.ops


def test_claim_pending_returns_none_when_the_update_matches_nothing():
    row = {"id": "j1", "status": "pending"}
    sb = _Sb([row], [])
    assert claim_pending(sb, "ingest") is None
    assert sb._calls == []
    assert "stage" not in sb.issued[1].ops[0][1]


def test_claim_pending_returns_none_when_nothing_is_pending():
    sb = _Sb([], [])
    assert claim_pending(sb, "ingest") is None
    assert len(sb._calls) == 1
