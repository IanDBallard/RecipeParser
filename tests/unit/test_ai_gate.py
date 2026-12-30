import math
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from recipeparser.adapters import ai_gate
from recipeparser.adapters.ai_gate import AiGate, NoAllowanceError


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _sb(*, paused=False, row=None, consume=True):
    sb = MagicMock()

    def table(name):
        q = MagicMock()
        data = [{"paused": paused}] if name == "ai_settings" else ([row] if row else [])
        q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = data
        return q

    sb.table.side_effect = table
    sb.rpc.return_value.execute.return_value.data = consume
    return sb


ROW = {"recipe_cap": 2000, "exempt": False, "allowance_left": 1990}
EXEMPT = {"recipe_cap": 2000, "exempt": True, "allowance_left": None}


def test_allows_when_not_paused_and_under_cap() -> None:
    AiGate(lambda: _sb(row=ROW)).check("u1", imports=True)


def test_paused_refuses_503_unless_exempt() -> None:
    with pytest.raises(HTTPException) as e:
        AiGate(lambda: _sb(paused=True, row=ROW)).check("u1")
    assert (e.value.status_code, e.value.detail) == (503, ai_gate.PAUSED_DETAIL)
    AiGate(lambda: _sb(paused=True, row=EXEMPT)).check("u1", imports=True)


def test_at_cap_refuses_imports_429_but_not_other_ai() -> None:
    gate = AiGate(lambda: _sb(row={**ROW, "allowance_left": 0}))
    with pytest.raises(HTTPException) as e:
        gate.check("u1", imports=True)
    assert (e.value.status_code, e.value.detail) == (429, "You've used all 2000 of your beta recipe imports.")
    gate.check("u1")  # a picture or a classify is not capped (D4)


def test_exempt_passes_the_cap() -> None:
    AiGate(lambda: _sb(row=EXEMPT)).check("u1", imports=True)


def test_missing_row_fails_closed_as_paused() -> None:
    with pytest.raises(HTTPException) as e:
        AiGate(lambda: _sb(row=None)).check("u1")
    assert e.value.status_code == 503


def test_unconfigured_database_allows() -> None:
    gate = AiGate(lambda: None)
    gate.check("u1", imports=True, embed=True)
    assert gate.consume_recipe("u1") is True


def test_paused_is_cached_for_30_seconds() -> None:
    clock = _Clock()
    state = {"paused": False}
    sb = MagicMock()

    def table(name):
        q = MagicMock()
        data = [{"paused": state["paused"]}] if name == "ai_settings" else [ROW]
        q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = data
        return q

    sb.table.side_effect = table
    gate = AiGate(lambda: sb, clock=clock)
    assert gate.paused() is False
    state["paused"] = True
    clock.t = 29.0
    assert gate.paused() is False
    clock.t = 30.5
    assert gate.paused() is True


def test_embed_rate_limit_is_60_a_minute_per_user() -> None:
    clock = _Clock()
    gate = AiGate(lambda: _sb(row=ROW), clock=clock)
    for _ in range(60):
        gate.check("u1", embed=True)
    with pytest.raises(HTTPException) as e:
        gate.check("u1", embed=True)
    assert (e.value.status_code, e.value.detail) == (429, ai_gate.EMBED_RATE_DETAIL)
    gate.check("u2", embed=True)  # another user is unaffected
    clock.t = 60.1
    gate.check("u1", embed=True)  # the window rolled


def test_consume_true_false_and_rpc_error_fails_closed() -> None:
    assert AiGate(lambda: _sb(row=ROW, consume=True)).consume_recipe("u1") is True
    assert AiGate(lambda: _sb(row=ROW, consume=False)).consume_recipe("u1") is False
    sb = _sb(row=ROW)
    sb.rpc.return_value.execute.side_effect = RuntimeError("down")
    assert AiGate(lambda: sb).consume_recipe("u1") is False


def test_a_settings_read_error_counts_as_paused() -> None:
    sb = MagicMock()
    sb.table.side_effect = RuntimeError("down")
    assert AiGate(lambda: sb).paused() is True


