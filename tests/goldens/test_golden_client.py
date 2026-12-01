"""Unit tests for the GoldenClient keying rules (spec §5.2)."""
from __future__ import annotations

import hashlib
import json
import warnings
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from google.genai import errors as genai_errors

from recipeparser import gemini
from recipeparser.core.stored_facts import StoredLine, ask_lines
from recipeparser.models import RecipeExtraction
from tests.goldens import golden_client as gc
from tests.goldens.golden_client import GoldenClient, MissingRecordingError


def _sent_prompt(monkeypatch, call) -> object:
    """Run *call* against a client that captures contents and returns nothing useful."""
    seen = {}

    class _Models:
        def generate_content(self, *, model, contents, config):
            seen["contents"] = contents
            raise RuntimeError("stop here — we only wanted the prompt")

    class _Client:
        models = _Models()

    monkeypatch.setattr(gemini.time, "sleep", lambda *_: None)
    try:
        call(_Client())
    except Exception:
        pass
    return seen["contents"]


class TestSniffStage:
    def test_book_extract_prompt_sniffs_as_extract(self, monkeypatch):
        contents = _sent_prompt(
            monkeypatch, lambda c: gemini.extract_recipes("BAKER'S % table inside", c)
        )
        assert gc.sniff_stage(contents) == "extract"

    def test_plain_text_extract_prompt_sniffs_as_extract(self, monkeypatch):
        contents = _sent_prompt(
            monkeypatch, lambda c: gemini.extract_recipe_from_text("a recipe", c)
        )
        assert gc.sniff_stage(contents) == "extract"

    def test_refine_prompt_sniffs_as_refine(self, monkeypatch):
        raw = RecipeExtraction(name="X", ingredients=["1 cup flour"], directions=["Mix."])
        contents = _sent_prompt(
            monkeypatch,
            lambda c: gemini.refine_recipe_for_cayenne(raw, c),
        )
        assert gc.sniff_stage(contents) == "refine"

    def test_the_facts_ask_sniffs_as_facts_and_is_keyed_by_its_lines(self, monkeypatch):
        contents = _sent_prompt(
            monkeypatch, lambda c: ask_lines([StoredLine(0, "1 cup flour", "cup", 1.0)], c)
        )
        assert gc.sniff_stage(contents) == "facts"
        body = gc.prompt_body(contents, "facts")
        assert body == gc.prompt_body(contents, "refine")  # the packed lines, whatever the rules say
        assert "ingredients=['1 cup flour']" in body and "measure_food" not in body

    @pytest.mark.parametrize("field", ["name", "ingredients", "directions"])
    def test_a_recipe_that_quotes_the_measure_rules_is_still_refines(self, monkeypatch, field):
        quoted = {"name": "X", "ingredients": ["1 cup flour"], "directions": ["Mix."]}
        text = "\n\n6. MEASURES:\n" + gemini._MEASURE_RULES
        quoted[field] = text if field == "name" else [text]
        contents = _sent_prompt(
            monkeypatch, lambda c: gemini.refine_recipe_for_cayenne(RecipeExtraction(**quoted), c)
        )
        assert gc.sniff_stage(contents) == "refine"

    def test_the_marker_is_the_heading_the_prompt_writes(self):
        raw = RecipeExtraction(name="X", ingredients=["1 cup flour"], directions=["Mix."])
        assert gc.FACTS_HEADING in gemini.build_refine_prompt(raw, "a.b", measures=True).split("RAW RECIPE:")[0]
        assert gc.FACTS_HEADING not in gemini.build_refine_prompt(raw, "a.b")

    def test_table_prompt_sniffs_as_table(self, monkeypatch):
        contents = _sent_prompt(
            monkeypatch, lambda c: gemini.normalise_baker_table("Flour 500g 100%", c)
        )
        assert gc.sniff_stage(contents) == "table"

    def test_connectivity_prompt_sniffs_as_connectivity(self, monkeypatch):
        contents = _sent_prompt(monkeypatch, lambda c: gemini.verify_connectivity(c))
        assert gc.sniff_stage(contents) == "connectivity"

    def test_vision_prompt_sniffs_as_vision(self):
        contents = [object(), "You are an OCR assistant. The image is a page from a recipe document."]
        assert gc.sniff_stage(contents) == "vision"

    def test_sniffs_classify(self):
        from recipeparser.shopping import ClassifyIngredient, build_classify_prompt

        prompt = build_classify_prompt(
            [ClassifyIngredient(key="k", text="1 onion", name="onion")], ["onion"]
        )
        assert gc.sniff_stage(prompt) == "classify"
        # The body starts at the KNOWN FOODS list, so a recording is keyed to its
        # inputs and the instruction text above the marker can change freely.
        body = gc.prompt_body(prompt, "classify")
        assert body.lstrip().startswith('["onion"]')
        assert '"1 onion"' in body

    def test_sniffs_categorize(self):
        from recipeparser.gemini import build_categorize_batch_prompt

        prompt = build_categorize_batch_prompt(
            [{"id": "r1", "title": "Potato Gnocchi", "ingredient_lines": ["2 eggs"], "direction_steps": []}],
            {"Protein": ["Egg"]},
        )
        assert gc.sniff_stage(prompt) == "categorize"
        # Keyed by the recipes: the rules above the marker can change freely.
        body = gc.prompt_body(prompt, "categorize")
        assert body.lstrip().startswith("RECIPE ID: r1")

    def test_an_unrecognised_prompt_fails_loudly(self):
        with pytest.raises(gc.UnknownPromptError):
            gc.sniff_stage("Write me a poem about soup.")


