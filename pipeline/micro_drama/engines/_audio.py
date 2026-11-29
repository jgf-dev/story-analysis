"""ffmpeg helpers shared by the TTS adapters.

Keeping them here means each engine only has to produce *some* audio file; the
normalisation to 44.1 kHz stereo 16-bit PCM and the duration probe happen once.
"""

from __future__ import annotations

import subprocess

SAMPLE_RATE = 44100
CHANNELS = 2


def normalize_wav(source_path: str, output_path: str) -> str:
    """Transcode any audio file to 44.1 kHz stereo PCM WAV."""
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", source_path,
            "-ar", str(SAMPLE_RATE),
            "-ac", str(CHANNELS),
            "-c:a", "pcm_s16le",
            output_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return output_path


def duration_seconds(audio_path: str) -> float:
    """Exact duration of an audio file, via ffprobe."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            audio_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=True,
    )
    return float(result.stdout.strip())


def make_silence(duration_sec: float, output_path: str) -> str:
    """Write a silent clip of the given duration."""
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "lavfi",
            "-i", "anullsrc=r=44100:cl=stereo",
            "-t", str(max(duration_sec, 0.05)),
            "-c:a", "pcm_s16le",
            output_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return output_path


def ffmpeg_available() -> bool:
    """True when ffmpeg and ffprobe are on PATH."""
    import shutil

    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class AudioValidationError(RuntimeError):
    """A synthesized clip is not usable audio."""


# A clip is rejected if it clips, or if a single sample-to-sample jump exceeds
# this fraction of full scale. Speech, even a hard plosive, does not move the
# speaker a third of full scale in one sample; corruption does.
MAX_JUMP_FRACTION = 0.6


def validate_clip(audio_path: str, *, min_seconds: float = 0.05) -> None:
    """Reject silent, clipped, or discontinuous audio before it is used.

    Regression: a corrupt edge-tts clip was concatenated into the final track
    with no check at all, so a listener heard glitches and nothing upstream
    complained. This turns a bad clip into a loud failure naming the file
    instead of a silent artefact in the delivered audio.

    Checks, in order: the file decodes, is long enough, does not clip, and has
    no sample-to-sample discontinuity above ``MAX_JUMP_FRACTION`` of full scale.
    """
    import wave

    try:
        with wave.open(audio_path, "rb") as wav:
            frames = wav.getnframes()
            channels = wav.getnchannels()
            sampwidth = wav.getsampwidth()
            raw = wav.readframes(frames)
    except (wave.Error, EOFError) as exc:
        raise AudioValidationError(f"{audio_path}: not a readable WAV ({exc})") from exc

    if sampwidth != 2:
        raise AudioValidationError(
            f"{audio_path}: expected 16-bit PCM, got {sampwidth * 8}-bit"
        )
    duration = frames / float(wav.getframerate()) if frames else 0.0
    if duration < min_seconds:
        raise AudioValidationError(
            f"{audio_path}: only {duration:.3f}s of audio (min {min_seconds}s)"
        )

    import numpy as np

    samples = np.frombuffer(raw, dtype="<i2")
    if channels > 1:
        samples = samples.reshape(-1, channels)[:, 0]
    if samples.size == 0:
        raise AudioValidationError(f"{audio_path}: no samples")

    peak = int(np.abs(samples.astype(np.int32)).max())
    if peak >= 32767:
        raise AudioValidationError(f"{audio_path}: clipped (peak {peak})")

    if samples.size > 1:
        jump = int(np.abs(np.diff(samples.astype(np.int32))).max())
        limit = int(32768 * MAX_JUMP_FRACTION)
        if jump > limit:
            raise AudioValidationError(
                f"{audio_path}: discontinuous audio (sample jump {jump} > {limit}); "
                "the synthesizer likely returned corrupt audio"
            )
