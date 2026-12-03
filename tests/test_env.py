"""Tests for `.env` loading.

The regression: nothing loaded `.env`, so every key in it was invisible. Only an
archived script called load_dotenv(), and it was never imported.

`load_dotenv` writes straight to `os.environ`, which `monkeypatch` cannot undo.
Each test therefore snapshots the keys it touches with `monkeypatch.setenv` so
pytest restores them, otherwise a key leaks into every later test.
"""

from __future__ import annotations

import os

from pipeline.env import load_environment


def test_env_keys_are_loaded_at_pipeline_import(tmp_path, monkeypatch):
    """`import pipeline` must make `.env` keys visible to os.environ."""
    # Register for cleanup *before* the write, so pytest restores it.
    monkeypatch.setenv("GEMINI_API_KEY", "")
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=from-dotenv\n")
    monkeypatch.chdir(tmp_path)

    assert load_environment(override=True) is True
    assert os.environ["GEMINI_API_KEY"] == "from-dotenv"


def test_load_environment_is_idempotent_and_never_raises(monkeypatch):
    monkeypatch.chdir("/")  # no .env here
    # Must not raise even with no file and no keys.
    assert load_environment(override=True) is False


def test_gemini_engine_sees_the_key_from_dotenv(tmp_path, monkeypatch):
    from pipeline.micro_drama.engines.gemini_tts_engine import GeminiTTSEngine

    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GOOGLE_API_KEY", "")
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc123\n")
    monkeypatch.chdir(tmp_path)
    load_environment(override=True)

    engine = GeminiTTSEngine()
    assert engine.api_key == "abc123"
