"""Audio validation tests.

Regression: a corrupt edge-tts clip was concatenated into the audiobook with no
check, so a listener heard glitches and nothing upstream complained.

The guard checks only properties with unambiguous definitions: the file decodes,
is long enough, and is not clipped. A discontinuity heuristic was attempted and
deliberately removed -- see the comment in `validate_clip` for why simple
statistics cannot separate corrupt from merely hot audio.
"""

from __future__ import annotations

import array
import math
import wave

import pytest

from pipeline.micro_drama.engines._audio import (
    CLIP_RUN_SAMPLES,
    AudioValidationError,
    validate_clip,
)


def _write_wav(path, samples, *, rate=44100, channels=1):
    data = array.array("h", (int(v) for v in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())
    return str(path)


def _tone(n=44100, amplitude=8000, freq=220.0, rate=44100):
    return [int(amplitude * math.sin(2 * math.pi * freq * (i / rate))) for i in range(n)]


def test_accepts_clean_tone(tmp_path):
    validate_clip(_write_wav(tmp_path / "ok.wav", _tone()))


def test_accepts_stereo(tmp_path):
    mono = _tone()
    stereo = [v for v in mono for _ in range(2)]
    validate_clip(_write_wav(tmp_path / "st.wav", stereo, channels=2))


def test_accepts_band_limited_high_frequency_audio(tmp_path):
    """A 3 kHz tone at 24 kHz flips sign every sample; that is not corruption."""
    rate, freq, amp = 24000, 3000.0, 12000
    samples = [int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(rate // 2)]
    validate_clip(_write_wav(tmp_path / "hf.wav", samples, rate=rate))


def test_accepts_a_loud_passage(tmp_path):
    """Near full scale on isolated samples is a peak, not clipping."""
    samples = _tone(amplitude=32000)
    samples[100] = 32767
    validate_clip(_write_wav(tmp_path / "peak.wav", samples))


def test_rejects_sustained_clipping(tmp_path):
    samples = [32767] * 44100
    with pytest.raises(AudioValidationError, match="clipped"):
        validate_clip(_write_wav(tmp_path / "clip.wav", samples))


def test_clip_run_threshold_is_short(tmp_path):
    """A run of CLIP_RUN_SAMPLES full-scale samples is clipping; one is not."""
    assert 2 <= CLIP_RUN_SAMPLES <= 64
    samples = _tone(amplitude=5000)
    for i in range(200, 200 + CLIP_RUN_SAMPLES):
        samples[i] = 32767
    with pytest.raises(AudioValidationError, match="clipped"):
        validate_clip(_write_wav(tmp_path / "shortclip.wav", samples))


def test_rejects_too_short(tmp_path):
    with pytest.raises(AudioValidationError, match="only"):
        validate_clip(_write_wav(tmp_path / "short.wav", _tone(n=441)))


def test_rejects_unreadable_file(tmp_path):
    path = tmp_path / "notwav.wav"
    path.write_bytes(b"this is not a wav file")
    with pytest.raises(AudioValidationError, match="not a readable WAV"):
        validate_clip(str(path))


def test_rejects_wrong_sample_width(tmp_path):
    with wave.open(str(tmp_path / "32bit.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(4)
        w.setframerate(44100)
        w.writeframes(b"\x00" * 4 * 8000)
    with pytest.raises(AudioValidationError, match="16-bit"):
        validate_clip(str(tmp_path / "32bit.wav"))
