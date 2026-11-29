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

# `pipeline_runner` is resolved lazily in __getattr__ rather than imported here.
# Importing it eagerly means `python -m pipeline.micro_drama.pipeline_runner`
# finds the module already in sys.modules and runpy warns that this "may result
# in unpredictable behaviour". Same code either way; the lazy import just keeps
# that invocation clean.

_LAZY = {"MicroDramaPipeline", "MicroDramaResult", "AudioResult"}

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


def __getattr__(name: str):
    if name in _LAZY:
        from pipeline.micro_drama import pipeline_runner

        return getattr(pipeline_runner, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
