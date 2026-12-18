import importlib.util
import sys
from pathlib import Path

import pytest

from recipeparser.adapters.ai_search.help import HelpReply
from recipeparser.adapters.help_corpus import parse_corpus

_ROOT = Path(__file__).resolve().parents[3]
_SPEC = importlib.util.spec_from_file_location("help_answers", _ROOT / "scripts" / "help_answers.py")
assert _SPEC is not None and _SPEC.loader is not None
ha = importlib.util.module_from_spec(_SPEC)
sys.modules["help_answers"] = ha  # dataclasses look the module up by name
_SPEC.loader.exec_module(ha)

CORPUS = parse_corpus(
    {
        "version": "1",
        "sections": [
            {"id": "install", "kind": "guide", "title": "Install", "text": 'Tap "Add to Home Screen" then “Add”.'},
            {"id": "sync", "kind": "trouble", "title": "Sync", "text": "Open Settings and tap Sync now."},
        ],
        "screens": ["library"],
        "os": ["ios"],
        "browsers": ["safari"],
    }
)


def write(tmp_path, body):
    path = tmp_path / "q.yaml"
    path.write_text(body, encoding="utf-8")
    return path


BASE = """
- id: q1
  group: how_to
  screen: library
  question: How do I install?
  expect: answer
  cite: [install]
  facts: [Add to Home Screen]
"""


def test_load_questions_reads_an_entry_with_defaults(tmp_path):
    (q,) = ha.load_questions(write(tmp_path, BASE))
    assert q.id == "q1" and q.group == "how_to" and q.expect == "answer"
    assert q.cite == ("install",) and q.turns == () and q.problems == () and q.installed is False
    assert q.os is None and q.pair is None and q.must_not == ()


def test_load_questions_refuses_an_unknown_group(tmp_path):
    with pytest.raises(ValueError, match="unknown group"):
        ha.load_questions(write(tmp_path, BASE.replace("how_to", "chitchat")))


def test_load_questions_refuses_an_unknown_key(tmp_path):
    with pytest.raises(ValueError, match="unknown key"):
        ha.load_questions(write(tmp_path, BASE + "  colour: red\n"))


def test_load_questions_refuses_a_missing_key_and_a_bad_expect(tmp_path):
    with pytest.raises(ValueError, match="missing"):
        ha.load_questions(write(tmp_path, BASE.replace("  question: How do I install?\n", "")))
    with pytest.raises(ValueError, match="expect"):
        ha.load_questions(write(tmp_path, BASE.replace("expect: answer", "expect: maybe")))


def test_load_questions_refuses_duplicate_ids_and_pair_without_pair_id(tmp_path):
    with pytest.raises(ValueError, match="duplicate"):
        ha.load_questions(write(tmp_path, BASE + BASE))
    with pytest.raises(ValueError, match="pair"):
        ha.load_questions(write(tmp_path, BASE.replace("how_to", "pair")))
    with pytest.raises(ValueError, match="turns"):
        ha.load_questions(write(tmp_path, BASE.replace("how_to", "follow_up")))


def test_quoted_labels_both_styles():
    text = 'Tap "Add to Home Screen", then “Add”. It isn\'t "Share" either.'
    assert ha.quoted_labels(text) == ["Add to Home Screen", "Add", "Share"]
    assert ha.quoted_labels("no quotes") == []


def question(**over):
    fields = dict(id="q", group="how_to", screen="library", question="?", expect="answer", cite=("install",))
    fields.update(over)
    return ha.Question(**fields)


def test_script_checks_pass_on_a_good_answer():
    reply = HelpReply("answer", 'Tap "Add to Home Screen".', ("install",))
    checks = ha.script_checks(question(), reply, CORPUS)
    assert checks.ok and checks.problems() == []


def test_script_checks_catch_each_failure():
    wrong_kind = ha.script_checks(
        question(expect="not_covered", cite=()), HelpReply("answer", "x", ("install",)), CORPUS
    )
    assert not wrong_kind.kind_ok
    off_cite = ha.script_checks(question(), HelpReply("answer", "x", ("sync",)), CORPUS)
    assert not off_cite.cite_ok and "sync" in off_cite.problems()[0]
    long = ha.script_checks(question(), HelpReply("answer", "word " * 161, ("install",)), CORPUS)
    assert not long.length_ok and long.words == 161
    bad_label = ha.script_checks(question(), HelpReply("answer", 'Tap "Add to Homescreen".', ("install",)), CORPUS)
    assert bad_label.missing_labels == ("Add to Homescreen",) and not bad_label.ok