def test_exempt_passes_the_embed_check_while_paused() -> None:
    AiGate(lambda: _sb(paused=True, row=EXEMPT)).check("u1", embed=True)


def test_ai_allowed_matrix() -> None:
    assert AiGate(lambda: _sb(paused=False, row=ROW)).ai_allowed("u1") is True
    assert AiGate(lambda: _sb(paused=True, row=EXEMPT)).ai_allowed("u1") is True
    assert AiGate(lambda: _sb(paused=True, row=ROW)).ai_allowed("u1") is False
    assert AiGate(lambda: _sb(paused=True, row=None)).ai_allowed("u1") is False


def test_read_ai_allowed_answers_as_ai_allowed_does_but_raises_what_it_cannot_read() -> None:
    assert AiGate(lambda: None).read_ai_allowed("u1") is True
    assert AiGate(lambda: _sb(paused=False, row=None)).read_ai_allowed("u1") is True
    assert AiGate(lambda: _sb(paused=True, row=EXEMPT)).read_ai_allowed("u1") is True
    assert AiGate(lambda: _sb(paused=True, row=ROW)).read_ai_allowed("u1") is False
    with pytest.raises(NoAllowanceError):
        AiGate(lambda: _sb(paused=True, row=None)).read_ai_allowed("u1")
    down = MagicMock()
    down.table.side_effect = ConnectionError("down")
    gate = AiGate(lambda: down)
    assert gate.paused() is True
    with pytest.raises(ConnectionError):  # not the answer paused() has just kept
        gate.read_ai_allowed("u1")


def test_ai_allowed_is_false_when_paused_and_the_allowance_read_raises() -> None:
    sb = _sb(paused=True, row=ROW)
    real_table = sb.table.side_effect

    def table(name):
        if name == "ai_allowance":
            raise RuntimeError("down")
        return real_table(name)

    sb.table.side_effect = table
    assert AiGate(lambda: sb).ai_allowed("u1") is False


def test_a_raising_client_factory_fails_closed() -> None:
    def boom():
        raise RuntimeError("no client")

    gate = AiGate(boom)
    with pytest.raises(HTTPException) as e:
        gate.check("u1", imports=True)
    assert e.value.status_code == 503
    assert gate.paused() is True
    assert gate.consume_recipe("u1") is False


# --- search rate limit (Cayenne AI search §8) ---


def _search_gate(clock, *, paused=False, exempt=False):
    return AiGate(lambda: _sb(paused=paused, row=EXEMPT if exempt else ROW), clock=clock)


def test_search_allows_ten_an_hour_then_429() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="search")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="search")
    assert (e.value.status_code, e.value.detail) == (429, "You can search more deeply again in 60 minutes.")
    gate.check("u2", limit="search")  # another user is unaffected


def test_search_hour_window_slides() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for _ in range(10):
        gate.check("u1", limit="search")
    clock.t = 3600.0
    gate.check("u1", limit="search")


def test_search_day_cap_thirty() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for hour in range(3):
        clock.t = hour * 3600.0
        for _ in range(10):
            gate.check("u1", limit="search")
    clock.t = 3 * 3600.0  # the hour window is clear
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="search")
    assert e.value.status_code == 429
    assert e.value.headers["Retry-After"] == str(86400 - 3 * 3600)
    assert e.value.detail == "You can search more deeply again in 21 hours."


def test_search_exempt_uncapped_and_unpaused() -> None:
    gate = _search_gate(_Clock(), paused=True, exempt=True)
    for _ in range(50):
        gate.check("u1", limit="search")


def test_search_paused_503_for_non_exempt() -> None:
    with pytest.raises(HTTPException) as e:
        _search_gate(_Clock(), paused=True).check("u1", limit="search")
    assert (e.value.status_code, e.value.detail) == (503, ai_gate.PAUSED_DETAIL)


def test_search_refusal_spends_no_slot() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for _ in range(10):
        gate.check("u1", limit="search")
    clock.t = 1000.0
    for _ in range(5):
        with pytest.raises(HTTPException):
            gate.check("u1", limit="search")
    clock.t = 3600.0  # the first window clears on schedule, the refusals extended nothing
    for _ in range(10):
        gate.check("u1", limit="search")