class TestPromptBody:
    def test_extract_body_is_the_chunk_text_only(self, monkeypatch):
        contents = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        assert gc.prompt_body(contents, "extract").strip() == "MY CHUNK"

    def test_table_body_is_the_chunk_text_only(self, monkeypatch):
        contents = _sent_prompt(monkeypatch, lambda c: gemini.normalise_baker_table("MY TABLE", c))
        assert gc.prompt_body(contents, "table").strip() == "MY TABLE"

    def test_refine_body_is_the_raw_recipe_repr(self, monkeypatch):
        raw = RecipeExtraction(name="X", ingredients=["1 cup flour"], directions=["Mix."])
        contents = _sent_prompt(
            monkeypatch, lambda c: gemini.refine_recipe_for_cayenne(raw, c)
        )
        assert gc.prompt_body(contents, "refine").strip() == str(raw)

    def test_stages_without_a_marker_use_the_whole_prompt(self):
        assert gc.prompt_body("Reply with the single word OK.", "connectivity") == (
            "Reply with the single word OK."
        )


class TestKeys:
    def test_body_sha8_is_eight_stable_hex_digits(self):
        first = gc.body_sha8("some chunk")
        assert first == gc.body_sha8("some chunk")
        assert len(first) == 8 and all(ch in "0123456789abcdef" for ch in first)

    def test_different_bodies_key_differently(self):
        assert gc.body_sha8("chunk a") != gc.body_sha8("chunk b")

    def test_record_key_pairs_the_directory_with_a_zero_padded_filename(self):
        directory, filename = gc.record_key("extract", "chunk", 0)
        assert directory == gc.body_sha8("chunk")
        assert filename == "extract-00.json"

    def test_the_parse_retry_lands_on_the_next_ordinal(self):
        assert gc.record_key("extract", "chunk", 1)[1] == "extract-01.json"


def _prompt_sha256(prompt) -> str:
    """The full prompt_sha256 GoldenClient._generate compares against on replay.

    Matches ``hashlib.sha256(text_part(contents)...)`` in golden_client.py exactly
    (the whole prompt, not the body substring ``body_sha8`` hashes), so recordings
    written with this value replay without triggering the drift warning.
    """
    return hashlib.sha256(gc.text_part(prompt).encode("utf-8")).hexdigest()


def _write_recording(root, fixture, stage, body, ordinal, response_text, sha=None):
    directory, filename = gc.record_key(stage, body, ordinal)
    target = root / fixture / directory
    target.mkdir(parents=True, exist_ok=True)
    target.joinpath(filename).write_text(
        json.dumps(
            {
                "stage": stage,
                "ordinal": ordinal,
                "model": "gemini-2.5-flash",
                "config": {"response_mime_type": "application/json"},
                "prompt_sha256": sha or "0" * 64,
                "response_text": response_text,
            }
        ),
        encoding="utf-8",
    )


