"""RecipePictures on its own: the picture duties RecipePipeline calls once per chunk or recipe.

The behaviour through run() is covered in test_pipeline.py and test_pipeline_food_check.py;
these pin the collaborator's own surface.
"""
from __future__ import annotations

import io
from typing import List

from PIL import Image

from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import FoodVerdict
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_pictures import RecipePictures, chunk_name, chunk_photo
from tests.unit.test_pipeline import _BrokenImageStore, _FakeImageStore, _restore_chunk


def _jpeg() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (300, 200), (180, 90, 30)).save(out, "JPEG")
    return out.getvalue()


def _pictures(**kw) -> RecipePictures:
    GlobalRateLimiter().reset()
    return RecipePictures(limiter=GlobalRateLimiter(rpm=9999), **kw)


def test_a_chunks_bytes_are_stored_and_become_its_url():
    store = _FakeImageStore()
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=b"jpeg")
    _pictures(image_store=store).prepare_chunk(chunk)
    assert store.calls == [b"jpeg"] and chunk.image_url == "https://example.test/stored.jpg"


def test_a_picture_that_is_not_food_is_dropped_before_it_is_stored():
    store = _FakeImageStore()
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=_jpeg())
    pictures = _pictures(image_store=store, food_check=lambda d, m: FoodVerdict(kind="vehicle"))
    pictures.prepare_chunk(chunk)
    assert chunk.image_bytes is None and store.calls == [] and chunk.image_url is None


def test_a_storage_failure_is_counted_once_and_the_count_is_emptied():
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=b"jpeg")
    pictures = _pictures(image_store=_BrokenImageStore())
    pictures.prepare_chunk(chunk)
    lost = pictures.take_lost()
    assert len(lost) == 1 and lost[0][0] == "R" and "storage is down" in lost[0][1]
    assert pictures.take_lost() == []


def test_a_book_recipe_gets_the_photo_the_model_named():
    store = _FakeImageStore()
    chunk = Chunk(text="", input_type=InputType.EPUB, images={"a.jpg": b"A", "b.png": b"B"})
    url, photo = _pictures(image_store=store).book_picture(chunk, "a.jpg", alone=False, label="A")
    assert url == "https://example.test/stored.jpg" and photo.data == b"A" and store.calls == [b"A"]


def test_a_book_recipe_without_a_named_photo_falls_back_to_the_chunks_own():
    chunk = Chunk(text="", input_type=InputType.EPUB, image_bytes=b"own", image_url="https://x.test/own.jpg")
    url, photo = _pictures(image_store=_FakeImageStore()).book_picture(chunk, None, alone=True, label="A")
    assert url == "https://x.test/own.jpg" and photo.data == b"own"


def test_each_food_check_takes_a_limiter_slot():
    GlobalRateLimiter().reset()
    limiter = GlobalRateLimiter(rpm=9999)
    asked: List[int] = []
    pictures = RecipePictures(
        limiter=limiter, food_check=lambda d, m: asked.append(1) or FoodVerdict(kind="dish")
    )
    pictures.prepare_chunk(Chunk(text="", input_type=InputType.PAPRIKA_LEGACY, image_bytes=_jpeg()))
    assert asked == [1] and limiter.current_window_count == 1


def test_names_and_photos_of_a_chunk():
    assert chunk_name(_restore_chunk()) == "grandma's best scones"
    assert chunk_photo(Chunk(text="", input_type=InputType.PAPRIKA_LEGACY)) is None