def test_search_retry_after_header() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for _ in range(10):
        gate.check("u1", limit="search")
    clock.t = 0.4
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="search")
    seconds = gate.limits.search_retry_after("u1")
    assert e.value.headers["Retry-After"] == str(math.ceil(seconds)) == "3600"
    assert gate.limits.search_retry_after("nobody") == 0


def test_spend_raises_worded_429_with_retry_after() -> None:
    gate = _search_gate(_Clock())
    for _ in range(30):
        gate.spend("page_pictures", "u1")
    with pytest.raises(HTTPException) as e:
        gate.spend("page_pictures", "u1")
    assert e.value.status_code == 429
    assert e.value.detail == "You can look at the page's pictures again in 60 minutes."
    assert e.value.headers["Retry-After"] == "3600"
    gate.spend("page_pictures", "u2")  # another user is unaffected
    gate.spend("page_picture", "u1")  # the other kind keeps its own windows


def test_spend_spends_a_slot_for_an_exempt_cook() -> None:
    gate = _search_gate(_Clock(), exempt=True)
    for _ in range(30):
        gate.spend("page_pictures", "u1")
    with pytest.raises(HTTPException) as e:
        gate.spend("page_pictures", "u1")
    assert e.value.status_code == 429


def test_check_still_skips_exempt_cooks() -> None:
    gate = _search_gate(_Clock(), paused=True, exempt=True)
    for _ in range(31):
        gate.check("u1", limit="page_pictures")
    # the exempt check spent no slot, so a spend still finds all 30 free
    for _ in range(30):
        gate.spend("page_pictures", "u1")


def test_search_when_wording() -> None:
    assert ai_gate.search_when(45) == "a minute"
    assert ai_gate.search_when(1200) == "20 minutes"
    assert ai_gate.search_when(2 * 3600 + 600) == "3 hours"
    assert ai_gate.search_when(89 * 60) == "89 minutes"
    assert ai_gate.search_when(90 * 60) == "2 hours"


def test_search_does_not_touch_embed_window() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="search")
    for _ in range(60):
        gate.check("u1", embed=True)


# --- find windows (Brave search turn): apart from the search slots ---


def test_find_has_its_own_windows() -> None:
    gate = _search_gate(_Clock())
    for _ in range(30):
        gate.check("u1", limit="find")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="find")
    assert e.value.status_code == 429
    assert "You can search again in" in e.value.detail
    assert e.value.headers["Retry-After"] == "3600"
    gate.check("u1", limit="search")  # the search allowance is untouched
    gate.check("u2", limit="find")  # another user is unaffected


def test_find_day_window() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for hour, count in enumerate((30, 30, 30, 10)):
        clock.t = hour * 3600.0
        for _ in range(count):
            gate.check("u1", limit="find")
    clock.t = 4 * 3600.0  # the hour window is clear, the day holds 100
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="find")
    assert e.value.status_code == 429
    assert e.value.headers["Retry-After"] == str(86400 - 4 * 3600)
    assert e.value.detail == "You can search again in 20 hours."


def test_search_slots_do_not_spend_finds() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="search")
    gate.check("u1", limit="find")


def test_exempt_is_not_capped_for_finds() -> None:
    gate = _search_gate(_Clock(), paused=True, exempt=True)
    for _ in range(150):
        gate.check("u1", limit="find")


def test_paused_refuses_finds() -> None:
    with pytest.raises(HTTPException) as e:
        _search_gate(_Clock(), paused=True).check("u1", limit="find")
    assert (e.value.status_code, e.value.detail) == (503, ai_gate.PAUSED_DETAIL)


# --- help windows (Help answers): apart from search and find ---


