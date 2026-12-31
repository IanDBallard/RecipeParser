"""REGEN_WORKER_ENABLED gates the background workers (spec 5.1)."""
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

os.environ.setdefault("DISABLE_AUTH", "1")
os.environ.setdefault("TEST_USER_ID", "00000000-0000-4000-8000-000000000001")

from fastapi.testclient import TestClient  # noqa: E402

import recipeparser.adapters.api as api  # noqa: E402


@pytest.fixture(autouse=True)
def _no_import_queue():
    """The MagicMock service client answers "one import is pending": without this each test runs that made-up
    import, which gets as far as the machine's own Supabase settings let it."""
    with patch.object(api._ingest, "serve", new=AsyncMock()):
        yield


def test_worker_enabled_parsing():
    assert api._worker_enabled({"REGEN_WORKER_ENABLED": "1"})
    assert api._worker_enabled({"REGEN_WORKER_ENABLED": "true"})
    assert not api._worker_enabled({"REGEN_WORKER_ENABLED": "0"})
    assert not api._worker_enabled({})


def test_lifespan_does_not_start_workers_by_default(monkeypatch):
    monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()) as run:
        with TestClient(api.app):
            pass
    run.assert_not_called()


def test_lifespan_starts_and_stops_workers(monkeypatch):
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.setenv("DELIVERY_WORKER_ENABLED", "1")
    run = AsyncMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()):
        with TestClient(api.app):
            pass
    run.assert_awaited_once()
    workers, stop = run.await_args.args[0], run.await_args.args[1]
    assert [type(w).__name__ for w in workers] == [
        "RegenWorker", "RecatWorker", "ShareWorker", "MaintenanceWorker", "EmbedWorker", "FactsWorker",
        "DeliveryWorker",
    ]
    assert stop.is_set()


def test_the_delivery_worker_asks_the_process_s_own_gate(monkeypatch):
    """Its defaults allow everything, so a gate left out would translate for a cook with no slot or a paused AI."""
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.setenv("DELIVERY_WORKER_ENABLED", "1")
    run, service = AsyncMock(), MagicMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=service), \
         patch.object(api, "_get_client", return_value=MagicMock()):
        with TestClient(api.app):
            pass
        (worker,) = [w for w in run.await_args.args[0] if type(w).__name__ == "DeliveryWorker"]
        assert worker._ai_allowed == api._ai_gate.ai_allowed
        assert worker._allowance == api._ai_gate.allowance
        assert worker._usage_client() is service


def test_delivery_worker_enabled_parsing():
    for on in ("1", "true", "yes", " TRUE "):
        assert api._delivery_enabled({"DELIVERY_WORKER_ENABLED": on})
    for off in ("0", "", "false", "no"):
        assert not api._delivery_enabled({"DELIVERY_WORKER_ENABLED": off})
    assert not api._delivery_enabled({})
    assert not api._delivery_enabled({"REGEN_WORKER_ENABLED": "1"})


def _started_workers(monkeypatch, caplog, delivery):
    """The workers the lifespan hands run_workers with REGEN_WORKER_ENABLED set and the delivery flag as given."""
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    if delivery is None:
        monkeypatch.delenv("DELIVERY_WORKER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("DELIVERY_WORKER_ENABLED", delivery)
    run = AsyncMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         caplog.at_level(logging.INFO, logger=api.logger.name):
        with TestClient(api.app):
            pass
    return [type(w).__name__ for w in run.await_args.args[0]]


def _delivery_lines(caplog):
    return [r for r in caplog.records if "DELIVERY_WORKER_ENABLED" in r.getMessage()]


def test_the_delivery_worker_runs_when_its_flag_is_on(monkeypatch, caplog):
    assert "DeliveryWorker" in _started_workers(monkeypatch, caplog, "1")
    (line,) = _delivery_lines(caplog)
    assert "is set" in line.getMessage()


@pytest.mark.parametrize("delivery", ["0", "", None], ids=["off", "empty", "unset"])
def test_the_delivery_worker_waits_for_its_flag(monkeypatch, caplog, delivery):
    workers = _started_workers(monkeypatch, caplog, delivery)
    assert "DeliveryWorker" not in workers and "RegenWorker" in workers
    (line,) = _delivery_lines(caplog)
    assert "is not set" in line.getMessage() and line.levelno == logging.WARNING


def test_the_delivery_flag_alone_starts_no_worker(monkeypatch, caplog):
    monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    monkeypatch.setenv("DELIVERY_WORKER_ENABLED", "1")
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()) as run, \
         caplog.at_level(logging.INFO, logger=api.logger.name):
        with TestClient(api.app):
            pass
    run.assert_not_called()
    (line,) = _delivery_lines(caplog)
    assert "REGEN_WORKER_ENABLED" in line.getMessage() and line.levelno == logging.WARNING


