"""A Supabase client double for the correction scripts that refuses what the real database refuses.

``correct_recipe_text`` is the only way a job may write a recipe's source text (spec D5), so the
double checks the RPC's name and its exact parameters, rejects a key the SQL function would
raise on, and returns what it returns. Writing a source-text column to ``recipes`` directly is
refused too, which is the rule under test.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable, Dict, List, Optional

from postgrest.exceptions import APIError

#: The ten source-text columns `correct_recipe_text` accepts (the migration's recipe_text_columns()).
SOURCE_TEXT = (
    "title", "ingredient_lines", "direction_steps", "notes", "description",
    "prep_note", "cook_note", "servings_note", "nutritional_info", "difficulty",
)
ORIGINAL_COLUMNS = {"id", "user_id", "language", *SOURCE_TEXT, "prep_time", "cook_time", "delivery"}
RECIPE_COLUMNS = {
    "id", "user_id", "title", "rating", "base_servings", "prep_time", "cook_time",
    "prep_min_minutes", "prep_max_minutes", "cook_min_minutes", "cook_max_minutes",
    "servings_min", "servings_max", "notes", "nutritional_info", "description", "difficulty",
    "prep_note", "cook_note", "servings_note",
    "body_rev", "copied_from_recipe_id", "ingredient_lines", "direction_steps",
    "source_url", "source_title", "yield_spec", "used_as", "used_as_detected",
    "source_key", "created_at", "short_version",
}
PROFILE_COLUMNS = {"id", "base_language"}
LINK_COLUMNS = {"id", "user_id", "recipe_id", "category_id"}
CATEGORY_COLUMNS = {"id", "user_id", "parent_id", "name", "key"}
VARIATION_COLUMNS = {"id", "user_id", "recipe_id", "original_id", "state", "created_at", "updated_at"}
SUGGESTED_USE_COLUMNS = {"id", "user_id", "recipe_id", "line_text", "target_id", "created_at"}
USAGE_COLUMNS = {
    "user_id", "action", "step", "job_id", "recipe_id", "model", "calls",
    "prompt_tokens", "output_tokens", "thought_tokens",
}
ALLOWANCE_COLUMNS = {"user_id", "recipe_cap", "exempt", "allowance_left"}
AI_SETTINGS_COLUMNS = {"id", "paused"}


class _Result:
    def __init__(self, data: Any) -> None:
        self.data = data


class _Call:
    def __init__(self, fn) -> None:
        self._fn = fn

    def execute(self) -> _Result:
        return _Result(self._fn())


class _Query:
    def __init__(self, db: "FakeSupabase", table: str) -> None:
        self._db, self._table = db, table
        self._cols: Optional[List[str]] = None
        self._filters: List[tuple] = []
        self._range = (0, 10**9)
        self._order: Optional[str] = None
        self._paged = False
        self._patch: Optional[Dict[str, Any]] = None
        self._upsert: Optional[tuple] = None
        self._insert: Optional[List[Dict[str, Any]]] = None
        self._delete = False

    def select(self, cols: str) -> "_Query":
        self._cols = cols.split(",")
        self._db.check_columns(self._table, self._cols)
        return self

    def order(self, col: str) -> "_Query":
        self._order = col
        return self

    def range(self, lo: int, hi: int) -> "_Query":
        self._range = (lo, hi)
        self._paged = True
        return self

    def eq(self, col: str, value: Any) -> "_Query":
        self._filters.append(("eq", col, value))
        return self

    def in_(self, col: str, values: List[Any]) -> "_Query":
        self._filters.append(("in", col, list(values)))
        return self

    def ilike(self, col: str, pattern: str) -> "_Query":
        """Only the ``%text%`` form is modelled."""
        self._filters.append(("ilike", col, pattern.strip("%").lower()))
        return self

    def limit(self, count: int) -> "_Query":
        self._range = (0, count - 1)
        return self

    def update(self, patch: Dict[str, Any]) -> "_Query":
        self._db.check_columns(self._table, list(patch))
        if self._table == "recipes":
            written = sorted(set(patch) & set(SOURCE_TEXT))
            if written:
                raise APIError({"message": f"a job may not write source text to recipes directly: {written}"})
        self._patch = dict(patch)
        return self

    def upsert(self, rows: List[Dict[str, Any]], on_conflict: str, ignore_duplicates: bool = False) -> "_Query":
        """Only the insert-or-leave form is modelled; a clash without ``ignore_duplicates`` is refused."""
        for row in rows:
            self._db.check_columns(self._table, list(row))
        self._upsert = (rows, on_conflict.split(","), ignore_duplicates)
        return self

    def insert(self, rows: List[Dict[str, Any]]) -> "_Query":
        """Adds the rows; no unique key is modelled for the one table written this way (``ai_usage``)."""
        for row in rows:
            self._db.check_columns(self._table, list(row))
        self._insert = [dict(row) for row in rows]
        return self

    def delete(self) -> "_Query":
        self._delete = True
        return self

    def _matching(self) -> List[Dict[str, Any]]:
        rows = sorted(self._db.tables[self._table], key=lambda r: r["id"])
        for kind, col, value in self._filters:
            if kind == "ilike":
                rows = [r for r in rows if value in str(r.get(col) or "").lower()]
            else:
                rows = [r for r in rows if (r.get(col) == value if kind == "eq" else r.get(col) in value)]
        return rows

    def execute(self) -> _Result:
        if self._insert is not None:
            self._db.tables[self._table].extend(self._insert)
            return _Result(self._insert)
        if self._upsert is not None:
            rows, unique, ignore = self._upsert
            added = []

            def clashes(row: Dict[str, Any]) -> bool:
                return any(all(old.get(c) == row.get(c) for c in unique) for old in self._db.tables[self._table])

            for row in rows:
                if not clashes(row):
                    self._db.about_to_write("add", row)  # which may put a row there first
                if clashes(row):
                    if not ignore:
                        raise APIError({"message": "duplicate key value", "code": "23505"})
                    continue
                self._db.tables[self._table].append(dict(row))
                added.append(dict(row))
            return _Result(added)
        if self._delete:
            if not self._filters:
                raise APIError({"message": "DELETE requires a WHERE clause"})
            for row in self._matching():
                self._db.about_to_write("drop", row)
            gone = self._matching()  # a row changed meanwhile is weighed as it is now, as Postgres does
            self._db.tables[self._table] = [r for r in self._db.tables[self._table] if r not in gone]
            return _Result(gone)
        if self._patch is not None:
            if not self._filters:
                raise APIError({"message": "UPDATE requires a WHERE clause"})
            matched = self._matching()
            if any(row["id"] in self._db.fail_for for row in matched):
                raise APIError({"message": "boom", "code": "XX000"})
            for row in matched:
                row.update(self._patch)
                self._db.writes.append((self._table, row["id"], dict(self._patch)))
            return _Result([dict(row) for row in matched])  # PostgREST returns the rows it changed
        # The rows here always come sorted, so a page read that forgot its order would pass unseen.
        assert not self._paged or self._order == "id", "pages not read in the order of id may skip or repeat rows"
        self._db.about_to_read(self._table, {col: value for _kind, col, value in self._filters})
        lo, hi = self._range
        # PostgREST stops at max-rows (1,000) however wide the range asked for.
        rows = self._matching()[lo:hi + 1][:self._db.max_rows]
        return _Result([{c: r.get(c) for c in (self._cols or [])} for r in rows])


class FakeSupabase:
    """``tables`` maps a table name to its rows; ``outcomes`` maps a recipe id to what the RPC returns."""

    def __init__(self, recipes: List[Dict[str, Any]], originals: List[Dict[str, Any]],
                 outcomes: Optional[Dict[str, str]] = None) -> None:
        self.tables = {"recipes": recipes, "recipe_originals": originals}
        self.outcomes = outcomes or {}
        self.rpcs: List[tuple] = []
        self.writes: List[tuple] = []
        self.fail_for: set = set()
        self.max_rows = 1000
        #: Called with ("add" | "drop", row) just before an upsert or a delete lands. Raise from it to
        #: refuse that write (APIError) or to be killed there (a BaseException).
        self.about_to_write: Callable[[str, Dict[str, Any]], None] = lambda op, row: None
        #: Called with (table, {column: value} of the filters) before a select. Raise from it to fail the read.
        self.about_to_read: Callable[[str, Dict[str, Any]], None] = lambda table, filters: None

    def check_columns(self, table: str, cols: List[str]) -> None:
        known = {"recipe_originals": ORIGINAL_COLUMNS, "profiles": PROFILE_COLUMNS,
                 "recipe_categories": LINK_COLUMNS, "categories": CATEGORY_COLUMNS,
                 "recipe_variations": VARIATION_COLUMNS, "recipe_uses_suggested": SUGGESTED_USE_COLUMNS,
                 "ai_usage": USAGE_COLUMNS,
                 "ai_allowance": ALLOWANCE_COLUMNS, "ai_settings": AI_SETTINGS_COLUMNS}.get(table, RECIPE_COLUMNS)
        unknown = sorted(set(cols) - known)
        if unknown:
            raise APIError({"message": f"column {table}.{unknown[0]} does not exist", "code": "42703"})

    def table(self, name: str) -> _Query:
        if name not in self.tables:
            raise APIError({"message": f"relation {name} does not exist", "code": "42P01"})
        return _Query(self, name)

    def rpc(self, name: str, params: Dict[str, Any]) -> _Call:
        def run() -> Any:
            if name != "correct_recipe_text":
                raise APIError({"message": f"function {name} does not exist", "code": "42883"})
            if set(params) != {"p_id", "p_text"}:
                raise APIError({"message": f"unexpected parameters {sorted(params)}", "code": "PGRST202"})
            uuid.UUID(str(params["p_id"]))
            text = params["p_text"]
            bad = sorted(k for k in text if k not in SOURCE_TEXT) if isinstance(text, dict) else ["not an object"]
            if bad or not text:
                named = ", ".join(bad) or "nothing"
                raise APIError({"message": f"correct_recipe_text takes one or more source-text columns, not: {named}",
                                "code": "22023"})
            rid = str(params["p_id"])
            if rid in self.fail_for:
                raise APIError({"message": "boom", "code": "XX000"})
            self.rpcs.append((rid, dict(text)))
            return self.outcomes.get(rid, "both")
        return _Call(run)
