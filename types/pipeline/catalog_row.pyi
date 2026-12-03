from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pipeline.schemas import RawStory, StoryAnalysis

FALLBACK_AUTHOR: str
FALLBACK_TITLE: str


@dataclass(frozen=True)
class ScanBudget:
    header_scan_chars: int | None
    density_scan_chars: int | None
    tag_scan_chars: int | None
    header_metadata_chars: int | None


DEFAULT_SCAN_BUDGET: ScanBudget


def normalize_row(row: Mapping[str, Any], *, budget: ScanBudget = ...) -> RawStory: ...


def analyze_story(raw: RawStory, *, budget: ScanBudget = ...) -> StoryAnalysis: ...