def test_help_allows_twenty_an_hour_then_429_with_its_sentence() -> None:
    gate = _search_gate(_Clock())
    for _ in range(20):
        gate.check("u1", limit="help")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="help")
    assert (e.value.status_code, e.value.detail) == (429, "You can ask Help again in 60 minutes.")
    assert e.value.headers["Retry-After"] == "3600"
    gate.check("u1", limit="search")  # the other allowances are untouched
    gate.check("u1", limit="find")
    gate.check("u2", limit="help")


def test_help_day_window_sixty() -> None:
    clock = _Clock()
    gate = _search_gate(clock)
    for hour in range(3):
        clock.t = hour * 3600.0
        for _ in range(20):
            gate.check("u1", limit="help")
    clock.t = 3 * 3600.0
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="help")
    assert e.value.status_code == 429
    assert e.value.headers["Retry-After"] == str(86400 - 3 * 3600)
    assert e.value.detail == "You can ask Help again in 21 hours."


def test_exempt_is_never_limited_for_help() -> None:
    gate = _search_gate(_Clock(), paused=True, exempt=True)
    for _ in range(100):
        gate.check("u1", limit="help")


def test_paused_refuses_help() -> None:
    with pytest.raises(HTTPException) as e:
        _search_gate(_Clock(), paused=True).check("u1", limit="help")
    assert (e.value.status_code, e.value.detail) == (503, ai_gate.PAUSED_DETAIL)


# --- the one allowance rule: allowance_left, a computed field ---


def test_the_import_refusal_rests_on_allowance_left_alone() -> None:
    """The database's answer decides, whatever the cap beside it says."""
    AiGate(lambda: _sb(row={**ROW, "recipe_cap": 0, "allowance_left": 1})).check("u1", imports=True)
    AiGate(lambda: _sb(row={**ROW, "recipe_cap": 0, "allowance_left": None})).check("u1", imports=True)
    with pytest.raises(HTTPException) as e:
        AiGate(lambda: _sb(row={**ROW, "allowance_left": 0})).check("u1", imports=True)
    assert e.value.status_code == 429


def test_the_allowance_read_asks_for_the_computed_field() -> None:
    q = MagicMock()
    sb = MagicMock()
    sb.table.return_value = q
    q.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [ROW]
    row = AiGate(lambda: sb).allowance("u1")
    assert row is not None and (row.recipe_cap, row.exempt, row.left) == (2000, False, 1990)
    q.select.assert_called_once_with("recipe_cap,exempt,allowance_left")


def test_a_row_without_the_computed_field_fails_closed() -> None:
    with pytest.raises(HTTPException) as e:
        AiGate(lambda: _sb(row={"recipe_cap": 2000, "exempt": False})).check("u1", imports=True)
    assert e.value.status_code == 503


def test_translate_has_its_own_windows_and_sentence() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="translate")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="translate")
    assert (e.value.status_code, e.value.detail) == (429, "You can translate again in 60 minutes.")
    gate.check("u1", limit="search")


def test_full_recipe_has_its_own_windows_and_sentence() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="full_recipe")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="full_recipe")
    assert (e.value.status_code, e.value.detail) == (429, "You can write a full recipe again in 60 minutes.")
    gate.check("u1", limit="translate")


def test_the_cap_refuses_in_the_callers_words_when_it_gives_them() -> None:
    gate = AiGate(lambda: _sb(row={**ROW, "allowance_left": 0}))
    with pytest.raises(HTTPException) as e:
        gate.check("u1", imports=True, limit="full_recipe", cap_detail="You have no beta recipes left.")
    assert (e.value.status_code, e.value.detail) == (429, "You have no beta recipes left.")
    assert not gate.limits._hour["full_recipe"]["u1"]  # refused at the cap, before the window


def test_region_has_its_own_windows_and_sentence() -> None:
    gate = _search_gate(_Clock())
    for _ in range(10):
        gate.check("u1", limit="region")
    with pytest.raises(HTTPException) as e:
        gate.check("u1", limit="region")
    assert (e.value.status_code, e.value.detail) == (
        429, "You can adjust a recipe for your country again in 60 minutes.")
    assert ai_gate.LIMIT_DETAIL["region"] == ai_gate.REGION_RATE_DETAIL
    gate.check("u1", limit="translate")
