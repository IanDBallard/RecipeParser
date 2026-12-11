"""The job's list maker: an import's lists go below the Lists root, never as grid paths (design 5.3)."""
from __future__ import annotations

from recipeparser.adapters import ingest_jobs


def test_lists_are_made_as_list_paths_only(monkeypatch):
    seen = {}

    def _ensure(user_id, paths, *, list_paths, supabase_url, service_key):
        seen.update(user_id=user_id, paths=tuple(paths), list_paths=list(list_paths),
                    url=supabase_url, key=service_key)
        return {("Weekday Bakes",): "Weekday Bakes"}

    monkeypatch.setattr(ingest_jobs, "_get_creds", lambda: ("https://db.example", "service-key"))
    monkeypatch.setattr(ingest_jobs, "ensure_category_paths", _ensure)

    placed = ingest_jobs._ensure_lists("user-1", [("Weekday Bakes",)])

    assert placed == {("Weekday Bakes",): "Weekday Bakes"}
    assert seen == {"user_id": "user-1", "paths": (), "list_paths": [("Weekday Bakes",)],
                    "url": "https://db.example", "key": "service-key"}