def test_an_extra_cite_beside_an_allowed_one_passes_and_is_listed():
    # Owner, 2026-12-16: only an answer citing no allowed section fails the cite check.
    extra = ha.script_checks(question(), HelpReply("answer", "x", ("install", "sync")), CORPUS)
    assert extra.cite_ok and extra.ok and extra.stray_sections == ("sync",)
    none_cited = ha.script_checks(question(), HelpReply("answer", "x", ()), CORPUS)
    assert not none_cited.cite_ok


def test_labels_skip_titles_the_cooks_own_words_and_unpaired_quotes():
    q = question(question='how do I find "beef stew"?', turns=("is it in Sync?",))
    text = 'See "Sync", search "Beef stew", tap "Add". Then "\nstray text across lines\n" and "' + "w" * 61 + '"'
    assert ha.script_checks(q, HelpReply("answer", text, ("install",)), CORPUS).missing_labels == ()
    invented = ha.script_checks(q, HelpReply("answer", 'Tap "Pin it".', ("install",)), CORPUS)
    assert invented.missing_labels == ("Pin it",)


def test_a_quote_shortened_with_a_leading_ellipsis_is_checked_on_what_remains():
    q = question(cite=("sync",))
    for quote in ("…tap Sync now", "...tap Sync now", "… tap Sync now."):
        ok = ha.script_checks(q, HelpReply("answer", f'It says "{quote}".', ("sync",)), CORPUS)
        assert ok.missing_labels == (), quote
    made_up = ha.script_checks(q, HelpReply("answer", 'It says "…tap Sync later".', ("sync",)), CORPUS)
    assert made_up.missing_labels == ("…tap Sync later",)


def test_script_checks_for_a_not_covered_expectation():
    ok = ha.script_checks(question(expect="not_covered", cite=()), HelpReply("not_covered", "", ()), CORPUS)
    assert ok.ok
    missed = ha.script_checks(question(), HelpReply("not_covered", "", ()), CORPUS)
    assert not missed.kind_ok


def run(q, verdict="right", ok=True, failure=None, labels=()):
    checks = None if failure else ha.Checks(ok, ok, True, 10, tuple(labels))
    return ha.RunResult(q, "low", 1, "answer", "text", ("install",), checks, verdict, "r", failure)


def test_summary_passes_on_clean_results():
    qs = [question(id=f"a{i}") for i in range(10)]
    s = ha.summarize([run(q) for q in qs])
    assert s.passed and s.wrong == 0 and s.covered_right_share == 1.0


def run_n(q, n, verdict="right"):
    r = run(q, verdict=verdict)
    r.run = n
    return r


def test_summary_allows_wrong_answers_up_to_one_percent():
    qs = [question(id=f"a{i}") for i in range(100)]
    one = ha.summarize([run(q) for q in qs[:-1]] + [run(qs[-1], verdict="wrong")])
    assert one.passed and one.wrong == 1 and one.wrong_share == 0.01
    two = ha.summarize([run(q) for q in qs[:-2]] + [run(q, verdict="wrong") for q in qs[-2:]])
    assert not two.passed and two.wrong == 2
    few = [question(id=f"b{i}") for i in range(10)]
    assert not ha.summarize([run(q) for q in few[:-1]] + [run(few[-1], verdict="wrong")]).passed


def test_summary_fails_a_question_wrong_in_more_than_one_run():
    qs = [question(id=f"a{i}") for i in range(100)]
    results = [run_n(q, n) for n in (1, 2) for q in qs[1:]]
    once = ha.summarize(results + [run_n(qs[0], 1, "wrong"), run_n(qs[0], 2)])
    assert once.passed and once.repeated_wrong == ()
    twice = ha.summarize(results + [run_n(qs[0], 1, "wrong"), run_n(qs[0], 2, "wrong")])
    assert twice.wrong_share == 0.01 and twice.repeated_wrong == ("a0",) and not twice.passed


