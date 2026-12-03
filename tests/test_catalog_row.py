"""Tests for the Catalog Row adapter and the dedup seam.

These pin the two invariants introduced by the architecture deepening:

1. Every entrypoint profiles a Catalog Row through one budget, so the same
   Story gets the same Story Analysis regardless of which command ran it.
2. A Dedup Decision carries the exact hash across the seam by contract, so
   ``ProcessedStory.exact_hash`` is a digest and not the story id.
"""

from __future__ import annotations

import re

import pytest

from pipeline.catalog_row import (
    DEFAULT_SCAN_BUDGET,
    ScanBudget,
    analyze_story,
    normalize_row,
)
from pipeline.dedup import DedupDecision, StoryDeduplicator, compute_exact_hash
from pipeline.orchestrator import PipelineOrchestrator
from pipeline.profiler import StoryProfiler
from pipeline.schemas import RawStory, StoryAnalysis

# A long story whose dialogue sits past the density scan window. Used to prove
# the entrypoints agree: the bug this replaced divided a windowed dialogue count
# by a full-text word count, so the ratio moved with story length.
_HEAD = "The mountain air had turned bitter by four in the afternoon. " * 260
_TAIL = (
    'Julian pulled his collar tighter. "You took your time out there," Marcus said, '
    'his voice low. "I was starting to think you got lost in the pines." '
    'Julian shook his head. "Not lost. Just thinking." '
) * 30


def _csv_row(**overrides):
    row = {
        "id": "101",
        "path": "nifty/gay/athletics/test.txt",
        "orientation": "gay",
        "category": "athletics",
        "story_slug": "working-on-my-lunge",
        "chapter_num": "",
        "title": "Unknown",
        "author_name": "Unknown",
        "author_email": "",
        "publication_date": "1990-07-24",
        "url": "https://nifty.org/test",
        "word_count": "300",
        "char_count": "1500",
        "content": "Subject: [STORY] Working On My Lunge\nBy: John Thomas\n\nHe entered the gym.",
    }
    row.update(overrides)
    return row


# ---------------------------------------------------------------------------
# normalize_row
# ---------------------------------------------------------------------------


def test_normalize_row_resolves_title_author_and_tags():
    raw = normalize_row(_csv_row())

    assert isinstance(raw, RawStory)
    assert raw.id == "101"
    assert raw.title == "Working On My Lunge"
    assert raw.author == "John Thomas"
    assert raw.tags == ["gay", "athletics"]
    assert raw.source_url == "https://nifty.org/test"
    assert raw.created_date == "1990-07-24"


def test_normalize_row_falls_back_to_slug_and_author_sentinel():
    raw = normalize_row(
        _csv_row(title="", author_name="", content="He entered the gym.")
    )

    assert raw.title == "Working On My Lunge"
    assert raw.author == "Unknown / Anonymous"


def test_normalize_row_accepts_author_alias():
    raw = normalize_row(_csv_row(author_name="", author="Ada Lovelace", content="x"))

    assert raw.author == "Ada Lovelace"


def test_normalize_row_keeps_extra_columns_in_raw_metadata():
    raw = normalize_row(_csv_row())

    assert raw.raw_metadata["category"] == "athletics"
    assert raw.raw_metadata["path"] == "nifty/gay/athletics/test.txt"
    assert raw.raw_metadata["slug"] == "working-on-my-lunge"


# ---------------------------------------------------------------------------
# analyze_story
# ---------------------------------------------------------------------------


def test_analyze_story_populates_every_field():
    analysis = analyze_story(normalize_row(_csv_row()))

    assert isinstance(analysis, StoryAnalysis)
    assert analysis.clean_text
    assert analysis.metrics.word_count > 0
    assert analysis.safety.verdict.value == "PASS"
    assert analysis.quality.total_score >= 0.0
    assert analysis.taxonomy.primary_tropes
    assert analysis.tts.estimated_duration_min >= 0.0


def test_scan_budget_is_the_documented_production_value():
    assert DEFAULT_SCAN_BUDGET == ScanBudget(
        header_scan_chars=3000,
        density_scan_chars=15000,
        tag_scan_chars=8000,
        header_metadata_chars=4000,
    )


# ---------------------------------------------------------------------------
# Entrypoint agreement (reproduction)
# ---------------------------------------------------------------------------


