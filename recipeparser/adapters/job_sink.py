"""Per-job bookkeeping shared by both ingestion endpoints.

Both /jobs and /jobs/file need the same three callbacks and the same terminal
payload, and api.py is long enough already. Keeping it here also means the
counting rules can be tested without standing up FastAPI or Supabase.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from recipeparser.core.clock import utc_timestamp
from recipeparser.core.db_text import UNSTORABLE, strip_text
from recipeparser.core.models import Chunk
from recipeparser.core.picture_loss import LostPicture
from recipeparser.core.roles import ROLE_KEYS
from recipeparser.core.stages.tag import TagFailure
from recipeparser.io.writers.supabase import write_recipe_categories, write_recipe_to_supabase
from recipeparser.models import IngestResponse

log = logging.getLogger(__name__)

# The list rides a row that re-syncs on every stage change; the count stays
# truthful, so a pathological job cannot inflate what every client downloads.
SKIPPED_LIST_CAP = 50

# Keyword, not positional: write_recipe_to_supabase's third parameter is
# recipe_id, and category_ids is fourth. Passing three positionally would file
# every recipe's category map as its row id.
WriteFn = Callable[..., Any]
# Makes an import's lists below the account's Lists root; returns each placed path's name.
EnsureListsFn = Callable[[List[Tuple[str, ...]]], Dict[Tuple[str, ...], str]]
# The grid axis an import's list links are written under; the writer only reads the names.
_LISTS_AXIS = "lists"
# The same for the Role links, whose "names" are the rows' keys (role.dish), never what they are called.
_ROLE_AXIS = "Role"
# How many recipes in a list may try to make it before the job gives up on that list.
_LIST_TRIES = 3
# What a recipe's title or a file's name can carry that the job row must not. The characters the
# database cannot hold (core/db_text) fail the job's whole terminal update (Cayenne F-1098, F-1101);
# the other control characters are dropped with them, as no list on the row means them. Tab,
# newline and return are kept.
_CONTROL = re.compile(rf"[{UNSTORABLE}\x01-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def job_row_text(value: Any) -> Any:
    """``value`` without the characters the database cannot hold, nor any control character but tab,
    newline and return. Returns new dicts and lists, so the sink's own are left as they were."""
    return strip_text(value, _CONTROL)


