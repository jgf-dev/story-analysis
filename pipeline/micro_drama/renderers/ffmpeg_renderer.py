"""Local video renderer: PIL overlays + ASS captions + ffmpeg.

This is the existing compositor behind the `VideoRenderer` seam. It does not use
fonts or ffmpeg unless `render` is actually called, so importing it stays cheap
and it can be used in a video-less deployment.
"""

from __future__ import annotations

import os
from typing import Dict, Optional

from pipeline.micro_drama.models import MicroDramaScript
from pipeline.micro_drama.video_compositor import DEFAULT_HANDLES, VideoCompositor


class FfmpegRenderer:
    """Renders 9:16 vertical MP4 locally with PIL text and ASS burn-in."""

    name = "ffmpeg"

    def __init__(
        self,
        work_dir: str | None = None,
        handles: Optional[Dict[str, str]] = None,
    ):
        # Resolve lazily: the compositor creates a private temp dir when this is
        # None, so no shared world-writable path is used.
        self.work_dir = work_dir
        self.handles = handles

    def available(self) -> bool:
        from pipeline.micro_drama.engines._audio import ffmpeg_available

        if not ffmpeg_available():
            return False
        try:
            from PIL import Image  # noqa: F401
        except ImportError:
            return False
        return True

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
        if subtitle_path is None:
            raise ValueError("the ffmpeg renderer burns in subtitles; subtitle_path is required")
        if self.work_dir:
            os.makedirs(self.work_dir, exist_ok=True)
        compositor = VideoCompositor(work_dir=self.work_dir)
        compositor.compose_video(
            script=script,
            audio_path=audio_path,
            duration_sec=duration_sec,
            subtitle_path=subtitle_path,
            output_path=output_path,
            dialogue_duration_sec=dialogue_duration_sec,
            handles=self.handles or DEFAULT_HANDLES,
        )
        return output_path