def test_entrypoints_agree_on_one_story_with_dialogue_past_the_scan_window():
    long_text = _HEAD + _TAIL
    row = _csv_row(id="900", content=long_text, title="Long Story", author_name="Ada")

    # Path A: the batch CLI's per-story chain.
    orchestrator = PipelineOrchestrator()
    processed = orchestrator.process_raw_story(normalize_row(row))

    # Path B: the full-corpus ingester's per-row chain.
    from insights import corpus_prep

    projected = corpus_prep.process_row(row)

    assert processed.quality.tier.value == projected["quality"]["tier"]
    assert processed.taxonomy.pacing == projected["taxonomy"]["pacing"]
    assert processed.word_count == projected["metrics"]["word_count"]


def test_dialogue_ratio_uses_the_scanned_window_as_its_denominator():
    """Regression: a windowed dialogue count must not be divided by full-text words.

    Before the fix, a story longer than the density window divided dialogue
    words from the window by the *full* text's word count, so the ratio shrank
    as the story grew. Now both numerator and denominator come from the window,
    which makes the ratio independent of how much text follows the window.
    """
    in_window_dialogue = (
        'Julian pulled his collar tighter. "You took your time out there," Marcus said. '
        'Julian shook his head. "Not lost. Just thinking." '
    ) * 40
    # Dialogue sits inside the window; a large non-dialogue tail follows it.
    tail = "The mountain air had turned bitter by four in the afternoon. " * 400
    text = in_window_dialogue + tail

    windowed = StoryProfiler.calculate_text_metrics(text, density_scan_chars=15000)
    full = StoryProfiler.calculate_text_metrics(text)

    assert windowed.dialogue_ratio > 0.1
    # The windowed ratio is much higher than the full text's, because the tail
    # carries no dialogue; it must not be diluted by the full-text word count.
    assert windowed.dialogue_ratio > full.dialogue_ratio
    # And it equals the ratio of the window computed on its own.
    window_text = text[:15000]
    standalone = StoryProfiler.calculate_text_metrics(window_text)
    assert windowed.dialogue_ratio == pytest.approx(standalone.dialogue_ratio, abs=1e-6)


def test_dialogue_ratio_matches_full_scan_when_text_fits_the_window():
    text = 'Marcus looked up. "You took your time," he said softly. Julian nodded.'

    windowed = StoryProfiler.calculate_text_metrics(text, density_scan_chars=15000)
    full = StoryProfiler.calculate_text_metrics(text)

    assert windowed.dialogue_ratio == full.dialogue_ratio


# ---------------------------------------------------------------------------
# Story Analysis is unchanged by which entrypoint produced it
# ---------------------------------------------------------------------------


def test_analyze_story_strips_usenet_headers_at_the_top():
    """The default budget strips archive headers, which live at the top."""
    raw = normalize_row(
        _csv_row(content="Archive: alt.sex.stories\nSubject: [Story] The Cabin\n\nBody text.")
    )

    analysis = analyze_story(raw)

    assert "Archive:" not in analysis.clean_text
    assert "Subject:" not in analysis.clean_text
    assert "Body text." in analysis.clean_text


def test_header_scan_window_bounds_where_headers_are_stripped():
    """A header past the window survives — that is what the budget means."""
    text = ("x" * 100) + "\nSubject: [STORY] Deep\n\nBody."

    narrow = analyze_story(RawStory(id="1", title="t", text=text), budget=ScanBudget(10, None, None, 4000))
    wide = analyze_story(RawStory(id="1", title="t", text=text), budget=ScanBudget(None, None, None, 4000))

    assert "Subject:" in narrow.clean_text
    assert "Subject:" not in wide.clean_text


# ---------------------------------------------------------------------------
# Dedup Decision (reproduction)
# ---------------------------------------------------------------------------

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def test_dedup_decision_is_returned_with_the_hash():
    dedup = StoryDeduplicator(near_dup_threshold=0.80)
    text = "The mountain air had turned bitter by four in the afternoon."

    decision = dedup.process_story("id_1", text)

    assert isinstance(decision, DedupDecision)
    assert decision.is_canonical is True
    assert decision.cluster_id == "id_1"
    assert decision.exact_hash == compute_exact_hash(text)
    assert _HEX64.match(decision.exact_hash)


