"""
recipeparser/core/recipe_pictures.py — a recipe's picture, for RecipePipeline.

Four duties the pipeline calls once per chunk or recipe:

  - the food check (Cayenne F-209): a picture that is not food is not stored;
  - the book photo: the one the model named, or, when the chunk holds one recipe, the
    first of its other pictures that is food;
  - storing: bytes go to the ImageStore and come back as a URL; a Cayenne restore's
    bucket picture is copied into the new account (R1);
  - the lost picture: a picture the store refused or the copy could not fetch costs the
    recipe its picture, never the recipe. It is noted as a LostPicture in the attempt that
    lost it (``collecting``), and the pipeline reports it through run()'s on_picture_lost.

TID rule: this module lives in ``core/`` and therefore MUST NOT import from
``recipeparser.io`` or ``recipeparser.adapters``.
"""
from __future__ import annotations

import contextvars
import logging
import mimetypes
import os
import uuid
from contextlib import contextmanager
from typing import Any, Iterator, List, Optional, Tuple

from recipeparser.core.models import Chunk, InputType
from recipeparser.core.picture_check import AskFood, FoodVerdict, check_picture, first_food_picture
from recipeparser.core.picture_loss import LostPicture, PictureLossCode
from recipeparser.core.ports import ImageStore
from recipeparser.core.rate_limiter import GlobalRateLimiter
from recipeparser.exceptions import ImageStoreError
from recipeparser.models import Photo

log = logging.getLogger(__name__)

# The notes of the attempt running in this context (Cayenne F-1081). A loss belongs to the
# attempt that made it, not to a pool every worker shares: each worker runs in its own copied
# context, so its notes are its own, and an attempt that fails takes its notes with it.
_attempt_notes: contextvars.ContextVar[Optional[List[LostPicture]]] = contextvars.ContextVar(
    "recipe_pictures_attempt_notes", default=None
)


