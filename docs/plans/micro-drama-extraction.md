# Extracting micro-drama into its own repo

**Date**: 2026-11-25
**Status**: Ready to extract. The seams this needed are in place.

## Why it is feasible

Its dependency surface is now tiny and explicit.

**Zero inbound imports.** Nothing inside `pipeline/micro_drama/` imports from
`pipeline/` or `insights/`. Its only external packages are `edge-tts` (dev),
`pillow` (video), and — for Gemini — the standard library.

**Zero outbound usage.** No module in `cli.py`, `orchestrator.py` or `insights/`
imports it. Only `tests/test_micro_drama*.py` do.

Contrast with this repo, which needs torch, transformers, faiss, CUDA numpy,
pyarrow and scikit-learn. The micro-drama core needs two of those packages.

## What moves

```
micro_drama/
├── models.py            # MicroDramaScript — the cross-repo contract
├── script_adapter.py    # story -> script
├── tts.py               # TTSEngine Protocol
├── audio_engine.py      # AudioComposer (engine-agnostic)
├── video.py             # VideoRenderer Protocol
├── caption_styler.py    # ASS/SRT (video only)
├── video_compositor.py  # local ffmpeg engine (video only)
├── engines/
│   ├── _audio.py
│   ├── edge_tts_engine.py
│   └── gemini_tts_engine.py
├── renderers/
│   ├── ffmpeg_renderer.py
│   └── gemini_video_renderer.py
└── pipeline_runner.py   # adapt -> audio -> (video)
```

Plus `samples/micro_drama_casts.json` and `tests/test_micro_drama*.py`.

## Three things to fix on the move

1. **`CASTS_PATH`** in `script_adapter.py` is
   `Path(__file__).resolve().parents[2] / "samples" / ...`. The `parents[2]`
   depth breaks when the package root changes. Make it a parameter, or resolve
   relative to the package (`importlib.resources` if it ships as a wheel).
2. **Font paths** in `video_compositor.py` are hardcoded
   `/usr/share/fonts/truetype/dejavu/`. Make them configurable, or bundle the
   fonts — a Linux-only assumption is wrong for a library.
3. **Python floor.** This repo pins `>=3.14`. micro_drama uses no 3.14-only
   syntax, so a standalone repo can target 3.11/3.12 — which makes `edge-tts`
   and `pillow` much easier to install than they are alongside CUDA faiss.

## What does *not* move

- **Revideo / Motion Canvas / Shotstack / Motionflare.** Not Python. They read
  `MicroDramaScript.to_dict()`. If a TypeScript video repo appears, that JSON is
  the interface between the repos.

## Suggested package shape

```toml
[project]
name = "micro-drama"
requires-python = ">=3.11"
dependencies = [
    "edge-tts>=7.3.1",   # dev engine; drop if you only ship Gemini
    "pillow>=11.1.0",    # optional extra: video
]
```

Make `pillow` and ffmpeg an optional `[video]` extra; the audiobook path then
installs with just `edge-tts` (or nothing at all, if Gemini-only).

## Verification done before extraction

- 155 tests pass in this repo, 25 of them micro-drama (13 behaviour + 12 seams).
- `produce_audiobook` produced 21.0 s of real speech (44.1 kHz stereo PCM).
- `process_story(with_video=True)` produced a 2.3 MB MP4 (1080×1920 H.264 + AAC).
- Gemini adapters unit-tested against faked HTTP; **not yet run against a live key.**

## Unverified, flag before trusting

- `GeminiVideoRenderer` request/response shapes follow the long-running video
  API but were written without a key. Verify against the live API first.
- `GeminiTTSEngine` request shape (`responseModalities: ["AUDIO"]`,
  `prebuiltVoiceConfig`) follows the Gemini TTS surface but is likewise
  unverified live.
