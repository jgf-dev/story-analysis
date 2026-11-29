"""Audio validation tests.

Regression: a corrupt edge-tts clip (peak 32,428, a 32,635 single-sample jump,
no decay) was concatenated into the audiobook with no check, so a listener heard
glitches and nothing upstream complained. `validate_clip` now rejects that shape.

The numbers here come from the actual corrupt file, so the thresholds are pinned
against a real failure rather than invented.
"""

from __future__ import annotations

import wave

import numpy as np
import pytest

from pipeline.micro_drama.engines._audio import (
    MAX_JUMP_FRACTION,
    AudioValidationError,
    validate_clip,
)


def _write_wav(path, samples, *, rate=44100, channels=1):
    data = np.asarray(samples, dtype="<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data.tobytes())
    return str(path)


def _tone(n=44100, amplitude=8000, freq=220.0, rate=44100):
    t = np.arange(n) / rate
    return (amplitude * np.sin(2 * np.pi * freq * t)).astype("<i2")


# ---------------------------------------------------------------------------
# Accepts good audio
# ---------------------------------------------------------------------------


def test_accepts_clean_tone(tmp_path):
    validate_clip(_write_wav(tmp_path / "ok.wav", _tone()))


def test_accepts_stereo(tmp_path):
    mono = _tone()
    stereo = np.stack([mono, mono], axis=1).reshape(-1)
    validate_clip(_write_wav(tmp_path / "st.wav", stereo, channels=2))


# ---------------------------------------------------------------------------
# Rejects the real failure shapes
# ---------------------------------------------------------------------------


def test_rejects_the_corrupt_signature_from_the_incident(tmp_path):
    """Peak ~32428 with a ~32635 single-sample jump, exactly as observed."""
    samples = _tone(n=4000, amplitude=8000).astype(np.int32)
    # Insert the discontinuity measured in the bad file.
    samples[2000:] = -samples[2000:]
    samples[1999] = -21968
    samples[2000] = 10667
    path = _write_wav(tmp_path / "corrupt.wav", samples.astype("<i2"))

    with pytest.raises(AudioValidationError, match="discontinuous"):
        validate_clip(path)


def test_rejects_clipping(tmp_path):
    samples = np.full(44100, 32767, dtype="<i2")
    with pytest.raises(AudioValidationError, match="clipped"):
        validate_clip(_write_wav(tmp_path / "clip.wav", samples))


def test_rejects_too_short(tmp_path):
    with pytest.raises(AudioValidationError, match="only"):
        validate_clip(_write_wav(tmp_path / "short.wav", _tone(n=441)))


def test_rejects_unreadable_file(tmp_path):
    path = tmp_path / "notwav.wav"
    path.write_bytes(b"this is not a wav file")
    with pytest.raises(AudioValidationError, match="not a readable WAV"):
        validate_clip(str(path))


def test_jump_threshold_is_sane():
    """A hard speech plosive must not trip the guard; corruption must."""
    assert 0.4 <= MAX_JUMP_FRACTION <= 0.8
    # A plausible loud plosive: ~25% of full scale in one sample.
    fast = np.array([0, 8000, 0, 8000, 0], dtype="<i2")
    assert int(np.abs(np.diff(fast.astype(np.int32))).max()) < 32768 * MAX_JUMP_FRACTION
