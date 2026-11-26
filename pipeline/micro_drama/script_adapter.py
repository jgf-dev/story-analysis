"""
Story-to-Script Adaptation Workflow for Micro-Dramas.
Transforms a Catalog Row into a 28-45s vertical micro-drama script with a
high-retention hook, escalating tension, a cliffhanger, and a funnel CTA.

The adapter has one input contract — an ``AdaptationInput`` built from a
``ProcessedStory`` (or a dict carrying the same fields). Canned casts live in
``samples/micro_drama_casts.json`` as data; they are selected by an explicit
``cast`` name, never by guessing from a story id or a word in the title.

Compliance is computed for every script, never asserted.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pipeline.micro_drama.models import DialogueLine, MicroDramaScript

CASTS_PATH = Path(__file__).resolve().parents[2] / "samples" / "micro_drama_casts.json"

# Social Media Community Guidelines compliance filter
EXPLICIT_TERMS = {
    r"\bpenis\b", r"\bcock\b", r"\bdick\b", r"\basshole\b", r"\bfuck(?:ing|ed)?\b",
    r"\bcum(?:ming)?\b", r"\borgasm\b", r"\berection\b", r"\bhard-on\b", r"\bpenetrat\w+",
    r"\bnaked\b", r"\bnude\b", r"\bclit\w*", r"\bsex\b",
}

# SFW High-Tension Sensory Substitutions
SENSORY_SUBSTITUTIONS = [
    (r"\bwe had sex\b", "the tension between us finally broke"),
    (r"\bstarted kissing\b", "pulled him close until there was no air left between us"),
    (r"\btouched my arm and it was really hot\b", "his fingers traced my wrist, sending heat racing under my skin"),
    (r"\bhard\b", "rigid with tension"),
    (r"\bgripping\b", "holding tightly"),
]


@dataclass(frozen=True)
class AdaptationInput:
    """The one input contract of the micro-drama adapter."""

    story_id: str
    title: str
    text: str
    trope: str | None = None
    tags: list[str] | None = None

    @classmethod
    def from_story(cls, story: Any) -> AdaptationInput:
        """Build from a ``ProcessedStory`` or a dict carrying the same fields."""
        if isinstance(story, dict):
            taxonomy = story.get("taxonomy") or {}
            tropes = taxonomy.get("tropes") or [] if isinstance(taxonomy, dict) else []
            return cls(
                story_id=str(story.get("id", "custom_story")),
                title=story.get("title") or "Untitled Drama",
                text=story.get("clean_text") or story.get("text") or "",
                trope=tropes[0] if tropes else None,
                tags=list(tropes),
            )

        taxonomy = getattr(story, "taxonomy", None)
        tropes = list(getattr(taxonomy, "primary_tropes", []) or [])
        return cls(
            story_id=str(getattr(story, "id", "custom_story")),
            title=getattr(story, "title", "") or "Untitled Drama",
            text=getattr(story, "clean_text", "") or "",
            trope=tropes[0] if tropes else None,
            tags=tropes,
        )


def load_casts(path: Path = CASTS_PATH) -> dict[str, dict[str, Any]]:
    """Load the sample casts. They are data, not production branches."""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


class ScriptAdapter:
    """Adapts a Catalog Row into a social-optimized micro-drama script."""

    def __init__(self, casts: dict[str, dict[str, Any]] | None = None):
        self._casts = casts if casts is not None else load_casts()

    def check_compliance(self, text: str) -> bool:
        """Verify text adheres to TikTok, Reels and Shorts SFW guidelines."""
        lower = text.lower()
        for pattern in EXPLICIT_TERMS:
            if re.search(pattern, lower):
                return False
        return True

    def sanitize_for_social(self, text: str) -> str:
        """Replace explicit terminology with high-tension romance phrasing."""
        result = text
        for pattern, sub in SENSORY_SUBSTITUTIONS:
            result = re.sub(pattern, sub, result, flags=re.IGNORECASE)
        return result

    def adapt_story(
        self, story: Any, *, cast: str | None = None
    ) -> MicroDramaScript:
        """Adapt a story into a script.

        ``cast`` selects a canned sample cast by name (``"elevator"``,
        ``"cabin"``, ``"hospital"``). Anything else gets the generic adapter.
        Selection is explicit so no production story receives a fabricated cast
        because of its title.
        """
        source = story if isinstance(story, AdaptationInput) else AdaptationInput.from_story(story)
        if cast is not None:
            if cast not in self._casts:
                raise KeyError(
                    f"unknown cast {cast!r}; available: {sorted(self._casts)}"
                )
            return self._build_from_cast(source, cast)
        return self._build_generic_adapted_script(source)

    def _build_from_cast(self, source: AdaptationInput, cast: str) -> MicroDramaScript:
        spec = self._casts[cast]
        dialogue = [
            DialogueLine(
                speaker=line["speaker"],
                voice_role=line["voice_role"],
                text=line["text"],
                emotion=line.get("emotion", "intense"),
                pause_after_sec=line.get("pause_after_sec", 0.25),
            )
            for line in spec["dialogue"]
        ]
        spoken = " ".join(line.text for line in dialogue)
        return MicroDramaScript(
            story_id=source.story_id,
            title=spec["title"],
            trope=spec["trope"],
            hook_headline=spec["hook_headline"],
            hook_first_line=spec["hook_first_line"],
            dialogue=dialogue,
            cliffhanger_line=spec["cliffhanger_line"],
            cta_text=spec["cta_text"],
            cta_subtext=spec["cta_subtext"],
            target_duration_sec=spec["target_duration_sec"],
            tags=list(spec["tags"]),
            compliance_verified=self.check_compliance(spoken),
        )

    def _build_generic_adapted_script(self, source: AdaptationInput) -> MicroDramaScript:
        clean_text = self.sanitize_for_social(source.text)
        sentences = [s.strip() for s in re.split(r"[.\n!?]+", clean_text) if len(s.strip()) > 10]
        hook = sentences[0] if sentences else "A secret that changed everything."

        dialogue = []
        for i, sentence in enumerate(sentences[:4]):
            speaker = "NARRATOR" if i == 0 else f"CHARACTER_{i}"
            role = "NARRATOR" if i == 0 else (
                "CHARACTER_DOMINANT" if i % 2 == 1 else "CHARACTER_SUBTLE"
            )
            dialogue.append(
                DialogueLine(
                    speaker=speaker,
                    voice_role=role,
                    text=sentence[:120],
                    emotion="intense",
                    pause_after_sec=0.25,
                )
            )

        spoken = " ".join(line.text for line in dialogue)
        return MicroDramaScript(
            story_id=source.story_id,
            title=source.title[:40],
            trope=source.trope or "Romance • Drama",
            hook_headline="THEY THOUGHT NO ONE WOULD FIND OUT",
            hook_first_line=hook[:70],
            dialogue=dialogue,
            cliffhanger_line="Find out what happened next.",
            cta_text="Listen on Project A • Uncensored Audio Drama",
            cta_subtext="Tap Link in Bio • Early Access",
            target_duration_sec=30.0,
            tags=["AudioDrama", "Romance", "ProjectA"],
            compliance_verified=self.check_compliance(spoken),
        )
