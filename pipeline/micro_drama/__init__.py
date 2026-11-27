"""
Micro-Dramas Content Pipeline for Project A.
Story-to-script adaptation, pluggable TTS (edge-tts for dev, Gemini for
production), kinetic subtitle styling, and optional 9:16 vertical video.

The common path is story -> short audiobook and never touches video code.
"""

from pipeline.micro_drama.models import (
    DialogueLine,
    MicroDramaScript,
    AudioClip,
    ComposedAudio,
    SubtitleCue,
)
from pipeline.micro_drama.script_adapter import ScriptAdapter
from pipeline.micro_drama.tts import TTSEngine, VoiceProfile, ROLES
from pipeline.micro_drama.audio_engine import AudioComposer
from pipeline.micro_drama.engines.edge_tts_engine import EdgeTTSEngine
from pipeline.micro_drama.caption_styler import CaptionStyler
from pipeline.micro_drama.video import VideoRenderer
from pipeline.micro_drama.video_compositor import VideoCompositor
from pipeline.micro_drama.renderers.ffmpeg_renderer import FfmpegRenderer
from pipeline.micro_drama.pipeline_runner import (
    AudioResult,
    MicroDramaPipeline,
    MicroDramaResult,
)

# Backwards-compatible alias: callers used AudioEngine; it is now AudioComposer,
# which takes an engine instead of hardcoding edge-tts.
AudioEngine = AudioComposer

__all__ = [
    "DialogueLine",
    "MicroDramaScript",
    "AudioClip",
    "ComposedAudio",
    "SubtitleCue",
    "ScriptAdapter",
    "TTSEngine",
    "VoiceProfile",
    "ROLES",
    "AudioComposer",
    "AudioEngine",
    "EdgeTTSEngine",
    "CaptionStyler",
    "VideoRenderer",
    "VideoCompositor",
    "FfmpegRenderer",
    "AudioResult",
    "MicroDramaPipeline",
    "MicroDramaResult",
]