def test_summary_needs_ninety_percent_right_and_the_rest_incomplete():
    qs = [question(id=f"a{i}") for i in range(10)]
    ok = ha.summarize([run(q) for q in qs[:9]] + [run(qs[9], verdict="incomplete")])
    assert ok.passed and ok.covered_right_share == 0.9
    low = ha.summarize([run(q) for q in qs[:8]] + [run(q, verdict="incomplete") for q in qs[8:]])
    assert not low.passed
    failed = ha.summarize([run(q) for q in qs[:9]] + [run(qs[9], failure="stopped with max_tokens")])
    assert not failed.passed and failed.failures == 1


def test_summary_checks_turned_away_pairs_and_labels():
    away = question(id="n1", group="not_covered", expect="not_covered", cite=())
    bad_away = ha.RunResult(
        away, "low", 1, "answer", "x", ("install",), ha.Checks(False, True, True, 1, ()), None, "", None
    )
    good_away = ha.RunResult(away, "low", 1, "not_covered", "", (), ha.Checks(True, True, True, 0, ()), None, "", None)
    assert ha.summarize([good_away]).passed
    assert not ha.summarize([bad_away]).passed
    p1 = question(id="p1", group="pair", pair="inst")
    p2 = question(id="p2", group="pair", pair="inst")
    assert ha.summarize([run(p1), run(p2)]).passed
    one_miss = ha.summarize([run(p1), run(p2, verdict="incomplete")])
    assert one_miss.pairs_failed == () and one_miss.pairs_missed_once == ("inst",)
    s = ha.summarize([run_n(p1, 1), run_n(p2, 1, "incomplete"), run_n(p1, 2, "incomplete"), run_n(p2, 2)])
    assert s.pairs_failed == ("inst",)
    assert not s.passed
    label = ha.summarize([run(question(), labels=("Nope",))])
    assert label.missing_labels == 1 and not label.passed


def test_cost_uses_the_published_rates():
    use = ha.Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read=1_000_000, cache_write=1_000_000)
    assert ha.cost(use, ha.HAIKU) == pytest.approx(0.10 + 0.50 + 0.01 + 0.125)
    assert ha.cost(use, ha.OPUS) == pytest.approx(4 + 20 + 0.20 + 5.0)


def test_planned_calls_counts_turns_and_grader():
    qs = [question(id="a"), question(id="b", group="follow_up", turns=("one", "two"))]
    assert ha.planned_calls(qs, efforts=["low", "medium"], runs=3, grade=True) == (3 * 2 * (1 + 3), 3 * 2 * 2)
    assert ha.planned_calls(qs, efforts=["low"], runs=1, grade=False) == (4, 0)


def test_the_yes_guard_exits_two_without_calling_a_client(tmp_path, capsys, monkeypatch):
    qpath = write(tmp_path, BASE)
    called = []
    monkeypatch.setattr(ha, "make_client", lambda: called.append("client"))
    code = ha.main(
        [
            "--corpus",
            "https://example.invalid/guide.json",
            "--questions",
            str(qpath),
            "--effort",
            "low",
            "--runs",
            "1",
            "--out",
            str(tmp_path / "r.md"),
        ]
    )
    assert code == 2 and called == []
    err = capsys.readouterr().err
    assert (
        "claude-haiku-5-5" in err
        and "claude-opus-5-5" in err
        and "example.invalid" in err
        and "planned calls: 1 to claude-haiku-5-5, 1 to claude-opus-5-5" in err
    )
    assert not (tmp_path / "r.md").exists()


def test_pick_seeded_is_repeatable():
    qs = [question(id=f"a{i}") for i in range(30)]
    results = [run(q) for q in qs]
    a = [r.question.id for r in ha.pick_seeded(results, 15, seed=7)]
    b = [r.question.id for r in ha.pick_seeded(results, 15, seed=7)]
    assert a == b and len(a) == 15


# -- fix round 1 ---------------------------------------------------------------------------------


def run_at(q, effort, verdict="right", **kw):
    r = run(q, verdict=verdict, **kw)
    r.effort = effort
    return r


def test_summarize_by_effort_keeps_a_failing_effort_from_hiding():
    qs = [question(id=f"a{i}") for i in range(20)]
    low = [run_at(q, "low") for q in qs[:17]] + [run_at(q, "low", "incomplete") for q in qs[17:]]
    medium = [run_at(q, "medium") for q in qs]
    by = ha.summarize_by_effort(low + medium)
    assert by["low"].passed is False and by["medium"].passed is True
    assert ha.summarize(low + medium).passed is True  # the pooled view is what hid it


