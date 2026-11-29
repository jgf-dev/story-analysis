"""Gemini TTS adapter — the production voice.

Calls the Gemini API's TTS model (``generateContent`` with an AUDIO response
modality) over plain HTTPS using the standard library, so this module adds **no
runtime dependency**. That keeps the micro-drama core installable with only
``edge-tts`` (dev) and ``pillow`` (video), which is what makes it extractable
into a small standalone repo.

Gemini returns raw 24 kHz mono signed-16 PCM inside ``inlineData.data``. This
module wraps it in a WAV container (stdlib ``wave``) and hands it to the shared
ffmpeg normaliser, so the composer receives the same 44.1 kHz stereo PCM every
engine produces.

Auth: ``GEMINI_API_KEY`` (or ``GOOGLE_API_KEY``), read at call time so tests and
the UI can check ``available()`` without a key present.

Model/voice defaults follow the Gemini TTS surface: ``gemini-3.8-flash-tts`` and
prebuilt voices such as ``Kore`` (firm, warm) and ``Puck`` (upbeat). Voice names
are configurable per role.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
import wave

from pipeline.micro_drama.engines._audio import (
    duration_seconds,
    ffmpeg_available,
    normalize_wav,
    validate_clip,
)
from pipeline.micro_drama.tts import VoiceProfile

DEFAULT_MODEL = "gemini-3.8-flash-tts"
DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta"

# Gemini's TTS out is fixed 24 kHz mono 16-bit PCM.
_GEMINI_SAMPLE_RATE = 24000
_GEMINI_CHANNELS = 1
_GEMINI_SAMPWIDTH = 2

# Prebuilt Gemini voices mapped onto the pipeline's role names. These describe
# timbre, not gender: the engine speaks whatever the model produces.
VOICE_PROFILES: dict[str, VoiceProfile] = {
    "NARRATOR": VoiceProfile("Kore", label="Firm, warm narrator"),
    "CHARACTER_DOMINANT": VoiceProfile("Charon", label="Deep, deliberate"),
    "CHARACTER_SUBTLE": VoiceProfile("Aoede", label="Light, easy"),
    "CHARACTER_RIVAL": VoiceProfile("Fenrir", label="Excitable, sharp"),
}


class GeminiTTSEngine:
    """Synthesizes speech with the Gemini API."""

    name = "gemini"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        voices: dict[str, VoiceProfile] | None = None,
        timeout_sec: float = 120.0,
        *,
        _opener=None,
    ):
        self._api_key_override = api_key
        self.model = model
        self.endpoint = endpoint.rstrip("/")
        self._voices = voices or VOICE_PROFILES
        self.timeout_sec = timeout_sec
        # Injectable for tests; defaults to urllib's opener.
        self._opener = _opener or urllib.request.urlopen

    @property
    def api_key(self) -> str | None:
        """Resolved at call time so the key can be added after construction."""
        return self._api_key_override or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")

    def available(self) -> bool:
        return bool(self.api_key) and ffmpeg_available()

    def voices(self) -> dict[str, VoiceProfile]:
        return self._voices

    def profile_for(self, role: str) -> VoiceProfile:
        return self._voices.get(role) or self._voices["NARRATOR"]

    def _request_body(self, text: str, role: str) -> dict:
        profile = self.profile_for(role)
        return {
            "contents": [{"parts": [{"text": text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": profile.voice}
                    }
                },
            },
        }

    def _post(self, url: str, payload: dict) -> dict:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                # Header auth keeps the key out of the URL and out of logs.
                "x-goog-api-key": self.api_key or "",
            },
            method="POST",
        )
        with self._opener(request, timeout=self.timeout_sec) as response:
            return json.loads(response.read().decode("utf-8"))

    @staticmethod
    def _extract_pcm(response: dict) -> bytes:
        """Pull the base64 PCM payload out of a generateContent AUDIO response."""
        try:
            parts = response["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Gemini TTS response had no audio parts: {exc}") from exc
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])
        raise RuntimeError("Gemini TTS response contained no inlineData audio")

    @staticmethod
    def _write_wav(pcm: bytes, path: str) -> str:
        """Wrap raw 24 kHz mono s16le PCM in a WAV container."""
        with wave.open(path, "wb") as wav:
            wav.setnchannels(_GEMINI_CHANNELS)
            wav.setsampwidth(_GEMINI_SAMPWIDTH)
            wav.setframerate(_GEMINI_SAMPLE_RATE)
            wav.writeframes(pcm)
        return path

    async def synthesize(self, text: str, role: str, output_path: str) -> float:
        if not self.api_key:
            raise RuntimeError(
                "Gemini TTS needs GEMINI_API_KEY (or GOOGLE_API_KEY); "
                "set it, or use the edge-tts engine."
            )
        url = f"{self.endpoint}/models/{self.model}:generateContent"
        response = self._post(url, self._request_body(text, role))
        pcm = self._extract_pcm(response)

        raw_wav = output_path + ".24k.wav"
        self._write_wav(pcm, raw_wav)
        try:
            normalize_wav(raw_wav, output_path)
        finally:
            if os.path.exists(raw_wav):
                os.remove(raw_wav)
        validate_clip(output_path)
        return duration_seconds(output_path)
