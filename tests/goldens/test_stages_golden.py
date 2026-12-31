"""Stage replay goldens (spec §6.2).

Real recorded Gemini replies through the real parse path, offline.  Re-record
with `pytest tests/goldens --record-gemini` and commit the prompt, the
recordings and the resulting snapshot changes together.
"""
from __future__ import annotations

from typing import Dict, Set

import pytest
from syrupy.assertion import SnapshotAssertion

from recipeparser import gemini
from recipeparser.core.chunk_recipes import chunk_recipes
from recipeparser.core.convention import DEFAULT_BASE_LANGUAGE, Convention
from recipeparser.core.language import ChunkLanguage
from recipeparser.core.measure_facts import due, due_dicts, dump_lines, fill_dicts
from recipeparser.core.measure_words import normalise_food, writes_measure
from recipeparser.core.models import InputType
from recipeparser.core.numbers import written_measures
from recipeparser.core.stages.extract import extract
from recipeparser.core.stages.refine import refine
from recipeparser.core.stored_facts import BATCH, StoredLine, ask_lines
from recipeparser.core.unit_kinds import kind
from recipeparser.io.readers.epub import EpubReader
from recipeparser.io.readers.paprika import PaprikaReader
from recipeparser.io.readers.pdf import PdfReader, extract_text_from_pdf
from recipeparser.models import MEASURE_FIELDS
from tests.goldens.paths import corpus_path

_BASE = Convention(DEFAULT_BASE_LANGUAGE, None)

#: Every fixture that reaches the extract/refine path, and how its
#: chunks are produced.  scanned.pdf is absent: it never gets past preflight,
#: so its Gemini coverage is the vision test below.
STAGE_FIXTURES = (
    "gutenberg-multi.epub",
    "dual-units.epub",
    "phases-bakers.epub",
    "text-pages.pdf",
    "legacy-photo.paprikarecipes",
    "au-measures.paprikarecipes",
    "imperial-measures.paprikarecipes",
    "counted-sizes.paprikarecipes",
)


def _chunks_for(fixture: str, monkeypatch):
    if fixture.endswith(".epub"):
        return EpubReader().read(str(corpus_path(fixture)))
    if fixture.endswith(".pdf"):
        return PdfReader().read(str(corpus_path(fixture)))
    if fixture.endswith(".paprikarecipes"):
        return PaprikaReader().read(str(corpus_path(fixture)))
    raise AssertionError(f"no reader for {fixture}")


def _extracted(chunk, client):
    """The recipes the pipeline takes from a chunk: one of overlapping parts gives only its own, an index none."""
    said = ChunkLanguage(DEFAULT_BASE_LANGUAGE, None)
    return chunk_recipes(chunk, said, DEFAULT_BASE_LANGUAGE, client=client, limiter=None).recipes


def _refined(fixture: str, client, monkeypatch):
    """Every recipe of a fixture that needs no table normalisation, through EXTRACT and REFINE."""
    return [
        refine(raw=raw, client=client, conv=_BASE)
        for chunk in _chunks_for(fixture, monkeypatch)
        for raw in extract(
            chunk_text=chunk.text,
            client=client,
            plain_text_mode=chunk.input_type == InputType.PAPRIKA_LEGACY, conv=_BASE,
        ).recipes
    ]


#: How many entries per fixture the stage snapshot records in full. Every
#: entry is still executed and structurally asserted; this caps only the
#: byte-for-byte detail, so the .ambr stays small enough that a reviewer
#: actually reads its diff.
_SNAPSHOT_DETAIL_CAP = 6

#: Recipes known to refine to no ingredients on the recorded model, by fixture.
#: Empty since 9.60.3: on gemini-3.1-flash-lite "Beets" (a prose-only Apicius
#: recipe whose sentence extract put in one ingredient line) and "TO PREVENT
#: BIRDS FROM SPOILING" (a keeping tip, not a recipe) were here until the book
#: extract prompt was told to list a prose recipe's foods and to skip tips.
#: A real model weakness may be named here so every other entry stays asserted;
#: re-recording should shrink this set, never grow it unreviewed.
_KNOWN_EMPTY_REFINES: Dict[str, Set[str]] = {}


