"""RecipePictures on its own: the picture duties RecipePipeline calls once per chunk or recipe.

The behaviour through run() is covered in test_pipeline.py and test_pipeline_food_check.py;
these pin the collaborator's own surface.
"""
from __future__ import annotations

import contextvars
import io
import threading
from typing import List

import pytest
from PIL import Image

from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import FoodVerdict
from recipeparser.core.picture_loss import LostPicture
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.core.recipe_pictures import RecipePictures, chunk_name, chunk_photo
from recipeparser.exceptions import ImageStoreError
from tests.unit.test_pipeline import _OLD_BUCKET_URL, _BrokenImageStore, _FakeImageStore, _restore_chunk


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


def test_a_storage_failure_is_noted_once_in_the_attempt_that_made_it():
    chunk = Chunk(text="", input_type=InputType.PAPRIKA_LEGACY, label="R", image_bytes=b"jpeg")
    pictures = _pictures(image_store=_BrokenImageStore())
    with pictures.collecting() as lost:
        pictures.prepare_chunk(chunk)
    assert len(lost) == 1 and lost[0].label == "R" and lost[0].code == "not_stored"
    assert "storage is down" in lost[0].reason


# ── the lost-picture record belongs to its attempt (Cayenne F-1081) ─────────


def test_collecting_gathers_the_notes_made_inside_it_and_none_after():
    pictures = _pictures()
    with pictures.collecting() as lost:
        pictures._note_lost("A", "refused", "could not be downloaded: 403")
    assert lost == [LostPicture("A", "refused", "could not be downloaded: 403")]
    with pytest.raises(RuntimeError, match="a lost picture was noted outside an attempt"):
        pictures._note_lost("B", "other", "late")
    assert len(lost) == 1


def test_nested_blocks_keep_separate_lists():
    pictures = _pictures()
    with pictures.collecting() as outer:
        pictures._note_lost("outer", "other", "o")
        with pictures.collecting() as inner:
            pictures._note_lost("inner", "other", "i")
        pictures._note_lost("outer again", "other", "o2")
    assert [n.label for n in outer] == ["outer", "outer again"]
    assert [n.label for n in inner] == ["inner"]


def test_a_note_outside_any_attempt_is_an_error_not_a_lost_record():
    with pytest.raises(RuntimeError, match="a lost picture was noted outside an attempt"):
        _pictures()._note_lost("A", "other", "nowhere to go")


def test_store_notes_not_stored_when_the_image_store_refuses():
    class _Refusing:
        def put(self, data, recipe_id, content_type="image/jpeg"):
            raise ImageStoreError("bucket unreachable")

    pictures = _pictures(image_store=_Refusing())
    with pictures.collecting() as lost:
        assert pictures._store(b"d", "image/jpeg", "x") is None
    assert len(lost) == 1
    assert (lost[0].label, lost[0].code) == ("x", "not_stored") and "bucket unreachable" in lost[0].reason


def test_a_restore_copy_that_fails_notes_not_copied_with_the_chunks_name():
    class _Source:
        def owns(self, url):
            return True

        def download(self, url):
            raise ImageStoreError("bucket gone")

    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    pictures = _pictures(image_store=_FakeImageStore(), picture_source=_Source())
    with pictures.collecting() as lost:
        pictures.prepare_chunk(chunk)
    assert len(lost) == 1
    assert (lost[0].label, lost[0].code) == ("grandma's best scones", "not_copied")
    assert "bucket gone" in lost[0].reason
    assert chunk.pre_parsed.image_url is None


def test_a_restore_prepared_again_notes_its_settled_loss_again_in_the_new_attempt():
    # The first attempt dropped the old address; a second attempt (the pipeline's second pass)
    # cannot copy again, but its recipe is still written without the picture (F-1081).
    class _Source:
        def owns(self, url):
            return True

        def download(self, url):
            raise ImageStoreError("bucket gone")

    chunk = _restore_chunk(image_url=_OLD_BUCKET_URL)
    pictures = _pictures(image_store=_FakeImageStore(), picture_source=_Source())
    with pictures.collecting() as first:
        pictures.prepare_chunk(chunk)
    with pictures.collecting() as second:
        pictures.prepare_chunk(chunk)
    assert [n.code for n in first] == ["not_copied"]
    assert second == first and second is not first


def test_two_attempts_on_two_threads_keep_their_own_lists():
    # The pipeline runs each worker under contextvars.copy_context().run; two attempts running
    # at once must never see each other's notes.
    pictures = _pictures()
    both_inside = threading.Barrier(2)
    got: dict = {}

    def attempt(name: str) -> None:
        with pictures.collecting() as lost:
            both_inside.wait(timeout=5)
            pictures._note_lost(name, "other", name)
            both_inside.wait(timeout=5)
        got[name] = lost

    threads = [
        threading.Thread(target=contextvars.copy_context().run, args=(attempt, name)) for name in ("A", "B")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert [n.label for n in got["A"]] == ["A"]
    assert [n.label for n in got["B"]] == ["B"]


def test_a_book_recipe_gets_the_photo_the_model_named():
    store = _FakeImageStore()
    chunk = Chunk(text="", input_type=InputType.EPUB, images={"a.jpg": b"A", "b.png": b"B"})
    url, photo = _pictures(image_store=store).book_picture(chunk, "a.jpg", alone=False, label="A")
    assert url == "https://example.test/stored.jpg" and photo.data == b"A" and store.calls == [b"A"]


def test_a_book_recipe_without_a_named_photo_falls_back_to_the_chunks_own():
    chunk = Chunk(text="", input_type=InputType.EPUB, image_bytes=b"own", image_url="https://x.test/own.jpg")
    url, photo = _pictures(image_store=_FakeImageStore()).book_picture(chunk, None, alone=True, label="A")
    assert url == "https://x.test/own.jpg" and photo.data == b"own"


def test_a_book_recipe_whose_photo_cannot_be_stored_keeps_the_chunks_picture_and_reports_no_loss():
    """F-1097: the recipe still has a picture, so the cook must not be told it lost one."""
    chunk = Chunk(
        text="", input_type=InputType.EPUB, images={"a.jpg": b"A"}, image_url="https://x.test/own.jpg"
    )
    pictures = _pictures(image_store=_BrokenImageStore())
    with pictures.collecting() as lost:
        url, _photo = pictures.book_picture(chunk, "a.jpg", alone=False, label="A")
    assert url == "https://x.test/own.jpg"
    assert lost == []


def test_a_book_recipe_whose_photo_cannot_be_stored_and_has_no_chunk_picture_reports_the_loss():
    chunk = Chunk(text="", input_type=InputType.EPUB, images={"a.jpg": b"A"})
    pictures = _pictures(image_store=_BrokenImageStore())
    with pictures.collecting() as lost:
        url, _photo = pictures.book_picture(chunk, "a.jpg", alone=False, label="A")
    assert url is None
    assert [(n.label, n.code) for n in lost] == [("A", "not_stored")]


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
