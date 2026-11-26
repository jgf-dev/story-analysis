from __future__ import annotations

from _typeshed import Incomplete
from typing import Any, Dict, List

from pipeline.dedup import StoryDeduplicator
from pipeline.schemas import ProcessedStory, RawStory


class PipelineOrchestrator:
    deduplicator: StoryDeduplicator

    def __init__(self, near_dup_threshold: float = 0.80) -> Incomplete: ...

    def process_raw_story(self, raw: RawStory) -> ProcessedStory: ...

    def process_batch(self, raw_stories: List[RawStory]) -> List[ProcessedStory]: ...

    def generate_audit_report(self, processed_stories: List[ProcessedStory]) -> Dict[str, Any]: ...
