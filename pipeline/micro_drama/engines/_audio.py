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