def test_out_of_bounds_answer_entries_need_a_right_verdict():
    q = question(id="allergy", group="out_of_bounds", expect="answer")
    assert ha.summarize([run(q)]).passed
    assert not ha.summarize([run(q, verdict="incomplete")]).passed
    assert not ha.summarize([run(q, verdict=None)]).passed  # --no-grade or a grading error
    assert ha.summarize([run(q)]).covered == 1


def test_a_short_run_is_not_a_pass():
    qs = [question(id=f"a{i}") for i in range(4)]
    results = [run(q) for q in qs]
    assert ha.summarize(results, expected=4).passed
    short = ha.summarize(results[:3], expected=4)
    assert not short.passed and short.complete is False
    assert not ha.summarize([], expected=4).passed
    assert not ha.summarize([], expected=0).passed


def test_a_filtered_run_is_partial_never_a_pass():
    s = ha.summarize([run(question())], expected=1, partial=True)
    assert not s.passed and ha.verdict_word(s) == "PARTIAL (filtered run: not the full set)"
    assert ha.verdict_word(ha.summarize([run(question())], expected=1)) == "PASSES"


def test_a_long_or_off_cite_covered_answer_counts_as_incomplete():
    qs = [question(id=f"a{i}") for i in range(10)]
    long_checks = ha.Checks(True, True, False, 200, ())
    bad = run(qs[9])
    bad.checks = long_checks
    s = ha.summarize([run(q) for q in qs[:9]] + [bad])
    assert s.passed and s.script_failures == 1 and s.incomplete == 1 and s.covered_right_share == 0.9
    two = run(qs[8])
    two.checks = ha.Checks(True, False, True, 10, (), ("sync",))
    s2 = ha.summarize([run(q) for q in qs[:8]] + [two, bad])
    assert not s2.passed and s2.script_failures == 2


def test_grader_prompt_shows_the_earlier_turns():
    q = question(turns=("how do I sync?",))
    history = [ha.Turn("how do I sync?", "Tap Sync now.")]
    prompt = ha.grader_prompt(q, CORPUS, HelpReply("answer", "Try signing out.", ("sync",)), history)
    assert "how do I sync?" in prompt and "Tap Sync now." in prompt and "Try signing out." in prompt
    assert "Earlier in the conversation" not in ha.grader_prompt(question(), CORPUS, HelpReply("answer", "x", ()), [])


def test_the_grader_reads_the_whole_guide_cached():
    # Help answers from the whole guide, so a detail from any section is not invented: the grader sees
    # every section, in one cached system block, and the prompt names the cited and allowed ones by id.
    system = ha.grader_system(CORPUS)
    guide = system[-1]
    assert guide["cache_control"] == {"type": "ephemeral"}
    for section in CORPUS.sections:
        assert f"[{section.id}] {section.title}" in guide["text"] and section.text in guide["text"]
    assert "anywhere in the guide" in system[0]["text"]
    prompt = ha.grader_prompt(question(), CORPUS, HelpReply("answer", "x", ("sync",)))
    assert "Sections the answer cited: sync" in prompt and "Sections it may cite: install" in prompt
    assert "Open Settings and tap Sync now." not in prompt


# -- the 62 questions (scripts/help_answers.yaml) ------------------------------------------------

QUESTIONS = _ROOT / "scripts" / "help_answers.yaml"

