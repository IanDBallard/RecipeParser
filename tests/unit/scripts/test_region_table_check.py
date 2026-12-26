"""The food table check: what it lists, and the Decisions rubric with a scripted client. No network."""

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location("region_table_check", _ROOT / "scripts" / "region_table_check.py")
assert _SPEC is not None and _SPEC.loader is not None
check = importlib.util.module_from_spec(_SPEC)
sys.modules["region_table_check"] = check
_SPEC.loader.exec_module(check)

FIXTURE = _ROOT / "tests" / "fixtures" / "region" / "foods_fixture.yaml"
# The fixture's double cream GB cell, every other one confirmed.
DOUBLE_GB = "        status: confirmed\n        confirmed_by: fixture  # double GB\n        confirmed_on: 2026-12-23\n"


def _one_unconfirmed(tmp_path: Path) -> Path:
    text = FIXTURE.read_text(encoding="utf-8")
    assert DOUBLE_GB in text
    path = tmp_path / "foods.yaml"
    path.write_text(text.replace(DOUBLE_GB, "        status: unconfirmed\n", 1), encoding="utf-8")
    return path


class ScriptedClient:
    """Answers each question from ``answers`` by its concept and country, in the order asked; records requests."""

    def __init__(self, answers: dict[tuple[str, str], tuple[str, float]]) -> None:
        self.answers = answers
        self.requests: list[dict[str, Any]] = []

    def create(self, *, model: str, input: Any, questions: dict[str, Any], timeout: float | None = None) -> Any:  # noqa: A002
        self.requests.append({"model": model, "input": input, "questions": questions})
        out = {}
        for key, question in questions.items():
            found = next(((choice, confidence) for (concept, country), (choice, confidence) in self.answers.items()
                          if f"in {country} " in question["instructions"] and concept in question["instructions"]),
                         ("yes", 0.95))
            out[key] = {"choice": found[0], "confidence": found[1]}
        return {"answers": out}


def test_lists_the_unconfirmed_cell_and_exits_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    table = _one_unconfirmed(tmp_path)
    before = table.read_bytes()
    assert check.main(["--table", str(table)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "UNCONFIRMED cay:double-cream GB" in out
    assert [line for line in out if line.startswith("UNCONFIRMED")] == ["UNCONFIRMED cay:double-cream GB"]
    assert table.read_bytes() == before, "the check never writes the table"


def test_lists_unconfirmed_families_figures_and_evidence(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = FIXTURE.read_text(encoding="utf-8")
    text = text.replace("status: confirmed\n    confirmed_by: fixture\n    confirmed_on: 2026-12-23  # cream family",
                        "status: unconfirmed", 1)
    text = text.replace("status: confirmed\n        confirmed_by: fixture  # flour figure\n"
                        "        confirmed_on: 2026-12-23", "status: unconfirmed", 1)
    text = text.replace("status: confirmed\n    confirmed_by: fixture  # colour\n    confirmed_on: 2026-12-23",
                        "status: unconfirmed", 1)
    path = tmp_path / "foods.yaml"
    path.write_text(text, encoding="utf-8")
    assert check.main(["--table", str(path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "UNCONFIRMED family cream" in out
    assert "UNCONFIRMED figure wheat-flour.flour_cup_g" in out
    assert "UNCONFIRMED evidence \\bcolour\\b" in out


def test_names_a_concept_the_code_names_but_the_table_lacks(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = FIXTURE.read_text(encoding="utf-8")
    start = text.index("  cay:yeast-instant:\n")
    end = text.index("  cay:cilantro:\n")
    text = text[:start] + text[end:]
    text = text.replace("use: cay:yeast-instant", "use: cay:yeast-fresh")
    path = tmp_path / "foods.yaml"
    path.write_text(text, encoding="utf-8")
    assert check.main(["--table", str(path)]) == 0
    assert "MISSING cay:yeast-instant" in capsys.readouterr().out.splitlines()


def test_a_table_that_fails_to_load_exits_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "foods.yaml"
    path.write_text(FIXTURE.read_text(encoding="utf-8").replace("family: cream  # double", "family: dairy", 1),
                    encoding="utf-8")
    assert check.main(["--table", str(path)]) == 1
    assert "is not in families" in capsys.readouterr().err


def test_decide_prints_below_for_a_no_and_a_weak_yes(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    client = ScriptedClient({("Nitritpökelsalz", "DE"): ("no", 0.9), ("double cream", "IE"): ("yes", 0.3)})
    assert check.main(["--table", str(FIXTURE), "--decide"], client=client) == 0
    out = capsys.readouterr().out.splitlines()
    assert "BELOW cay:nitrite-curing-salt DE 0.90 no" in out
    assert "BELOW cay:double-cream IE 0.30 yes" in out
    assert not [line for line in out if line.startswith("BELOW") and " GB " in line]
    questions = [q for request in client.requests for q in request["questions"].values()]
    asked = [q["instructions"] for q in questions]
    assert "Is a cook in DE who buys 'Nitritpökelsalz' getting nitrite curing salt, with nitrite_pct 0.4–0.6 pct?" \
        in asked
    assert "Is a cook in US who buys 'heavy cream' getting heavy cream, with fat_pct 36 pct?" in asked
    assert all(set(q["criteria"]) == {"yes", "no"} for q in questions)
    # A country entry that sells nothing (US double cream: sold false) is not asked about.
    assert not [text for text in asked if "in US who buys 'double cream'" in text]


class UnofferedOnce(ScriptedClient):
    """The first request is answered with a choice no question offered."""

    def create(self, **kwargs: Any) -> Any:
        reply = super().create(**kwargs)
        if len(self.requests) == 1:
            for answer in reply["answers"].values():
                answer["choice"] = "maybe"
        return reply


def test_an_unoffered_answer_leaves_its_batch_unanswered_and_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "_BATCH", 2)
    table = check.load_table(FIXTURE)
    client = UnofferedOnce({})
    lines = list(check.decide(table, client))
    first = list(client.requests[0]["questions"].values())
    assert len(client.requests) > 1
    assert len(lines) == len(first) == 2
    for line, asked in zip(lines, first):
        word, concept_id, country = line.split()
        assert word == "UNANSWERED"
        assert f"in {country} " in asked["instructions"]
        assert f"getting {table.concept(concept_id).label}" in asked["instructions"]


def test_decide_without_a_key_refuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert check.main(["--table", str(FIXTURE), "--decide"]) == 2
    assert "GEMINI_API_KEY" in capsys.readouterr().err


def test_lists_every_cure_2_cell_of_the_packaged_table(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main([]) == 0
    listed = [line for line in capsys.readouterr().out.splitlines() if line.startswith("UNCONFIRMED cay:cure-2 ")]
    assert sorted(line.split()[-1] for line in listed) == sorted(
        ["US", "CA", "DE", "AT", "FR", "IT", "ES", "NL", "BE", "IE"])
