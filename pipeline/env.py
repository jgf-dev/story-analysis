"""Load `.env` for the repo's commands.

`GEMINI_API_KEY` and the Elasticsearch keys live in `.env` (gitignored), but
nothing loaded that file: the only `load_dotenv()` call was in an archived
script, so the file was inert and every `os.environ.get(...)` returned None.

This is deliberately application-level, not library-level. `micro_drama` is meant
to be extractable and must not depend on `dotenv`; it reads `os.environ` at call
time, so loading here benefits it without coupling it. Importing
`pipeline` (which every entrypoint does) runs this first.
"""

from __future__ import annotations

import os

_loaded = False


def load_environment(override: bool = False) -> bool:
    """Populate `os.environ` from the nearest `.env`, once.

    Returns True when a `.env` was found and `python-dotenv` was installed.
    Never raises: a missing `.env` or missing `dotenv` is normal, and the
    caller may legitimately be using real environment variables instead.
    """
    global _loaded
    if _loaded and not override:
        return os.environ.get("__PIPELINE_ENV_LOADED__") == "1"
    _loaded = True
    try:
        from dotenv import find_dotenv, load_dotenv
    except ImportError:
        return False

    path = find_dotenv(usecwd=True)
    if not path:
        return False
    load_dotenv(path, override=override)
    os.environ["__PIPELINE_ENV_LOADED__"] = "1"
    return True
