"""MaintenanceWorker: the timed sweeps of shares and household invites (recipe-sharing design, Part 4)."""
from __future__ import annotations

from typing import List

from recipeparser.adapters.maintenance_worker import MaintenanceWorker
from tests.unit.share_fakes import FakeSupabase

_SWEEPS = (
    "expire_recipe_shares",
    "purge_recipe_shares",
    "expire_household_invites",
    "purge_household_invites",
    "purge_invite_requests",
)


def _fake() -> FakeSupabase:
    fake = FakeSupabase()
    for name in _SWEEPS:
        fake.rpcs[name] = lambda p: 0
    return fake


def _counting(fake: FakeSupabase, name: str) -> List[int]:
    calls: List[int] = []
    fake.rpcs[name] = lambda p: calls.append(1) or 0
    return calls


def test_shares_expire_every_fifteen_minutes_and_purge_daily():
    fake = _fake()
    expired, purged = _counting(fake, "expire_recipe_shares"), _counting(fake, "purge_recipe_shares")
    now = [0.0]
    worker = MaintenanceWorker(fake, clock=lambda: now[0])

    worker.run_once()                                    # at start: both
    assert (len(expired), len(purged)) == (1, 1)
    now[0] = 14 * 60
    worker.run_once()
    assert (len(expired), len(purged)) == (1, 1)
    now[0] = 15 * 60
    worker.run_once()
    assert (len(expired), len(purged)) == (2, 1)
    now[0] = 24 * 60 * 60
    worker.run_once()
    assert (len(expired), len(purged)) == (3, 2)


def test_household_invites_ride_the_share_timers():
    fake = _fake()
    expired, purged = _counting(fake, "expire_household_invites"), _counting(fake, "purge_household_invites")
    now = [0.0]
    worker = MaintenanceWorker(fake, clock=lambda: now[0])
    worker.run_once()
    assert (len(expired), len(purged)) == (1, 1)
    now[0] = 15 * 60
    worker.run_once()
    assert (len(expired), len(purged)) == (2, 1)
    now[0] = 24 * 60 * 60
    worker.run_once()
    assert (len(expired), len(purged)) == (3, 2)


def test_a_failing_sweep_waits_for_its_next_turn():
    fake = _fake()
    attempts: List[int] = []

    def down(p):
        attempts.append(1)
        raise RuntimeError("database unavailable")

    fake.rpcs["expire_recipe_shares"] = down
    now = [0.0]
    worker = MaintenanceWorker(fake, clock=lambda: now[0])
    for t in (0.0, 60.0, 120.0):
        now[0] = t
        worker.run_once()
    assert len(attempts) == 1                            # not once per poll


def test_a_failing_invite_sweep_does_not_stop_the_share_sweep():
    fake = _fake()
    shares = _counting(fake, "expire_recipe_shares")

    def down(p):
        raise RuntimeError("database unavailable")

    fake.rpcs["expire_household_invites"] = down
    MaintenanceWorker(fake).run_once()
    assert len(shares) == 1


def test_a_sweep_does_not_keep_the_loop_busy():
    fake = _fake()
    fake.rpcs["expire_recipe_shares"] = lambda p: 3
    assert MaintenanceWorker(fake).run_once() == 0
    assert MaintenanceWorker.keeps_loop_busy is False


def test_old_invite_requests_are_purged_once_per_daily_run():
    fake = _fake()
    purged = _counting(fake, "purge_invite_requests")
    now = [0.0]
    worker = MaintenanceWorker(fake, clock=lambda: now[0])
    worker.run_once()
    assert len(purged) == 1
    now[0] = 15 * 60
    worker.run_once()
    assert len(purged) == 1
    now[0] = 24 * 60 * 60
    worker.run_once()
    assert len(purged) == 2
