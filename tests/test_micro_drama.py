"""Tests for the micro-drama adaptation stage.

These cover the three things that were wrong before: production dispatch keyed
on sample ids and title words, compliance asserted instead of computed, and the
script's own CTA/tags being ignored downstream.

No ffmpeg, edge-tts, or network call is made.
"""

from __future__ import annotations

import json

import pytest

from pipeline.micro_drama.caption_styler import CaptionStyler, format_ass_time, wrap_text_mobile
from pipeline.micro_drama.models import SubtitleCue, OUTRO_SECONDS
from pipeline.micro_drama.pipeline_runner import MicroDramaPipeline
from pipeline.micro_drama.script_adapter import (
    AdaptationInput,
    ScriptAdapter,
    load_casts,
)
from pipeline.schemas import ProcessedStory, StoryTaxonomy


# ---------------------------------------------------------------------------
# Input contract
# ---------------------------------------------------------------------------


def test_adaptation_input_from_dict_reads_clean_text_and_tropes():
    source = AdaptationInput.from_story(
        {"id": 7, "title": "T", "clean_text": "Body.", "taxonomy": {"tropes": ["Slow Burn"]}}
    )
    assert source.story_id == "7"
    assert source.text == "Body."
    assert source.trope == "Slow Burn"


def test_adaptation_input_from_processed_story():
    story = ProcessedStory(
        id="s1", original_id="s1", title="Cabin", author="A",
        clean_text="He walked in.", word_count=3, char_count=12, paragraph_count=1,
        exact_hash="h", taxonomy=StoryTaxonomy(primary_tropes=["Friends to Lovers"]),
    )
    source = AdaptationInput.from_story(story)
    assert source.story_id == "s1"
    assert source.text == "He walked in."
    assert source.trope == "Friends to Lovers"


# ---------------------------------------------------------------------------
# Dispatch is explicit, not title-driven
# ---------------------------------------------------------------------------


def test_a_title_containing_shift_no_longer_gets_the_hospital_cast():
    """Regression: `"Shift" in title` used to fabricate Officer Miller."""
    adapter = ScriptAdapter()
    script = adapter.adapt_story(
        {"id": "999", "title": "Night Shift at the Diner", "clean_text": "She poured coffee."}
    )
    speakers = {line.speaker for line in script.dialogue}
    assert "OFFICER MILLER" not in speakers
    assert "DR BENNETT" not in speakers


def test_cast_is_selected_explicitly_by_name():
    adapter = ScriptAdapter()
    script = adapter.adapt_story({"id": "1", "title": "anything", "clean_text": ""}, cast="hospital")
    assert script.title == "Late Night Shift at Central"
    assert "OFFICER MILLER" in {line.speaker for line in script.dialogue}


def test_unknown_cast_name_is_rejected():
    adapter = ScriptAdapter()
    with pytest.raises(KeyError, match="unknown cast"):
        adapter.adapt_story({"id": "1", "title": "t", "clean_text": ""}, cast="nope")


def test_casts_are_data_not_production_branches():
    casts = load_casts()
    assert set(casts) >= {"elevator", "cabin", "hospital"}
    assert all("dialogue" in spec and spec["dialogue"] for spec in casts.values())


# ---------------------------------------------------------------------------
# Compliance is computed
# ---------------------------------------------------------------------------


def test_compliance_is_computed_for_canned_casts():
    adapter = ScriptAdapter()
    clean = adapter.adapt_story({"id": "1", "title": "t", "clean_text": ""}, cast="cabin")
    assert clean.compliance_verified is True

    dirty_casts = {
        "x": {
            "title": "X", "trope": "T", "hook_headline": "H", "hook_first_line": "F",
            "cliffhanger_line": "C", "cta_text": "cta", "cta_subtext": "sub",
            "target_duration_sec": 30.0, "tags": ["a"],
            "dialogue": [
                {"speaker": "N", "voice_role": "NARRATOR", "text": "He took his cock out."}
            ],
        }
    }
    dirty = ScriptAdapter(casts=dirty_casts).adapt_story(
        {"id": "1", "title": "t", "clean_text": ""}, cast="x"
    )
    assert dirty.compliance_verified is False


def test_compliance_check_flags_explicit_terms():
    adapter = ScriptAdapter()
    assert adapter.check_compliance("The tension broke.") is True
    assert adapter.check_compliance("He was naked and hard.") is False


# ---------------------------------------------------------------------------
# CTA and tags flow through to social copy
# ---------------------------------------------------------------------------


def test_social_copy_uses_the_scripts_own_cta_and_tags():
    pipeline = MicroDramaPipeline(output_dir="/tmp/md-test")
    script = ScriptAdapter().adapt_story(
        {"id": "1", "title": "t", "clean_text": ""}, cast="cabin"
    )

    copy = pipeline._generate_social_copy(script)

    assert copy["cta_link_text"] == script.cta_text
    assert "#FriendsToLovers" in copy["hashtags"]
    assert "#EnemiesToLovers" not in copy["hashtags"]
    assert "#EnemiesToLovers" not in copy["instagram_and_bluesky"]


# ---------------------------------------------------------------------------
# Shared outro constant and caption helpers
# ---------------------------------------------------------------------------


def test_outro_constant_is_shared_and_positive():
    assert OUTRO_SECONDS > 0


def test_caption_styler_builds_ass_with_safe_margins(tmp_path):
    cues = [
        SubtitleCue(index=1, start_sec=0.5, end_sec=2.0, speaker="NARRATOR", text="A line."),
        SubtitleCue(index=2, start_sec=2.0, end_sec=4.0, speaker="MARCUS", text="A spoken line."),
    ]
    styler = CaptionStyler(safe_margin_v=460)
    out = tmp_path / "caps.ass"
    styler.build_ass_subtitles(cues, str(out))

    content = out.read_text()
    assert "PlayResY: 1920" in content
    assert ",460," in content  # safe vertical margin reached the style
    assert "MARCUS" in content


def test_timestamp_formatters_and_wrapping():
    assert format_ass_time(3661.25).startswith("1:01:01")
    wrapped = wrap_text_mobile("word " * 20, max_chars=20)
    assert "\\N" in wrapped


# ---------------------------------------------------------------------------
# Script serialisation
# ---------------------------------------------------------------------------


def test_script_round_trips_through_to_dict():
    script = ScriptAdapter().adapt_story({"id": "9", "title": "t", "clean_text": ""}, cast="elevator")
    d = script.to_dict()
    assert d["story_id"] == "9"
    assert json.dumps(d)  # serialisable
    assert len(d["dialogue"]) == len(script.dialogue)
    assert d["compliance_verified"] is True
