"""Micro-drama pipeline: story -> script -> audio (-> video).

The stages are independent, so the common path never touches video code:

    script = adapter.adapt_story(story)
    audio  = await pipeline.produce_audio(script)      # audiobook path
    video  = pipeline.render_video(script, audio)      # optional

Engine and renderer are injected, and default to something that works offline:
edge-tts for audio, the local ffmpeg renderer for video. Swap in
`GeminiTTSEngine` for the production voice, `GeminiVideoRenderer` for Omni.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from pipeline.micro_drama.audio_engine import AudioComposer
from pipeline.micro_drama.caption_styler import CaptionStyler
from pipeline.micro_drama.engines.edge_tts_engine import EdgeTTSEngine
from pipeline.micro_drama.models import ComposedAudio, MicroDramaScript
from pipeline.micro_drama.renderers.ffmpeg_renderer import FfmpegRenderer
from pipeline.micro_drama.script_adapter import ScriptAdapter
from pipeline.micro_drama.tts import TTSEngine
from pipeline.micro_drama.video import VideoRenderer
from pipeline.micro_drama.video_compositor import DEFAULT_HANDLES


def _safe_component(value: object, fallback: str = "story") -> str:
    """A filesystem-safe single path component.

    ``story_id`` and ``sub_dir`` come from caller-supplied data (CLI args, story
    dicts), and are joined straight into output paths. Without this a value like
    ``../../etc/passwd`` would write outside the output directory. Keeps only
    ``[A-Za-z0-9._-]``, rejects ``.``/``..``, and bounds the length.
    """
    text = str(value) if value is not None else ""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", text)
    # Collapse dot runs so no component is or contains "..":
    # "a/../../b" -> "a_.._.._b" -> "a_b"; ".." -> "" -> fallback.
    cleaned = re.sub(r"\.{2,}", "_", cleaned).strip("._-")
    if not cleaned:
        return fallback
    return cleaned[:120]


def _safe_relative_path(value: object) -> str:
    """Sanitise each component of a relative path such as ``batch/id``."""
    parts = [p for p in str(value or "").replace("\\", "/").split("/") if p]
    if not parts:
        return _safe_component(value)
    return os.path.join(*(_safe_component(p) for p in parts))


@dataclass
class AudioResult:
    """A produced audio track and where things landed."""

    story_id: str
    title: str
    script: Dict[str, Any]
    audio_path: str
    duration_sec: float
    cues: list[Dict[str, Any]]
    compliance_verified: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "story_id": self.story_id,
            "title": self.title,
            "script": self.script,
            "audio_path": self.audio_path,
            "duration_sec": round(self.duration_sec, 2),
            "cues": self.cues,
            "compliance_verified": self.compliance_verified,
        }


@dataclass
class MicroDramaResult:
    story_id: str
    title: str
    trope: str
    hook_headline: str
    script: Dict[str, Any]
    audio_path: str
    ass_subtitle_path: Optional[str]
    srt_subtitle_path: Optional[str]
    video_path: Optional[str]
    duration_sec: float
    file_size_bytes: int
    social_copy: Dict[str, Any]
    compliance_verified: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "story_id": self.story_id,
            "title": self.title,
            "trope": self.trope,
            "hook_headline": self.hook_headline,
            "script": self.script,
            "audio_path": self.audio_path,
            "ass_subtitle_path": self.ass_subtitle_path,
            "srt_subtitle_path": self.srt_subtitle_path,
            "video_path": self.video_path,
            "duration_sec": round(self.duration_sec, 2),
            "file_size_bytes": self.file_size_bytes,
            "social_copy": self.social_copy,
            "compliance_verified": self.compliance_verified,
        }


class MicroDramaPipeline:
    """Story -> script -> audio, with optional video."""

    def __init__(
        self,
        output_dir: str = "data/output/micro_dramas",
        handles: Optional[Dict[str, str]] = None,
        *,
        tts_engine: TTSEngine | None = None,
        video_renderer: VideoRenderer | None = None,
    ):
        self.output_dir = output_dir
        os.makedirs(self.output_dir, exist_ok=True)
        self.handles = {**DEFAULT_HANDLES, **(handles or {})}

        self.script_adapter = ScriptAdapter()
        self.caption_styler = CaptionStyler(safe_margin_v=460)
        self.tts_engine = tts_engine or EdgeTTSEngine()
        self.video_renderer = video_renderer or FfmpegRenderer(handles=self.handles)

    def _generate_social_copy(self, script: MicroDramaScript) -> Dict[str, Any]:
        """Platform-tailored captions. Tags and CTA come from the script."""
        micro_ig = self.handles["micro_drama_ig"]
        micro_x = self.handles["micro_drama_x"]
        proj_a_ig = self.handles["project_a_ig"]
        proj_a_x = self.handles["project_a_x"]

        script_tags = " ".join(f"#{tag}" for tag in script.tags)

        ig_caption = (
            f"\"{script.hook_first_line}\"\n\n"
            f"{script.cliffhanger_line}\n\n"
            f"🎧 {script.cta_text}\n"
            f"🔗 {script.cta_subtext}\n\n"
            f"Follow @{micro_ig.lstrip('@')} for daily romantic micro-dramas.\n"
            f"Destination app: @{proj_a_ig.lstrip('@')}\n\n"
            f"#PinnedAndTackled #ProjectA {script_tags}"
        )
        x_caption = (
            f"\"{script.hook_first_line}\"\n\n"
            f"{script.cliffhanger_line}\n\n"
            f"{script.cta_text} ({proj_a_x}).\n"
            f"Link in bio 🔗\n\n"
            f"{script_tags}"
        )
        return {
            "instagram_and_bluesky": ig_caption,
            "x_twitter": x_caption,
            "cta_link_text": script.cta_text,
            "hashtags": ["#PinnedAndTackled", "#ProjectA", *[f"#{tag}" for tag in script.tags]],
            "target_handles": {
                "micro_drama_instagram": micro_ig,
                "micro_drama_bluesky": self.handles["micro_drama_bluesky"],
                "micro_drama_x": micro_x,
                "project_a_instagram": proj_a_ig,
                "project_a_x": proj_a_x,
            },
        }

    # -- stage 1: story -> script -------------------------------------------
    def adapt(self, story: Any, *, cast: Optional[str] = None) -> MicroDramaScript:
        return self.script_adapter.adapt_story(story, cast=cast)

    # -- stage 2: script -> audio (the audiobook path) ----------------------
    async def produce_audio(
        self,
        script: MicroDramaScript,
        work_dir: str,
        *,
        audiobook: bool = True,
    ) -> ComposedAudio:
        """Synthesize the track. ``audiobook=True`` is clean narration, no ambient."""
        composer = AudioComposer(engine=self.tts_engine, work_dir=work_dir)
        safe_id = _safe_component(script.story_id)
        filename = f"{safe_id}_{'audiobook' if audiobook else 'dialogue'}.wav"
        if audiobook:
            return await composer.compose(script, output_filename=filename)
        return await composer.compose_dialogue(script, output_filename=filename)

    # -- stage 3: (script, audio) -> video, optional ------------------------
    def render_video(
        self,
        script: MicroDramaScript,
        audio: ComposedAudio,
        work_dir: str,
        *,
        subtitles: bool = True,
    ) -> tuple[str, Optional[str], Optional[str]]:
        """Render a video. Returns (video_path, ass_path, srt_path).

        Subtitles are written only by the local ffmpeg renderer; a renderer that
        composes its own picture (Gemini Omni) gets ``subtitle_path=None``.
        """
        ass_path = srt_path = None
        subtitle_path = None
        safe_id = _safe_component(script.story_id)
        if subtitles:
            ass_path = os.path.join(work_dir, f"{safe_id}_subtitles.ass")
            srt_path = os.path.join(work_dir, f"{safe_id}_subtitles.srt")
            self.caption_styler.build_ass_subtitles(audio.cues, ass_path)
            self.caption_styler.build_srt_subtitles(audio.cues, srt_path)
            if self.video_renderer.name == "ffmpeg":
                subtitle_path = ass_path

        video_path = self.video_renderer.render(
            script=script,
            audio_path=audio.full_audio_path,
            duration_sec=audio.full_duration_sec,
            dialogue_duration_sec=audio.dialogue_duration_sec,
            subtitle_path=subtitle_path,
            output_path=os.path.join(work_dir, f"{safe_id}_micro_drama.mp4"),
        )
        return video_path, ass_path, srt_path

    @staticmethod
    def _write_script(script: MicroDramaScript, work_dir: str) -> str:
        # Sanitise: script.story_id may come from caller data, and this path is
        # the one Sonar flagged for traversal.
        path = os.path.join(work_dir, f"{_safe_component(script.story_id)}_script.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(script.to_dict(), f, indent=2)
        return path

    # -- composition --------------------------------------------------------
    async def process_story(
        self,
        story_data: Dict[str, Any],
        sub_dir: Optional[str] = None,
        cast: Optional[str] = None,
        *,
        with_video: bool = True,
    ) -> MicroDramaResult:
        """Full micro-drama run. Set ``with_video=False`` for an audiobook only."""
        story_id = _safe_component(story_data.get("id", "custom_story"))
        work_dir = os.path.join(
            self.output_dir, _safe_relative_path(sub_dir) if sub_dir else story_id
        )
        os.makedirs(work_dir, exist_ok=True)

        script = self.adapt(story_data, cast=cast)
        self._write_script(script, work_dir)
        audio = await self.produce_audio(script, work_dir, audiobook=not with_video)

        video_path = ass_path = srt_path = None
        file_size = 0
        if with_video:
            video_path, ass_path, srt_path = self.render_video(script, audio, work_dir)
            file_size = os.path.getsize(video_path)

        return MicroDramaResult(
            story_id=str(story_id),
            title=script.title,
            trope=script.trope,
            hook_headline=script.hook_headline,
            script=script.to_dict(),
            audio_path=audio.full_audio_path,
            ass_subtitle_path=ass_path,
            srt_subtitle_path=srt_path,
            video_path=video_path,
            duration_sec=audio.full_duration_sec,
            file_size_bytes=file_size,
            social_copy=self._generate_social_copy(script),
            compliance_verified=script.compliance_verified,
        )

    async def produce_audiobook(
        self,
        story_data: Dict[str, Any],
        sub_dir: Optional[str] = None,
        cast: Optional[str] = None,
    ) -> AudioResult:
        """The common path: story -> short audiobook. Never touches video code."""
        story_id = _safe_component(story_data.get("id", "custom_story"))
        work_dir = os.path.join(
            self.output_dir, _safe_relative_path(sub_dir) if sub_dir else story_id
        )
        os.makedirs(work_dir, exist_ok=True)

        script = self.adapt(story_data, cast=cast)
        self._write_script(script, work_dir)
        audio = await self.produce_audio(script, work_dir, audiobook=True)

        return AudioResult(
            story_id=str(story_id),
            title=script.title,
            script=script.to_dict(),
            audio_path=audio.full_audio_path,
            duration_sec=audio.full_duration_sec,
            cues=[
                {
                    "index": c.index,
                    "start_sec": round(c.start_sec, 2),
                    "end_sec": round(c.end_sec, 2),
                    "speaker": c.speaker,
                    "text": c.text,
                }
                for c in audio.cues
            ],
            compliance_verified=script.compliance_verified,
        )

    async def process_batch(
        self,
        stories: List[Dict[str, Any]],
        batch_id: str = "batch_001",
        *,
        with_video: bool = True,
    ) -> Dict[str, Any]:
        """Batch run, emitting a manifest for human review."""
        results: List[MicroDramaResult] = []
        for story in stories:
            results.append(
                await self.process_story(
                    story,
                    sub_dir=os.path.join(
                        _safe_component(batch_id), _safe_component(story.get("id", "story"))
                    ),
                    with_video=with_video,
                )
            )

        manifest = {
            "batch_id": batch_id,
            "status": "ready_for_user_approval",
            "with_video": with_video,
            "tts_engine": getattr(self.tts_engine, "name", "unknown"),
            "item_count": len(results),
            "items": [r.to_dict() for r in results],
        }
        manifest_path = os.path.join(self.output_dir, f"{_safe_component(batch_id)}_manifest.json")
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2)
        return manifest


async def main():
    import argparse

    parser = argparse.ArgumentParser(description="Micro-drama / audiobook CLI")
    parser.add_argument("--story-id", required=True)
    parser.add_argument("--cast", default=None, help="Canned sample cast (elevator|cabin|hospital)")
    parser.add_argument("--output-dir", default="data/output/micro_dramas")
    parser.add_argument("--engine", choices=["edge-tts", "gemini"], default="edge-tts")
    parser.add_argument("--video", action="store_true", help="Also render video (default: audio only)")
    parser.add_argument("--video-backend", choices=["ffmpeg", "gemini-omni"], default="ffmpeg")
    args = parser.parse_args()

    if args.engine == "gemini":
        from pipeline.micro_drama.engines.gemini_tts_engine import GeminiTTSEngine

        engine: TTSEngine = GeminiTTSEngine()
    else:
        engine = EdgeTTSEngine()

    renderer: VideoRenderer | None = None
    if args.video and args.video_backend == "gemini-omni":
        from pipeline.micro_drama.renderers.gemini_video_renderer import GeminiVideoRenderer

        renderer = GeminiVideoRenderer()
    elif args.video:
        renderer = FfmpegRenderer()

    pipeline = MicroDramaPipeline(
        output_dir=args.output_dir,
        tts_engine=engine,
        video_renderer=renderer,
    )
    result = await pipeline.process_story(
        {"id": args.story_id}, cast=args.cast, with_video=args.video
    )
    print(f"audio: {result.audio_path} ({result.duration_sec}s)")
    if result.video_path:
        print(f"video: {result.video_path} ({result.file_size_bytes} bytes)")


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
