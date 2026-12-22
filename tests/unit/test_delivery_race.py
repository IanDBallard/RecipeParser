"""A cook's edit between the worker's claim and its delivery (foreign-language recipes D3, D4).

Over the strict stand-in of delivery_fakes.py, whose ``edit`` makes the master wait for regeneration as the
database does; test_delivery_sql.py runs the same race over the real functions.
"""
from __future__ import annotations

import copy
from typing import Any, Dict
from unittest.mock import create_autospec

from recipeparser.adapters.delivery_worker import DeliveryWorker
from recipeparser.core.translation import translate_recipe
from tests.unit.delivery_fakes import FakeDeliveryDb

ITALIAN = {"title": "Risotto allo zafferano", "ingredient_lines": ["320 g di riso"], "direction_steps": ["Tostare."]}
ENGLISH = {"title": "Saffron risotto", "ingredient_lines": ["320 g rice"], "direction_steps": ["Toast."]}


def _english(text: Dict[str, Any], *_: Any, **__: Any) -> Dict[str, Any]:
    return {**text, **copy.deepcopy(ENGLISH)}


def test_edit_between_claim_and_deliver() -> None:
    db = FakeDeliveryDb()
    db.slots["u1"] = 3
    db.add("r1", ITALIAN)
    translate = create_autospec(translate_recipe, side_effect=_english)
    # After the claim and the translation, before the worker's deliver_recipe: the cook retitles the master.
    db.before["deliver_recipe"] = lambda: db.edit("r1", title="Il mio risotto")
    worker = DeliveryWorker(db, object(), translate=translate, clock=lambda: 0.0, allowance=db.allowance,
                            usage_client=lambda: db)

    assert worker.run_once() == 1

    assert [name for name, _ in db.calls] == ["claim_deliveries", "deliver_recipe"]
    translate.assert_called_once()
    original = db.originals["r1"]
    assert (original["delivery"], original["delivery_error"], original["claimed_at"]) == (
        "done", "master_changed", None)
    assert db.recipes["r1"]["title"] == "Il mio risotto"  # the edit stands; the translation is dropped
    assert db.recipes["r1"]["language"] == "it"
    assert db.slots["u1"] == 3  # no slot spent