class TestReplay:
    def test_it_serves_the_recorded_reply(self, tmp_path, monkeypatch):
        prompt = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        body = gc.prompt_body(prompt, "extract")
        sha = _prompt_sha256(prompt)
        _write_recording(tmp_path, "f.epub", "extract", body, 0, '{"recipes": []}', sha=sha)

        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        response = client.models.generate_content(
            model="gemini-2.5-flash", contents=prompt, config={}
        )
        assert response.text == '{"recipes": []}'

    def test_a_second_call_for_one_body_serves_the_next_ordinal(self, tmp_path, monkeypatch):
        prompt = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        body = gc.prompt_body(prompt, "extract")
        sha = _prompt_sha256(prompt)
        _write_recording(tmp_path, "f.epub", "extract", body, 0, "truncated {", sha=sha)
        _write_recording(tmp_path, "f.epub", "extract", body, 1, '{"recipes": []}', sha=sha)

        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        first = client.models.generate_content(model="m", contents=prompt, config={})
        second = client.models.generate_content(model="m", contents=prompt, config={})
        assert first.text == "truncated {"
        assert second.text == '{"recipes": []}'

    def test_a_missing_recording_names_the_path_it_wanted(self, tmp_path, monkeypatch):
        prompt = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        with pytest.raises(MissingRecordingError) as excinfo:
            client.models.generate_content(model="m", contents=prompt, config={})
        assert "extract-00.json" in str(excinfo.value)

    def test_a_prompt_hash_mismatch_warns_but_still_serves(self, tmp_path, monkeypatch):
        prompt = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        body = gc.prompt_body(prompt, "extract")
        _write_recording(tmp_path, "f.epub", "extract", body, 0, "ok", sha="f" * 64)

        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            response = client.models.generate_content(model="m", contents=prompt, config={})
        assert response.text == "ok"
        assert any("prompt_sha256" in str(w.message) for w in caught)

    def test_the_parse_retry_replays_end_to_end(self, tmp_path, monkeypatch):
        prompt = _sent_prompt(monkeypatch, lambda c: gemini.extract_recipes("MY CHUNK", c))
        body = gc.prompt_body(prompt, "extract")
        sha = _prompt_sha256(prompt)
        _write_recording(tmp_path, "f.epub", "extract", body, 0, "{ truncated", sha=sha)
        _write_recording(
            tmp_path, "f.epub", "extract", body, 1,
            '{"recipes": [{"name": "Scones", "ingredients": ["1 cup flour"], "directions": ["Bake."]}]}',
            sha=sha,
        )
        monkeypatch.setattr(gemini.time, "sleep", lambda *_: None)

        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        result = gemini.extract_recipes("MY CHUNK", client)
        assert [r.name for r in result.recipes] == ["Scones"]


class TestEmbeddings:
    def test_it_returns_a_deterministic_1536_vector(self, tmp_path):
        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        first = client.models.embed_content(model="m", contents="soup", config=None)
        second = client.models.embed_content(model="m", contents="soup", config=None)
        assert len(first.embeddings[0].values) == 1536
        assert first.embeddings[0].values == second.embeddings[0].values

    def test_different_text_gives_a_different_vector(self, tmp_path):
        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        soup = client.models.embed_content(model="m", contents="soup", config=None)
        cake = client.models.embed_content(model="m", contents="cake", config=None)
        assert soup.embeddings[0].values != cake.embeddings[0].values

    def test_it_never_touches_the_recordings(self, tmp_path):
        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        client.models.embed_content(model="m", contents="soup", config=None)
        assert not (tmp_path / "f.epub").exists()


class TestRecordOrdinalAllocation:
    """Regression test for the gutenberg-multi.epub incident (Task 8).

    ``_call_with_retry`` retries a transient server error on the very same
    client. If GoldenClient allocated an ordinal before attempting the real
    call, the failed attempt burned ordinal 0 and the eventual successful
    reply landed at ordinal 1 -- but a replay client's ordinal counter always
    starts at 0, so it could never find that reply. The fix allocates the
    ordinal only after a real response comes back.
    """

    def test_a_retried_call_still_writes_ordinal_zero(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gemini.time, "sleep", lambda *_: None)
        prompt = gemini.build_extract_prompt("MY CHUNK")

        # record=False at construction time sidesteps the real-API-key guard;
        # flipping the flag and injecting a fake "_real" afterwards recreates
        # exactly the record-mode state _generate() branches on, with no network.
        client = GoldenClient(fixture_id="f.epub", root=tmp_path)
        client.record = True
        transient = genai_errors.ServerError(
            504, {"message": "504 error", "status": "DEADLINE_EXCEEDED"}
        )
        ok_response = SimpleNamespace(text='{"recipes": []}')
        client._real = MagicMock()
        client._real.models.generate_content.side_effect = [transient, ok_response]

        result = gemini._call_with_retry(client, model="m", contents=prompt, config={})

        assert result.text == '{"recipes": []}'
        assert client._real.models.generate_content.call_count == 2
        body = gc.prompt_body(prompt, "extract")
        directory, _ = gc.record_key("extract", body, 0)
        fixture_dir = tmp_path / "f.epub" / directory
        assert (fixture_dir / "extract-00.json").exists()
        assert not (fixture_dir / "extract-01.json").exists()


class TestRecordModeGuard:
    def test_the_dummy_key_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.setenv("GOOGLE_API_KEY", "dummy-key-for-tests")
        with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
            GoldenClient(fixture_id="f.epub", root=tmp_path, record=True)

    def test_an_absent_key_is_refused(self, tmp_path, monkeypatch):
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
            GoldenClient(fixture_id="f.epub", root=tmp_path, record=True)


def test_the_fixture_hands_back_a_replay_client(golden_client, tmp_path):
    client = golden_client("dual-units.epub")
    assert client.fixture_id == "dual-units.epub"
    assert client.record is False