def test_quality_score_is_honoured_not_discarded():
    """The score used to be accepted and ignored; now it drives canonical choice.

    Regression guard: an earlier fix removed the parameter because it did
    nothing. It is back, and this time it decides the winner.
    """
    dedup = StoryDeduplicator()
    text = "Some text that will appear in two copies for this test."

    dedup.process_story("first", text, quality_score=10.0)
    dedup.process_story("better", text, quality_score=90.0)
    dedup.elect_canonicals()

    assert dedup.canonical_of("better") == "better"
    assert dedup.canonical_of("first") == "better"


def test_dedup_decision_hash_survives_the_orchestrator_seam():
    """Reproduction: exact_hash used to be the story id, never a digest."""
    orchestrator = PipelineOrchestrator()
    raw = RawStory(
        id="900",
        title="Cabin",
        text="The mountain air had turned bitter by four in the afternoon.",
    )

    processed = orchestrator.process_raw_story(raw)

    assert _HEX64.match(processed.exact_hash), processed.exact_hash
    assert processed.exact_hash == compute_exact_hash(processed.clean_text)


def test_exact_duplicate_reports_the_canonical_hash():
    dedup = StoryDeduplicator()
    text = "A perfectly ordinary sentence about the weather and the sea."

    canonical = dedup.process_story("id_1", text)
    duplicate = dedup.process_story("id_2", text)

    assert canonical.is_canonical is True
    assert duplicate.is_canonical is False
    assert duplicate.cluster_id == "id_1"
    assert duplicate.exact_hash == canonical.exact_hash
    assert duplicate.similarity == 1.0


def test_compute_exact_hash_agrees_with_the_catalog_normalisation():
    """One owner for the digest: whitespace and casing normalise identically."""
    from insights import corpus_prep

    for text in (
        "He walked into the bar.",
        "  He walked   into the BAR.  ",
        "He\twalked\ninto the bar.",
    ):
        assert compute_exact_hash(text) == corpus_prep.normalized_hash(text)


def test_deduplicator_maps_are_private():
    dedup = StoryDeduplicator()

    for name in ("_exact_hash_map", "_cluster_signatures", "_clusters"):
        assert hasattr(dedup, name)
    for name in ("exact_hash_map", "cluster_signatures", "clusters"):
        assert not hasattr(dedup, name)



# ---------------------------------------------------------------------------
# duplicate_count is populated from the dedup cluster (STO-1248 / finding 5)
# ---------------------------------------------------------------------------


def test_duplicate_count_is_the_cluster_size_minus_one():
    dedup = StoryDeduplicator()
    text = "The mountain air had turned bitter by four in the afternoon."

    a = dedup.process_story("a", text)
    assert dedup.duplicate_count("a") == 0
    dedup.process_story("b", text)
    dedup.process_story("c", text)
    # a, b and c are one cluster: canonical a has two duplicates.
    assert dedup.duplicate_count("a") == 2
    assert dedup.duplicate_count("b") == 2
    assert a.is_canonical is True


def test_duplicate_count_is_zero_for_an_unknown_story():
    assert StoryDeduplicator().duplicate_count("never-seen") == 0


def test_orchestrator_populates_duplicate_count_after_a_batch():
    same = "A perfectly ordinary sentence about the weather and the sea."
    stories = [
        RawStory(id="1", title="A", text=same),
        RawStory(id="2", title="B", text=same),
        RawStory(id="3", title="C", text=same),
        RawStory(id="4", title="D", text="A totally different story about mountains."),
    ]

    processed = PipelineOrchestrator().process_batch(stories)
    by_id = {s.id: s for s in processed}

    assert by_id["1"].is_canonical is True
    assert by_id["1"].duplicate_count == 2
    assert by_id["2"].duplicate_count == 2
    assert by_id["3"].duplicate_count == 2
    assert by_id["4"].duplicate_count == 0


# ---------------------------------------------------------------------------
# Canonical selection is score-based (INGESTION_SPECIFICATION Stage 4 step 3)
# ---------------------------------------------------------------------------


def test_highest_scoring_member_becomes_canonical():
    """The spec elects the best member, not the first to arrive."""
    dedup = StoryDeduplicator()
    text = "The mountain air had turned bitter by four in the afternoon."

    dedup.process_story("low", text, quality_score=40.0)
    dedup.process_story("high", text, quality_score=95.0)
    dedup.process_story("mid", text, quality_score=70.0)

    changed = dedup.elect_canonicals()
    assert changed == {"low": "high"}

    # Every member now points at the high-scoring story.
    for sid in ("low", "high", "mid"):
        assert dedup.canonical_of(sid) == "high"
    assert dedup.is_canonical("high") is True
    assert dedup.is_canonical("low") is False


