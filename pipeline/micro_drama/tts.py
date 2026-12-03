"""The TTS seam for the micro-drama pipeline.

`AudioComposer` (assembly, pauses, mixing) does not know which engine speaks.
It takes a `TTSEngine` and calls `synthesize`. Two real adapters justify the
seam:

- `engines/edge_tts_engine.py` — free, local, no credentials. For dev and tests.
- `engines/gemini_tts_engine.py` — the production voice.

Adding a third (ElevenLabs, a local model) means writing one adapter, not
editing the composer.

Every engine writes **44.1 kHz stereo 16-bit PCM WAV** to the path it is given
and returns the clip duration in seconds, so the composer can concatenate the
output of any engine without branching on which one produced it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class VoiceProfile:
    """How one character role should sound in a specific engine.

    ``voice`` is engine-native (an edge-tts short name, a Gemini prebuilt voice
    name, ...). ``rate``/``pitch`` are advisory: engines that do not support them
    ignore them rather than erroring.
    """

    voice: str
    rate: str = "+0%"
    pitch: str = "+0Hz"
    label: str = ""


@runtime_checkable
class TTSEngine(Protocol):
    """What the audio composer needs from a speech engine."""

    name: str

    def available(self) -> bool:
        """True when this engine can actually synthesize right now.

        Credential-free engines return True; API engines return False when
        their key or client is missing, so callers can fall back explicitly
        instead of hitting an error mid-render.
        """

    def voices(self) -> dict[str, VoiceProfile]:
        """Role -> profile map. Unknown roles fall back to ``NARRATOR``."""

    async def synthesize(self, text: str, role: str, output_path: str) -> float:
        """Write normalized WAV audio for ``text`` and return its duration."""

    def profile_for(self, role: str) -> VoiceProfile:
        """The profile for ``role``, falling back to the narrator's."""
        voices = self.voices()
        return voices.get(role) or voices["NARRATOR"]


# Canonical role names. Scripts reference these; engines map them to voices.
ROLES = ("NARRATOR", "CHARACTER_DOMINANT", "CHARACTER_SUBTLE", "CHARACTER_RIVAL")
