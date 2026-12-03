"""Tests for the TTS and video seams.

Async stages are driven with `asyncio.run` so the suite needs no
pytest-asyncio dependency.

The point of these seams is that the composer and pipeline are independent of
the engine. These tests prove that with a stub engine: no edge-tts, no Gemini,
no network. One test (guarded) does a real ffmpeg render when the tools exist.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess

import pytest

from pipeline.micro_drama.audio_engine import AudioComposer
from pipeline.micro_drama.engines.edge_tts_engine import EdgeTTSEngine
from pipeline.micro_drama.engines.gemini_tts_engine import GeminiTTSEngine
from pipeline.micro_drama.models import DialogueLine, MicroDramaScript, OUTRO_SECONDS
from pipeline.micro_drama.renderers.ffmpeg_renderer import FfmpegRenderer
from pipeline.micro_drama.renderers.gemini_video_renderer import GeminiVideoRenderer
from pipeline.micro_drama.tts import TTSEngine, VoiceProfile

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


# ---------------------------------------------------------------------------
# A stub engine: proves the composer does not depend on any real engine
# ---------------------------------------------------------------------------


class StubEngine:
    """Writes a fixed-length silent WAV for each line. No network, no model."""

    name = "stub"

    def __init__(self, seconds: float = 0.4, amplitude: int = 8000):
        self.seconds = seconds
        self.amplitude = amplitude
        self.calls: list[tuple[str, str]] = []

    def available(self) -> bool:
        return True

    def voices(self) -> dict[str, VoiceProfile]:
        return {"NARRATOR": VoiceProfile("stub-voice")}

    def profile_for(self, role: str) -> VoiceProfile:
        return self.voices()["NARRATOR"]

    async def synthesize(self, text: str, role: str, output_path: str) -> float:
        self.calls.append((text, role))
        # A sine tone at a controlled level. ffmpeg's `sine` generator has its
        # own output level, so measure it and apply the gain that lands the peak
        # at the requested amplitude — otherwise the test's notion of "quiet" is
        # wrong and the assertion tests nothing.
        import math
        import re

        base = output_path + ".base.wav"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi",
                "-i", f"sine=frequency=220:sample_rate=44100:duration={self.seconds}",
                "-ac", "2", "-c:a", "pcm_s16le", base,
            ],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        detected = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", base, "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True,
        ).stderr
        match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?) dB", detected)
        base_db = float(match.group(1)) if match else -21.0
        target_db = 20 * math.log10(max(self.amplitude, 1) / 32768)
        subprocess.run(
            [
                "ffmpeg", "-y", "-i", base,
                "-af", f"volume={target_db - base_db:.2f}dB",
                "-ac", "2", "-c:a", "pcm_s16le", output_path,
            ],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        os.remove(base)
        return self.seconds


def _script(n_lines: int = 3) -> MicroDramaScript:
    return MicroDramaScript(
        story_id="s1",
        title="T",
        trope="Enemies to Lovers",
        hook_headline="H",
        hook_first_line="F",
        dialogue=[
            DialogueLine(speaker=f"S{i}", voice_role="NARRATOR", text=f"Line {i}.",
                         pause_after_sec=0.1)
            for i in range(n_lines)
        ],
        cliffhanger_line="C",
        tags=["AudioDrama"],
    )


# ---------------------------------------------------------------------------
# Protocol conformance
# ---------------------------------------------------------------------------


def test_both_engines_satisfy_the_tts_protocol():
    assert isinstance(EdgeTTSEngine(), TTSEngine)
    assert isinstance(GeminiTTSEngine(api_key="dummy"), TTSEngine)


def test_both_renderers_satisfy_the_video_protocol():
    from pipeline.micro_drama.video import VideoRenderer

    assert isinstance(FfmpegRenderer(), VideoRenderer)
    assert isinstance(GeminiVideoRenderer(api_key="dummy"), VideoRenderer)


def test_unknown_role_falls_back_to_narrator():
    engine = EdgeTTSEngine()
    assert engine.profile_for("NOBODY").voice == engine.profile_for("NARRATOR").voice


# ---------------------------------------------------------------------------
# Composer is engine-agnostic
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_audiobook_path_uses_injected_engine_and_has_no_outro(tmp_path):
    engine = StubEngine(seconds=0.3)
    composer = AudioComposer(engine=engine, work_dir=str(tmp_path))

    audio = asyncio.run(composer.compose(_script(3), output_filename="book.wav"))

    # The stub was driven once per line — the composer called the seam, not an engine.
    assert len(engine.calls) == 3
    assert audio.full_audio_path.endswith("book.wav")
    # 3 lines x 0.3s + 2 pauses x 0.1s + 0.5s trailing = ~1.6s (no 4.5s outro)
    assert audio.full_duration_sec == pytest.approx(1.6, abs=0.3)
    assert audio.dialogue_duration_sec == pytest.approx(1.1, abs=0.3)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_dialogue_path_includes_the_outro(tmp_path):
    engine = StubEngine(seconds=0.3)
    composer = AudioComposer(engine=engine, work_dir=str(tmp_path))

    audio = asyncio.run(composer.compose_dialogue(_script(2), output_filename="drama.wav"))

    # 2 lines + intro 0.5 + pause + outro 4.5 => clearly longer than audiobook
    assert audio.full_duration_sec > OUTRO_SECONDS


# ---------------------------------------------------------------------------
# Gemini adapter: request shape and parsing, no network
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeOpener:
    """Records requests; returns a canned AUDIO response."""

    def __init__(self, response_payload: dict, recorder: list):
        self.payload = response_payload
        self.recorder = recorder

    def __call__(self, request, timeout=None):
        self.recorder.append(request)
        import json

        return _FakeResponse(json.dumps(self.payload).encode())


def test_gemini_request_body_targets_audio_and_the_role_voice():
    engine = GeminiTTSEngine(api_key="k")
    body = engine._request_body("Hello there.", "CHARACTER_RIVAL")

    gen = body["generationConfig"]
    assert gen["responseModalities"] == ["AUDIO"]
    voice = gen["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
    assert voice == engine.profile_for("CHARACTER_RIVAL").voice


def test_gemini_extracts_and_wraps_pcm(tmp_path):
    import base64
    import wave

    pcm = b"\x00\x01" * 2400  # 0.1s of 24kHz mono s16le
    engine = GeminiTTSEngine(api_key="k")
    engine._post = lambda url, payload: {
        "candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(pcm).decode()}}]}}]
    }
    # Stub the ffmpeg normalise/measure so this stays a pure parsing test.
    import pipeline.micro_drama.engines.gemini_tts_engine as mod

    raw_holder = {}

    def fake_write(pcm_bytes, path):
        raw_holder["path"] = path
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm_bytes)
        return path

    engine._write_wav = staticmethod(fake_write)  # type: ignore[assignment]
    mod.normalize_wav = lambda src, dst: dst  # type: ignore[assignment]
    mod.duration_seconds = lambda p: 0.1  # type: ignore[assignment]
    # ffmpeg is stubbed, so there is no real file to validate; validation has
    # its own tests in test_audio_validation.py.
    mod.validate_clip = lambda p, **kw: None  # type: ignore[assignment]

    dur = asyncio.run(engine.synthesize("hi", "NARRATOR", str(tmp_path / "out.wav")))
    assert dur == 0.1
    assert raw_holder["path"].endswith(".24k.wav")


def test_gemini_unavailable_without_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert GeminiTTSEngine().available() is False


def test_gemini_resolves_key_at_call_time(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    engine = GeminiTTSEngine()
    assert engine.available() is False
    monkeypatch.setenv("GEMINI_API_KEY", "abc")
    assert engine.api_key == "abc"


def test_gemini_missing_audio_raises():
    with pytest.raises(RuntimeError, match="no inlineData"):
        GeminiTTSEngine._extract_pcm({"candidates": [{"content": {"parts": [{"text": "hi"}]}}]})


# ---------------------------------------------------------------------------
# Gemini video renderer: operation polling with fakes
# ---------------------------------------------------------------------------


def test_gemini_video_polls_until_done_and_downloads():
    sleeps: list[float] = []
    responses = [
        {"name": "operations/abc"},                          # submit
        {"name": "operations/abc", "done": False},           # poll 1
        {"name": "operations/abc", "done": True,
         "response": {"videos": [{"uri": "https://x/v.mp4"}]}},  # poll 2
    ]

    class Opener:
        def __init__(self):
            self.calls = 0

        def __call__(self, request, timeout=None):
            payload = responses[self.calls]
            self.calls += 1
            import json

            return _FakeResponse(json.dumps(payload).encode())

    downloaded: list[tuple[str, str]] = []
    from pipeline.micro_drama.models import MicroDramaScript

    renderer = GeminiVideoRenderer(
        api_key="k",
        _opener=Opener(),
        _sleep=sleeps.append,
        _download=lambda uri, out: downloaded.append((uri, out)) or out,
    )
    # ffmpeg is not involved in this test; stub the mux and assert it was called
    # with the pipeline audio.
    muxed = []
    renderer._mux_audio = (
        lambda video, audio, out: muxed.append((video, audio, out)) or out
    )
    script = MicroDramaScript(
        story_id="1", title="T", trope="X", hook_headline="H", hook_first_line="F",
        dialogue=[], cliffhanger_line="C",
    )
    out = renderer.render(
        script=script, audio_path="a.wav", duration_sec=30.0,
        dialogue_duration_sec=25.0, subtitle_path=None, output_path="/tmp/v.mp4",
    )
    assert out == "/tmp/v.mp4"
    # The silent download is a staging file; the mux writes the final path.
    assert downloaded == [("https://x/v.mp4", "/tmp/v.mp4.silent.mp4")]
    # The pipeline audio was muxed in, not dropped.
    assert muxed == [("/tmp/v.mp4.silent.mp4", "a.wav", "/tmp/v.mp4")]
    assert len(sleeps) == 1  # slept once between the two polls


def test_gemini_video_requires_key(monkeypatch):
    # .env may supply a real key, so clear it explicitly: this test is about the
    # no-key path, not about what happens to be configured on the machine.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    renderer = GeminiVideoRenderer(api_key=None)
    script = MicroDramaScript(
        story_id="1", title="T", trope="X", hook_headline="H", hook_first_line="F",
        dialogue=[], cliffhanger_line="C",
    )
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        renderer.render(
            script=script, audio_path="a.wav", duration_sec=1.0,
            dialogue_duration_sec=1.0, subtitle_path=None, output_path="/tmp/x.mp4",
        )


# ---------------------------------------------------------------------------
# Final mix is loudness-normalised, so deliveries are level-consistent
# ---------------------------------------------------------------------------


def _peak_dbfs(path: str) -> float:
    """Peak level of a WAV in dBFS, measured with ffprobe/ffmpeg."""
    import re

    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", path, "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True,
    ).stderr
    match = re.search(r"max_volume:\s*(-?\d+(?:\.\d+)?) dB", out)
    assert match, out[-400:]
    return float(match.group(1))


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_compose_normalises_the_final_mix(tmp_path):
    """Per-clip normalisation is not enough: a quiet clip must not leave the mix low."""
    # A very quiet stub: -30 dBFS-ish before normalisation.
    engine = StubEngine(seconds=0.4, amplitude=100)
    composer = AudioComposer(engine=engine, work_dir=str(tmp_path))

    audio = asyncio.run(composer.compose(_script(2), output_filename="book.wav"))

    peak = _peak_dbfs(audio.full_audio_path)
    # Mix target is about -3 dBFS; accept a couple of dB either side.
    assert -8.0 <= peak <= 0.0, peak


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_compose_dialogue_mix_is_level_consistent_too(tmp_path):
    engine = StubEngine(seconds=0.4, amplitude=100)
    composer = AudioComposer(engine=engine, work_dir=str(tmp_path))

    audio = asyncio.run(composer.compose_dialogue(_script(2), output_filename="drama.wav"))
    peak = _peak_dbfs(audio.full_audio_path)
    assert -10.0 <= peak <= 0.0, peak


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_gemini_renderer_muxes_the_pipeline_audio(tmp_path):
    """A Gemini render must not be returned silent.

    Regression (PR finding): the renderer downloaded and returned the MP4
    without pairing the audio the pipeline had just produced, so Gemini-backed
    videos had no sound.
    """
    # A tiny silent video and a tone, both real files.
    video = tmp_path / "pic.mp4"
    audio = tmp_path / "aud.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:a", "pcm_s16le", str(audio)],
        check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    out = tmp_path / "muxed.mp4"
    GeminiVideoRenderer._mux_audio(str(video), str(audio), str(out))

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
         "-of", "csv=p=0", str(out)],
        capture_output=True, text=True,
    ).stdout
    assert "video" in probe and "audio" in probe, probe


@pytest.mark.parametrize("bad", ["../../etc/evil", "/etc/passwd", "..", "a/../../b", "", None])
def test_story_id_cannot_escape_the_output_directory(bad):
    """A traversal-shaped story id must not write outside output_dir.

    Regression (Sonar S8707): story_id came from caller data and was joined
    straight into the output path.
    """
    from pipeline.micro_drama.pipeline_runner import _safe_component

    composed = _safe_component(bad)
    assert composed                      # never empty
    assert "/" not in composed           # a single component
    assert ".." not in composed          # cannot walk up
    assert not composed.startswith(".")


def test_safe_relative_path_keeps_components_inside(tmp_path):
    from pipeline.micro_drama.pipeline_runner import _safe_relative_path

    out = _safe_relative_path("../../etc/passwd")
    assert ".." not in out.split(os.sep)
    assert not out.startswith(os.sep)
