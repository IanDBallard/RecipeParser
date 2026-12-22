"""The delivery functions of Cayenne's recipe_originals migration, in memory.

Stateful, because what a delivery must get right is what the rows end up as: the state, the tries, the
lease and the slots. Strict, because the real database is: an unknown function, a missing, extra or
misspelt parameter, a reason that is none, and a text of other columns are refused with the ``APIError``
the real call raises. The migration (20261221120000_recipe_originals.sql, sections 16-20) is the authority.
"""
from __future__ import annotations

import copy
import datetime
import json
import threading
from typing import Any, Callable, Dict, List, Optional

from postgrest.exceptions import APIError

from recipeparser.adapters.ai_gate import Allowance

SOURCE_COLUMNS = (
    "title", "ingredient_lines", "direction_steps", "notes", "description", "prep_note", "cook_note",
    "servings_note", "nutritional_info", "difficulty",
)
_LISTS = ("ingredient_lines", "direction_steps")
# The columns of recipes_own_body_rev that this fake holds: a change to one makes the master wait for regeneration.
_BODY_COLUMNS = ("title", "ingredient_lines", "direction_steps", "source_region")
_PARAMS = {
    "claim_deliveries": {"p_limit"},
    "delivery_release": {"p_id", "p_claimed_at", "p_clear_lease"},
    "delivery_failed": {"p_id", "p_claimed_at", "p_error"},
    "deliver_recipe": {"p_id", "p_claimed_at", "p_text"},
    "translate_again": {"p_caller", "p_id"},
}
_USAGE_COLUMNS = {
    "user_id", "action", "step", "job_id", "recipe_id", "model", "calls", "prompt_tokens", "output_tokens",
    "thought_tokens",
}
LEASE = datetime.timedelta(minutes=5)
START = datetime.datetime(2026, 12, 21, 10, 0, 0, 123456, tzinfo=datetime.timezone.utc)


class Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Call:
    def __init__(self, run: Callable[[], Any]) -> None:
        self._run = run

    def execute(self) -> Result:
        return Result(self._run())


class _Usage:
    def __init__(self, db: "FakeDeliveryDb") -> None:
        self._db = db

    def insert(self, rows: List[Dict[str, Any]]) -> _Call:
        for row in rows:
            if set(row) != _USAGE_COLUMNS:
                raise api_error("PGRST204", "ai_usage has no such columns")
        return _Call(lambda: self._db.usage.extend(copy.deepcopy(rows)))


def api_error(code: str, message: str, details: Optional[str] = None) -> APIError:
    return APIError({"code": code, "message": message, "hint": None, "details": details})


def _normal(value: Any) -> Any:
    """recipe_text_norm: null, "" and [] are the same text."""
    return None if value in (None, "", []) else value


