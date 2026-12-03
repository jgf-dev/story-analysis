from __future__ import annotations
import math
import re
from typing import Dict, List, Any
from pipeline.schemas import QualityBreakdown, QualityTier, StoryMetrics


class StoryQualityScorer:
    @classmethod
    def evaluate(cls, text: str, metrics: StoryMetrics) -> QualityBreakdown: ...