def test_the_session_does_not_inherit_a_developer_delivery_flag():
    assert not api._delivery_enabled(os.environ)


def test_lifespan_shutdown_is_bounded_when_a_worker_ignores_stop(monkeypatch):
    """Fix Roadmap F-007. run_workers checks ``stop`` only between polls, and one poll can be
    a whole REFINE. The shutdown awaited the task bare, so a container stop waited it out -- past
    Docker's 10 s grace, where it is killed rather than stopped. The wait is now bounded, and a
    task still running at the bound is cancelled."""
    import asyncio
    import time

    state = {"cancelled": False, "finished": False}

    async def busy_poll(workers, stop, **_):
        # Stands in for a poll in flight: it does not look at `stop`.
        try:
            await asyncio.sleep(3)
            state["finished"] = True
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise

    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.setattr(api, "BACKGROUND_STOP_SECONDS", 0.2)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=busy_poll), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()):
        with TestClient(api.app):
            started = time.monotonic()
        elapsed = time.monotonic() - started
    assert state["cancelled"] and not state["finished"]
    assert elapsed < 2, f"shutdown took {elapsed:.1f} s"


def test_lifespan_refuses_to_start_when_flag_set_without_supabase(monkeypatch):
    """The flag on with no service-role client is the silent failure the roadmap names: a server
    that answers every request correctly and drains nothing. It must not start."""
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()) as run, \
         patch.object(api, "_get_supabase_service_client", return_value=None):
        with pytest.raises(RuntimeError, match="REGEN_WORKER_ENABLED is set"):
            with TestClient(api.app):
                pass
    run.assert_not_called()


def test_lifespan_warns_when_flag_unset(monkeypatch, caplog):
    """Unset is legal — a dev server — but never quiet: an edited recipe stays stale until a worker runs."""
    monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()):
        with caplog.at_level(logging.WARNING):
            with TestClient(api.app) as client:
                assert client.get("/health").json()["regen_workers"] == "disabled"
    assert "REGEN_WORKER_ENABLED is not set" in caplog.text


# ---------------------------------------------------------------------------
# /health publishes the worker state
#
# The gate "REGEN_WORKER_ENABLED=1 on the live API" was answerable only by
# reading the startup log of a process that may have rotated it away. The same
# argument health() already makes for auth_mode applies here: publish the state
# rather than infer it.
# ---------------------------------------------------------------------------

def test_health_reports_workers_disabled_when_flag_unset(monkeypatch):
    monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()):
        with TestClient(api.app) as client:
            assert client.get("/health").json()["regen_workers"] == "disabled"


def test_health_reports_workers_started(monkeypatch):
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()):
        with TestClient(api.app) as client:
            assert client.get("/health").json()["regen_workers"] == "started"


def test_health_reports_each_workers_last_poll(monkeypatch):
    """Fix Roadmap F-009: a per-worker liveness signal, under a NEW key. Cayenne's deploy
    (deploy/lib/health.sh) matches "auth_mode":"verifying" and "regen_workers":"started", so
    both keep their meaning."""
    async def one_round(workers, stop, *, polls):
        polls["RegenWorker"] = "2026-09-28T10:00:00+00:00"
        await stop.wait()

    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    # The mode this test asserts, set here (Fix Roadmap F-153). api reads DISABLE_AUTH once, when
    # it is first imported, and this file's setdefault above is too late when another file imports
    # it first (test_recategorize_endpoint.py, test_shares_endpoints.py): the module then booted
    # verifying, and this assertion depended on the order the files ran in.
    monkeypatch.setattr("recipeparser.adapters.auth.DISABLE_AUTH", True)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=one_round), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()):
        with TestClient(api.app) as client:
            body = client.get("/health").json()
    assert body["worker_polls"] == {"RegenWorker": "2026-09-28T10:00:00+00:00"}
    assert body["regen_workers"] == "started" and body["auth_mode"] == "bypassed"