@pytest.fixture(autouse=True)
def _no_retry_sleeps(monkeypatch):
    """A recorded parse retry must not cost a real second of wall clock."""
    monkeypatch.setattr(gemini.time, "sleep", lambda *_: None)


@pytest.mark.parametrize("fixture", STAGE_FIXTURES)
# Narrow, message-matched ignores for ebooklib's own noise only (same marks
# test_readers_golden.py::test_epub_reader_golden uses) -- not
# ``ignore::UserWarning`` wholesale, which would also swallow the
# ``prompt_sha256 mismatch`` UserWarning golden_client.py raises on purpose.
@pytest.mark.filterwarnings(
    "ignore:In the future version we will turn default option ignore_ncx:UserWarning"
)
@pytest.mark.filterwarnings(
    "ignore:This search incorrectly ignores the root element, "
    "and will be fixed in a future version.:FutureWarning"
)
# The refine prompt gained a phase-preservation rule (see
# gemini.build_refine_prompt). Only phases-bakers.epub was re-recorded against
# it — that is the fixture the rule exists for, and re-recording the other 517
# refine replies would have cost 517 paid API calls to obtain replies whose
# content the rule does not change. Those recordings therefore no longer match
# their prompt's sha256. Replay is unaffected: recordings key off the prompt
# BODY (the raw recipe), which the rule does not touch. Scoped to refine-NN by
# filename so extract/table/vision drift still warns.
@pytest.mark.filterwarnings(
    r"ignore:prompt_sha256 mismatch for .*refine-\d+\.json:UserWarning"
)
def test_stage_golden(fixture, golden_client, snapshot: SnapshotAssertion, monkeypatch):
    client = golden_client(fixture)
    chunks = _chunks_for(fixture, monkeypatch)

    rendered = []
    for chunk in chunks:
        for raw in _extracted(chunk, client):
            refined = refine(
                raw=raw,
                client=client, conv=_BASE,
            )
            rendered.append(
                {
                    "raw": raw.model_dump(),
                    "refined": refined.model_dump(),
                }
            )

    # Every entry is checked structurally, whatever the fixture's size: a tag
    # outside the axes or a recipe that refined to nothing is a real defect
    # wherever it appears, and these assertions are what keep the entries
    # beyond the detail cap honestly covered rather than merely executed.
    known_empty = _KNOWN_EMPTY_REFINES.get(fixture, set())
    empty = {e["raw"]["name"] for e in rendered if not e["refined"]["structured_ingredients"]}
    assert empty <= known_empty, f"refined to no ingredients: {sorted(empty - known_empty)}"
    assert known_empty <= empty, (
        f"now refine to ingredients; drop from _KNOWN_EMPTY_REFINES: {sorted(known_empty - empty)}"
    )
    for entry in rendered:
        # REFINE asks for no tags since F-246; the TAG stage has its own goldens.
        assert entry["refined"]["grid_categories"] == {}, f"{entry['raw']['name']!r} carried tags out of REFINE"

    # The snapshot carries every recipe's name but only the first few in full.
    #
    # gutenberg-multi.epub is a whole cookbook: snapshotting all 503 refined
    # recipes produced a 72,401-line .ambr whose 97% majority was that one
    # fixture. A snapshot nobody can read the diff of guards less than it
    # appears to — any refine change produced thousands of changed lines, so
    # the realistic response was --snapshot-update without inspection.
    #
    # names[] still fails on a recipe appearing, vanishing or being renamed
    # anywhere in the book; the structural assertions above still cover every
    # entry; and detail[] keeps a readable sample of the full shape. All 503
    # recordings are still replayed through the real parse path either way.
    assert {
        "recipe_count": len(rendered),
        "names": [entry["raw"]["name"] for entry in rendered],
        "detail": rendered[:_SNAPSHOT_DETAIL_CAP],
    } == snapshot


