"""Audio assembly: turns a script into one mixed track, engine-agnostically.

This module owns pauses, ordering, cue timing, the ambient bed, and the final
mix. It does not know which engine speaks — it calls ``TTSEngine.synthesize``
and receives normalized 44.1 kHz stereo PCM back from any adapter.

The audiobook path uses :meth:`AudioComposer.compose` (no ambient bed, no
outro card). The micro-drama path uses :meth:`AudioComposer.compose_dialogue`,
which adds the ambient drone and the CTA outro.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from typing import Union

from pipeline.micro_drama.engines._audio import (
    duration_seconds,
    make_silence,
    validate_clip,
)
from pipeline.micro_drama.engines.edge_tts_engine import EdgeTTSEngine
from pipeline.micro_drama.models import (
    ComposedAudio,
    DialogueLine,
    MicroDramaScript,
    OUTRO_SECONDS,
    SubtitleCue,
)
from pipeline.micro_drama.tts import TTSEngine

_Script = Union[MicroDramaScript, list[DialogueLine]]


def _dialogue_lines(script: _Script) -> list[DialogueLine]:
    if isinstance(script, MicroDramaScript):
        return script.dialogue
    return list(script)


class AudioComposer:
    """Composes dialogue audio with any ``TTSEngine``."""

    def __init__(
        self,
        engine: TTSEngine | None = None,
        work_dir: str | None = None,
    ):
        self.engine = engine or EdgeTTSEngine()
        # A private temporary dir per instance rather than a shared, world-
        # writable /tmp path: a fixed name is predictable and lets another local
        # user plant or read files there.
        self.work_dir = os.path.abspath(work_dir) if work_dir else tempfile.mkdtemp(
            prefix="micro_drama_audio-"
        )
        os.makedirs(self.work_dir, exist_ok=True)

    # -- kept as a method for callers that used AudioEngine.get_audio_duration
    def get_audio_duration(self, audio_path: str) -> float:
        return duration_seconds(audio_path)

    async def _synthesize_line(self, index: int, line: DialogueLine) -> tuple[str, float]:
        safe_speaker = "".join(c if c.isalnum() else "_" for c in line.speaker.lower())
        line_file = os.path.join(self.work_dir, f"line_{index:02d}_{safe_speaker}.wav")
        clip_dur = await self.engine.synthesize(line.text, line.voice_role, line_file)
        return line_file, clip_dur

    async def _timeline(
        self,
        script: _Script,
        *,
        intro_silence_sec: float,
        trailing_silence_sec: float,
    ) -> tuple[list[tuple[str, float]], list[SubtitleCue], float]:
        """Synthesize every line and lay it out on a timeline with pauses."""
        clip_files: list[tuple[str, float]] = []
        cues: list[SubtitleCue] = []

        if intro_silence_sec > 0:
            intro = make_silence(intro_silence_sec, os.path.join(self.work_dir, "intro_silence.wav"))
            clip_files.append((intro, intro_silence_sec))
        current_time = intro_silence_sec

        for i, line in enumerate(_dialogue_lines(script)):
            line_file, clip_dur = await self._synthesize_line(i, line)
            cues.append(
                SubtitleCue(
                    index=i + 1,
                    start_sec=current_time,
                    end_sec=current_time + clip_dur,
                    speaker=line.speaker,
                    text=line.text,
                )
            )
            clip_files.append((line_file, clip_dur))
            current_time += clip_dur

            if line.pause_after_sec > 0:
                pause = make_silence(line.pause_after_sec, os.path.join(self.work_dir, f"pause_{i:02d}.wav"))
                clip_files.append((pause, line.pause_after_sec))
                current_time += line.pause_after_sec

        dialogue_duration = current_time

        if trailing_silence_sec > 0:
            outro = make_silence(trailing_silence_sec, os.path.join(self.work_dir, "outro_silence.wav"))
            clip_files.append((outro, trailing_silence_sec))
            current_time += trailing_silence_sec

        return clip_files, cues, dialogue_duration

    def _concat(self, clip_files: list[tuple[str, float]], output_path: str) -> str:
        list_file = os.path.join(self.work_dir, "concat_dialogue.txt")
        with open(list_file, "w", encoding="utf-8") as f:
            for path, _ in clip_files:
                f.write(f"file '{os.path.abspath(path)}'\n")
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0",
                "-i", list_file,
                "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2",
                output_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return output_path

    def _ambient(self, duration_sec: float, output_path: str) -> str:
        """A zero-cost ambient drone: 55/110/82.5 Hz swells with fades."""
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi",
                "-i", (
                    "aevalsrc=0.04*sin(2*PI*55*t)+0.02*sin(2*PI*110*t)"
                    f"+0.015*sin(2*PI*82.5*t):s=44100:d={duration_sec}"
                ),
                "-af", f"afade=t=in:ss=0:d=1.5,afade=t=out:st={max(duration_sec - 2.0, 0)}:d=2",
                "-c:a", "pcm_s16le",
                output_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return output_path

    def _mix(self, dialogue_path: str, ambient_path: str, output_path: str) -> str:
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", dialogue_path,
                "-i", ambient_path,
                "-filter_complex",
                "[0:a]volume=1.0[vocal];[1:a]volume=0.20[drone];"
                "[vocal][drone]amix=inputs=2:duration=first:dropout_transition=2[outa]",
                "-map", "[outa]",
                "-c:a", "pcm_s16le",
                output_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return output_path

    def _normalise_mix(self, path: str, target_peak_dbfs: float = -3.0) -> str:
        """Bring the finished mix to a consistent peak level, in place.

        Per-clip normalisation evens out clips against each other, but the
        concatenation and the mix step can still leave the final file quiet or
        hot (a quiet clip set drags the whole track down). Normalising the mix
        is what makes delivered audiobooks level-consistent across stories.
        """
        from pipeline.micro_drama.engines._audio import normalise_in_place

        return normalise_in_place(path, target_peak_dbfs=target_peak_dbfs)

    async def compose(
        self,
        script: _Script,
        output_filename: str = "audiobook.wav",
    ) -> ComposedAudio:
        """The audiobook path: clean, unbroken narration. No ambient, no outro."""
        clip_files, cues, dialogue_duration = await self._timeline(
            script, intro_silence_sec=0.0, trailing_silence_sec=0.5
        )
        final_path = os.path.join(self.work_dir, output_filename)
        self._concat(clip_files, final_path)
        self._normalise_mix(final_path)
        validate_clip(final_path)
        return ComposedAudio(
            full_audio_path=final_path,
            full_duration_sec=duration_seconds(final_path),
            cues=cues,
            dialogue_duration_sec=dialogue_duration,
        )

    async def compose_dialogue(
        self,
        script: _Script,
        output_filename: str = "composed_dialogue.wav",
    ) -> ComposedAudio:
        """The micro-drama path: ambient bed + CTA outro freeze."""
        clip_files, cues, dialogue_duration = await self._timeline(
            script, intro_silence_sec=0.5, trailing_silence_sec=OUTRO_SECONDS
        )
        raw_path = os.path.join(self.work_dir, "raw_dialogue.wav")
        self._concat(clip_files, raw_path)
        raw_dur = duration_seconds(raw_path)

        ambient_path = self._ambient(raw_dur, os.path.join(self.work_dir, "ambient_drone.wav"))
        final_path = os.path.join(self.work_dir, output_filename)
        self._mix(raw_path, ambient_path, final_path)
        self._normalise_mix(final_path)
        validate_clip(final_path)

        return ComposedAudio(
            full_audio_path=final_path,
            full_duration_sec=duration_seconds(final_path),
            cues=cues,
            dialogue_duration_sec=dialogue_duration,
        )
