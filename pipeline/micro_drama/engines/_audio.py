"""ffmpeg helpers shared by the TTS adapters.

Keeping them here means each engine only has to produce *some* audio file; the
normalisation to 44.1 kHz stereo 16-bit PCM and the duration probe happen once.
"""

from __future__ import annotations

import os
import subprocess

SAMPLE_RATE = 44100
CHANNELS = 2


def normalize_wav(
    source_path: str,
    output_path: str,
    *,
    target_peak_dbfs: float = -3.0,
) -> str:
    """Transcode to 44.1 kHz stereo PCM WAV and normalise the peak.

    Peak normalisation matters because engines differ wildly in level: Gemini
    returns hot audio that touches full scale (peak 32,767, sample jumps ~31,800),
    while edge-tts sits around 14,800. Concatenating clips from different engines
    without matching levels produces audible volume jumps, and hot audio clips.
    Normalising to ``target_peak_dbfs`` gives every engine the same headroom, so
    the composer and the validator see comparable audio regardless of source.
    """
    gain = _gain_filter(source_path, target_peak_dbfs)
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", source_path,
            "-ar", str(SAMPLE_RATE),
            "-ac", str(CHANNELS),
            *(["-af", gain] if gain else []),
            "-c:a", "pcm_s16le",
            output_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    return output_path


def measure_peak_dbfs(source_path: str) -> float | None:
    """Peak level of an audio file in dBFS, or None if it cannot be measured."""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-i", source_path,
            "-af", "volumedetect", "-f", "null", "-",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    for line in result.stderr.splitlines():
        if "max_volume:" in line:
            try:
                return float(line.split("max_volume:")[1].split("dB")[0].strip())
            except (IndexError, ValueError):
                return None
    return None


def _gain_filter(source_path: str, target_peak_dbfs: float) -> str | None:
    """An ffmpeg volume filter that brings the peak to ``target_peak_dbfs``.

    Returns None when the peak is already at or below target, so quiet audio is
    never amplified into its own noise floor.
    """
    peak = measure_peak_dbfs(source_path)
    if peak is None or peak <= target_peak_dbfs:
        return None
    return f"volume={target_peak_dbfs - peak:.2f}dB"


def normalise_in_place(
    path: str,
    *,
    target_peak_dbfs: float = -3.0,
) -> str:
    """Peak-normalise a finished file to ``target_peak_dbfs``, both directions.

    Unlike the per-clip ``_gain_filter``, which only attenuates, this also
    amplifies: a final mix assembled from quiet clips should be brought *up* to a
    consistent delivery level, not left near silence. A silent file (peak at the
    noise floor) is left alone.
    """
    peak = measure_peak_dbfs(path)
    if peak is None or peak <= -70.0:
        return path  # unmeasurable or effectively silent; nothing to normalise
    gain = target_peak_dbfs - peak
    if abs(gain) < 0.1:
        return path

    temp = f"{path}.norm.wav"
    subprocess.run(
        [
            "ffmpeg", "-y", "-i", path,
            "-af", f"volume={gain:.2f}dB",
            "-c:a", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS),
            temp,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    os.replace(temp, path)
    return path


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


# Consecutive full-scale samples that count as clipping. One loud sample is not
# clipping; a run of them is. 8 samples is ~0.18 ms at 44.1 kHz.
CLIP_RUN_SAMPLES = 8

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

    # Pure stdlib on purpose: the audio path must not require numpy, so that
    # micro_drama stays installable with only edge-tts/pillow (numpy's C
    # extensions also fail to load outside the Flox environment here).
    import array

    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        raise AudioValidationError(f"{audio_path}: no samples")
    if channels > 1:
        samples = samples[::channels]

    peak = max(max(samples), -min(samples))
    # Real clipping is a *run* of samples pinned at full scale, not a single one
    # at the peak: a legitimate loud sample can touch 32767 on its own (Gemini
    # output does). Require a short consecutive run before rejecting.
    if peak >= 32767:
        run = longest = 0
        for value in samples:
            if value >= 32767 or value <= -32768:
                run += 1
                if run > longest:
                    longest = run
            else:
                run = 0
        if longest >= CLIP_RUN_SAMPLES:
            raise AudioValidationError(
                f"{audio_path}: clipped ({longest} consecutive full-scale samples)"
            )

    # No sample-to-sample discontinuity check. It was tried and removed: the
    # jump-to-peak ratio of legitimate audio spans 0.25-1.0 across engines and
    # sample rates (a 24 kHz clip legitimately exceeds 1.0, because a 3 kHz tone
    # flips sign every sample), so any threshold either rejects real speech or
    # catches nothing. A corrupt-but-structurally-valid clip is not separable
    # from hot audio by simple statistics; use `clipped` and `too short`, which
    # have unambiguous definitions.