def test_vision_ocr_golden(golden_client, snapshot: SnapshotAssertion):
    """The scanned fixture's only path through Gemini."""
    client = golden_client("scanned.pdf")
    text = extract_text_from_pdf(str(corpus_path("scanned.pdf")), client)
    assert text == snapshot


@pytest.mark.filterwarnings(
    "ignore:In the future version we will turn default option ignore_ncx:UserWarning"
)
@pytest.mark.filterwarnings(
    "ignore:This search incorrectly ignores the root element, "
    "and will be fixed in a future version.:FutureWarning"
)
def test_the_bakers_table_is_normalised_before_extraction(golden_client):
    """phases-bakers is in the corpus for this branch; assert it actually fires."""
    client = golden_client("phases-bakers.epub")
    chunks = EpubReader().read(str(corpus_path("phases-bakers.epub")))
    triggering = [c for c in chunks if gemini.needs_table_normalisation(c.text)]
    assert triggering, "phases-bakers.epub no longer triggers needs_table_normalisation"
    normalised = gemini.normalise_baker_table(triggering[0].text, client)
    assert normalised != triggering[0].text


@pytest.mark.filterwarnings(
    "ignore:In the future version we will turn default option ignore_ncx:UserWarning"
)
@pytest.mark.filterwarnings(
    "ignore:This search incorrectly ignores the root element, "
    "and will be fixed in a future version.:FutureWarning"
)
# The refine prompt gained a phase-preservation rule (see
# gemini.build_refine_prompt). Only phases-bakers.epub was re-recorded against
# it — that is the fixture the rule exists for, and re-recording the other 517
# refine replies would have cost 517 paid API calls to obtain replies whose
# content the rule does not change. Those recordings therefore no longer match
# their prompt's sha256. Replay is unaffected: recordings key off the prompt
# BODY (the raw recipe), which the rule does not touch. Scoped to refine-NN by
# filename so extract/table/vision drift still warns.
@pytest.mark.filterwarnings(
    r"ignore:prompt_sha256 mismatch for .*refine-\d+\.json:UserWarning"
)
def test_refine_carries_no_tags_even_from_a_recording_that_has_them(golden_client, monkeypatch):
    """F-246: REFINE asks for no tags, and drops any a reply carries.

    These recordings predate the change and still hold grid_categories, so they
    prove the drop: the TAG stage, not REFINE, is the only source of tags.
    """
    client = golden_client("dual-units.epub")
    for chunk in EpubReader().read(str(corpus_path("dual-units.epub"))):
        for raw in extract(chunk_text=chunk.text, client=client, conv=_BASE).recipes:
            assert refine(raw=raw, client=client, conv=_BASE).grid_categories == {}


@pytest.mark.filterwarnings(
    "ignore:In the future version we will turn default option ignore_ncx:UserWarning"
)
@pytest.mark.filterwarnings(
    "ignore:This search incorrectly ignores the root element, "
    "and will be fixed in a future version.:FutureWarning"
)
def test_refine_keeps_the_phase_headings_extraction_produced(golden_client):
    """A multi-phase recipe must still read as phases after refinement.

    gemini's extract prompt is explicit — "Do NOT flatten, merge, or skip any
    phase" — and the recorded extract reply honours it, emitting bold "Phase 1"
    / "Phase 2" heading entries. build_refine_prompt carried no such rule, so
    the refined output dropped those headings: the ingredients and their order
    survived, but a reader lost the grouping that makes an overnight levain
    legible as two separate sessions.

    phases-bakers.epub exists in the corpus for exactly this branch.
    """
    client = golden_client("phases-bakers.epub")
    chunks = EpubReader().read(str(corpus_path("phases-bakers.epub")))

    phase_markers = []
    phase_kinds: set = set()
    for chunk in chunks:
        text = chunk.text
        if gemini.needs_table_normalisation(text):
            text = gemini.normalise_baker_table(text, client)
        for raw in extract(chunk_text=text, client=client, plain_text_mode=False, conv=_BASE).recipes:
            if not any("phase" in item.lower() for item in raw.ingredients + raw.directions):
                continue  # not the multi-phase recipe
            refined = refine(
                raw=raw,
                client=client, conv=_BASE,
            )
            lines = [i.fallback_string for i in refined.structured_ingredients]
            lines += [d.text for d in refined.tokenized_directions]
            phase_markers = [line for line in lines if "phase" in line.lower()]
            headings = [i for i in refined.structured_ingredients if "phase" in i.fallback_string.lower()]
            phase_kinds = {i.kind for i in headings}

    assert phase_markers, (
        "the refined recipe kept no phase heading at all — extraction produced "
        "them and refinement dropped them"
    )
    assert phase_kinds == {"heading"}, f"phase lines must be headings, got {phase_kinds}"


