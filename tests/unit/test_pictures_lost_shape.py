"""The job row's ``pictures_lost`` shape (Cayenne F-1081, spec section 4).

``pictures_shape_ok`` mirrors the check constraint ``ingestion_jobs_pictures_lost_shape`` in Cayenne's
``supabase/migrations/20261220120000_ingestion_job_pictures_lost.sql``. If the constraint changes,
this predicate changes with it: a payload the database refuses would fail the job's final update.
"""
from __future__ import annotations

from typing import Any, get_args

import pytest

from recipeparser.adapters.job_sink import SKIPPED_LIST_CAP, JobSink
from recipeparser.core.picture_loss import LostPicture, PictureLossCode


def pictures_shape_ok(value: Any) -> bool:
    """True when the database's check would accept ``value`` (None is accepted: the column is null)."""
    if value is None:
        return True
    if not isinstance(value, dict):
        return False
    if not isinstance(value.get("items"), list):
        return False
    count = value.get("count")
    # jsonb_typeof(true) is 'boolean', not 'number'; Python's bool is an int subclass.
    if isinstance(count, bool) or not isinstance(count, (int, float)):
        return False
    if count < 1 or count != int(count):
        return False
    for item in value["items"]:
        if not isinstance(item, dict):
            return False
        if not isinstance(item.get("code"), str):
            return False
        # The key must be present (jsonb_path_exists's !exists(@.label)); its value a string or null.
        if "label" not in item or not (item["label"] is None or isinstance(item["label"], str)):
            return False
    return True


def _sink() -> JobSink:
    return JobSink(job_id="j", user_id="u", category_ids={}, write=lambda *a, **k: None, now=lambda: "ts")


def test_the_predicate_refuses_what_the_database_refuses():
    assert not pictures_shape_ok({"count": 1})
    assert not pictures_shape_ok({"count": 0, "items": []})
    assert not pictures_shape_ok({"count": 1.5, "items": []})
    assert not pictures_shape_ok({"count": True, "items": []})
    assert not pictures_shape_ok({"count": 1, "items": [{"label": "A"}]})
    assert not pictures_shape_ok({"count": 1, "items": [{"code": "refused"}]})  # no label key
    assert not pictures_shape_ok({"count": 1, "items": [{"code": "refused", "label": 3}]})
    assert not pictures_shape_ok({"count": 1, "items": ["x"]})
    assert not pictures_shape_ok([])
    assert pictures_shape_ok({"count": 1, "items": [{"code": "refused", "label": None}]})
    assert pictures_shape_ok({"count": 2.0, "items": []})  # a whole number, as numeric


@pytest.mark.parametrize("success,cancelled", [(True, False), (True, True), (False, False)])
@pytest.mark.parametrize("losses", [1, 2, SKIPPED_LIST_CAP, SKIPPED_LIST_CAP + 1])
def test_every_payload_the_sink_builds_is_accepted(losses, success, cancelled):
    sink = _sink()
    for n in range(losses):
        sink.on_picture_lost(LostPicture(f"R{n}", "refused", "no"))
    payload = sink.finalize_payload(success, error_message=None if success else "boom", cancelled=cancelled)
    assert pictures_shape_ok(payload["pictures_lost"])


def test_no_loss_leaves_the_key_out():
    assert "pictures_lost" not in _sink().finalize_payload(True)


def test_a_null_label_is_kept_as_a_key():
    sink = _sink()
    sink.on_picture_lost(LostPicture(None, "not_stored", "bucket unreachable"))
    payload = sink.finalize_payload(True)["pictures_lost"]
    assert payload["items"] == [{"label": None, "code": "not_stored"}]
    assert pictures_shape_ok(payload)


@pytest.mark.parametrize("code", get_args(PictureLossCode))
def test_each_code_is_accepted(code):
    assert len(get_args(PictureLossCode)) == 9
    sink = _sink()
    sink.on_picture_lost(LostPicture("Soup", code, "why"))
    assert pictures_shape_ok(sink.finalize_payload(True)["pictures_lost"])
