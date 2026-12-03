"""Gemini video renderer (Gemini Omni) — prompt-driven MP4 generation.

Unlike `FfmpegRenderer`, this does not compose overlays or burn in captions. It
sends a prompt plus the script's hook/cliffhanger to the Gemini video model and
downloads the returned MP4. The output therefore has **no captions and no brand
chrome**; treat it as the picture track and pair it with audio downstream.

Uses the long-running-operation pattern: submit, poll until done, download.

Status: the request/response shapes here follow the Gemini long-running video
API. They have **not** been verified against a live key in this repository (no
`GEMINI_API_KEY` was available when it was written). `available()` therefore
reports False without a key, and any unexpected response raises with the body
included rather than silently producing a broken file. Verify against the live
API before relying on it.
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from typing import Any, Callable

from pipeline.micro_drama.models import MicroDramaScript

DEFAULT_MODEL = "gemini-omni-1.2-flash"
DEFAULT_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta"
POLL_SECONDS = 10.0
MAX_POLLS = 60  # ~10 minutes


class GeminiVideoRenderer:
    """Renders an MP4 from a script via the Gemini video model."""

    name = "gemini-omni"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        timeout_sec: float = 120.0,
        poll_seconds: float = POLL_SECONDS,
        max_polls: int = MAX_POLLS,
        *,
        _opener: Callable[..., Any] | None = None,
        _sleep: Callable[[float], None] = time.sleep,
        _download: Callable[[str, str], str] | None = None,
    ):
        self._api_key_override = api_key
        self.model = model
        self.endpoint = endpoint.rstrip("/")
        self.timeout_sec = timeout_sec
        self.poll_seconds = poll_seconds
        self.max_polls = max_polls
        self._opener = _opener or urllib.request.urlopen
        self._sleep = _sleep
        self._download = _download or self._download_file

    @property
    def api_key(self) -> str | None:
        return self._api_key_override or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")

    def available(self) -> bool:
        return bool(self.api_key)

    def _prompt(self, script: MicroDramaScript) -> str:
        return (
            f"A 9:16 vertical cinematic short for a romance audio-drama teaser. "
            f"Title: {script.title}. Trope: {script.trope}. "
            f"Opening beat: {script.hook_headline}. "
            f"Closing beat: {script.cliffhanger_line}. "
            "Moody low-key lighting, shallow depth of field, no on-screen text, "
            "no captions, no logos."
        )

    def _request(self, url: str, payload: dict | None = None) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": self.api_key or "",
            },
            method="POST" if data is not None else "GET",
        )
        with self._opener(request, timeout=self.timeout_sec) as response:
            body = response.read().decode("utf-8")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Gemini video returned non-JSON: {body[:500]}") from exc

    @staticmethod
    def _operation_name(payload: dict) -> str:
        name = payload.get("name")
        if not name:
            raise RuntimeError(f"Gemini video response had no operation name: {payload}")
        return name

    @staticmethod
    def _find_video_uri(payload: dict) -> str | None:
        """Look for a file URI anywhere in the completed operation payload."""
        def walk(node: Any) -> str | None:
            if isinstance(node, dict):
                for key in ("uri", "fileUri", "gcsUri"):
                    if isinstance(node.get(key), str) and node[key].startswith(("http", "gs://")):
                        return node[key]
                for value in node.values():
                    found = walk(value)
                    if found:
                        return found
            elif isinstance(node, list):
                for value in node:
                    found = walk(value)
                    if found:
                        return found
            return None

        return walk(payload)

    @staticmethod
    def _download_file(uri: str, output_path: str) -> str:
        with urllib.request.urlopen(uri) as response, open(output_path, "wb") as out:
            out.write(response.read())
        return output_path

    @staticmethod
    def _mux_audio(video_path: str, audio_path: str, output_path: str) -> str:
        """Pair the pipeline's audio with the Gemini picture.

        Gemini returns a silent MP4: it generates footage from a prompt, not the
        narration. Without this the delivered video has no audio at all. The
        clip is trimmed to the shorter of the two so a mismatch cannot leave a
        silent tail.
        """
        import subprocess

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", video_path,
                "-i", audio_path,
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", "192k",
                "-shortest",
                "-movflags", "+faststart",
                output_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        return output_path

    def render(
        self,
        *,
        script: MicroDramaScript,
        audio_path: str,
        duration_sec: float,
        dialogue_duration_sec: float,
        subtitle_path: str | None,
        output_path: str,
    ) -> str:
        if not self.api_key:
            raise RuntimeError("Gemini video needs GEMINI_API_KEY (or GOOGLE_API_KEY)")

        submit_url = f"{self.endpoint}/models/{self.model}:predictLongRunning"
        operation = self._request(submit_url, {"instances": [{"prompt": self._prompt(script)}]})
        op_name = self._operation_name(operation)

        poll_url = f"{self.endpoint}/{op_name}"
        for _ in range(self.max_polls):
            status = self._request(poll_url)
            if status.get("done"):
                if status.get("error"):
                    raise RuntimeError(f"Gemini video failed: {status['error']}")
                uri = self._find_video_uri(status)
                if not uri:
                    raise RuntimeError(f"Gemini video finished without a file URI: {status}")
                if uri.startswith("gs://"):
                    raise RuntimeError(
                        "Gemini returned a gs:// URI; download it with gcloud or a signed URL"
                    )
                # Download the silent picture, then pair it with the audio the
                # pipeline already produced. Returning the raw download would
                # hand back a video with no sound.
                silent_path = output_path + ".silent.mp4"
                self._download(uri, silent_path)
                try:
                    return self._mux_audio(silent_path, audio_path, output_path)
                finally:
                    if os.path.exists(silent_path):
                        os.remove(silent_path)
            self._sleep(self.poll_seconds)

        raise TimeoutError(f"Gemini video operation {op_name} did not finish in time")