def test_an_australian_recipe_is_detected_as_au_on_its_own_evidence(golden_client, monkeypatch):
    """au-measures carries no host and no notes: only its lines can name the system.

    "1 tbsp (20 ml)" is the Australian tablespoon, which the refine prompt names
    as AU evidence; refine's own check drops any detection whose evidence is not
    a quote from the recipe, so the assertion on the text here is the same rule
    seen from the outside.
    """
    fixture = "au-measures.paprikarecipes"
    client = golden_client(fixture)
    chunks = _chunks_for(fixture, monkeypatch)
    assert len(chunks) == 1

    raws = extract(
        chunk_text=chunks[0].text,
        client=client,
        plain_text_mode=chunks[0].input_type == InputType.PAPRIKA_LEGACY, conv=_BASE,
    ).recipes
    assert [raw.name for raw in raws] == ["Lamington Slice"]

    refined = refine(raw=raws[0], client=client, conv=_BASE)

    assert refined.source_uom_system_detected == "AU"
    assert refined.source_uom_system_evidence
    assert refined.source_uom_system_evidence in chunks[0].text


def test_an_imperial_recipe_is_stored_as_written_and_detected_as_imperial(golden_client, monkeypatch):
    """imperial-measures (imperial measures spec, Testing): every line verbatim, Imperial detected
    from the recipe's own words, conversions in g or ml, and every unit word one Cayenne parses."""
    from tests.goldens.cayenne_units import known_unit_words, normalise

    fixture = "imperial-measures.paprikarecipes"
    client = golden_client(fixture)
    chunks = _chunks_for(fixture, monkeypatch)
    assert len(chunks) == 1

    raws = extract(
        chunk_text=chunks[0].text,
        client=client,
        plain_text_mode=chunks[0].input_type == InputType.PAPRIKA_LEGACY, conv=_BASE,
    ).recipes
    assert [raw.name for raw in raws] == ["Imperial Measures"]
    assert raws[0].ingredients == [
        "1/2 pint milk", "1 lb plain flour", "2 oz butter", "1 fl oz brandy", "1 gill cream",
        "1 dessertspoon caster sugar", "1 teacup stock", "1 breakfast cup breadcrumbs",
        "1 stone potatoes", "2 drams saffron",
    ]

    refined = refine(raw=raws[0], client=client, conv=_BASE)

    assert refined.source_uom_system_detected == "Imperial"
    assert refined.source_uom_system_evidence
    assert refined.source_uom_system_evidence in chunks[0].text
    # D3: each line writes one measure, so none has a second. The recorded reply's AI pairs (1 lb -> 454 g)
    # are read past (measure facts step 5).
    for ing in refined.structured_ingredients:
        assert (ing.also_amount, ing.also_unit) == (None, None), ing
    # Review Focus 5: an unknown unit word would be shown verbatim in Cayenne and never converted.
    known = known_unit_words()
    unknown = [ing.unit for ing in refined.structured_ingredients if ing.unit and normalise(ing.unit) not in known]
    assert unknown == [], f"REFINE wrote unit words Cayenne does not parse: {unknown}"