def test_equal_scores_keep_first_seen():
    """Ties must be deterministic and preserve existing behaviour."""
    dedup = StoryDeduplicator()
    text = "An ordinary sentence about the weather and the sea."

    dedup.process_story("first", text, quality_score=50.0)
    dedup.process_story("second", text, quality_score=50.0)

    assert dedup.elect_canonicals() == {}
    assert dedup.canonical_of("first") == "first"
    assert dedup.is_canonical("second") is False


def test_election_keeps_duplicate_count_correct():
    dedup = StoryDeduplicator()
    text = "A sentence that will be duplicated three times over here."

    dedup.process_story("a", text, quality_score=10.0)
    dedup.process_story("b", text, quality_score=90.0)
    dedup.process_story("c", text, quality_score=20.0)
    dedup.elect_canonicals()

    # b is canonical; a and c are its two duplicates.
    assert dedup.duplicate_count("b") == 2
    assert dedup.duplicate_count("a") == 2


def test_election_does_not_merge_distinct_clusters():
    dedup = StoryDeduplicator()
    dedup.process_story("solo", "A completely different tale about mountains.", quality_score=99.0)
    dedup.process_story("x", "The sea was calm and the boat drifted.", quality_score=10.0)
    dedup.process_story("y", "The sea was calm and the boat drifted.", quality_score=80.0)

    dedup.elect_canonicals()

    assert dedup.canonical_of("solo") == "solo"
    assert dedup.canonical_of("y") == "y"
    assert dedup.is_canonical("x") is False


def test_orchestrator_elects_by_quality_not_arrival():
    """End to end: a better copy arriving second must win the cluster."""
    low_text = "A perfectly ordinary sentence about the weather and the sea."
    stories = [
        RawStory(id="junk", title="Junk", text=low_text),
        RawStory(id="best", title="Best", text=low_text),
    ]
    orchestrator = PipelineOrchestrator()
    # Give the second story a higher score by stubbing the analyzer.
    import pipeline.orchestrator as mod

    real = mod.analyze_story

    def scored(raw):
        analysis = real(raw)
        if raw.id == "best":
            object.__setattr__(analysis.quality, "total_score", 99.0)
        return analysis

    mod.analyze_story = scored
    try:
        processed = orchestrator.process_batch(stories)
    finally:
        mod.analyze_story = real

    by_id = {s.id: s for s in processed}
    assert by_id["best"].is_canonical is True
    assert by_id["junk"].is_canonical is False
    assert by_id["junk"].cluster_id == "best"
    assert by_id["best"].duplicate_count == 1


def test_elect_canonicals_repoints_exact_hash_map():
    """A later batch must dedup against the *elected* canonical, not the old one.

    Regression (PR finding): election re-keyed `_clusters` but left
    `_exact_hash_map` pointing at the demoted leader, so an exact duplicate
    arriving in a later batch was attached to a stale id.
    """
    dedup = StoryDeduplicator()
    text = "The mountain air had turned bitter by four in the afternoon."

    dedup.process_story("low", text, quality_score=10.0)
    dedup.process_story("high", text, quality_score=90.0)
    dedup.elect_canonicals()

    # A third exact copy in a later batch must resolve to "high".
    decision = dedup.process_story("later", text, quality_score=50.0)
    assert decision.cluster_id == "high"
    assert dedup.canonical_of("later") == "high"


def test_elect_canonicals_repoints_cluster_signatures():
    """Near-duplicate detection must find the elected canonical, not the old one."""
    dedup = StoryDeduplicator(near_dup_threshold=0.6)
    base = "Julian pulled his wool collar tighter as the mountain wind whipped across the porch."
    near = "Julian pulled his wool collar tighter as the mountain wind whipped across the deck."

    dedup.process_story("low", base, quality_score=10.0)
    dedup.process_story("near", near, quality_score=90.0)
    dedup.elect_canonicals()

    # Only "near" remains canonical; its signature must still be searchable.
    assert dedup.canonical_of("near") == "near"
    probe = dedup.process_story("probe", near, quality_score=5.0)
    assert probe.cluster_id == "near"
