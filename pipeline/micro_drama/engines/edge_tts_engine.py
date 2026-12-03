"""edge-tts TTS adapter — free, local, no credentials.

This is the development and test engine. It is not the production voice (that is
Gemini); it exists so the pipeline can run without an API key and so tests have
something real to synthesise against.

Imports `edge_tts` lazily so the package imports cleanly when the optional
dependency is absent.
"""

from __future__ import annotations

import os

from pipeline.micro_drama.engines._audio import (
    duration_seconds,
    ffmpeg_available,
    normalize_wav,
    validate_clip,
)
from pipeline.micro_drama.tts import VoiceProfile

VOICE_PROFILES: dict[str, VoiceProfile] = {
    "NARRATOR": VoiceProfile("en-US-ChristopherNeural", "+0%", "-2Hz", "Warm narrator"),
    "CHARACTER_DOMINANT": VoiceProfile("en-US-GuyNeural", "-3%", "-3Hz", "Deep dominant"),
    "CHARACTER_SUBTLE": VoiceProfile("en-US-AndrewMultilingualNeural", "+0%", "+0Hz", "Soft tenor"),
    "CHARACTER_RIVAL": VoiceProfile("en-US-BrianMultilingualNeural", "+2%", "+1Hz", "Sharp rival"),
}


class EdgeTTSEngine:
    """Synthesizes with Microsoft Edge neural voices, locally."""

    name = "edge-tts"

    def __init__(self, voices: dict[str, VoiceProfile] | None = None):
        self._voices = voices or VOICE_PROFILES

    def available(self) -> bool:
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            return False
        return ffmpeg_available()

    def voices(self) -> dict[str, VoiceProfile]:
        return self._voices

    def profile_for(self, role: str) -> VoiceProfile:
        return self._voices.get(role) or self._voices["NARRATOR"]

    async def synthesize(self, text: str, role: str, output_path: str) -> float:
        import edge_tts

        profile = self.profile_for(role)
        temp_mp3 = output_path + ".tmp.mp3"
        await edge_tts.Communicate(
            text=text,
            voice=profile.voice,
            rate=profile.rate,
            pitch=profile.pitch,
        ).save(temp_mp3)
        try:
            normalize_wav(temp_mp3, output_path)
        finally:
            if os.path.exists(temp_mp3):
                os.remove(temp_mp3)
        validate_clip(output_path)
        return duration_seconds(output_path)