class RecipePictures:
    """The pictures of one pipeline's recipes: checked, chosen, stored, and their losses noted.

    Thread safety: the workers call it in parallel; it keeps no shared state. A lost picture
    is noted in the calling context's attempt (``collecting``).
    """

    def __init__(
        self,
        *,
        limiter: GlobalRateLimiter,
        image_store: Optional[ImageStore] = None,
        picture_source: Optional[Any] = None,
        food_check: Optional[AskFood] = None,
    ) -> None:
        """
        Args:
            limiter:        The pipeline's rate limiter; each food check takes a slot.
            image_store:    Where pictures are stored. Without one, bytes are not stored.
            picture_source: Bucket-picture source (``owns(url)`` and ``download(url)``,
                            which raises ``ImageStoreError`` when the copy fails) for a
                            Cayenne restore's picture. Without one the address is kept.
            food_check:     The model call asked whether a picture is food. Without one
                            every picture is kept.
        """
        self._limiter = limiter
        self._image_store = image_store
        self._picture_source = picture_source
        self._food_check = food_check

    # ── the lost pictures of one attempt (Cayenne F-1081) ───────────────

    @contextmanager
    def collecting(self) -> Iterator[List[LostPicture]]:
        """Collect the pictures lost inside the ``with`` block, in this context, into a fresh list.

        The pipeline wraps each attempt (a chunk's ``prepare_chunk``, a recipe's
        ``book_picture``) in one, so a loss travels with the result that attempt returns.
        """
        notes: List[LostPicture] = []
        token = _attempt_notes.set(notes)
        try:
            yield notes
        finally:
            _attempt_notes.reset(token)

    def _note_lost(self, label: Optional[str], code: PictureLossCode, reason: str) -> None:
        notes = _attempt_notes.get()
        if notes is None:
            # A loss with no attempt to belong to would never be reported: fail loud instead.
            raise RuntimeError("a lost picture was noted outside an attempt")
        notes.append(LostPicture(label, code, reason))

    # ── per chunk, before its stages ────────────────────────────────────

    def prepare_chunk(self, chunk: Chunk) -> None:
        """Settle the picture a chunk carries before ASSEMBLE, so the recipe holds a URL.

        A reader may have pulled a photograph out of the archive: it is dropped if it is not
        food (F-209; a Cayenne restore's is the cook's own and is not asked about), then
        stored. A restore's bucket picture is copied into the new account.
        """
        if (
            chunk.image_bytes
            and chunk.input_type != InputType.PAPRIKA_CAYENNE
            and not self._is_food(chunk.image_bytes, chunk.image_content_type, chunk.label)
        ):
            chunk.image_bytes = None
        if chunk.image_bytes and not chunk.image_url and self._image_store is not None:
            chunk.image_url = self._store(chunk.image_bytes, chunk.image_content_type, chunk_name(chunk))
        self._restore_bucket_picture(chunk)

    # ── per recipe, in a book chunk ─────────────────────────────────────

    def book_picture(
        self, chunk: Chunk, photo_filename: Optional[str], *, alone: bool, label: Optional[str]
    ) -> Tuple[Optional[str], Optional[Photo]]:
        """The picture URL and photo for one recipe of a book chunk.

        The photo the model named, checked for food and stored per recipe (one chunk can hold
        several); without one, the chunk's own URL and photo.

        A photo that cannot be stored falls back to the chunk's URL, and its loss is noted only
        when there is none: a recipe that keeps a picture has lost nothing to report (Cayenne F-1097).
        """
        photo = self._food_book_photo(chunk, _book_photo(chunk, photo_filename), alone=alone, label=label)
        image_url = chunk.image_url
        if photo is not None and self._image_store is not None:
            stored, loss = self._put(photo.data, photo.content_type, label)
            image_url = stored or chunk.image_url
            if loss is not None and image_url is None:
                self._note_lost(*loss)
        elif photo is None:
            photo = chunk_photo(chunk)
        return image_url, photo

    # ── storing ─────────────────────────────────────────────────────────

    def _store(self, data: bytes, content_type: str, label: Optional[str]) -> Optional[str]:
        """Store one picture and return its URL; None, with the loss noted, when storage refuses it.

        A storage failure costs the recipe its picture, never the recipe (ImageStore port).
        """
        url, loss = self._put(data, content_type, label)
        if loss is not None:
            self._note_lost(*loss)
        return url

    def _put(
        self, data: bytes, content_type: str, label: Optional[str]
    ) -> Tuple[Optional[str], Optional[LostPicture]]:
        """Store one picture: its URL, or None and the loss (not yet noted) when storage refuses it."""
        assert self._image_store is not None
        try:
            return self._image_store.put(data, str(uuid.uuid4()), content_type), None
        except ImageStoreError as exc:
            log.error("The picture for %r could not be stored: %s", label, exc)
            return None, LostPicture(label, "not_stored", f"the picture could not be stored: {exc}")

    def _restore_bucket_picture(self, chunk: Chunk) -> None:
        """Make a Cayenne restore's bucket picture its own, or drop the address (R1).

        The export names the old account's object; it is downloaded and stored again unless
        the chunk already carries bytes.  If that fails the recipe goes without a picture:
        the old address dies with the old account, so it is never kept.

        The loss is kept on the chunk (``settled_picture_loss``) as well as noted: once the old
        address is dropped, a second pass over the chunk has nothing left to copy, and its attempt
        notes the same loss again, since its recipe too goes without the picture (Cayenne F-1081).
        """
        if chunk.settled_picture_loss is not None:
            self._note_lost(*chunk.settled_picture_loss)
            return
        source = self._picture_source
        pr = chunk.pre_parsed
        if source is None or pr is None or chunk.input_type != InputType.PAPRIKA_CAYENNE:
            return
        old_url = pr.image_url
        if not old_url or not source.owns(old_url):
            return
        if not chunk.image_url and not chunk.image_bytes and self._image_store is not None:
            loss: Optional[LostPicture] = None
            try:
                got = source.download(old_url)
            except ImageStoreError as exc:  # the download failed: recipe kept, loss reported via on_picture_lost
                log.warning("restore: could not copy the picture %s (%s).", old_url, exc)
                loss = LostPicture(chunk_name(chunk), "not_copied", f"the picture could not be copied: {exc}")
                got = None
            if got is not None:
                chunk.image_url, loss = self._put(got[0], got[1], chunk_name(chunk))
            if loss is not None:
                chunk.settled_picture_loss = loss
                self._note_lost(*loss)
        if not chunk.image_url:
            log.warning("restore: the recipe %r goes without its picture.", chunk.label or pr.title)
            pr.image_url = None
            pr.image_source = None

    # ── the food check (F-209) ──────────────────────────────────────────

    def _ask_food(self, data: bytes, mime_type: str) -> FoodVerdict:
        """The injected food check, taking its rate-limiter slot like every other call."""
        assert self._food_check is not None
        self._limiter.wait_then_record_start()
        return self._food_check(data, mime_type)

    def _is_food(self, data: bytes, content_type: str, label: Optional[str]) -> bool:
        """True unless the food check says this picture is not food (F-209)."""
        if self._food_check is None:
            return True
        verdict = check_picture(data, content_type, self._ask_food)
        if not verdict.keep:
            log.info("food check: %r goes without its picture: %s.", label, verdict.reason)
        return verdict.keep

    def _food_book_photo(
        self, chunk: Chunk, named: Optional[Photo], *, alone: bool, label: Optional[str]
    ) -> Optional[Photo]:
        """The book photo to store for one recipe: the one the model named if it is food (F-209).

        When the chunk holds this recipe alone, its other pictures follow the named one as
        candidates, in page order (a web page saved as a PDF puts an advert first as often as
        the dish); with several recipes in the chunk another picture may be a neighbour's, so
        the named one is the only candidate. No photo named is no candidate at all.
        """
        if named is None or self._food_check is None:
            return named
        candidates = [named]
        if alone:
            candidates += [
                Photo(data=data, content_type=mimetypes.guess_type(name)[0] or "image/jpeg", filename=name)
                for name, data in chunk.images.items()
                if name != named.filename
            ]
        picked = first_food_picture(candidates, lambda p: (p.data, p.content_type), self._ask_food)
        if picked is None:
            log.info("food check: %r goes without its picture: no candidate is food.", label)
            return None
        return picked[0]


def chunk_name(chunk: Chunk) -> Optional[str]:
    """What to call a chunk's recipe in a report: its label, else a restore's own title."""
    if chunk.label:
        return chunk.label
    return chunk.pre_parsed.title if chunk.pre_parsed is not None else None


def chunk_photo(chunk: Chunk) -> Optional[Photo]:
    """The photo a reader attached to the chunk itself (a Paprika entry's photo_data)."""
    if not chunk.image_bytes:
        return None
    return Photo(data=chunk.image_bytes, content_type=chunk.image_content_type)


def _book_photo(chunk: Chunk, photo_filename: Optional[str]) -> Optional[Photo]:
    """The photo the model named, if the chunk really carries it.

    A name the chunk does not carry (the model misread a marker, or invented
    one) is a recipe without a picture, never a failure.
    """
    if not photo_filename:
        return None
    name = os.path.basename(photo_filename.strip())
    data = chunk.images.get(name)
    if data is None:
        log.info("_process_chunk: the model named photo %r, which this chunk does not carry.", name)
        return None
    content_type = mimetypes.guess_type(name)[0] or "image/jpeg"
    return Photo(data=data, content_type=content_type, filename=name)
