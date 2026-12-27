"""A run's log lines carry the date and the UTC offset (#312).

A long cookbook on a free-tier key converts over several days, and ``07:07:49`` alone does
not say on which. The offset is a number, not a zone name: Windows spells the name out
("Eastern Standard Time").
"""
from __future__ import annotations

import datetime
import logging
import queue
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from recipeparser.core import quota_wait
from recipeparser.core.quota_wait import QuotaWait

STAMPED = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}) \[INFO\] hello$")


def _assert_stamped_now(line: str) -> None:
    found = STAMPED.fullmatch(line)
    assert found, line
    written = datetime.datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S %z")
    age = datetime.datetime.now(datetime.timezone.utc) - written
    assert abs(age) < datetime.timedelta(minutes=5)


def test_the_command_lines_log_shows_the_date_and_offset():
    done = subprocess.run(
        [sys.executable, "-c", "import logging, recipeparser.__main__; logging.getLogger('x').info('hello')"],
        capture_output=True, text=True, timeout=120, check=True,
    )
    _assert_stamped_now(done.stderr.strip().splitlines()[-1])


def test_the_apps_log_panel_shows_the_date_and_offset(tmp_path):
    from recipeparser.adapters import gui

    book = tmp_path / "book.epub"
    book.write_bytes(b"")
    app = MagicMock()
    app._epub_var.get.return_value = str(book)
    app._output_var.get.return_value = str(tmp_path)
    app._free_tier_var.get.return_value = True
    app._concurrency_var.get.return_value = "1"
    app._log_queue = queue.Queue()
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        with patch.object(gui.threading, "Thread"):  # the run itself never starts
            gui.ParseFrame._start_parse(app)
        logging.getLogger("x").info("hello")
    finally:
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
        root.setLevel(level)
    _assert_stamped_now(app._log_queue.get_nowait())


@pytest.fixture
def ten_at_night(monkeypatch):
    zone = datetime.timezone(datetime.timedelta(hours=-8))

    class _Now(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 25, 22, 0, tzinfo=zone)

        def astimezone(self, tz=None):
            return self if tz is None else super().astimezone(tz)

    monkeypatch.setattr(quota_wait, "datetime", SimpleNamespace(datetime=_Now, timedelta=datetime.timedelta))


def test_a_wait_past_midnight_names_the_day_it_ends(ten_at_night, caplog):
    with caplog.at_level(logging.WARNING, logger=quota_wait.log.name):
        QuotaWait(clock=lambda: 0.0, sleep=lambda _secs: None, margin=0.0).wait(5 * 3600)
    assert "Waiting until 2026-12-26 03:00 -0800 (" in caplog.text