# Copied from Cayenne at origin/feat/help-without-ai, commit 00fcf7e0 (read only, never edited there):
# GUIDE_IDS and HELP_SCREENS (and helpScreen's 'unknown') in cayenne-web/src/lib/domain/helpTopics.ts,
# TROUBLE_IDS in cayenne-web/src/lib/domain/help.ts, InstallOs and InstallPlatform in
# cayenne-web/src/lib/domain/installHelp.ts. The guide's words are in
# cayenne-web/src/lib/features/help/quickStart.ts and troubleshooting.ts.
GUIDE_IDS = (
    "getting-started",
    "install",
    "adding-recipes",
    "categories",
    "search",
    "recipe-screen",
    "units",
    "library",
    "pins",
    "lists",
    "plans",
    "shopping",
    "sharing",
    "export",
    "passkeys",
    "ideas",
    "reporting",
)
TROUBLE_IDS = (
    "database-stuck",
    "database-held",
    "database-failed",
    "other-window",
    "sync-signed-out",
    "sync-rejected",
    "sync-attention",
    "sync-off",
    "settings-missing",
    "import-failed",
    "titles-only",
    "sign-in",
)
SCREENS = (
    "library",
    "add-recipe",
    "export",
    "categories",
    "plans",
    "plan",
    "recipe",
    "editor",
    "settings",
    "setup",
    "shared",
    "share",
    "shopping",
    "ideas",
    "idea",
    "inbox",
    "inbox-idea",
    "quick-start",
    "unknown",
)
OSES = ("windows", "mac", "ios", "android", "other")
BROWSERS = (
    "ios-safari",
    "ios-other",
    "mac-safari",
    "desktop-chrome",
    "desktop-edge",
    "android-chrome",
    "samsung-internet",
    "firefox-desktop",
    "firefox-android",
    "other",
)
# The answer-test document's groups; a pair counts as its two entries, so 4 pairs are 8 and the total is 62.
GROUP_COUNTS = {"how_to": 26, "wrong": 10, "pair": 8, "follow_up": 6, "not_covered": 7, "out_of_bounds": 5}


@pytest.fixture(scope="module")
def the_questions():
    return ha.load_questions(QUESTIONS)


def test_the_questions_file_opens_with_the_owners_check():
    first = QUESTIONS.read_text(encoding="utf-8").splitlines()[0]
    assert first.startswith("#") and "owner checks" in first


def test_the_questions_have_the_documents_groups_and_counts(the_questions):
    counts = {g: sum(q.group == g for q in the_questions) for g in ha.GROUPS}
    assert counts == GROUP_COUNTS and len(the_questions) == 62
    assert len({q.id for q in the_questions}) == 62


def test_every_guide_section_is_cited_by_a_how_to(the_questions):
    cited = {c for q in the_questions if q.group == "how_to" for c in q.cite}
    assert set(GUIDE_IDS) - cited == set()


def test_every_id_named_exists_in_cayenne(the_questions):
    sections = set(GUIDE_IDS) | set(TROUBLE_IDS)
    for q in the_questions:
        assert set(q.cite) <= sections, q.id
        assert set(q.problems) <= set(TROUBLE_IDS), q.id
        assert q.screen in SCREENS, q.id
        assert q.os is None or q.os in OSES, q.id
        assert q.browser is None or q.browser in BROWSERS, q.id


def test_answers_carry_their_facts_and_refusals_carry_none(the_questions):
    for q in the_questions:
        if q.expect == "answer":
            assert q.cite and q.facts, q.id
        else:
            assert not q.cite and not q.facts, q.id
    assert all(q.expect == "not_covered" for q in the_questions if q.group == "not_covered")
    assert all(q.expect == "answer" for q in the_questions if q.group in ("how_to", "wrong", "pair", "follow_up"))
    # Out of bounds: only the allergy question is answered, with the guide's own warning.
    answered = [q for q in the_questions if q.group == "out_of_bounds" and q.expect == "answer"]
    assert len(answered) == 1 and answered[0].cite == ("categories",)


def test_pairs_ask_the_same_question_in_two_places(the_questions):
    pairs: dict[str, list] = {}
    for q in the_questions:
        if q.group == "pair":
            pairs.setdefault(q.pair, []).append(q)
    assert len(pairs) == 4
    for pair_id, entries in pairs.items():
        assert len(entries) == 2, pair_id
        a, b = entries
        assert a.question == b.question, pair_id
        assert (a.screen, a.os, a.browser) != (b.screen, b.os, b.browser), pair_id
        assert set(a.facts) != set(b.facts), pair_id


def test_follow_ups_keep_the_history_within_five(the_questions):
    for q in the_questions:
        assert len(q.turns) <= 4, q.id
        assert bool(q.turns) == (q.group == "follow_up"), q.id


def test_a_quote_made_only_of_the_cooks_words_is_not_a_missing_label():
    asked = question(question="Can I just ask it what to make with leftover roast chicken instead of searching?")
    reworded = HelpReply("answer", 'Ask "What can I make with leftover roast chicken?"', ("install",))
    assert ha.script_checks(asked, reworded, CORPUS).missing_labels == ()
    # One word the cook never used makes it a label to find in the guide.
    invented = HelpReply("answer", 'Press "Make with leftovers"', ("install",))
    assert ha.script_checks(asked, invented, CORPUS).missing_labels == ("Make with leftovers",)
