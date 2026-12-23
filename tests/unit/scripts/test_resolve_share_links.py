"""scripts/resolve_share_links.py: the one-time repair of stored share.google links (Cayenne F-1109)."""
from typing import Any, Dict, List, Optional

import pytest
import requests

import recipeparser.io.readers.guarded_fetch as guarded_fetch
import scripts.resolve_share_links as script
from scripts.resolve_share_links import ShareLinkChange, plan_share_links
from tests.unit.scripts.fake_supabase import FakeSupabase

SHORT = "https://share.google/abc123"


def _row(rid: str = "r1", url: str = SHORT, title: Optional[str] = "share.google",
         user: str = "u1", language: str = "en") -> Dict[str, Any]:
    return {"id": rid, "user_id": user, "source_url": url, "source_title": title, "base_language": language}


def _to(target: str):
    def resolve(url: str, *, base_language: str) -> str:
        return target
    return resolve


def _plan_one(target: str, **row: Any) -> ShareLinkChange:
    (change,) = plan_share_links([_row(**row)], _to(target))
    return change


def test_a_resolved_link_becomes_the_cleaned_target():
    change = _plan_one("https://www.seriouseats.com/soup?utm_source=x&p=2&si=9#step-3")
    assert change.new_url == "https://www.seriouseats.com/soup?p=2"
    assert change.old_url == SHORT
    assert change.reason is None


def test_a_title_share_google_becomes_the_resolved_host():
    assert _plan_one("https://WWW.SeriousEats.com:443/soup").new_title == "seriouseats.com"


@pytest.mark.parametrize("title", ["Serious Eats", None, ""])
def test_a_stated_site_name_is_kept(title):
    change = _plan_one("https://www.seriouseats.com/soup", title=title)
    assert change.new_url == "https://www.seriouseats.com/soup"
    assert change.new_title is None


def test_each_link_is_resolved_in_its_owners_base_language():
    asked: List[tuple] = []

    def resolve(url: str, *, base_language: str) -> str:
        asked.append((url, base_language))
        return "https://a.example/x"

    plan_share_links(
        [_row("r1", url="https://share.google/1", language="de"),
         _row("r2", url="https://share.google/2", language="fr", user="u2")],
        resolve,
    )
    assert asked == [("https://share.google/1", "de"), ("https://share.google/2", "fr")]


@pytest.mark.parametrize(
    "target",
    [
        SHORT,  # resolve_share_link's own answer for a link that leads nowhere
        "https://share.google/other",
        "https://www.google.com/sorry/index?continue=x",
        "https://consent.google.de/ml?continue=x",
        "https://accounts.google.co.uk/signin",
        "https://www.google.fr/url?q=x",
        "https://consent.youtube.com/m?continue=x",
        "intent://open",
        "",
    ],
)
def test_an_unresolved_link_is_reported_and_left(target):
    change = _plan_one(target)
    assert change.new_url is None
    assert change.new_title is None
    assert change.reason


def test_a_host_that_only_mentions_google_is_a_page_like_any_other():
    assert _plan_one("https://blog.mygoogle.de/pie").new_url == "https://blog.mygoogle.de/pie"


def test_one_failed_resolution_does_not_end_the_run():
    def resolve(url: str, *, base_language: str) -> str:
        if url.endswith("bad"):
            raise requests.ConnectionError("https://secret-page.example/grandmas-pie")
        return "https://a.example/x"

    first, second = plan_share_links([_row("r1", url="https://share.google/bad"), _row("r2")], resolve)
    assert first.new_url is None and first.reason == "ConnectionError"
    assert second.new_url == "https://a.example/x"


# --- main -----------------------------------------------------------------------------------------


def _db(*recipes: Dict[str, Any]) -> FakeSupabase:
    db = FakeSupabase(list(recipes), [])
    db.tables["profiles"] = [{"id": "u1", "base_language": "de"}]
    return db


def _stored(rid: str, url: str = SHORT, title: str = "share.google") -> Dict[str, Any]:
    return {"id": rid, "user_id": "u1", "source_url": url, "source_title": title, "title": "Secret Pie"}


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(db: FakeSupabase, *argv: str, resolve=_to("https://www.a.example/x?utm_id=1")):
        monkeypatch.setattr(script, "_client", lambda: db)
        monkeypatch.setattr(script, "resolve_share_link", resolve)
        monkeypatch.setattr(script, "PAUSE_SECONDS", 0)
        code = script.main(list(argv))
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    return _run


@pytest.mark.parametrize("argv", [(), ("--dry-run",)])
def test_nothing_is_written_in_dry_run(run, argv):
    db = _db(_stored("r1"))
    code, out = run(db, *argv)
    assert code == 0 and db.writes == []
    assert "would write 1" in out and "DRY RUN" in out
    assert "r1" in out and "a.example" in out


def test_apply_writes_the_link_and_the_title_and_never_the_key(run):
    db = _db(
        _stored("r1"),
        _stored("r2", title="A Site"),
        _stored("r3", url="https://other.example/share.google", title="other.example"),
    )
    code, out = run(db, "--apply")
    assert code == 0
    assert db.writes == [
        ("recipes", "r1", {"source_url": "https://www.a.example/x", "source_title": "a.example"}),
        ("recipes", "r2", {"source_url": "https://www.a.example/x"}),
    ]
    assert "wrote 2" in out
    assert "Secret Pie" not in out


def test_apply_leaves_and_names_an_unresolved_row(run):
    db = _db(_stored("r1"))
    code, out = run(db, "--apply", resolve=lambda url, *, base_language: url)
    assert code == 0 and db.writes == []
    assert "1 unresolved" in out and "r1" in out


@pytest.mark.parametrize("column, value", [("source_url", "https://mine.example/y"), ("source_title", "My Site")])
def test_a_row_changed_since_it_was_read_is_not_overwritten(run, column, value):
    db = _db(_stored("r1"))

    def resolve(url: str, *, base_language: str) -> str:
        db.tables["recipes"][0][column] = value
        return "https://a.example/x"

    code, out = run(db, "--apply", resolve=resolve)
    assert code == 0 and db.writes == []
    assert "changed meanwhile: r1" in out and "wrote 0" in out


def test_a_failed_write_is_named_and_fails_the_run(run):
    db = _db(_stored("r1"), _stored("r2"))
    db.fail_for = {"r1"}
    code, out = run(db, "--apply")
    assert code == 1
    assert [w[1] for w in db.writes] == ["r2"]
    assert "failed: r1 (XX000)" in out


def test_every_page_of_rows_is_read(run):
    db = _db(*[_stored(f"r{i:04}") for i in range(1203)])
    code, out = run(db)
    assert code == 0 and "would write 1203" in out


def test_the_real_resolvers_network_failure_is_named_without_the_address(run, monkeypatch):
    def refuse(*args: Any, **kwargs: Any):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(guarded_fetch.requests, "get", refuse)
    monkeypatch.setattr(guarded_fetch, "_resolves_to_public", lambda host: True)
    code, out = run(_db(_stored("r1")), resolve=guarded_fetch.resolve_share_link)
    assert code == 0
    assert "r1" in out and "ConnectionError" in out
    assert "abc123" not in out
