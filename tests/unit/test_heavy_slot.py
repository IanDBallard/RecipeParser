from recipeparser.adapters.delivery_worker import DeliveryWorker
from recipeparser.adapters.embed_worker import EmbedWorker
from recipeparser.adapters.facts_worker import FactsWorker
from recipeparser.adapters.heavy_slot import heavy_slot
from recipeparser.adapters.recat_worker import RecatWorker
from recipeparser.adapters.regen_worker import RegenWorker


def _held(call):
    heavy_slot.acquire()
    try:
        return call()
    finally:
        heavy_slot.release()


def test_gemini_workers_skip_the_poll_when_the_slot_is_held():
    assert _held(lambda: RegenWorker(object(), object()).run_once()) == 0
    assert _held(lambda: RecatWorker(object(), object()).run_once()) == 0
    assert _held(lambda: FactsWorker(object(), object()).run_once()) is False
    assert _held(lambda: EmbedWorker(object(), object()).run_once()) == 0
    assert _held(lambda: DeliveryWorker(object(), object()).run_once()) == 0