def test_health_reports_no_polls_when_workers_are_disabled(monkeypatch):
    monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()):
        with TestClient(api.app) as client:
            assert client.get("/health").json()["worker_polls"] == {}


# ---------------------------------------------------------------------------
# The suite owns its environment
#
# A developer's .env carries REGEN_WORKER_ENABLED=1 so their container runs the
# workers. load_dotenv() puts it in os.environ for the test session too, where
# _get_supabase_service_client() always returns None (live_writes_blocked), so
# the lifespan hit its "flag set, no client" refusal and 7 tests/test_api.py
# tests failed on that machine while CI, which has no .env, stayed green.
# ---------------------------------------------------------------------------

def test_the_session_does_not_inherit_a_developer_worker_flag():
    assert not api._worker_enabled(os.environ)


def test_the_app_starts_when_no_test_touches_the_worker_flag():
    """Every test that builds a TestClient without monkeypatching the flag depends on this."""
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()):
        with TestClient(api.app) as client:
            assert client.get("/health").json()["regen_workers"] == "disabled"

# ---------------------------------------------------------------------------
# REGION_STEP: the region step's shadow worker
# ---------------------------------------------------------------------------

def test_region_step_parsing():
    assert api._region_step({}) == "off"
    assert api._region_step({"REGION_STEP": ""}) == "off"
    assert api._region_step({"REGION_STEP": " Shadow "}) == "shadow"
    assert api._region_step({"REGION_STEP": "off"}) == "off"
    assert api._region_step({"REGION_STEP": "on"}) == "on"
    assert api._region_step({"REGION_STEP": " ON "}) == "on"
    with pytest.raises(RuntimeError, match="'off', 'shadow' or 'on'"):
        api._region_step({"REGION_STEP": "write"})


@pytest.mark.parametrize("workers", ["1", None], ids=["workers-on", "workers-off"])
def test_lifespan_refuses_unknown_region_step(monkeypatch, workers):
    """A misspelling never passes silently, whether or not the workers run."""
    if workers:
        monkeypatch.setenv("REGEN_WORKER_ENABLED", workers)
    else:
        monkeypatch.delenv("REGEN_WORKER_ENABLED", raising=False)
    monkeypatch.setenv("REGION_STEP", "sahdow")
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()) as run, \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         patch.object(api, "_get_decisions_client", return_value=MagicMock()):
        with pytest.raises(RuntimeError, match="'sahdow'"):
            with TestClient(api.app):
                pass
    run.assert_not_called()


@pytest.mark.parametrize("mode", ["shadow", "on"])
def test_lifespan_appends_region_worker(monkeypatch, mode):
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.setenv("REGION_STEP", mode)
    run, service, decisions = AsyncMock(), MagicMock(), MagicMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=service), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         patch.object(api, "_get_decisions_client", return_value=decisions):
        with TestClient(api.app):
            pass
        (worker,) = [w for w in run.await_args.args[0] if type(w).__name__ == "RegionWorker"]
        assert worker._client is decisions
        assert worker._paused == api._ai_gate.paused
        assert worker._usage_client() is service
        assert worker._mode == mode


def test_lifespan_no_region_worker_by_default(monkeypatch):
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.delenv("REGION_STEP", raising=False)
    run = AsyncMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         patch.object(api, "_get_decisions_client") as decisions:
        with TestClient(api.app):
            pass
    assert "RegionWorker" not in [type(w).__name__ for w in run.await_args.args[0]]
    decisions.assert_not_called()