def test_refine_wraps_every_temperature_in_a_temp_token(golden_client, monkeypatch):
    """oven-temperatures (oven temperatures design D3-D5): each temperature is one token, the value
    is what the writer meant, the core temperature is not an oven setting, and no word changes."""
    from recipeparser.core.fat_tokens import TOKEN_RE, is_temp_id, parse_temp_value, strip_fat_tokens

    fixture = "oven-temperatures.paprikarecipes"
    client = golden_client(fixture)
    chunks = _chunks_for(fixture, monkeypatch)
    raws = extract(chunk_text=chunks[0].text, client=client,
                   plain_text_mode=chunks[0].input_type == InputType.PAPRIKA_LEGACY, conv=_BASE).recipes
    refined = refine(raw=raws[0], client=client, conv=_BASE)

    temps = {m.group(2): parse_temp_value(m.group(1)[len("temp:"):])
             for d in refined.tokenized_directions for m in TOKEN_RE.finditer(d.text) if is_temp_id(m.group(1))}
    assert temps["220°C/200°C fan/gas mark 7"] == (("C", 220.0), ("C", 200.0), True, False, None)
    assert temps["180"] == (("C", 180.0), None, True, False, None)
    assert temps.get("moderate oven") == (("C", 180.0), None, True, False, None)
    # The pork's doneness check: not an oven setting, and since the 9.62.0 recording marked core, as the
    # prompt's ",core" rule asks.
    assert temps["63°C"] == (("C", 63.0), None, False, True, None)
    assert [strip_fat_tokens(d.text) for d in refined.tokenized_directions] == raws[0].directions


# ---------------------------------------------------------------------------
# The second measure and the facts ask (Cayenne's measure facts design, 2026-11-29)
# ---------------------------------------------------------------------------

#: The fixtures whose lines are asked: REFINE's recorded reply, then the facts ask's, one for each recipe.
FACTS_FIXTURES = ("dual-units.epub", "imperial-measures.paprikarecipes", "counted-sizes.paprikarecipes")
MEASURED_FIXTURES = (*FACTS_FIXTURES, "au-measures.paprikarecipes")


def _old_refine_replies(test):
    """The marks of a test that reads recordings older than the prompt, as test_stage_golden's comments say."""
    for text in (
        "ignore:In the future version we will turn default option ignore_ncx:UserWarning",
        "ignore:This search incorrectly ignores the root element, "
        "and will be fixed in a future version.:FutureWarning",
        r"ignore:prompt_sha256 mismatch for .*refine-\d+\.json:UserWarning",
    ):
        test = pytest.mark.filterwarnings(text)(test)
    return test


def _asked(fixture: str, client, monkeypatch):
    """Each recipe's stored lines as REFINE leaves them, and as the facts worker's code fills them."""
    out = []
    for refined in _refined(fixture, client, monkeypatch):
        stored = dump_lines(refined.structured_ingredients)
        lines = [StoredLine(i, x.fallback_string, x.unit, x.amount) for i, x in due_dicts(stored).items()]
        assert 0 < len(lines) <= BATCH, "a recipe is one recorded call"
        filled = fill_dicts(stored, ask_lines(lines, client), _BASE)
        out.append((refined.title, stored, filled))
    return out


def _facts(line):
    return {name: line[name] for name in MEASURE_FIELDS}


@pytest.mark.parametrize("fixture", MEASURED_FIXTURES)
@_old_refine_replies
def test_refine_stores_no_ai_fact_and_queues_the_recipe(fixture, golden_client, monkeypatch):
    for refined in _refined(fixture, golden_client(fixture), monkeypatch):
        assert due(refined.structured_ingredients)
        for line in refined.structured_ingredients:
            assert (line.g_per_ml, line.g_each, line.measure_food, line.measure_form) == (None,) * 4, line


