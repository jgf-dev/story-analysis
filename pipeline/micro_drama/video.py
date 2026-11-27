"""The video-render seam.

Video is optional. The common path is story -> short audiobook, which never
touches this module. When video *is* wanted, the format and tooling vary:

- `FfmpegRenderer` (in `renderers/`) — the local PIL + ASS + ffmpeg pipeline
  already here. Offline, deterministic, testable.
- Gemini Omni — prompt-driven MP4 generation over HTTPS.
- Revideo / Motion Canvas (TypeScript) or Shotstack / Motionflare (HTTP) — these
  are *not* Python, so they do not become adapters here. They are separate
  services that consume a rendered script; `MicroDramaScript.to_dict()` is the
  contract they read.

`VideoRenderer` is therefore deliberately narrow: given a script, its audio and
(when available) captions, produce a video file. Two adapters justify the seam
today (local ffmpeg and Gemini Omni), and the non-Python tools sit outside it.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pipeline.micro_drama.models import MicroDramaScript


@runtime_checkable
class VideoRenderer(Protocol):
    """What the pipeline needs from a video backend."""

    name: str

    def available(self) -> bool:
        """True when this renderer can produce a file right now."""

    def render(
        self,
        *,
        script: MicroDramaScript,
        audio_path: str,
        duration_sec: float,
        dialogue_duration_sec: float,
        subtitle_path: str | None,
        output_path: str,
    ) -> str:
        """Render a video and return its path."""