class JobSink:
    """Collects what one ingestion job did, and writes each recipe as it arrives."""

    def __init__(
        self,
        job_id: str,
        user_id: str,
        category_ids: Dict[str, str],
        write: WriteFn = write_recipe_to_supabase,
        now: Callable[[], str] = utc_timestamp,
        write_links: WriteFn = write_recipe_categories,
        consume: Callable[[str], bool] = lambda _u: True,
        on_cap: Callable[[], None] = lambda: None,
        ensure_lists: EnsureListsFn = lambda _p: {},
        reload_category_ids: Callable[[], Dict[str, str]] = dict,
        role_ids: Optional[Mapping[str, str]] = None,
    ) -> None:
        self._job_id = job_id
        self._user_id = user_id
        self._category_ids = category_ids
        self._role_ids = dict(role_ids or {})  # {key: id} for role.dish and role.component
        self._write = write
        self._write_links = write_links
        self._now = now
        self._consume = consume
        self._on_cap = on_cap
        self._ensure_lists = ensure_lists
        self._reload_category_ids = reload_category_ids
        # An import's lists, each made once per job (Recipe Keeper import design 5.3): the name a
        # path was placed under, or why it could not be made. A path neither holds is not tried yet;
        # one ensure_lists did not place (no Lists root) is held as None and links nothing.
        self._lists_placed: Dict[Tuple[str, ...], Optional[str]] = {}
        self._lists_failed: Dict[Tuple[str, ...], str] = {}
        self._list_tries: Dict[Tuple[str, ...], int] = {}
        # Set when a list was made and the account's category ids not yet reloaded to name it.
        self._ids_stale = False
        # The beta cap (AI caps D3, D7): set once an AI-made recipe is refused its allowance.
        # `cap` is the user's limit, for the closing note; None when it could not be read.
        self.cap_reached = False
        self.cap: Optional[int] = None
        # The row id each written recipe got, keyed by the object, so TAG's links
        # (which arrive after the recipe, Fix Roadmap F-246) reach the right row.
        self._row_ids: Dict[int, str] = {}
        # The row ids of the recipes this job imported, in the order written: not those it restored
        # from a backup. The variation finder is asked about them once the job's row is finished.
        self.imported_ids: List[str] = []
        self.recipe_count = 0
        self.skipped_count = 0
        self.skipped: List[Dict[str, Any]] = []
        self.progress_updates: List[int] = []
        # A job starts at 0% implicitly (the caller already knows that), so the
        # sentinel is 0, not -1 — otherwise the very first callback (which is
        # often itself 0%, e.g. completed=1 of a large total) would count as a
        # "change" and both 0 and 100 would always be emitted: 101 updates for
        # a job that is supposed to cap at 100.
        self._last_pct = 0
        # Which distinct sources the written recipes carry, so the job row can
        # point the library at it (design 2026-09-11: source_hint becomes the
        # source_key) — but only when the batch carries exactly one (ruling 7
        # amended): a Paprika restore's chunks each carry their own recipe's
        # citation, so "most common" would file an 800-recipe archive under
        # whichever site happened to have the most recipes in it.
        self._source_keys: Set[str] = set()
        # Category links the writer could not make for a recipe it DID write
        # (Fix Roadmap F-115, 2026-09-29): {"label", "category_id", "reason"};
        # an axis TAG could not ask ({"label", "axis", "reason"}); a recipe whose
        # tag write failed outright ({"label", "reason"}). A picture a recipe is
        # kept without is not listed here: pictures_lost, below, holds it.
        # Deliberately not in `skipped`: the client reads every entry there as a
        # section that produced no recipe ("1 section produced no recipe", "1
        # missed"), which a recipe that lost one tag is not. No column the
        # client reads fits, so for now they reach the job's log and the
        # completion line; the count stays true while the list is capped.
        self.refused_link_count = 0
        self.refused_links: List[Dict[str, Any]] = []
        # The recipes written without their picture (F-1081): {"label", "code"}, in the order
        # reported and capped like the lists above; the count stays true while the list is capped.
        # They have their own job-row column, pictures_lost, so the client can say why. No lock:
        # like every counter here, the pipeline's callbacks reach the sink from one thread at a time.
        self.pictures_lost_count = 0
        self.pictures_lost: List[Dict[str, Optional[str]]] = []

    # ── callbacks handed to RecipePipeline.run ────────────────────────────────

    def on_result(self, recipe: IngestResponse, ai_processed: bool = True) -> Optional[bool]:
        """Persist one finished recipe. A failure here costs that recipe, not the job.

        Returns False when the recipe was not written — refused at the beta cap, or its
        write failed (the pipeline then neither tags it nor reports its lost pictures);
        None otherwise.
        """
        # The beta cap (AI caps D3, D7): an AI-made recipe spends one allowance before it is
        # written; a restore spends none. Past the cap nothing more is written or asked for,
        # and the job is asked once to stop. Not a skip: the recipe was fine, the allowance ran out.
        if self.cap_reached:
            return False
        if ai_processed and not self._consume(self._user_id):
            self.cap_reached = True
            self._on_cap()
            return False
        title = recipe.title

        def _link_refused(link: Dict[str, str]) -> None:
            self.refused_link_count += 1
            if len(self.refused_links) < SKIPPED_LIST_CAP:
                self.refused_links.append({"label": title, **link})
            log.warning(
                "Job %s: recipe %r was written, but its link to category %s was refused: %s",
                self._job_id, title, link.get("category_id"), link.get("reason"),
            )

        try:
            rid = self._write(
                recipe, self._user_id,
                category_ids=self._category_ids, on_link_refused=_link_refused,
                ingestion_job_id=self._job_id, ai_processed=ai_processed,
            )
        except Exception as exc:
            log.exception(
                "Job %s: failed to write recipe %r — counting it as skipped.",
                self._job_id,
                title,
            )
            # No chunk survives to this point, so there is no submission position to
            # report — -1 tells a consumer this was a write failure, not a lost chunk.
            self._record_skip(title, f"write failed: {exc}", -1)
            # Not written: the pipeline must not report this recipe's lost pictures (F-1081).
            return False
        self.recipe_count += 1
        if isinstance(rid, str):
            self._row_ids[id(recipe)] = rid
        key = recipe.source_key
        if key:
            self._source_keys.add(key)
        if ai_processed and isinstance(rid, str):
            self.imported_ids.append(rid)
            # A restore's lists are already in its grid and were linked by the write.
            self._link_lists(recipe, rid, _link_refused)
        if isinstance(rid, str):
            # A restored recipe states its roles now; an imported one has none until TAG (on_tags).
            self._link_roles(recipe, rid, _link_refused)

    def _link_lists(self, recipe: IngestResponse, rid: str, refuse: Callable[[Dict[str, str]], None]) -> None:
        """Make the recipe's lists not made yet this job, then link the recipe to each. Never raises.

        A list made is never made again. One that could not be made is tried again for the next
        recipe in it, up to _LIST_TRIES times; a failed reload of the account's ids is tried again
        for the next recipe, the list itself kept as made, so one blip never leaves a list empty.
        """
        paths: List[Tuple[str, ...]] = []
        for p in getattr(recipe, "list_paths", None) or []:
            t = tuple(p)
            if t and t not in paths:
                paths.append(t)
        if not paths:
            return
        new = [p for p in paths if p not in self._lists_placed and p not in self._lists_failed]
        if new:
            try:
                placed = self._ensure_lists(new)
            except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the recipe is written; each list is counted as a refused link  # fail-loud.quota-cancel-ok: a database write raises neither
                log.exception("Job %s: the lists %r could not be made.", self._job_id, new)
                for p in new:
                    self._list_tries[p] = self._list_tries.get(p, 0) + 1
                    if self._list_tries[p] >= _LIST_TRIES:
                        self._lists_failed[p] = f"its list could not be made: {exc}"
                    else:
                        refuse({"category_id": p[-1], "reason": f"its list could not be made: {exc}"})
            else:
                for p in new:
                    self._lists_placed[p] = placed.get(p)
                self._ids_stale = self._ids_stale or bool(placed)
        for p in paths:
            if p in self._lists_failed:
                refuse({"category_id": p[-1], "reason": self._lists_failed[p]})
        names = [n for n in (self._lists_placed.get(p) for p in paths) if n]
        if not names:
            return
        try:
            if self._ids_stale:
                self._category_ids.update(self._reload_category_ids())
                self._ids_stale = False
            self._write_links(rid, self._user_id, {_LISTS_AXIS: names}, self._category_ids, on_link_refused=refuse)
        except Exception as exc:  # noqa: BLE001  # fail-loud.bare-except-ok: the recipe is written; each list is counted as a refused link  # fail-loud.quota-cancel-ok: a database call raises neither
            log.exception("Job %s: the list links for %r could not be written.", self._job_id, recipe.title)
            for name in names:
                refuse({"category_id": name, "reason": f"its list could not be linked: {exc}"})

    def on_tags(self, recipe: IngestResponse) -> None:
        """Write the links TAG gave a recipe already written (F-246): its grid's, then its roles'.

        Two writes, so one refusal does not cost the other. Never raises.
        """
        rid = self._row_ids.get(id(recipe))
        if rid is None:
            return
        title = recipe.title

        def _link_refused(link: Dict[str, str]) -> None:
            self.refused_link_count += 1
            if len(self.refused_links) < SKIPPED_LIST_CAP:
                self.refused_links.append({"label": title, **link})
            log.warning(
                "Job %s: recipe %r was tagged, but its link to category %s was refused: %s",
                self._job_id, title, link.get("category_id"), link.get("reason"),
            )

        if recipe.grid_categories:
            self._write_tags(rid, title, "tags", recipe.grid_categories, self._category_ids, _link_refused)
        self._link_roles(recipe, rid, _link_refused)

    def _link_roles(self, recipe: IngestResponse, rid: str, refuse: Callable[[Dict[str, str]], None]) -> None:
        """Link the recipe to the Role rows its ``roles`` name, found by key. Never raises.

        A role whose row the account does not have is counted as a refused link.
        """
        keys = [key for role, key in ROLE_KEYS.items() if role in (recipe.roles or [])]
        for key in keys:
            if key not in self._role_ids:
                refuse({"category_id": key, "reason": "the account has no such Role category"})
        found = [key for key in keys if key in self._role_ids]
        if found:
            self._write_tags(rid, recipe.title, "Used as", {_ROLE_AXIS: found}, self._role_ids, refuse)

    def _write_tags(
        self, rid: str, title: str, what: str, links: Dict[str, List[str]], ids: Dict[str, str],
        refuse: Callable[[Dict[str, str]], None],
    ) -> None:
        """One write of category links for a recipe already written. Never raises."""
        try:
            self._write_links(rid, self._user_id, links, ids, on_link_refused=refuse)
        except Exception as exc:  # fail-loud.bare-except-ok: counted on the job as a refused link
            # The recipe is written; only these links are lost. One entry for the recipe, as
            # on_tag_failed counts one per recipe an axis left untagged.
            log.exception("Job %s: the %s for recipe %r could not be written.", self._job_id, what, title)
            self._refuse(title, {"reason": f"its {what} could not be written: {exc}"})

    def on_picture_lost(self, loss: LostPicture) -> None:
        """A recipe kept without its picture (ImageStoreError, or a restore's copy failed).

        Counted in its own fields, not as a skip (the client reads every skipped entry as a
        section that produced no recipe, and this recipe was written) and not as a refused
        link (F-1081): finalize_payload writes it to the job row's pictures_lost.
        """
        self.pictures_lost_count += 1
        if len(self.pictures_lost) < SKIPPED_LIST_CAP:
            self.pictures_lost.append({"label": loss.label, "code": loss.code})
        log.warning(
            "Job %s: recipe %r goes without its picture (%s): %s", self._job_id, loss.label, loss.code, loss.reason
        )

    def on_tag_failed(self, failure: TagFailure) -> None:
        """An axis TAG could not ask, or a group's "Used as" (F-246, design D8): counted with the refused links."""
        for title in failure.titles:
            self.refused_link_count += 1
            if len(self.refused_links) < SKIPPED_LIST_CAP:
                self.refused_links.append({"label": title, "axis": failure.axis, "reason": failure.reason})
        log.warning(
            "Job %s: the %r axis could not be tagged for %d recipe(s): %s",
            self._job_id, failure.axis, len(failure.titles), failure.reason,
        )

    def on_skip(self, chunk: Chunk, reason: str, index: int) -> None:
        """Record a chunk that produced nothing because something failed.

        ``index`` is the chunk's zero-based submission position in the batch
        (see RecipePipeline.run's on_skip contract) — for a PDF or EPUB import
        it is the only identification a lost chunk has, since those readers
        never set ``chunk.label``.
        """
        self._record_skip(chunk.label, reason, index)

    def on_progress(self, stage: str, completed: int, total: int) -> None:
        """Note a whole-percent change. Sub-percent ticks are dropped, not written."""
        if total <= 0:
            return
        pct = round(100 * completed / total)
        if pct == self._last_pct:
            return
        self._last_pct = pct
        self.progress_updates.append(pct)

    # ── terminal state ────────────────────────────────────────────────────────

    def finalize_payload(
        self,
        success: bool,
        error_message: Optional[str] = None,
        cancelled: bool = False,
    ) -> Dict[str, Any]:
        """The ingestion_jobs UPDATE for a finished job.

        progress_pct is present only on an uncancelled success. Writing 0 on
        failure told the client a job that died at 60% had never started, and a
        cancelled job is the same case: it keeps whatever the last update wrote.

        ``stage`` stays "DONE" for a cancelled run. stage says how far the
        pipeline got; status says how it ended. A "CANCELLED" stage value would
        break the client's IngestionStage union and its label map (spec 5.1).

        A run that raised is an error whatever was requested of it: ``success``
        is checked first so a cancel racing an exception cannot relabel the
        failure as a tidy stop.
        """
        if success and self.cap_reached:
            # The cap's own request_cancel set cancelled; the job is a success that stopped early (D7).
            cancelled = False
            limit = f"{self.cap}-recipe beta limit" if self.cap is not None else "recipe beta limit"
            error_message = f"Stopped at your {limit}. {self.recipe_count} recipes were added."
        if not success:
            status = "error"
        elif cancelled:
            status = "cancelled"
        else:
            status = "done"
        payload: Dict[str, Any] = {
            "status": status,
            "stage": "DONE" if success else "ERROR",
            "recipe_count": self.recipe_count,
            "skipped_count": self.skipped_count,
            "skipped": self.skipped,
            "updated_at": self._now(),
        }
        if success and not cancelled:
            payload["progress_pct"] = 100
        if len(self._source_keys) == 1:
            # Pasted text and photos only learn their source from the model, so
            # the read-time hint (the chunks' citation) was never set for them;
            # a job that wrote nothing keyed, or whose written recipes carry
            # two or more distinct keys (a mixed Paprika restore), keeps
            # whatever hint it had rather than filing it under one of many.
            (only_key,) = self._source_keys
            payload["source_hint"] = only_key
        if error_message:
            payload["error_message"] = error_message
        if self.pictures_lost_count >= 1:
            # Whatever the job's end: a failed or stopped job still wrote the recipes it wrote.
            # Every item carries its label key (null for a single-recipe import): the column's
            # check refuses an item without one.
            payload["pictures_lost"] = {"count": self.pictures_lost_count, "items": list(self.pictures_lost)}
        # The one place the row's text is cleaned: a title with a null character must not cost
        # the job its ending and its counts (Cayenne F-1098).
        return job_row_text(payload)

    # ── internals ─────────────────────────────────────────────────────────────

    def _refuse(self, label: Optional[str], entry: Dict[str, Any]) -> None:
        """Count one refused link (or lost tag write); list it while under the cap."""
        self.refused_link_count += 1
        if len(self.refused_links) < SKIPPED_LIST_CAP:
            self.refused_links.append({"label": label, **entry})

    def _record_skip(self, label: Optional[str], reason: str, index: int) -> None:
        self.skipped_count += 1
        if len(self.skipped) < SKIPPED_LIST_CAP:
            self.skipped.append({"label": label, "index": index, "reason": reason})
