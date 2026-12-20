"""The food check on a picture before it is stored (Cayenne Fix Roadmap F-209).

The model call is a stub returning a typed verdict: these tests hold the policy (what is kept, what
is refused, what happens when the check cannot run), the downscale before the call, and the
first-of-three order a page's candidates are tried in. No real photograph is committed: the images
are synthesised.
"""
from __future__ import annotations

import io
from typing import List, Tuple

import pytest
from PIL import Image

from recipeparser.core.picture_check import (
    FOOD_CHECK_MAX_EDGE_PX,
    FOOD_KINDS,
    MAX_PICTURE_CANDIDATES,
    FoodVerdict,
    check_picture,
    first_food_picture,
    PictureDecodeError,
    bounded_jpeg,
    picture_for_check,
    picture_header,
)


def _jpeg(width: int = 800, height: int = 600, colour: Tuple[int, int, int] = (200, 120, 40)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(out, "JPEG")
    return out.getvalue()


def _png_rgba(width: int = 300, height: int = 300) -> bytes:
    out = io.BytesIO()
    Image.new("RGBA", (width, height), (10, 200, 10, 128)).save(out, "PNG")
    return out.getvalue()


class _Ask:
    """A stub model: answers each call with the next verdict kind, recording what it was sent."""

    def __init__(self, *kinds: str) -> None:
        self._kinds = list(kinds)
        self.sent: List[Tuple[bytes, str]] = []

    def __call__(self, data: bytes, mime_type: str) -> FoodVerdict:
        self.sent.append((data, mime_type))
        return FoodVerdict(kind=self._kinds.pop(0))  # type: ignore[arg-type]


def _raising(exc: Exception):
    def ask(data: bytes, mime_type: str) -> FoodVerdict:
        raise exc
    return ask


# ── the verdict ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["dish", "ingredients", "cooking"])
def test_food_is_kept(kind: str) -> None:
    verdict = check_picture(_jpeg(), "image/jpeg", _Ask(kind))
    assert verdict.keep and verdict.checked and verdict.kind == kind


@pytest.mark.parametrize(
    "kind", ["people", "vehicle", "logo", "advert", "text", "drawing", "blank", "decorative", "other"]
)
def test_anything_that_is_not_food_is_refused(kind: str) -> None:
    """The duck recipe's family in an SUV is `people` or `vehicle`; a site's logo is `logo`."""
    verdict = check_picture(_jpeg(), "image/jpeg", _Ask(kind))
    assert not verdict.keep and verdict.checked and verdict.kind == kind
    assert kind in verdict.reason


def test_the_food_kinds_are_exactly_the_three_kept() -> None:
    assert FOOD_KINDS == frozenset({"dish", "ingredients", "cooking"})


def test_a_verdict_outside_the_typed_kinds_does_not_parse() -> None:
    with pytest.raises(ValueError):
        FoodVerdict(kind="a nice plate of food")  # type: ignore[arg-type]


# ── when the check cannot run, the picture is stored as before ───────────────


def test_a_failed_call_keeps_the_picture_and_says_it_was_not_checked(caplog: pytest.LogCaptureFixture) -> None:
    verdict = check_picture(_jpeg(), "image/jpeg", _raising(RuntimeError("504 DEADLINE_EXCEEDED")))
    assert verdict.keep and not verdict.checked and verdict.kind is None
    assert "504 DEADLINE_EXCEEDED" in caplog.text


def test_a_timeout_keeps_the_picture() -> None:
    verdict = check_picture(_jpeg(), "image/jpeg", _raising(TimeoutError("read timed out")))
    assert verdict.keep and not verdict.checked


def test_bytes_that_do_not_decode_are_kept_unchecked_and_never_sent() -> None:
    ask = _Ask("logo")
    verdict = check_picture(b"\x00\x01 not an image", "image/jpeg", ask)
    assert verdict.keep and not verdict.checked
    assert ask.sent == []


def test_a_cancelled_job_is_not_swallowed_by_the_check() -> None:
    from recipeparser.exceptions import JobCancelledError

    with pytest.raises(JobCancelledError):
        check_picture(_jpeg(), "image/jpeg", _raising(JobCancelledError("cancelled")))


# ── what the model is sent ─────────────────────────────────────────────────────


def test_a_large_picture_is_downscaled_to_a_small_jpeg_before_it_is_sent() -> None:
    ask = _Ask("dish")
    check_picture(_jpeg(4000, 3000), "image/jpeg", ask)
    [(data, mime)] = ask.sent
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(data)) as sent:
        assert max(sent.size) == FOOD_CHECK_MAX_EDGE_PX
        assert sent.size == (FOOD_CHECK_MAX_EDGE_PX, FOOD_CHECK_MAX_EDGE_PX * 3 // 4)


def test_a_small_picture_is_never_enlarged() -> None:
    data, mime = picture_for_check(_jpeg(200, 150), "image/jpeg")  # type: ignore[misc]
    with Image.open(io.BytesIO(data)) as sent:
        assert sent.size == (200, 150)
    assert mime == "image/jpeg"


def test_transparency_is_laid_on_white_as_the_app_shows_it() -> None:
    data, mime = picture_for_check(_png_rgba(), "image/png")  # type: ignore[misc]
    assert mime == "image/jpeg"
    with Image.open(io.BytesIO(data)) as sent:
        assert sent.mode == "RGB"


def test_the_downscale_answers_none_for_bytes_it_cannot_read() -> None:
    assert picture_for_check(b"garbage", "image/png") is None


# ── a page's candidates, in order, the first that passes ──────────────────────


def test_the_first_candidate_that_is_food_wins_and_later_ones_are_not_asked() -> None:
    ask = _Ask("advert", "dish", "dish")
    candidates = [("ad", _jpeg()), ("hero", _jpeg()), ("thumb", _jpeg())]
    picked = first_food_picture(candidates, lambda c: (c[1], "image/jpeg"), ask)
    assert picked is not None and picked[0][0] == "hero"
    assert len(ask.sent) == 2


def test_no_candidate_that_is_food_is_no_picture() -> None:
    ask = _Ask("logo", "people")
    picked = first_food_picture([("a", _jpeg()), ("b", _jpeg())], lambda c: (c[1], "image/jpeg"), ask)
    assert picked is None


def test_at_most_three_candidates_are_asked() -> None:
    ask = _Ask("logo", "logo", "logo", "dish")
    candidates = [(str(n), _jpeg()) for n in range(5)]
    assert MAX_PICTURE_CANDIDATES == 3
    assert first_food_picture(candidates, lambda c: (c[1], "image/jpeg"), ask) is None
    assert len(ask.sent) == 3


def test_a_candidate_that_will_not_load_is_passed_over_without_a_call() -> None:
    ask = _Ask("dish")
    candidates = [("gone", None), ("hero", _jpeg())]
    picked = first_food_picture(
        candidates, lambda c: (c[1], "image/jpeg") if c[1] is not None else None, ask
    )
    assert picked is not None and picked[0][0] == "hero"
    assert len(ask.sent) == 1


def test_a_check_that_fails_keeps_that_candidate_as_before() -> None:
    """On a failed check the first loadable candidate is stored, which is what shipped before."""
    picked = first_food_picture(
        [("hero", _jpeg()), ("other", _jpeg())], lambda c: (c[1], "image/jpeg"), _raising(RuntimeError("x"))
    )
    assert picked is not None and picked[0][0] == "hero"


def test_the_pick_carries_the_loaded_bytes_and_type() -> None:
    hero = _jpeg()
    picked = first_food_picture([("hero", hero)], lambda c: (c[1], "image/png"), _Ask("dish"))
    assert picked == (("hero", hero), hero, "image/png")


# ── bounded_jpeg: the one decoder (Cayenne F-1080) ────────────────────────────


def _oriented_jpeg(width: int, height: int, orientation: int) -> bytes:
    exif = Image.Exif()
    exif[0x0112] = orientation
    out = io.BytesIO()
    Image.new("RGB", (width, height), (10, 120, 200)).save(out, "JPEG", exif=exif)
    return out.getvalue()


def _png_claiming(width: int, height: int) -> bytes:
    """A real small PNG whose IHDR claims width x height, its CRC recomputed."""
    import struct
    import zlib

    out = io.BytesIO()
    Image.new("RGB", (4, 4), (1, 2, 3)).save(out, "PNG")
    raw = bytearray(out.getvalue())
    assert raw[12:16] == b"IHDR"
    raw[16:24] = struct.pack(">II", width, height)
    raw[29:33] = struct.pack(">I", zlib.crc32(bytes(raw[12:29])) & 0xFFFFFFFF)
    return bytes(raw)


def test_picture_header_reads_the_size_without_loading() -> None:
    assert picture_header(_jpeg(40, 20)) == (40, 20)


def test_bounded_jpeg_turns_upright() -> None:
    data, width, height = bounded_jpeg(_oriented_jpeg(40, 20, 6), edge=1600, quality=85)
    assert (width, height) == (20, 40)
    with Image.open(io.BytesIO(data)) as out:
        assert out.format == "JPEG" and out.size == (20, 40)


def test_bounded_jpeg_refuses_a_large_png_by_its_header(monkeypatch: pytest.MonkeyPatch) -> None:
    claimed = _png_claiming(8000, 6000)  # built before load is patched: saving a PNG loads it
    def _never(self: Image.Image, *args: object, **kwargs: object) -> None:
        raise AssertionError("load() was reached for a picture over the ceiling")

    monkeypatch.setattr(Image.Image, "load", _never)
    with pytest.raises(PictureDecodeError) as excinfo:
        bounded_jpeg(claimed, edge=1600, quality=85)
    assert excinfo.value.reason == "too large"


def test_bounded_jpeg_drafts_a_large_jpeg_under_the_limit() -> None:
    data, width, height = bounded_jpeg(_jpeg(8000, 6000), edge=1600, quality=85)
    assert max(width, height) == 1600
    with Image.open(io.BytesIO(data)) as out:
        assert max(out.size) == 1600


def test_bounded_jpeg_refuses_bytes_that_are_not_a_picture() -> None:
    with pytest.raises(PictureDecodeError) as excinfo:
        bounded_jpeg(b"<html>", edge=1600, quality=85)
    assert excinfo.value.reason == "not a picture"


def test_bounded_jpeg_flattens_transparency_on_white() -> None:
    out = io.BytesIO()
    Image.new("RGBA", (20, 20), (0, 0, 0, 0)).save(out, "PNG")
    data, _, _ = bounded_jpeg(out.getvalue(), edge=1600, quality=95)
    with Image.open(io.BytesIO(data)) as flat:
        assert flat.mode == "RGB"
        assert all(channel >= 250 for channel in flat.getpixel((10, 10)))


def test_bounded_jpeg_calls_a_picture_over_pillows_own_limit_too_large() -> None:
    with pytest.raises(PictureDecodeError) as excinfo:
        bounded_jpeg(_png_claiming(20000, 10000), edge=1600, quality=85)
    assert excinfo.value.reason == "too large"


def test_picture_header_calls_a_picture_over_pillows_own_limit_too_large() -> None:
    with pytest.raises(PictureDecodeError) as excinfo:
        picture_header(_png_claiming(20000, 10000))
    assert excinfo.value.reason == "too large"


# ── one picture decodes at a time, with as few full-size copies as it needs ──────


def test_two_bounded_jpeg_calls_never_decode_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import time

    from recipeparser.core import picture_check

    active = 0
    most = 0
    lock = threading.Lock()
    real = picture_check._decode_bounded

    def _counted(data: bytes, edge: int, quality: int) -> Tuple[bytes, int, int]:
        nonlocal active, most
        with lock:
            active += 1
            most = max(most, active)
        time.sleep(0.2)
        try:
            return real(data, edge, quality)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(picture_check, "_decode_bounded", _counted)
    threads = [threading.Thread(target=bounded_jpeg, args=(_jpeg(),), kwargs={"edge": 320, "quality": 80})
               for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most == 1


def _converts(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    """Record every mode Image.convert is asked for."""
    asked: List[str] = []
    real = Image.Image.convert

    def _spy(self: Image.Image, mode: object = None, *args: object, **kwargs: object) -> Image.Image:
        asked.append(str(mode))
        return real(self, mode, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Image.Image, "convert", _spy)
    return asked


def test_a_transparent_palette_png_still_flattens_on_white(monkeypatch: pytest.MonkeyPatch) -> None:
    out = io.BytesIO()
    picture = Image.new("P", (20, 20), 0)
    picture.putpalette([0, 0, 0] * 256)
    picture.save(out, "PNG", transparency=0)
    asked = _converts(monkeypatch)
    data, _, _ = bounded_jpeg(out.getvalue(), edge=1600, quality=95)
    assert "RGBA" in asked
    with Image.open(io.BytesIO(data)) as flat:
        assert all(channel >= 250 for channel in flat.getpixel((10, 10)))


def test_an_opaque_png_is_converted_without_rgba(monkeypatch: pytest.MonkeyPatch) -> None:
    out = io.BytesIO()
    picture = Image.new("P", (20, 20), 1)
    picture.putpalette([0, 0, 0, 200, 100, 50] + [0, 0, 0] * 254)
    picture.save(out, "PNG")
    rgb = io.BytesIO()
    Image.new("RGB", (20, 20), (200, 100, 50)).save(rgb, "PNG")
    asked = _converts(monkeypatch)
    for data in (out.getvalue(), rgb.getvalue()):
        jpeg, _, _ = bounded_jpeg(data, edge=1600, quality=95)
        with Image.open(io.BytesIO(jpeg)) as flat:
            assert flat.mode == "RGB"
            red, green, blue = flat.getpixel((10, 10))
            assert abs(red - 200) < 8 and abs(green - 100) < 8 and abs(blue - 50) < 8
    assert "RGBA" not in asked