@pytest.mark.parametrize("fixture", MEASURED_FIXTURES)
@_old_refine_replies
def test_the_second_measure_is_the_writers_and_never_the_ais(fixture, golden_client, monkeypatch):
    lines = [i for r in _refined(fixture, golden_client(fixture), monkeypatch) for i in r.structured_ingredients]
    assert lines
    for line in lines:
        if len(written_measures(line.fallback_string, _BASE)) < 2:
            assert (line.also_amount, line.also_unit, line.also_each) == (None, None, None), line
        else:
            assert writes_measure(line.fallback_string, line.also_amount, line.also_unit, _BASE), line


@_old_refine_replies
def test_a_bracketed_measure_is_the_second_measure(golden_client, monkeypatch):
    fixture = "au-measures.paprikarecipes"
    [refined] = _refined(fixture, golden_client(fixture), monkeypatch)
    assert {i.fallback_string: (i.also_amount, i.also_unit, i.also_each) for i in refined.structured_ingredients} == {
        "2 cups (250 ml) self-raising flour": (250.0, "ml", None),
        "1 tbsp (20 ml) caster sugar": (20.0, "ml", None),
        "1/2 cup (125 ml) milk": (125.0, "ml", None),
        "60 g butter, melted": (None, None, None),
    }


@pytest.mark.parametrize("fixture", FACTS_FIXTURES)
@_old_refine_replies
# The facts ask's recordings are of the prompt that was scored: one that has drifted is recorded again.
@pytest.mark.filterwarnings(r"error:prompt_sha256 mismatch for .*facts-\d+\.json:UserWarning")
def test_what_the_facts_ask_stores(fixture, golden_client, snapshot: SnapshotAssertion, monkeypatch):
    """Each line's facts as stored, the model's figures with them; every other key is as REFINE left it."""
    asked = _asked(fixture, golden_client(fixture), monkeypatch)
    for _, stored, filled in asked:
        assert due_dicts(filled) == {}
        for before, after in zip(stored, filled, strict=True):
            changed = {k for k in after if after[k] != before[k]}
            assert changed <= set(MEASURE_FIELDS) and all(before[k] is None for k in changed), after
    assert {title: {x["fallback_string"]: _facts(x) for x in filled} for title, _, filled in asked} == snapshot


@pytest.mark.parametrize("fixture", FACTS_FIXTURES)
@_old_refine_replies
def test_each_line_holds_the_facts_its_kind_can_hold(fixture, golden_client, monkeypatch):
    """The model's figures are its own (the snapshot holds them); what must hold is which fact a line has,
    and that its food is named in the line's own words."""
    for _, _, filled in _asked(fixture, golden_client(fixture), monkeypatch):
        for line in filled:
            if kind(line["unit"]) is None:
                assert line["g_each"] is not None and line["g_per_ml"] is None, line
            else:
                assert line["g_per_ml"] is not None, line
                assert line["g_each"] is None and line["also_each"] is None, line
            assert line["measure_food"] and line["measure_food"] in normalise_food(line["fallback_string"]), line


@_old_refine_replies
def test_a_bracketed_size_on_a_counted_line_is_each_items(golden_client, monkeypatch):
    """counted-sizes: the words settle the size, whatever REFINE's reply or the facts ask's made of it. The
    recorded REFINE reply marks totals of its own (800 g, 2268 g, 450 g) as the writer's; none is stored."""
    fixture = "counted-sizes.paprikarecipes"
    [(_, stored, filled)] = _asked(fixture, golden_client(fixture), monkeypatch)
    for lines in (stored, filled):
        assert {x["fallback_string"]: (x["also_amount"], x["also_unit"], x["also_each"]) for x in lines} == {
            "2 (400 g) cans tomatoes": (400.0, "g", "each"),
            "1 (5-pound) brisket": (5.0, "pound", "each"),
            "3 chicken breasts (150 g each)": (150.0, "g", "each"),
            "4 eggs": (None, None, None),
            "1 cup flour": (None, None, None),
            "200 g butter": (None, None, None),
        }