class FakeDeliveryDb:
    """``recipes`` and ``originals`` by id, ``slots`` by owner (None: exempt; absent: no allowance row)."""

    def __init__(self) -> None:
        self.recipes: Dict[str, Dict[str, Any]] = {}
        self.originals: Dict[str, Dict[str, Any]] = {}
        self.slots: Dict[str, Optional[int]] = {}
        self.base_language: Dict[str, str] = {}
        self.usage: List[Dict[str, Any]] = []
        self.calls: List[tuple[str, Dict[str, Any]]] = []
        self.now = START
        # What happens just before a function runs (a cook's edit, a deletion), by its name.
        self.before: Dict[str, Callable[[], None]] = {}
        # What a function raises instead of running, and what it raises once it has run (a lost reply).
        self.down: Dict[str, Exception] = {}
        self.reply_lost: Dict[str, Exception] = {}
        self._lock = threading.RLock()

    # ── what a test sets up and what a cook does ─────────────────────────

    def add(
        self, rid: str, text: Dict[str, Any], *, owner: str = "u1", language: str = "it", region: Optional[str] = None,
        target: str = "en", free: bool = False, attempts: int = 0,
    ) -> None:
        """A pending original and its master, both holding ``text``; the columns it leaves out are null or []."""
        columns = {c: [] if c in _LISTS else None for c in SOURCE_COLUMNS}
        if not set(text) <= set(columns):
            raise ValueError(f"not source-text columns: {sorted(set(text) - set(columns))}")
        columns.update(copy.deepcopy(text))
        self.base_language[owner] = target
        self.recipes[rid] = {"id": rid, "user_id": owner, "language": language, "source_region": region,
                             "awaiting_regeneration": False, **copy.deepcopy(columns)}
        self.originals[rid] = {
            "id": rid, "user_id": owner, "language": language, **columns, "delivered_hash": self._hash(columns),
            "delivery": "pending", "claimed_at": None, "delivery_attempts": attempts, "delivery_error": None,
            "delivery_free": free, "master_unchanged": True, "updated_at": len(self.originals),
        }

    def edit(self, rid: str, **columns: Any) -> None:
        """The cook's edit of the master, with the triggers that record whether it is still as delivered and move
        body_rev, so that a changed body is claimed by no delivery until ``regenerated``."""
        if not set(columns) <= {*SOURCE_COLUMNS, "source_region"}:
            raise ValueError(f"not columns a test edits: {sorted(columns)}")
        with self._lock:
            recipe = self.recipes[rid]
            if any(c in columns and columns[c] != recipe[c] for c in _BODY_COLUMNS):
                recipe["awaiting_regeneration"] = True
            recipe.update(copy.deepcopy(columns))
            original = self.originals[rid]
            original["master_unchanged"] = original["delivered_hash"] == self._hash(self.recipes[rid])

    def regenerated(self, rid: str) -> None:
        """The regeneration worker caught up: derived_rev is body_rev again."""
        with self._lock:
            self.recipes[rid]["awaiting_regeneration"] = False

    def delete(self, rid: str) -> None:
        with self._lock:
            del self.recipes[rid], self.originals[rid]

    def allowance(self, user_id: str) -> Optional[Allowance]:
        """AiGate.allowance over ``slots``."""
        if user_id not in self.slots:
            return None
        left = self.slots[user_id]
        return Allowance(2000, left is None, left)

    def called(self, name: str) -> List[Dict[str, Any]]:
        return [params for called, params in self.calls if called == name]

    # ── the client's surface ─────────────────────────────────────────────

    def rpc(self, name: str, params: Dict[str, Any]) -> _Call:
        def run() -> Any:
            with self._lock:
                if _PARAMS.get(name) != set(params):
                    raise api_error("PGRST202", f"Could not find the function public.{name} with these parameters")
                body = json.loads(json.dumps(params))  # what does not go over the wire is refused here
                self.calls.append((name, body))
                if name in self.before:
                    self.before.pop(name)()
                if name in self.down:
                    raise self.down[name]
                answer = copy.deepcopy(getattr(self, f"_{name}")(**body))
                if name in self.reply_lost:
                    raise self.reply_lost[name]
                return answer

        return _Call(run)

    def table(self, name: str) -> _Usage:
        if name != "ai_usage":
            raise api_error("PGRST205", f"the delivery worker has no business with the table {name}")
        return _Usage(self)

    # ── the functions ────────────────────────────────────────────────────

    @staticmethod
    def _hash(row: Dict[str, Any]) -> str:
        return json.dumps([_normal(row[c]) for c in SOURCE_COLUMNS])

    def _held(self, p_id: str, p_claimed_at: Any) -> Optional[Dict[str, Any]]:
        """The pending original under the caller's lease. The claim's string must come back as it was."""
        original = self.originals.get(p_id)
        if original is None or original["delivery"] != "pending" or p_claimed_at is None:
            return None
        return original if original["claimed_at"] == p_claimed_at else None

    def _touch(self, original: Dict[str, Any], **changes: Any) -> None:
        original.update(changes, updated_at=max(o["updated_at"] for o in self.originals.values()) + 1)

    def _claim_deliveries(self, p_limit: int) -> List[Dict[str, Any]]:
        due = [
            o for o in self.originals.values()
            if o["delivery"] == "pending"
            and (o["claimed_at"] is None or datetime.datetime.fromisoformat(o["claimed_at"]) < self.now - LEASE)
            and not self.recipes[o["id"]]["awaiting_regeneration"]
        ]
        rows = []
        for o in sorted(due, key=lambda o: o["updated_at"])[:max(p_limit, 1)]:
            self._touch(o, claimed_at=self.now.isoformat())
            rows.append({
                "id": o["id"], "user_id": o["user_id"], "claimed_at": o["claimed_at"],
                "original_language": o["language"], "region": self.recipes[o["id"]]["source_region"],
                "target_language": self.base_language[o["user_id"]],
                "original": {c: o[c] for c in SOURCE_COLUMNS}, "master_unchanged": o["master_unchanged"],
                "delivery_free": o["delivery_free"], "attempts": o["delivery_attempts"],
            })
        return rows

    def _delivery_release(self, p_id: str, p_claimed_at: Any, p_clear_lease: Any) -> List[Any]:
        if not isinstance(p_clear_lease, bool):
            raise api_error("22P02", "invalid input syntax for type boolean")
        original = self._held(p_id, p_claimed_at)
        if original is not None:
            self._touch(original, delivery_error="ai_unavailable",
                        claimed_at=None if p_clear_lease else original["claimed_at"])
        return []  # a void function: PostgREST answers 204, which the client reads as []

    def _delivery_failed(self, p_id: str, p_claimed_at: Any, p_error: Any) -> str:
        counts = p_error in ("failed", "numbers_changed")
        if not counts and p_error not in ("not_translatable", "no_allowance"):
            raise api_error("22023", f"delivery_failed: {p_error} is not a reason a delivery fails")
        original = self._held(p_id, p_claimed_at)
        if original is None:
            return "lost"
        attempts = original["delivery_attempts"] + counts
        state = "pending" if counts and attempts < 3 else "stopped"
        self._touch(original, delivery=state, delivery_attempts=attempts, claimed_at=None,
                    delivery_error=p_error if state == "stopped" else None)
        return state

    def _deliver_recipe(self, p_id: str, p_claimed_at: Any, p_text: Optional[Dict[str, Any]]) -> str:
        if p_text is not None and set(p_text) != set(SOURCE_COLUMNS):
            raise api_error("22023", "deliver_recipe takes exactly the source-text columns")
        recipe, original = self.recipes.get(p_id), self._held(p_id, p_claimed_at)
        if recipe is None or original is None:
            return "lost"
        if self._hash(recipe) != original["delivered_hash"]:
            self._touch(original, delivery="done", delivery_error="master_changed", claimed_at=None)
            return "master_changed"
        if p_text is None or recipe["awaiting_regeneration"]:
            self._touch(original, claimed_at=None)
            return "lost"
        owner = original["user_id"]
        left = self.slots.get(owner, 0)
        if not original["delivery_free"] and left == 0:
            self._touch(original, delivery="stopped", delivery_error="no_allowance", claimed_at=None)
            return "no_allowance"
        self._refuse_unstorable(p_text)  # the whole transaction, the slot included, is undone
        if not original["delivery_free"] and left is not None:
            self.slots[owner] = left - 1
        recipe.update(p_text, language=self.base_language[owner], awaiting_regeneration=True)
        self._touch(original, delivery="done", delivery_error=None, delivery_free=False, claimed_at=None,
                    delivered_hash=self._hash(recipe), master_unchanged=True)
        return "done"

    def _translate_again(self, p_caller: str, p_id: str) -> str:
        """The cook's press: the hash is asked, not master_unchanged, and a cook with no slot is refused even where
        the delivery is free. An exempt cook (``slots`` None) always has one; a cook with no allowance row none."""
        recipe = self.recipes.get(p_id)
        if recipe is None or recipe["user_id"] != p_caller or p_id not in self.originals:
            return "not_found"
        original = self.originals[p_id]
        if not (original["delivery"] == "stopped"
                or (original["delivery"] == "done" and original["delivery_error"] == "master_changed")):
            return "refused"
        if self._hash(recipe) != original["delivered_hash"]:
            return "changed"
        # The SQL's coalesce(allowance_left(a) > 0, true): null (exempt) has a slot, and only more than 0 is one.
        if p_caller not in self.slots or (self.slots[p_caller] is not None and self.slots[p_caller] <= 0):
            return "no_allowance"
        self._touch(original, delivery="pending", delivery_attempts=0, delivery_error=None, claimed_at=None)
        return "queued"

    @staticmethod
    def _refuse_unstorable(text: Dict[str, Any]) -> None:
        row = f"Failing row contains ({', '.join(str(v) for v in text.values())})."  # as Postgres words it
        if "\\u0000" in json.dumps(text):
            raise api_error("22P05", "unsupported Unicode escape sequence", row)
        if text["title"] is None:
            raise api_error("23502", 'null value in column "title" violates not-null constraint', row)
        if not all(isinstance(text[c], list) for c in _LISTS):
            raise api_error("23514", "new row violates a check constraint", row)
