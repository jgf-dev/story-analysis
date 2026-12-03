"""End-to-end pipeline orchestrator for batch processing and auditing."""

from __future__ import annotations
from typing import List, Dict, Any
from collections import Counter

from pipeline.catalog_row import analyze_story
from pipeline.schemas import (
    RawStory,
    ProcessedStory,
    SafetyVerdict,
    QualityTier,
)
from pipeline.dedup import StoryDeduplicator


class PipelineOrchestrator:
    """Manages the full lifecycle from raw archive ingestion to ranked TTS catalog."""

    def __init__(self, near_dup_threshold: float = 0.80):
        self.deduplicator = StoryDeduplicator(near_dup_threshold=near_dup_threshold)

    def process_raw_story(self, raw: RawStory) -> ProcessedStory:
        """Run complete single-story transformation and auditing pipeline."""
        analysis = analyze_story(raw)
        decision = self.deduplicator.process_story(
            raw.id, analysis.clean_text, quality_score=analysis.quality.total_score
        )
        metrics = analysis.metrics

        return ProcessedStory(
            id=raw.id,
            original_id=raw.id,
            title=raw.title.strip(),
            author=raw.author.strip() if raw.author else "Unknown / Anonymous",
            clean_text=analysis.clean_text,
            word_count=metrics.word_count,
            char_count=metrics.char_count,
            paragraph_count=metrics.paragraph_count,
            exact_hash=decision.exact_hash,
            cluster_id=decision.cluster_id,
            is_canonical=decision.is_canonical,
            safety=analysis.safety,
            quality=analysis.quality,
            taxonomy=analysis.taxonomy,
            tts=analysis.tts,
        )

    def process_batch(self, raw_stories: List[RawStory]) -> List[ProcessedStory]:
        """Process a collection of raw stories through the full pipeline."""
        processed: List[ProcessedStory] = []
        for raw in raw_stories:
            story = self.process_raw_story(raw)
            processed.append(story)

        # Canonical selection and duplicate_count both depend on the *finished*
        # cluster, which is only known once every story has been deduplicated.
        # Elect the highest-scoring member of each cluster, then apply the result
        # to the already-built ProcessedStory objects.
        self.deduplicator.elect_canonicals()
        for story in processed:
            canonical_id = self.deduplicator.canonical_of(story.id)
            story.cluster_id = canonical_id
            story.is_canonical = canonical_id == story.id
            story.duplicate_count = self.deduplicator.duplicate_count(story.id)
        return processed

    def generate_audit_report(self, processed_stories: List[ProcessedStory]) -> Dict[str, Any]:
        """Generate high-level statistical audit metrics from processed batch."""
        total = len(processed_stories)
        if total == 0:
            return {"total_ingested": 0}

        safety_counts = Counter(s.safety.verdict.value for s in processed_stories)
        tier_counts = Counter(s.quality.tier.value for s in processed_stories)
        canonical_count = sum(1 for s in processed_stories if s.is_canonical)
        duplicate_count = total - canonical_count

        total_words = sum(s.word_count for s in processed_stories if s.is_canonical)
        total_audio_hours = sum(s.tts.estimated_duration_min for s in processed_stories if s.is_canonical) / 60.0

        tropes_counter = Counter()
        heat_counter = Counter()
        for s in processed_stories:
            if s.is_canonical and s.safety.verdict == SafetyVerdict.PASS:
                for t in s.taxonomy.primary_tropes:
                    tropes_counter[t] += 1
                heat_counter[f"Level {s.taxonomy.heat_level.value}"] += 1

        top_tts_candidates = [
            s for s in processed_stories
            if s.is_canonical
            and s.safety.verdict == SafetyVerdict.PASS
            and s.quality.tier == QualityTier.TIER_1_MASTER
        ]

        return {
            "total_ingested": total,
            "canonical_stories": canonical_count,
            "duplicate_stories": duplicate_count,
            "safety_summary": dict(safety_counts),
            "quality_tier_distribution": dict(tier_counts),
            "trope_distribution": dict(tropes_counter.most_common(10)),
            "heat_distribution": dict(heat_counter),
            "total_catalog_words": total_words,
            "total_catalog_audio_hours": round(total_audio_hours, 2),
            "tier_1_tts_candidates_count": len(top_tts_candidates),
        }
