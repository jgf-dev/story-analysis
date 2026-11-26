"""The Catalog Row adapter: one owner for row normalisation and the per-story chain.

Before this module, three places normalised a raw archive row and three places
ran the per-story chain, each with its own scan windows. A Story could therefore
land in a different quality tier depending on which command profiled it.

This module is the single seam:

- :func:`normalize_row` turns a raw row (CSV, JSON, query row) into a ``RawStory``.
- :func:`analyze_story` turns a ``RawStory`` into a ``StoryAnalysis`` using one
  :class:`ScanBudget`.

Dedup is deliberately *not* here. It is stateful across a batch and belongs to
``pipeline.dedup.StoryDeduplicator``; the orchestrator composes the two.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pipeline.profiler import StoryProfiler
from pipeline.quality import StoryQualityScorer
from pipeline.schemas import RawStory, StoryAnalysis
from pipeline.tagging import StoryTaxonomyTagger
from pipeline.tts_prioritizer import TTSPrioritizer

# Sentinel titles/authors that mean "the export had no real value here".
_PLACEHOLDER_TITLES = frozenset({"unknown", "untitled story", "untitled"})
_PLACEHOLDER_AUTHORS = frozenset({"unknown", "unknown / anonymous", "anonymous"})
FALLBACK_AUTHOR = "Unknown / Anonymous"
FALLBACK_TITLE = "Untitled Story"


@dataclass(frozen=True)
class ScanBudget:
    """How much of a Story each profiling step reads.

    ``None`` means "read the whole text". The values bound work on long stories
    so full-corpus streaming stays linear; they are a second-order approximation
    of a full scan, never a different algorithm.
    """

    header_scan_chars: int | None
    density_scan_chars: int | None
    tag_scan_chars: int | None
    header_metadata_chars: int | None


# The production budget, as documented in docs/INSIGHT_PLATFORM.md. Every
# entrypoint uses this one value; there are no per-caller knobs.
DEFAULT_SCAN_BUDGET = ScanBudget(
    header_scan_chars=3000,
    density_scan_chars=15000,
    tag_scan_chars=8000,
    header_metadata_chars=4000,
)


def _first_nonempty(row: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = row.get(key)
        if value:
            return str(value).strip()
    return ""


def _clean_text(row: Mapping[str, Any]) -> str:
    content = row.get("content")
    if content:
        return str(content)
    text = row.get("text")
    return str(text) if text else ""


def normalize_row(
    row: Mapping[str, Any],
    *,
    budget: ScanBudget = DEFAULT_SCAN_BUDGET,
) -> RawStory:
    """Resolve a raw archive row into a ``RawStory``.

    The only owner of title/author fallback, slug fallback, header metadata
    extraction and tag derivation. Extra columns are preserved under
    ``raw_metadata`` rather than dropped.
    """
    raw_id = row.get("id")
    story_id = str(raw_id) if raw_id not in (None, "") else "0"
    content = _clean_text(row)

    title = _first_nonempty(row, "title")
    if not title or title.lower() in _PLACEHOLDER_TITLES:
        slug = str(row.get("story_slug") or "").replace("-", " ").title()
        title = slug or FALLBACK_TITLE

    author = _first_nonempty(row, "author_name", "author")
    if not author or author.lower() in _PLACEHOLDER_AUTHORS:
        author = FALLBACK_AUTHOR

    header_window = (
        content[: budget.header_metadata_chars]
        if budget.header_metadata_chars is not None
        else content
    )
    header_title, header_author = StoryProfiler.extract_metadata_from_headers(
        header_window, default_title=title, default_author=author
    )
    if header_title:
        title = header_title
    if header_author and author == FALLBACK_AUTHOR:
        author = header_author

    tags = [tag for tag in (row.get("orientation"), row.get("category")) if tag]

    raw_metadata = {
        "path": row.get("path"),
        "category": row.get("category"),
        "orientation": row.get("orientation"),
        "slug": row.get("story_slug"),
        "chapter_num": row.get("chapter_num"),
        "raw_word_count": row.get("word_count"),
    }

    return RawStory(
        id=story_id,
        title=title,
        author=author,
        text=content,
        tags=list(tags),
        source_url=row.get("url"),
        source_archive=row.get("source_archive") or "Nifty Archive",
        created_date=row.get("publication_date") or row.get("created_at"),
        raw_metadata=raw_metadata,
    )


def analyze_story(
    raw: RawStory,
    *,
    budget: ScanBudget = DEFAULT_SCAN_BUDGET,
) -> StoryAnalysis:
    """Run the per-story chain: clean -> safety -> metrics -> quality -> tags -> TTS.

    The only owner of the chain, so every entrypoint produces the same Story
    Analysis for the same Story.
    """
    clean_text = StoryProfiler.clean_text(
        raw.text, header_scan_chars=budget.header_scan_chars
    )
    safety = StoryProfiler.audit_safety(clean_text, raw.tags)
    metrics = StoryProfiler.calculate_text_metrics(
        clean_text, density_scan_chars=budget.density_scan_chars
    )
    quality = StoryQualityScorer.evaluate(clean_text, metrics)
    tag_text = (
        clean_text[: budget.tag_scan_chars]
        if budget.tag_scan_chars is not None
        else clean_text
    )
    taxonomy = StoryTaxonomyTagger.tag_story(tag_text, raw.title, raw.tags, metrics)
    tts = TTSPrioritizer.generate_tts_metadata(
        story_text=clean_text,
        quality_score=quality.total_score,
        dialogue_ratio=metrics.dialogue_ratio,
        word_count=metrics.word_count,
        archetypes=taxonomy.character_archetypes,
    )
    return StoryAnalysis(
        clean_text=clean_text,
        metrics=metrics,
        safety=safety,
        quality=quality,
        taxonomy=taxonomy,
        tts=tts,
    )