@pytest.mark.parametrize(
    "step, workers, level, says",
    [
        (None, "1", logging.WARNING, "REGION_STEP is off"),
        ("shadow", None, logging.WARNING, "without REGEN_WORKER_ENABLED"),
        ("shadow", "1", logging.INFO, "REGION_STEP is shadow"),
        ("on", None, logging.WARNING, "without REGEN_WORKER_ENABLED"),
        ("on", "1", logging.INFO,
         "REGION_STEP is on: the region step holds a question or a review for the cook, and writes only notes or "
         "what the cook kept."),
    ],
    ids=["off", "shadow-no-workers", "shadow", "on-no-workers", "on"],
)
def test_region_state_logged(monkeypatch, caplog, step, workers, level, says):
    for name, value in (("REGION_STEP", step), ("REGEN_WORKER_ENABLED", workers)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    with patch("recipeparser.adapters.regen_worker.run_workers", new=AsyncMock()), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         patch.object(api, "_get_decisions_client", return_value=MagicMock()), \
         caplog.at_level(logging.INFO, logger=api.logger.name):
        with TestClient(api.app):
            pass
    (line,) = [r for r in caplog.records if "REGION_STEP" in r.getMessage()]
    assert says in line.getMessage() and line.levelno == level


def test_the_session_does_not_inherit_a_developer_region_step():
    assert api._region_step(os.environ) == "off"


# ---------------------------------------------------------------------------
# VARIATION_FINDER_ENABLED: the finder after an import
# ---------------------------------------------------------------------------


def test_variation_finder_enabled_parsing():
    for on in ("1", "true", "yes", " TRUE "):
        assert api._variation_finder_enabled({"VARIATION_FINDER_ENABLED": on})
    for off in ("0", "", "false", "no"):
        assert not api._variation_finder_enabled({"VARIATION_FINDER_ENABLED": off})
    assert not api._variation_finder_enabled({"REGEN_WORKER_ENABLED": "1"})


@pytest.mark.parametrize(
    "value,level,says",
    [
        (None, logging.WARNING, "is not set"),
        ("0", logging.WARNING, "is not set"),
        ("1", logging.INFO, "is set"),
    ],
    ids=["unset", "off", "on"],
)
def test_the_variation_finder_s_state_is_logged_once_at_start_up(monkeypatch, caplog, value, level, says):
    if value is None:
        monkeypatch.delenv("VARIATION_FINDER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("VARIATION_FINDER_ENABLED", value)
    with caplog.at_level(logging.INFO, logger=api.logger.name):
        with TestClient(api.app):
            pass
    (line,) = [r for r in caplog.records if "VARIATION_FINDER_ENABLED" in r.getMessage()]
    assert says in line.getMessage() and line.levelno == level


def test_the_session_does_not_inherit_a_developer_variation_flag():
    assert not api._variation_finder_enabled(os.environ)


# ---------------------------------------------------------------------------
# PLACE_REFERENCES_ENABLED: links to recipes a line names by their place
# ---------------------------------------------------------------------------


def test_place_references_enabled_parsing():
    for on in ("1", "true", "yes", " TRUE "):
        assert api._place_references_enabled({"PLACE_REFERENCES_ENABLED": on})
    for off in ("0", "", "false", "no"):
        assert not api._place_references_enabled({"PLACE_REFERENCES_ENABLED": off})
    assert not api._place_references_enabled({"VARIATION_FINDER_ENABLED": "1"})


@pytest.mark.parametrize(
    "value,level,says",
    [
        (None, logging.WARNING, "is not set"),
        ("0", logging.WARNING, "is not set"),
        ("1", logging.INFO, "is set"),
    ],
    ids=["unset", "off", "on"],
)
def test_the_place_references_state_is_logged_once_at_start_up(monkeypatch, caplog, value, level, says):
    if value is None:
        monkeypatch.delenv("PLACE_REFERENCES_ENABLED", raising=False)
    else:
        monkeypatch.setenv("PLACE_REFERENCES_ENABLED", value)
    with caplog.at_level(logging.INFO, logger=api.logger.name):
        with TestClient(api.app):
            pass
    (line,) = [r for r in caplog.records if "PLACE_REFERENCES_ENABLED" in r.getMessage()]
    assert says in line.getMessage() and line.levelno == level


def test_the_session_does_not_inherit_a_developer_place_references_flag():
    assert not api._place_references_enabled(os.environ)


@pytest.mark.parametrize("variations", ["", "1"], ids=["no variations", "variations"])
@pytest.mark.parametrize("places", ["", "1"], ids=["no places", "places"])
def test_an_import_is_followed_by_the_passes_whose_switch_is_on(monkeypatch, variations, places):
    from recipeparser.adapters.place_finder import PLACE_REFERENCES
    from recipeparser.adapters.variation_finder import VARIATIONS

    monkeypatch.setenv("VARIATION_FINDER_ENABLED", variations)
    monkeypatch.setenv("PLACE_REFERENCES_ENABLED", places)
    finder = api._ingest._variation_finder()
    expected = ((VARIATIONS,) if variations else ()) + ((PLACE_REFERENCES,) if places else ())
    if not expected:
        assert finder is None
    else:
        assert finder._passes == expected  # the variations first: a run cut short loses the places
        assert finder._seconds == 60.0


def _delivery_worker_and_finders(monkeypatch, delivery, places):
    """The DeliveryWorker the lifespan makes (None without one), and the mock that saw each finder made."""
    monkeypatch.setenv("REGEN_WORKER_ENABLED", "1")
    monkeypatch.setenv("VARIATION_FINDER_ENABLED", "1")  # its pass is never asked after a delivery
    monkeypatch.setenv("DELIVERY_WORKER_ENABLED", delivery)
    monkeypatch.setenv("PLACE_REFERENCES_ENABLED", places)
    run = AsyncMock()
    with patch("recipeparser.adapters.regen_worker.run_workers", new=run), \
         patch.object(api, "_get_supabase_service_client", return_value=MagicMock()), \
         patch.object(api, "_get_client", return_value=MagicMock()), \
         patch.object(api, "SuggestionFinder", wraps=api.SuggestionFinder) as made:
        with TestClient(api.app):
            pass
    found = [w for w in run.await_args.args[0] if type(w).__name__ == "DeliveryWorker"]
    return (found[0] if found else None), made


@pytest.mark.parametrize("delivery, places", [("1", ""), ("", "1"), ("", "")])
def test_no_finder_is_made_for_deliveries_unless_both_switches_are_on(monkeypatch, delivery, places):
    worker, made = _delivery_worker_and_finders(monkeypatch, delivery, places)
    made.assert_not_called()
    assert (worker is not None) == bool(delivery)
    if worker is not None:
        assert worker._landed is None


def test_a_delivery_is_followed_by_the_place_references_alone(monkeypatch):
    from recipeparser.adapters.place_finder import PLACE_REFERENCES
    from recipeparser.adapters.suggestion_finder import SuggestionFinder
    from recipeparser.config import VARIATIONS_DB_TIMEOUT_SECS

    worker, made = _delivery_worker_and_finders(monkeypatch, "1", "1")
    made.assert_called_once()
    assert tuple(made.call_args.kwargs["passes"]) == (PLACE_REFERENCES,)
    assert worker._landed_seconds == 30.0
    with patch.object(SuggestionFinder, "run", autospec=True) as run:
        worker._landed("u1", ["r1", "r2"], 12.5)
    (_finder, *asked), options = run.call_args
    assert (asked, options) == (["u1", None, ["r1", "r2"]], {"seconds": 12.5})
    # The finder's own database client, tried once and briefly, and not the worker's.
    with patch.object(api, "_get_supabase_service_client") as client:
        made.call_args.kwargs["service_client"]()
    client.assert_called_once_with(once_within=VARIATIONS_DB_TIMEOUT_SECS)


def test_the_import_jobs_get_a_finder_only_when_the_flag_is_on(monkeypatch):
    from recipeparser.adapters.suggestion_finder import SuggestionFinder
    from recipeparser.adapters.variation_finder import VARIATIONS
    from recipeparser.config import VARIATIONS_DB_TIMEOUT_SECS

    assert api._ingest._variation_finder() is None
    monkeypatch.setenv("VARIATION_FINDER_ENABLED", "1")
    finder = api._ingest._variation_finder()
    assert isinstance(finder, SuggestionFinder)
    assert finder._passes == (VARIATIONS,)
    # A hanging database may hold the next import only briefly: a short timeout, and no second try.
    made = []
    monkeypatch.setattr("supabase.create_client", lambda _url, _key, options=None: made.append(options))
    monkeypatch.setattr(api, "_live_writes_blocked", lambda: False)
    monkeypatch.setenv("SUPABASE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test")
    finder._service_client()
    assert made[0].postgrest_client_timeout == VARIATIONS_DB_TIMEOUT_SECS
    assert made[0].postgrest_client_retry is False
    # The process's own gate: a finder that asked nobody would spend on an account whose AI is paused.
    assert finder._ai_allowed == api._ai_gate.ai_allowed
